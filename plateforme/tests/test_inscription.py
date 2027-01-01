"""Inscription directe et conservation des permissions d'équipe."""

from app import comptes, db
from test_site import client, site


MOT_DE_PASSE = "mot de passe de l’essai"


def test_inscription_ouvre_une_session_de_contributeur(gens, site):
    with client(site) as visiteur:
        assert 'href="/inscription"' in visiteur.get("/connexion").text
        formulaire = visiteur.get("/inscription")
        assert formulaire.status_code == 200 and 'name="nom"' in formulaire.text
        r = visiteur.post("/inscription", data=dict(nom="  Alice   Test  ", mdp=MOT_DE_PASSE, role="admin"))
        assert (r.status_code, r.headers["location"]) == (303, "/agent")
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie
        assert visiteur.get("/agent").status_code == 200
        assert visiteur.get("/equipe").status_code == 403
        assert visiteur.post("/equipe/inviter", data=dict(role="admin")).status_code == 403
        validation = visiteur.post("/lot/1/valider")
        assert validation.status_code == 400 and "Seul un validateur" in validation.text

        avec_session = visiteur.post("/inscription", data=dict(nom="Autre utilisateur", mdp=MOT_DE_PASSE))
        assert avec_session.status_code == 303
        with db.tx() as c:
            nouveau = c.execute("SELECT name, role, active FROM users WHERE name = 'Alice Test'").fetchone()
            assert nouveau == {"name": "Alice Test", "role": "contributor", "active": True}
            assert not c.execute("SELECT 1 FROM users WHERE name = 'Autre utilisateur'").fetchone()

        assert visiteur.post("/deconnexion").status_code == 303
        assert visiteur.get("/agent").status_code == 303
        r = visiteur.post("/connexion", data=dict(nom="alice test", mdp=MOT_DE_PASSE, suite="/agent"))
        assert (r.status_code, r.headers["location"]) == (303, "/agent")
        assert visiteur.get("/agent").status_code == 200


def test_inscription_refuse_un_doublon_un_mot_de_passe_court_et_une_origine_tierce(gens, site):
    with client(site) as visiteur:
        doublon = visiteur.post("/inscription", data=dict(nom="  aNNe  ", mdp=MOT_DE_PASSE))
        assert doublon.status_code == 400 and "déjà pris" in doublon.text
        court = visiteur.post("/inscription", data=dict(nom="Compte court", mdp="court"))
        assert court.status_code == 400
        tiers = visiteur.post("/inscription", data=dict(nom="Compte tiers", mdp=MOT_DE_PASSE),
                              headers={"Origin": "https://origine.example"})
        assert tiers.status_code == 403
        assert visiteur.get("/agent").status_code == 303
        with db.tx() as c:
            assert c.execute("SELECT count(*) AS n FROM users").fetchone()["n"] == len(gens)


def test_limite_d_inscription_independante_de_la_connexion(gens, site):
    with client(site) as visiteur:
        for _ in range(10):
            assert visiteur.post("/inscription", data=dict(nom="Test", mdp="court")).status_code == 400
        refuse = visiteur.post("/inscription", data=dict(nom="Test", mdp=MOT_DE_PASSE))
        assert refuse.status_code == 400 and "Trop de tentatives" in refuse.text
        assert visiteur.post("/connexion", data=dict(nom="Anne", mdp="mot de passe long")).status_code == 303


def test_un_contributeur_inscrit_ne_prend_pas_la_place_du_premier_admin(propre, site):
    premier_jeton = comptes.premiere_invitation()
    assert premier_jeton
    with client(site) as visiteur:
        nouveau = visiteur.post("/inscription", data=dict(nom="Premier contributeur", mdp=MOT_DE_PASSE,
                                                         role="admin", suite="//origine.example"))
        assert nouveau.status_code == 303 and nouveau.headers["location"] in ("/", "/agent")
        assert visiteur.get("/equipe").status_code == 403
        assert visiteur.get(f"/invitation/{premier_jeton}").status_code == 200

    jeton = comptes.premiere_invitation()
    assert jeton
    with client(site) as administrateur:
        url = f"/invitation/{jeton}"
        assert administrateur.get(url).status_code == 200
        assert administrateur.post(url, data=dict(nom="Administrateur initial", mdp=MOT_DE_PASSE)).status_code == 303
        assert administrateur.get("/equipe").status_code == 200
        assert administrateur.get(url).status_code == 400
    assert comptes.premiere_invitation() is None
