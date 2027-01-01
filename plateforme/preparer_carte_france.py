"""Génère un aperçu HTML autonome du découpage administratif français."""

import argparse
import gzip
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen


SOURCE = "https://contours-administratifs-files.data.gouv.fr/2026/geojson"
MODELE = Path(__file__).with_name("carte_france.html")


def charger(niveau, dossier):
    nom = f"{niveau}-1000m.geojson.gz"
    if dossier is None:
        with urlopen(f"{SOURCE}/{nom}", timeout=60) as reponse:
            brut = reponse.read()
    else:
        brut = (dossier / nom).read_bytes()
    return json.loads(gzip.decompress(brut))["features"]


def contour(feature):
    geometrie = feature["geometry"]
    if geometrie["type"] == "Polygon":
        return [geometrie["coordinates"]]
    if geometrie["type"] == "MultiPolygon":
        return geometrie["coordinates"]
    raise ValueError(f"Géométrie inattendue pour {feature['properties']['code']}.")


def organiser(departements, communes):
    territoires = {
        f["properties"]["code"]: {
            "code": f["properties"]["code"],
            "nom": f["properties"]["nom"],
            "contour": contour(f),
            "communes": [],
        }
        for f in departements
    }
    if len(territoires) != len(departements):
        raise ValueError("Le fichier des territoires contient des codes en double.")
    codes = set()
    for commune in communes:
        p = commune["properties"]
        if p["code"] in codes:
            raise ValueError(f"Code de commune ou de zonage en double : {p['code']}.")
        codes.add(p["code"])
        territoire = territoires[p["departement"]]
        territoire["communes"].append({
            "code": p["code"],
            "nom": p["nom"],
            "commune": p.get("commune"),
            "contour": contour(commune),
        })
    return list(territoires.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sortie", type=Path, help="Fichier HTML à créer")
    parser.add_argument("--sources", type=Path, help="Dossier contenant les deux GeoJSON.gz officiels")
    args = parser.parse_args()
    territoires = organiser(charger("departements", args.sources), charger("communes", args.sources))
    donnees = json.dumps(territoires, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page = MODELE.read_text(encoding="utf-8").replace("__CONTOURS_FRANCE__", donnees, 1)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.sortie.parent, delete=False) as fichier:
        fichier.write(page)
        temporaire = Path(fichier.name)
    temporaire.replace(args.sortie)
    total = sum(len(t["communes"]) for t in territoires)
    print(f"{args.sortie} — {len(territoires)} territoires, {total} communes et zonages, {args.sortie.stat().st_size:,} octets")


if __name__ == "__main__":
    main()
