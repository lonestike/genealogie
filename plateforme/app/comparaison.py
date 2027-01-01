"""Compare deux lectures indépendantes et applique les décisions prises sur les désaccords.

Chaque désaccord est une opération sur la lecture A :
  field   la valeur diffère                  -> path = chemin de la valeur dans A
  only_a  élément lu par A seulement         -> path = chemin de l'élément dans A
  only_b  élément lu par B seulement         -> path = chemin de la liste dans A, at = position, b = l'élément
"""
import copy
import re
import unicodedata

CHAMPS = {"surname": "nom", "given": "prénom", "sex": "sexe", "age": "âge", "birth_date": "date de naissance",
          "birth_place": "lieu de naissance", "occupation": "métier", "deceased": "décédé", "role": "rôle", "mention": "mention"}
FICHE = {"type": "type", "number": "numéro", "date": "date", "place": "lieu",
         "house": "numéro de maison", "household": "numéro de ménage", "street": "rue ou hameau"}
REGISTRE = {"kind": "type", "year_from": "première année", "year_to": "dernière année", "n_views": "nombre de vues"}
TYPES = {"birth": "naissance", "baptism": "baptême", "marriage": "mariage", "banns": "publication", "death": "décès",
         "burial": "sépulture", "household": "ménage", "index": "entrée de table", "other": "autre"}
LIENS = {"child_of": "enfant de", "spouse_of": "conjoint de", "sibling_of": "frère ou sœur de", "stepchild_of": "beau-fils ou belle-fille de",
         "other_kin_of": "parent de", "servant_of": "au service de"}


def norme(v):
    """Ignore accents, casse, tirets et espaces, mais garde chaque lettre : Renouf et Renoux restent différents."""
    if not isinstance(v, str):
        return v
    v = unicodedata.normalize("NFKD", v.lower().replace("œ", "oe").replace("æ", "ae"))
    return re.sub(r"[^a-z0-9]", "", v)


def proche(a, b):
    """Ressemblance de 0 à 1 entre deux textes (distance d'édition)."""
    a, b = norme(a), norme(b)
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    ligne = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        avant, ligne[0] = ligne[0], i
        for j, y in enumerate(b, 1):
            avant, ligne[j] = ligne[j], min(ligne[j] + 1, ligne[j - 1] + 1, avant + (x != y))
    return 1 - ligne[-1] / max(len(a), len(b))


def sim_personne(a, b):
    s = 0.45 * proche(a["surname"], b["surname"]) + 0.4 * proche(a["given"], b["given"])
    return s + 0.15 * (norme(a["age"]) == norme(b["age"]) and norme(a["birth_date"]) == norme(b["birth_date"]))


def memes_maison(a, b):
    """Maisons vides : sans habitant, seuls le numéro et le hameau les distinguent. Un numéro n'a de sens qu'avec son hameau."""
    return all(norme(a.get(k, "")) == norme(b.get(k, "")) for k in ("house", "street"))


def sim_fiche(a, b):
    if a["type"] != b["type"]:
        return 0.0
    pa, pb = a["persons"], b["persons"]
    total = max(len(pa), len(pb))
    noms = sum(max((sim_personne(p, q) for q in pb), default=0) for p in pa) / total if total else (1.0 if memes_maison(a, b) else 0.3)
    memes = (norme(a["number"]) == norme(b["number"])) + (a["date"] == b["date"])
    return 0.8 * noms + 0.1 * memes


def aligner(a, b, sim, seuil):
    """Associe deux listes sans changer leur ordre. Rend [(i, j)], avec None quand l'élément manque d'un côté."""
    n, m = len(a), len(b)
    s = [[sim(x, y) for y in b] for x in a]
    t = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            t[i][j] = max(t[i + 1][j], t[i][j + 1], s[i][j] - seuil + t[i + 1][j + 1] if s[i][j] >= seuil else 0)
    out, i, j = [], 0, 0
    while i < n and j < m:
        if s[i][j] >= seuil and t[i][j] == s[i][j] - seuil + t[i + 1][j + 1]:
            out.append((i, j)); i += 1; j += 1
        elif t[i][j] == t[i + 1][j]:
            out.append((i, None)); i += 1
        else:
            out.append((None, j)); j += 1
    return out + [(k, None) for k in range(i, n)] + [(None, k) for k in range(j, m)]


