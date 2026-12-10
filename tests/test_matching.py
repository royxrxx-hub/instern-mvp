from datetime import date, datetime, timedelta

from instern.config import HKT
from instern.matching import Ranked, company_score, decide, passes_filters, urgency

TODAY = date(2026, 11, 24)
NOON = datetime(2026, 11, 24, 12, tzinfo=HKT)


def job(id_, company_id, deadline_kind="none", deadline_date=None, **extra):
    base = {"id": id_, "company_id": company_id, "deadline_kind": deadline_kind, "deadline_date": deadline_date,
            "first_seen_at": "2026-11-20T00:00:00+00:00", "status": "open", "category": "software",
            "role_type": "internship", "cohort_years": [], "location": "Hong Kong"}
    return {**base, **extra}


def ranked(id_, company_id, fit, **kw):
    return Ranked(job(id_, company_id, **kw), fit, 0.3, 0.5)


def test_urgency_bands():
    assert urgency(job(1, 1, "date", "2026-11-26"), TODAY) == 1.0
    assert urgency(job(1, 1, "date", "2026-11-30"), TODAY) == 0.8
    assert urgency(job(1, 1, "date", "2027-01-30"), TODAY) == 0.15
    assert urgency(job(1, 1, "rolling"), TODAY) == 0.7
    assert urgency(job(1, 1, "none"), TODAY) == 0.3


def test_company_score_example_from_plan():
    assert round(company_score({"brand_tier": 1.0, "staff": 210_000}), 2) == 1.0
    assert abs(company_score({"brand_tier": None, "staff": 140}) - 0.235) < 0.005


def test_worked_example_from_plan():
    bank = Ranked(job(1, 1), 0.72, 1.0, 1.0)
    startup = Ranked(job(2, 2), 0.90, 0.7, 0.24)
    assert abs(bank.total - 0.86) < 0.005
    assert abs(startup.total - 0.685) < 0.005


def test_hard_filters():
    profile = {"categories": ["software"], "role_types": ["internship"], "graduation_year": 2028, "work_rights": "no"}
    assert passes_filters(job(1, 1), profile, TODAY, set())
    assert not passes_filters(job(1, 1, category="finance"), profile, TODAY, set())
    assert not passes_filters(job(1, 1, cohort_years=[2027]), profile, TODAY, set())
    assert not passes_filters(job(1, 1, "date", "2026-11-24"), profile, TODAY, set())  # closes today
    assert not passes_filters(job(1, 1), profile, TODAY, {1})  # muted company
    assert not passes_filters(job(1, 1, needs_hk_right_to_work=1), profile, TODAY, set())
    assert not passes_filters(job(1, 1, location="Singapore"), profile, TODAY, set())


def test_sending_rule():
    week_ago = (NOON - timedelta(days=7)).isoformat()
    two_strong = [ranked(1, 1, 0.8), ranked(2, 2, 0.75), ranked(3, 2, 0.9)]
    items, reason = decide(two_strong, NOON, None, week_ago)
    assert reason == "2 or more strong matches" and [i.job["id"] for i in items] == [1, 2]  # one per company

    one_strong = [ranked(1, 1, 0.8), ranked(2, 2, 0.6)]
    assert decide(one_strong, NOON, (NOON - timedelta(days=1)).isoformat(), week_ago)[1] == "waiting for a strong match"
    items, reason = decide(one_strong, NOON, (NOON - timedelta(days=2)).isoformat(), week_ago)
    assert reason == "nothing sent for 2+ days" and len(items) == 1

    urgent = [ranked(1, 1, 0.75, deadline_kind="date", deadline_date="2026-11-26")]
    assert decide(urgent, NOON, (NOON - timedelta(hours=30)).isoformat(), week_ago)[1].startswith("strong match closing")

    medium = [ranked(1, 1, 0.6), ranked(2, 2, 0.58)]
    assert decide(medium, NOON, (NOON - timedelta(days=4)).isoformat(), week_ago)[0] == []
    assert decide(medium, NOON, (NOON - timedelta(days=5)).isoformat(), week_ago)[1] == "5+ days without a strong match"


def test_daily_cap_and_quiet_hours():
    strong = [ranked(1, 1, 0.8), ranked(2, 2, 0.8)]
    earlier_today = NOON.replace(hour=9).isoformat()
    assert decide(strong, NOON, earlier_today, earlier_today)[1] == "already sent today"
    assert decide(strong, NOON.replace(hour=23, minute=30), None, earlier_today)[1] == "quiet hours"
    assert decide(strong, NOON.replace(hour=7), None, earlier_today)[1] == "quiet hours"
