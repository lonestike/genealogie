"""Répartition du travail : réserver un lot, le rendre, trancher, valider.

    à lire -> lecture 1 -> à contre-lire -> lecture 2 -> validé            si les deux lectures concordent
                                                     -> litige -> validé   sinon, après décision sur l'image
"""
import os
import uuid
from urllib.parse import urlparse

from psycopg.types.json import Jsonb

from . import comparaison
from .db import tx
from .formats import Decision, Inventaire, Lecture

BAIL_MINUTES = int(os.environ.get("BAIL_MINUTES", "120"))
LOTS_MAX = int(os.environ.get("LOTS_MAX", "3"))                    # réservés en même temps par une personne
VUES_PAR_LOT = {"census": 4, "civil": 5, "parish": 4, "index": 4}
ETAPES = {"reading": "à lire", "second_reading": "à contre-lire", "arbitration": "litige à trancher", "validated": "validé"}
STATUTS = {"a_faire": "à faire", "en_cours": "en cours", "a_valider": "à valider", "complete": "complète"}
GENRES = {"census": "recensement", "civil": "état civil", "parish": "registre paroissial", "index": "tables décennales"}


class Refus(Exception):
    """Une demande impossible, avec la raison à montrer telle quelle."""


def noter(c, user_id, lot_id, action, detail=""):
    c.execute("INSERT INTO events (user_id, lot_id, action, detail) VALUES (%s, %s, %s, %s)", (user_id, lot_id, action, detail))


# --- régions ---------------------------------------------------------------------------------------

def trouver_communes(c, demandes):
    """Accepte des noms ou des codes Insee. Un nom porté par deux communes est refusé plutôt que deviné."""
    codes = []
    for d in demandes:
        l = c.execute("""SELECT code, name, department FROM communes
                         WHERE code = %(d)s OR translate(lower(name), 'àâäéèêëîïôöùûüç''’-', 'aaaeeeeiioouuuc   ')
                                             = translate(lower(%(d)s), 'àâäéèêëîïôöùûüç''’-', 'aaaeeeeiioouuuc   ')""", {"d": d.strip()}).fetchall()
        if not l:
            raise Refus(f"Commune inconnue : « {d} ». Donnez le nom exact ou le code Insee.")
        if len(l) > 1:
            raise Refus(f"Plusieurs communes s'appellent « {d} » : " + ", ".join(f"{x['name']} ({x['code']})" for x in l))
        codes.append(l[0]["code"])
    return list(dict.fromkeys(codes))


def zone(c, codes, voisines):
    if not voisines:
        return codes
    return [r["code"] for r in c.execute(
        "SELECT code FROM communes WHERE code = ANY(%(z)s) OR code IN (SELECT unnest(neighbours) FROM communes WHERE code = ANY(%(z)s))",
        {"z": codes})]


def choisir_region(user_id, communes, voisines=True):
    with tx() as c:
        codes = trouver_communes(c, communes)
        c.execute("UPDATE users SET focus = %s, focus_neighbours = %s WHERE id = %s", (codes, voisines, user_id))
        return codes


def region_de(c, user_id, communes, voisines):
    """La région demandée, sinon celle choisie sur le site. Rend (communes choisies, zone complète)."""
    if communes:
        choix, v = trouver_communes(c, communes), bool(voisines)
    else:
        u = c.execute("SELECT focus, focus_neighbours FROM users WHERE id = %s", (user_id,)).fetchone()
        choix, v = u["focus"], u["focus_neighbours"] if voisines is None else voisines
    return choix, zone(c, choix, v)


def etat_region(user_id, communes=None, voisines=None):
    with tx() as c:
        choix, z = region_de(c, user_id, communes, voisines)
        if not choix:
            raise Refus("Aucune région choisie. Indiquez des communes, ou choisissez-les sur la carte du site.")
        return [{**r, "status": STATUTS[r["status"]], "choisie": r["code"] in choix} for r in c.execute(
            """SELECT c.code, c.name, s.status, s.inventory = 'validated' AS inventaire_valide, s.registers, s.lots, s.to_read, s.to_check,
                      s.disputed, s.validated, s.leased, s.views, s.views_validated
               FROM communes c JOIN commune_status s USING (code) WHERE c.code = ANY(%s)
               ORDER BY c.code <> ALL(%s), c.name""", (z, choix))]


# --- réserver --------------------------------------------------------------------------------------

