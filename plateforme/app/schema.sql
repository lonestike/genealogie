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

-- 4. DÉMÊLAGE. Trois couches séparées : ce que dit la page, qui est qui, et les personnes qui en découlent.
-- Les mentions sont une copie, rangée par ligne, des lots validés. Elles gardent leur numéro quand un lot est corrigé ou relu.
ALTER TABLE settings ADD COLUMN IF NOT EXISTS relink boolean NOT NULL DEFAULT true;   -- des liens sont à recalculer
ALTER TABLE lots ADD COLUMN IF NOT EXISTS indexed boolean NOT NULL DEFAULT false;     -- mentions à jour pour ce lot
-- Lectures venues d'ailleurs, souvent partielles et lues une seule fois. Elles alimentent les fiches, marquées « pas encore contrôlées »,
-- mais ne valident aucune vue : la transcription validée d'un lot les remplace.
CREATE TABLE IF NOT EXISTS extracts (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, register_id bigint NOT NULL UNIQUE REFERENCES registers ON DELETE CASCADE,
  payload jsonb NOT NULL, reader text NOT NULL, note text NOT NULL DEFAULT '', indexed boolean NOT NULL DEFAULT false,
  imported_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS records (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, register_id bigint NOT NULL REFERENCES registers ON DELETE CASCADE,
  lot_id bigint REFERENCES lots ON DELETE CASCADE,    -- vide : vient d'une lecture importée
  commune text NOT NULL REFERENCES communes, view int NOT NULL, position int NOT NULL,
  page_url text NOT NULL, type text NOT NULL, date text NOT NULL, data jsonb NOT NULL,
  active boolean NOT NULL DEFAULT true);              -- faux quand son lot a été renvoyé à lire
CREATE INDEX IF NOT EXISTS records_register ON records (register_id, view);
CREATE TABLE IF NOT EXISTS mentions (                 -- un nom sur une page, pas encore une personne
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, record_id bigint NOT NULL REFERENCES records ON DELETE CASCADE,
  position int NOT NULL, data jsonb NOT NULL, birth_year int, search text NOT NULL,
  person bigint);                                     -- calculé : la plus petite mention de la même personne
CREATE INDEX IF NOT EXISTS mentions_record ON mentions (record_id);
CREATE INDEX IF NOT EXISTS mentions_person ON mentions (person);
CREATE TABLE IF NOT EXISTS pilot_index_entries (
  source_key text PRIMARY KEY, notice_type text NOT NULL CHECK (notice_type IN ('death', 'marriage')),
  notice_date text NOT NULL DEFAULT '', place text NOT NULL, wording text NOT NULL,
  status text NOT NULL CHECK (status IN ('matched', 'unmatched', 'ambiguous')),
  mention_id bigint REFERENCES mentions ON DELETE SET NULL,
  anchor_search text NOT NULL DEFAULT '', anchor_page_url text NOT NULL DEFAULT '', evidence jsonb NOT NULL);
CREATE INDEX IF NOT EXISTS pilot_index_mention ON pilot_index_entries (mention_id);
CREATE TABLE IF NOT EXISTS relations (                -- a est « type » de b, écrit dans le registre
  a bigint NOT NULL REFERENCES mentions ON DELETE CASCADE, b bigint NOT NULL REFERENCES mentions ON DELETE CASCADE,
  type text NOT NULL, wording text NOT NULL DEFAULT '',
  derived boolean NOT NULL DEFAULT false,             -- vrai pour un ménage coupé par un changement de page
  aside text NOT NULL DEFAULT '',                     -- calculé : un « enfant » de recensement que les actes contredisent
  PRIMARY KEY (a, b, type));
CREATE INDEX IF NOT EXISTS relations_b ON relations (b);
CREATE TABLE IF NOT EXISTS links (                    -- « a et b sont la même personne »
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  a bigint NOT NULL REFERENCES mentions ON DELETE CASCADE, b bigint NOT NULL REFERENCES mentions ON DELETE CASCADE,
  score int NOT NULL DEFAULT 0, evidence jsonb NOT NULL DEFAULT '[]',
  status text NOT NULL CHECK (status IN ('open', 'waiting', 'accepted', 'rejected', 'undecided')),
  auto boolean NOT NULL DEFAULT true,                 -- faux dès qu'un agent ou un validateur s'en mêle : les règles n'y touchent plus
  decided_by text NOT NULL DEFAULT 'rules' CHECK (decided_by IN ('rules', 'agents', 'human')), user_id bigint REFERENCES users,
  conflict boolean NOT NULL DEFAULT false,            -- accepté, mais incompatible avec d'autres liens
  lease_id uuid, leased_by bigint REFERENCES users, leased_until timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE (a, b), CHECK (a < b));
CREATE INDEX IF NOT EXISTS links_b ON links (b);
CREATE INDEX IF NOT EXISTS links_status ON links (status);
CREATE INDEX IF NOT EXISTS links_lease ON links (lease_id);
CREATE TABLE IF NOT EXISTS judgements (               -- l'avis d'un agent sur un lien, gardé même quand il ne compte plus
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, link_id bigint NOT NULL REFERENCES links ON DELETE CASCADE,
  user_id bigint NOT NULL REFERENCES users, agent text NOT NULL, model text NOT NULL, lease_id uuid,
  verdict text NOT NULL CHECK (verdict IN ('meme', 'different', 'indecidable')), reason text NOT NULL,
  discarded boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS judgements_link ON judgements (link_id);
CREATE TABLE IF NOT EXISTS rereads (                  -- relire un seul champ d'une seule page, pour lever un doute
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, mention_id bigint NOT NULL REFERENCES mentions ON DELETE CASCADE,
  field text NOT NULL, question text NOT NULL, links bigint[] NOT NULL, asked_by bigint NOT NULL REFERENCES users, asked_lease uuid,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'disputed', 'confirmed', 'corrected', 'unreadable')),
  before text NOT NULL, after text,
  lease_id uuid, leased_by bigint REFERENCES users, leased_until timestamptz, created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS rereads_mention ON rereads (mention_id, field);
CREATE TABLE IF NOT EXISTS reread_answers (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, reread_id bigint NOT NULL REFERENCES rereads ON DELETE CASCADE,
  user_id bigint NOT NULL REFERENCES users, agent text NOT NULL, model text NOT NULL, lease_id uuid,
  value text, note text NOT NULL DEFAULT '', created_at timestamptz NOT NULL DEFAULT now());   -- value NULL = illisible
CREATE INDEX IF NOT EXISTS reread_answers_reread ON reread_answers (reread_id);

-- Édition publique. Seul l'outil de publication y copie les éléments retenus.
CREATE TABLE IF NOT EXISTS publication_personnes (
  id uuid PRIMARY KEY, nom text NOT NULL, naissance text NOT NULL, annee int,
  recherche text NOT NULL, communes text[] NOT NULL, fiche jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS publication_identifiants (
  mention bigint PRIMARY KEY, id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
  personne uuid REFERENCES publication_personnes ON DELETE SET NULL);
CREATE INDEX IF NOT EXISTS publication_identifiants_personne ON publication_identifiants (personne);
CREATE TABLE IF NOT EXISTS publication_parentes (
  enfant uuid NOT NULL REFERENCES publication_personnes ON DELETE CASCADE,
  parent uuid NOT NULL REFERENCES publication_personnes ON DELETE CASCADE,
  preuve text NOT NULL CHECK (preuve IN ('acte', 'recensement')),
  PRIMARY KEY (enfant, parent, preuve), CHECK (enfant <> parent));
CREATE INDEX IF NOT EXISTS publication_parentes_parent ON publication_parentes (parent);
CREATE TABLE IF NOT EXISTS publication_conjoints (
  a uuid NOT NULL REFERENCES publication_personnes ON DELETE CASCADE,
  b uuid NOT NULL REFERENCES publication_personnes ON DELETE CASCADE,
  PRIMARY KEY (a, b), CHECK (a < b));
CREATE INDEX IF NOT EXISTS publication_conjoints_b ON publication_conjoints (b);

-- 5. ÉTAT D'UNE COMMUNE, toujours déduit des lots : personne ne le saisit.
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
