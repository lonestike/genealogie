import json

from psycopg.types.json import Jsonb

from app import db, tables_pilote


REGISTRE = "https://archives.calvados.fr/ark:/52329/essai"
VUE_1 = f"{REGISTRE}/vue-1"
VUE_2 = f"{REGISTRE}/vue-2"


def extrait():
    def mariage(vue, mentions):
        return dict(a="essai", t="M", d="1899-07-14", f=[[vue]],
                    p=[[n, nom, role, "", "", "", 0, 0, "", 0] for n, nom, role in mentions])

    def personne(refs, genre, date, mention):
        return dict(r=refs, e=[[genre, date, mention, "Mestry"]])

    donnees = {
        "P": {
            "1": personne([1], "death", "1903-06", "Martin Émile"),
            "2": personne([1, 2], "marriage", "", "Hébert Yvonne"),
            "3": personne([1], "death", "", "Michel André"),
        },
        "R": {
            "1": mariage("vue-1", [(1, "Émile Martin", "époux"), (2, "Yvonne Hébert", "épouse"),
                                  (3, "André Michel", "témoin")]),
            "2": mariage("vue-2", [(2, "Yvonne Hébert", "témoin")]),
        },
    }
    return '<script id="data" type="application/json">' + json.dumps(donnees) + "</script>"


def test_import_tables_et_ancrage(propre):
    entrees = tables_pilote.extraire(extrait() + '<script>throw new Error("Ignoré")</script>')
    assert len(entrees) == 3
    with db.tx() as c:
        registre = c.execute(
            """INSERT INTO registers (commune, url, kind, title) VALUES ('14428', %s, 'civil', 'Essai') RETURNING id""",
            (REGISTRE,),
        ).fetchone()["id"]
        record_ids = [
            c.execute("""INSERT INTO records (register_id, commune, view, position, page_url, type, date, data)
                         VALUES (%s, '14428', %s, 0, %s, 'marriage', '1899-07-14', '{}') RETURNING id""",
                      (registre, i, vue)).fetchone()["id"]
            for i, vue in enumerate((VUE_1, VUE_2), 1)
        ]
        mentions = {}
        for i, (vue, given, surname, role) in enumerate((
            (0, "Émile", "Martin", "père de l’époux"),
            (0, "Émile", "Martin", "époux"),
            (0, "Yvonne", "Hébert", "épouse"),
            (1, "Yvonne", "Hébert", "témoin"),
        )):
            m = c.execute("""INSERT INTO mentions (record_id, position, data, search)
                             VALUES (%s, %s, %s, %s) RETURNING id""",
                          (record_ids[vue], i, Jsonb(dict(given=given, surname=surname, role=role)),
                           f"{given} {surname}")).fetchone()["id"]
            c.execute("UPDATE mentions SET person = id WHERE id = %s", (m,))
            mentions[i] = m

        assert tables_pilote.importer(c, entrees) == {"matched": 1, "ambiguous": 1, "unmatched": 1}
        assert c.execute("SELECT count(*) AS n FROM pilot_index_entries").fetchone()["n"] == 0

        assert tables_pilote.importer(c, entrees, appliquer=True) == {"matched": 1, "ambiguous": 1, "unmatched": 1}
        tables_pilote.importer(c, entrees, appliquer=True)
        assert c.execute("SELECT count(*) AS n FROM pilot_index_entries").fetchone()["n"] == 3
        assert not tables_pilote.fiche(c, [mentions[0], mentions[2], mentions[3]])
        (note,) = tables_pilote.fiche(c, [mentions[1]], personne=mentions[1])
        assert (note["notice_date"], note["anchor_page_url"]) == ("1903-06", VUE_1)
        assert note["period_from"] is None
        assert not tables_pilote.fiche(c, [mentions[1]], personne=mentions[0])

        c.execute("UPDATE mentions SET person = %s WHERE id = %s", (mentions[2], mentions[3]))
        assert tables_pilote.importer(c, entrees, appliquer=True)["matched"] == 2
        (note,) = tables_pilote.fiche(c, [mentions[2], mentions[3]])
        assert (note["notice_date"], note["period_from"], note["period_to"]) == ("", "1901", "1906")
        c.execute("UPDATE mentions SET person = id WHERE id = %s", (mentions[3],))
        assert not tables_pilote.fiche(c, [mentions[2], mentions[3]])

        c.execute("UPDATE mentions SET search = 'autre identité' WHERE id = %s", (mentions[1],))
        assert not tables_pilote.fiche(c, [mentions[1]])
