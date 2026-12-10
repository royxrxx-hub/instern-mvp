"""SQLite storage. Plain SQL so moving to Postgres later is mostly a driver swap."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    wa_id TEXT UNIQUE NOT NULL,
    name TEXT,
    state TEXT NOT NULL DEFAULT 'new',
    status TEXT NOT NULL DEFAULT 'active',      -- active | paused | stopped
    paused_until TEXT,
    pending TEXT,                               -- JSON: a question waiting for a tap
    opted_in_at TEXT,
    last_inbound_at TEXT,
    last_digest_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    roles_text TEXT,
    categories TEXT,        -- JSON list
    role_types TEXT,        -- JSON list
    university TEXT,
    major TEXT,
    year_of_study TEXT,
    graduation_year INTEGER,
    skills TEXT,            -- JSON list
    experience_summary TEXT,
    languages TEXT,         -- JSON list
    work_rights TEXT,       -- yes | no | unsure
    confirmed_at TEXT
);
CREATE TABLE IF NOT EXISTS cv_files (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    mime TEXT,
    received_at TEXT NOT NULL,
    deleted_at TEXT
);
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    one_liner TEXT,
    staff INTEGER,
    staff_range TEXT,
    brand_tier REAL,
    needs_review INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    company_id INTEGER REFERENCES companies(id),
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    location TEXT,
    category TEXT,
    role_type TEXT,
    cohort_years TEXT,              -- JSON list of graduation years, empty = any
    deadline_kind TEXT NOT NULL,    -- date | rolling | none
    deadline_date TEXT,             -- YYYY-MM-DD, Hong Kong time
    requirements TEXT,
    needs_hk_right_to_work INTEGER, -- 1 = needs it, 0 = no, NULL = unknown
    recruiter_name TEXT,
    recruiter_contact TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    first_seen_at TEXT NOT NULL,
    last_checked_at TEXT,
    UNIQUE (source, source_id)
);
CREATE TABLE IF NOT EXISTS scores (
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    job_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
    fit REAL NOT NULL,
    reason TEXT,
    scored_at TEXT NOT NULL,
    PRIMARY KEY (user_id, job_id)
);
CREATE TABLE IF NOT EXISTS digests (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,             -- digest | more | reminder
    status TEXT NOT NULL,           -- pending_review | sent | skipped
    body TEXT,
    via TEXT,                       -- session | template
    wa_message_id TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT
);
CREATE TABLE IF NOT EXISTS sends (
    id INTEGER PRIMARY KEY,
    digest_id INTEGER REFERENCES digests(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    job_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    fit REAL, urgency REAL, company REAL, total REAL,
    code TEXT UNIQUE,
    clicked_at TEXT,
    feedback TEXT,
    UNIQUE (user_id, job_id)
);
CREATE TABLE IF NOT EXISTS saved (
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    job_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
    saved_at TEXT NOT NULL,
    reminded_at TEXT,
    applied TEXT,                   -- yes | not_yet | skipping
    PRIMARY KEY (user_id, job_id)
);
CREATE TABLE IF NOT EXISTS muted_companies (
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    company_id INTEGER REFERENCES companies(id),
    PRIMARY KEY (user_id, company_id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    user_id INTEGER,
    type TEXT NOT NULL,
    data TEXT,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS page_snapshots (  -- last text Claude read from each `page` source
    url TEXT PRIMARY KEY,
    text_hash TEXT NOT NULL,        -- sha256 of the page text, whitespace collapsed
    extracted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,             -- ingest | liveness
    started_at TEXT NOT NULL,
    finished_at TEXT,
    summary TEXT                    -- JSON: sources checked, roles found, errors
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str) -> sqlite3.Connection:
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def loads(value, default=None):
    if value in (None, ""):
        return default
    return json.loads(value)


def log_event(conn: sqlite3.Connection, user_id: int | None, type_: str, data: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO events (user_id, type, data, at) VALUES (?, ?, ?, ?)",
        (user_id, type_, dumps(data or {}), utcnow()),
    )
    conn.commit()
