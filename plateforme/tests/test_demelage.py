"""Du lot validé à la personne. Noms inventés."""
import pytest

from app import comparaison, db, demelage, travail
from app.formats import DecisionLien, Lecture

URL = "https://archives.calvados.fr/ark:/52329/demelage{}"


def p(ref, given, surname, **k):
    return dict(ref=ref, given=given, surname=surname, **k)


def acte(type, date, personnes, liens=(), **k):
    return dict(type=type, date=date, persons=personnes, relations=[dict(a=a, type=t, b=b) for a, t, b in liens], **k)


def deposer(n, *vues, commune="14763"):
    """Un registre d'un seul lot, déjà validé. vues : listes d'actes."""
    with db.tx() as c:
        r = c.execute("INSERT INTO registers (commune, url, kind, title, n_views) VALUES (%s, %s, 'civil', %s, %s) RETURNING id",
                      (commune, URL.format(n), f"Registre {n}", len(vues))).fetchone()["id"]
        l = c.execute("INSERT INTO lots (commune, register_id, view_from, view_to) VALUES (%s, %s, 1, %s) RETURNING id", (commune, r, len(vues))).fetchone()["id"]
        x = Lecture(views=[dict(view=i, page_url=f"{URL.format(n)}/vue-{i}", records=v) for i, v in enumerate(vues, 1)]).model_dump()
        travail.valider(c, l, x, "essai", None)
    return l


def mention(given, date):
    with db.tx() as c:
        return c.execute("SELECT m.*, r.date FROM mentions m JOIN records r ON r.id = m.record_id WHERE m.data->>'given' = %s AND r.date LIKE %s",
                         (given, date + "%")).fetchone()


def liens():
    with db.tx() as c:
        return c.execute("SELECT * FROM links ORDER BY id").fetchall()


def juger(user, verdict="meme", **k):
    l = demelage.prendre(user["id"], ["Vouilly"], False)
    return demelage.rendre(user["id"], l["bail"], [DecisionLien(lien=x["lien"], verdict=verdict, raison="essai de test", **k) for x in l["liens"]], "modele", "test")


COUPLE = [("p2", "spouse_of", "p1"), ("p3", "child_of", "p1"), ("p3", "child_of", "p2")]


def famille():
    deposer(1, [acte("birth", "1886-03-02", [p("p1", "Anselme", "Tourval", sex="M", age="31", occupation="maçon"), p("p2", "Zélie", "Brécourt", sex="F", age="33"),
                                            p("p3", "Octavie", "Tourval", sex="F", birth_date="1886-03-02", role="enfant")], COUPLE, number="12", side="gauche")])
    deposer(2, [acte("household", "1906", [p("p1", "Anselme", "Tourval", sex="M", birth_date="1855", line="7"), p("p2", "Zélie", "Brécourt", sex="F", birth_date="1882", line="8"),
                                          p("p3", "Octavie", "Tourval", sex="F", birth_date="1886", line="9")], COUPLE, house="4", household="5", street="Le Bourg")])


def doute():
    """Même nom, même prénom, trois ans d'écart, aucun proche : aux agents de juger."""
    deposer(3, [acte("household", "1896", [p("p1", "Gatien", "Marolles", sex="M", age="40", occupation="berger")], house="1")])
    deposer(4, [acte("household", "1901", [p("p1", "Gatien", "Marolles", sex="M", age="48")], house="2")])
    demelage.calculer()


def test_la_fiche_cite_chaque_source_et_garde_la_contradiction(gens):
    famille()
    demelage.calculer()
    f = demelage.fiche(mention("Zélie", "1906")["id"])
    assert [d["source"]["lien"] for d in f["documents"]] == [URL.format(1) + "/vue-1", URL.format(2) + "/vue-1"]
    assert "page de gauche, acte n° 12" in f["documents"][0]["source"]["repere"]
    assert "maison 4, ménage 5, Le Bourg, ligne 8" in f["documents"][1]["source"]["repere"]
    assert [(x["valeur"], x["desaccord"]) for x in f["faits"]["Naissance"]] == [("vers 1853", False), ("1882", True)]
    assert [g["nom"] for g in f["famille"]["Enfants"]] == ["Octavie Tourval"] and f["famille"]["Enfants"][0]["sources"] == [1, 2]
    enfant = demelage.fiche(mention("Octavie", "1886")["id"])
    assert enfant["naissance"] == "1886-03-02" and {x["nom"] for x in enfant["ascendance"]} == {"Anselme Tourval", "Zélie Brécourt"}
    assert [x["nom"] for x in demelage.chercher("zelie brecourt")] == ["Zélie Brécourt"]