def verifier_limite(c, user_id):
    """Verrouille la personne : deux demandes simultanées ne peuvent pas dépasser sa limite."""
    if not c.execute("SELECT 1 FROM users WHERE id = %s AND active FOR UPDATE", (user_id,)).fetchone():
        raise Refus("Ce compte est désactivé.")
    n = c.execute("""SELECT count(DISTINCT lease_id) n FROM (
                       SELECT lease_id, leased_by, leased_until FROM lots UNION ALL SELECT lease_id, leased_by, leased_until FROM links
                       UNION ALL SELECT lease_id, leased_by, leased_until FROM rereads) x
                     WHERE leased_by = %s AND leased_until > now()""", (user_id,)).fetchone()["n"]
    if n >= LOTS_MAX:
        raise Refus(f"Vous avez déjà {n} lots réservés. Rendez-en un ou libérez-le avant d'en prendre un autre.")


def prendre(user_id, communes=None, voisines=None, etapes=None):
    """Réserve le lot le plus utile de la région : finir ce qui est commencé avant d'ouvrir du neuf."""
    with tx() as c:
        verifier_limite(c, user_id)
        choix, z = region_de(c, user_id, communes, voisines)
        lot = c.execute(
            """SELECT l.id FROM lots l, settings s
               WHERE l.stage <> 'validated' AND (l.leased_until IS NULL OR l.leased_until <= now())
                 AND (cardinality(%(z)s::text[]) = 0 OR l.commune = ANY(%(z)s)) AND l.stage = ANY(%(e)s)
                 AND (l.stage <> 'arbitration' OR s.agents_arbitrate)
                 AND (s.allow_same_user OR NOT EXISTS (
                      SELECT 1 FROM readings r WHERE r.lot_id = l.id AND r.user_id = %(u)s AND NOT r.discarded))
               ORDER BY l.commune = ANY(%(c)s) DESC,
                 CASE l.stage WHEN 'arbitration' THEN 0 WHEN 'second_reading' THEN 1 ELSE 2 END,
                 EXISTS (SELECT 1 FROM registers r WHERE r.commune = l.commune) DESC, l.id
               LIMIT 1 FOR UPDATE OF l SKIP LOCKED""",
            {"z": z, "c": choix, "u": user_id, "e": etapes or ["reading", "second_reading", "arbitration"]}).fetchone()
        if not lot:
            return None
        bail = uuid.uuid4()
        c.execute("UPDATE lots SET lease_id = %s, leased_by = %s, leased_until = now() + make_interval(mins => %s) WHERE id = %s",
                  (bail, user_id, BAIL_MINUTES, lot["id"]))
        noter(c, user_id, lot["id"], "réservé")
        return decrire(c, lot["id"], bail)


def decrire(c, lot_id, bail):
    """La consigne remise à l'agent. En contre-lecture, elle ne montre rien de la première lecture."""
    l = c.execute("""SELECT l.*, c.name, c.parent_name, r.url, r.kind, r.title, r.year_from, r.year_to, r.credit
                     FROM lots l JOIN communes c ON c.code = l.commune LEFT JOIN registers r ON r.id = l.register_id WHERE l.id = %s""",
                  (lot_id,)).fetchone()
    d = dict(lot=l["id"], bail=str(bail), expire=l["leased_until"].isoformat(timespec="minutes"), commune=l["name"], code=l["commune"],
             rattachee_a=l["parent_name"], etape=ETAPES[l["stage"]], travail="inventaire" if l["register_id"] is None else "transcription")
    if l["register_id"]:
        d["registre"] = dict(titre=l["title"], genre=GENRES[l["kind"]], url=l["url"], source=l["credit"])
        d["vues"] = list(range(l["view_from"], l["view_to"] + 1))
    else:
        d["registres_deja_reperes"] = [dict(r) for r in c.execute(
            "SELECT url, kind, title, year_from, year_to, n_views FROM registers WHERE commune = %s ORDER BY year_from, id", (l["commune"],))]
    if l["stage"] == "arbitration":
        d["desaccords"] = desaccords(c, lot_id)
        d["a_rendre"] = "trancher_lot : une décision par désaccord, après avoir regardé l'image"
    else:
        d["a_rendre"] = "rendre_inventaire" if l["register_id"] is None else "rendre_lecture"
    return d


