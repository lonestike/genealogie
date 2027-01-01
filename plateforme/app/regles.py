"""Règles de rapprochement : « ces deux mentions sont la même personne ». Aucun accès à la base.

Prudentes : sans proche commun ni date exacte commune, un lien reste à démêler par un agent ou un validateur.
"""
import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from functools import lru_cache

ACCEPTE, DOUTEUX, ECART_MAX = 9, 7, 3
RANG_DECISION = {"human": 0, "agents": 1, "rules": 2}
PROCHES = {"spouse": "conjoint", "parent": "parent", "child": "enfant", "sibling": "frère ou sœur"}


@lru_cache(100_000)
def norme(s):
    s = "".join(c for c in unicodedata.normalize("NFD", (s or "").lower()) if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z]+", " ", s).strip()


@lru_cache(100_000)
def cle_nom(s):
    """Une même clé pour les graphies courantes d'un nom : Roibet et Roybet, Hamel et Hamelle."""
    s = re.sub(r"^(le|la|l|de|du|d)\s+", r"\1", norme(s)).replace(" ", "")
    for x, y in (("y", "i"), ("ph", "f"), ("eau", "o"), ("au", "o"), ("ll", "l"), ("tt", "t"), ("nn", "n"), ("ff", "f"), ("ss", "s")):
        s = s.replace(x, y)
    return re.sub(r"[stdx]$", "", s)


def cles_nom(s):
    """« Le Coquet » peut aussi être écrit « Coquet »."""
    return {cle_nom(s), cle_nom(re.sub(r"^(le|la) ", "", norme(s)))} - {""}


@lru_cache(500_000)
def proche(a, b):
    return bool(a and b) and (a == b or (min(len(a), len(b)) > 4 and SequenceMatcher(None, a, b).ratio() >= .85))


@lru_cache(500_000)
def note_prenom(a, b):
    a, b = norme(a).split(), norme(b).split()
    if not a or not b:
        return 0
    if proche(a[0], b[0]):
        return 3
    return 2 if any(proche(x, y) for x in a for y in b) else 0


def completer(M, relations):
    """M : {id: mention}, avec acte, genre, date, surname, given, sex, naissance, birth_date, birth_place, occupation, deceased.
    Ajoute à chaque mention ses proches et ses noms possibles."""
    for m in M.values():
        m["proches"], m["noms"] = defaultdict(set), cles_nom(m["surname"])
    for a, t, b in relations:
        if t == "spouse_of":
            M[a]["proches"]["spouse"].add(b); M[b]["proches"]["spouse"].add(a)
        elif t == "child_of":
            M[a]["proches"]["parent"].add(b); M[b]["proches"]["child"].add(a)
        elif t == "sibling_of":
            M[a]["proches"]["sibling"].add(b); M[b]["proches"]["sibling"].add(a)
        elif t == "stepchild_of":
            M[a]["proches"]["step"].add(b)
    for i, m in M.items():                       # l'enfant du conjoint est l'enfant de l'autre époux
        for x in list(m["proches"]["step"]):
            for s in list(M[x]["proches"]["spouse"]):
                M[s]["proches"]["child"].add(i); m["proches"]["parent"].add(s)
    for m in M.values():
        for e in list(m["proches"]["child"]):
            m["proches"]["grandchild"] |= M[e]["proches"]["child"]
    for m in M.values():                         # un enfant reconnu au mariage de ses parents prend le nom du père
        if m["genre"] == "marriage":
            for p in m["proches"]["parent"]:
                if M[p]["sex"] == "M":
                    m["noms"] = m["noms"] | cles_nom(M[p]["surname"])
    for m in M.values():                         # une épouse peut être inscrite sous le nom de son mari
        m["alias"] = {k for s in m["proches"]["spouse"] for k in cles_nom(M[s]["surname"])} - m["noms"] if m["sex"] == "F" else set()


def noms_compatibles(a, b):
    """Nom propre contre nom propre, ou contre nom d'épouse. Deux noms d'épouse seuls ne prouvent rien."""
    return any(proche(x, y) for x in a["noms"] for y in b["noms"] | b["alias"]) or any(proche(x, y) for x in a["alias"] for y in b["noms"])


