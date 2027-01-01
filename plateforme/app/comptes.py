"""Comptes, sessions du site et connexion des agents (OAuth 2.1 ou jeton personnel)."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from anyio.to_thread import run_sync
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError, RefreshToken,
                                      TokenError, construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from psycopg.types.json import Jsonb

from .db import tx
from .travail import Refus

SESSION_JOURS, ACCES_S, REFRESH_JOURS, INVITATION_JOURS = 30, 3600, 90, 7
ROLES = {"admin": "administrateur", "validator": "validateur", "contributor": "contributeur"}
SCOPE = "travail"


def secret():
    return secrets.token_urlsafe(32)


def h(jeton):
    return hashlib.sha256(jeton.encode()).hexdigest()


def dans(**k):
    return datetime.now(timezone.utc) + timedelta(**k)


# --- mots de passe ---------------------------------------------------------------------------------

def hacher(mdp, sel=None):
    sel = sel or os.urandom(16)
    d = hashlib.scrypt(mdp.encode(), salt=sel, n=2**15, r=8, p=1, maxmem=2**26)
    return base64.b64encode(sel).decode() + "$" + base64.b64encode(d).decode()


FACTICE = hacher("personne")


def connecter(nom, mdp):
    nom = nom.strip()
    with tx() as c:
        c.execute("DELETE FROM login_failures WHERE at < now() - interval '15 minutes'")
        if c.execute("SELECT count(*) n FROM login_failures WHERE name = lower(%s)", (nom,)).fetchone()["n"] >= 10:
            raise Refus("Trop d'essais. Réessayez dans 15 minutes.")
        u = c.execute("SELECT * FROM users WHERE lower(name) = lower(%s) AND active", (nom,)).fetchone()
    ref = u["password_hash"] if u else FACTICE            # même durée, que le nom existe ou non
    if not hmac.compare_digest(hacher(mdp, base64.b64decode(ref.split("$")[0])), ref) or not u:
        with tx() as c:
            c.execute("INSERT INTO login_failures (name) VALUES (lower(%s))", (nom[:100],))
        raise Refus("Nom ou mot de passe incorrect.")
    return ouvrir_session(u["id"])


def ouvrir_session(user_id):
    with tx() as c:
        return _ouvrir_session(c, user_id)


def _ouvrir_session(c, user_id):
    s = secret()
    c.execute("DELETE FROM sessions WHERE expires_at < now()")
    c.execute("INSERT INTO sessions VALUES (%s, %s, %s)", (h(s), user_id, dans(days=SESSION_JOURS)))
    return s


def session(jeton):
    if not jeton:
        return None
    with tx() as c:
        return c.execute("""SELECT u.id, u.name, u.role, u.focus, u.focus_neighbours FROM sessions s JOIN users u ON u.id = s.user_id
                            WHERE s.token_hash = %s AND s.expires_at > now() AND u.active""", (h(jeton),)).fetchone()


def fermer_session(jeton):
    with tx() as c:
        c.execute("DELETE FROM sessions WHERE token_hash = %s", (h(jeton),))


# --- ouverture de compte ----------------------------------------------------------------------------

def inviter(role, par=None):
    if role not in ROLES:
        raise Refus("Rôle inconnu.")
    with tx() as c:
        return _inviter(c, role, par)


def _inviter(c, role, par=None):
    j = secret()
    c.execute("INSERT INTO invitations (token_hash, role, created_by, expires_at) VALUES (%s, %s, %s, %s)",
              (h(j), role, par, dans(days=INVITATION_JOURS)))
    return j


def premiere_invitation():
    """À défaut d'administrateur actif, le démarrage renouvelle le lien d'amorçage."""
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(816)")
        if c.execute("SELECT 1 FROM users WHERE role = 'admin' AND active LIMIT 1").fetchone():
            return None
        c.execute("DELETE FROM invitations WHERE role = 'admin' AND created_by IS NULL AND used_by IS NULL")
        return _inviter(c, "admin")


def invitation(jeton):
    with tx() as c:
        return c.execute("SELECT * FROM invitations WHERE token_hash = %s AND used_by IS NULL AND expires_at > now()", (h(jeton),)).fetchone()


def _identifiants(nom, mdp):
    nom = " ".join(nom.split())
    if not 2 <= len(nom) <= 60 or "\0" in nom:
        raise Refus("Le nom doit avoir entre 2 et 60 caractères.")
    if not 10 <= len(mdp) <= 200:
        raise Refus("Le mot de passe doit avoir entre 10 et 200 caractères.")
    return nom, hacher(mdp)


def _inserer_compte(c, nom, mdp, role):
    u = c.execute("INSERT INTO users (name, password_hash, role) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
                  (nom, mdp, role)).fetchone()
    if not u:
        raise Refus("Ce nom est déjà pris.")
    return u["id"]


def creer_compte(jeton, nom, mdp):
    nom, mdp = _identifiants(nom, mdp)
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(816)")   # synchronise l'amorçage et l'usage des invitations
        i = c.execute("SELECT * FROM invitations WHERE token_hash = %s AND used_by IS NULL AND expires_at > now() FOR UPDATE", (h(jeton),)).fetchone()
        if not i:
            raise Refus("Cette invitation a déjà servi ou a expiré.")
        user_id = _inserer_compte(c, nom, mdp, i["role"])
        c.execute("UPDATE invitations SET used_by = %s WHERE token_hash = %s", (user_id, h(jeton)))
        return _ouvrir_session(c, user_id)


def inscrire(nom, mdp, adresse):
    """Ouvre un compte contributeur et sa session, indépendamment de l'amorçage administrateur."""
    # Le préfixe à tabulation est distinct des noms normalisés utilisés pour la connexion.
    cle = "\tinscription:" + h(adresse)
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(817)")
        c.execute("DELETE FROM login_failures WHERE at < now() - interval '15 minutes'")
        if c.execute("SELECT count(*) n FROM login_failures WHERE name = %s", (cle,)).fetchone()["n"] >= 10:
            raise Refus("Trop de tentatives d’inscription. Réessayez dans 15 minutes.")
        c.execute("INSERT INTO login_failures (name) VALUES (%s)", (cle,))
    nom, mdp = _identifiants(nom, mdp)
    with tx() as c:
        user_id = _inserer_compte(c, nom, mdp, "contributor")
        return _ouvrir_session(c, user_id)


