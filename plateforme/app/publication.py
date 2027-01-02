"""Construit une édition publique du pilote à partir des sources retenues."""
from collections import Counter, defaultdict

from psycopg.types.json import Jsonb

from . import comparaison, demelage, regles

COMMUNES = {"14428": "Mestry", "14142": "Castilly", "14481": "Les Oubeaux"}
ANNEE_MAX = 1906
LIMITE_RECHERCHE = 100
REPERES = ("side", "page", "number", "house", "household", "street")


def archiver(c):
    """Retire l'édition et réserve ses liens pour une éventuelle republication."""
    c.execute("DELETE FROM publication_personnes")


def mentions_publiables(c, communes, inclure_imports):
    return c.execute(
        """SELECT m.id, m.person, m.record_id, m.birth_year, m.search, m.data AS transcription,
                  r.date, r.type, r.data AS acte, r.view, r.page_url, r.commune,
                  co.name AS commune_nom, g.url AS registre, l.stage = 'validated' AS controle
           FROM mentions m JOIN records r ON r.id = m.record_id
           JOIN communes co ON co.code = r.commune JOIN registers g ON g.id = r.register_id
           LEFT JOIN lots l ON l.id = r.lot_id
           WHERE r.active AND m.person IS NOT NULL AND r.commune = ANY(%s)
             AND (l.stage = 'validated' OR (%s AND r.lot_id IS NULL))
             AND r.date ~ '^[0-9]{4}(-[0-9]{2}){0,2}$' AND left(r.date, 4) BETWEEN '1400' AND %s
             AND (m.birth_year IS NULL OR m.birth_year BETWEEN 1300 AND %s)
             AND (m.data->>'given' <> '' OR m.data->>'surname' <> '')
             AND r.type IN ('birth', 'baptism', 'marriage', 'banns', 'death', 'burial', 'household')
             AND g.url ~ '^https://archives[.]calvados[.]fr/ark:/52329/[A-Za-z0-9-]+$'
             AND r.page_url ~ '^https://archives[.]calvados[.]fr/ark:/52329/[A-Za-z0-9-]+/[A-Za-z0-9-]+$'
             AND starts_with(r.page_url, g.url || '/')
           ORDER BY r.date, m.id""", (communes, inclure_imports, str(ANNEE_MAX), ANNEE_MAX)).fetchall()


def document(r):
    p = r["transcription"]
    repere = {k: r["acte"].get(k, "") for k in REPERES}
    repere["type"] = r["type"]
    return dict(nom=comparaison.nom(p), naissance=p["birth_date"] or (
        f"vers {r['birth_year']}" if r["birth_year"] else ""), annee=r["birth_year"],
        lieu_naissance=p["birth_place"], metier=p["occupation"], incertain=bool(p["uncertain"] or r["acte"].get("uncertain")),
        date=r["date"], type="recensement" if r["type"] == "household" else comparaison.TYPES[r["type"]],
        commune=r["commune_nom"], lien=r["page_url"], cote=r["registre"].split("/ark:/", 1)[1],
        place=p.get("mention") or p.get("role", ""),
        repere=comparaison.repere(repere, r["view"], p["line"]), controle=bool(r["controle"]))