def paire(i, j):
    return (i, j) if i < j else (j, i)


def dire(m):
    return f"{m['given']} {m['surname']}".strip()


def comparer(M, i, j, connus=frozenset()):
    """Rend (note, preuves, statut, atouts), ou None si c'est impossible. Statut : accepted, open, ou None si trop faible."""
    a, b = M[i], M[j]
    if a["acte"] == b["acte"] or {a["sex"], b["sex"]} == {"M", "F"}:
        return None
    for x, y in ((a, b), (b, a)):                # dit mort dans un document, vivant dans un document plus récent
        if x["deceased"] and not y["deceased"] and (y["date"] or "")[:4] > (x["date"] or "9999")[:4]:
            return None
    menages = a["genre"] == b["genre"] == "household"
    if menages and a["date"] == b["date"]:       # une seule inscription par personne et par recensement
        return None
    p = note_prenom(a["given"], b["given"])
    if not p:
        return None
    lies = lambda k, q: [x for x in a["proches"][k] for y in b["proches"][q] if paire(x, y) in connus]
    note, preuves, atouts = p, [f"prénom +{p}"], {"prénom"} if p == 3 else set()
    exactes = len(a["birth_date"] or "") == 10 == len(b["birth_date"] or "")
    if a["naissance"] and b["naissance"]:
        ecart = abs(a["naissance"] - b["naissance"])
        if ecart > ECART_MAX:
            # Les registres se trompent d'âge. Un proche déjà relié l'emporte, sauf entre deux dates exactes.
            if p < 3 or not a["noms"] & b["noms"] or exactes:
                return None
            # Même père, même prénom : deux sœurs peuvent s'appeler Marie. Donc entre recensements, et pour un petit écart.
            fratrie = menages and ecart <= ECART_MAX + 2 and lies("parent", "parent")
            if not (lies("spouse", "spouse") or lies("child", "child") or fratrie):
                return None
            preuves.append(f"années de naissance en désaccord : {a['naissance']} et {b['naissance']}"); atouts.add("désaccord")
        else:
            n = 2 if ecart <= 1 else 1
            note += n; preuves.append(f"{ecart} an{'s' if ecart > 1 else ''} d'écart à la naissance +{n}")
            if ecart <= 1:
                atouts.add("âge")
    if exactes:
        if a["birth_date"] != b["birth_date"]:
            return None
        note += 4; preuves.append("même date de naissance +4"); atouts.add("date")
    communs = 0
    for k, mot in PROCHES.items():
        for x in sorted(a["proches"][k]):
            if any(paire(x, y) in connus or note_prenom(M[x]["given"], M[y]["given"]) and noms_compatibles(M[x], M[y]) for y in b["proches"][k]):
                communs += 1; preuves.append(f"même {mot} : {dire(M[x])} +3")
    for k1, k2 in (("child", "grandchild"), ("grandchild", "child")):
        # un recensement range un petit-fils parmi les enfants du chef ; l'acte de naissance distingue la mère de la grand-mère
        chef, acte = (a, b) if k1 == "child" else (b, a)
        if chef["genre"] == "household" and acte["genre"] in ("birth", "baptism") and (x := lies(k1, k2)):
            if not any(note_prenom(M[e]["given"], chef["given"]) >= 3 for e in acte["proches"]["child"]):
                communs += 1; preuves.append(f"même petit-enfant : {dire(M[x[0]])} +3")
    if any(proche(x, y) for x in a["noms"] for y in b["noms"]):
        note += 3; preuves.append("nom +3"); atouts.add("nom")
    elif communs and noms_compatibles(a, b):
        note += 2; preuves.append("nom d'épouse +2")
    elif "F" in (a["sex"], b["sex"]) and communs >= 2:
        preuves.append("nom différent, mais au moins 2 proches communs")
    else:
        return None
    note += 3 * min(communs, 3)
    for f, mot in (("birth_place", "même lieu de naissance"), ("occupation", "même métier")):
        if norme(a[f]) and norme(a[f]) == norme(b[f]):
            note += 1; preuves.append(mot + " +1")
    solide = communs or "date" in atouts
    return note, preuves, "accepted" if note >= ACCEPTE and solide else "open" if note >= DOUTEUX else None, atouts