def desaccords(c, lot_id):
    out = []
    for r in c.execute("SELECT * FROM differences WHERE lot_id = %s ORDER BY position", (lot_id,)):
        op = r["op"]
        out.append(dict(difference=r["id"], ou=r["label"], a=op.get("texte_a", op["a"]), b=op.get("texte_b", op["b"]),
                        choix_possibles=comparaison.valeurs_permises(op)))
    return out


def lot_du_bail(c, user_id, bail):
    """Un bail expiré reste valable tant que personne d'autre n'a repris le lot."""
    try:
        bail = uuid.UUID(str(bail))
    except ValueError:
        raise Refus("Bail inconnu. Copiez le « bail » donné par prendre_lot.")
    l = c.execute("SELECT * FROM lots WHERE lease_id = %s AND leased_by = %s FOR UPDATE", (bail, user_id)).fetchone()
    if not l:
        raise Refus("Cette réservation n'existe plus : le lot a été rendu, libéré ou repris après expiration. Prenez un nouveau lot.")
    return l


def liberer(user_id, bail, raison=""):
    with tx() as c:
        l = lot_du_bail(c, user_id, bail)
        c.execute("UPDATE lots SET lease_id = NULL, leased_by = NULL, leased_until = NULL WHERE id = %s", (l["id"],))
        noter(c, user_id, l["id"], "libéré", raison[:500])
        return l["id"]


def mes_lots(user_id):
    with tx() as c:
        ls = c.execute("SELECT id, lease_id FROM lots WHERE leased_by = %s AND leased_until > now() ORDER BY leased_until", (user_id,)).fetchall()
        return [decrire(c, l["id"], l["lease_id"]) for l in ls]


# --- rendre ----------------------------------------------------------------------------------------

def rendre(user_id, bail, travail: Lecture | Inventaire, modele, agent):
    with tx() as c:
        deja = c.execute("""SELECT r.lot_id, l.stage FROM readings r JOIN lots l ON l.id = r.lot_id
                            WHERE r.lease_id::text = %s AND r.user_id = %s""", (str(bail), user_id)).fetchone()
        if deja:                                  # réponse perdue en route : l'agent peut renvoyer sans risque
            return dict(lot=deja["lot_id"], etape=ETAPES[deja["stage"]], message="Déjà enregistré.")
        l = lot_du_bail(c, user_id, bail)
        if l["stage"] == "arbitration":
            raise Refus("Ce lot est un litige : utilisez trancher_lot.")
        if (l["register_id"] is None) != isinstance(travail, Inventaire):
            raise Refus("Ce lot est un inventaire : utilisez rendre_inventaire." if l["register_id"] is None
                        else "Ce lot est une transcription : utilisez rendre_lecture.")
        if isinstance(travail, Lecture):
            travail.views.sort(key=lambda v: v.view)
            attendues, recues = list(range(l["view_from"], l["view_to"] + 1)), [v.view for v in travail.views]
            if recues != attendues:
                raise Refus(f"Vues attendues : {attendues}. Vues reçues : {recues}. Rendez toutes les vues du lot, une fois chacune.")
            verifier_liens(c, l, travail)
        else:
            oublies = [r["title"] + " " + r["url"] for r in c.execute(
                "SELECT title, url FROM registers WHERE commune = %s AND n_views IS NULL AND url <> ALL(%s)",
                (l["commune"], [r.url for r in travail.registers]))]
            if oublies:
                raise Refus("Il manque des registres déjà repérés. Vérifiez-les et ajoutez-les : " + " ; ".join(oublies))
        c.execute("INSERT INTO readings (lot_id, lease_id, user_id, agent, model, payload) VALUES (%s, %s, %s, %s, %s, %s)",
                  (l["id"], l["lease_id"], user_id, agent[:100], modele[:100], Jsonb(travail.model_dump())))
        c.execute("UPDATE lots SET lease_id = NULL, leased_by = NULL, leased_until = NULL WHERE id = %s", (l["id"],))
        noter(c, user_id, l["id"], "lu", modele[:100])
        if l["stage"] == "reading":
            c.execute("UPDATE lots SET stage = 'second_reading' WHERE id = %s", (l["id"],))
            return dict(lot=l["id"], etape=ETAPES["second_reading"], message="Première lecture enregistrée. Une autre personne la contrôlera.")
        a, b = lectures(c, l["id"])
        ops = comparaison.comparer(a["payload"], b["payload"])
        if not ops:
            valider(c, l["id"], a["payload"], "double lecture", user_id)
            return dict(lot=l["id"], etape=ETAPES["validated"], message="Les deux lectures concordent : lot validé.")
        c.cursor().executemany("INSERT INTO differences (lot_id, position, label, op) VALUES (%s, %s, %s, %s)",
                               [(l["id"], i, op["label"], Jsonb(op)) for i, op in enumerate(ops)])
        c.execute("UPDATE lots SET stage = 'arbitration' WHERE id = %s", (l["id"],))
        return dict(lot=l["id"], etape=ETAPES["arbitration"], message=f"{len(ops)} désaccords entre les deux lectures, à trancher sur l'image.")


