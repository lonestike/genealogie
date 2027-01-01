"""Le site : carte, communes, lots, équipe, connexion des agents. Le connecteur MCP est servi à /mcp."""
import logging
import os
import re
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlparse

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from . import arbre, comparaison, comptes, db, demelage, outils, publication, tables_pilote, travail
from .formats import Decision
from .travail import Refus

ICI = Path(__file__).parent
URL = os.environ.get("SITE_URL", "http://localhost:8000").rstrip("/")
SUR = URL.startswith("https://")
COOKIE = "__Host-session" if SUR else "session"
journal = logging.getLogger("uvicorn.error")
CHAMPS = {**comparaison.CHAMPS, **comparaison.FICHE, "line": "numéro de ligne", "residence": "domicile"}
modeles = Jinja2Templates(ICI / "templates")
modeles.env.globals.update(STATUTS=travail.STATUTS, ETAPES=travail.ETAPES, GENRES=travail.GENRES, ROLES=comptes.ROLES,
                           TYPES=comparaison.TYPES, LIENS=comparaison.LIENS, nom=comparaison.nom, repere=comparaison.repere, VERDICTS=demelage.VERDICTS, ETATS=demelage.ETATS, ETATS_PERSONNE=demelage.ETATS_PERSONNE, CHAMPS=CHAMPS, URL=URL)
modeles.env.filters["quand"] = lambda d: d.strftime("%d/%m/%Y à %H:%M UTC") if d else ""


def page(req, gabarit, code=200, **k):
    return modeles.TemplateResponse(req, gabarit, {"moi": req.state.moi, **k}, status_code=code)


def sur_place(chemin):
    """N'accepte qu'un chemin de ce site, jamais une autre adresse."""
    ok = chemin.startswith("/") and not chemin.startswith("//") and "\\" not in chemin and not any(ord(x) < 32 for x in chemin)
    return chemin if ok else "/"


def route(chemin, *, acces="public", post=False):
    """Déclare une page. acces : public, membre, admin. Les formulaires d'un autre site sont refusés."""
    def deco(f):
        async def vue(req):
            req.state.moi = await run_in_threadpool(comptes.session, req.cookies.get(COOKIE))
            if post and req.headers.get("origin") != URL:
                raise HTTPException(403, "Formulaire envoyé depuis une autre adresse.")
            if acces != "public" and not req.state.moi:
                if post:
                    raise HTTPException(401, "Connectez-vous d'abord.")
                return RedirectResponse("/connexion?suite=" + quote(str(req.url.path)), 303)
            if acces == "admin" and req.state.moi["role"] != "admin":
                raise HTTPException(403, "Réservé aux administrateurs.")
            req.state.form = await req.form(max_files=0, max_fields=5000) if post else None
            try:
                return await run_in_threadpool(f, req)
            except Refus as e:
                return page(req, "message.html", 400, titre="Impossible", texte=str(e))
        ROUTES.append(Route(chemin, vue, methods=["POST"] if post else ["GET"]))
        return f
    return deco


ROUTES = []


# --- carte et communes -----------------------------------------------------------------------------

@route("/")
def accueil(req):
    return page(req, "carte.html")


@route("/api/contours")
def contours(req):
    with db.tx() as c:
        r = c.execute("SELECT code, name, parent_name, lon, lat, contour, neighbours FROM communes ORDER BY code").fetchall()
    return JSONResponse(r, headers={"Cache-Control": "public, max-age=86400"})


@route("/api/etats")
def etats(req):
    with db.tx() as c:
        r = c.execute("SELECT code, status, registers, lots, to_read, to_check, disputed, validated, leased, views, views_validated FROM commune_status").fetchall()
    m = req.state.moi
    return JSONResponse(dict(communes=r, region=m and dict(communes=m["focus"], voisines=m["focus_neighbours"])), headers={"Cache-Control": "no-store"})


