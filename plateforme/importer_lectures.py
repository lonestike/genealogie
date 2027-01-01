"""Importe des lectures faites hors du site : tout, ou rien si un fichier est refusé.

    docker compose exec -T site python importer_lectures.py < lectures.json

Le fichier contient un registre, ou une liste de registres : {register: {url, kind, commune, credit}, reader, note, lecture}.
« lecture » suit le format Lecture de app/formats.py. Ces lectures ne valident aucune vue.
"""
import json
import sys

from app import db, demelage

if __name__ == "__main__":
    recu = json.load(sys.stdin)
    db.ouvrir()
    try:
        with db.tx() as c:
            for d in recu if isinstance(recu, list) else [recu]:
                actes, gens = demelage.importer(c, d)
                print(f"{d['register']['commune']}, {d['register']['url']} : {actes} actes ou ménages, {gens} mentions")
        demelage.calculer()
        with db.tx() as c:
            print("{personnes} personnes, {mentions} mentions, {ouverts} liens à démêler".format(**c.execute(
                """SELECT count(DISTINCT person) AS personnes, count(person) AS mentions,
                     (SELECT count(*) FROM links WHERE status = 'open') AS ouverts FROM mentions""").fetchone()))
    finally:
        db.fermer()
