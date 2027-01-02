"""Démêlage : des lots validés aux personnes.

    lot validé -> mentions -> règles -> lien accepté                        si les preuves suffisent
                                     -> lien ouvert -> avis de deux agents -> accepté, rejeté ou indécidable
                                                    -> relecture d'un champ -> confirmé ou corrigé, puis retour aux avis
    personnes = mentions réunies par les liens acceptés. Recalculées, jamais saisies.

Un agent qui démêle ne rouvre pas les registres : il travaille sur les mentions, et demande une relecture quand il doute.
"""
import logging
import re
import statistics
import threading
import uuid
from collections import Counter, defaultdict

from psycopg.types.json import Jsonb

from . import comparaison, regles, travail
from .db import tx
from .formats import CHAMPS_FICHE, Lecture
from .travail import BAIL_MINUTES, Refus

LIENS_PAR_LOT = 10
IDENTITE = ("surname", "given", "sex", "age", "birth_date", "birth_place", "occupation", "deceased")
VERDICTS = {"meme": "même personne", "different": "personnes différentes", "indecidable": "indécidable"}
ETATS = {"open": "à démêler", "waiting": "en attente d'une relecture", "accepted": "accepté", "rejected": "rejeté", "undecided": "indécidable"}
ETATS_PERSONNE = {"etablie": "Fiche établie", "partielle": "Contrôle partiel", "a_verifier": "À vérifier", "a_confirmer": "Identité à confirmer"}
LIBRE = "(leased_until IS NULL OR leased_until <= now())"
journal = logging.getLogger("uvicorn.error")


# --- des lots aux mentions -------------------------------------------------------------------------