def test_etat_personne_est_recalcule_depuis_les_documents():
    doc = lambda lot, annee, douteux=(): dict(naissance="", annee=annee, douteux=list(douteux), source=dict(lot=lot))
    assert demelage.etat_personne([doc(1, 1900)])["etat"] == "etablie"
    assert demelage.etat_personne([doc(1, 1900), doc(None, 1901)])["etat"] == "partielle"
    assert demelage.etat_personne([doc(1, 1900), doc(1, 1910)])["etat"] == "a_verifier"
    etat = demelage.etat_personne([doc(1, 1900), doc(None, 1910, ("age",))], 2)
    assert (etat["etat"], etat["controles"], etat["non_controles"], etat["douteux"], etat["doutes"]) == ("a_confirmer", 1, 1, 1, 2)
    assert len(etat["alertes"]) == 4


def test_fiche_arbre_fratrie_et_validation(gens):
    famille()
    deposer(9, [acte("household", "1901", [p("p1", "Anselme", "Tourval", sex="M", birth_date="1855"), p("p2", "Zélie", "Brécourt", sex="F", birth_date="1882"),
                                          p("p3", "Octavie", "Tourval", sex="F", birth_date="1886"), p("p4", "Basile", "Tourval", sex="M", birth_date="1890")],
                     COUPLE + [("p4", "child_of", "p1"), ("p4", "child_of", "p2")], house="4")])
    demelage.calculer()
    f = demelage.fiche(mention("Octavie", "1901")["id"])
    assert f["validation"]["etat"] == "etablie" and f["validation"]["controles"] == len(f["documents"])
    assert [g["nom"] for g in f["famille"]["Frères et sœurs"]] == ["Basile Tourval"]
    assert set(f["famille"]["Frères et sœurs"][0]["parents_communs"]) == {"Anselme Tourval", "Zélie Brécourt"}
    assert f["famille"]["Frères et sœurs"][0]["etat"] == "etablie"
    assert [g["nom"] for g in f["plan"]] == ["Anselme Tourval", "Zélie Brécourt"]
    assert f["plan"][0]["suite"][0].get("centre") and [g["nom"] for g in f["plan"][0]["suite"]] == ["Octavie Tourval", "Basile Tourval"]
    a = demelage.fiche(mention("Anselme", "1901")["id"])
    assert {g["nom"] for g in a["descendance"]} == {"Octavie Tourval", "Basile Tourval"}
    assert a["descendance"][0]["controles"] >= 1
    z = demelage.fiche(mention("Zélie", "1906")["id"])
    assert (z["validation"]["etat"], z["validation"]["controles"], z["validation"]["desaccord"]) == ("a_verifier", len(z["documents"]), True)
    assert {g["nom"] for g in z["descendance"]} == {"Octavie Tourval", "Basile Tourval"}


def test_fiche_validation_partielle_sur_lecture_importee(gens):
    with db.tx() as c:
        demelage.importer(c, extrait(acte("household", "1901", [p("p1", "Gatien", "Marolles", sex="M", age="48")], house="2")))
    demelage.calculer()
    f = demelage.fiche(mention("Gatien", "1901")["id"])
    assert (f["validation"]["etat"], f["validation"]["non_controles"], f["validation"]["docs_non_controles"]) == ("partielle", 1, [1])


def test_deux_avis_concordants_relient(gens):
    doute()
    (l,) = liens()
    assert l["status"] == "open"
    assert "à démêler" in juger(gens["Anne"])["bilan"]
    assert demelage.prendre(gens["Anne"]["id"], ["Vouilly"], False) is None         # pas deux avis de la même personne
    lot = demelage.prendre(gens["Bruno"]["id"], ["Vouilly"], False)
    assert "essai de test" not in str(lot)                                          # en aveugle
    demelage.liberer(gens["Bruno"]["id"], lot["bail"])
    juger(gens["Bruno"])
    demelage.calculer()
    assert mention("Gatien", "1896")["person"] == mention("Gatien", "1901")["person"]


def test_avis_contraires_puis_troisieme(gens):
    doute()
    juger(gens["Anne"]), juger(gens["Bruno"], "different")
    assert liens()[0]["status"] == "open"
    juger(gens["Chloé"], "different")
    assert (liens()[0]["status"], liens()[0]["decided_by"]) == ("rejected", "agents")
    demelage.calculer()
    assert mention("Gatien", "1896")["person"] != mention("Gatien", "1901")["person"]
    with pytest.raises(travail.Refus):
        demelage.juger_sur_le_site(gens["Anne"], liens()[0]["id"], "meme")
    demelage.juger_sur_le_site(gens["Admin"], liens()[0]["id"], "meme")
    demelage.calculer()
    assert mention("Gatien", "1896")["person"] == mention("Gatien", "1901")["person"]


