from app import db, demelage, rapprochement_pilote
from test_demelage import acte, deposer, liens, mention, p


def test_reprise_du_pilote_reste_ouverte_et_ne_duplique_pas_les_dossiers(propre):
    observations = [
        ("N", "birth", "1850-01-02", "Alain", "Navet", "1850-01-02"),
        ("R", "household", "1901", "Alain", "Navet", "1850-01-02"),
        ("R", "household", "1906", "Bernard", "Colas", ""),
        ("M", "marriage", "1890-01-02", "Charles", "Chabert", ""),
    ]
    actes = {}
    for i, (ancien, genre, date, given, surname, naissance) in enumerate(observations, 1):
        deposer(i, [acte(genre, date, [p("p1", given, surname, birth_date=naissance)])])
        actes[str(i)] = dict(a=f"demelage{i}", t=ancien, d=date, f=[["vue-1"]],
                             p=[[1, f"{given} {surname}", "", "", "", "", 0, 0, "", 0]])
    donnees = dict(R=actes, V=[], P={"1": dict(
        r=[1, 2, 3, 4], l=[[0, refs, []] for refs in ([1, 3], [2, 3], [1, 4])],
    )})
    demelage.calculer()
    a = mention("Alain", "1850")["id"]
    b = mention("Bernard", "1906")["id"]
    c_ = mention("Charles", "1890")["id"]
    with db.tx() as c:
        c.execute("INSERT INTO links (a, b, status, auto, decided_by) VALUES (%s, %s, 'rejected', false, 'human')", (a, c_))
        bilan = rapprochement_pilote.rapprocher(c, donnees)
        assert bilan["anciens"] == {"à_ouvrir": 1, "même_dossier": 1, "déjà_pris_en_charge": 1}
        assert bilan["ajoutes"] == 0
        assert rapprochement_pilote.rapprocher(c, donnees, appliquer=True)["ajoutes"] == 1

    demelage.calculer()
    with db.tx() as c:
        assert rapprochement_pilote.rapprocher(c, donnees, appliquer=True)["ajoutes"] == 0
    candidats = {(l["a"], l["b"]): (l["status"], l["auto"]) for l in liens()}
    assert candidats[(a, b)] == ("open", False)
    assert candidats[(a, c_)] == ("rejected", False)
    assert (mention("Alain", "1901")["id"], b) not in candidats
    assert mention("Alain", "1850")["person"] != mention("Bernard", "1906")["person"]
