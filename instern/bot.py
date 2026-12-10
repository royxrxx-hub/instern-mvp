"""The WhatsApp conversation: onboarding, then commands."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import render
from .config import HKT, settings
from .db import dumps, log_event, utcnow
from .ingest import fetch_page_text, store_extracted
from .llm import LLM
from .matching import get_job, one_per_company, profile_dict, ranked_jobs, score_pending
from .messaging import Channel
from .outbox import deliver, queue_digest

CATEGORY_NAMES = {
    "software": "software engineering", "data": "data", "ml_ai": "ML and AI", "quant": "quant",
    "hardware_electrical": "hardware and electrical", "civil_structural": "civil and structural",
    "building_services": "building services", "mechanical": "mechanical", "biotech": "biotech",
    "research_assistant": "research assistant", "product": "product", "cybersecurity": "cybersecurity",
    "finance": "finance", "investment_banking": "investment banking", "consulting": "consulting",
    "operations": "operations", "marketing": "marketing", "design": "design", "other": "other roles",
}
TYPE_NAMES = {"internship": "internships", "graduate": "graduate schemes", "part_time": "part-time roles"}

WELCOME = ("Hey, I'm instern. I send you roles that fit you, before their deadlines close. "
           "Reply STOP anytime. Privacy notice: {privacy}\n\n"
           "*1/2 · What roles are you looking for?*\n"
           "For example: software engineering intern, data analyst, quant")
ASK_CV = "*2/2 · Send me your CV*\nPDF, Word or a photo is fine. No CV? Reply *no cv*."
HELP = "I only handle job alerts. Try: *more*, *saved*, *pause*, or send me a job link to add it."
URL_RE = re.compile(r"https?://\S+")
CV_MIMES = ("application/pdf", "image/jpeg", "image/png", "image/webp", "text/plain",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@dataclass
class Inbound:
    wa_id: str
    kind: str = "text"            # text | document | image | button
    text: str = ""
    media_id: str | None = None
    mime: str | None = None
    button_id: str | None = None
    context_id: str | None = None  # the message the student replied to, if any
    name: str | None = None


class Bot:
    def __init__(self, conn: sqlite3.Connection, channel: Channel, llm: LLM,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 privacy_url: str = "instern.app/privacy"):
        self.conn, self.channel, self.llm, self.clock = conn, channel, llm, clock
        self.privacy_url = privacy_url

    # --- plumbing ---------------------------------------------------------------

    def say(self, user: sqlite3.Row, text: str, buttons=None) -> str:
        return self.channel.send_text(user["wa_id"], text, buttons)

    def user(self, wa_id: str) -> sqlite3.Row:
        return self.conn.execute("SELECT * FROM users WHERE wa_id = ?", (wa_id,)).fetchone()

    def set(self, user_id: int, **fields) -> None:
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE users SET {cols} WHERE id = ?", (*fields.values(), user_id))
        self.conn.commit()

    def today(self):
        return self.clock().astimezone(HKT).date()

    # --- entry point ------------------------------------------------------------

    def handle(self, msg: Inbound) -> None:
        now = self.clock()
        user = self.user(msg.wa_id)
        if user is None:
            self.conn.execute(
                "INSERT INTO users (wa_id, name, state, opted_in_at, created_at) VALUES (?, ?, 'new', ?, ?)",
                (msg.wa_id, msg.name, now.isoformat(), now.isoformat()))
            self.conn.commit()
            user = self.user(msg.wa_id)
            log_event(self.conn, user["id"], "opt_in")
        self.set(user["id"], last_inbound_at=now.isoformat())
        user = self.user(msg.wa_id)
        text = msg.text.strip()
        log_event(self.conn, user["id"], "inbound", {"kind": msg.kind, "button": msg.button_id})

        if text.lower() in ("stop", "unsubscribe"):
            self.set(user["id"], status="stopped", pending=None)
            self.say(user, "Done. You won't get any more messages from instern. Reply START to come back.")
            return
        if user["status"] == "stopped":
            if text.lower() in ("start", "restart"):
                self.set(user["id"], status="active")
                self.say(user, "Welcome back. Alerts are on again.")
            return

        if msg.kind == "button" and msg.button_id:
            self.on_button(user, msg)
            return
        handler = getattr(self, f"state_{user['state']}")
        handler(user, msg)

    # --- onboarding -------------------------------------------------------------

    def state_new(self, user, msg):
        if msg.kind in ("document", "image"):
            self.store_cv(user, msg)
        self.set(user["id"], state="await_roles")
        self.say(user, WELCOME.format(privacy=self.privacy_url))

    def state_await_roles(self, user, msg):
        if msg.kind in ("document", "image"):
            self.store_cv(user, msg)
            self.say(user, "Got your CV. First: what roles are you looking for?")
            return
        if not msg.text.strip():
            return
        roles = self.llm.map_roles(msg.text)
        self.conn.execute(
            "INSERT INTO profiles (user_id, roles_text, categories, role_types) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET roles_text = excluded.roles_text, "
            "categories = excluded.categories, role_types = excluded.role_types",
            (user["id"], msg.text, dumps(roles["categories"]), dumps(roles["role_types"] or ["internship"])))
        self.conn.commit()
        cv = self.latest_cv(user["id"])
        if cv:
            self.set(user["id"], state="await_cv")
            self.parse_cv(self.user(user["wa_id"]), cv)
        else:
            self.set(user["id"], state="await_cv")
            self.say(user, ASK_CV)

    def state_await_cv(self, user, msg):
        if msg.kind in ("document", "image"):
            cv = self.store_cv(user, msg)
            if cv:
                self.parse_cv(user, cv)
            return
        if re.search(r"no\s*cv|don.?t have|do not have", msg.text, re.I):
            self.set(user["id"], state="await_manual")
            self.say(user, "No problem. What's your major, and which year do you graduate?")
            return
        self.say(user, "Send your CV as a file or photo, or reply *no cv*.")

    def state_await_manual(self, user, msg):
        extracted = self.llm.parse_cv(msg.text.encode(), "text/plain")
        self.save_profile(user, extracted)
        self.confirm(user)

    def state_await_confirm(self, user, msg):
        self.state_await_fix(user, msg)

    def state_await_fix(self, user, msg):
        if not msg.text.strip():
            return
        current = profile_dict(self.conn.execute("SELECT * FROM profiles WHERE user_id = ?", (user["id"],)).fetchone())
        fixed = self.llm.fix_profile({k: current.get(k) for k in (
            "university", "major", "year_of_study", "graduation_year", "skills", "experience_summary", "languages")},
            msg.text)
        self.save_profile(user, fixed)
        self.confirm(user)

    def state_await_rights(self, user, msg):
        self.say(user, "Tap one of the buttons: can you work in Hong Kong without a visa?", RIGHTS_BUTTONS)

    def store_cv(self, user, msg) -> sqlite3.Row | None:
        data, mime = self.channel.download_media(msg.media_id)
        mime = msg.mime or mime
        if mime not in CV_MIMES:
            self.say(user, "I can't read that file. Please send your CV as a PDF.")
            return None
        folder = Path(settings.cv_dir)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{user['id']}-{int(self.clock().timestamp())}"
        path.write_bytes(data)
        self.conn.execute("INSERT INTO cv_files (user_id, path, mime, received_at) VALUES (?, ?, ?, ?)",
                          (user["id"], str(path), mime, utcnow()))
        self.conn.commit()
        return self.latest_cv(user["id"])

    def latest_cv(self, user_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM cv_files WHERE user_id = ? AND deleted_at IS NULL ORDER BY id DESC LIMIT 1",
            (user_id,)).fetchone()

    def parse_cv(self, user, cv: sqlite3.Row) -> None:
        extracted = self.llm.parse_cv(Path(cv["path"]).read_bytes(), cv["mime"])
        if not extracted.get("readable", True):
            self.say(user, "I couldn't read that file. Please send your CV as a PDF.")
            return
        self.save_profile(user, extracted)
        if extracted.get("name") and not user["name"]:
            self.set(user["id"], name=extracted["name"].split()[0])
        self.confirm(self.user(user["wa_id"]))

    def save_profile(self, user, p: dict) -> None:
        self.conn.execute(
            "UPDATE profiles SET university = ?, major = ?, year_of_study = ?, graduation_year = ?, "
            "skills = ?, experience_summary = ?, languages = ? WHERE user_id = ?",
            (p.get("university"), p.get("major"), p.get("year_of_study"), p.get("graduation_year"),
             dumps(p.get("skills") or []), p.get("experience_summary"), dumps(p.get("languages") or []),
             user["id"]))
        self.conn.commit()

    def confirm(self, user) -> None:
        p = profile_dict(self.conn.execute("SELECT * FROM profiles WHERE user_id = ?", (user["id"],)).fetchone())
        who = ", ".join(x for x in [p.get("year_of_study"), p.get("major"), p.get("university")] if x) or "your studies"
        grad = f", graduating {p['graduation_year']}" if p.get("graduation_year") else ", graduation year unknown"
        types = " and ".join(TYPE_NAMES.get(t, t) for t in p.get("role_types") or ["internship"])
        cats = ", ".join(CATEGORY_NAMES.get(c, c) for c in p.get("categories") or [])
        skills = ", ".join((p.get("skills") or [])[:3]) or "none found"
        self.set(user["id"], state="await_confirm")
        self.say(user, f"Got it: {who}{grad}. I'll look for {types} in {cats}. Top skills: {skills}.",
                 [("confirm:yes", "Looks right"), ("confirm:fix", "Fix something")])

    def finish_onboarding(self, user) -> None:
        now = self.clock()
        self.conn.execute("UPDATE profiles SET confirmed_at = ? WHERE user_id = ?", (now.isoformat(), user["id"]))
        for cv in self.conn.execute("SELECT * FROM cv_files WHERE user_id = ? AND deleted_at IS NULL", (user["id"],)):
            Path(cv["path"]).unlink(missing_ok=True)  # raw CV goes once the profile is confirmed
            self.conn.execute("UPDATE cv_files SET deleted_at = ? WHERE id = ?", (utcnow(), cv["id"]))
        self.conn.commit()
        self.set(user["id"], state="active")
        log_event(self.conn, user["id"], "onboarded")
        score_pending(self.conn, self.llm, user["id"], self.today())
        items = one_per_company(ranked_jobs(self.conn, user["id"], self.today()))
        if not items:
            self.say(user, "You're set. No good matches right now; I'll message you as soon as one appears.")
            return
        digest_id = queue_digest(self.conn, user["id"], items, kind="first")
        deliver(self.conn, self.channel, digest_id, now)

    # --- buttons ----------------------------------------------------------------

    def on_button(self, user, msg) -> None:
        parts = msg.button_id.split(":")
        action = parts[0]
        if action == "confirm":
            if parts[1] == "yes":
                self.set(user["id"], state="await_rights")
                self.say(user, "Last tap: can you work in Hong Kong without a visa?", RIGHTS_BUTTONS)
            else:
                self.set(user["id"], state="await_fix")
                self.say(user, "What should I change? For example: I graduate in 2027.")
        elif action == "rights":
            self.conn.execute("UPDATE profiles SET work_rights = ? WHERE user_id = ?", (parts[1], user["id"]))
            self.conn.commit()
            self.finish_onboarding(self.user(user["wa_id"]))
        elif action == "save":
            self.save_role(user, int(parts[2]), digest_id=int(parts[1]))
        elif action == "more":
            self.more(user)
        elif action == "notwhy":
            self.not_reason(user, int(parts[1]), parts[2])
        elif action == "pause":
            days = int(parts[1])
            until = (self.clock() + timedelta(days=days)).isoformat() if days else None
            self.set(user["id"], status="paused", paused_until=until)
            self.say(user, "Paused. Reply *resume* to restart." if not days else
                     f"Paused for {days} days. Reply *resume* to restart sooner.")
        elif action == "delete":
            if parts[1] == "yes":
                self.delete_user(user)
            else:
                self.say(user, "Kept. Nothing was deleted.")
        elif action == "applied":
            self.conn.execute("UPDATE saved SET applied = ? WHERE user_id = ? AND job_id = ?",
                              (parts[2], user["id"], int(parts[1])))
            self.conn.commit()
            log_event(self.conn, user["id"], "applied_answer", {"job_id": int(parts[1]), "answer": parts[2]})
            self.say(user, {"yes": "Nice. Good luck!", "not_yet": "It closes tomorrow, so there's still time.",
                            "skipping": "Noted."}[parts[2]])

    # --- active commands ----------------------------------------------------------

    def state_active(self, user, msg):
        text = msg.text.strip()
        low = text.lower()
        if URL_RE.search(text):
            self.forwarded(user, URL_RE.search(text).group(0))
            return
        command = self.parse_command(low)
        if command is None and text:
            guess = self.llm.classify(text)
            command = (guess["intent"], guess.get("number"))
        if command is None:
            return
        intent, number = command
        if intent == "more":
            self.more(user)
        elif intent == "save" and number:
            self.save_role(user, number, context_id=msg.context_id)
        elif intent == "saved":
            self.list_saved(user)
        elif intent == "not" and number:
            self.not_role(user, number, msg.context_id)
        elif intent == "pause":
            self.say(user, "Pause alerts for how long?",
                     [("pause:7", "1 week"), ("pause:30", "1 month"), ("pause:0", "Until I say")])
        elif intent == "resume":
            self.set(user["id"], status="active", paused_until=None)
            self.say(user, "Alerts are back on.")
        elif intent == "delete":
            self.say(user, "Delete your profile, CV and history? This can't be undone.",
                     [("delete:yes", "Delete"), ("delete:no", "Keep")])
        else:
            self.say(user, HELP)

    @staticmethod
    def parse_command(low: str) -> tuple[str, int | None] | None:
        patterns = [(r"more", "more"), (r"saved", "saved"), (r"save\s*#?(\d)", "save"),
                    (r"not\s*#?(\d)", "not"), (r"pause", "pause"), (r"resume|start", "resume"),
                    (r"delete( my data)?", "delete")]
        for pattern, intent in patterns:
            m = re.fullmatch(pattern, low)
            if m:
                return intent, int(m.group(1)) if m.groups() and m.group(1) and m.group(1).isdigit() else None
        return None

    def find_role(self, user, number: int, digest_id: int | None = None, context_id: str | None = None):
        if digest_id is None and context_id:
            row = self.conn.execute("SELECT id FROM digests WHERE wa_message_id = ? AND user_id = ?",
                                    (context_id, user["id"])).fetchone()
            digest_id = row["id"] if row else None
        if digest_id is None:
            row = self.conn.execute(
                "SELECT id FROM digests WHERE user_id = ? AND status = 'sent' ORDER BY sent_at DESC, id DESC LIMIT 1",
                (user["id"],)).fetchone()
            digest_id = row["id"] if row else None
        if digest_id is None:
            return None
        return self.conn.execute("SELECT * FROM sends WHERE digest_id = ? AND position = ? AND user_id = ?",
                                 (digest_id, number, user["id"])).fetchone()

    def save_role(self, user, number: int, digest_id: int | None = None, context_id: str | None = None):
        send = self.find_role(user, number, digest_id, context_id)
        if not send:
            self.say(user, f"I couldn't find role {number}. Reply to the message it's in, or send *saved*.")
            return
        self.conn.execute("INSERT OR IGNORE INTO saved (user_id, job_id, saved_at) VALUES (?, ?, ?)",
                          (user["id"], send["job_id"], utcnow()))
        self.conn.commit()
        log_event(self.conn, user["id"], "saved", {"job_id": send["job_id"]})
        job = get_job(self.conn, send["job_id"])
        if job["deadline_kind"] == "date":
            self.say(user, f"Saved *{render.title_text(job['title'])}*. I'll remind you the day before it closes.")
        else:
            self.say(user, f"Saved *{render.title_text(job['title'])}*. It has no closing date listed, so apply soon.")

    def list_saved(self, user):
        rows = self.conn.execute(
            "SELECT s.job_id, x.code FROM saved s JOIN jobs j ON j.id = s.job_id "
            "LEFT JOIN sends x ON x.user_id = s.user_id AND x.job_id = s.job_id WHERE s.user_id = ? "
            "ORDER BY j.deadline_date IS NULL, j.deadline_date", (user["id"],)).fetchall()
        if not rows:
            self.say(user, "Nothing saved yet. Reply *save 1* under a role to keep it.")
            return
        today = self.today()
        lines = []
        for i, row in enumerate(rows, start=1):
            job = get_job(self.conn, row["job_id"])
            link = f"{settings.short_link_base}/{row['code']}" if row["code"] else job["url"]
            lines.append(f"{i}. *{render.title_text(job['title'])}*, {render.clean(job.get('company_name'))}\n"
                         f"⏳ {render.deadline_line(job['deadline_kind'], job.get('deadline_date'), today)}\n🔗 {link}")
        self.say(user, "Your saved roles, soonest deadline first:\n\n" + "\n\n".join(lines))

    def not_role(self, user, number: int, context_id: str | None):
        send = self.find_role(user, number, context_id=context_id)
        if not send:
            self.say(user, f"I couldn't find role {number}.")
            return
        self.say(user, "Why isn't it right?", [(f"notwhy:{send['job_id']}:field", "Not my field"),
                                              (f"notwhy:{send['job_id']}:eligible", "Not eligible"),
                                              (f"notwhy:{send['job_id']}:company", "Not this company")])

    def not_reason(self, user, job_id: int, reason: str):
        self.conn.execute("UPDATE sends SET feedback = ? WHERE user_id = ? AND job_id = ?",
                          (f"not:{reason}", user["id"], job_id))
        if reason == "company":
            job = get_job(self.conn, job_id)
            if job and job.get("company_id"):
                self.conn.execute("INSERT OR IGNORE INTO muted_companies (user_id, company_id) VALUES (?, ?)",
                                  (user["id"], job["company_id"]))
        self.conn.commit()
        log_event(self.conn, user["id"], "not_for_me", {"job_id": job_id, "reason": reason})
        self.say(user, "Got it. I'll send fewer like that.")

    def more(self, user):
        score_pending(self.conn, self.llm, user["id"], self.today())
        items = one_per_company(ranked_jobs(self.conn, user["id"], self.today()))
        if not items:
            self.say(user, "That's everything that fits you right now. I'll message you when new roles appear.")
            return
        digest_id = queue_digest(self.conn, user["id"], items, kind="more")
        deliver(self.conn, self.channel, digest_id, self.clock())

    def forwarded(self, user, url: str):
        try:
            text = fetch_page_text(url)
            extracted = self.llm.extract_jobs(text, url, self.today())
        except Exception:  # noqa: BLE001 - any fetch or parse failure gets the same reply
            extracted = []
        added = store_extracted(self.conn, extracted, source="forwarded", fallback_url=url)
        log_event(self.conn, user["id"], "forwarded", {"url": url, "added": added})
        if added:
            self.say(user, f"Thanks. Added {added} role{'s' if added > 1 else ''} for everyone who fits.")
        else:
            self.say(user, "Thanks. I couldn't read a job posting there, so the team will take a look.")

    def delete_user(self, user):
        for cv in self.conn.execute("SELECT path FROM cv_files WHERE user_id = ?", (user["id"],)):
            Path(cv["path"]).unlink(missing_ok=True)
        self.say(user, "Deleted. Your profile, CV and history are gone, and you won't hear from instern again.")
        self.conn.execute("DELETE FROM events WHERE user_id = ?", (user["id"],))
        self.conn.execute("DELETE FROM users WHERE id = ?", (user["id"],))
        self.conn.commit()


RIGHTS_BUTTONS = [("rights:yes", "Yes"), ("rights:no", "No"), ("rights:unsure", "Not sure")]
