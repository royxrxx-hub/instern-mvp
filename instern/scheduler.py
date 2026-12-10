"""The recurring loop: search for jobs, score, apply the sending rule, send reminders.

Run once:     python -m instern.scheduler --once
Run forever:  python -m instern.scheduler        (ticks every 15 minutes)
"""

from __future__ import annotations

import argparse
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from .config import HKT, settings
from .db import connect
from .ingest import check_liveness, run_ingest
from .llm import LLM
from .matching import decide, in_quiet_hours, ranked_jobs, score_pending
from .messaging import Channel
from .outbox import deliver, queue_digest, send_due_reminders

INGEST_EVERY = timedelta(hours=6)
LIVENESS_EVERY = timedelta(hours=24)


def _last_run(conn: sqlite3.Connection, kind: str) -> datetime | None:
    row = conn.execute("SELECT max(started_at) FROM runs WHERE kind = ?", (kind,)).fetchone()
    return datetime.fromisoformat(row[0]) if row and row[0] else None


def tick(conn: sqlite3.Connection, channel: Channel, llm: LLM, now: datetime | None = None,
         search: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(HKT).date()
    report = {"ingest": None, "closed": 0, "queued": 0, "sent": 0, "reminders": 0, "decisions": {}}

    conn.execute("UPDATE users SET status = 'active', paused_until = NULL "
                 "WHERE status = 'paused' AND paused_until IS NOT NULL AND paused_until <= ?", (now.isoformat(),))
    conn.commit()

    if search:
        last = _last_run(conn, "ingest")
        if not last or now - last >= INGEST_EVERY:
            report["ingest"] = run_ingest(conn, llm, settings.employers_file, today)
        last = _last_run(conn, "liveness")
        if not last or now - last >= LIVENESS_EVERY:
            report["closed"] = check_liveness(conn, today)
            conn.execute("INSERT INTO runs (kind, started_at, finished_at) VALUES ('liveness', ?, ?)",
                         (now.isoformat(), datetime.now(timezone.utc).isoformat()))
            conn.commit()

    users = conn.execute(
        "SELECT u.*, p.confirmed_at FROM users u JOIN profiles p ON p.user_id = u.id "
        "WHERE u.status = 'active' AND u.state = 'active'").fetchall()
    for user in users:
        pending = conn.execute("SELECT 1 FROM digests WHERE user_id = ? AND status IN ('pending_review', 'approved')",
                               (user["id"],)).fetchone()
        if pending:
            report["decisions"][user["wa_id"]] = "digest already waiting"
            continue
        score_pending(conn, llm, user["id"], today)
        items, reason = decide(ranked_jobs(conn, user["id"], today), now, user["last_digest_at"], user["confirmed_at"])
        report["decisions"][user["wa_id"]] = reason
        if items:
            queue_digest(conn, user["id"], items)
            report["queued"] += 1

    if not in_quiet_hours(now):
        for digest in conn.execute("SELECT id FROM digests WHERE status = 'approved'").fetchall():
            deliver(conn, channel, digest["id"], now)
            report["sent"] += 1
        report["reminders"] = send_due_reminders(conn, channel, now)
    return report


def main() -> None:
    from .app import build_channel, build_llm

    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--no-search", action="store_true", help="skip the job search step")
    args = parser.parse_args()
    conn = connect(settings.db_path)
    channel, llm = build_channel(), build_llm()
    while True:
        print(tick(conn, channel, llm, search=not args.no_search))
        if args.once:
            break
        time.sleep(15 * 60)


if __name__ == "__main__":
    main()
