"""End to end: a student onboards, gets roles, saves one, gets reminded, then leaves."""

from datetime import datetime
from pathlib import Path

import pytest

from instern.bot import Bot, Inbound
from instern.config import HKT
from instern.db import connect
from instern.demo import seed
from instern.llm import FakeLLM
from instern.messaging import SimulatorChannel
from instern.scheduler import tick

CV = Path(__file__).parent / "fixtures" / "cv_alex.txt"
WA = "85290000001"


class World:
    def __init__(self):
        self.conn = connect(":memory:")
        seed(self.conn)
        self.channel = SimulatorChannel(echo=False)
        self.now = datetime(2026, 11, 24, 10, tzinfo=HKT)
        self.bot = Bot(self.conn, self.channel, FakeLLM(), clock=lambda: self.now)

    def say(self, text, wa=WA, context_id=None):
        self.bot.handle(Inbound(wa, "text", text, name="Alex", context_id=context_id))
        return self.channel.outbox[-1]

    def send_cv(self, wa=WA):
        media_id = self.channel.add_media(str(CV))
        self.bot.handle(Inbound(wa, "document", media_id=media_id, mime="text/plain", name="Alex"))
        return self.channel.outbox[-1]

    def tap(self, title, wa=WA):
        for sent in reversed(self.channel.outbox):
            for bid, label in sent.buttons:
                if label == title:
                    self.bot.handle(Inbound(wa, "button", button_id=bid))
                    return self.channel.outbox[-1]
        raise AssertionError(f"no button {title}")

    def user(self, wa=WA):
        return self.conn.execute("SELECT * FROM users WHERE wa_id = ?", (wa,)).fetchone()

    def onboard(self, wa=WA):
        self.say("Hi instern", wa)
        self.say("software engineering or data internships", wa)
        self.send_cv(wa)
        self.tap("Looks right", wa)
        return self.tap("Yes", wa)


@pytest.fixture
def w():
    return World()


def test_onboarding_two_questions_then_first_digest(w):
    assert "1/2 · What roles" in w.say("Hi instern").text
    assert "2/2 · Send me your CV" in w.say("software engineering or data internships").text
    summary = w.send_cv()
    assert "Computer Science, HKUST, graduating 2028" in summary.text
    assert [b[1] for b in summary.buttons] == ["Looks right", "Fix something"]
    assert "work in Hong Kong without a visa" in w.tap("Looks right").text
    first = w.tap("Yes")
    assert "Software Engineer Intern, Summer 2027" in first.text
    assert first.kind == "text"  # inside the 24-hour window, so a normal message
    assert "Quant" not in first.text and "Scheme A" not in first.text  # wrong category / year
    assert w.user()["state"] == "active"
    cv_rows = w.conn.execute("SELECT * FROM cv_files").fetchall()
    assert cv_rows and all(r["deleted_at"] for r in cv_rows)  # raw CV gone once confirmed


def test_one_role_per_company_and_save_saved_not(w):
    first = w.onboard()
    companies = [line for line in first.text.splitlines() if " · " in line and not line.startswith(("⏳", "👤"))]
    assert len(companies) == len({c.split(" · ")[0] for c in companies})
    assert "remind you the day before" in w.say("save 1").text
    assert "Your saved roles" in w.say("saved").text
    assert [b[1] for b in w.say("not 2").buttons] == ["Not my field", "Not eligible", "Not this company"]
    w.tap("Not this company")
    assert w.conn.execute("SELECT count(*) FROM muted_companies").fetchone()[0] == 1
    assert "everything that fits you" in w.say("more").text


def test_save_uses_the_message_the_student_replied_to(w):
    first = w.onboard()
    reply = w.say("save 2", context_id=first.id)
    saved_job = w.conn.execute("SELECT job_id FROM saved").fetchone()["job_id"]
    second = w.conn.execute("SELECT job_id FROM sends WHERE position = 2").fetchone()["job_id"]
    assert saved_job == second and "Saved" in reply.text


def test_reminder_day_before_close_asks_did_you_apply(w):
    w.onboard()
    w.say("save 1")
    w.now = datetime(2026, 11, 26, 9, tzinfo=HKT)  # role closes on the 27th
    report = tick(w.conn, w.channel, w.bot.llm, w.now, search=False)
    assert report["reminders"] == 1
    reminder = w.channel.outbox[-1]
    assert reminder.kind == "template"  # student hasn't messaged in 24 hours
    w.bot.handle(Inbound(WA, "button", button_id=reminder.buttons[0][0]))
    assert w.conn.execute("SELECT applied FROM saved").fetchone()["applied"] == "yes"


def test_scheduler_queues_for_review_and_respects_daily_cap(w):
    w.onboard()
    assert "already sent today" in tick(w.conn, w.channel, w.bot.llm, w.now, search=False)["decisions"][WA]
    w.now = datetime(2026, 11, 30, 10, tzinfo=HKT)
    w.conn.execute("UPDATE scores SET fit = 0.9")  # the one unsent role becomes a strong match
    w.conn.commit()
    report = tick(w.conn, w.channel, w.bot.llm, w.now, search=False)
    assert report["decisions"][WA] == "nothing sent for 2+ days" and report["queued"] == 1
    assert w.conn.execute("SELECT count(*) FROM digests WHERE status = 'pending_review'").fetchone()[0] == 1
    assert tick(w.conn, w.channel, w.bot.llm, w.now, search=False)["decisions"][WA] == "digest already waiting"


def test_stop_pause_and_delete(w):
    w.onboard()
    assert [b[1] for b in w.say("pause").buttons] == ["1 week", "1 month", "Until I say"]
    w.tap("1 week")
    assert w.user()["status"] == "paused"
    assert "back on" in w.say("resume").text
    assert "won't get any more" in w.say("STOP").text
    assert w.user()["status"] == "stopped"
    outbox_size = len(w.channel.outbox)
    w.say("more")
    assert len(w.channel.outbox) == outbox_size  # silent after STOP
    assert "Welcome back" in w.say("start").text
    w.say("delete my data")
    w.tap("Delete")
    assert w.user() is None


def test_no_cv_path(w):
    w.say("Hi")
    w.say("data analyst")
    assert "major" in w.say("no cv").text
    summary = w.say("BSc in Statistics, graduating in 2027")
    assert "graduating 2027" in summary.text


def test_off_topic_gets_redirected(w):
    w.onboard()
    assert "I only handle job alerts" in w.say("what's the weather tomorrow?").text
