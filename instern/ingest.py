"""The job search process: fetch, filter, extract with Claude, store, and log the run."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import date

import httpx
import yaml

from .db import dumps, utcnow
from .llm import LLM
from .sources import ADAPTERS, Posting, client, html_to_text, is_hk

STUDENT_TITLES = re.compile(
    r"\bintern(s|ship|ships)?\b|\bgraduates?\b|\btrainees?\b|\bsummer\b|\bcampus\b|\bplacement|\bfresh|"
    r"\bentry[- ]level\b|\bjunior\b|\bapprentice|\bco-?op\b|\banalyst program|\bassociate program|"
    r"\bundergraduate|\bstudents?\b|\baccelerator\b", re.I)


def is_student_title(title: str) -> bool:
    return bool(STUDENT_TITLES.search(title or ""))


def text_hash(text: str) -> str:
    """Fingerprint of a page's text, ignoring whitespace-only changes."""
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def load_employers(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("employers", [])


def upsert_company(conn: sqlite3.Connection, name: str, one_liner: str | None = None, staff: int | None = None,
                   staff_range: str | None = None, brand_tier: float | None = None, reviewed: bool = False) -> int:
    row = conn.execute("SELECT * FROM companies WHERE lower(name) = lower(?)", (name,)).fetchone()
    if row is None:
        cur = conn.execute(
            "INSERT INTO companies (name, one_liner, staff, staff_range, brand_tier, needs_review) VALUES (?, ?, ?, ?, ?, ?)",
            (name, one_liner, staff, staff_range, brand_tier, 0 if reviewed else 1))
        return cur.lastrowid
    if reviewed:  # hand-written details always win over Claude's drafts
        conn.execute("UPDATE companies SET one_liner = ?, staff = ?, staff_range = ?, brand_tier = ?, needs_review = 0 "
                     "WHERE id = ?", (one_liner, staff, staff_range, brand_tier, row["id"]))
    elif row["needs_review"] and not row["one_liner"] and one_liner:
        conn.execute("UPDATE companies SET one_liner = ?, staff_range = ? WHERE id = ?",
                     (one_liner, staff_range, row["id"]))
    return row["id"]


def store_extracted(conn: sqlite3.Connection, extracted: list[dict], source: str, fallback_url: str,
                    source_id: str | None = None, company_override: str | None = None,
                    title_override: str | None = None) -> int:
    """Store Claude's extraction. Skips non-student roles and roles outside Hong Kong."""
    added = 0
    for i, job in enumerate(extracted):
        if job.get("role_type") == "experienced" or (job.get("location") and not is_hk(job["location"])):
            continue
        company = company_override or job.get("company") or "Unknown"
        company_id = upsert_company(conn, company, job.get("company_one_liner"),
                                    staff_range=job.get("company_staff_range"))
        url = job.get("url") or fallback_url
        title = title_override or job["title"]
        sid = source_id if (source_id and len(extracted) == 1) else hashlib.sha1(
            f"{url}|{title}|{i}".encode()).hexdigest()[:16]
        deadline_date = job.get("deadline_date") if job.get("deadline_kind") == "date" else None
        try:
            date.fromisoformat(deadline_date) if deadline_date else None
        except ValueError:
            deadline_date = None
        if deadline_date:
            deadline_kind = "date"
        else:
            deadline_kind = "rolling" if job.get("deadline_kind") == "rolling" else "none"
        cur = conn.execute(
            "INSERT OR IGNORE INTO jobs (source, source_id, company_id, title, url, location, category, role_type, "
            "cohort_years, deadline_kind, deadline_date, requirements, needs_hk_right_to_work, recruiter_name, "
            "recruiter_contact, first_seen_at, last_checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (source, sid, company_id, title, url, job.get("location") or "Hong Kong", job.get("category"),
             job.get("role_type"), dumps(job.get("cohort_years") or []), deadline_kind,
             deadline_date, job.get("requirements"),
             None if job.get("needs_hk_right_to_work") is None else int(bool(job["needs_hk_right_to_work"])),
             job.get("recruiter_name"), job.get("recruiter_contact"), utcnow(), utcnow()))
        added += cur.rowcount
    conn.commit()
    return added


