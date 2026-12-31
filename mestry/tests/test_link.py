"""Cases read by hand in Mestry (AD14) and in a Drome commune. The Mestry census year is estimated.
The Drome cases (1906-1911) are too recent to publish: their names, places and exact dates are invented, their structure is real."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
import pipeline as P, link as L

def person(ref, surname, given, sex, age="", **k):
    return dict(dict(ref=ref, role="", surname=surname, given=given, sex=sex, age=age, birth_date="", birth_place="", occupation="", residence="", deceased=False, uncertain=""), **k)
def rec(type, date, persons, rel): return dict(type=type, number="", date=date, place="", margin_notes="", continues_next_view=False, starts_previous_view=False, persons=persons,
    relations=[dict(a=a, type=t, b=b, wording="") for a, t, b in rel])

def build():
    db = P.connect(":memory:")
    db.execute("INSERT INTO source VALUES ('x','x','x','civil','x','x')"); db.execute("INSERT INTO view VALUES ('v','x',0,'x','x')")
    db.execute("INSERT INTO reading (id,view_id,model,prompt_version,raw_json) VALUES (1,'v','hand','v1','{}')")
    R = [
     rec("birth", "1880-06-27", [person("p1","Leclerc","Virginie","F",birth_date="1880-06-27"), person("p2","Leclerc","Victor Honoré Michel","M","26",occupation="journalier"),
         person("p3","Renouf","Victoire","F","23"), person("p4","Le Tellier","Léon","M","43",occupation="garde champêtre")], [("p1","child_of","p2"),("p1","child_of","p3"),("p2","spouse_of","p3")]),
     rec("household", "1901", [person("p1","Leclerc","Victor","M","46",occupation="cantonnier"), person("p2","Renouf","Victoire","F","43"), person("p3","Leclerc","Virginie","F","18")],
         [("p1","spouse_of","p2"),("p3","child_of","p1"),("p3","child_of","p2")]),
     rec("household", "1901", [person("p1","Le Tellier","Léon","M","63",occupation="garde-champêtre")], []),
     rec("household", "1906", [person("p1","Bertal","Eugénie","F",birth_date="1868",birth_place="Valmont",occupation="couturière"), person("p2","Carrel","Henriette","F",birth_date="1899"), person("p3","Carrel","Gaspard","M",birth_date="1901")],
         [("p2","child_of","p1"),("p3","child_of","p1")]),
     rec("marriage", "1910-03-01", [person("p1","Vasset","Louis Célestin","M",birth_date="1853-03-04"), person("p2","Bertal","Marie Eugénie Clémentine","F",birth_date="1868-02-09",birth_place="Valmont",occupation="couturière")], [("p1","spouse_of","p2")]),
     rec("household", "1911", [person("p1","Vasset","Louis","M",birth_date="1853"), person("p2","Vasset","Eugénie","F",birth_date="1868",occupation="couturière"), person("p3","Carrel","Henriette","F",birth_date="1899"), person("p4","Carrel","Gaspard","M",birth_date="1901")],
         [("p1","spouse_of","p2"),("p3","stepchild_of","p1"),("p4","stepchild_of","p1")]),
     rec("household", "1906", [person("p1","Loisel","Louis","M",birth_date="1853"), person("p2","Gambet","Marie","F",birth_date="1861"), person("p3","Loisel","Marie","F",birth_date="1884"), person("p4","Loisel","Valentine","F",birth_date="1890")],
         [("p1","spouse_of","p2"),("p3","child_of","p1"),("p4","child_of","p1")]),
     rec("household", "1911", [person("p1","Loysel","Louis","M",birth_date="1853"), person("p2","Loysel","Marie","F",birth_date="1861"), person("p3","Loysel","Valentine","F",birth_date="1890")],
         [("p1","spouse_of","p2"),("p3","child_of","p1")]),
     rec("marriage", "1910-04-02", [person("p1","Loysel","Marcelline Eugénie","F",birth_date="1892-05-20"), person("p2","Loysel","Auguste","M","61"), person("p3","Loysel","Marie","F","56")], [("p1","child_of","p2"),("p1","child_of","p3"),("p2","spouse_of","p3")]),
    ]
    P.ingest(db, 1, {"year": "", "records": R}); L.link(db); return db

def test():
    db = build()
    pid = lambda r, ref: db.execute("SELECT person_id FROM person_mention JOIN mention ON id=mention_id WHERE record_id=? AND ref=?", (r, ref)).fetchone()[0]
    same = [((1,"p2"),(2,"p1")), ((1,"p3"),(2,"p2")), ((1,"p1"),(2,"p3")), ((4,"p1"),(6,"p2")), ((5,"p2"),(6,"p2")), ((4,"p1"),(5,"p2")), ((7,"p2"),(8,"p2")), ((7,"p4"),(8,"p3")), ((4,"p2"),(6,"p3")), ((4,"p3"),(6,"p4"))]
    diff = [((7,"p3"),(9,"p1")), ((7,"p3"),(8,"p2")), ((7,"p2"),(9,"p3")), ((8,"p2"),(9,"p3")), ((1,"p4"),(3,"p1"))]   # last one: true match, but uncorroborated -> human review
    for a, b in same: assert pid(*a) == pid(*b), (a, b)
    for a, b in diff: assert pid(*a) != pid(*b), (a, b)
    assert db.execute("SELECT status FROM link JOIN mention x ON x.id=a JOIN mention y ON y.id=b WHERE x.surname='Le Tellier'").fetchone()[0] == "review"
    P.report(db); print("ok")
    for r in db.execute("SELECT x.given||' '||x.surname p, y.given||' '||y.surname q, score, status, evidence FROM link JOIN mention x ON x.id=a JOIN mention y ON y.id=b"): print(r["status"], r["score"], r["p"], "=", r["q"], json.loads(r["evidence"]))
if __name__ == "__main__": test()
