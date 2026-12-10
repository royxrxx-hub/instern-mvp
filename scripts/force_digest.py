"""Force a 1-, 2- or 3-role digest to a real WhatsApp user, skipping matching, review and the daily cap.

For testing how digests look on a phone. Uses fictional demo roles (example.com links), added to the
database on first use. A role is never sent to the same student twice, so each run picks roles that
student hasn't had yet. --cleanup removes every demo role and the digests that carried them, so the
scheduler never sends them and the scenarios can be run again.

    uv run python scripts/force_digest.py 1
    uv run python scripts/force_digest.py 3 --wa-id 852XXXXXXXX
    uv run python scripts/force_digest.py --cleanup
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from instern.config import HKT, settings  # noqa: E402
from instern.db import connect  # noqa: E402
from instern.demo import _job, seed  # noqa: E402
from instern.ingest import store_extracted, upsert_company  # noqa: E402
from instern.matching import Ranked, company_score, get_job, urgency  # noqa: E402
from instern.messaging import WhatsAppCloudChannel  # noqa: E402
from instern.outbox import deliver, queue_digest, within_window  # noqa: E402

FITS = [0.86, 0.74, 0.63]

# Extra fictional roles on top of instern.demo, so 1 + 2 + 3 roles can all be sent without repeats
EXTRA_COMPANIES = [("Lantau Grid Power", "electricity utility", 4500, None, 0.8),
                   ("Victoria Chips", "chip design studio", 60, None, 0.3)]
EXTRA_JOBS = [
    _job("Electrical Engineering Intern, Summer 2027", "Lantau Grid Power", "electrical", "date", "2026-12-10",
         "EE students, power systems, Python a plus.", cohort=[2028],
         recruiter="Graduate Programmes team", contact="grad@lantaugrid.example"),
    _job("Hardware Verification Intern", "Victoria Chips", "electrical", "rolling", None,
         "Verilog, Python scripting, SQL for test results."),
    _job("Data Engineering Intern, Summer 2027", "Harbourline Bank", "data", "date", "2026-12-01",
         "SQL, Python, Airflow.", cohort=[2028]),
    _job("Embedded Software Intern", "Kowloon Robotics", "software", "none", None, "C, Python, ROS."),
]


def ensure_demo_roles(conn) -> None:
    if not conn.execute("SELECT 1 FROM jobs WHERE source = 'demo'").fetchone():
        print(f"Added {seed(conn)} demo roles.")
    if not conn.execute("SELECT 1 FROM jobs WHERE source = 'demo_extra'").fetchone():
        for name, one_liner, staff, staff_range, tier in EXTRA_COMPANIES:
            upsert_company(conn, name, one_liner, staff, staff_range, tier, reviewed=True)
        print(f"Added {store_extracted(conn, EXTRA_JOBS, source='demo_extra', fallback_url='https://example.com')} "
              "extra demo roles.")
    conn.execute("UPDATE jobs SET status = 'open' WHERE source IN ('demo', 'demo_extra')")
    conn.commit()


def cleanup(conn) -> None:
    demo = "SELECT id FROM jobs WHERE source IN ('demo', 'demo_extra')"
    digests = conn.execute(f"DELETE FROM digests WHERE id IN (SELECT digest_id FROM sends WHERE job_id IN ({demo}))"
                           ).rowcount
    for table in ("sends", "saved", "scores"):
        conn.execute(f"DELETE FROM {table} WHERE job_id IN ({demo})")
    jobs = conn.execute("DELETE FROM jobs WHERE source IN ('demo', 'demo_extra')").rowcount
    conn.execute("UPDATE users SET last_digest_at = NULL")
    conn.commit()
    print(f"Removed {jobs} demo roles and {digests} demo digests, and reset everyone's daily digest cap.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("roles", nargs="?", type=int, choices=[1, 2, 3])
    parser.add_argument("--wa-id", help="recipient; default is whoever messaged the bot most recently")
    parser.add_argument("--cleanup", action="store_true", help="remove demo roles and their digests")
    args = parser.parse_args()
    conn = connect(settings.db_path)

    if args.cleanup:
        cleanup(conn)
        return
    if not args.roles:
        parser.error("say how many roles: 1, 2 or 3")
    ensure_demo_roles(conn)

    if args.wa_id:
        user = conn.execute("SELECT * FROM users WHERE wa_id = ?", (args.wa_id,)).fetchone()
    else:
        user = conn.execute("SELECT * FROM users ORDER BY last_inbound_at DESC LIMIT 1").fetchone()
    if not user:
        sys.exit("No such user. Message the bot first.")

    rows = conn.execute(
        "SELECT id FROM jobs WHERE source IN ('demo', 'demo_extra') AND status = 'open' "
        "AND id NOT IN (SELECT job_id FROM sends WHERE user_id = ?) ORDER BY id LIMIT ?",
        (user["id"], args.roles)).fetchall()
    if len(rows) < args.roles:
        sys.exit(f"Only {len(rows)} unsent demo role(s) left. Run with --cleanup to start over.")

    now = datetime.now(timezone.utc)
    today = now.astimezone(HKT).date()
    items = []
    for row, fit in zip(rows, FITS):
        job = get_job(conn, row["id"])
        items.append(Ranked(job, fit, urgency(job, today), company_score(job)))

    digest_id = queue_digest(conn, user["id"], items)
    conn.execute("UPDATE digests SET status = 'approved' WHERE id = ?", (digest_id,))
    conn.commit()
    path = "normal message (inside 24h window)" if within_window(user, now) else "template (outside 24h window)"
    message_id = deliver(conn, WhatsAppCloudChannel(), digest_id, now)
    print(f"Sent digest {digest_id} with {args.roles} role(s) to {user['name'] or 'user'} "
          f"…{user['wa_id'][-3:]} as a {path}. WhatsApp message id: {message_id}")


if __name__ == "__main__":
    main()