def demander_relecture(gens):
    doute()
    m = mention("Gatien", "1901")["id"]
    juger(gens["Anne"], "relire", relire=dict(mention=m, champ="age", question="Quel âge est écrit ?"))
    assert liens()[0]["status"] == "waiting" and demelage.prendre(gens["Bruno"]["id"], ["Vouilly"], False) is None
    return m


def relire(user, valeur, illisible=False):
    r = demelage.prendre_relecture(user["id"], ["Vouilly"], False)
    assert "48" not in str({k: v for k, v in r.items() if k != "bail" and k != "expire"}) and r["source"]["lien"] == URL.format(4) + "/vue-1"
    return demelage.rendre_relecture(user["id"], r["bail"], valeur, illisible, "", "modele", "test")


def test_relecture_qui_confirme(gens):
    demander_relecture(gens)
    assert "exacte" in relire(gens["Bruno"], "48")["message"]
    demelage.calculer()
    assert liens()[0]["status"] == "open" and demelage.prendre(gens["Bruno"]["id"], ["Vouilly"], False)


def test_relecture_qui_corrige_garde_la_mention(gens):
    m = demander_relecture(gens)
    relire(gens["Bruno"], "45")
    assert mention("Gatien", "1901")["data"]["age"] == "48"                         # une seule relecture ne corrige rien
    assert demelage.prendre_relecture(gens["Bruno"]["id"], ["Vouilly"], False) is None
    relire(gens["Chloé"], "45")
    demelage.calculer()
    x = mention("Gatien", "1901")
    assert (x["id"], x["data"]["age"], x["birth_year"]) == (m, "45", 1856)
    assert liens()[0]["status"] == "open"
    with db.tx() as c:
        assert "« 48 » devient « 45 »" in c.execute("SELECT detail FROM events WHERE action = 'corrigé'").fetchone()["detail"]


def test_une_correction_rouvre_un_lien_juge(gens):
    doute()
    juger(gens["Anne"]), juger(gens["Bruno"])
    with db.tx() as c:
        lot = c.execute("SELECT * FROM lots WHERE result::text LIKE '%%\"48\"%%'").fetchone()
        lot["result"]["views"][0]["records"][0]["persons"][0]["occupation"] = "notaire"
        travail.valider(c, lot["id"], lot["result"], "essai", None)
    demelage.calculer()
    assert liens()[0]["status"] == "open" and "à revérifier" in str(liens()[0]["evidence"])
    assert demelage.prendre(gens["Anne"]["id"], ["Vouilly"], False)


def test_lot_renvoye_puis_relu_garde_les_numeros(gens):
    famille()
    demelage.calculer()
    avant = mention("Zélie", "1906")
    with db.tx() as c:
        lot = c.execute("SELECT l.* FROM lots l JOIN records r ON r.lot_id = l.id WHERE r.date = '1906'").fetchone()
    travail.renvoyer(gens["Admin"], lot["id"], "à refaire")
    demelage.calculer()
    assert mention("Zélie", "1906")["person"] is None and len(demelage.fiche(mention("Zélie", "1886")["id"])["documents"]) == 1
    with db.tx() as c:
        travail.valider(c, lot["id"], lot["result"], "essai", None)
    demelage.calculer()
    assert (mention("Zélie", "1906")["id"], mention("Zélie", "1906")["person"]) == (avant["id"], avant["person"])


def test_contester_un_lien_automatique(gens):
    famille()
    demelage.calculer()
    a, b = mention("Zélie", "1886")["id"], mention("Zélie", "1906")["id"]
    demelage.proposer(gens["Anne"]["id"], b, a, "different", "trop jeune", "modele", "test")
    with pytest.raises(travail.Refus, match="déjà donné"):
        demelage.proposer(gens["Anne"]["id"], a, b, "different", "trop jeune", "modele", "test")
    demelage.calculer()
    assert mention("Zélie", "1886")["person"] != mention("Zélie", "1906")["person"]
    with pytest.raises(travail.Refus, match="même acte"):
        demelage.proposer(gens["Anne"]["id"], a, mention("Anselme", "1886")["id"], "meme", "essai", "modele", "test")