def nom(p):
    return f"{p['given']} {p['surname']}".strip() or "sans nom"


def titre(f):
    return " ".join(x for x in (TYPES[f["type"]], f["number"] and f"n° {f['number']}", f["date"],
                                f"({nom(f['persons'][0])})" if f["persons"] else "") if x)


def repere(f, vue=None, ligne=""):
    """Où regarder sur la page : « vue 115, page de droite, maison 12, ménage 14, ligne 8 »."""
    def dit(mot, v):
        return f"{mot} {v}" if v and norme(v) != "absent" else ""
    return ", ".join(x for x in (dit("vue", str(vue or "")), f.get("side") and f"page de {f['side']}", dit("page n°", f.get("page")), dit("acte n°", f.get("number")),
                                 dit("maison", f.get("house")), dit("ménage", f.get("household")), dit("", f.get("street")).strip(), dit("ligne", ligne)) if x)


def dire_liens(liens, noms):
    return " ; ".join(sorted(f"{noms.get(r['a'], r['a'])} {LIENS[r['type']]} {noms.get(r['b'], r['b'])}" for r in liens)) or "aucun lien"


def champs(a, b, noms, chemin, ou, out):
    for k, libelle in noms.items():
        x, y = a.get(k, ""), b.get(k, "")            # une lecture ancienne peut ne pas avoir tous les champs
        vide = ("", "absent")                        # « absent » et non relevé : rien à trancher
        if norme(x) != norme(y) and not (norme(x) in vide and norme(y) in vide):
            out.append(dict(kind="field", path=[*chemin, k], a=x, b=y, label=f"{ou}, {libelle}"))


def comparer_lectures(A, B):
    out = []
    vb = {v["view"]: v for v in B["views"]}
    for i, va in enumerate(A["views"]):
        b, ou = vb[va["view"]], f"Vue {va['view']}"
        if va["state"] != b["state"]:
            out.append(dict(kind="field", path=["views", i, "state"], a=va["state"], b=b["state"], label=f"{ou}, état de la page"))
        rang = 0
        for x, y in aligner(va["records"], b["records"], sim_fiche, 0.45):
            base = ["views", i, "records"]
            if y is None:
                rang = x + 1
                out.append(dict(kind="only_a", path=[*base, x], a=va["records"][x], b=None,
                                label=f"{ou}, {titre(va['records'][x])} : absent de la lecture B"))
            elif x is None:
                out.append(dict(kind="only_b", path=base, at=rang, a=None, b=b["records"][y],
                                label=f"{ou}, {titre(b['records'][y])} : absent de la lecture A"))
            else:
                rang = x + 1
                comparer_fiches(va["records"][x], b["records"][y], [*base, x], f"{ou}, {titre(va['records'][x])}", out)
    return out


def comparer_fiches(a, b, chemin, ou, out):
    champs(a, b, FICHE, chemin, ou, out)
    trad, rang = {}, 0                   # refs de B exprimées avec celles de A
    pris = {p["ref"] for p in a["persons"]}
    for x, y in aligner(a["persons"], b["persons"], sim_personne, 0.4):
        if y is None:
            rang = x + 1
            p = a["persons"][x]
            out.append(dict(kind="only_a", path=[*chemin, "persons", x], a=p, b=None, label=f"{ou}, {nom(p)} : absent de la lecture B"))
        elif x is None:
            p = dict(b["persons"][y])
            libre = next(f"p{n}" for n in range(1, 2000) if f"p{n}" not in pris)
            pris.add(libre)
            trad[p["ref"]] = p["ref"] = libre
            out.append(dict(kind="only_b", path=[*chemin, "persons"], at=rang, a=None, b=p, label=f"{ou}, {nom(p)} : absent de la lecture A"))
        else:
            rang = x + 1
            pa, pb = a["persons"][x], b["persons"][y]
            trad[pb["ref"]] = pa["ref"]
            champs(pa, pb, CHAMPS, [*chemin, "persons", x], f"{ou}, {nom(pa)}", out)
    rb = [{**r, "a": trad[r["a"]], "b": trad[r["b"]]} for r in b["relations"]]
    if cles(a["relations"]) != cles(rb):
        noms = {trad[p["ref"]]: nom(p) for p in b["persons"]} | {p["ref"]: nom(p) for p in a["persons"]}
        out.append(dict(kind="field", path=[*chemin, "relations"], a=a["relations"], b=rb, label=f"{ou}, liens de parenté",
                        texte_a=dire_liens(a["relations"], noms), texte_b=dire_liens(rb, noms)))


