"""Reprend les dossiers de démêlage du pilote dans la file de vérification."""

from collections import Counter

from psycopg.types.json import Jsonb

from . import tables_pilote


def ancrer(c, donnees):
    sources = {i: tables_pilote.sources_personne(donnees, i) for i in donnees["P"]}
    index = tables_pilote.lire_mentions(c, [s["page_url"] for ss in sources.values() for s in ss])
    ancres = {}
    for i, ss in sources.items():
        groupe = {}
        for s in ss:
            choix = tables_pilote.choisir_mentions(s, index)
            ref = s["record_ref"]
            groupe[ref] = choix[0] if len(choix) == 1 and ref not in groupe else None
        ancres[i] = groupe
    return ancres


def personnes(ancres):
    return {m["person"] for m in ancres.values() if m is not None}


def paire(a, b):
    return tuple(sorted((a, b)))


def compatibles(a, b):
    return a["record_id"] != b["record_id"] and not (
        a["type"] == b["type"] == "household" and a["date"] == b["date"]
    )


def ajouter(a, b, pilote, preuves, liens, candidats):
    if not a or not b:
        return "ancre_introuvable"
    if a["person"] == b["person"]:
        return "déjà_réunis"
    groupes = paire(a["person"], b["person"])
    if groupes in liens:
        return "déjà_pris_en_charge"
    if groupes in candidats:
        return "même_dossier"
    if not compatibles(a, b):
        return "sources_incompatibles"
    candidats[groupes] = dict(mentions=paire(a["id"], b["id"]), pilote=pilote, preuves=preuves)
    return "à_ouvrir"


def historique(donnees, ancres, liens, candidats):
    bilan = Counter()
    for i, p in donnees["P"].items():
        for _, actes, indices in p["l"]:
            gauche, droite = (ancres[i].get(str(acte)) for acte in actes)
            raison = ["Rapprochement proposé dans le pilote, à vérifier sur les sources.",
                      *[f"Indice du pilote : {indice[:200]}" for indice in indices[:10]]]
            bilan[ajouter(gauche, droite, (i,), raison, liens, candidats)] += 1
    return bilan


def non_tranches(donnees, ancres, liens, candidats):
    bilan = Counter()
    manuels = []
    for a, b, _, indices in donnees["V"]:
        a, b = str(a), str(b)
        aa, bb = ancres[a], ancres[b]
        pa, pb = personnes(aa), personnes(bb)
        if len(pa) > 1 or len(pb) > 1:
            bilan["identité_scindée"] += 1
            manuels.append((a, b, "identité scindée"))
            continue
        if not aa or not bb or None in aa.values() or None in bb.values():
            bilan["ancre_introuvable"] += 1
            manuels.append((a, b, "mention à retrouver"))
            continue

        # Le pilote identifiait chaque fiche par sa première source dans l'écran de comparaison.
        premiers = (aa[str(donnees["P"][a]["r"][0])], bb[str(donnees["P"][b]["r"][0])])
        pa, pb = premiers[0]["person"], premiers[1]["person"]
        if pa != pb and paire(pa, pb) not in liens and not compatibles(*premiers):
            options = [(ma, mb) for ma in aa.values() for mb in bb.values() if compatibles(ma, mb)]
            if len(options) != 1:
                bilan["sources_incompatibles"] += 1
                manuels.append((a, b, "sources à choisir"))
                continue
            premiers = options[0]
        raison = ["Comparaison laissée ouverte dans le pilote, à vérifier sur les sources.",
                  *[f"Indice du pilote : {indice[:200]}" for indice in indices[:10]]]
        bilan[ajouter(*premiers, (a, b), raison, liens, candidats)] += 1
    return bilan, manuels


def rapprocher(c, donnees, appliquer=False):
    ancres = ancrer(c, donnees)
    ids = sorted({p for groupe in ancres.values() for p in personnes(groupe)})
    liens = {paire(x["pa"], x["pb"]) for x in c.execute("""
        SELECT DISTINCT a.person AS pa, b.person AS pb FROM links l
        JOIN mentions a ON a.id = l.a JOIN records ra ON ra.id = a.record_id
        JOIN mentions b ON b.id = l.b JOIN records rb ON rb.id = b.record_id
        WHERE ra.active AND rb.active AND a.person = ANY(%(ids)s) AND b.person = ANY(%(ids)s)
          AND a.person <> b.person
        """, {"ids": ids})}
    candidats = {}
    anciens = historique(donnees, ancres, liens, candidats)
    ouverts, manuels = non_tranches(donnees, ancres, liens, candidats)
    ajoutes = 0
    if appliquer:
        for proposition in candidats.values():
            ajoutes += c.execute("""
                INSERT INTO links (a, b, evidence, status, auto) VALUES (%s, %s, %s, 'open', false)
                ON CONFLICT (a, b) DO NOTHING
                """, (*proposition["mentions"], Jsonb(proposition["preuves"]))).rowcount
    scindees = {p: sorted(personnes(m)) for p, m in ancres.items() if len(personnes(m)) > 1}
    return dict(anciens=anciens, ouverts=ouverts, candidats=list(candidats.values()), ajoutes=ajoutes,
                scindees=scindees, manuels=manuels)
