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

    archiver(c)
    with c.cursor() as cur:
        cur.executemany("INSERT INTO publication_personnes VALUES (%s, %s, %s, %s, %s, %s, %s)", fiches)
        cur.executemany("UPDATE publication_identifiants SET personne = %s WHERE mention = %s",
                        [(uuids[groupe], i) for i, groupe in groupes.items()])
        cur.executemany("INSERT INTO publication_parentes VALUES (%s, %s, %s)", sorted(parents))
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


def personnes_arbre(c, ids):
    return {r["id"]: dict(nom=r["nom"], naissance=r["naissance"], annee=r["annee"], url=f"/famille/{r['id']}")
            for r in c.execute("SELECT id, nom, naissance, annee FROM publication_personnes WHERE id = ANY(%s)", (list(ids),))}
