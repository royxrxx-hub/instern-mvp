from datetime import date, datetime

from instern import render
from instern.config import HKT

TODAY = date(2026, 11, 24)


def test_deadline_formats_are_the_four_allowed():
    assert render.deadline_line("date", "2026-11-27", TODAY) == "Closes in 3 days (Fri 27 Nov)"
    assert render.deadline_line("date", "2026-11-25", TODAY) == "Closes in 1 day (Wed 25 Nov)"
    assert render.deadline_line("date", "2026-11-24", TODAY) == "Closes today"
    assert render.deadline_line("rolling", None, TODAY) == "Rolling, apply early"
    assert render.deadline_line("none", None, TODAY) == "Deadline not listed"


def test_staff_text():
    assert render.staff_text(210_000, None) == "210k"
    assert render.staff_text(3200, None) == "3.2k"
    assert render.staff_text(3000, None) == "3k"
    assert render.staff_text(900, None) == "~900"
    assert render.staff_text(None, "51-200") == "51–200"
    assert render.staff_text(None, None) is None


def test_titles_lose_whatsapp_markup_and_get_capped():
    assert render.title_text("*Intern_2027* ~ Tech") == "Intern2027 Tech"
    assert len(render.title_text("x" * 100)) == render.MAX_TITLE


def test_template_params_have_no_line_breaks_or_empties():
    job = {"title": "Software\nIntern", "company_name": "Harbourline Bank", "one_liner": "global bank",
           "staff": 210_000, "deadline_kind": "rolling", "recruiter_name": "Mandy Lau",
           "recruiter_contact": "mandy@x.example"}
    params = render.template_params("Alex", [job], ["http://l/1"], datetime(2026, 11, 24, 9, tzinfo=HKT))
    assert params[0] == "Morning Alex"
    assert params[1:3] == ["1", "Software Intern"]
    assert params[3] == "Harbourline Bank · global bank · 210k staff"
    assert params[4] == "Rolling, apply early · Mandy Lau · mandy@x.example"
    assert params[5] == "http://l/1"
    assert all(p and "\n" not in p and "    " not in p for p in params)


def test_digest_text_shape():
    job = {"title": "Data Analyst Intern", "company_name": "Kowloon Robotics", "one_liner": "warehouse robotics startup",
           "staff": 140, "deadline_kind": "date", "deadline_date": "2026-12-03"}
    text = render.digest_text("Alex", [job], ["http://l/a"], datetime(2026, 11, 24, 20, tzinfo=HKT))
    assert text.startswith("Evening Alex, 1 new match")
    assert "*Data Analyst Intern*" in text
    assert "⏳ Closes in 9 days (Thu 3 Dec)" in text
    assert "👤" not in text  # no recruiter line when the posting names nobody
