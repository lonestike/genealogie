PRAGMA foreign_keys = ON;
-- 1. SOURCES: what the archive holds. We keep links, never images.
CREATE TABLE IF NOT EXISTS source (
  ark TEXT PRIMARY KEY, base_url TEXT NOT NULL, commune TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('civil','parish','census','index')),
  title TEXT, credit TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS view (
  id TEXT PRIMARY KEY, ark TEXT NOT NULL REFERENCES source(ark),
  position INTEGER NOT NULL, page_url TEXT NOT NULL, image_url TEXT NOT NULL,
  UNIQUE (ark, position));
-- 2. READINGS: raw model output, immutable. Several per view (model/pass).
CREATE TABLE IF NOT EXISTS reading (
  id INTEGER PRIMARY KEY, view_id TEXT NOT NULL REFERENCES view(id),
  model TEXT NOT NULL, prompt_version TEXT NOT NULL, raw_json TEXT NOT NULL,
  usage_json TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (view_id, model, prompt_version));
-- 3. RECORDS & MENTIONS: what the page says. A mention is a name on a page, not a person.
CREATE TABLE IF NOT EXISTS record (
  id INTEGER PRIMARY KEY, reading_id INTEGER NOT NULL REFERENCES reading(id) ON DELETE CASCADE,
  type TEXT NOT NULL, number TEXT, date TEXT, place TEXT, margin_notes TEXT,
  continues INTEGER DEFAULT 0);        -- 1 = act runs on to the next view
CREATE TABLE IF NOT EXISTS mention (
  id INTEGER PRIMARY KEY, record_id INTEGER NOT NULL REFERENCES record(id) ON DELETE CASCADE,
  ref TEXT NOT NULL, role TEXT, surname TEXT, given TEXT, sex TEXT, age TEXT,
  birth_date TEXT, birth_year INTEGER, birth_place TEXT, occupation TEXT, residence TEXT,
  deceased INTEGER DEFAULT 0, uncertain TEXT, UNIQUE (record_id, ref));
CREATE TABLE IF NOT EXISTS relation (  -- as written in the record: a is <type> of b
  a INTEGER NOT NULL REFERENCES mention(id) ON DELETE CASCADE,
  b INTEGER NOT NULL REFERENCES mention(id) ON DELETE CASCADE,
  type TEXT NOT NULL, PRIMARY KEY (a, b, type));
-- 4. LINKS: our claims that two mentions are the same person. Reversible, with evidence.
CREATE TABLE IF NOT EXISTS link (
  a INTEGER NOT NULL REFERENCES mention(id) ON DELETE CASCADE,
  b INTEGER NOT NULL REFERENCES mention(id) ON DELETE CASCADE,
  score REAL NOT NULL, evidence TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('accepted','review','rejected')),
  decided_by TEXT NOT NULL,            -- rules-v1 / model name / human
  PRIMARY KEY (a, b), CHECK (a < b));
-- 5. PERSONS: derived from accepted links, rebuilt at will. Never edited by hand.
CREATE TABLE IF NOT EXISTS person_mention (
  mention_id INTEGER PRIMARY KEY REFERENCES mention(id) ON DELETE CASCADE,
  person_id INTEGER NOT NULL);
-- 6. GOLD: human truth, for measuring error.
CREATE TABLE IF NOT EXISTS gold (a INTEGER, b INTEGER, same INTEGER NOT NULL, PRIMARY KEY (a, b));
