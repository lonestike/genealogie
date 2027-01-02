"""Arbre borné autour d'une personne, dans l'ordre des générations."""

from collections import defaultdict
from dataclasses import dataclass, field

LARGEUR = 202
HAUTEUR = 58
PAS_X = 254
PAS_Y = 72
MARGE = 12
ENTETE = 42
MAX_BRANCHES = 80
TITRES = (
    "Arrière-grands-parents", "Grands-parents", "Parents", "Personne",
    "Enfants", "Petits-enfants", "Arrière-petits-enfants",
)


@dataclass
class Branche:
    personne: object
    preuve: str = ""
    proches: list = field(default_factory=list)


def liens_internes(c, ids):
    rows = c.execute(
        """SELECT a.person AS enfant, b.person AS parent,
                  bool_or(NOT (x.derived OR ra.type = 'household' OR rb.type = 'household')) AS acte
           FROM relations x
           JOIN mentions a ON a.id = x.a JOIN records ra ON ra.id = a.record_id
           JOIN mentions b ON b.id = x.b JOIN records rb ON rb.id = b.record_id
           WHERE x.type = 'child_of' AND x.aside = '' AND ra.active AND rb.active
             AND a.person <> b.person AND (a.person = ANY(%(ids)s) OR b.person = ANY(%(ids)s))
           GROUP BY a.person, b.person ORDER BY a.person, b.person""", {"ids": ids}
    )
    return [(r["enfant"], r["parent"], "acte" if r["acte"] else "recensement") for r in rows]


def personnes_internes(c, ids):
    from .demelage import resume_personnes

    return {i: {**p, "url": f"/personne/{i}"} for i, p in resume_personnes(c, ids).items()}


def developper(c, personne, lire_liens, ascendants):
    racine = Branche(personne)
    niveau = [(racine, frozenset((personne,)))]
    ids = {personne}
    places = MAX_BRANCHES
    for _ in range(3):
        if not niveau:
            break
        voisins = defaultdict(dict)
        for enfant, parent, preuve in lire_liens(c, list({b.personne for b, _ in niveau})):
            base, proche = (enfant, parent) if ascendants else (parent, enfant)
            if preuve == "acte" or proche not in voisins[base]:
                voisins[base][proche] = preuve

        suivant = []
        for b, chemin in niveau:
            for personne, preuve in voisins.get(b.personne, {}).items():
                if personne in chemin:
                    continue
                if not places:
                    return racine, ids, True
                proche = Branche(personne, preuve)
                b.proches.append(proche)
                ids.add(personne)
                suivant.append((proche, chemin | {personne}))
                places -= 1
        niveau = suivant
    return racine, ids, False


def positionner(racine, fiches, sens):
    noeuds, arcs = [], []
    suivant = 0

    def ordre(b):
        f = fiches[b.personne]
        return f.get("annee") or 9999, f["nom"].casefold()

    def placer(b, colonne):
        nonlocal suivant
        positions = [(p, placer(p, colonne + sens)) for p in
                     sorted((p for p in b.proches if p.personne in fiches), key=ordre)]
        if positions:
            milieu = (positions[0][1] + positions[-1][1]) / 2
        else:
            milieu = suivant
            suivant += PAS_Y
        noeuds.append((colonne, milieu, fiches[b.personne], b.preuve))
        for proche, y in positions:
            arcs.append((colonne, milieu, colonne + sens, y, proche.preuve))
        return milieu

    centre = placer(racine, 0)
    return noeuds, arcs, centre


def construire(c, personne, *, lire_liens=liens_internes, lire_personnes=personnes_internes):
    """Les lecteurs publics fournissent uniquement des personnes et des preuves publiables.

    Les liens sont des triplets (enfant, parent, preuve). Les fiches donnent le
    nom, l'année de naissance et l'URL de la personne, et quand elles les
    connaissent, son état de validation et ses nombres de documents. Les clés
    des fiches et des liens peuvent être les identifiants internes ou publics.
    """
    asc, ids_asc, coupe_asc = developper(c, personne, lire_liens, True)
    desc, ids_desc, coupe_desc = developper(c, personne, lire_liens, False)
    if not (asc.proches or desc.proches):
        return None
    fiches = lire_personnes(c, list(ids_asc | ids_desc))
    if personne not in fiches:
        return None

    parents, liens_asc, centre_asc = positionner(asc, fiches, -1)
    enfants, liens_desc, centre_desc = positionner(desc, fiches, 1)
    centre = max(centre_asc, centre_desc)
    cases = [(col, y + centre - centre_asc, f, preuve) for col, y, f, preuve in parents]
    cases += [(col, y + centre - centre_desc, f, preuve) for col, y, f, preuve in enfants if col != 0]
    if len(cases) == 1:
        return None
    debut = min(case[0] for case in cases)
    fin = max(case[0] for case in cases)

    def x(col):
        return MARGE + (col - debut) * PAS_X

    def chemin(a, y_a, b, y_b, decale, preuve):
        gauche, droite = sorted(((a, y_a), (b, y_b)))
        x1 = x(gauche[0]) + LARGEUR
        x2 = x(droite[0])
        y1 = ENTETE + gauche[1] + decale + HAUTEUR / 2
        y2 = ENTETE + droite[1] + decale + HAUTEUR / 2
        return {"trace": f"M {x1} {y1:g} H {(x1 + x2) / 2:g} V {y2:g} H {x2}",
                "preuve": preuve}

    arcs = [chemin(a, y_a, b, y_b, centre - centre_asc, preuve) for a, y_a, b, y_b, preuve in liens_asc]
    arcs += [chemin(a, y_a, b, y_b, centre - centre_desc, preuve) for a, y_a, b, y_b, preuve in liens_desc]
    noeuds = [dict(x=x(col), y=y + ENTETE, centre=col == 0, nom=f["nom"], generation=TITRES[col + 3],
                   naissance=f.get("naissance", ""), url=f["url"], preuve=preuve,
                   etat=f.get("etat", ""), documents=f.get("documents", 0), controles=f.get("controles", 0))
              for col, y, f, preuve in sorted(cases, key=lambda case: case[:2])]
    return dict(
        large=LARGEUR + 2 * MARGE + (fin - debut) * PAS_X,
        haut=ENTETE + HAUTEUR + MARGE + max(case[1] for case in cases),
        carte_large=LARGEUR, carte_haut=HAUTEUR,
        centre_x=x(0) + LARGEUR / 2, centre_y=ENTETE + centre + HAUTEUR / 2,
        centres=[dict(x=x(col), titre=TITRES[col + 3]) for col in range(debut, fin + 1)],
        noeuds=noeuds, arcs=arcs, preuves={arc["preuve"] for arc in arcs}, parents=debut < 0, enfants=fin > 0,
        coupe=coupe_asc or coupe_desc,
    )
