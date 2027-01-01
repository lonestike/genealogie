from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from app import comparaison, db, travail
from app.formats import Decision, Inventaire, Lecture

URL = "https://archives.calvados.fr/ark:/52329/exemple{}"


def inventaire(vues=(8,)):
    return Inventaire(registers=[dict(url=URL.format(i), kind="census", title=f"Recensement {i}", year_from=1836, year_to=1906, n_views=n)
                                 for i, n in enumerate(vues)])


def personne(ref, given, surname, **k):
    return dict(ref=ref, given=given, surname=surname, **k)


def menage(*p, relations=()):
    return dict(type="household", date="1901", persons=list(p), relations=list(relations))


def lecture(debut, fin, nom="Renouf"):
    return Lecture(views=[dict(view=v, page_url=f"{URL.format(0)}/vue-{v}", records=[menage(personne("p1", "Victor", "Leclerc", age="45"), personne("p2", "Victoire", nom, age="43"),
                   relations=[dict(a="p2", type="spouse_of", b="p1", wording="sa femme")])]) for v in range(debut, fin + 1)])


def etat(code):
    with db.tx() as c:
        return c.execute("SELECT * FROM commune_status WHERE code = %s", (code,)).fetchone()


def faire(user, lot, travail_):
    return travail.rendre(user["id"], lot["bail"], travail_, "modele", "test")


def ouvrir(gens, commune="Vouilly", vues=(8,)):
    for n in ("Anne", "Bruno"):
        faire(gens[n], travail.prendre(gens[n]["id"], [commune], False), inventaire(vues))


def test_parcours_complet_d_une_commune(gens):
    A, B = gens["Anne"], gens["Bruno"]
    assert etat("14763")["status"] == "a_faire"
    lot = travail.prendre(A["id"], ["Vouilly"], False)
    assert lot["travail"] == "inventaire" and etat("14763")["status"] == "en_cours"
    faire(A, lot, inventaire())
    assert etat("14763")["status"] == "a_valider"
    faire(B, travail.prendre(B["id"], ["14763"], False), inventaire())
    e = etat("14763")
    assert (e["status"], e["lots"], e["views"]) == ("en_cours", 2, 8)
    for _ in range(2):
        l = travail.prendre(A["id"], ["Vouilly"], False)
        assert l["etape"] == "à lire"
        faire(A, l, lecture(l["vues"][0], l["vues"][-1]))
    assert etat("14763")["status"] == "a_valider"
    assert travail.prendre(A["id"], ["Vouilly"], False) is None        # pas de contre-lecture de son propre travail
    for _ in range(2):
        l = travail.prendre(B["id"], ["Vouilly"], False)
        assert l["etape"] == "à contre-lire" and "Leclerc" not in str(l)     # lecture en aveugle
        assert faire(B, l, lecture(l["vues"][0], l["vues"][-1]))["etape"] == "validé"
    assert etat("14763")["status"] == "complete"


def test_litige_tranche_par_un_troisieme(gens):
    ouvrir(gens, vues=(1,))
    for n, nom in (("Anne", "Renoux"), ("Bruno", "Renouf")):
        l = travail.prendre(gens[n]["id"], ["Vouilly"], False)
        r = faire(gens[n], l, lecture(1, 1, nom))
    assert r["etape"] == "litige à trancher"
    assert travail.prendre(gens["Bruno"]["id"], ["Vouilly"], False) is None
    l = travail.prendre(gens["Chloé"]["id"], ["Vouilly"], False)
    (d,) = l["desaccords"]
    assert (d["a"], d["b"]) == ("Renoux", "Renouf")
    with pytest.raises(travail.Refus):
        travail.trancher(gens["Chloé"]["id"], l["bail"], [])
    travail.trancher(gens["Chloé"]["id"], l["bail"], [Decision(difference=d["difference"], choice="b")])
    with db.tx() as c:
        x = c.execute("SELECT stage, result FROM lots WHERE id = %s", (l["lot"],)).fetchone()
    assert x["stage"] == "validated" and x["result"]["views"][0]["records"][0]["persons"][1]["surname"] == "Renouf"