def run_ingest(conn: sqlite3.Connection, llm: LLM, employers_path: str, today: date,
               http: httpx.Client | None = None) -> dict:
    """One run of the job search process. Every run is logged so the next can be improved."""
    http = http or client()
    started = utcnow()
    summary: dict = {"sources": {}, "added": 0, "errors": []}
    for entry in load_employers(employers_path):
        name = entry["name"]
        if entry.get("one_liner") or entry.get("staff") or entry.get("brand_tier") is not None:
            upsert_company(conn, name, entry.get("one_liner"), entry.get("staff"), entry.get("staff_range"),
                           entry.get("brand_tier"), reviewed=True)
        stats = {"found": 0, "student_roles": 0, "new": 0, "added": 0}
        try:
            adapter = ADAPTERS[entry["type"]]
            postings: list[Posting] = (adapter(entry, http, is_student_title) if entry["type"] == "workday"
                                       else adapter(entry, http))
            stats["found"] = len(postings)
            if entry["type"] != "page":
                postings = [p for p in postings if is_student_title(p.title)]
            stats["student_roles"] = len(postings)
            for p in postings:
                if entry["type"] == "page":
                    page_hash = text_hash(p.text)
                    seen = conn.execute("SELECT text_hash FROM page_snapshots WHERE url = ?", (p.url,)).fetchone()
                    if seen and seen["text_hash"] == page_hash:
                        stats["unchanged"] = stats.get("unchanged", 0) + 1  # nothing new for Claude to read
                        continue
                exists = conn.execute("SELECT 1 FROM jobs WHERE source = ? AND source_id = ?",
                                      (entry["type"], p.source_id)).fetchone()
                if exists:
                    conn.execute("UPDATE jobs SET last_checked_at = ? WHERE source = ? AND source_id = ?",
                                 (utcnow(), entry["type"], p.source_id))
                    continue
                stats["new"] += 1
                extracted = llm.extract_jobs(f"{p.title}\nCompany: {name}\n\n{p.text}", p.url, today)
                if entry["type"] == "page":
                    stats["added"] += store_extracted(conn, extracted, "page", p.url)
                    # Recorded only after a successful read, so a failed one is retried next run
                    conn.execute("INSERT INTO page_snapshots (url, text_hash, extracted_at) VALUES (?, ?, ?) "
                                 "ON CONFLICT(url) DO UPDATE SET text_hash = excluded.text_hash, "
                                 "extracted_at = excluded.extracted_at", (p.url, page_hash, utcnow()))
                else:
                    for job in extracted[:1]:
                        job["url"] = p.url
                    stats["added"] += store_extracted(conn, extracted[:1], entry["type"], p.url,
                                                      source_id=p.source_id, company_override=name,
                                                      title_override=p.title)
        except Exception as exc:  # noqa: BLE001 - one broken source must not stop the run
            summary["errors"].append(f"{name}: {exc}")
        summary["sources"][name] = stats
        summary["added"] += stats["added"]
    conn.execute("INSERT INTO runs (kind, started_at, finished_at, summary) VALUES ('ingest', ?, ?, ?)",
                 (started, utcnow(), dumps(summary)))
    conn.commit()
    return summary


CLOSED_PHRASES = re.compile(r"no longer accepting|position has been filled|job (?:is )?no longer available|"
                            r"this job has expired|posting has closed", re.I)


def check_liveness(conn: sqlite3.Connection, today: date, http: httpx.Client | None = None) -> int:
    """Close roles whose deadline passed or whose page is gone. Returns how many closed."""
    http = http or client()
    closed = 0
    for job in conn.execute("SELECT id, url, deadline_kind, deadline_date FROM jobs WHERE status = 'open'").fetchall():
        dead = job["deadline_kind"] == "date" and job["deadline_date"] and job["deadline_date"] < today.isoformat()
        if not dead:
            try:
                r = http.get(job["url"])
                dead = r.status_code in (404, 410) or bool(CLOSED_PHRASES.search(r.text[:200000]))
            except httpx.HTTPError:
                continue  # network trouble is not proof the role closed
        conn.execute("UPDATE jobs SET status = ?, last_checked_at = ? WHERE id = ?",
                     ("closed" if dead else "open", utcnow(), job["id"]))
        closed += int(bool(dead))
    conn.commit()
    return closed


def fetch_page_text(url: str) -> str:
    with client() as http:
        r = http.get(url)
        r.raise_for_status()
        return html_to_text(r.text)
