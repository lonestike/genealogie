"""Prépare ou retire l'édition publique des communes du pilote."""
import argparse

from app import db, publication

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--commune", action="append", choices=publication.COMMUNES, metavar="CODE",
                      help="14428 Mestry, 14142 Castilly, 14481 Les Oubeaux. Répétable.")
    mode.add_argument("--retirer", action="store_true", help="Retire toute l'édition publique.")
    parser.add_argument("--inclure-imports", action="store_true",
                        help="Inclut les lectures du pilote non contrôlées, signalées sur chaque source.")
    args = parser.parse_args()
    db.ouvrir()
    try:
        with db.tx() as c:
            if args.retirer:
                c.execute("SELECT pg_advisory_xact_lock(815)")
                publication.archiver(c)
                message = "Édition publique retirée."
            else:
                personnes, mentions = publication.publier(c, args.commune, inclure_imports=args.inclure_imports)
                message = f"Édition publique : {personnes} personnes, {mentions} mentions."
        print(message)
    except ValueError as e:
        parser.exit(1, f"{e}\n")
    finally:
        db.fermer()
