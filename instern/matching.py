"""Hard filters, the three-factor score, and the sending rule."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

from .config import HKT, settings
from .db import loads, utcnow
from .llm import LLM

JOB_VIEW = """
SELECT j.*, c.name AS company_name, c.one_liner, c.staff, c.staff_range, c.brand_tier
FROM jobs j LEFT JOIN companies c ON c.id = j.company_id
"""


def job_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["cohort_years"] = loads(d.get("cohort_years"), [])
    return d


def get_job(conn: sqlite3.Connection, job_id: int) -> dict | None:
    row = conn.execute(JOB_VIEW + " WHERE j.id = ?", (job_id,)).fetchone()
    return job_dict(row) if row else None


def profile_dict(row: sqlite3.Row | None) -> dict:
    if row is None:
        return {}
    p = dict(row)
    for key in ("categories", "role_types", "skills", "languages"):
        p[key] = loads(p.get(key), [])
    return p


# --- Scores ----------------------------------------------------------------------

def days_left(job: dict, today: date) -> int | None:
    if job["deadline_kind"] == "date" and job.get("deadline_date"):
        return (date.fromisoformat(job["deadline_date"]) - today).days
    return None


def urgency(job: dict, today: date) -> float:
    left = days_left(job, today)
    if left is not None:
        for limit, value in ((3, 1.0), (7, 0.8), (14, 0.5), (30, 0.3)):
            if left <= limit:
                return value
        return 0.15
    if job["deadline_kind"] == "rolling":
        seen = datetime.fromisoformat(job["first_seen_at"]).astimezone(HKT).date()
        return 0.7 if (today - seen).days <= 14 else 0.3
    return 0.3


def company_score(job: dict) -> float:
    tier = job.get("brand_tier")
    tier = 0.2 if tier is None else float(tier)
    staff = job.get("staff")
    size = 0.0 if not staff else min(1.0, max(0.0, (math.log10(staff) - 1) / 4))
    return 0.6 * tier + 0.4 * size


@dataclass
class Ranked:
    job: dict
    fit: float
    urgency: float
    company: float

    @property
    def total(self) -> float:
        return settings.w_fit * self.fit + settings.w_urgency * self.urgency + settings.w_company * self.company

    @property
    def strong(self) -> bool:
        return self.fit >= settings.strong_fit


# --- Hard filters ----------------------------------------------------------------

def passes_filters(job: dict, profile: dict, today: date, muted: set[int]) -> bool:
    if job["status"] != "open":
        return False
    if job.get("category") not in profile.get("categories", []):
        return False
    if job.get("role_type") not in (profile.get("role_types") or ["internship"]):
        return False
    grad = profile.get("graduation_year")
    if job["cohort_years"] and grad and grad not in job["cohort_years"]:
        return False
    location = (job.get("location") or "").lower()
    if location and "hong kong" not in location and "hk" not in location.split():
        return False
    left = days_left(job, today)
    if left is not None and left < 1:
        return False
    if job.get("company_id") in muted:
        return False
    if job.get("needs_hk_right_to_work") == 1 and profile.get("work_rights") == "no":
        return False
    return True


def eligible_jobs(conn: sqlite3.Connection, user_id: int, today: date) -> tuple[dict, list[dict]]:
    profile = profile_dict(conn.execute("SELECT * FROM profiles WHERE user_id = ?", (user_id,)).fetchone())
    muted = {r[0] for r in conn.execute("SELECT company_id FROM muted_companies WHERE user_id = ?", (user_id,))}
    rows = conn.execute(
        JOB_VIEW + " WHERE j.status = 'open' AND j.id NOT IN (SELECT job_id FROM sends WHERE user_id = ?)",
        (user_id,)).fetchall()
    jobs = [j for j in map(job_dict, rows) if passes_filters(j, profile, today, muted)]
    return profile, jobs


def llm_profile(profile: dict) -> dict:
    keys = ("categories", "role_types", "university", "major", "year_of_study",
            "graduation_year", "skills", "experience_summary", "languages")
    return {k: profile.get(k) for k in keys}


def score_pending(conn: sqlite3.Connection, llm: LLM, user_id: int, today: date, chunk: int = 15) -> int:
    """Score every eligible job this student hasn't been scored on yet. Returns how many."""
    profile, jobs = eligible_jobs(conn, user_id, today)
    scored = {r[0] for r in conn.execute("SELECT job_id FROM scores WHERE user_id = ?", (user_id,))}
    todo = [j for j in jobs if j["id"] not in scored]
    for i in range(0, len(todo), chunk):
        batch = todo[i: i + chunk]
        payload = [{"id": j["id"], "title": j["title"], "company": j.get("company_name") or "",
                    "category": j.get("category"), "requirements": j.get("requirements") or ""} for j in batch]
        valid = {j["id"] for j in batch}
        for s in llm.score_fit(llm_profile(profile), payload):
            if s["job_id"] in valid:
                conn.execute(
                    "INSERT OR REPLACE INTO scores (user_id, job_id, fit, reason, scored_at) VALUES (?, ?, ?, ?, ?)",
                    (user_id, s["job_id"], s["fit"], s.get("reason"), utcnow()))
        conn.commit()
    return len(todo)


def ranked_jobs(conn: sqlite3.Connection, user_id: int, today: date) -> list[Ranked]:
    """Eligible, scored, above the fit floor, best first."""
    _, jobs = eligible_jobs(conn, user_id, today)
    fits = {r["job_id"]: r["fit"] for r in conn.execute("SELECT job_id, fit FROM scores WHERE user_id = ?", (user_id,))}
    ranked = [Ranked(j, fits[j["id"]], urgency(j, today), company_score(j))
              for j in jobs if fits.get(j["id"], 0) >= settings.fit_floor]
    return sorted(ranked, key=lambda r: r.total, reverse=True)


def one_per_company(items: list[Ranked], limit: int = 3) -> list[Ranked]:
    picked, companies = [], set()
    for item in items:
        key = item.job.get("company_id") or item.job["id"]
        if key in companies:
            continue
        picked.append(item)
        companies.add(key)
        if len(picked) == limit:
            break
    return picked


# --- Sending rule ----------------------------------------------------------------

def in_quiet_hours(now: datetime) -> bool:
    hour = now.astimezone(HKT).hour
    return hour >= settings.quiet_start_hour or hour < settings.quiet_end_hour


def decide(ranked: list[Ranked], now: datetime, last_digest_at: str | None, active_since: str) -> tuple[list[Ranked], str]:
    """Apply the sending rule. Returns (roles to send, reason)."""
    if in_quiet_hours(now):
        return [], "quiet hours"
    today = now.astimezone(HKT).date()
    last = datetime.fromisoformat(last_digest_at) if last_digest_at else None
    if last and last.astimezone(HKT).date() == today:
        return [], "already sent today"
    since = last or datetime.fromisoformat(active_since)
    idle_days = (now - since).total_seconds() / 86400

    strong = [r for r in ranked if r.strong]
    urgent = [r for r in strong if (days_left(r.job, today) or 99) <= 2]
    if urgent:
        return one_per_company(urgent + [r for r in strong if r not in urgent]), "strong match closing within 48 hours"
    if len(strong) >= 2:
        return one_per_company(strong), "2 or more strong matches"
    if strong and idle_days >= 2:
        return one_per_company(strong, 1), "nothing sent for 2+ days"
    if not strong and ranked and idle_days >= 5:
        return one_per_company(ranked), "5+ days without a strong match"
    return [], "waiting for a strong match"