def naissance(p, date):
    """Année de naissance : écrite, ou déduite de l'âge. « 8 mois » au printemps 1901 donne 1900."""
    if p["birth_date"]:
        return int(p["birth_date"][:4])
    age = re.match(r"\s*(\d+)\s*(\w*)", p["age"])
    if not age or not date:
        return None
    n, unite = int(age[1]), age[2][:1].lower()
    return int(date[:4]) - ((n + 9) // 12 if unite == "m" else 0 if unite in ("j", "s") else n)


def recherche(p):
    return regles.norme(f"{p['given']} {p['surname']}")


def indexer_lot(c, lot):
    if lot["stage"] != "validated":
        c.execute("UPDATE records SET active = false WHERE lot_id = %s", (lot["id"],))
        return []
    return indexer(c, lot["register_id"], lot["commune"], lot["id"], lot["result"]["views"],       # remplace aussi un extrait importé
                   "view BETWEEN %s AND %s", (lot["view_from"], lot["view_to"]))


def indexer_extrait(c, x):
    """Une vue déjà prise en charge par un lot n'est plus touchée par l'import."""
    faites = {r["view"] for r in c.execute("""SELECT DISTINCT view FROM records WHERE register_id = %(r)s AND lot_id IS NOT NULL
        UNION SELECT generate_series(view_from, view_to) FROM lots WHERE register_id = %(r)s AND stage = 'validated'""", {"r": x["register_id"]})}
    return indexer(c, x["register_id"], x["commune"], None, [v for v in x["payload"]["views"] if v["view"] not in faites], "lot_id IS NULL", ())


def indexer(c, registre, commune, lot_id, vues, ou, params):
    """Recopie des vues en mentions. Une mention déjà connue garde son numéro, donc ses liens.
    Rend les mentions dont l'identité a changé."""
    anciens, changees = defaultdict(list), []
    for r in c.execute(f"SELECT * FROM records WHERE register_id = %s AND {ou} ORDER BY view, position", (registre, *params)).fetchall():
        r["mentions"] = c.execute("SELECT * FROM mentions WHERE record_id = %s ORDER BY position", (r["id"],)).fetchall()
        anciens[r["view"]].append(r)
    for v in vues:
        avant = anciens.pop(v["view"], [])
        for i, j in comparaison.aligner([r["data"] for r in avant], v["records"], comparaison.sim_fiche, 0.45):
            if j is None:
                c.execute("DELETE FROM records WHERE id = %s", (avant[i]["id"],))
                continue
            f, vieux = v["records"][j], avant[i] if i is not None else None
            valeurs = (registre, lot_id, commune, v["view"], j, v["page_url"], f["type"], f["date"], Jsonb(f))
            if vieux:
                rid = vieux["id"]
                c.execute("""UPDATE records SET register_id = %s, lot_id = %s, commune = %s, view = %s, position = %s, page_url = %s, type = %s, date = %s, data = %s, active = true
                             WHERE id = %s""", (*valeurs, rid))
            else:
                rid = c.execute("""INSERT INTO records (register_id, lot_id, commune, view, position, page_url, type, date, data)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""", valeurs).fetchone()["id"]
            changees += indexer_personnes(c, rid, f, vieux)
    for reste in anciens.values():
        c.execute("DELETE FROM records WHERE id = ANY(%s)", ([r["id"] for r in reste],))
    return changees


def indexer_personnes(c, rid, f, vieux):
    ids, changees, avant = {}, [], vieux["mentions"] if vieux else []
    for i, j in comparaison.aligner([m["data"] for m in avant], f["persons"], comparaison.sim_personne, 0.4):
        if j is None:
            c.execute("DELETE FROM mentions WHERE id = %s", (avant[i]["id"],))
            continue
        p = f["persons"][j]
        valeurs = (j, Jsonb(p), naissance(p, f["date"]), recherche(p))
        if i is None:
            ids[p["ref"]] = c.execute("""INSERT INTO mentions (position, data, birth_year, search, record_id) VALUES (%s, %s, %s, %s, %s)
                                         RETURNING id""", (*valeurs, rid)).fetchone()["id"]
            continue
        m = avant[i]
        ids[p["ref"]] = m["id"]
        c.execute("UPDATE mentions SET position = %s, data = %s, birth_year = %s, search = %s WHERE id = %s", (*valeurs, m["id"]))
        if valeurs[2] != m["birth_year"] or any(comparaison.norme(p[k]) != comparaison.norme(m["data"][k]) for k in IDENTITE):
            changees.append(m["id"])
    parente = {(ids[r["a"]], ids[r["b"]], r["type"]) for r in f["relations"]}
    if vieux:
        ancienne = {(r["a"], r["b"], r["type"]) for r in c.execute(
            "SELECT a, b, type FROM relations WHERE a = ANY(%s) AND NOT derived", ([m["id"] for m in avant],))}
        changees += [x for a, b, _ in parente ^ ancienne for x in (a, b)]
        c.execute("DELETE FROM relations WHERE a = ANY(%s) OR b = ANY(%s)", ([m["id"] for m in avant],) * 2)
    c.cursor().executemany("INSERT INTO relations (a, b, type, wording) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                           [(ids[r["a"]], ids[r["b"]], r["type"], r["wording"]) for r in f["relations"]])
    return changees


def relier_menages_coupes(c):
    """Un ménage à cheval sur deux vues : « fils », « fille », « enfant », « femme » ou « épouse » en haut de page se rapporte au chef, resté sur la page d'avant.
    Seuls ces mots exacts comptent."""
    c.execute("DELETE FROM relations WHERE derived")
    par_vue = defaultdict(list)
    for r in c.execute("""SELECT r.id, r.view, r.register_id, r.data FROM records r
                          WHERE r.active AND r.type = 'household' ORDER BY r.position"""):
        par_vue[r["register_id"], r["view"]].append(r)
    for (registre, vue), fiches in sorted(par_vue.items()):
        suite, debut = fiches[0], par_vue.get((registre, vue - 1), [None])[-1]
        if not (suite["data"]["starts_previous_view"] and debut and debut["data"]["continues_next_view"]):
            continue
        chef = debut["chef"] if "chef" in debut else (c.execute(
            "SELECT id FROM mentions WHERE record_id = %s ORDER BY position LIMIT 1", (debut["id"],)).fetchone() or {}).get("id")
        if not chef:
            continue
        if len(fiches) == 1:
            suite["chef"] = chef                     # ménage de trois pages
        for m in c.execute("SELECT id, data FROM mentions WHERE record_id = %s", (suite["id"],)).fetchall():
            mots = m["data"]["mention"] or m["data"]["role"]
            k = re.fullmatch(r"(?:(?:son|sa|leur) )?(?:(fils|fille|enfant)|femme|epouse)", regles.norme(mots))
            if k:
                c.execute("INSERT INTO relations (a, b, type, wording, derived) VALUES (%s, %s, %s, %s, true) ON CONFLICT DO NOTHING",
                          (m["id"], chef, "child_of" if k[1] else "spouse_of", mots))


def importer(c, d):
    """d : {register: {url, kind, commune, credit}, reader, note, lecture}. Un nouvel import du même registre remplace le précédent."""
    g, lecture = d["register"], Lecture.model_validate(d["lecture"])
    lecture.views.sort(key=lambda v: v.view)
    if len({v.view for v in lecture.views}) != len(lecture.views):
        raise Refus(f"{g['url']} : une vue figure deux fois.")
    (code,) = travail.trouver_communes(c, [g["commune"]])
    annees = [int(f.date[:4]) for v in lecture.views for f in v.records if f.date]
    r = c.execute("SELECT id, url FROM registers WHERE commune = %s AND url = %s", (code, g["url"])).fetchone() or c.execute(
        """INSERT INTO registers (commune, url, kind, title, year_from, year_to, credit) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id, url""",
        (code, g["url"], g["kind"], g.get("title") or f"{travail.GENRES[g['kind']].capitalize()} de {g['commune']}",
         min(annees, default=None), max(annees, default=None), g.get("credit", ""))).fetchone()
    travail.verifier_liens(c, {"register_id": r["id"]}, lecture)
    c.execute("""INSERT INTO extracts (register_id, payload, reader, note) VALUES (%s, %s, %s, %s) ON CONFLICT (register_id)
                 DO UPDATE SET payload = excluded.payload, reader = excluded.reader, note = excluded.note, indexed = false, imported_at = now()""",
              (r["id"], Jsonb(lecture.model_dump()), str(d.get("reader", ""))[:200], str(d.get("note", ""))[:500]))
    a_recalculer(c)
    return sum(len(v.records) for v in lecture.views), sum(len(f.persons) for v in lecture.views for f in v.records)


# --- calcul des liens et des personnes -------------------------------------------------------------

AGE_MIN_PARENT = 14


def parentes_contredites(M, personne, relations):
    """Un recensement range un petit-fils ou l'enfant d'un premier lit parmi les enfants du chef. Les actes et les âges le disent.
    Rend [(a, b, motif)] ; le texte du registre, lui, ne change pas."""
    actes, tous, annees, out = defaultdict(set), defaultdict(set), defaultdict(list), []
    for i, m in M.items():
        if m["naissance"]:
            annees[personne[i]].append(m["naissance"])
    enfants = [(a, b) for a, t, b in relations if t == "child_of"]
    for a, b in enfants:
        tous[personne[a]].add(personne[b])
        if M[a]["genre"] != "household":
            actes[personne[a]].add(personne[b])
    for a, b in enfants:
        e, p = personne[a], personne[b]
        if M[a]["genre"] != "household" or p in actes[e]:
            continue
        if any(p in tous[x] for x in actes[e]):
            out.append((a, b, "grand-parent"))
        elif M[b]["sex"] == "F" and M[b]["proches"]["spouse"] and annees[e] and annees[p] and min(annees[e]) - min(annees[p]) < AGE_MIN_PARENT:
            out.append((a, b, "beau-parent"))
    return out


def calculer():
    """Met à jour mentions, liens et personnes. Un seul calcul à la fois."""
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(815)")
        changees = []
        for lot in c.execute("SELECT * FROM lots WHERE NOT indexed AND register_id IS NOT NULL ORDER BY id").fetchall():
            changees += indexer_lot(c, lot)
            c.execute("UPDATE lots SET indexed = true WHERE id = %s", (lot["id"],))
        for x in c.execute("SELECT x.*, r.commune FROM extracts x JOIN registers r ON r.id = x.register_id WHERE NOT indexed ORDER BY x.id").fetchall():
            changees += indexer_extrait(c, x)
            c.execute("UPDATE extracts SET indexed = true WHERE id = %s", (x["id"],))
        if changees:
            a_revoir = [l["id"] for l in c.execute(
                """UPDATE links SET status = 'open', decided_by = 'rules', user_id = NULL, updated_at = now(),
                     evidence = evidence || '["transcription corrigée depuis le dernier avis : à revérifier"]'::jsonb
                   WHERE NOT auto AND status <> 'waiting' AND (a = ANY(%(m)s) OR b = ANY(%(m)s)) RETURNING id""", {"m": changees})]
            c.execute("UPDATE judgements SET discarded = true WHERE link_id = ANY(%s)", (a_revoir,))
        c.execute("""UPDATE links l SET status = 'open' WHERE status = 'waiting'
                     AND NOT EXISTS (SELECT 1 FROM rereads x WHERE l.id = ANY(x.links) AND x.status IN ('open', 'disputed'))""")
        relier_menages_coupes(c)
        M = {}
        for m in c.execute("""SELECT m.id, m.record_id, m.data, m.birth_year, r.type, r.date, r.commune FROM mentions m
                              JOIN records r ON r.id = m.record_id WHERE r.active"""):
            p = m["data"]
            M[m["id"]] = dict(acte=m["record_id"], genre=m["type"], date=m["date"], commune=m["commune"], naissance=m["birth_year"],
                              **{k: p[k] for k in ("surname", "given", "sex", "birth_date", "birth_place", "occupation", "deceased")})
        relations = [(r["a"], r["type"], r["b"]) for r in c.execute("SELECT a, b, type FROM relations") if r["a"] in M and r["b"] in M]
        regles.completer(M, relations)
        voisines = {r["code"]: {r["code"], *r["neighbours"]} for r in c.execute("SELECT code, neighbours FROM communes")}
        proches = lambda a, b: b["commune"] in voisines[a["commune"]] or a["commune"] in voisines[b["commune"]]
        juges = {(l["a"], l["b"]): l for l in c.execute("SELECT * FROM links WHERE NOT auto") if l["a"] in M and l["b"] in M}
        R = regles.rapprocher(M, {p: l["status"] for p, l in juges.items()}, proches)

        ecart = lambda a, b: regles.ecart_naissance(M[a]["naissance"], M[b]["naissance"])
        liens = [(a, b, l["status"] == "accepted", (regles.RANG_DECISION[l["decided_by"]], -l["score"]), ecart(a, b))
                 for (a, b), l in juges.items() if l["status"] in ("accepted", "rejected")]
        liens += [(a, b, True, (regles.RANG_DECISION["rules"], -r[0]), ecart(a, b))
                  for (a, b), r in R.items() if r[2] == "accepted"]
        personne, conflits = regles.regrouper(M, liens)

        cur = c.cursor()
        c.execute("CREATE TEMP TABLE calcul (a bigint, b bigint, score int, evidence jsonb, status text, PRIMARY KEY (a, b)) ON COMMIT DROP")
        cur.executemany("INSERT INTO calcul VALUES (%s, %s, %s, %s, %s)",
                        [(a, b, n, Jsonb(e + ["incompatible avec d'autres liens"] * ((a, b) in conflits)), "open" if (a, b) in conflits else s)
                         for (a, b), (n, e, s) in R.items()])
        c.execute(f"""DELETE FROM links l WHERE auto AND {LIBRE} AND NOT EXISTS (SELECT 1 FROM calcul k WHERE k.a = l.a AND k.b = l.b)""")
        c.execute("""INSERT INTO links (a, b, score, evidence, status) SELECT a, b, score, evidence, status FROM calcul
                     ON CONFLICT (a, b) DO UPDATE SET score = excluded.score, evidence = excluded.evidence, status = excluded.status, updated_at = now()
                     WHERE links.auto AND (links.leased_until IS NULL OR links.leased_until <= now())
                       AND (links.score, links.evidence, links.status) IS DISTINCT FROM (excluded.score, excluded.evidence, excluded.status)""")
        c.execute("UPDATE links SET conflict = (id = ANY(%(i)s)) WHERE conflict <> (id = ANY(%(i)s))",
                  {"i": [juges[p]["id"] for p in conflits if p in juges]})
        c.execute("UPDATE relations SET aside = '' WHERE aside <> ''")
        cur.executemany("UPDATE relations SET aside = %s WHERE a = %s AND b = %s AND type = 'child_of'",
                        [(motif, a, b) for a, b, motif in parentes_contredites(M, personne, relations)])
        c.execute("CREATE TEMP TABLE qui (mention bigint PRIMARY KEY, person bigint) ON COMMIT DROP")
        with cur.copy("COPY qui FROM STDIN") as copie:
            for x in personne.items():
                copie.write_row(x)
        c.execute("UPDATE mentions m SET person = q.person FROM qui q WHERE q.mention = m.id AND m.person IS DISTINCT FROM q.person")
        c.execute("UPDATE mentions m SET person = NULL WHERE person IS NOT NULL AND NOT EXISTS (SELECT 1 FROM qui WHERE mention = m.id)")


def calculer_si_besoin():
    with tx() as c:                                  # noté avant le calcul : ce qui arrive pendant en déclenchera un autre
        if not c.execute("UPDATE settings SET relink = false WHERE relink RETURNING 1").fetchone():
            return False
    try:
        calculer()
    except Exception:
        with tx() as c:
            c.execute("UPDATE settings SET relink = true")
        raise
    return True


def en_fond(arret: threading.Event, secondes=5):
    """Recalcule dès que quelque chose a changé, sans faire attendre les agents."""
    while not arret.is_set():
        pause = secondes
        try:
            calculer_si_besoin()
        except Exception:
            journal.exception("Calcul des liens impossible, nouvel essai dans une minute")
            pause = 60
        arret.wait(pause)


def a_recalculer(c):
    c.execute("UPDATE settings SET relink = true")


# --- présenter une mention, une personne -----------------------------------------------------------

def cartes(c, ids):
    """Ce qu'il faut savoir d'une mention pour juger sans rouvrir le registre, et le lien exact pour le rouvrir."""
    ids = list(set(ids))
    out = {}
    for m in c.execute("""SELECT m.*, r.view, r.page_url, r.type, r.date, r.commune, r.active, r.lot_id, r.data AS fiche,
                            co.name AS commune_nom, g.title, g.credit
                          FROM mentions m JOIN records r ON r.id = m.record_id JOIN communes co ON co.code = r.commune
                          JOIN registers g ON g.id = r.register_id WHERE m.id = ANY(%s)""", (ids,)).fetchall():
        p, f = m["data"], m["fiche"]
        out[m["id"]] = dict(
            mention=m["id"], personne=m["person"], nom=comparaison.nom(p), sexe=p["sex"], age=p["age"], naissance=p["birth_date"] or (
                f"vers {m['birth_year']}" if m["birth_year"] else ""), annee=m["birth_year"], lieu_naissance=p["birth_place"], metier=p["occupation"],
            domicile=p["residence"], dans_l_acte=p["mention"] or p["role"], decede=p["deceased"], douteux=[*p["uncertain"], *f.get("uncertain", [])], famille=[],
            source=dict(type=m["type"], document="recensement" if m["type"] == "household" else comparaison.TYPES[m["type"]], date=m["date"], commune=m["commune_nom"], registre=m["title"], credit=m["credit"],
                        repere=comparaison.repere(f, m["view"], p.get("line", "")), lien=m["page_url"], lot=m["lot_id"], controle="contrôlée" if m["lot_id"] else "lue une seule fois, pas encore contrôlée"))
    for r in c.execute("""SELECT x.*, a.data AS pa, b.data AS pb FROM relations x JOIN mentions a ON a.id = x.a JOIN mentions b ON b.id = x.b
                          WHERE x.a = ANY(%(i)s) OR x.b = ANY(%(i)s) ORDER BY x.type, x.a""", {"i": ids}):
        phrase = f"{comparaison.nom(r['pa'])} {comparaison.LIENS[r['type']]} {comparaison.nom(r['pb'])}"
        for x in {r["a"], r["b"]} & set(out):
            out[x]["famille"].append(phrase)
    return out


def annee_retenue(cs):
    """Une date exacte d'abord, sinon l'année médiane. Rend (texte, année)."""
    exactes = Counter(x["naissance"] for x in cs if len(x["naissance"]) == 10 and x["naissance"][4] == "-")
    if exactes:
        d = exactes.most_common(1)[0][0]
        return d, int(d[:4])
    annees = [x["annee"] for x in cs if x["annee"]]
    if not annees:
        return "", None
    a = statistics.median_low(annees)
    return f"vers {a}", a


def etat_personne(cs, nb_doutes=0):
    """État de validation d'une personne, déduit de ses documents et de ses liens douteux. Aucune saisie : tout est recalculé."""
    controles = sum(1 for x in cs if x["source"]["lot"])
    douteux = sum(1 for x in cs if x["douteux"])
    _, annee = annee_retenue(cs)
    desaccord = bool(annee and any(x["annee"] and abs(x["annee"] - annee) > regles.ECART_MAX for x in cs))
    alertes = []
    if nb_doutes:
        alertes.append(f"{nb_doutes} lien{'s' if nb_doutes > 1 else ''} douteux à démêler : cette fiche peut encore fusionner ou se scinder")
    if controles < len(cs):
        alertes.append(f"{len(cs) - controles} document{'s' if len(cs) - controles > 1 else ''} en lecture unique, pas encore contrôlé{'s' if len(cs) - controles > 1 else ''}")
    if douteux:
        alertes.append(f"lecture douteuse sur {douteux} document{'s' if douteux > 1 else ''}")
    if desaccord:
        alertes.append("années de naissance en désaccord entre les documents")
    etat = "a_confirmer" if nb_doutes else "partielle" if controles < len(cs) else "a_verifier" if (douteux or desaccord) else "etablie"
    return dict(etat=etat, controles=controles, non_controles=len(cs) - controles, douteux=douteux, desaccord=desaccord, doutes=nb_doutes, alertes=alertes)


def fiche(mention):
    """Une personne : chaque fait avec ses sources, et les contradictions gardées telles quelles."""
    with tx() as c:
        m = c.execute("SELECT person FROM mentions WHERE id = %s", (mention,)).fetchone()
        if not m or not m["person"]:
            raise Refus("Personne inconnue, ou dont l'acte est en cours de relecture.")
        ids = [r["id"] for r in c.execute("SELECT id FROM mentions WHERE person = %s", (m["person"],))]
        cs = sorted(cartes(c, ids).values(), key=lambda x: (x["source"]["date"], x["mention"]))
        for n, x in enumerate(cs, 1):
            x["n"] = n
        par_mention = {x["mention"]: x["n"] for x in cs}
        faits = {}
        for cle, titre in (("nom", "Noms écrits"), ("naissance", "Naissance"), ("lieu_naissance", "Lieu de naissance"), ("metier", "Métiers"), ("domicile", "Domiciles")):
            groupes = defaultdict(list)
            for x in cs:
                if x[cle]:
                    groupes[x[cle]].append(x["n"])
            if groupes:
                faits[titre] = [dict(valeur=v, sources=s) for v, s in groupes.items()]
        texte, annee = annee_retenue(cs)
        for x in faits.get("Naissance", []):
            a = next(y["annee"] for y in cs if y["n"] == x["sources"][0])
            x["desaccord"] = bool(annee and a and abs(a - annee) > regles.ECART_MAX)
        famille = parente(c, [m["person"]], par_mention)
        liens = c.execute("""SELECT l.*, x.person AS pa, y.person AS pb FROM links l JOIN mentions x ON x.id = l.a JOIN mentions y ON y.id = l.b
                             WHERE (l.a = ANY(%(i)s) OR l.b = ANY(%(i)s)) AND x.person IS NOT NULL AND y.person IS NOT NULL ORDER BY l.score DESC""", {"i": ids}).fetchall()
        autres = cartes(c, [x for l in liens for x in (l["a"], l["b"]) if x not in par_mention])
        doutes = []
        for l in liens:
            if l["pa"] != l["pb"] and (l["status"] in ("open", "waiting", "undecided") or l["conflict"]):
                ici, la = (l["a"], l["b"]) if l["a"] in par_mention else (l["b"], l["a"])
                doutes.append(dict(lien=l["id"], etat=ETATS[l["status"]], source=par_mention[ici], autre=autres[la], preuves=l["evidence"]))
        validation = etat_personne(cs, len(doutes)) | dict(
            docs_douteux=[x["n"] for x in cs if x["douteux"]], docs_non_controles=[x["n"] for x in cs if not x["source"]["lot"]])
        asc, desc = ascendance(c, m["person"]), descendance(c, m["person"])
        return dict(personne=m["person"], nom=Counter(x["nom"] for x in cs).most_common(1)[0][0], naissance=texte, documents=cs, faits=faits, famille=famille,
                    liens=[dict(lien=l["id"], a=par_mention[l["a"]], b=par_mention[l["b"]], preuves=l["evidence"], par=l["decided_by"])
                           for l in liens if l["status"] == "accepted" and l["pa"] == l["pb"]],
                    doutes=doutes, ascendance=asc, descendance=desc, validation=validation,
                    plan=plan_familial(c, m["person"], asc, desc, famille))


def affichage(x):
    """Forme commune d'affichage d'une fiche membre : mêmes clés que publication.affichage.
    Les documents deviennent {n, titre, date, commune, nom, detail, repere, lien, source_libelle, controle, douteux, personnes}."""
    docs = []
    for d in x["documents"]:
        s = d["source"]
        detail = ", ".join(v for v in (d["dans_l_acte"], f"{d['age']} ans" if d["age"] and d["age"].isdecimal() else d["age"], d["metier"]) if v)
        docs.append(dict(n=d["n"], titre=s["document"], date=s["date"], commune=s["commune"], nom=d["nom"], detail=detail,
                         repere=s["repere"], lien=s["lien"], source_libelle=s["registre"] + (f". {s['credit']}" if s["credit"] else ""),
                         controle=bool(s["lot"]), douteux=d["douteux"], personnes=None))
    for gs in x["famille"].values():
        for g in gs:
            g.setdefault("url", f"/personne/{g['personne']}")
    return x | {"public": False, "documents": docs}


def resume_personnes(c, ids):
    gens = defaultdict(list)
    lignes = c.execute("SELECT id, person FROM mentions WHERE person = ANY(%s) ORDER BY id", (list(ids),)).fetchall()
    cs = cartes(c, [r["id"] for r in lignes])
    for r in lignes:
        gens[r["person"]].append(cs[r["id"]])
    doutes = Counter()
    if gens:
        vus = set()
        for l in c.execute("""SELECT l.id, l.status, l.conflict, x.person AS pa, y.person AS pb FROM links l
                              JOIN mentions x ON x.id = l.a JOIN mentions y ON y.id = l.b
                              WHERE (x.person = ANY(%(p)s) OR y.person = ANY(%(p)s)) AND x.person IS NOT NULL AND y.person IS NOT NULL""", {"p": list(gens)}):
            if l["pa"] != l["pb"] and (l["status"] in ("open", "waiting", "undecided") or l["conflict"]):
                for p in {l["pa"], l["pb"]} & set(gens):
                    if (l["id"], p) not in vus:
                        vus.add((l["id"], p)); doutes[p] += 1
    out = {}
    for p, xs in gens.items():
        texte, annee = annee_retenue(xs)
        metiers = Counter(x["metier"] for x in xs if x["metier"])
        lieux = Counter(x["lieu_naissance"] for x in xs if x["lieu_naissance"])
        out[p] = dict(personne=p, nom=Counter(x["nom"] for x in xs).most_common(1)[0][0], naissance=texte, annee=annee, documents=len(xs),
                      communes=sorted({x["source"]["commune"] for x in xs}), metier=metiers.most_common(1)[0][0] if metiers else "",
                      lieu_naissance=lieux.most_common(1)[0][0] if lieux else "", decede=any(x["decede"] for x in xs),
                      **etat_personne(xs, doutes[p]))
    return out


def parente(c, personnes, numeros=None):
    """Proches d'une personne, avec les documents qui le disent."""
    liens = defaultdict(lambda: defaultdict(set))
    for r in c.execute("""SELECT coalesce(nullif(r.aside, ''), r.type) AS type, a.id AS ma, b.id AS mb, a.person AS pa, b.person AS pb FROM relations r
                          JOIN mentions a ON a.id = r.a JOIN mentions b ON b.id = r.b
                          WHERE (a.person = ANY(%(p)s) OR b.person = ANY(%(p)s)) AND a.person <> b.person""", {"p": personnes}):
        direct = r["pa"] in personnes
        titre = {"child_of": ("Parents", "Enfants"), "spouse_of": ("Conjoints",) * 2, "sibling_of": ("Frères et sœurs",) * 2,
                 "stepchild_of": ("Beaux-parents", "Enfants du conjoint"), "beau-parent": ("Beaux-parents", "Enfants du conjoint"),
                 "grand-parent": ("Grands-parents", "Petits-enfants"), "other_kin_of": ("Autres parents",) * 2}.get(r["type"])
        if titre:
            liens[titre[0 if direct else 1]][r["pb"] if direct else r["pa"]].add(r["ma"] if direct else r["mb"])
    parents = list(liens["Parents"])
    for r in c.execute("""SELECT DISTINCT a.person AS p, b.person AS q FROM relations r JOIN mentions a ON a.id = r.a JOIN mentions b ON b.id = r.b
                          WHERE r.type = 'child_of' AND r.aside = '' AND b.person = ANY(%s) AND a.person <> ALL(%s)""", (parents, personnes)):
        if r["p"] not in parents:
            liens["Frères et sœurs"][r["p"]]                     # même père ou même mère : déduit, sans document propre
    gens = resume_personnes(c, {p for g in liens.values() for p in g})
    communs = {}                                     # frères et sœurs : quel parent est partagé (père, mère, ou les deux)
    if liens["Frères et sœurs"]:
        par_enfant = defaultdict(set)
        for r in c.execute("""SELECT DISTINCT a.person AS e, b.person AS p FROM relations r JOIN mentions a ON a.id = r.a JOIN mentions b ON b.id = r.b
                              WHERE r.type = 'child_of' AND r.aside = '' AND a.person = ANY(%s)""", (list(personnes) + list(liens["Frères et sœurs"]),)):
            par_enfant[r["e"]].add(r["p"])
        racines = set().union(*(par_enfant[p] for p in personnes)) if personnes else set()
        communs = {p: sorted(gens[q]["nom"] for q in racines & par_enfant[p] if q in gens) for p in liens["Frères et sœurs"]}
    ordre = ("Parents", "Beaux-parents", "Grands-parents", "Conjoints", "Enfants", "Enfants du conjoint", "Petits-enfants", "Frères et sœurs", "Autres parents")
    return {t: sorted(({**gens[p], "sources": sorted((numeros or {}).get(x, 0) for x in s),
                         **({"parents_communs": communs.get(p, []), "deduit": not s} if t == "Frères et sœurs" else {})} for p, s in liens[t].items()),
                      key=lambda x: (x["annee"] or 9999, x["nom"])) for t in ordre if liens[t]}


def ascendance(c, personne, generations=4):
    parents, niveau, vus = {}, [personne], {personne}
    for _ in range(generations):
        suivant = []
        for r in c.execute("""SELECT DISTINCT a.person AS e, b.person AS p FROM relations r JOIN mentions a ON a.id = r.a JOIN mentions b ON b.id = r.b
                              WHERE r.type = 'child_of' AND r.aside = '' AND a.person = ANY(%s) AND b.person IS NOT NULL ORDER BY 1, 2""", (niveau,)):
            if r["p"] not in vus:                                # une boucle signale un lien faux : on ne tourne pas dedans
                vus.add(r["p"]); suivant.append(r["p"]); parents.setdefault(r["e"], []).append(r["p"])
        niveau = suivant
    gens = resume_personnes(c, vus)
    arbre = lambda p: {**gens[p], "parents": [arbre(q) for q in sorted(parents.get(p, []), key=lambda q: (gens[q]["annee"] or 9999, gens[q]["nom"]))]}
    return arbre(personne)["parents"]


def descendance(c, personne, generations=3):
    """Enfants, petits-enfants, arrière-petits-enfants : même forme que l'ascendance, dans l'autre sens."""
    enfants, niveau, vus = {}, [personne], {personne}
    for _ in range(generations):
        suivant = []
        for r in c.execute("""SELECT DISTINCT a.person AS e, b.person AS p FROM relations r JOIN mentions a ON a.id = r.a JOIN mentions b ON b.id = r.b
                              WHERE r.type = 'child_of' AND r.aside = '' AND b.person = ANY(%s) AND a.person IS NOT NULL ORDER BY 1, 2""", (niveau,)):
            if r["e"] not in vus:
                vus.add(r["e"]); suivant.append(r["e"]); enfants.setdefault(r["p"], []).append(r["e"])
        niveau = suivant
    gens = resume_personnes(c, vus)
    arbre = lambda p: {**gens[p], "enfants": [arbre(q) for q in sorted(enfants.get(p, []), key=lambda q: (gens[q]["annee"] or 9999, gens[q]["nom"]))]}
    return arbre(personne)["enfants"]


def _chaine_ascendante(g):
    """Outline de haut en bas : l'ancêtre le plus haut d'abord, en suivant la première ligne de parents à chaque génération."""
    if not g["parents"]:
        return {**g, "lien": "ascendant", "suite": [], "url": f"/personne/{g['personne']}"}
    haut = _chaine_ascendante(g["parents"][0])
    n = haut
    while n["suite"]:
        n = n["suite"][0]
    n["suite"] = [{**g, "lien": "ascendant", "suite": [], "url": f"/personne/{g['personne']}"}]
    return haut


def _plan_descendant(g, profondeur=0):
    return {**g, "lien": ("enfant", "petit-enfant", "arrière-petit-enfant")[min(profondeur, 2)],
            "url": f"/personne/{g['personne']}",
            "suite": [_plan_descendant(e, profondeur + 1) for e in g["enfants"]]}


def plan_familial(c, personne, ascendance, descendance, famille):
    """Plan compact de la console : tronc ascendant, personne, fratrie au même niveau, descendants dessous.
    Les autres parents directs figurent comme branches séparées, faute de place sur le tronc."""
    centre = resume_personnes(c, [personne])[personne] | {"centre": True, "lien": "personne affichée",
                                                          "url": f"/personne/{personne}",
                                                          "suite": [_plan_descendant(e) for e in descendance]}
    fratrie = [{**g, "lien": "frère ou sœur", "suite": [], "url": f"/personne/{g['personne']}"} for g in famille.get("Frères et sœurs", [])]
    if not ascendance:
        return [centre, *fratrie]
    tronc = _chaine_ascendante(ascendance[0])
    n = tronc
    while n["suite"]:
        n = n["suite"][0]
    n["suite"] = [centre, *fratrie]
    return [tronc, *[{**g, "lien": "ascendant", "suite": [], "url": f"/personne/{g['personne']}"} for g in ascendance[1:]]]


def chercher(texte, communes=None, limite=100):
    mots = regles.norme(texte).split()
    if not mots and not communes:
        raise Refus("Donnez un nom, un prénom ou une commune.")
    with tx() as c:
        codes = travail.trouver_communes(c, communes) if communes else None
        ids = [r["person"] for r in c.execute(
            """SELECT m.person, min(split_part(m.search, ' ', -1)) AS n FROM mentions m JOIN records r ON r.id = m.record_id
               WHERE m.person IS NOT NULL AND m.search LIKE ALL(%s) AND (%s::text[] IS NULL OR r.commune = ANY(%s))
               GROUP BY m.person ORDER BY n, m.person LIMIT %s""", ([f"%{x}%" for x in mots], codes, codes, limite))]
        gens = resume_personnes(c, ids)
        return sorted(gens.values(), key=lambda x: (regles.norme(x["nom"]).split()[-1:], x["annee"] or 9999))


def bilan(c, code):
    return c.execute("""SELECT count(DISTINCT m.person) AS personnes, count(*) AS mentions,
                          (SELECT count(*) FROM links l WHERE status IN ('open', 'waiting') AND EXISTS (
                             SELECT 1 FROM mentions x JOIN records r ON r.id = x.record_id WHERE x.id IN (l.a, l.b) AND r.active AND r.commune = %(c)s)) AS liens
                        FROM mentions m JOIN records r ON r.id = m.record_id WHERE r.active AND r.commune = %(c)s""", {"c": code}).fetchone()


# --- réserver et juger -----------------------------------------------------------------------------

def prendre(user_id, communes=None, voisines=None):
    """Réserve quelques liens douteux qui se touchent : mêmes personnes, même nom de famille."""
    with tx() as c:
        travail.verifier_limite(c, user_id)
        _, z = travail.region_de(c, user_id, communes, voisines)
        q = f"""SELECT l.id, l.a, l.b, x.data->>'surname' AS nom FROM links l JOIN mentions x ON x.id = l.a JOIN records rx ON rx.id = x.record_id
                JOIN mentions y ON y.id = l.b JOIN records ry ON ry.id = y.record_id, settings s,
                LATERAL (SELECT count(*) AS n, count(*) FILTER (WHERE user_id = %(u)s) AS miens FROM judgements WHERE link_id = l.id AND NOT discarded) j
                WHERE l.status = 'open' AND (l.leased_until IS NULL OR l.leased_until <= now()) AND rx.active AND ry.active
                  AND (cardinality(%(z)s::text[]) = 0 OR rx.commune = ANY(%(z)s) OR ry.commune = ANY(%(z)s))
                  AND j.n < CASE WHEN s.agents_arbitrate THEN 3 ELSE 2 END AND (j.miens = 0 OR s.allow_same_user)
                ORDER BY {{}} j.n DESC, l.score DESC, l.id LIMIT {{}} FOR UPDATE OF l SKIP LOCKED"""
        p = {"u": user_id, "z": z}
        un = c.execute(q.format("", 1), p).fetchone()
        if not un:
            return None
        ls = c.execute(q.format("(l.a IN (%(a)s, %(b)s) OR l.b IN (%(a)s, %(b)s)) DESC, (x.data->>'surname' = %(nom)s) DESC,", LIENS_PAR_LOT),
                       {**p, "a": un["a"], "b": un["b"], "nom": un["nom"]}).fetchall()
        bail = uuid.uuid4()
        c.execute("UPDATE links SET lease_id = %s, leased_by = %s, leased_until = now() + make_interval(mins => %s) WHERE id = ANY(%s)",
                  (bail, user_id, BAIL_MINUTES, [l["id"] for l in ls]))
        return decrire(c, bail)


def decrire(c, bail):
    ls = c.execute("SELECT * FROM links WHERE lease_id = %s ORDER BY id", (bail,)).fetchall()
    cs = cartes(c, [x for l in ls for x in (l["a"], l["b"])])
    relus = defaultdict(list)
    for r in c.execute("SELECT * FROM rereads WHERE mention_id = ANY(%s) AND status <> 'open' ORDER BY id", (list(cs),)):
        relus[r["mention_id"]].append({"champ": r["field"], "resultat": {"confirmed": "relu : la transcription est exacte", "corrected": "relu et corrigé",
                                      "unreadable": "relu : illisible", "disputed": "les relectures ne concordent pas"}[r["status"]]})
    connues = defaultdict(list)                      # ce que l'on sait déjà de chaque personne, au-delà des deux mentions comparées
    gens = {x["personne"] for x in cs.values()}
    for r in c.execute("SELECT id, person FROM mentions WHERE person = ANY(%s) AND id <> ALL(%s) ORDER BY id", (list(gens), list(cs))):
        connues[r["person"]].append(r["id"])
    extra = cartes(c, [x for v in connues.values() for x in v[:8]])

    def montrer(i):
        x = cs[i]
        return {k: v for k, v in x.items() if v not in ("", [], None, False) and k != "annee"} | {
            "deja_reliee_a": [f"{y['nom']}, {y['naissance'] or 'naissance inconnue'}, {y['source']['document']} {y['source']['date']}, {y['source']['commune']}"
                              for y in (extra[k] for k in connues[x["personne"]][:8])], "relectures": relus[i]}
    return dict(travail="démêlage", bail=str(bail), expire=ls[0]["leased_until"].isoformat(timespec="minutes"),
                mentions={str(i): montrer(i) for i in cs},
                liens=[dict(lien=l["id"], a=l["a"], b=l["b"], note=l["score"], preuves=l["evidence"]) for l in ls],
                a_rendre="rendre_demelage : un verdict par lien, à partir des mentions, sans rouvrir les registres")


def uuid_de(bail):
    try:
        return uuid.UUID(str(bail))
    except ValueError:
        raise Refus("Bail inconnu. Copiez le « bail » donné par prendre_lot.")


PERDU = "Cette réservation n'existe plus : le travail a été rendu, libéré ou repris après expiration. Prenez-en un nouveau."


def rendre(user_id, bail, decisions, modele, agent):
    bail = uuid_de(bail)
    with tx() as c:
        ls = {l["id"]: l for l in c.execute("SELECT * FROM links WHERE lease_id = %s AND leased_by = %s FOR UPDATE", (bail, user_id))}
        if not ls:
            if c.execute("""SELECT 1 FROM judgements WHERE lease_id = %(b)s AND user_id = %(u)s
                            UNION SELECT 1 FROM rereads WHERE asked_lease = %(b)s AND asked_by = %(u)s""", {"b": bail, "u": user_id}).fetchone():
                return dict(message="Déjà enregistré.")
            raise Refus(PERDU)
        par_lien = {d.lien: d for d in decisions}
        if set(par_lien) != set(ls) or len(par_lien) != len(decisions):
            raise Refus(f"Il faut un verdict, et un seul, pour chacun de ces liens : {sorted(ls)}")
        bilan_ = Counter()
        for i, d in par_lien.items():
            c.execute("UPDATE links SET auto = false, lease_id = NULL, leased_by = NULL, leased_until = NULL WHERE id = %s", (i,))
            if d.verdict == "relire":
                demander(c, user_id, bail, ls[i], d.relire)
                bilan_["relecture demandée"] += 1
            else:
                c.execute("INSERT INTO judgements (link_id, user_id, agent, model, lease_id, verdict, reason) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                          (i, user_id, agent[:100], modele[:100], bail, d.verdict, d.raison))
                bilan_[ETATS[conclure(c, i)]] += 1
        a_recalculer(c)
        return dict(bilan=dict(bilan_), message="Verdicts enregistrés. Un lien « à démêler » attend encore l'avis d'une autre personne.")


def conclure(c, lien):
    """Deux avis concordants décident. À un contre un, un troisième départage."""
    n = Counter(r["verdict"] for r in c.execute("SELECT verdict FROM judgements WHERE link_id = %s AND NOT discarded", (lien,)))
    (v, k), *suite = [*n.most_common(), (None, 0)]
    if k >= 2 and k > suite[0][1]:
        statut = {"meme": "accepted", "different": "rejected", "indecidable": "undecided"}[v]
    else:
        statut = "open"
    c.execute("UPDATE links SET status = %s, decided_by = %s, user_id = NULL, updated_at = now() WHERE id = %s",
              (statut, "rules" if statut == "open" else "agents", lien))
    return statut


def proposer(user_id, a, b, verdict, raison, modele, agent):
    """Un lien que les règles n'ont pas vu, ou qu'elles ont accepté à tort. C'est un premier avis : il en faut un second."""
    a, b = regles.paire(a, b)
    with tx() as c:
        ms = c.execute("SELECT m.id, m.record_id FROM mentions m JOIN records r ON r.id = m.record_id WHERE m.id = ANY(%s) AND r.active", ([a, b],)).fetchall()
        if len(ms) != 2:
            raise Refus("Mention inconnue. Prenez les numéros donnés par chercher_personnes ou fiche_personne.")
        if ms[0]["record_id"] == ms[1]["record_id"]:
            raise Refus("Ces deux mentions sont dans le même acte ou le même ménage : ce sont deux personnes.")
        l = c.execute("""INSERT INTO links (a, b, evidence, status, auto) VALUES (%s, %s, '["proposé par un agent"]', 'open', false)
                         ON CONFLICT (a, b) DO UPDATE SET updated_at = now() RETURNING *, leased_until > now() AS pris""", (a, b)).fetchone()
        if l["decided_by"] == "human":
            raise Refus("Un validateur a déjà tranché ce lien.")
        if l["status"] == "waiting" or l["pris"]:
            raise Refus("Ce lien est déjà en cours d'examen.")
        if c.execute("SELECT 1 FROM judgements WHERE link_id = %s AND user_id = %s AND NOT discarded", (l["id"], user_id)).fetchone():
            raise Refus("Vous avez déjà donné votre avis sur ce lien.")
        if l["status"] == "accepted" and l["auto"] and verdict == "meme":
            raise Refus("Ces deux mentions sont déjà reliées.")
        c.execute("UPDATE links SET auto = false WHERE id = %s", (l["id"],))
        c.execute("INSERT INTO judgements (link_id, user_id, agent, model, verdict, reason) VALUES (%s, %s, %s, %s, %s, %s)",
                  (l["id"], user_id, agent[:100], modele[:100], verdict, raison[:500]))
        statut = conclure(c, l["id"])
        a_recalculer(c)
        return dict(lien=l["id"], etat=ETATS[statut])


def juger_sur_le_site(user, lien, verdict):
    travail.exiger_validateur(user)
    statut = {"meme": "accepted", "different": "rejected", "indecidable": "undecided"}.get(verdict)
    if not statut:
        raise Refus("Choisissez un verdict.")
    with tx() as c:
        if not c.execute("""UPDATE links SET status = %s, decided_by = 'human', user_id = %s, auto = false, updated_at = now(),
                            lease_id = NULL, leased_by = NULL, leased_until = NULL WHERE id = %s RETURNING 1""", (statut, user["id"], lien)).fetchone():
            raise Refus("Lien inconnu.")
        a_recalculer(c)


# --- relire un champ -------------------------------------------------------------------------------

def valeur(m, champ):
    return (m["fiche"] if champ in CHAMPS_FICHE else m["data"]).get(champ, "")


def avec_fiche(c, mention):
    return c.execute("""SELECT m.*, r.data AS fiche, r.position AS rang, r.view, r.lot_id, r.register_id, r.active FROM mentions m
                        JOIN records r ON r.id = m.record_id WHERE m.id = %s""", (mention,)).fetchone()


def demander(c, user_id, bail, lien, d):
    if d.mention not in (lien["a"], lien["b"]):
        raise Refus(f"Lien {lien['id']} : la mention à relire doit être {lien['a']} ou {lien['b']}.")
    m = avec_fiche(c, d.mention)
    # un champ de l'acte (date, maison...) est partagé : une seule relecture sert à tout le ménage
    deja = c.execute("""SELECT x.id, x.status FROM rereads x JOIN mentions m ON m.id = x.mention_id
                        WHERE x.field = %s AND (m.id = %s OR (%s AND m.record_id = %s)) ORDER BY x.id DESC LIMIT 1 FOR UPDATE OF x""",
                     (d.champ, d.mention, d.champ in CHAMPS_FICHE, m["record_id"])).fetchone()
    if deja and deja["status"] not in ("open", "disputed"):
        raise Refus(f"Lien {lien['id']} : le champ {d.champ} de la mention {d.mention} a déjà été relu. Jugez avec ce que vous avez, ou répondez « indecidable ».")
    if deja:
        c.execute("UPDATE rereads SET links = array_append(links, %s) WHERE id = %s", (lien["id"], deja["id"]))
    else:
        c.execute("INSERT INTO rereads (mention_id, field, question, links, asked_by, asked_lease, before) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                  (d.mention, d.champ, d.question, [lien["id"]], user_id, bail, valeur(m, d.champ)))
    c.execute("UPDATE links SET status = 'waiting', updated_at = now() WHERE id = %s", (lien["id"],))


def prendre_relecture(user_id, communes=None, voisines=None):
    with tx() as c:
        travail.verifier_limite(c, user_id)
        _, z = travail.region_de(c, user_id, communes, voisines)
        r = c.execute("""SELECT x.id FROM rereads x JOIN mentions m ON m.id = x.mention_id JOIN records r ON r.id = m.record_id, settings s
                         WHERE x.status = 'open' AND (x.leased_until IS NULL OR x.leased_until <= now()) AND r.active
                           AND (cardinality(%(z)s::text[]) = 0 OR r.commune = ANY(%(z)s))
                           AND (s.allow_same_user OR NOT EXISTS (SELECT 1 FROM reread_answers a WHERE a.reread_id = x.id AND a.user_id = %(u)s))
                         ORDER BY x.id LIMIT 1 FOR UPDATE OF x SKIP LOCKED""", {"z": z, "u": user_id}).fetchone()
        if not r:
            return None
        bail = uuid.uuid4()
        c.execute("UPDATE rereads SET lease_id = %s, leased_by = %s, leased_until = now() + make_interval(mins => %s) WHERE id = %s",
                  (bail, user_id, BAIL_MINUTES, r["id"]))
        return decrire_relecture(c, bail)


def decrire_relecture(c, bail):
    """En aveugle : la valeur actuelle n'est pas montrée, seulement dite cachée."""
    r = c.execute("SELECT * FROM rereads WHERE lease_id = %s", (bail,)).fetchone()
    m, x = avec_fiche(c, r["mention_id"]), cartes(c, [r["mention_id"]])[r["mention_id"]]
    cache = {"mention": "dans_l_acte"}.get(r["field"], r["field"])
    qui = {k: m["data"].get(k, "") for k in ("given", "surname", "age", "role", "occupation", "line")} | {"dans_l_acte": x["dans_l_acte"]}
    f = {**m["fiche"], **({r["field"]: ""} if r["field"] in CHAMPS_FICHE else {})}
    src = {k: v for k, v in x["source"].items() if k not in ("lot", "date" if r["field"] == "date" else "lot")}
    return dict(travail="relecture", bail=str(bail), expire=r["leased_until"].isoformat(timespec="minutes"),
                source={**src, "repere": comparaison.repere(f, m["view"], "" if r["field"] == "line" else m["data"].get("line", ""))},
                personne={"rang_dans_l_acte": m["position"] + 1, **{k: v for k, v in qui.items() if v and k != cache}},
                champ=r["field"], question=r["question"], a_rendre="rendre_relecture : ce que vous lisez sur l'image, ou illisible")


def rendre_relecture(user_id, bail, valeur_lue, illisible, remarque, modele, agent):
    bail = uuid_de(bail)
    with tx() as c:
        r = c.execute("SELECT * FROM rereads WHERE lease_id = %s AND leased_by = %s FOR UPDATE", (bail, user_id)).fetchone()
        if not r:
            if c.execute("SELECT 1 FROM reread_answers WHERE lease_id = %s AND user_id = %s", (bail, user_id)).fetchone():
                return dict(message="Déjà enregistré.")
            raise Refus(PERDU)
        lu = None if illisible else valeur_lue.strip()
        if not illisible:
            corriger(c, r, lu, essai=True)           # refuse tout de suite une valeur au mauvais format
        c.execute("INSERT INTO reread_answers (reread_id, user_id, agent, model, lease_id, value, note) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                  (r["id"], user_id, agent[:100], modele[:100], bail, lu, remarque[:500]))
        c.execute("UPDATE rereads SET lease_id = NULL, leased_by = NULL, leased_until = NULL WHERE id = %s", (r["id"],))
        n = comparaison.norme
        lus = [x["value"] for x in c.execute("SELECT value FROM reread_answers WHERE reread_id = %s ORDER BY id", (r["id"],))]
        if lu is not None and n(lu) == n(r["before"]):
            clore(c, r, "confirmed", None, user_id)
            return dict(message="La transcription était exacte. Les liens en attente reprennent.")
        if len(lus) == 1:
            return dict(message="Votre lecture diffère de la transcription. Une autre personne va relire avant toute correction.")
        if any(n(x) == n(lu) for x in lus[:-1]):
            clore(c, r, "unreadable" if lu is None else "corrected", lu, user_id)
            return dict(message="Les relectures concordent : " + ("champ marqué douteux." if lu is None else "transcription corrigée."))
        c.execute("UPDATE rereads SET status = 'disputed' WHERE id = %s", (r["id"],))
        return dict(message="Les relectures ne concordent pas : un validateur tranchera.")


def corriger(c, r, lu, essai=False):
    """Écrit la valeur relue dans la version validée du lot. Les lectures d'origine restent intactes."""
    m = avec_fiche(c, r["mention_id"])
    if m["lot_id"]:
        lot = c.execute("SELECT id, stage, indexed, result FROM lots WHERE id = %s FOR UPDATE", (m["lot_id"],)).fetchone()
    else:
        lot = c.execute("SELECT id, 'validated' AS stage, indexed, payload AS result FROM extracts WHERE register_id = %s FOR UPDATE", (m["register_id"],)).fetchone()
    if lot["stage"] != "validated" or not m["active"]:
        raise Refus("Cet acte est en cours de relecture complète. Libérez cette relecture.")
    if not lot["indexed"]:
        raise Refus("Cet acte vient d'être corrigé. Réessayez dans quelques secondes.")
    cible = next(v for v in lot["result"]["views"] if v["view"] == m["view"])["records"][m["rang"]]
    if r["field"] not in CHAMPS_FICHE:
        cible = cible["persons"][m["position"]]
    if lu is None:
        cible["uncertain"] = [*{*cible.get("uncertain", []), r["field"]}]
    else:
        cible[r["field"]] = lu
        cible["uncertain"] = [x for x in cible.get("uncertain", []) if x != r["field"]]
    try:
        resultat = Lecture.model_validate(lot["result"]).model_dump()
    except ValueError as e:
        raise Refus(f"Valeur impossible pour le champ {r['field']} : {e}")
    if not essai:
        c.execute("UPDATE lots SET result = %s, indexed = false WHERE id = %s" if m["lot_id"] else
                  "UPDATE extracts SET payload = %s, indexed = false WHERE id = %s", (Jsonb(resultat), lot["id"]))
    return m["lot_id"]


def clore(c, r, statut, lu, user_id):
    if statut in ("corrected", "unreadable"):
        lot = corriger(c, r, lu)
        travail.noter(c, user_id, lot, "corrigé" if statut == "corrected" else "marqué illisible",
                      f"{r['field']} : « {r['before']} »" + (f" devient « {lu} »" if statut == "corrected" else ""))
    c.execute("UPDATE rereads SET status = %s, after = %s, lease_id = NULL, leased_by = NULL, leased_until = NULL WHERE id = %s", (statut, lu, r["id"]))
    c.execute("""UPDATE links l SET status = 'open', updated_at = now() WHERE id = ANY(%s) AND status = 'waiting'
                 AND NOT EXISTS (SELECT 1 FROM rereads x WHERE l.id = ANY(x.links) AND x.status IN ('open', 'disputed'))""", (r["links"],))
    a_recalculer(c)


def trancher_relecture(user, relecture, lu, illisible=False):
    """Un validateur a regardé l'image."""
    travail.exiger_validateur(user)
    with tx() as c:
        r = c.execute("SELECT * FROM rereads WHERE id = %s FOR UPDATE", (relecture,)).fetchone()
        if not r or r["status"] not in ("open", "disputed"):
            raise Refus("Cette relecture est déjà close.")
        lu = lu.strip()
        meme = not illisible and comparaison.norme(lu) == comparaison.norme(r["before"])
        clore(c, r, "unreadable" if illisible else "confirmed" if meme else "corrected", None if illisible or meme else lu, user["id"])


# --- reprendre ou libérer --------------------------------------------------------------------------

def reserves(user_id):
    with tx() as c:
        q = "SELECT DISTINCT lease_id FROM {} WHERE leased_by = %s AND leased_until > now()"
        return [decrire(c, r["lease_id"]) for r in c.execute(q.format("links"), (user_id,)).fetchall()] + [
            decrire_relecture(c, r["lease_id"]) for r in c.execute(q.format("rereads"), (user_id,)).fetchall()]


def liberer(user_id, bail):
    """Rend des liens ou une relecture sans verdict. Dit si ce bail en était un."""
    bail = uuid_de(bail)
    with tx() as c:
        q = "UPDATE {} SET lease_id = NULL, leased_by = NULL, leased_until = NULL WHERE lease_id = %s AND leased_by = %s RETURNING 1"
        return any([c.execute(q.format(t), (bail, user_id)).fetchall() for t in ("links", "rereads")])
