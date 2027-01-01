"""Le site et le connecteur, par le réseau : comptes, OAuth, outils MCP, agents en parallèle."""
import asyncio
import base64
import hashlib
import json
import os
import re
import socket
import threading
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import uvicorn

from app import comptes, db

LECTURE = lambda vues, nom="Renouf": {"views": [{"view": v, "page_url": f"https://archives.calvados.fr/ark:/52329/abc/vue-{v}", "records": [{"type": "household", "date": "1901", "persons": [
    {"ref": "p1", "given": "Victor", "surname": "Leclerc", "mention": "chef"}, {"ref": "p2", "given": "Victoire", "surname": nom}]}]} for v in vues]}


@pytest.fixture(scope="module")
def site(base):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    from app import main
    ancien = db.pool
    os.environ["DATABASE_URL"] = base
    main.URL = main.modeles.env.globals["URL"] = f"http://localhost:{port}"
    srv = uvicorn.Server(uvicorn.Config(main.creer_app(), host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    while not srv.started:
        time.sleep(0.05)
    yield main.URL
    srv.should_exit = True
    t.join(10)
    db.pool = ancien


def client(site, user=None):
    k = httpx.Client(base_url=site, headers={"origin": site}, follow_redirects=False)
    if user:
        k.cookies.set("session", comptes.ouvrir_session(user["id"]))
    return k


async def appeler(site, jeton, outil, **args):
    async with httpx.AsyncClient(timeout=30) as k:
        r = await k.post(site + "/mcp", headers={"authorization": f"Bearer {jeton}", "accept": "application/json, text/event-stream"},
                         json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": outil, "arguments": args}})
        r.raise_for_status()
        r = r.json()["result"]
        texte = r["content"][0]["text"]
        return texte if r.get("isError") else json.loads(texte)


def oauth(site, user):
    k = client(site)
    meta = k.get("/.well-known/oauth-authorization-server").json()
    retour = "https://claude.ai/api/mcp/auth_callback"
    c = k.post(meta["registration_endpoint"], json={"client_name": "Claude", "redirect_uris": [retour], "token_endpoint_auth_method": "none",
                                                   "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}).json()
    verif = "v" * 64
    defi = base64.urlsafe_b64encode(hashlib.sha256(verif.encode()).digest()).rstrip(b"=").decode()
    r = k.get(meta["authorization_endpoint"], params=dict(response_type="code", client_id=c["client_id"], redirect_uri=retour, state="s1",
              code_challenge=defi, code_challenge_method="S256", resource=site + "/mcp", scope="travail"))
    page = r.headers["location"]
    assert "/connexion?suite=" in k.get(page).headers["location"]            # pas de compte, pas d'accord
    m = client(site, user)
    assert "claude.ai" in m.get(page).text
    ref = parse_qs(urlparse(page).query)["demande"][0]
    r = m.post("/autoriser", data=dict(demande=ref, accord="1"))
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert r.headers["location"].startswith(retour) and q["state"] == ["s1"]
    corps = dict(grant_type="authorization_code", code=q["code"][0], client_id=c["client_id"], redirect_uri=retour, code_verifier=verif, resource=site + "/mcp")
    assert k.post("/token", data={**corps, "code_verifier": "x" * 64}).status_code == 400
    t = k.post("/token", data=corps)
    assert t.status_code == 200, t.text
    assert k.post("/token", data=corps).status_code == 400                   # le code ne sert qu'une fois
    return k, c["client_id"], t.json()


def test_connexion_oauth_et_renouvellement(gens, site):
    k, cid, t = oauth(site, gens["Anne"])
    r = asyncio.run(appeler(site, t["access_token"], "etat_region", communes=["Mestry"], avec_voisines=False))
    assert r["communes"][0]["status"] == "en cours"
    n = k.post("/token", data=dict(grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=cid))
    assert n.status_code == 200
    r = k.post("/token", data=dict(grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=cid))
    assert r.json()["error"] == "invalid_grant"
    assert k.post("/mcp", headers={"authorization": "Bearer " + t["access_token"]}, json={}).status_code == 401
    fam = comptes.connexions(gens["Anne"]["id"])[0]["family"]
    comptes.revoquer(gens["Anne"]["id"], str(fam))
    assert k.post("/mcp", headers={"authorization": "Bearer " + n.json()["access_token"]}, json={}).status_code == 401


def test_trois_agents_finissent_une_commune_ensemble(gens, site):
    jetons = {n: comptes.jeton_personnel(gens[n]["id"], "agent " + n, site + "/mcp") for n in ("Anne", "Bruno", "Chloé")}
    inv = {"registers": [{"url": "https://archives.calvados.fr/ark:/52329/abc", "kind": "census", "title": "Recensements", "year_from": 1836, "year_to": 1906, "n_views": 38}]}

    async def agent(nom):
        j, faits, vide = jetons[nom], 0, 0
        while vide < 6:
            l = await appeler(site, j, "prendre_lot", communes=["Vouilly"], avec_voisines=False)
            if not l["lot"]:
                vide += 1
                await asyncio.sleep(0.15)
                continue
            vide = 0
            faits += 1
            if "desaccords" in l:
                r = await appeler(site, j, "trancher_lot", bail=l["bail"], decisions=[{"difference": d["difference"], "choice": "a" if d["a"] == "Renouf" else "b"} for d in l["desaccords"]])
            elif l["travail"] == "inventaire":
                r = await appeler(site, j, "rendre_inventaire", bail=l["bail"], modele="m", inventaire=inv)
            else:                                    # Bruno lit mal une vue sur dix
                lec = LECTURE(l["vues"])
                if nom == "Bruno":
                    for v in lec["views"]:
                        if v["view"] % 10 == 0:
                            v["records"][0]["persons"][1]["surname"] = "Renoux"
                r = await appeler(site, j, "rendre_lecture", bail=l["bail"], modele="m", lecture=lec)
            assert isinstance(r, dict), r
        return faits

    async def tous():
        return await asyncio.gather(*map(agent, jetons))
    faits = asyncio.run(tous())
    with db.tx() as c:
        e = c.execute("SELECT * FROM commune_status WHERE code = '14763'").fetchone()
        noms = c.execute("""SELECT DISTINCT p->>'surname' s FROM lots, jsonb_path_query(result, '$.views[*].records[*].persons[*]') p""").fetchall()
        doubles = c.execute("SELECT 1 FROM readings GROUP BY lot_id, user_id HAVING count(*) > 1").fetchall()
    assert e["status"] == "complete" and e["views_validated"] == 38, e
    assert {n["s"] for n in noms} == {"Leclerc", "Renouf"} and not doubles and all(faits)


def test_erreurs_lisibles_par_l_agent(gens, site):
    j = comptes.jeton_personnel(gens["Anne"]["id"], "a", site + "/mcp")
    assert "Commune inconnue" in asyncio.run(appeler(site, j, "prendre_lot", communes=["Atlantide"]))
    assert "Bail inconnu" in asyncio.run(appeler(site, j, "liberer_lot", bail="x"))


def test_compte_sur_invitation_et_roles(gens, site):
    k = client(site)
    lien = "/invitation/" + comptes.inviter("contributor")
    assert k.post(lien, data=dict(nom="Denis", mdp="court")).status_code == 400
    r = k.post(lien, data=dict(nom="Denis", mdp="assez long pour ça"))
    assert r.status_code == 303 and "HttpOnly" in r.headers["set-cookie"]
    assert k.get(lien).status_code == 400
    assert k.get("/equipe").status_code == 403
    assert client(site).post("/connexion", data=dict(nom="denis", mdp="mauvais")).status_code == 400
    assert client(site).post("/connexion", data=dict(nom="denis", mdp="assez long pour ça", suite="//mechant.example")).headers["location"] == "/"
    k.headers["origin"] = "https://mechant.example"
    assert k.post("/region", data=dict(communes="14428")).status_code == 403


def test_lecture_cachee_avant_contre_lecture(gens, site):
    from app import travail
    from test_travail import inventaire
    l = travail.prendre(gens["Anne"]["id"], ["Vouilly"], False)
    travail.rendre(gens["Anne"]["id"], l["bail"], inventaire(), "m", "a")
    u = f"/lot/{l['lot']}"
    assert "exemple0" in client(site, gens["Anne"]).get(u).text
    assert "exemple0" not in client(site, gens["Bruno"]).get(u).text
    assert "exemple0" in client(site, gens["Admin"]).get(u).text
    assert client(site).get(u).status_code == 303


def test_toutes_les_pages_s_affichent(gens, site):
    k = client(site, gens["Admin"])
    for u in ("/", "/commune/14428", "/a-valider", "/agent", "/equipe", "/connexion", "/procedure", "/api/etats", "/api/contours", "/static/carte.js"):
        assert k.get(u).status_code == 200, u
    assert k.get("/commune/99999").status_code == 404


def test_demelage_par_le_reseau(site, gens):
    """Le calcul se fait tout seul après une validation, un agent juge, et les pages montrent les sources."""
    from test_demelage import doute, famille, mention
    famille(), doute()
    for n in ("Anne", "Bruno"):
        jeton = comptes.jeton_personnel(gens[n]["id"], "test", site + "/mcp")
        l = asyncio.run(appeler(site, jeton, "prendre_lot", communes=["Vouilly"], travail_voulu="demelage"))
        assert l["travail"] == "démêlage"
        assert asyncio.run(appeler(site, jeton, "mes_lots"))["lots"][0]["bail"] == l["bail"]
        r = asyncio.run(appeler(site, jeton, "rendre_demelage", bail=l["bail"], modele="essai",
                                verdicts=[dict(lien=x["lien"], verdict="meme", raison="même métier") for x in l["liens"]]))
        assert "Verdicts" in r["message"]
    for _ in range(100):
        if mention("Gatien", "1896")["person"] == mention("Gatien", "1901")["person"]:
            break
        time.sleep(0.1)
    i = mention("Zélie", "1906")["id"]
    f = asyncio.run(appeler(site, jeton, "fiche_personne", personne=i))
    assert len(f["documents"]) == 2
    m, a = client(site, gens["Anne"]), client(site, gens["Admin"])
    page = m.get(f"/personne/{i}").text
    assert "vue-1" in page and "maison 4" in page and "en désaccord" in page and f"""<a href="/personne/{mention("Octavie", "1886")["id"]}">Octavie Tourval</a>""" in page and "2 mars 1886" in page
    assert "À vérifier" in page and "Vue compacte" in page and "Arbre graphique" in page and "Arbre familial" in page and "Contrôlée" in page and "pastille" in page
    assert "Zélie Brécourt" in m.get("/personnes?q=brecourt").text and "2 documents" in m.get("/personnes?commune=Vouilly").text and "contrôlé" in m.get("/personnes?commune=Vouilly").text
    assert "personnes reconstituées" in m.get("/commune/14763").text
    with db.tx() as c:
        lien = c.execute("SELECT id FROM links WHERE decided_by = 'agents'").fetchone()["id"]
    assert "même métier" in m.get(f"/lien/{lien}").text
    assert m.post(f"/lien/{lien}", data={"verdict": "different"}).status_code == 400
    assert a.post(f"/lien/{lien}", data={"verdict": "different"}).status_code == 303
    assert client(site).get(f"/personne/{i}").status_code == 303                  # réservé aux membres
    assert a.get("/a-valider").status_code == 200 and m.get("/personne/999999").status_code == 400
