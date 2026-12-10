"""Queues, reviews and delivers digests and reminders."""

from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timedelta

from . import render
from .config import HKT, settings
from .db import log_event, utcnow
from .matching import Ranked, get_job
from .messaging import Channel


def within_window(user: sqlite3.Row, now: datetime) -> bool:
    """True if the student messaged us in the last 24 hours (normal messages allowed)."""
    last = user["last_inbound_at"]
    return bool(last) and now - datetime.fromisoformat(last) < timedelta(hours=24)


def _new_code(conn: sqlite3.Connection) -> str:
    while True:
        code = secrets.token_urlsafe(4)[:6]
        if not conn.execute("SELECT 1 FROM sends WHERE code = ?", (code,)).fetchone():
            return code


def queue_digest(conn: sqlite3.Connection, user_id: int, items: list[Ranked], kind: str = "digest") -> int:
    """Record a digest and its roles. In review mode it waits for approval on /admin."""
    status = "pending_review" if settings.review_mode and kind == "digest" else "approved"
    cur = conn.execute("INSERT INTO digests (user_id, kind, status, created_at) VALUES (?, ?, ?, ?)",
                       (user_id, kind, status, utcnow()))
    digest_id = cur.lastrowid
    for pos, item in enumerate(items, start=1):
        conn.execute(
            "INSERT INTO sends (digest_id, user_id, job_id, position, fit, urgency, company, total, code) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (digest_id, user_id, item.job["id"], pos, item.fit, item.urgency, item.company, item.total,
             _new_code(conn)))
    conn.commit()
    return digest_id


def digest_jobs(conn: sqlite3.Connection, digest_id: int) -> list[tuple[dict, str]]:
    rows = conn.execute("SELECT job_id, code FROM sends WHERE digest_id = ? ORDER BY position", (digest_id,))
    return [(get_job(conn, r["job_id"]), f"{settings.short_link_base}/{r['code']}") for r in rows]


def deliver(conn: sqlite3.Connection, channel: Channel, digest_id: int, now: datetime) -> str:
    """Send a queued digest: a normal message inside the 24-hour window, else a template."""
    digest = conn.execute("SELECT * FROM digests WHERE id = ?", (digest_id,)).fetchone()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (digest["user_id"],)).fetchone()
    pairs = digest_jobs(conn, digest_id)
    jobs, links = [p[0] for p in pairs], [p[1] for p in pairs]
    buttons = [(f"save:{digest_id}:{i}", f"Save {i}") for i in range(1, len(jobs) + 1)]
    if len(buttons) < 3:
        buttons.append((f"more:{digest_id}", "More"))

    if within_window(user, now):
        text = render.digest_text(user["name"], jobs, links, now, footer=len(jobs) == 3)
        message_id = channel.send_text(user["wa_id"], text, buttons)
        via = "session"
    else:
        params = (render.alert_params(jobs[0], links[0], now) if len(jobs) == 1
                  else render.template_params(user["name"], jobs, links, now))
        text = render.digest_text(user["name"], jobs, links, now)
        message_id = channel.send_template(user["wa_id"], settings.wa_templates[len(jobs)], params, buttons)
        via = "template"

    conn.execute("UPDATE digests SET status = 'sent', body = ?, via = ?, wa_message_id = ?, sent_at = ? WHERE id = ?",
                 (text, via, message_id, utcnow(), digest_id))
    if digest["kind"] in ("digest", "first"):  # `more` replies don't count toward the daily cap
        conn.execute("UPDATE users SET last_digest_at = ? WHERE id = ?", (now.isoformat(), user["id"]))
    conn.commit()
    log_event(conn, user["id"], "digest_sent", {"digest_id": digest_id, "via": via, "roles": len(jobs)})
    return message_id


def send_due_reminders(conn: sqlite3.Connection, channel: Channel, now: datetime) -> int:
    """The day before a saved role closes: a reminder that also asks 'Did you apply?'."""
    tomorrow = (now.astimezone(HKT).date() + timedelta(days=1)).isoformat()
    rows = conn.execute(
        "SELECT s.user_id, s.job_id FROM saved s JOIN jobs j ON j.id = s.job_id JOIN users u ON u.id = s.user_id "
        "WHERE s.reminded_at IS NULL AND j.deadline_kind = 'date' AND j.deadline_date = ? "
        "AND u.status = 'active'", (tomorrow,)).fetchall()
    for row in rows:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (row["user_id"],)).fetchone()
        job = get_job(conn, row["job_id"])
        code = conn.execute("SELECT code FROM sends WHERE user_id = ? AND job_id = ?",
                            (row["user_id"], row["job_id"])).fetchone()
        link = f"{settings.short_link_base}/{code['code']}" if code else job["url"]
        text = (f"⏰ *{render.title_text(job['title'])}* at {render.clean(job.get('company_name'))} "
                f"closes tomorrow.\n🔗 {link}\n\nDid you apply?")
        buttons = [(f"applied:{job['id']}:yes", "Applied"), (f"applied:{job['id']}:not_yet", "Not yet"),
                   (f"applied:{job['id']}:skipping", "Skipping")]
        if within_window(user, now):
            channel.send_text(user["wa_id"], text, buttons)
        else:
            channel.send_template(user["wa_id"], settings.wa_templates["reminder"],
                                  [render.template_safe(render.title_text(job["title"])),
                                   render.template_safe(render.clean(job.get("company_name"))), link],
                                  buttons)
        conn.execute("UPDATE saved SET reminded_at = ? WHERE user_id = ? AND job_id = ?",
                     (utcnow(), row["user_id"], row["job_id"]))
        conn.commit()
        log_event(conn, user["id"], "reminder_sent", {"job_id": job["id"]})
    return len(rows)