@route("/region", acces="membre", post=True)
def region(req):
    f = req.state.form
    travail.choisir_region(req.state.moi["id"], [x for x in f.get("communes", "").split(",") if x][:50], f.get("voisines") == "1")
    return RedirectResponse("/agent#region", 303)


@route("/commune/{code}")
def commune(req):
    with db.tx() as c:
        x = c.execute("SELECT * FROM communes JOIN commune_status USING (code) WHERE code = %s", (req.path_params["code"],)).fetchone()
        if not x:
            raise HTTPException(404, "Commune inconnue.")
        lots = c.execute("SELECT *, leased_until > now() AS pris FROM lots WHERE commune = %s ORDER BY register_id NULLS FIRST, view_from", (x["code"],)).fetchall()
        regs = c.execute("SELECT * FROM registers WHERE commune = %s ORDER BY year_from, kind, id", (x["code"],)).fetchall()
        vois = c.execute("SELECT code, name, status FROM communes JOIN commune_status USING (code) WHERE code = ANY(%s) ORDER BY name", (x["neighbours"],)).fetchall()
        bilan = demelage.bilan(c, x["code"])
        familles_publiees = x["code"] in publication.etat(c)
    for r in regs:
        r["lots"] = [l for l in lots if l["register_id"] == r["id"]]
    return page(req, "commune.html", x=x, inventaire=next(l for l in lots if l["register_id"] is None),
                registres=regs, voisines=vois, bilan=bilan, familles_publiees=familles_publiees)


# --- lots ------------------------------------------------------------------------------------------

@route("/lot/{id:int}", acces="membre")
def lot(req):
    m, i = req.state.moi, req.path_params["id"]
    with db.tx() as c:
        l = c.execute("""SELECT l.*, l.leased_until > now() AS pris, c.name, r.title, r.url, r.kind, r.credit, u.name AS par, v.name AS valide_par
                         FROM lots l JOIN communes c ON c.code = l.commune LEFT JOIN registers r ON r.id = l.register_id
                         LEFT JOIN users u ON u.id = l.leased_by LEFT JOIN users v ON v.id = l.validated_by WHERE l.id = %s""", (i,)).fetchone()
        if not l:
            raise HTTPException(404, "Lot inconnu.")
        lectures = travail.lectures(c, i)
        diffs = c.execute("SELECT d.*, u.name AS par FROM differences d LEFT JOIN users u ON u.id = d.decided_by WHERE lot_id = %s ORDER BY position", (i,)).fetchall()
        hist = c.execute("SELECT e.*, u.name FROM events e LEFT JOIN users u ON u.id = e.user_id WHERE lot_id = %s ORDER BY e.id DESC LIMIT 50", (i,)).fetchall()
    juge = m["role"] in ("admin", "validator")
    for d in diffs:
        d["choix"] = comparaison.valeurs_permises(d["op"])
        d["page"] = page_de(l, lectures, d["op"])
    # tant que le lot n'est pas validé, une lecture n'est montrée qu'aux validateurs et à son auteur : la seconde se fait en aveugle
    visibles = [x for x in lectures if l["stage"] == "validated" or juge or x["user_id"] == m["id"]]
    texte = l["result"] or (visibles[0]["payload"] if len(visibles) == 1 else None)
    return page(req, "lot.html", l=l, lectures=lectures, diffs=diffs if juge or l["stage"] == "validated" else [], n_diffs=len(diffs),
                texte=texte, historique=hist, juge=juge)


def page_de(l, lectures, op):
    if op["path"][0] == "views":
        for x in lectures:
            u = x["payload"]["views"][op["path"][1]]["page_url"]
            if u:
                return u
    return l["url"]