def test_un_humain_valide_ou_renvoie(gens):
    ouvrir(gens, vues=(4,))
    l = travail.prendre(gens["Anne"]["id"], ["Vouilly"], False)
    faire(gens["Anne"], l, lecture(1, 4))
    with pytest.raises(travail.Refus):
        travail.valider_a_la_main(gens["Bruno"], l["lot"])
    travail.valider_a_la_main(gens["Admin"], l["lot"])
    assert etat("14763")["status"] == "complete"
    travail.renvoyer(gens["Admin"], l["lot"], "page mal lue")
    assert etat("14763")["status"] == "en_cours"
    l = travail.prendre(gens["Anne"]["id"], ["Vouilly"], False)          # sa lecture écartée ne la bloque plus
    assert l["etape"] == "à lire"


def test_vingt_agents_en_parallele_n_ont_jamais_le_meme_lot(gens):
    ouvrir(gens, vues=(4 * 40,))
    ids = []
    with db.tx() as c:
        for i in range(20):
            ids.append(c.execute("INSERT INTO users (name, password_hash, role) VALUES (%s, 'x', 'contributor') RETURNING id", (f"agent {i}",)).fetchone()["id"])
    def un(uid):
        out = []
        for _ in range(4):
            try:
                l = travail.prendre(uid, ["Vouilly"], False)
                out.append(l and l["lot"])
            except travail.Refus:
                out.append("refus")
        return out
    with ThreadPoolExecutor(20) as ex:
        r = list(ex.map(un, ids))
    lots = [x for y in r for x in y if isinstance(x, int)]
    assert len(lots) == len(set(lots)) == 40                             # les 40 lots, chacun une seule fois
    assert all(sum(isinstance(x, int) for x in y) <= travail.LOTS_MAX for y in r)


def test_bail_expire(gens):
    l = travail.prendre(gens["Anne"]["id"], ["Vouilly"], False)
    with db.tx() as c:
        c.execute("UPDATE lots SET leased_until = now() - interval '1 minute' WHERE id = %s", (l["lot"],))
    l2 = travail.prendre(gens["Bruno"]["id"], ["Vouilly"], False)
    assert l2["lot"] == l["lot"]
    with pytest.raises(travail.Refus, match="n'existe plus"):
        faire(gens["Anne"], l, inventaire())
    assert faire(gens["Bruno"], l2, inventaire())["etape"] == "à contre-lire"
    assert faire(gens["Bruno"], l2, inventaire())["message"] == "Déjà enregistré."


def test_region_et_voisines(gens):
    u = gens["Anne"]["id"]
    travail.choisir_region(u, ["mestry"], True)
    e = travail.etat_region(u)
    assert e[0]["name"] == "Mestry" and e[0]["status"] == "en cours" and "Castilly" in [x["name"] for x in e]
    assert travail.prendre(u)["commune"] == "Mestry"
    assert travail.prendre(u)["commune"] == "Castilly"                    # déjà commencée, avant les voisines vierges
    with pytest.raises(travail.Refus, match="inconnue"):
        travail.etat_region(u, ["Atlantide"])


def test_inventaire_doit_reprendre_les_registres_reperes(gens):
    l = travail.prendre(gens["Anne"]["id"], ["Mestry"], False)
    assert len(l["registres_deja_reperes"]) == 7
    with pytest.raises(travail.Refus, match="déjà repérés"):
        faire(gens["Anne"], l, inventaire())


def test_nouvel_inventaire_retire_un_registre_errone(gens):
    ouvrir(gens, vues=(4, 4))
    with db.tx() as c:
        i = c.execute("SELECT id FROM lots WHERE commune = '14763' AND register_id IS NULL").fetchone()["id"]
    travail.renvoyer(gens["Admin"], i, "registre d'une autre commune")
    ouvrir(gens, vues=(4,))
    assert (etat("14763")["registers"], etat("14763")["lots"]) == (1, 1)


