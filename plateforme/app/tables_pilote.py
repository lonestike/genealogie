"""Reprend les indications des tables décennales du pilote sans valider les actes."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from html.parser import HTMLParser

from psycopg.types.json import Jsonb

from .formats import annee_limite
from .regles import norme


SOURCE = "familles-mestry-castilly.html"
TYPES_ACTES = {"R": "household", "M": "marriage", "N": "birth"}
ARK = re.compile(r"[a-z0-9]+")
VUE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
DATE = re.compile(r"[0-9]{4}(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12][0-9]|3[01]))?)?")


class DonneesPilote(HTMLParser):
    """Lit le bloc JSON du HTML, sans exécuter les scripts du document."""

    def __init__(self):
        super().__init__()
        self.bloc = None
        self.lecture = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("id") == "data" and attrs.get("type") == "application/json":
            if self.bloc is not None:
                raise ValueError("Plusieurs blocs de données du pilote.")
            self.bloc = []
            self.lecture = True

    def handle_data(self, data):
        if self.lecture:
            self.bloc.append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self.lecture = False


def lire_donnees(html):
    lecteur = DonneesPilote()
    lecteur.feed(html)
    lecteur.close()
    if not lecteur.bloc or lecteur.lecture:
        raise ValueError("Bloc JSON du pilote manquant ou incomplet.")
    return json.loads("".join(lecteur.bloc))


def sources_personne(donnees, id_pilote):
    sources = []
    for id_acte in donnees["P"][id_pilote]["r"]:
        acte = donnees["R"][str(id_acte)]
        for mention in acte["p"]:
            if str(mention[0]) != id_pilote:
                continue
            vue = acte["f"][mention[9]][0]
            if not ARK.fullmatch(acte["a"]) or not VUE.fullmatch(vue):
                raise ValueError("Identifiant de source d'une mention invalide.")
            sources.append(dict(
                record_ref=str(id_acte), page_url=f"https://archives.calvados.fr/ark:/52329/{acte['a']}/{vue}",
                type=TYPES_ACTES[acte["t"]], date=acte["d"], line=str(mention[8] or ""),
                name=mention[1], role=mention[2],
            ))
    return sources


def extraire(html):
    donnees = lire_donnees(html)
    entrees = {}
    try:
        for id_pilote, personne in donnees["P"].items():
            if not personne["e"]:
                continue
            sources = sources_personne(donnees, id_pilote)
            sources_ordonnees = sorted(sources, key=lambda source: (*cle_mention(source), source["role"]))
            for genre, date, mention_lue, lieu in personne["e"]:
                if genre not in ("death", "marriage") or not lieu.strip() or not mention_lue.strip():
                    raise ValueError("Indication de table décennale invalide.")
                if date and (not DATE.fullmatch(date) or int(date[:4]) > annee_limite()):
                    raise ValueError("Date d'une indication de table décennale invalide ou trop récente.")
                empreinte = [SOURCE, genre, date, lieu, mention_lue,
                             [(*cle_mention(s), norme(s["role"])) for s in sources_ordonnees]]
                cle = hashlib.sha256(json.dumps(empreinte, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                entrees[cle] = dict(
                    source_key=cle, notice_type=genre, notice_date=date, place=lieu, wording=mention_lue,
                    evidence=dict(source=SOURCE, table_page=None, period=None if date else [1901, 1906],
                                  mentions=sources_ordonnees),
                )
    except (AttributeError, IndexError, KeyError, TypeError) as erreur:
        raise ValueError("Format des données du pilote inattendu.") from erreur
    return list(entrees.values())


def cle_mention(source):
    ligne = source["line"].strip()
    if ligne.isdecimal():
        ligne = str(int(ligne))
    elif norme(ligne) == "absent":
        ligne = ""
    return source["page_url"], source["type"], source["date"], ligne, norme(source["name"])


def choisir_mentions(source, index):
    choix = index.get(cle_mention(source), [])
    if len(choix) > 1:
        meme_role = [m for m in choix if norme(m["role"]) == norme(source["role"])]
        choix = meme_role or choix
    return choix


def rapprocher(entree, index):
    """Une vue, un acte daté, une ligne et un nom. Le rôle départage les homonymes."""
    candidats = {}
    ambigu = False
    for source in entree["evidence"]["mentions"]:
        choix = choisir_mentions(source, index)
        if len(choix) > 1:
            ambigu = True
        candidats.update((m["id"], m) for m in choix)
    personnes = {m["person"] for m in candidats.values()}
    if ambigu or len(personnes) > 1:
        return "ambiguous", None, sorted(candidats)
    if not candidats:
        return "unmatched", None, []
    ancre = max(candidats.values(), key=lambda m: (m["date"], -m["id"]))
    return "matched", ancre, sorted(candidats)


def lire_mentions(c, urls):
    index = defaultdict(list)
    for m in c.execute("""SELECT m.id, m.person, m.search, r.id AS record_id, r.page_url, r.type, r.date,
                                 concat_ws(' ', m.data->>'given', m.data->>'surname') AS name,
                                 m.data->>'role' AS role, coalesce(m.data->>'line', '') AS line
                          FROM mentions m JOIN records r ON r.id = m.record_id
                          WHERE r.active AND m.person IS NOT NULL AND r.page_url = ANY(%s)""", (sorted(set(urls)),)):
        index[cle_mention(m)].append(m)
    return index


def importer(c, entrees, appliquer=False):
    index = lire_mentions(c, [m["page_url"] for e in entrees for m in e["evidence"]["mentions"]])
    bilan = Counter()
    valeurs = []
    for entree in entrees:
        statut, ancre, candidats = rapprocher(entree, index)
        bilan[statut] += 1
        if appliquer:
            valeurs.append(dict(
                **{k: v for k, v in entree.items() if k != "evidence"}, status=statut,
                mention_id=ancre["id"] if ancre else None, anchor_search=ancre["search"] if ancre else "",
                anchor_page_url=ancre["page_url"] if ancre else "",
                evidence=Jsonb(dict(entree["evidence"], candidate_mentions=candidats,
                                    anchor={k: ancre[k] for k in ("type", "date", "line", "role")} if ancre else None)),
            ))
    if appliquer:
        c.cursor().executemany("""INSERT INTO pilot_index_entries AS t
            (source_key, notice_type, notice_date, place, wording, status, mention_id, anchor_search, anchor_page_url, evidence)
            VALUES (%(source_key)s, %(notice_type)s, %(notice_date)s, %(place)s, %(wording)s, %(status)s,
                    %(mention_id)s, %(anchor_search)s, %(anchor_page_url)s, %(evidence)s)
            ON CONFLICT (source_key) DO UPDATE SET status = excluded.status, mention_id = excluded.mention_id,
                anchor_search = excluded.anchor_search, anchor_page_url = excluded.anchor_page_url, evidence = excluded.evidence
            WHERE (t.status, t.mention_id, t.anchor_search, t.anchor_page_url, t.evidence)
                IS DISTINCT FROM (excluded.status, excluded.mention_id, excluded.anchor_search, excluded.anchor_page_url, excluded.evidence)
            """, valeurs)
    return bilan


def fiche(c, mention_ids, *, personne=None):
    """Indications réservées à la fiche de travail. Une correction peut invalider l'ancrage."""
    return c.execute("""SELECT t.notice_type, t.notice_date, t.place, t.wording, t.anchor_page_url,
                               t.evidence->'period'->>0 AS period_from, t.evidence->'period'->>1 AS period_to
                        FROM pilot_index_entries t
                        JOIN mentions m ON m.id = t.mention_id
                        JOIN records r ON r.id = m.record_id
                        WHERE t.status = 'matched' AND t.mention_id = ANY(%(mentions)s) AND r.active
                          AND m.person IS NOT NULL AND (%(personne)s::bigint IS NULL OR m.person = %(personne)s)
                          AND m.search = t.anchor_search AND r.page_url = t.anchor_page_url
                          AND r.type = t.evidence->'anchor'->>'type' AND r.date = t.evidence->'anchor'->>'date'
                          AND coalesce(m.data->>'line', '') = t.evidence->'anchor'->>'line'
                          AND (m.data->>'role') IS NOT DISTINCT FROM (t.evidence->'anchor'->>'role')
                          AND NOT EXISTS (
                              SELECT 1 FROM jsonb_array_elements_text(t.evidence->'candidate_mentions') x(id)
                              JOIN mentions n ON n.id = x.id::bigint
                              JOIN records s ON s.id = n.record_id
                              WHERE s.active AND n.person IS NOT NULL AND n.person <> m.person
                          )
                        ORDER BY t.notice_date DESC, t.notice_type, t.place, t.source_key""",
                     {"mentions": list(mention_ids), "personne": personne}).fetchall()