def resume(v):
    """Montre un élément entier (acte, personne, registre) en une ligne lisible."""
    if isinstance(v, bool):
        return "oui" if v else "non"
    if isinstance(v, dict):
        if "persons" in v:
            return comparaison.titre(v) + " : " + ", ".join(resume(p) for p in v["persons"])
        if "surname" in v:
            return ", ".join(str(x) for x in (comparaison.nom(v), v["age"], v["mention"] or v["role"], v["occupation"]) if x)
        return ", ".join(str(x) for x in (v.get("title"), v.get("n_views") and f"{v['n_views']} vues", v.get("url")) if x)
    return "vide" if v in ("", None) else str(v)


modeles.env.filters["resume"] = resume
MOIS = "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split()


def jour(d):
    """1888-11-09 devient « 9 novembre 1888 ». Un texte qui n'est pas une date reste tel quel."""
    m = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])(?:-(\d{2}))?", d)
    return f"{'1er ' if m[3] == '01' else f'{int(m[3])} ' if m[3] else ''}{MOIS[int(m[2]) - 1]} {m[1]}" if m else d


modeles.env.filters["jour"] = jour


@route("/lot/{id:int}/valider", acces="membre", post=True)
def lot_valider(req):
    travail.valider_a_la_main(req.state.moi, req.path_params["id"])
    return RedirectResponse(f"/lot/{req.path_params['id']}", 303)


@route("/lot/{id:int}/renvoyer", acces="membre", post=True)
def lot_renvoyer(req):
    travail.renvoyer(req.state.moi, req.path_params["id"], req.state.form.get("raison", ""))
    return RedirectResponse(f"/lot/{req.path_params['id']}", 303)


@route("/lot/{id:int}/trancher", acces="membre", post=True)
def lot_trancher(req):
    f, ds = req.state.form, []
    for k, v in f.items():
        if k.startswith("choix-") and k[6:].isdecimal() and v in ("a", "b", "autre", "illisible"):
            ds.append(Decision(difference=int(k[6:]), choice=v, value=f.get(f"valeur-{k[6:]}", "")[:4000] if v == "autre" else ""))
    travail.trancher_sur_le_site(req.state.moi, req.path_params["id"], ds)
    return RedirectResponse(f"/lot/{req.path_params['id']}", 303)


@route("/a-valider", acces="membre")
def a_valider(req):
    with db.tx() as c:
        r = c.execute("""SELECT l.id, l.stage, l.view_from, l.view_to, c.name, r.title, (SELECT count(*) FROM differences d WHERE d.lot_id = l.id) AS n
                         FROM lots l JOIN communes c ON c.code = l.commune LEFT JOIN registers r ON r.id = l.register_id
                         WHERE l.stage IN ('second_reading', 'arbitration') ORDER BY l.stage, c.name, l.id LIMIT 300""").fetchall()
        liens = c.execute("""SELECT l.*, (SELECT count(*) FROM judgements j WHERE j.link_id = l.id AND NOT discarded) AS avis FROM links l
                             JOIN mentions x ON x.id = l.a JOIN mentions y ON y.id = l.b WHERE x.person IS NOT NULL AND y.person IS NOT NULL
                               AND (l.status IN ('open', 'undecided') OR l.conflict)
                             ORDER BY l.conflict DESC, l.status = 'undecided' DESC, avis DESC, l.score DESC, l.id LIMIT 100""").fetchall()
        relectures = c.execute("SELECT * FROM rereads WHERE status IN ('open', 'disputed') ORDER BY status, id LIMIT 100").fetchall()
        cartes = demelage.cartes(c, [x for l in liens for x in (l["a"], l["b"])] + [x["mention_id"] for x in relectures])
    return page(req, "a_valider.html", lots=r, liens=liens, relectures=relectures, cartes=cartes)


# --- personnes -------------------------------------------------------------------------------------

@route("/familles")
def familles(req):
    q, commune = req.query_params.get("q", "").strip()[:200], req.query_params.get("commune", "").strip()[:10]
    with db.tx() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        communes = publication.etat(c)
        gens = publication.chercher(c, q, commune) if q or commune else None
    return page(req, "familles.html", q=q, commune=commune, communes=communes, gens=gens,
                limite=publication.LIMITE_RECHERCHE)


