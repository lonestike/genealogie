"""L'édition publique ne dépend que de ses sources publiables."""
from app import db, demelage, publication
from test_demelage import acte, deposer, mention, p
from test_site import client, site


def test_familles_publiques_et_identifiants_stables(gens, site):
    deposer(91, [acte("birth", "1890-01-02", [
        p("p1", "Émile", "Testier", birth_date="1890-01-02"),
        p("p2", "Public", "Testier"),
    ], [("p1", "child_of", "p2")])], commune="14428")
    deposer(92, [acte("household", "1930", [
        p("p1", "Émile", "Testier", birth_date="1890-01-02", residence="Domicile privé"),
        p("p2", "Privee", "Demonstration"),
    ], [("p2", "child_of", "p1")])], commune="14428")
    deposer(93, [acte("birth", "1900", [p("p1", "Externe", "Demonstration")])], commune="14763")
    demelage.calculer()

    anonyme = client(site)
    identifiant = mention("Émile", "1890")["id"]
    try:
        assert "en préparation" in anonyme.get("/familles").text
        with db.tx() as c:
            assert publication.publier(c, ["14428"]) == (2, 2)
            uid = c.execute("SELECT id FROM publication_identifiants WHERE mention = %s", (identifiant,)).fetchone()["id"]
            assert publication.publier(c, ["14428"]) == (2, 2)
            assert publication.fiche(c, uid)["nom"] == "Émile Testier"
        recherche = anonyme.get("/familles?q=emile&commune=14428")
        assert recherche.status_code == 200 and f"/famille/{uid}" in recherche.text
        assert "Externe Demonstration" not in anonyme.get("/familles?q=externe").text
        assert "Explorer les familles" in anonyme.get("/commune/14428").text
        fiche = anonyme.get(f"/famille/{uid}")
        assert fiche.status_code == 200
        assert "Arbre familial" in fiche.text and "Public Testier" in fiche.text
        assert "Vue compacte" in fiche.text and "Arbre graphique" in fiche.text and "Édition publique" in fiche.text
        assert "À faire" not in fiche.text and "/personne/" not in fiche.text and '<ol class="documents">' not in fiche.text
        assert 'style="' not in fiche.text                       # la politique de sécurité bloque les styles en ligne
        assert "1930" not in fiche.text and "Privee" not in fiche.text and "Domicile privé" not in fiche.text
        assert "Archives du Calvados (AD14)" in fiche.text
        assert anonyme.get(f"/personne/{identifiant}").status_code == 303
        assert anonyme.get("/a-valider").status_code == 303

        with db.tx() as c:
            publication.archiver(c)
        assert anonyme.get(f"/famille/{uid}").status_code == 404
        with db.tx() as c:
            publication.publier(c, ["14428"])
            assert publication.fiche(c, uid)["nom"] == "Émile Testier"
    finally:
        with db.tx() as c:
            c.execute("TRUNCATE publication_identifiants, publication_personnes, publication_parentes, publication_conjoints")


def test_parente_prouvee_deux_fois_affichee_une_fois(gens, site):
    """Un acte et un recensement qui disent le même lien ne doublent ni l'arbre ni la famille."""
    deposer(94, [acte("birth", "1880-01-02", [
        p("p1", "Émile", "Testier", birth_date="1880-01-02"),
        p("p2", "Public", "Testier", birth_date="1850-03-04"),
    ], [("p1", "child_of", "p2")])], commune="14428")
    deposer(95, [acte("household", "1886", [
        p("p1", "Émile", "Testier", birth_date="1880-01-02"),
        p("p2", "Public", "Testier", birth_date="1850-03-04"),
    ], [("p1", "child_of", "p2")])], commune="14428")
    demelage.calculer()
    try:
        with db.tx() as c:
            assert publication.publier(c, ["14428"]) == (2, 4)
            assert c.execute("SELECT count(*) AS n FROM publication_parentes").fetchone()["n"] == 2
            ids = {r["nom"]: r["id"] for r in c.execute("SELECT id, nom FROM publication_personnes")}
            enfant, _ = publication.affichage(c, ids["Émile Testier"])
            parent, _ = publication.affichage(c, ids["Public Testier"])
        assert [g["nom"] for g in enfant["famille"]["Parents"]] == ["Public Testier"]
        assert [g["nom"] for g in enfant["plan"]] == ["Public Testier"]
        assert [g["nom"] for g in parent["famille"]["Enfants"]] == ["Émile Testier"]
        assert [g["nom"] for g in parent["plan"][0]["suite"]] == ["Émile Testier"]
    finally:
        with db.tx() as c:
            c.execute("TRUNCATE publication_identifiants, publication_personnes, publication_parentes, publication_conjoints")


def test_conjoints_publics_dedoubles_et_sources_privees_exclues(gens, site):
    """Un couple cité par deux sources apparaît une fois sur chaque fiche ; un conjoint connu après 1906 reste caché."""
    couple = [p("p1", "Émile", "Testier", sex="M", birth_date="1855"),
              p("p2", "Alice", "Testier", sex="F", birth_date="1857")]
    deposer(96, [acte("marriage", "1880-05-01", couple, [("p1", "spouse_of", "p2")])], commune="14428")
    deposer(97, [acte("household", "1885", couple, [("p1", "spouse_of", "p2")])], commune="14428")
    deposer(98, [acte("household", "1930", [
        p("p1", "Émile", "Testier", sex="M", birth_date="1855"),
        p("p2", "Privée", "Demonstration", sex="F"),
    ], [("p1", "spouse_of", "p2")])], commune="14428")
    demelage.calculer()
    anonyme = client(site)
    try:
        with db.tx() as c:
            assert publication.publier(c, ["14428"]) == (2, 4)
            ids = {r["nom"]: r["id"] for r in c.execute("SELECT id, nom FROM publication_personnes")}
            emile, _ = publication.affichage(c, ids["Émile Testier"])
            alice, _ = publication.affichage(c, ids["Alice Testier"])
        assert [g["nom"] for g in emile["famille"]["Conjoints"]] == ["Alice Testier"]
        assert [g["nom"] for g in alice["famille"]["Conjoints"]] == ["Émile Testier"]
        with db.tx() as c:
            assert c.execute("SELECT count(*) AS n FROM publication_conjoints").fetchone()["n"] == 1
        assert "Privée Demonstration" not in str(emile["famille"])
        assert "Privée Demonstration" not in anonyme.get(f"/famille/{ids['Émile Testier']}").text
    finally:
        with db.tx() as c:
            c.execute("TRUNCATE publication_identifiants, publication_personnes, publication_parentes, publication_conjoints")
