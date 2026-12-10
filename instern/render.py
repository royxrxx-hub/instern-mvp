"""Turns jobs into WhatsApp text, following the message spec in the plan."""

from __future__ import annotations

import re
from datetime import date, datetime

from .config import HKT

MAX_TITLE = 60


def clean(text: str | None) -> str:
    """One line, no WhatsApp markup characters, no runs of spaces."""
    text = re.sub(r"[*_~`]", "", text or "")
    return re.sub(r"\s+", " ", text).strip()


def title_text(title: str) -> str:
    t = clean(title)
    return t if len(t) <= MAX_TITLE else t[: MAX_TITLE - 1].rstrip() + "…"


def staff_text(staff: int | None, staff_range: str | None) -> str | None:
    if staff:
        if staff >= 10_000:
            return f"{round(staff / 1000)}k"
        if staff >= 1000:
            return f"{staff / 1000:.1f}k".replace(".0k", "k")
        return f"~{staff}"
    if staff_range:
        return clean(staff_range).replace("-", "–")
    return None


def deadline_line(kind: str, deadline: str | None, today: date) -> str:
    """Exactly one of the four allowed formats."""
    if kind == "date" and deadline:
        d = date.fromisoformat(deadline)
        days = (d - today).days
        if days <= 0:
            return "Closes today"
        unit = "day" if days == 1 else "days"
        return f"Closes in {days} {unit} ({d.strftime('%a')} {d.day} {d.strftime('%b')})"
    if kind == "rolling":
        return "Rolling, apply early"
    return "Deadline not listed"


def company_line(job: dict) -> str:
    parts = [clean(job.get("company_name")) or "Company not named"]
    if job.get("one_liner"):
        parts.append(clean(job["one_liner"]))
    staff = staff_text(job.get("staff"), job.get("staff_range"))
    if staff:
        parts.append(f"{staff} staff")
    return " · ".join(parts)


def recruiter_text(job: dict) -> str | None:
    bits = [clean(job.get("recruiter_name")), clean(job.get("recruiter_contact"))]
    bits = [b for b in bits if b]
    return " · ".join(bits) if bits else None


def greeting(now: datetime, name: str | None) -> str:
    hour = now.astimezone(HKT).hour
    part = "Morning" if hour < 12 else ("Afternoon" if hour < 18 else "Evening")
    return f"{part} {clean(name)}".strip() if name else part


def listing(job: dict, link: str, today: date) -> str:
    lines = [f"*{title_text(job['title'])}*", company_line(job),
             f"⏳ {deadline_line(job['deadline_kind'], job.get('deadline_date'), today)}"]
    recruiter = recruiter_text(job)
    if recruiter:
        lines.append(f"👤 {recruiter}")
    lines.append(f"🔗 {link}")
    return "\n".join(lines)


def digest_text(name: str | None, jobs: list[dict], links: list[str], now: datetime, footer: bool = True) -> str:
    today = now.astimezone(HKT).date()
    n = len(jobs)
    head = f"{greeting(now, name)}, {n} new {'match' if n == 1 else 'matches'}"
    body = "\n\n".join(listing(j, link, today) for j, link in zip(jobs, links))
    text = f"{head}\n\n{body}"
    if footer:
        text += "\n\nReply save 1, more, or pause"
    return text


def template_params(name: str | None, jobs: list[dict], links: list[str], now: datetime) -> list[str]:
    """Variables for the instern_digest_N template.

    Template body (submit to Meta once per N):
        {{1}}, {{2}} new matches
        *{{3}}*  {{4}}  ⏳ {{5}}  🔗 {{6}}   ... four per listing, each on its own line
    Variables can't hold line breaks, so the recruiter rides on the deadline variable.
    """
    today = now.astimezone(HKT).date()
    params = [greeting(now, name), str(len(jobs))]
    for job, link in zip(jobs, links):
        deadline = deadline_line(job["deadline_kind"], job.get("deadline_date"), today)
        recruiter = recruiter_text(job)
        params += [title_text(job["title"]), company_line(job),
                   f"{deadline} · {recruiter}" if recruiter else deadline, link]
    return [template_safe(p) for p in params]


def alert_params(job: dict, link: str, now: datetime) -> list[str]:
    """Variables for instern_alert, the one-role template (body in WHATSAPP_SETUP.md)."""
    today = now.astimezone(HKT).date()
    deadline = deadline_line(job["deadline_kind"], job.get("deadline_date"), today)
    recruiter = recruiter_text(job)
    return [template_safe(p) for p in (title_text(job["title"]), company_line(job),
                                       f"{deadline} · {recruiter}" if recruiter else deadline, link)]


def template_safe(value: str) -> str:
    value = re.sub(r"[\n\t\r]+", " ", value)
    value = re.sub(r" {4,}", "   ", value).strip()
    return value or "-"