@route("/famille/{id:uuid}")
def famille(req):
    uid = req.path_params["id"]
    with db.tx() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        res = publication.affichage(c, uid)
        if not res:
            raise HTTPException(404, "Fiche absente de l’édition publique.")
        x, canonique = res
        if canonique != uid:
            return RedirectResponse(f"/famille/{canonique}", 302)
        graphique = arbre.construire(c, canonique, lire_liens=publication.liens_arbre,
                                     lire_personnes=publication.personnes_arbre)
    return page(req, "personne.html", x=x, arbre=graphique, tables=[])


@route("/personnes", acces="membre")
def personnes(req):
    q, commune = req.query_params.get("q", "").strip()[:200], req.query_params.get("commune", "").strip()[:100]
    return page(req, "personnes.html", q=q, commune=commune, gens=demelage.chercher(q, [commune] if commune else None) if q or commune else None)


@route("/personne/{id:int}", acces="membre")
def personne(req):
    fiche = demelage.fiche(req.path_params["id"])
    with db.tx() as c:
        graphique = arbre.construire(c, fiche["personne"])
        tables = tables_pilote.fiche(c, [d["mention"] for d in fiche["documents"]], personne=fiche["personne"])
    return page(req, "personne.html", x=demelage.affichage(fiche), arbre=graphique, tables=tables)


@route("/lien/{id:int}", acces="membre")
def lien(req):
    i = req.path_params["id"]
    with db.tx() as c:
        l = c.execute("SELECT l.*, u.name AS par FROM links l LEFT JOIN users u ON u.id = l.user_id WHERE l.id = %s", (i,)).fetchone()
        if not l:
            raise HTTPException(404, "Lien inconnu.")
        cs = demelage.cartes(c, [l["a"], l["b"]])
        avis = c.execute("SELECT j.*, u.name FROM judgements j JOIN users u ON u.id = j.user_id WHERE link_id = %s ORDER BY j.id", (i,)).fetchall()
        rel = c.execute("SELECT * FROM rereads WHERE %s = ANY(links) ORDER BY id", (i,)).fetchall()
    juge = req.state.moi["role"] in ("admin", "validator")
    # tant que le lien est ouvert, les avis ne sont montrés qu'aux validateurs et à leurs auteurs
    visibles = [a for a in avis if juge or l["status"] not in ("open", "waiting") or a["user_id"] == req.state.moi["id"]]
    return page(req, "lien.html", l=l, cotes=[cs[l["a"]], cs[l["b"]]], avis=visibles, n_avis=len(avis), relectures=rel, juge=juge)


@route("/lien/{id:int}", acces="membre", post=True)
def lien_juger(req):
    demelage.juger_sur_le_site(req.state.moi, req.path_params["id"], req.state.form.get("verdict", ""))
    return RedirectResponse(f"/lien/{req.path_params['id']}", 303)


@route("/relecture/{id:int}", acces="membre", post=True)
def relecture(req):
    f = req.state.form
    demelage.trancher_relecture(req.state.moi, req.path_params["id"], f.get("valeur", "")[:500], f.get("illisible") == "1")
    return RedirectResponse("/a-valider", 303)


# --- agents ----------------------------------------------------------------------------------------

def page_agent(req, jeton=None):
    m = req.state.moi
    with db.tx() as c:
        reg = c.execute("SELECT code, name FROM communes WHERE code = ANY(%s) ORDER BY name", (m["focus"],)).fetchall()
    return page(req, "agent.html", connexions=comptes.connexions(m["id"]), region=reg, lots=travail.mes_lots(m["id"]) + demelage.reserves(m["id"]), jeton=jeton)


@route("/agent", acces="membre")
def agent(req):
    return page_agent(req)


