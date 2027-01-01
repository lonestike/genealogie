"""Connexion PostgreSQL, création du schéma et données de départ."""
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

ICI = Path(__file__).parent
pool: ConnectionPool = None


def ouvrir(url=None):
    global pool
    pool = ConnectionPool(url or os.environ["DATABASE_URL"], min_size=1, max_size=int(os.environ.get("DB_POOL", "10")),
                          kwargs={"row_factory": dict_row}, open=True)
    pool.wait(60)
    preparer()


def fermer():
    pool.close()


@contextmanager
def tx():
    """Une transaction : tout est enregistré, ou rien."""
    with pool.connection() as c:
        yield c


def preparer():
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(814)")       # un seul démarrage à la fois prépare la base
        c.execute((ICI / "schema.sql").read_text(encoding="utf8"))
        for f in sorted((ICI / "donnees").glob("communes-*.json")):
            brut = f.read_bytes()
            empreinte = hashlib.sha256(brut).hexdigest()
            if not c.execute("""INSERT INTO loaded_maps VALUES (%s, %s) ON CONFLICT (file) DO UPDATE SET hash = excluded.hash
                                WHERE loaded_maps.hash <> excluded.hash RETURNING file""", (f.name, empreinte)).fetchone():
                continue
            communes = json.loads(brut)
            c.cursor().executemany(
                """INSERT INTO communes (code, name, department, parent_name, lon, lat, contour, neighbours)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (code) DO UPDATE SET name = excluded.name,
                   parent_name = excluded.parent_name, lon = excluded.lon, lat = excluded.lat,
                   contour = excluded.contour, neighbours = excluded.neighbours""",
                [(x["code"], x["name"], x["department"], x["parent_name"], x["lon"], x["lat"], Jsonb(x["contour"]), x["neighbours"])
                 for x in communes])
        c.execute("""INSERT INTO lots (commune) SELECT code FROM communes
                     WHERE NOT EXISTS (SELECT 1 FROM lots WHERE commune = code AND register_id IS NULL)""")
        for r in json.loads((ICI / "donnees/registres-pilote.json").read_text(encoding="utf8")):
            c.execute("""INSERT INTO registers (commune, url, kind, title, year_from, year_to, credit)
                         SELECT code, %(url)s, %(kind)s, %(title)s, %(year_from)s, %(year_to)s, %(credit)s FROM communes
                         WHERE code = %(commune)s ON CONFLICT DO NOTHING""", r)