def verifier_liens(c, l, lecture):
    """Chaque vue lue doit avoir son lien direct, et ce lien doit ouvrir ce registre-là."""
    url = c.execute("SELECT url FROM registers WHERE id = %s", (l["register_id"],)).fetchone()["url"]
    site = urlparse(url).netloc
    for v in lecture.views:
        if not v.page_url:
            raise Refus(f"Vue {v.view} : il manque page_url, le lien direct vers cette vue. Copiez l'adresse affichée quand la vue est ouverte.")
        if "/ark:/" in url and not v.page_url.startswith(url + "/") or urlparse(v.page_url).netloc != site or v.page_url.rstrip("/") == url:
            raise Refus(f"Vue {v.view} : page_url doit ouvrir cette vue du registre {url}, pas un autre document ni le début du registre.")
    liens = [v.page_url for v in lecture.views]
    if len(set(liens)) != len(liens):
        raise Refus("Deux vues portent le même page_url. Chaque vue a son propre lien.")


def lectures(c, lot_id):
    return c.execute("""SELECT r.*, u.name FROM readings r JOIN users u ON u.id = r.user_id
                        WHERE lot_id = %s AND NOT discarded ORDER BY r.id""", (lot_id,)).fetchall()


def trancher(user_id, bail, decisions: list[Decision]):
    """Par un agent : il lui faut une réservation, donc ne pas avoir fait l'une des lectures."""
    with tx() as c:
        l = lot_du_bail(c, user_id, bail)
        return _trancher(c, user_id, l, decisions, "arbitrage d'un agent")


def trancher_sur_le_site(user, lot_id, decisions: list[Decision]):
    exiger_validateur(user)
    with tx() as c:
        return _trancher(c, user["id"], verrouiller(c, lot_id), decisions, "arbitrage humain")


def _trancher(c, user_id, l, decisions, comment):
    if l["stage"] != "arbitration":
        raise Refus("Ce lot n'est pas en litige.")
    ops = {r["id"]: r["op"] for r in c.execute("SELECT id, op FROM differences WHERE lot_id = %s ORDER BY position", (l["id"],))}
    par_id = {d.difference: d for d in decisions}
    if set(par_id) != set(ops) or len(par_id) != len(decisions):
        raise Refus(f"Il faut une décision, et une seule, pour chacun de ces désaccords : {sorted(ops)}")
    for i, d in par_id.items():
        if d.choice not in comparaison.valeurs_permises(ops[i]):
            raise Refus(f"Désaccord {i} : choix possibles {comparaison.valeurs_permises(ops[i])}")
        if d.choice == "autre" and (not d.value or type(ops[i]["a"]) is int and not d.value.isdecimal()):
            raise Refus(f"Désaccord {i} : « autre » demande une valeur" + (" en chiffres." if type(ops[i]["a"]) is int else "."))
        c.execute("UPDATE differences SET choice = %s, value = %s, decided_by = %s WHERE id = %s", (d.choice, d.value, user_id, i))
    base = lectures(c, l["id"])[0]["payload"]
    resultat = comparaison.appliquer(base, [(ops[i], par_id[i].choice, par_id[i].value) for i in ops])
    if l["register_id"] is None:                 # une décision peut créer une incohérence : on revérifie
        try:
            resultat = Inventaire.model_validate(resultat).model_dump()
        except ValueError as e:
            raise Refus(f"L'inventaire obtenu n'est pas valable : {e}")
    valider(c, l["id"], resultat, comment, user_id)
    return dict(lot=l["id"], etape=ETAPES["validated"], message=f"{len(ops)} désaccords tranchés : lot validé.")


# --- valider ---------------------------------------------------------------------------------------