def modifier_compte(admin, user_id, role, actif):
    if admin["role"] != "admin" or role not in ROLES:
        raise Refus("Réservé aux administrateurs.")
    if user_id == admin["id"]:
        raise Refus("Vous ne pouvez pas modifier votre propre compte.")
    with tx() as c:
        c.execute("UPDATE users SET role = %s, active = %s WHERE id = %s", (role, actif, user_id))
        if not actif:
            c.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
            c.execute("DELETE FROM tokens WHERE user_id = %s", (user_id,))
            c.execute("UPDATE lots SET lease_id = NULL, leased_by = NULL, leased_until = NULL WHERE leased_by = %s", (user_id,))


# --- jetons des agents -----------------------------------------------------------------------------

def emettre(c, kind, user_id, client_id, label, scopes, resource, expire, famille):
    j = ("gen_" if kind == "personal" else "") + secret()
    c.execute("""INSERT INTO tokens (hash, kind, family, user_id, client_id, label, scopes, resource, expires_at)
                 VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""", (h(j), kind, famille, user_id, client_id, label, scopes, resource, expire))
    return j


def jeton_personnel(user_id, label, resource):
    with tx() as c:
        return emettre(c, "personal", user_id, "jeton-personnel", label.strip()[:60] or "Agent", [SCOPE], resource, dans(days=365), uuid.uuid4())


def connexions(user_id):
    with tx() as c:
        return c.execute("""SELECT family, min(label) AS label, bool_or(kind = 'personal') AS personnel, min(created_at) AS depuis FROM tokens
                            WHERE user_id = %s AND (expires_at IS NULL OR expires_at > now()) GROUP BY family ORDER BY 4 DESC""", (user_id,)).fetchall()


def revoquer(user_id, famille):
    with tx() as c:
        c.execute("DELETE FROM tokens WHERE user_id = %s AND family::text = %s", (user_id, famille))


def lire_jeton(jeton, kinds):
    with tx() as c:
        return c.execute("""SELECT t.*, t.kind, u.name, u.role FROM tokens t JOIN users u ON u.id = t.user_id
                            WHERE hash = %s AND kind = ANY(%s) AND (expires_at IS NULL OR expires_at > now()) AND u.active""",
                         (h(jeton), kinds)).fetchone()


def demande(ref):
    with tx() as c:
        return c.execute("""SELECT g.*, o.data AS client FROM oauth_grants g JOIN oauth_clients o USING (client_id)
                            WHERE hash = %s AND kind = 'request' AND expires_at > now()""", (h(ref),)).fetchone()


def repondre(ref, user_id, accord):
    """Réponse de la personne à l'écran d'autorisation. Rend l'adresse où la renvoyer."""
    with tx() as c:
        g = c.execute("DELETE FROM oauth_grants WHERE hash = %s AND kind = 'request' AND expires_at > now() RETURNING *", (h(ref),)).fetchone()
        if not g:
            raise Refus("Cette demande a expiré. Relancez la connexion depuis votre agent.")
        d = g["data"]
        if not accord:
            return construct_redirect_uri(d["redirect_uri"], error="access_denied", state=d["state"])
        code = secret()
        c.execute("INSERT INTO oauth_grants VALUES (%s, 'code', %s, %s, %s, %s)", (h(code), g["client_id"], user_id, Jsonb(d), dans(minutes=5)))
        return construct_redirect_uri(d["redirect_uri"], code=code, state=d["state"])