def publier(c, communes, *, inclure_imports=False):
    """Remplace l'édition en une transaction. Les mentions écartées ne peuvent relier deux fiches."""
    if not communes or not set(communes) <= COMMUNES.keys():
        raise ValueError("Choisissez une ou plusieurs communes du pilote.")
    c.execute("SELECT pg_advisory_xact_lock(815)")  # lit une génération cohérente du démêlage
    lignes = {r["id"]: r for r in mentions_publiables(c, communes, inclure_imports)}
    if not lignes:
        raise ValueError("Aucune mention publiable pour cette sélection. L'édition en cours est conservée.")

    liens = c.execute(
        """SELECT l.a, l.b, l.status, l.decided_by, l.score FROM links l
           JOIN mentions a ON a.id = l.a JOIN mentions b ON b.id = l.b
           WHERE l.a = ANY(%(ids)s) AND l.b = ANY(%(ids)s)
             AND (l.status = 'rejected' OR (l.status = 'accepted' AND NOT l.conflict AND a.person = b.person))""",
        {"ids": list(lignes)}).fetchall()
    groupes, _ = regles.regrouper(
        {i: dict(acte=r["record_id"], naissance=r["birth_year"]) for i, r in lignes.items()},
        [(r["a"], r["b"], r["status"] == "accepted", (regles.RANG_DECISION[r["decided_by"]], -r["score"]),
          regles.ecart_naissance(lignes[r["a"]]["birth_year"], lignes[r["b"]]["birth_year"])) for r in liens],
    )
    rassemblees = defaultdict(list)
    par_acte = defaultdict(list)
    for i, groupe in groupes.items():
        rassemblees[groupe].append(lignes[i])
        par_acte[lignes[i]["record_id"]].append(i)

    c.execute("""INSERT INTO publication_identifiants (mention) SELECT unnest(%s::bigint[])
                 ON CONFLICT (mention) DO NOTHING""", (list(lignes),))
    uuids = {r["mention"]: r["id"] for r in c.execute(
        "SELECT mention, id FROM publication_identifiants WHERE mention = ANY(%s)", (list(rassemblees),))}
    fiches = []
    for groupe, sources in rassemblees.items():
        documents = []
        for r in sources:
            d = document(r)
            d["personnes"] = [
                {**document(lignes[i]), "courant": groupes[i] == groupe, "id": str(uuids[groupes[i]])}
                for i in par_acte[r["record_id"]]
            ]
            documents.append(d)
        nom = Counter(d["nom"] for d in documents).most_common(1)[0][0]
        naissance, annee = demelage.annee_retenue(documents)
        fiches.append((uuids[groupe], nom, naissance, annee, " ".join(sorted({r["search"] for r in sources})),
                       sorted({r["commune"] for r in sources}), Jsonb({"documents": documents})))

    parents = set()
    for r in c.execute(
        """SELECT a, b, derived FROM relations
           WHERE type = 'child_of' AND aside = '' AND a = ANY(%(ids)s) AND b = ANY(%(ids)s)""",
        {"ids": list(lignes)}):
        a, b = r["a"], r["b"]
        if groupes[a] != groupes[b]:
            preuve = "recensement" if r["derived"] or lignes[a]["type"] == "household" else "acte"
            parents.add((uuids[groupes[a]], uuids[groupes[b]], preuve))

    conjoints = set()
    for r in c.execute(
        """SELECT a, b FROM relations
           WHERE type = 'spouse_of' AND a = ANY(%(ids)s) AND b = ANY(%(ids)s)""",
        {"ids": list(lignes)}):
        a, b = r["a"], r["b"]
        if groupes[a] != groupes[b]:
            conjoints.add(tuple(sorted((uuids[groupes[a]], uuids[groupes[b]]))))

    archiver(c)
    with c.cursor() as cur:
        cur.executemany("INSERT INTO publication_personnes VALUES (%s, %s, %s, %s, %s, %s, %s)", fiches)
        cur.executemany("UPDATE publication_identifiants SET personne = %s WHERE mention = %s",
                        [(uuids[groupe], i) for i, groupe in groupes.items()])
        cur.executemany("INSERT INTO publication_parentes VALUES (%s, %s, %s)", sorted(parents))
        cur.executemany("INSERT INTO publication_conjoints VALUES (%s, %s)", sorted(conjoints))
    return len(fiches), len(lignes)


def etat(c):
    codes = {r["code"] for r in c.execute("SELECT DISTINCT unnest(communes) AS code FROM publication_personnes")}
    return {code: nom for code, nom in COMMUNES.items() if code in codes}


def chercher(c, q, commune):
    mots = regles.norme(q).split()
    if not mots and commune not in COMMUNES:
        return []
    return c.execute(
        """SELECT id, nom, naissance, communes, jsonb_array_length(fiche->'documents') AS documents
           FROM publication_personnes WHERE recherche LIKE ALL(%s)
             AND (%s = '' OR %s = ANY(communes))
           ORDER BY lower(nom), annee NULLS LAST, id LIMIT %s""",
        ([f"%{mot}%" for mot in mots], commune, commune, LIMITE_RECHERCHE)).fetchall()


def fiche(c, uid):
    return c.execute(
        """SELECT p.* FROM publication_identifiants a
           JOIN publication_personnes p ON p.id = a.personne WHERE a.id = %s""", (uid,)).fetchone()


def liens_arbre(c, ids):
    return [(r["enfant"], r["parent"], r["preuve"]) for r in c.execute(
        """SELECT enfant, parent, preuve FROM publication_parentes
           WHERE enfant = ANY(%(ids)s) OR parent = ANY(%(ids)s)""", {"ids": list(ids)})]


def conjoints_de(c, uid):
    return [r["conjoint"] for r in c.execute(
        """SELECT CASE WHEN a = %(id)s THEN b ELSE a END AS conjoint
           FROM publication_conjoints WHERE a = %(id)s OR b = %(id)s""", {"id": uid})]


def personnes_arbre(c, ids):
    out = {}
    for r in c.execute("SELECT id, nom, naissance, annee, fiche FROM publication_personnes WHERE id = ANY(%s)", (list(ids),)):
        docs = r["fiche"]["documents"]
        etat = demelage.etat_personne([dict(naissance=d["naissance"], annee=d["annee"],
                                            douteux=["incertain"] if d["incertain"] else [],
                                            source={"lot": 1 if d["controle"] else None}) for d in docs])
        out[r["id"]] = dict(nom=r["nom"], naissance=r["naissance"], annee=r["annee"], url=f"/famille/{r['id']}",
                            documents=len(docs), controles=etat["controles"], etat=etat["etat"], alertes=etat["alertes"])
    return out


