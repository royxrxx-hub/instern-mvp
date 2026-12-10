"""Chat with the bot in your terminal, as if you were a student on WhatsApp.

    python -m instern.simulate --fake-llm --seed

Type messages as the student. Slash commands:
    /cv PATH        send a CV file (PDF, Word, image or .txt)
    /tap N          tap button N of the last message that had buttons (or /tap Looks right)
    /reply ID TEXT  reply to a specific bot message (IDs are shown as sim-N)
    /tick           run the scheduler (sending rule, reminders); add "search" to also search for jobs
    /time ISO       set the clock, e.g. /time 2026-11-26T09:00+08:00
    /seed           load fictional demo roles
    /approve        approve every digest waiting for review
    /quit
"""

from __future__ import annotations

import argparse
import os
import shlex
from datetime import datetime, timezone

from .bot import Bot, Inbound
from .config import HKT, settings
from .db import connect
from .demo import seed
from .messaging import SimulatorChannel


class Simulator:
    def __init__(self, db_path: str, fake_llm: bool, wa_id: str, name: str | None, echo: bool = True):
        if fake_llm:
            os.environ["INSTERN_FAKE_LLM"] = "1"
        from .app import build_llm

        self.conn = connect(db_path)
        self.channel = SimulatorChannel(echo=echo)
        self.now = datetime.now(timezone.utc)
        self.bot = Bot(self.conn, self.channel, build_llm(), clock=lambda: self.now)
        self.wa_id, self.name = wa_id, name

    def last_buttons(self):
        for sent in reversed(self.channel.outbox):
            if sent.buttons:
                return sent.buttons
        return []

    def run(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        if not line.startswith("/"):
            self.bot.handle(Inbound(self.wa_id, "text", line, name=self.name))
            return
        cmd, *rest = shlex.split(line)
        if cmd == "/cv":
            media_id = self.channel.add_media(rest[0])
            data, mime = self.channel.download_media(media_id)
            kind = "image" if mime.startswith("image/") else "document"
            if rest[0].endswith(".txt"):
                mime = "text/plain"
            self.bot.handle(Inbound(self.wa_id, kind, media_id=media_id, mime=mime, name=self.name))
        elif cmd == "/tap":
            buttons = self.last_buttons()
            label = " ".join(rest)
            chosen = (buttons[int(label) - 1] if label.isdigit() and int(label) <= len(buttons)
                      else next((b for b in buttons if b[1].lower() == label.lower()), None))
            if not chosen:
                print(f"No button '{label}'. Buttons: {[b[1] for b in buttons]}")
                return
            self.bot.handle(Inbound(self.wa_id, "button", button_id=chosen[0], name=self.name))
        elif cmd == "/reply":
            self.bot.handle(Inbound(self.wa_id, "text", " ".join(rest[1:]), context_id=rest[0], name=self.name))
        elif cmd == "/tick":
            from .scheduler import tick
            print(tick(self.conn, self.channel, self.bot.llm, self.now, search="search" in rest))
        elif cmd == "/time":
            self.now = datetime.fromisoformat(rest[0]).astimezone(timezone.utc)
            print(f"Clock: {self.now.astimezone(HKT):%a %d %b %Y %H:%M} HKT")
        elif cmd == "/seed":
            print(f"Added {seed(self.conn)} demo roles.")
        elif cmd == "/approve":
            from .outbox import deliver
            for d in self.conn.execute("SELECT id FROM digests WHERE status = 'pending_review'").fetchall():
                self.conn.execute("UPDATE digests SET status = 'approved' WHERE id = ?", (d["id"],))
                deliver(self.conn, self.channel, d["id"], self.now)
        else:
            print(__doc__)


def main() -> None:
    parser = argparse.ArgumentParser(description="instern WhatsApp simulator")
    parser.add_argument("--db", default="simulator.db")
    parser.add_argument("--fake-llm", action="store_true", help="no Claude calls: keyword heuristics instead")
    parser.add_argument("--as", dest="wa_id", default="85290000001")
    parser.add_argument("--name", default="Alex")
    parser.add_argument("--seed", action="store_true", help="load fictional demo roles first")
    parser.add_argument("--script", help="run lines from a file instead of typing")
    args = parser.parse_args()
    sim = Simulator(args.db, args.fake_llm, args.wa_id, args.name)
    if args.seed:
        sim.run("/seed")
    if args.script:
        with open(args.script, encoding="utf-8") as f:
            for line in f:
                if line.strip() and not line.startswith("#"):
                    print(f"\n>> {line.strip()}")
                    sim.run(line)
        return
    print(__doc__)
    while True:
        try:
            line = input("\nyou> ")
        except (EOFError, KeyboardInterrupt):
            break
        if line.strip() == "/quit":
            break
        sim.run(line)


if __name__ == "__main__":
    main()