class Serveur:
    """Serveur d'autorisation attendu par le SDK MCP. Les appels à la base passent dans un fil séparé."""

    def __init__(self, url_site, url_mcp):
        self.url, self.mcp = url_site, url_mcp

    async def get_client(self, client_id):
        def f():
            with tx() as c:
                return c.execute("SELECT data FROM oauth_clients WHERE client_id = %s", (client_id,)).fetchone()
        r = await run_sync(f)
        return OAuthClientInformationFull.model_validate(r["data"]) if r else None

    async def register_client(self, client_info):
        client_info.scope = SCOPE
        def f():
            with tx() as c:                      # les inscriptions jamais utilisées ne s'accumulent pas
                c.execute("""DELETE FROM oauth_clients o WHERE created_at < now() - interval '1 day'
                             AND NOT EXISTS (SELECT 1 FROM tokens t WHERE t.client_id = o.client_id)""")
                c.execute("INSERT INTO oauth_clients (client_id, data) VALUES (%s, %s)",
                          (client_info.client_id, Jsonb(json.loads(client_info.model_dump_json(exclude_none=True)))))
        await run_sync(f)

    async def authorize(self, client, params: AuthorizationParams):
        if params.resource and params.resource.rstrip("/") != self.mcp:
            raise AuthorizeError("invalid_target", "Ressource inconnue")
        ref = secret()
        d = dict(redirect_uri=str(params.redirect_uri), explicite=params.redirect_uri_provided_explicitly, state=params.state,
                 defi=params.code_challenge, scopes=params.scopes or [SCOPE])
        def f():
            with tx() as c:
                c.execute("DELETE FROM oauth_grants WHERE expires_at < now()")
                c.execute("INSERT INTO oauth_grants VALUES (%s, 'request', %s, NULL, %s, %s)", (h(ref), client.client_id, Jsonb(d), dans(minutes=15)))
        await run_sync(f)
        return f"{self.url}/autoriser?demande={ref}"

    async def load_authorization_code(self, client, code):
        def f():
            with tx() as c:
                return c.execute("SELECT * FROM oauth_grants WHERE hash = %s AND kind = 'code' AND client_id = %s", (h(code), client.client_id)).fetchone()
        r = await run_sync(f)
        d = r and r["data"]
        return AuthorizationCode(code=code, scopes=d["scopes"], expires_at=r["expires_at"].timestamp(), client_id=client.client_id,
                                 code_challenge=d["defi"], redirect_uri=d["redirect_uri"], redirect_uri_provided_explicitly=d["explicite"],
                                 resource=self.mcp, subject=str(r["user_id"])) if r else None

    def _paire(self, c, user_id, client, scopes, famille):
        label = (client.client_name or "Agent")[:60]
        a = emettre(c, "access", user_id, client.client_id, label, scopes, self.mcp, dans(seconds=ACCES_S), famille)
        r = emettre(c, "refresh", user_id, client.client_id, label, scopes, self.mcp, dans(days=REFRESH_JOURS), famille)
        return OAuthToken(access_token=a, refresh_token=r, expires_in=ACCES_S, scope=" ".join(scopes))

    async def exchange_authorization_code(self, client, code):
        def f():
            with tx() as c:                      # DELETE ... RETURNING : un code ne sert qu'une fois, même en parallèle
                g = c.execute("DELETE FROM oauth_grants WHERE hash = %s AND kind = 'code' RETURNING *", (h(code.code),)).fetchone()
                return g and self._paire(c, g["user_id"], client, code.scopes, uuid.uuid4())
        t = await run_sync(f)
        if not t:
            raise TokenError("invalid_grant", "Code déjà utilisé")
        return t

    async def load_refresh_token(self, client, jeton):
        r = await run_sync(lire_jeton, jeton, ["refresh"])
        if not r or r["client_id"] != client.client_id:
            return None
        return RefreshToken(token=jeton, client_id=r["client_id"], scopes=r["scopes"], expires_at=int(r["expires_at"].timestamp()),
                            resource=r["resource"], subject=str(r["user_id"]))

    async def exchange_refresh_token(self, client, jeton, scopes):
        def f():
            with tx() as c:
                r = c.execute("DELETE FROM tokens WHERE hash = %s RETURNING *", (h(jeton.token),)).fetchone()
                if not r:
                    return None
                c.execute("DELETE FROM tokens WHERE family = %s AND kind = 'access'", (r["family"],))
                return self._paire(c, r["user_id"], client, scopes or r["scopes"], r["family"])
        t = await run_sync(f)
        if not t:
            raise TokenError("invalid_grant", "Jeton déjà utilisé")
        return t

    async def load_access_token(self, jeton):
        r = await run_sync(lire_jeton, jeton, ["access", "personal"])
        return AccessToken(token=jeton, client_id=r["client_id"], scopes=r["scopes"], expires_at=int(r["expires_at"].timestamp()),
                           resource=r["resource"], subject=str(r["user_id"]), claims={"agent": r["label"]}) if r else None

    async def revoke_token(self, jeton):
        def f():
            with tx() as c:
                c.execute("DELETE FROM tokens WHERE family = (SELECT family FROM tokens WHERE hash = %s)", (h(jeton.token),))
        await run_sync(f)
