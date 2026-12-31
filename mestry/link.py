"""Rule-based record linkage (rules-v1). Conservative: no corroboration, no automatic link."""
import json, re, unicodedata
from collections import defaultdict
from difflib import SequenceMatcher

RULES = "rules-v1"
ACCEPT, REVIEW, MAX_GAP = 9, 7, 3
PARTICLES = re.compile(r"^(le|la|l|de|du|d)\s+")

def norm(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z]+", " ", s).strip()

def surname_key(s):
    s = norm(s)
    s = PARTICLES.sub(lambda m: m.group(1), s).replace(" ", "")
    for x, y in (("y", "i"), ("ph", "f"), ("eau", "o"), ("au", "o"), ("ll", "l"), ("tt", "t"),
                 ("nn", "n"), ("ff", "f"), ("ss", "s"), ("oi", "oi")):
        s = s.replace(x, y)
    return re.sub(r"[stdx]$", "", s)

def close(a, b):
    return bool(a and b) and (a == b or (min(len(a), len(b)) > 4 and SequenceMatcher(None, a, b).ratio() >= .85))

def given_score(a, b):
    a, b = norm(a).split(), norm(b).split()
    if not a or not b: return 0
    if close(a[0], b[0]): return 3
    return 2 if any(close(x, y) for x in a for y in b) else 0

def load(db):
    M = {r["id"]: dict(r) for r in db.execute(
        "SELECT m.*, r.type rtype, r.date rdate, r.id rid FROM mention m JOIN record r ON r.id=m.record_id")}
    for m in M.values():
        m["kin"], m["names"] = defaultdict(set), {surname_key(m["surname"])} - {""}
    for r in db.execute("SELECT a,b,type FROM relation"):
        a, b, t = r["a"], r["b"], r["type"]
        if t == "spouse_of": M[a]["kin"]["spouse"].add(b); M[b]["kin"]["spouse"].add(a)
        elif t == "child_of": M[a]["kin"]["parent"].add(b); M[b]["kin"]["child"].add(a)
        elif t == "sibling_of": M[a]["kin"]["sibling"].add(b); M[b]["kin"]["sibling"].add(a)
        elif t == "stepchild_of": M[a]["kin"]["step"].add(b)
    for m in M.values():                     # a stepchild of X is the child of X's spouse
        for x in m["kin"]["step"]:
            for s in M[x]["kin"]["spouse"]: M[s]["kin"]["child"].add(m["id"]); m["kin"]["parent"].add(s)
    for m in M.values():                     # a wife may be listed under her husband's name
        if m["sex"] == "F":
            m["alias"] = {surname_key(M[s]["surname"]) for s in m["kin"]["spouse"]} - {""} - m["names"]
        else: m["alias"] = set()
    return M

def name_ok(M, i, j):
    a, b = M[i], M[j]
    return given_score(a["given"], b["given"]) and any(close(x, y) for x in a["names"] | a["alias"] for y in b["names"] | b["alias"])

def compare(M, i, j, known=frozenset()):
    """Return (score, evidence) or None if impossible."""
    a, b = M[i], M[j]
    if a["rid"] == b["rid"] or {a["sex"], b["sex"]} == {"M", "F"}: return None
    ev, s = [], 0
    g = given_score(a["given"], b["given"])
    if not g: return None
    s += g; ev.append(f"given +{g}")
    if a["birth_year"] and b["birth_year"]:
        gap = abs(a["birth_year"] - b["birth_year"])
        if gap > MAX_GAP: return None
        p = 2 if gap <= 1 else 1
        s += p; ev.append(f"birth gap {gap}y +{p}")
    if len(a["birth_date"] or "") == 10 and len(b["birth_date"] or "") == 10:
        if a["birth_date"] == b["birth_date"]: s += 4; ev.append("same birth date +4")
        else: return None
    kin = 0
    for k in ("spouse", "parent", "child", "sibling"):
        for x in a["kin"][k]:
            if any(name_ok(M, x, y) or (min(x, y), max(x, y)) in known for y in b["kin"][k]):
                kin += 1; ev.append(f"same {k}: {M[x]['given']} {M[x]['surname']} +3")
    if any(close(x, y) for x in a["names"] for y in b["names"]): s += 3; ev.append("surname +3")
    elif any(close(x, y) for x in a["names"] | a["alias"] for y in b["names"] | b["alias"]): s += 2; ev.append("married name +2")
    elif "F" in (a["sex"], b["sex"]) and kin >= 2: ev.append("surname differs, 2+ relatives match")
    else: return None
    s += 3 * min(kin, 3)
    for f, label in (("birth_place", "birthplace"), ("occupation", "occupation")):
        if norm(a[f]) and norm(a[f]) == norm(b[f]): s += 1; ev.append(f"{label} +1")
    strong = kin or "same birth date +4" in ev
    return s, ev, "accepted" if s >= ACCEPT and strong else "review" if s >= REVIEW else None

def link(db):
    M = load(db); block = defaultdict(set)
    for i, m in M.items():                   # blocking: only compare plausible pairs
        for t in norm(m["given"]).split(): block[t[:3]].add(i)
    pairs = {(min(x, y), max(x, y)) for b in block.values() for x in b for y in b if x != y}
    db.execute("DELETE FROM link WHERE decided_by=?", (RULES,))
    known, before = set(), -1
    while len(known) > before:                # an accepted parent helps link the children, and so on
        before = len(known)
        for p in pairs:
            r = compare(M, *p, known)
            if r and r[2] == "accepted": known.add(p)
    for i, j in sorted(pairs):
        r = compare(M, i, j, known)
        if r and r[2]:
            db.execute("INSERT OR IGNORE INTO link VALUES (?,?,?,?,?,?)", (i, j, r[0], json.dumps(r[1], ensure_ascii=False), r[2], RULES))
    cluster(db, M); db.commit()

def cluster(db, M):
    """Merge best links first; refuse merges that put one record's two people, or incompatible births, together."""
    parent = {i: i for i in M}; members = {i: {i} for i in M}
    no = {(r["a"], r["b"]) for r in db.execute("SELECT a,b FROM link WHERE status='rejected'")}
    def find(x):
        while parent[x] != x: x = parent[x]
        return x
    q = "SELECT a,b FROM link WHERE status='accepted' ORDER BY decided_by='human' DESC, score DESC, a, b"
    for r in db.execute(q).fetchall():
        x, y = find(r["a"]), find(r["b"])
        if x == y: continue
        def bad(i, j):
            a, b = M[i], M[j]
            return a["rid"] == b["rid"] or (min(i, j), max(i, j)) in no or (
                a["birth_year"] and b["birth_year"] and abs(a["birth_year"] - b["birth_year"]) > MAX_GAP + 2)
        if any(bad(i, j) for i in members[x] for j in members[y]):
            db.execute("UPDATE link SET status='review' WHERE a=? AND b=? AND decided_by!='human'", (r["a"], r["b"])); continue
        parent[y] = x; members[x] |= members.pop(y)
    db.execute("DELETE FROM person_mention")
    db.executemany("INSERT INTO person_mention VALUES (?,?)", [(i, find(i)) for i in M])
