-- Fact store (build spec section 7.1).
-- Columns marked "added" extend the spec schema. Nothing from the spec was removed.

CREATE TABLE IF NOT EXISTS run (             -- added: one row per pipeline run
  run_id        TEXT PRIMARY KEY,
  started       TEXT NOT NULL,
  settings_json TEXT,                        -- settings, rules and thresholds used
  models_json   TEXT,                        -- model names and versions, fallbacks in use
  note          TEXT
);

CREATE TABLE IF NOT EXISTS stage_log (       -- added: timing and counts per stage
  log_id      INTEGER PRIMARY KEY,
  run_id      TEXT NOT NULL,
  stage       TEXT NOT NULL,
  seconds     REAL,
  pages       INTEGER,
  counts_json TEXT
);

CREATE TABLE IF NOT EXISTS document (
  doc_id      INTEGER PRIMARY KEY,
  path        TEXT NOT NULL,
  title       TEXT,
  doc_role    TEXT,   -- schedule | report | drawing | boq | other
  sha256      TEXT NOT NULL,
  run_id      TEXT    -- added
);

CREATE TABLE IF NOT EXISTS page (
  page_id      INTEGER PRIMARY KEY,
  doc_id       INTEGER NOT NULL REFERENCES document(doc_id),
  page_no      INTEGER NOT NULL,     -- 1 based, as shown in a PDF viewer; sheet index for a workbook
  page_type    TEXT,   -- text | table | drawing | map | photo | blank
  has_text     INTEGER,
  route_method TEXT,   -- heuristic | mirage | sheet
  route_conf   REAL,
  status       TEXT,   -- read | unread | NULL before the readers ran
  stats_json   TEXT,   -- added: size, counts and the scan flag behind the decision
  unread_reason TEXT,  -- added
  label        TEXT,   -- added: sheet name for a workbook
  run_id       TEXT    -- added
);

CREATE TABLE IF NOT EXISTS text_block (     -- added: raw text blocks of stage 2a
  block_id   INTEGER PRIMARY KEY,
  doc_id     INTEGER NOT NULL REFERENCES document(doc_id),
  page_no    INTEGER NOT NULL,
  bbox_json  TEXT,
  text       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS raw_table (
  table_id    INTEGER PRIMARY KEY,
  doc_id      INTEGER NOT NULL REFERENCES document(doc_id),
  first_page  INTEGER NOT NULL,
  last_page   INTEGER NOT NULL,
  table_ref   TEXT,   -- caption or number as printed, else "p12-t1"
  table_class TEXT,   -- structure_schedule | section_schedule | boq
                      -- | summary_count | drawing_list | other
  reader      TEXT,   -- native | glmocr | ppstructure | sheet | titleblock
  cells_json  TEXT NOT NULL,
  caption     TEXT,   -- added: caption text as printed
  class_json  TEXT,   -- added: how the class was decided (method, decision)
  mapping_json TEXT,  -- added: column -> field with method and decision
  reader_conf REAL,   -- added: reader confidence when the reader gives one
  run_id      TEXT    -- added
);

CREATE TABLE IF NOT EXISTS record (
  record_id   INTEGER PRIMARY KEY,
  table_id    INTEGER REFERENCES raw_table(table_id),
  doc_id      INTEGER NOT NULL REFERENCES document(doc_id),
  kind        TEXT NOT NULL, -- structure | section | boq_item
                             -- | summary_count | drawing
  row_no      INTEGER,
  entity_id   INTEGER REFERENCES entity(entity_id),
  page_no     INTEGER,       -- added: page of the row
  row_role    TEXT,          -- added: item | subtotal | total
  valid       INTEGER,       -- added: 1 when the typed record validated
  run_id      TEXT           -- added
);

CREATE TABLE IF NOT EXISTS fact (
  fact_id     INTEGER PRIMARY KEY,
  record_id   INTEGER NOT NULL REFERENCES record(record_id),
  attribute   TEXT NOT NULL,
  value_norm  TEXT,          -- normalised value as JSON
  unit        TEXT,
  raw_text    TEXT NOT NULL, -- the cell text as read
  parsed_ok   INTEGER NOT NULL,
  doc_id      INTEGER NOT NULL,
  page_no     INTEGER NOT NULL,
  source_ref  TEXT NOT NULL, -- table, drawing or sheet reference
  bbox_json   TEXT,          -- x0, y0, x1, y1 in PDF points
  reader      TEXT NOT NULL,
  confidence  REAL,
  formula     TEXT           -- added: formula text of a sheet cell
);

CREATE TABLE IF NOT EXISTS entity (
  entity_id    INTEGER PRIMARY KEY,
  kind         TEXT NOT NULL,
  chainage_m   REAL,
  label        TEXT,
  match_prob   REAL,
  match_method TEXT,          -- exact | kev | fuzzy | single
  probs_json   TEXT,          -- added: the match decisions behind the entity
  run_id       TEXT           -- added
);

CREATE TABLE IF NOT EXISTS finding (
  finding_id  INTEGER PRIMARY KEY,
  run_id      TEXT NOT NULL,
  rule_id     TEXT NOT NULL,
  severity    TEXT NOT NULL, -- Critical | Major | Minor | Advisory
  entity_id   INTEGER REFERENCES entity(entity_id),
  fact_ids    TEXT NOT NULL, -- JSON list
  requirement TEXT,          -- clause or requirement relied upon
  message     TEXT NOT NULL, -- filled template
  action      TEXT NOT NULL, -- suggested compliance action
  probs_json  TEXT,          -- every model probability behind it
  route       TEXT NOT NULL, -- auto | review
  officer_decision TEXT,     -- accepted | rejected | NULL
  officer_note TEXT,
  detail_json TEXT,          -- added: values compared, difference, tolerance, evidence
  min_conf    REAL,          -- added: lowest calibrated model confidence behind it
  route_reason TEXT,         -- added: why the gate chose the route
  signature   TEXT,          -- added: stable key, carries officer decisions across reruns
  officer_class TEXT         -- added: why the officer rejected it (a label for calibration)
);

CREATE TABLE IF NOT EXISTS dropped_mismatch (  -- added: judge log of dropped mismatches
  drop_id     INTEGER PRIMARY KEY,
  run_id      TEXT NOT NULL,
  rule_id     TEXT NOT NULL,
  entity_id   INTEGER,
  fact_ids    TEXT NOT NULL,
  judge_class TEXT NOT NULL,  -- format_variant | rounding
  judge_method TEXT NOT NULL, -- normaliser | laya
  detail_json TEXT
);

CREATE TABLE IF NOT EXISTS model_call (
  call_id     INTEGER PRIMARY KEY,
  model       TEXT NOT NULL,
  input_hash  TEXT NOT NULL,
  question    TEXT,
  output_json TEXT NOT NULL,
  seconds     REAL
);

CREATE INDEX IF NOT EXISTS ix_fact_record ON fact(record_id);
CREATE INDEX IF NOT EXISTS ix_record_entity ON record(entity_id);
CREATE INDEX IF NOT EXISTS ix_record_table ON record(table_id);
CREATE INDEX IF NOT EXISTS ix_page_doc ON page(doc_id, page_no);
CREATE INDEX IF NOT EXISTS ix_finding_run ON finding(run_id);