def cles(liens):
    sym = ("spouse_of", "sibling_of")
    return {(r["type"], *sorted((r["a"], r["b"]))) if r["type"] in sym else (r["type"], r["a"], r["b"]) for r in liens}


def comparer_inventaires(A, B):
    out, ib = [], {r["url"]: r for r in B["registers"]}
    for i, r in enumerate(A["registers"]):
        if r["url"] not in ib:
            out.append(dict(kind="only_a", path=["registers", i], a=r, b=None, label=f"{r['title']} : absent de la lecture B"))
        else:
            champs(r, ib[r["url"]], REGISTRE, ["registers", i], r["title"], out)
    ia = {r["url"] for r in A["registers"]}
    for r in B["registers"]:
        if r["url"] not in ia:
            out.append(dict(kind="only_b", path=["registers"], at=len(A["registers"]), a=None, b=r, label=f"{r['title']} : absent de la lecture A"))
    return out


def comparer(a, b):
    return comparer_inventaires(a, b) if "registers" in a else comparer_lectures(a, b)


def au(doc, chemin):
    for k in chemin:
        doc = doc[k]
    return doc


def valeurs_permises(op):
    """Les choix possibles : on ne peut écrire une autre valeur, ou dire « illisible », que pour un champ de texte."""
    texte = op["kind"] == "field" and isinstance(op["a"], str) and op["path"][-1] not in ("state", "type", "sex", "kind")
    entier = op["kind"] == "field" and type(op["a"]) is int
    return ("a", "b", "autre", "illisible") if texte else ("a", "b", "autre") if entier else ("a", "b")


def appliquer(A, decisions):
    """decisions : [(op, choix, valeur)]. Rend la version validée, sans modifier A."""
    doc = copy.deepcopy(A)
    retraits, ajouts = {}, {}
    for op, choix, valeur in decisions:
        if op["kind"] == "field":
            cible, k = au(doc, op["path"][:-1]), op["path"][-1]
            if choix == "b":
                cible[k] = op["b"]
            elif choix == "autre":
                cible[k] = int(valeur) if type(op["a"]) is int else valeur
            elif choix == "illisible":
                cible[k] = ""
                cible.setdefault("uncertain", []).append(k)
        elif op["kind"] == "only_a" and choix == "b":
            retraits.setdefault(tuple(op["path"][:-1]), set()).add(op["path"][-1])
        elif op["kind"] == "only_b" and choix == "b":
            ajouts.setdefault(tuple(op["path"]), []).append((op["at"], op["b"]))
    for chemin in sorted({*retraits, *ajouts}, key=len, reverse=True):       # du plus profond au moins profond
        liste, neuf = au(doc, chemin), []
        for i in range(len(liste) + 1):
            neuf += [x for at, x in ajouts.get(chemin, []) if at == i]
            if i < len(liste) and i not in retraits.get(chemin, ()):
                neuf.append(liste[i])
        liste[:] = neuf
    for v in doc.get("views", []):
        if v["state"] != "lue":
            v["records"] = []
        for f in v["records"]:
            refs = {p["ref"] for p in f["persons"]}
            f["relations"] = [r for r in f["relations"] if r["a"] in refs and r["b"] in refs]
    return doc
