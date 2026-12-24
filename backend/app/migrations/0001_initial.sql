-- PrintGuard initial schema
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
  username      TEXT PRIMARY KEY,
  password_hash TEXT NOT NULL,
  created_at    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  username   TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS printers (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  ip         TEXT NOT NULL,
  port       INTEGER NOT NULL DEFAULT 3030,
  settings   TEXT NOT NULL DEFAULT '{}',
  attributes TEXT,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
  id                  TEXT PRIMARY KEY,
  printer_id          TEXT NOT NULL,
  filename            TEXT,
  task_id             TEXT,
  status              TEXT NOT NULL,
  started_at          REAL NOT NULL,
  ended_at            REAL,
  duration_s          REAL,
  layers              INTEGER,
  filament_estimate_m REAL,
  filament_measured   INTEGER NOT NULL DEFAULT 0,
  meta                TEXT NOT NULL DEFAULT '{}',
  timelapse_path      TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_printer ON jobs(printer_id, started_at);

CREATE TABLE IF NOT EXISTS failures (
  id                TEXT PRIMARY KEY,
  printer_id        TEXT NOT NULL,
  job_id            TEXT,
  category          TEXT NOT NULL,
  mode              TEXT NOT NULL,
  detected_at       REAL NOT NULL,
  resolved_at       REAL,
  confidence        REAL,
  explanation       TEXT,
  evidence          TEXT NOT NULL DEFAULT '{}',
  action            TEXT,
  feedback_accurate INTEGER,
  feedback_note     TEXT,
  feedback_at       REAL
);
CREATE INDEX IF NOT EXISTS idx_failures_printer ON failures(printer_id, detected_at);

CREATE TABLE IF NOT EXISTS events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  printer_id TEXT,
  at         REAL NOT NULL,
  type       TEXT NOT NULL,
  message    TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_printer ON events(printer_id, at);
CREATE INDEX IF NOT EXISTS idx_events_at ON events(at);

CREATE TABLE IF NOT EXISTS ai_stats (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  at              REAL NOT NULL,
  endpoint        TEXT,
  model           TEXT,
  ok              INTEGER,
  latency_ms      REAL,
  prompt_tokens   INTEGER,
  completion_tokens INTEGER,
  error           TEXT
);

CREATE TABLE IF NOT EXISTS maintenance (
  id             TEXT PRIMARY KEY,
  printer_id     TEXT,
  name           TEXT NOT NULL,
  interval_hours REAL NOT NULL,
  last_done_at   REAL,
  notes          TEXT,
  created_at     REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS baselines (
  id         TEXT PRIMARY KEY,
  printer_id TEXT NOT NULL,
  kind       TEXT NOT NULL,
  filename   TEXT,
  data       TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_baselines_printer ON baselines(printer_id, kind);