def exiger_validateur(user):
    if user["role"] not in ("admin", "validator"):
        raise Refus("Seul un validateur peut faire cela.")


def verrouiller(c, lot_id):
    l = c.execute("SELECT * FROM lots WHERE id = %s FOR UPDATE", (lot_id,)).fetchone()
    if not l:
        raise Refus("Lot inconnu.")
    return l


def valider(c, lot_id, resultat, comment, user_id):
    l = c.execute("""UPDATE lots SET stage = 'validated', indexed = false, result = %s, validated_how = %s, validated_by = %s, validated_at = now(),
                     lease_id = NULL, leased_by = NULL, leased_until = NULL WHERE id = %s RETURNING *""",
                  (Jsonb(resultat), comment, user_id, lot_id)).fetchone()
    noter(c, user_id, lot_id, "validé", comment)
    c.execute("UPDATE settings SET relink = true")
    if l["register_id"] is None:
        # après un renvoi, un registre absent du nouvel inventaire disparaît, sauf si quelqu'un l'a déjà lu ou réservé
        partis = [r["id"] for r in c.execute(
            """SELECT id FROM registers r WHERE commune = %s AND url <> ALL(%s) AND NOT EXISTS (
                 SELECT 1 FROM lots l JOIN events e ON e.lot_id = l.id WHERE l.register_id = r.id)""",
            (l["commune"], [r["url"] for r in resultat["registers"]]))]
        c.execute("DELETE FROM lots WHERE register_id = ANY(%s)", (partis,))
        c.execute("DELETE FROM registers WHERE id = ANY(%s)", (partis,))
        for r in resultat["registers"]:
            reg = c.execute("""INSERT INTO registers (commune, url, kind, title, year_from, year_to, n_views, credit)
                               VALUES (%(commune)s, %(url)s, %(kind)s, %(title)s, %(year_from)s, %(year_to)s, %(n_views)s, %(credit)s)
                               ON CONFLICT (commune, url) DO UPDATE SET kind = excluded.kind, year_from = excluded.year_from,
                                 year_to = excluded.year_to, n_views = greatest(registers.n_views, excluded.n_views),
                                 credit = CASE WHEN registers.credit = '' THEN excluded.credit ELSE registers.credit END
                               RETURNING *""", {**r, "commune": l["commune"]}).fetchone()
            decouper(c, reg)


def decouper(c, reg):
    """Crée les lots des vues qui n'en ont pas encore."""
    debut = c.execute("SELECT coalesce(max(view_to), 0) + 1 n FROM lots WHERE register_id = %s", (reg["id"],)).fetchone()["n"]
    pas = VUES_PAR_LOT[reg["kind"]]
    c.cursor().executemany("INSERT INTO lots (commune, register_id, view_from, view_to) VALUES (%s, %s, %s, %s)",
                           [(reg["commune"], reg["id"], v, min(v + pas - 1, reg["n_views"])) for v in range(debut, reg["n_views"] + 1, pas)])


def valider_a_la_main(user, lot_id):
    """Un humain a comparé l'unique lecture à l'image : elle est validée sans seconde lecture."""
    exiger_validateur(user)
    with tx() as c:
        l = verrouiller(c, lot_id)
        if l["stage"] != "second_reading":
            raise Refus("Ce lot n'attend pas de contrôle.")
        valider(c, lot_id, lectures(c, lot_id)[0]["payload"], "contrôle humain", user["id"])


def renvoyer(user, lot_id, raison):
    """Remet un lot à lire. Les lectures écartées restent dans l'historique."""
    exiger_validateur(user)
    if not raison.strip():
        raise Refus("Indiquez pourquoi ce lot est à refaire.")
    with tx() as c:
        l = verrouiller(c, lot_id)
        if l["stage"] == "reading":
            raise Refus("Ce lot est déjà à lire.")
        c.execute("UPDATE readings SET discarded = true WHERE lot_id = %s", (lot_id,))
        c.execute("DELETE FROM differences WHERE lot_id = %s", (lot_id,))
        c.execute("""UPDATE lots SET stage = 'reading', indexed = false, result = NULL, validated_how = NULL, validated_by = NULL, validated_at = NULL,
                     lease_id = NULL, leased_by = NULL, leased_until = NULL WHERE id = %s""", (lot_id,))
        noter(c, user["id"], lot_id, "renvoyé", raison[:500])
        c.execute("UPDATE settings SET relink = true")