def groupe(m):
    """Une personne figure une fois par recensement ; les actes se comparent un à un."""
    return ("recensement", m["date"]) if m["genre"] == "household" else ("acte", m["acte"])


def candidats(M, permis):
    """Les seules paires à comparer : prénom proche, et nom proche ou même proche parent."""
    blocs = defaultdict(set)
    for i, m in M.items():
        prenoms = {t.removeprefix("h")[:3] for t in norme(m["given"]).split()}
        noms = {c for n in m["noms"] | m["alias"] for c in (n[:2], n[-3:])}
        famille = {(k, c) for k in ("spouse", "parent", "child") for x in m["proches"][k]
                   for n in M[x]["noms"] for c in (n[:2],)} if m["sex"] == "F" else set()
        for p in prenoms:
            for c in noms | famille:
                blocs[p, c].add(i)
    return {paire(x, y) for b in blocs.values() for x in b for y in b if x < y and permis(M[x], M[y])}


def rapprocher(M, decides, permis=lambda a, b: True):
    """decides : {(a, b): statut} pour les liens déjà jugés, que les règles ne touchent pas.
    Rend {(a, b): (note, preuves, statut)} pour les autres."""
    paires = sorted(candidats(M, permis) - set(decides))
    acquis = {p for p, s in decides.items() if s == "accepted"}
    connus, avant, seuls = set(acquis), -1, set()
    while len(connus) > avant:                   # un proche relié aide à relier les autres, et ainsi de suite
        avant = len(connus)
        R = {p: r for p in paires if (r := comparer(M, *p, connus)) and r[2]}
        nouveaux = {p for p, r in R.items() if r[2] == "accepted"} - connus
        if nouveaux:
            connus |= nouveaux
            continue
        rivaux = defaultdict(set)
        for i, j in [*R, *acquis]:
            rivaux[i, groupe(M[j])].add(j); rivaux[j, groupe(M[i])].add(i)
        seuls = {(i, j) for (i, j), r in R.items() if r[2] == "open" and {"prénom", "nom", "âge"} <= r[3]
                 and len(rivaux[i, groupe(M[j])]) == 1 == len(rivaux[j, groupe(M[i])])}
        connus |= seuls
    return {p: (r[0], r[1] + ["seul candidat"], "accepted") if p in seuls and r[2] == "open" else r[:3] for p, r in R.items()}


def ecart_naissance(a, b):
    return bool(a and b and abs(a - b) > ECART_MAX)


def regrouper(M, liens):
    """liens : [(a, b, accepté ?, rang, désaccord d'âge ?)]. Réunit les meilleurs d'abord (petit rang).
    Refuse de réunir deux personnes d'un même acte, ou des naissances incompatibles.
    Rend ({mention: personne}, {liens acceptés mais impossibles à appliquer})."""
    parent, membres, larges, conflits = {i: i for i in M}, {i: {i} for i in M}, set(), set()
    refuses = {(a, b) for a, b, oui, *_ in liens if not oui}

    def racine(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b, _, rang, desaccord in sorted((l for l in liens if l[2]), key=lambda l: (l[3], l[0], l[1])):
        x, y = racine(a), racine(b)
        if x == y:
            continue
        large = desaccord or x in larges or y in larges

        def impossible(i, j):
            m, n = M[i], M[j]
            return m["acte"] == n["acte"] or paire(i, j) in refuses or (
                not large and m["naissance"] and n["naissance"] and abs(m["naissance"] - n["naissance"]) > ECART_MAX + 2)
        if any(impossible(i, j) for i in membres[x] for j in membres[y]):
            conflits.add((a, b))
            continue
        x, y = min(x, y), max(x, y)              # le plus petit numéro désigne la personne
        if large:
            larges.add(x)
        parent[y] = x
        membres[x] |= membres.pop(y)
    return {i: racine(i) for i in M}, conflits
