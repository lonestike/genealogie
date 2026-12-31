-- Appliqué à chaque démarrage : chaque instruction doit pouvoir être rejouée.

CREATE TABLE IF NOT EXISTS settings (
  only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
  allow_same_user boolean NOT NULL DEFAULT false,   -- un même compte peut faire les deux lectures
  agents_arbitrate boolean NOT NULL DEFAULT true);  -- un troisième agent peut trancher les désaccords
INSERT INTO settings DEFAULT VALUES ON CONFLICT DO NOTHING;

-- Cartes déjà chargées, avec leur empreinte : une carte mise à jour est rechargée au démarrage.
CREATE TABLE IF NOT EXISTS loaded_maps (file text PRIMARY KEY, hash text NOT NULL);

-- 1. PERSONNES ET ACCÈS. Aucun secret en clair : mots de passe en scrypt, jetons en SHA-256.
CREATE TABLE IF NOT EXISTS users (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name text NOT NULL, password_hash text NOT NULL,
  role text NOT NULL CHECK (role IN ('admin', 'validator', 'contributor')),
  active boolean NOT NULL DEFAULT true,
  focus text[] NOT NULL DEFAULT '{}', focus_neighbours boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS users_name ON users (lower(name));
CREATE TABLE IF NOT EXISTS invitations (
  token_hash text PRIMARY KEY, role text NOT NULL, created_by bigint REFERENCES users,
  created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL, used_by bigint REFERENCES users);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash text PRIMARY KEY, user_id bigint NOT NULL REFERENCES users, expires_at timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS login_failures (name text NOT NULL, at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS login_failures_name ON login_failures (name, at);
CREATE TABLE IF NOT EXISTS oauth_clients (
  client_id text PRIMARY KEY, data jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS oauth_grants (             -- demande de connexion, puis code à usage unique
  hash text PRIMARY KEY, kind text NOT NULL CHECK (kind IN ('request', 'code')),
  client_id text NOT NULL REFERENCES oauth_clients ON DELETE CASCADE,
  user_id bigint REFERENCES users, data jsonb NOT NULL, expires_at timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS tokens (
  hash text PRIMARY KEY, kind text NOT NULL CHECK (kind IN ('access', 'refresh', 'personal')),
  family uuid NOT NULL, user_id bigint NOT NULL REFERENCES users,
  client_id text NOT NULL, label text NOT NULL, scopes text[] NOT NULL, resource text,
  created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz);
CREATE INDEX IF NOT EXISTS tokens_family ON tokens (family);

-- 2. TERRITOIRE ET REGISTRES
CREATE TABLE IF NOT EXISTS communes (
  code text PRIMARY KEY, name text NOT NULL, department text NOT NULL, parent_name text,
  lon float8 NOT NULL, lat float8 NOT NULL, contour jsonb NOT NULL, neighbours text[] NOT NULL);
CREATE TABLE IF NOT EXISTS registers (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, commune text NOT NULL REFERENCES communes,
  url text NOT NULL, kind text NOT NULL CHECK (kind IN ('census', 'civil', 'parish', 'index')),
  title text NOT NULL, year_from int, year_to int, n_views int, credit text NOT NULL DEFAULT '',
  UNIQUE (commune, url));

-- 3. TRAVAIL. Un lot = l'inventaire d'une commune, ou quelques vues d'un registre.
CREATE TABLE IF NOT EXISTS lots (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  commune text NOT NULL REFERENCES communes, register_id bigint REFERENCES registers,
  view_from int, view_to int,
  stage text NOT NULL DEFAULT 'reading' CHECK (stage IN ('reading', 'second_reading', 'arbitration', 'validated')),
  lease_id uuid, leased_by bigint REFERENCES users, leased_until timestamptz,
  result jsonb, validated_how text, validated_by bigint REFERENCES users, validated_at timestamptz,
  CHECK ((register_id IS NULL) = (view_from IS NULL) AND (view_from IS NULL) = (view_to IS NULL)),
  CHECK (view_from <= view_to));
CREATE UNIQUE INDEX IF NOT EXISTS lots_inventory ON lots (commune) WHERE register_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS lots_views ON lots (register_id, view_from);
CREATE INDEX IF NOT EXISTS lots_commune ON lots (commune, stage);
CREATE TABLE IF NOT EXISTS readings (                 -- jamais modifiées ; un renvoi les marque écartées
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, lot_id bigint NOT NULL REFERENCES lots,
  lease_id uuid NOT NULL UNIQUE, user_id bigint NOT NULL REFERENCES users,
  agent text NOT NULL, model text NOT NULL, payload jsonb NOT NULL,
  discarded boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS readings_lot ON readings (lot_id);
CREATE TABLE IF NOT EXISTS differences (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, lot_id bigint NOT NULL REFERENCES lots ON DELETE CASCADE,
  position int NOT NULL, label text NOT NULL, op jsonb NOT NULL,
  choice text CHECK (choice IN ('a', 'b', 'autre', 'illisible')), value text, decided_by bigint REFERENCES users,
  UNIQUE (lot_id, position));
CREATE TABLE IF NOT EXISTS events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(),
  user_id bigint REFERENCES users, lot_id bigint REFERENCES lots, action text NOT NULL, detail text NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS events_lot ON events (lot_id);

-- 4. ÉTAT D'UNE COMMUNE, toujours déduit des lots : personne ne le saisit.
DROP VIEW IF EXISTS commune_status;
CREATE VIEW commune_status AS
WITH n AS (
  SELECT c.code, count(DISTINCT r.id) AS registers, count(DISTINCT r.id) FILTER (WHERE r.n_views IS NULL) AS uncounted,
    (SELECT stage FROM lots WHERE commune = c.code AND register_id IS NULL) AS inventory,
    count(l.id) AS lots,
    count(l.id) FILTER (WHERE l.stage = 'reading') AS to_read,
    count(l.id) FILTER (WHERE l.stage = 'second_reading') AS to_check,
    count(l.id) FILTER (WHERE l.stage = 'arbitration') AS disputed,
    count(l.id) FILTER (WHERE l.stage = 'validated') AS validated,
    count(l.id) FILTER (WHERE l.leased_until > now()) AS leased,
    coalesce(sum(l.view_to - l.view_from + 1), 0) AS views,
    coalesce(sum(l.view_to - l.view_from + 1) FILTER (WHERE l.stage = 'validated'), 0) AS views_validated
  FROM communes c LEFT JOIN registers r ON r.commune = c.code LEFT JOIN lots l ON l.register_id = r.id
  GROUP BY c.code)
SELECT n.*, coalesce((SELECT leased_until > now() FROM lots WHERE commune = n.code AND register_id IS NULL), false) AS inventory_leased,
  CASE
    WHEN inventory = 'validated' AND lots > 0 AND validated = lots AND uncounted = 0 THEN 'complete'
    WHEN (lots > 0 AND to_read = 0 AND uncounted = 0) OR inventory IN ('second_reading', 'arbitration') THEN 'a_valider'
    WHEN registers > 0 OR EXISTS (SELECT 1 FROM lots WHERE commune = n.code AND leased_until > now()) THEN 'en_cours'
    ELSE 'a_faire' END AS status
FROM n;
