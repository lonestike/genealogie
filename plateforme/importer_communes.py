"""Prépare la carte d'un département : python importer_communes.py 14

Écrit app/donnees/communes-14.json. Une commune nouvelle est remplacée par ses anciennes communes,
car les archives sont classées par commune d'époque. Sources : geo.api.gouv.fr pour les contours,
code officiel géographique de l'Insee pour les communes supprimées depuis 1943 (sans contour : un point).
"""
import csv, io, json, math, sys, time, urllib.parse, urllib.request
from collections import defaultdict
from pathlib import Path

API = "https://geo.api.gouv.fr"
COG = "https://www.insee.fr/fr/statistiques/fichier/8740222/v_mvt_commune_2026.csv"
PAS = 0.0004
GEOCODAGE = "https://data.geopf.fr/geocodage/search"


def lire(url):
    with urllib.request.urlopen(url, timeout=120) as r:
        return json.load(r)


def anneaux(geo):
    """Contours arrondis au pas de 0,0004° (environ 40 m) : deux voisines gardent les mêmes points de frontière."""
    polys = geo["coordinates"] if geo["type"] == "MultiPolygon" else [geo["coordinates"]]
    out = []
    for poly in polys:
        pts = []
        for x, y in poly[0]:
            p = [round(round(x / PAS) * PAS, 4), round(round(y / PAS) * PAS, 4)]
            if not pts or pts[-1] != p:
                pts.append(p)
        if len(pts) > 3:
            out.append(pts)
    return out


def disparues(dep, connues):
    """Communes supprimées depuis 1943 et absentes de la carte -> (code, nom, code de la commune qui l'a absorbée)."""
    with urllib.request.urlopen(COG, timeout=120) as r:
        lignes = list(csv.DictReader(io.StringIO(r.read().decode("utf-8-sig"))))
    vers, noms = {}, {}
    for l in sorted(lignes, key=lambda l: l["DATE_EFF"]):
        if l["TYPECOM_AV"] == l["TYPECOM_AP"] == "COM" and l["COM_AV"].startswith(dep):
            noms[l["COM_AV"]] = l["LIBELLE_AV"]
            if l["COM_AP"] != l["COM_AV"]:
                vers[l["COM_AV"]] = l["COM_AP"]
    for code, cible in sorted(vers.items()):
        if code in connues or noms[code] in connues.values():
            continue
        vus = {code}
        while cible not in connues and cible in vers and cible not in vus:
            vus.add(cible)
            cible = vers[cible]
        if cible in connues:
            yield code, noms[code], cible


def situer(nom, chef, repli):
    """Position approchée : le lieu du même nom s'il est à moins de 8 km, sinon le centre de la commune actuelle."""
    q = urllib.parse.urlencode(dict(q=nom, lon=repli[0], lat=repli[1], limit=5))
    time.sleep(0.1)
    for f in lire(f"{GEOCODAGE}?{q}")["features"]:
        x, y = f["geometry"]["coordinates"]
        if nom.lower() in f["properties"]["label"].lower() and km((x, y), repli) < 8:
            return round(x, 4), round(y, 4)
    return repli


def ecarter(communes):
    """Les points restés au centre d'une commune se superposent : on les répartit autour, à 900 m."""
    par_nom = defaultdict(list)
    for c in communes:
        if not c["contour"]:
            par_nom[c["lon"], c["lat"]].append(c)
    centres = {(c["lon"], c["lat"]) for c in communes if c["contour"]}
    for centre, points in par_nom.items():
        if centre in centres or len(points) > 1:
            for i, c in enumerate(points):
                angle = math.pi / 2 + 2 * math.pi * i / len(points)
                c["lon"] = round(centre[0] + 0.0124 * math.cos(angle), 4)
                c["lat"] = round(centre[1] + 0.0081 * math.sin(angle), 4)


def km(a, b):
    return math.hypot((a[0] - b[0]) * 111.3 * math.cos(math.radians(a[1])), (a[1] - b[1]) * 111.3)


def main(dep):
    actuelles = lire(f"{API}/communes?codeDepartement={dep}&fields=nom,code,centre,contour")
    anciennes = lire(f"{API}/communes_associees_deleguees?codeDepartement={dep}&fields=nom,code,type,chefLieu,centre,contour")
    noms = {c["code"]: c["nom"] for c in actuelles}
    par_chef = defaultdict(list)
    for a in anciennes:
        if a["type"] == "commune-deleguee" and a.get("contour"):
            par_chef[a["chefLieu"]].append(a)
    communes = []
    for c in actuelles:
        for x in par_chef.get(c["code"]) or [c]:
            chef = c["code"] if x is not c and x["nom"] != c["nom"] else None
            communes.append(dict(code=x["code"], name=x["nom"], department=dep, parent_name=noms.get(chef),
                                 lon=round(x["centre"]["coordinates"][0], 4), lat=round(x["centre"]["coordinates"][1], 4),
                                 contour=anneaux(x["contour"])))
    # voisines : au moins deux points de frontière en commun
    points = defaultdict(set)
    for c in communes:
        for anneau in c["contour"]:
            for p in anneau:
                points[tuple(p)].add(c["code"])
    communs = defaultdict(int)
    for codes in points.values():
        for a in codes:
            for b in codes:
                if a != b:
                    communs[a, b] += 1
    for c in communes:
        c["neighbours"] = sorted(b for (a, b), n in communs.items() if a == c["code"] and n >= 2)
    par_code = {c["code"]: c for c in communes}
    for code, nom, cible in list(disparues(dep, {c["code"]: c["name"] for c in communes})):
        chef = par_code[cible]
        lon, lat = situer(nom, cible, (chef["lon"], chef["lat"]))
        proches = [c for c in communes if c is chef or km((lon, lat), (c["lon"], c["lat"])) < 4]
        communes.append(dict(code=code, name=nom, department=dep, parent_name=chef["name"], lon=lon, lat=lat,
                             contour=[], neighbours=sorted(c["code"] for c in proches)))
        for c in proches:
            c["neighbours"] = sorted({*c["neighbours"], code})
    ecarter(communes)
    communes.sort(key=lambda c: c["code"])
    assert len({c["code"] for c in communes}) == len(communes), "code en double"
    sortie = Path(__file__).parent / f"app/donnees/communes-{dep}.json"
    sortie.write_text(json.dumps(communes, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
    print(len(communes), "communes,", sortie.stat().st_size // 1024, "Ko,",
          sum(not c["neighbours"] for c in communes), "sans voisine")


if __name__ == "__main__":
    main(sys.argv[1])