@route("/agent/jeton", acces="membre", post=True)
def agent_jeton(req):
    r = page_agent(req, comptes.jeton_personnel(req.state.moi["id"], req.state.form.get("label", ""), f"{URL}/mcp"))
    r.headers["Cache-Control"] = "no-store"
    return r


@route("/agent/revoquer", acces="membre", post=True)
def agent_revoquer(req):
    comptes.revoquer(req.state.moi["id"], req.state.form.get("famille", ""))
    return RedirectResponse("/agent", 303)


@route("/agent/liberer", acces="membre", post=True)
def agent_liberer(req):
    bail = req.state.form.get("bail", "")
    if not demelage.liberer(req.state.moi["id"], bail):
        travail.liberer(req.state.moi["id"], bail, "depuis le site")
    return RedirectResponse("/agent", 303)


@route("/autoriser", acces="public")
def autoriser(req):
    ref = req.query_params.get("demande", "")
    if not req.state.moi:
        return RedirectResponse("/connexion?suite=" + quote(f"/autoriser?demande={quote(ref)}"), 303)
    d = comptes.demande(ref)
    if not d:
        raise Refus("Cette demande a expiré. Relancez la connexion depuis votre agent.")
    return page(req, "autoriser.html", ref=ref, client=d["client"].get("client_name") or "Agent sans nom",
                hote=urlparse(d["data"]["redirect_uri"]).hostname)


@route("/autoriser", acces="membre", post=True)
def autoriser_reponse(req):
    f = req.state.form
    return RedirectResponse(comptes.repondre(f.get("demande", ""), req.state.moi["id"], f.get("accord") == "1"), 303)


@route("/procedure")
def procedure(req):
    return PlainTextResponse(outils.PROCEDURE, media_type="text/markdown")


# --- équipe ----------------------------------------------------------------------------------------

def page_equipe(req, lien=None):
    with db.tx() as c:
        gens = c.execute("""SELECT u.id, u.name, u.role, u.active, (SELECT count(*) FROM readings r WHERE r.user_id = u.id) AS lectures,
                                   (SELECT count(*) FROM readings r WHERE r.user_id = u.id AND r.discarded) AS ecartees
                            FROM users u ORDER BY u.name""").fetchall()
        reglages = c.execute("SELECT * FROM settings").fetchone()
    return page(req, "equipe.html", gens=gens, reglages=reglages, lien=lien)


@route("/equipe", acces="admin")
def equipe(req):
    return page_equipe(req)


@route("/equipe/inviter", acces="admin", post=True)
def equipe_inviter(req):
    r = page_equipe(req, f"{URL}/invitation/" + comptes.inviter(req.state.form.get("role", ""), req.state.moi["id"]))
    r.headers["Cache-Control"] = "no-store"
    return r


@route("/equipe/compte", acces="admin", post=True)
def equipe_compte(req):
    f = req.state.form
    comptes.modifier_compte(req.state.moi, int(f.get("id", "0")), f.get("role", ""), f.get("actif") == "1")
    return RedirectResponse("/equipe", 303)


@route("/equipe/reglages", acces="admin", post=True)
def equipe_reglages(req):
    f = req.state.form
    with db.tx() as c:
        c.execute("UPDATE settings SET allow_same_user = %s, agents_arbitrate = %s", (f.get("meme") == "1", f.get("agents") == "1"))
    return RedirectResponse("/equipe", 303)


# --- comptes ---------------------------------------------------------------------------------------

def avec_session(jeton, suite="/"):
    r = RedirectResponse(suite, 303)
    r.set_cookie(COOKIE, jeton, max_age=comptes.SESSION_JOURS * 86400, httponly=True, secure=SUR, samesite="lax", path="/")
    return r


@route("/connexion")
def connexion(req):
    return page(req, "connexion.html", suite=sur_place(req.query_params.get("suite", "/")))


