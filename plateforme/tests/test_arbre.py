from uuid import UUID

from app.arbre import MAX_BRANCHES, construire


def sources(liens, visibles):
    def lire_liens(c, ids):
        return [(e, p, preuve) for e, p, preuve in liens if e in ids or p in ids]

    def lire_personnes(c, ids):
        return {i: {"nom": f"Personne {i.int}", "url": f"/famille/{i}"} for i in ids if i in visibles}

    return {"lire_liens": lire_liens, "lire_personnes": lire_personnes}


def test_ancetre_commun_cycle_et_preuves():
    racine, parent_a, parent_b, ancetre, enfant = [UUID(int=i) for i in range(1, 6)]
    liens = [
        (racine, parent_a, "recensement"),
        (racine, parent_a, "acte"),
        (racine, parent_b, "recensement"),
        (parent_a, ancetre, "acte"),
        (parent_b, ancetre, "acte"),
        (ancetre, parent_a, "acte"),
        (enfant, racine, "acte"),
    ]
    arbre = construire(None, racine, **sources(liens, {racine, parent_a, parent_b, ancetre, enfant}))

    assert arbre["parents"] and arbre["enfants"]
    assert sum(n["centre"] for n in arbre["noeuds"]) == 1
    assert sum(n["generation"] == "Grands-parents" and n["url"] == f"/famille/{ancetre}"
               for n in arbre["noeuds"]) == 2
    assert sum(n["preuve"] == "acte" and n["generation"] == "Parents" for n in arbre["noeuds"]) == 1
    assert arbre["preuves"] == {"acte", "recensement"}


def test_branche_sans_fiche_et_taille_bornee():
    racine, cache, ancetre = [UUID(int=i) for i in range(1, 4)]
    enfants = [UUID(int=i) for i in range(4, MAX_BRANCHES + 12)]
    liens = [(racine, cache, "acte"), (cache, ancetre, "acte")]
    liens += [(e, racine, "acte") for e in enfants]
    arbre = construire(None, racine, **sources(liens, {racine, ancetre, *enfants}))

    assert arbre["coupe"] and arbre["enfants"]
    assert not arbre["parents"]
    assert len(arbre["noeuds"]) == MAX_BRANCHES + 1
    assert {n["url"] for n in arbre["noeuds"]}.isdisjoint({f"/famille/{cache}", f"/famille/{ancetre}"})
