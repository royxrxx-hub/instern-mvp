"""Fictional demo roles so the simulator works offline, with no job search."""

from __future__ import annotations

import sqlite3

from .ingest import store_extracted, upsert_company

COMPANIES = [
    ("Harbourline Bank", "global bank, HK-founded", 210_000, None, 1.0),
    ("Kowloon Robotics", "warehouse robotics startup", 140, None, 0.4),
    ("Peak Street Trading", "prop trading firm", 900, None, 1.0),
    ("Tsing Ma Engineering", "civil engineering consultancy", 3200, None, 0.7),
]


def _job(title, company, category, kind, deadline, reqs, role_type="internship", cohort=None, rights=None,
         recruiter=None, contact=None):
    return {"title": title, "company": company, "company_one_liner": None, "company_staff_range": None,
            "url": f"https://example.com/jobs/{title.lower().replace(' ', '-')}", "location": "Hong Kong",
            "category": category, "role_type": role_type, "cohort_years": cohort or [],
            "deadline_kind": kind, "deadline_date": deadline, "requirements": reqs,
            "needs_hk_right_to_work": rights, "recruiter_name": recruiter, "recruiter_contact": contact}


def seed(conn: sqlite3.Connection) -> int:
    for name, one_liner, staff, staff_range, tier in COMPANIES:
        upsert_company(conn, name, one_liner, staff, staff_range, tier, reviewed=True)
    jobs = [
        _job("Software Engineer Intern, Summer 2027", "Harbourline Bank", "software", "date", "2026-11-27",
             "Python, Java, SQL. Penultimate-year students.", cohort=[2028],
             recruiter="Early Careers HK team", contact="earlycareers@harbourline.example"),
        _job("Data Analyst Intern (Jan-Jun 2027)", "Kowloon Robotics", "data", "rolling", None,
             "SQL, Python, dashboards. Reviewed on a rolling basis.",
             recruiter="Mandy Lau, Talent Partner", contact="mandy.lau@kowloonrobotics.example"),
        _job("Quant Developer Intern, Summer 2027", "Peak Street Trading", "quant", "date", "2026-12-03",
             "C++, Python, statistics.", cohort=[2028]),
        _job("Graduate Engineer (HKIE Scheme A) 2027", "Tsing Ma Engineering", "civil_structural", "date",
             "2026-12-20", "Civil engineering degree. HK permanent residents only.", role_type="graduate",
             cohort=[2027], rights=True),
        _job("Backend Developer Intern", "Kowloon Robotics", "software", "none", None, "Python, AWS, React."),
    ]
    return store_extracted(conn, jobs, source="demo", fallback_url="https://example.com")