def test_vues_manquantes_et_formats_refuses(gens):
    ouvrir(gens)
    l = travail.prendre(gens["Anne"]["id"], ["Vouilly"], False)
    with pytest.raises(travail.Refus, match="Vues attendues"):
        faire(gens["Anne"], l, lecture(1, 2))
    with pytest.raises(ValidationError, match="trop récent"):
        Lecture(views=[dict(view=1, records=[dict(type="birth", date="1990-01-01")])])
    with pytest.raises(ValidationError, match="ref inconnue"):
        Lecture(views=[dict(view=1, records=[menage(personne("p1", "A", "B"), relations=[dict(a="p1", type="child_of", b="p9")])])])
    i = Inventaire(registers=[dict(url=URL.format(1) + "/7a05b42f-e796", kind="civil", title="x", year_from=1800, year_to=1810, n_views=3)])
    assert i.registers[0].url == URL.format(1)


def test_lien_direct_obligatoire(gens):
    ouvrir(gens, vues=(1,))
    l = travail.prendre(gens["Anne"]["id"], ["Vouilly"], False)
    for lien in ("", URL.format(0), URL.format(9) + "/vue-1", "https://exemple.fr/vue-1"):
        x = lecture(1, 1)
        x.views[0].page_url = lien
        with pytest.raises(travail.Refus, match="page_url"):
            faire(gens["Anne"], l, x)
    assert faire(gens["Anne"], l, lecture(1, 1))["etape"] == "à contre-lire"


def test_numero_de_maison_compare():
    a, b = lecture(1, 1).model_dump(), lecture(1, 1).model_dump()
    b["views"][0]["records"][0]["house"] = "absent"
    assert comparaison.comparer(a, b) == []
    b["views"][0]["records"][0]["house"] = "12"
    assert [d["b"] for d in comparaison.comparer(a, b)] == ["12"]


def test_maisons_vides():
    vide = lambda n, h: dict(type="household", house=n, street=h, uncertain=["house"])
    faire_lecture = lambda *m: Lecture(views=[dict(view=1, page_url="https://exemple.fr/1", records=list(m))]).model_dump()
    a = faire_lecture(vide("1", "Le Bourg"), vide("1", "La Mare"))
    assert comparaison.comparer(a, faire_lecture(vide("1", "Le Bourg"), vide("1", "La Mare"))) == []
    assert [d["kind"] for d in comparaison.comparer(a, faire_lecture(vide("1", "La Mare")))] == ["only_a"]


def test_repere_lisible():
    f = dict(side="droite", number="absent", house="12", household="14", street="Le Bourg")
    assert comparaison.repere(f, 115, "8") == "vue 115, page de droite, maison 12, ménage 14, Le Bourg, ligne 8"


def test_menages_fusionnes_sont_reperes_et_reparables():
    p = [personne(f"p{i}", g, s) for i, (g, s) in enumerate([("Jean", "Legros"), ("Marie", "Aubril"), ("Ferdinand", "Beuville"), ("Charlotte", "Paris")], 1)]
    juste = Lecture(views=[dict(view=115, records=[menage(p[0], p[1], relations=[dict(a="p2", type="spouse_of", b="p1")]), menage(p[2], p[3])])]).model_dump()
    fusion = Lecture(views=[dict(view=115, records=[menage(*p)])]).model_dump()
    for a, b, bon in ((juste, fusion, "a"), (fusion, juste, "b")):
        ops = comparaison.comparer(a, b)
        assert ops
        r = comparaison.appliquer(a, [(o, bon, "") for o in ops])
        assert [[x["surname"] for x in f["persons"]] for f in r["views"][0]["records"]] == [["Legros", "Aubril"], ["Beuville", "Paris"]]
        assert len(r["views"][0]["records"][0]["relations"]) == 1


def test_comparaison_ignore_la_forme_pas_les_lettres():
    a, b = lecture(1, 1, "Le Tellier").model_dump(), lecture(1, 1, "LETELLIER").model_dump()
    b["views"][0]["records"][0]["relations"] = [dict(a="p1", type="spouse_of", b="p2", wording="")]
    assert comparaison.comparer(a, b) == []
    assert len(comparaison.comparer(a, lecture(1, 1, "Le Tellié").model_dump())) == 1
