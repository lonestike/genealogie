import os
import uuid

import psycopg
import pytest

from app import comptes, db

BASE = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres@127.0.0.1:55432/postgres")


@pytest.fixture(scope="session")
def base():
    nom = "test_" + uuid.uuid4().hex[:8]
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {nom}")
    url = BASE.rsplit("/", 1)[0] + "/" + nom
    db.ouvrir(url)
    yield url
    db.fermer()
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f"DROP DATABASE {nom} WITH (FORCE)")


@pytest.fixture
def propre(base):
    """Remet la base à l'état de départ : communes et registres repérés, sans compte ni travail."""
    with db.tx() as c:
        c.execute("TRUNCATE users, invitations, sessions, login_failures, oauth_clients, oauth_grants, tokens, lots, readings, "
                  "differences, events, registers CASCADE")
        c.execute("UPDATE settings SET allow_same_user = false, agents_arbitrate = true")
    db.preparer()


@pytest.fixture
def gens(propre):
    out = {}
    for nom, role in (("Admin", "admin"), ("Anne", "contributor"), ("Bruno", "contributor"), ("Chloé", "contributor")):
        jeton = comptes.creer_compte(comptes.inviter(role), nom, "mot de passe long")
        out[nom] = comptes.session(jeton)
    return out