def test_menage_coupe_par_la_page(gens):
    deposer(5, [acte("household", "1901", [p("p1", "Anselme", "Tourval", role="chef", sex="M", age="46")], continues_next_view=True)],
            [acte("household", "1901", [p("p1", "Zélie", "Brécourt", mention="sa femme", sex="F"), p("p2", "Octavie", "Tourval", mention="fille", sex="F", age="15"),
                                        p("p3", "Gatien", "Marolles", mention="domestique", sex="M")], starts_previous_view=True)])
    demelage.calculer()
    f = demelage.fiche(mention("Anselme", "1901")["id"])["famille"]
    assert [x["nom"] for x in f["Conjoints"]] == ["Zélie Brécourt"] and [x["nom"] for x in f["Enfants"]] == ["Octavie Tourval"]


def test_repere_sans_valeur_absente():
    assert comparaison.repere(dict(number="absent"), 3, "absent") == "vue 3"


def extrait(*fiches, note=""):
    return dict(register=dict(url=URL.format(8), kind="census", commune="Vouilly", credit="Archives"), reader="essai", note=note,
                lecture=dict(views=[dict(view=2, page_url=URL.format(8) + "/vue-2", records=list(fiches))]))


def test_lecture_importee_puis_remplacee_par_un_lot_valide(gens):
    f = acte("household", "1901", [p("p1", "Gatien", "Marolles", sex="M", age="48")], house="2")
    with db.tx() as c:
        assert demelage.importer(c, extrait(f)) == (1, 1)
        reg = c.execute("SELECT id FROM registers WHERE url = %s", (URL.format(8),)).fetchone()["id"]
        assert c.execute("SELECT count(*) n FROM lots WHERE register_id = %s", (reg,)).fetchone()["n"] == 0      # aucune vue validée
    demelage.calculer()
    m = mention("Gatien", "1901")
    assert "pas encore contrôlée" in demelage.fiche(m["id"])["documents"][0]["source"]["controle"]
    with db.tx() as c:                                                              # le même registre, lu et validé sur le site
        l = c.execute("INSERT INTO lots (commune, register_id, view_from, view_to) VALUES ('14763', %s, 1, 4) RETURNING id", (reg,)).fetchone()["id"]
        vues = [dict(view=i, page_url=f"{URL.format(8)}/vue-{i}", state="lue" if i == 2 else "vide", records=[{**f, "house": "3"}] if i == 2 else []) for i in range(1, 5)]
        travail.valider(c, l, Lecture(views=vues).model_dump(), "essai", None)
    demelage.calculer()
    with db.tx() as c:
        demelage.importer(c, extrait(f))                                           # un nouvel import ne défait pas le lot
    demelage.calculer()
    x = demelage.fiche(m["id"])["documents"]
    assert len(x) == 1 and x[0]["source"]["controle"] == "contrôlée" and "maison 3" in x[0]["source"]["repere"]


def test_corriger_une_lecture_importee(gens):
    deposer(3, [acte("household", "1896", [p("p1", "Gatien", "Marolles", sex="M", age="40")])])
    with db.tx() as c:
        demelage.importer(c, extrait(acte("household", "1901", [p("p1", "Gatien", "Marolles", sex="M", age="48")])))
    demelage.calculer()
    juger(gens["Anne"], "relire", relire=dict(mention=mention("Gatien", "1901")["id"], champ="age", question="Quel âge est écrit ?"))
    for n in ("Bruno", "Chloé"):
        r = demelage.prendre_relecture(gens[n]["id"], ["Vouilly"], False)
        demelage.rendre_relecture(gens[n]["id"], r["bail"], "45", False, "", "modele", "test")
    demelage.calculer()
    assert mention("Gatien", "1901")["data"]["age"] == "45"


def test_petit_enfant_range_parmi_les_enfants(gens):
    """L'acte nomme la mère et la grand-mère ; le recensement inscrit l'enfant sous la grand-mère."""
    deposer(6, [acte("birth", "1898-07-08", [p("p1", "Octave", "Tourval", sex="M", birth_date="1898-07-08"), p("p2", "Octavie", "Tourval", sex="F", age="22"),
                                            p("p3", "Zélie", "Tourval", sex="F", occupation="couturière")], [("p1", "child_of", "p2"), ("p2", "child_of", "p3")])])
    deposer(7, [acte("household", "1901", [p("p1", "Zélie", "Tourval", sex="F", age="48", occupation="couturière"), p("p2", "Octave", "Tourval", sex="M", age="2"),
                                          p("p3", "Octavie", "Tourval", sex="F", age="25")], [("p2", "child_of", "p1"), ("p3", "child_of", "p1")])])
    demelage.calculer()
    f = demelage.fiche(mention("Octave", "1901")["id"])
    assert len(f["documents"]) == 2
    assert [x["nom"] for x in f["famille"]["Parents"]] == ["Octavie Tourval"] and [x["nom"] for x in f["famille"]["Grands-parents"]] == ["Zélie Tourval"]