def _fermeture(c, uid, generations=3):
    """Personnes atteignables depuis uid par les parentés publiées, à trois générations."""
    ids = {uid}
    for _ in range(generations):
        voisins = {x for lien in liens_arbre(c, list(ids)) for x in lien[:2]}
        if voisins <= ids:
            break
        ids |= voisins
    return ids


def affichage(c, uid):
    """Forme commune d'affichage d'une fiche publique : mêmes clés que demelage.affichage, sans aucune donnée de travail.
    Rend (fiche, identifiant canonique) ou None."""
    r = fiche(c, uid)
    if not r:
        return None
    docs = []
    for i, d in enumerate(r["fiche"]["documents"], 1):
        docs.append(dict(n=i, titre=d["type"], date=d["date"], commune=d["commune"], nom=d["nom"], detail=d["place"],
                         repere=d["repere"], lien=d["lien"],
                         source_libelle=f"Archives du Calvados (AD14), ARK {d['cote']}",
                         controle=d["controle"], douteux=["lecture incertaine signalée"] if d["incertain"] else [],
                         personnes=[dict(nom=p["nom"], url=f"/famille/{p['id']}", courant=p["courant"], place=p["place"],
                                         naissance=p["naissance"], lieu_naissance=p["lieu_naissance"], metier=p["metier"],
                                         incertain=p["incertain"]) for p in d["personnes"]]))
    validation = demelage.etat_personne([dict(naissance=d["naissance"], annee=d["annee"],
                                              douteux=["incertain"] if d["incertain"] else [],
                                              source={"lot": 1 if d["controle"] else None})
                                         for d in r["fiche"]["documents"]])
    conjoints = conjoints_de(c, r["id"])
    fiches = personnes_arbre(c, _fermeture(c, r["id"]) | set(conjoints))
    liens = {(e, p) for e, p, _ in liens_arbre(c, list(fiches)) if e in fiches and p in fiches}   # un lien par preuve : une seule fois ici
    ordre = lambda i: (fiches[i]["annee"] or 9999, fiches[i]["nom"], str(i))
    parents, enfants = defaultdict(list), defaultdict(list)
    for e, p in sorted(liens, key=lambda x: (ordre(x[0]), ordre(x[1]))):
        parents[e].append(p); enfants[p].append(e)

    def noeud(i, lien_texte, suite=()):
        return fiches[i] | {"lien": lien_texte, "suite": list(suite), "centre": i == r["id"]}

    def descendants(i, vus, profondeur=0):
        return [noeud(e, ("enfant", "petit-enfant", "arrière-petit-enfant")[min(profondeur, 2)],
                      descendants(e, vus | {e}, profondeur + 1)) for e in enfants.get(i, []) if e not in vus]

    centre = noeud(r["id"], "personne affichée", descendants(r["id"], {r["id"]}))
    fratrie, communs = [], {}
    for p in parents.get(r["id"], []):
        for s in enfants.get(p, []):
            if s != r["id"]:
                communs.setdefault(s, []).append(fiches[p]["nom"])
    for s in sorted(communs, key=lambda i: fiches[i]["nom"]):
        fratrie.append(noeud(s, "frère ou sœur") | {"parents_communs": communs[s]})
    if parents.get(r["id"]):
        # remonter la première ligne de parents, puis rattacher le centre au plus bas
        ligne, courant, vus = [], parents[r["id"]][0], {r["id"]}
        while courant and courant not in vus:
            vus.add(courant); ligne.append(courant)
            courant = parents.get(courant, [None])[0]
        haut = noeud(ligne[-1], "ascendant")
        n = haut
        for anc in reversed(ligne[:-1]):
            suivant = noeud(anc, "ascendant")
            n["suite"] = [suivant]; n = suivant
        n["suite"] = [centre, *fratrie]
        plan = [haut, *[noeud(p, "ascendant") for p in parents[r["id"]][1:]]]
    else:
        plan = [centre, *fratrie]
    famille = {}
    if parents.get(r["id"]):
        famille["Parents"] = [{**fiches[p], "sources": [0]} for p in parents[r["id"]]]
    if conjoints:
        famille["Conjoints"] = [{**fiches[p], "sources": [0]} for p in sorted(conjoints, key=ordre)]
    if enfants.get(r["id"]):
        famille["Enfants"] = [{**fiches[e], "sources": [0]} for e in enfants[r["id"]]]
    if fratrie:
        famille["Frères et sœurs"] = [{**f, "sources": [0]} for f in fratrie]
    return dict(public=True, id=r["id"], nom=r["nom"], naissance=r["naissance"], communes=r["communes"],
                documents=docs, validation=validation, plan=plan, famille=famille,
                faits={}, doutes=[], liens=[]), r["id"]