@route("/connexion", post=True)
def connexion_envoi(req):
    f = req.state.form
    suite = sur_place(f.get("suite", "/"))
    try:
        return avec_session(comptes.connecter(f.get("nom", ""), f.get("mdp", "")[:200]), suite)
    except Refus as e:
        return page(req, "connexion.html", 400, suite=suite, erreur=str(e), nom_saisi=f.get("nom", ""))


@route("/inscription")
def inscription(req):
    suite = sur_place(req.query_params.get("suite", "/agent"))
    if req.state.moi:
        return RedirectResponse(suite, 303)
    return page(req, "inscription.html", suite=suite)


@route("/inscription", post=True)
def inscription_envoi(req):
    f = req.state.form
    suite = sur_place(f.get("suite", "/agent"))
    if req.state.moi:
        return RedirectResponse(suite, 303)
    nom = f.get("nom", "")
    try:
        jeton = comptes.inscrire(nom, f.get("mdp", ""), req.client.host if req.client else "inconnue")
        return avec_session(jeton, suite)
    except Refus as e:
        return page(req, "inscription.html", 400, suite=suite, erreur=str(e), nom_saisi=nom[:60])


@route("/deconnexion", post=True)
def deconnexion(req):
    comptes.fermer_session(req.cookies.get(COOKIE, ""))
    r = RedirectResponse("/", 303)
    r.delete_cookie(COOKIE, path="/", secure=SUR, httponly=True)
    return r


@route("/invitation/{jeton}")
def invitation(req):
    i = comptes.invitation(req.path_params["jeton"])
    if not i:
        raise Refus("Cette invitation a déjà servi ou a expiré. Demandez-en une autre.")
    return page(req, "invitation.html", role=i["role"])


@route("/invitation/{jeton}", post=True)
def invitation_envoi(req):
    f, i = req.state.form, comptes.invitation(req.path_params["jeton"])
    try:
        return avec_session(comptes.creer_compte(req.path_params["jeton"], f.get("nom", ""), f.get("mdp", "")), "/agent")
    except Refus as e:
        if not i:
            raise
        return page(req, "invitation.html", 400, role=i["role"], erreur=str(e), nom_saisi=f.get("nom", ""))


@route("/sante")
def sante(req):
    with db.tx() as c:
        c.execute("SELECT 1")
    return PlainTextResponse("ok")


# --- application -----------------------------------------------------------------------------------

class Entetes:
    """En-têtes de sécurité sur chaque réponse."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def envoyer(m):
            if m["type"] == "http.response.start":
                m["headers"] = [*m["headers"], (b"content-security-policy", b"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"),
                                (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"same-origin")]
            await send(m)
        await self.app(scope, receive, envoyer if scope["type"] == "http" else send)


async def erreur(req, e):
    req.state.moi = getattr(req.state, "moi", None)
    return page(req, "message.html", e.status_code, titre={404: "Introuvable", 403: "Accès refusé"}.get(e.status_code, "Erreur"), texte=e.detail)


def creer_app():
    app = outils.creer(URL)
    app.router.routes += [*ROUTES, Mount("/static", StaticFiles(directory=ICI / "static"))]
    app.add_exception_handler(HTTPException, erreur)
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    app.add_middleware(Entetes)
    interne = app.router.lifespan_context

    @asynccontextmanager
    async def vie(a):
        await run_in_threadpool(db.ouvrir)
        lien = await run_in_threadpool(comptes.premiere_invitation)
        if lien:
            journal.info("Ouvrir un compte administrateur : %s/invitation/%s", URL, lien)
        arret = threading.Event()
        fond = threading.Thread(target=demelage.en_fond, args=(arret,), daemon=True)
        fond.start()
        async with interne(a):
            yield
        arret.set()
        await run_in_threadpool(fond.join, 30)
        await run_in_threadpool(db.fermer)
    app.router.lifespan_context = vie
    return app
