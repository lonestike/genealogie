"""Compare les rapprochements du HTML pilote aux groupes PostgreSQL et prépare les dossiers à vérifier."""

import argparse
import os
import sys

import psycopg
from psycopg.rows import dict_row

from app.rapprochement_pilote import rapprocher
from app.tables_pilote import lire_donnees


def bilan(titre, etats):
    print(titre + " — " + ", ".join(f"{n} {etat.replace('_', ' ')}" for etat, n in sorted(etats.items())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--appliquer", action="store_true", help="Inscrire les nouvelles paires dans la file de vérification.")
    parser.add_argument("--details", action="store_true", help="Afficher les identifiants des fiches et des mentions à vérifier.")
    args = parser.parse_args()
    try:
        donnees = lire_donnees(sys.stdin.read())
        with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as c:
            if args.appliquer:
                c.execute("SELECT pg_advisory_xact_lock(815)")  # même verrou que le recalcul des personnes
            else:
                c.execute("SET TRANSACTION READ ONLY")
            resultat = rapprocher(c, donnees, args.appliquer)
    except (ValueError, KeyError, TypeError, IndexError) as erreur:
        parser.exit(2, f"Données du pilote invalides : {erreur}\n")

    bilan("Rapprochements du pilote", resultat["anciens"])
    bilan("Comparaisons ouvertes du pilote", resultat["ouverts"])
    print(f"{len(resultat['scindees'])} identités scindées, {len(resultat['manuels'])} comparaisons à examiner manuellement.")
    if args.appliquer:
        print(f"{resultat['ajoutes']} dossiers ajoutés à la file de vérification.")
    else:
        print(f"Simulation — {len(resultat['candidats'])} dossiers à ajouter à la file de vérification.")
    if args.details:
        for p, groupes in resultat["scindees"].items():
            print(f"Personne du pilote {p} → fiches {', '.join(map(str, groupes))}")
        for p in resultat["candidats"]:
            a, b = p["mentions"]
            print(f"Dossier sur les mentions {a} et {b} (pilote {' / '.join(p['pilote'])})")
        for a, b, etat in resultat["manuels"]:
            print(f"À examiner : pilote {a} / {b}, {etat}.")


if __name__ == "__main__":
    main()
