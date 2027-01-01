"""Rapproche les indications de tables décennales présentes dans le HTML du pilote."""

import argparse
import os
import sys

import psycopg
from psycopg.rows import dict_row

from app import tables_pilote


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--appliquer", action="store_true", help="Enregistrer les indications après le rapprochement.")
    args = parser.parse_args()
    try:
        entrees = tables_pilote.extraire(sys.stdin.read())
    except ValueError as erreur:
        parser.exit(2, f"{erreur}\n")
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as c:
        if args.appliquer:
            c.execute("SELECT pg_advisory_xact_lock(815)")  # même verrou que le recalcul des personnes
        else:
            c.execute("SET TRANSACTION READ ONLY")
        bilan = tables_pilote.importer(c, entrees, args.appliquer)
    mode = "Import" if args.appliquer else "Simulation"
    print(f"{mode} — {len(entrees)} indications, {bilan['matched']} rapprochées, "
          f"{bilan['ambiguous']} ambiguës, {bilan['unmatched']} sans correspondance.")


if __name__ == "__main__":
    main()
