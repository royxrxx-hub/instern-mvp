"""Every Claude call instern makes, behind one interface.

`ClaudeLLM` talks to the Claude API. `FakeLLM` is a keyword-based stand-in so the
simulator and tests run offline with no API key.
"""

from __future__ import annotations

import base64
import json
import re
from datetime import date
from typing import Any, Protocol

CATEGORIES = [
    "software", "data", "ml_ai", "quant", "hardware_electrical", "civil_structural",
    "building_services", "mechanical", "biotech", "research_assistant", "product",
    "cybersecurity", "finance", "investment_banking", "consulting", "operations",
    "marketing", "design", "other",
]
ROLE_TYPES = ["internship", "graduate", "part_time", "experienced"]


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


ROLES_SCHEMA = _obj({
    "categories": {"type": "array", "items": {"type": "string", "enum": CATEGORIES}},
    "role_types": {"type": "array", "items": {"type": "string", "enum": ROLE_TYPES}},
})

PROFILE_SCHEMA = _obj({
    "name": _nullable({"type": "string"}),
    "university": _nullable({"type": "string"}),
    "major": _nullable({"type": "string"}),
    "year_of_study": _nullable({"type": "string"}),
    "graduation_year": _nullable({"type": "integer"}),
    "skills": {"type": "array", "items": {"type": "string"}},
    "experience_summary": {"type": "string"},
    "languages": {"type": "array", "items": {"type": "string"}},
    "readable": {"type": "boolean"},
})

JOBS_SCHEMA = _obj({
    "jobs": {"type": "array", "items": _obj({
        "title": {"type": "string"},
        "company": {"type": "string"},
        "company_one_liner": _nullable({"type": "string"}),
        "company_staff_range": _nullable({"type": "string"}),
        "url": _nullable({"type": "string"}),
        "location": {"type": "string"},
        "category": {"type": "string", "enum": CATEGORIES},
        "role_type": {"type": "string", "enum": ROLE_TYPES},
        "cohort_years": {"type": "array", "items": {"type": "integer"}},
        "deadline_kind": {"type": "string", "enum": ["date", "rolling", "none"]},
        "deadline_date": _nullable({"type": "string"}),
        "requirements": {"type": "string"},
        "needs_hk_right_to_work": _nullable({"type": "boolean"}),
        "recruiter_name": _nullable({"type": "string"}),
        "recruiter_contact": _nullable({"type": "string"}),
    })},
})

FIT_SCHEMA = _obj({
    "scores": {"type": "array", "items": _obj({
        "job_id": {"type": "integer"},
        "fit": {"type": "number"},
        "reason": {"type": "string"},
    })},
})

INTENT_SCHEMA = _obj({
    "intent": {"type": "string", "enum": [
        "more", "save", "saved", "not", "pause", "resume", "delete", "question", "other"]},
    "number": _nullable({"type": "integer"}),
})

CV_SYSTEM = """You read CVs of Hong Kong university students and extract a job-matching profile.
Never extract or repeat a photo, HKID or passport number, date of birth, age, nationality,
marital status, religion, home address or phone number, even if the CV shows them.
Return null for anything the CV doesn't state. readable=false only if this is not a CV
or no text can be read."""

JOB_SYSTEM = """You extract job postings for an internship and graduate job alert service in Hong Kong.
Return one entry per distinct posting on the page (usually one). Return no entries if the page
is not a job posting or listing. Dates are YYYY-MM-DD in Hong Kong time. deadline_kind is
'date' only if the posting states a closing date, 'rolling' if it says applications are
reviewed on a rolling basis or close when filled, otherwise 'none'. cohort_years lists the
graduation years the role targets (e.g. 'penultimate-year students' in a summer 2027
internship means graduating 2028); leave it empty if it isn't stated or implied.
needs_hk_right_to_work is true if it requires HK permanent residency or the right to work in
HK without sponsorship, false if it offers visa sponsorship, null if not stated.
recruiter_name and recruiter_contact only if the posting itself names a person, team, email or
phone for applicants. company_one_liner is what the company does in six words or fewer.
On a listing page, links appear as "text (url)": set url to the role's own link. Skip general
pages about a programme unless they describe one specific programme students can apply to."""

FIT_SYSTEM = """You score how well a student's profile fits each job, from 0.0 (no fit) to 1.0
(excellent fit), judging skills, experience and field of study against the job's requirements.
Ignore company prestige and deadlines; those are scored elsewhere. Be calibrated: 0.7 or more
means the student is a strong candidate who should apply. Give a one-sentence reason."""

INTENT_SYSTEM = """You sort a WhatsApp message sent to instern, a job alert bot, into one intent.
more = wants more roles; save = wants to keep role N; saved = wants their saved list;
not = role N isn't right for them; pause / resume = stop or restart alerts for a while;
delete = wants their data deleted; question = asks something about instern or jobs;
other = anything else. number is the role number they mention, if any."""


class LLM(Protocol):
    def map_roles(self, text: str) -> dict: ...
    def parse_cv(self, data: bytes, mime: str) -> dict: ...
    def fix_profile(self, profile: dict, correction: str) -> dict: ...
    def extract_jobs(self, page_text: str, url: str, today: date) -> list[dict]: ...
    def score_fit(self, profile: dict, jobs: list[dict]) -> list[dict]: ...
    def classify(self, text: str) -> dict: ...


class LLMRefusal(RuntimeError):
    pass


def _docx_text(data: bytes) -> str:
    import io

    import docx  # python-docx

    document = docx.Document(io.BytesIO(data))
    return "\n".join(p.text for p in document.paragraphs)


def cv_content_blocks(data: bytes, mime: str) -> list[dict]:
    """Turn an uploaded CV into Claude content blocks."""
    if mime == "application/pdf":
        return [{"type": "document", "source": {
            "type": "base64", "media_type": "application/pdf",
            "data": base64.standard_b64encode(data).decode()}}]
    if mime in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        return [{"type": "image", "source": {
            "type": "base64", "media_type": mime,
            "data": base64.standard_b64encode(data).decode()}}]
    if "wordprocessingml" in mime:
        return [{"type": "text", "text": _docx_text(data)}]
    return [{"type": "text", "text": data.decode("utf-8", errors="replace")}]


class ClaudeLLM:
    """Claude API calls. Model defaults to Claude Opus 5.5 at low effort.

    Server-side refusal fallback is on (`fallbacks="default"`), so a request a safety
    classifier declines is retried on Anthropic's recommended fallback model.
    """

    def __init__(self, model: str):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model

    def _json(self, system: str, content: list[dict] | str, schema: dict, max_tokens: int = 8000) -> Any:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            raise LLMRefusal(str(getattr(response, "stop_details", "")))
        if response.stop_reason == "max_tokens":
            raise RuntimeError("Claude response hit max_tokens")
        text = next(block.text for block in response.content if block.type == "text")
        return json.loads(text)

    def map_roles(self, text: str) -> dict:
        return self._json(
            "Map a student's description of the roles they want onto the given categories and role "
            "types. If they don't say a type, assume internship.",
            text, ROLES_SCHEMA, 2000)

    def parse_cv(self, data: bytes, mime: str) -> dict:
        content = cv_content_blocks(data, mime) + [{"type": "text", "text": "Extract the profile."}]
        return self._json(CV_SYSTEM, content, PROFILE_SCHEMA)

    def fix_profile(self, profile: dict, correction: str) -> dict:
        content = (f"Current profile:\n{json.dumps(profile, ensure_ascii=False)}\n\n"
                   f"The student says: {correction}\n\nReturn the corrected profile.")
        return self._json(CV_SYSTEM, content, PROFILE_SCHEMA)

    def extract_jobs(self, page_text: str, url: str, today: date) -> list[dict]:
        content = f"Today is {today.isoformat()}. Page URL: {url}\n\n{page_text[:60000]}"
        return self._json(JOB_SYSTEM, content, JOBS_SCHEMA, 12000)["jobs"]

    def score_fit(self, profile: dict, jobs: list[dict]) -> list[dict]:
        listing = "\n\n".join(
            f"job_id {j['id']}: {j['title']} at {j.get('company', '')}\n{(j.get('requirements') or '')[:1500]}"
            for j in jobs)
        content = f"Student profile:\n{json.dumps(profile, ensure_ascii=False)}\n\nJobs:\n{listing}"
        scores = self._json(FIT_SYSTEM, content, FIT_SCHEMA, 8000)["scores"]
        for s in scores:
            s["fit"] = max(0.0, min(1.0, float(s["fit"])))
        return scores

    def classify(self, text: str) -> dict:
        return self._json(INTENT_SYSTEM, text, INTENT_SCHEMA, 1000)


# --- Offline stand-in -------------------------------------------------------------

_CATEGORY_WORDS = {
    "software": ["software", "developer", "engineer", "backend", "frontend", "full stack", "swe", "programming"],
    "data": ["data", "analyst", "analytics", "sql", "bi "],
    "ml_ai": ["machine learning", "ml", "ai ", "artificial intelligence", "deep learning"],
    "quant": ["quant", "trading", "trader"],
    "hardware_electrical": ["hardware", "electrical", "electronic", "embedded"],
    "civil_structural": ["civil", "structural", "scheme a"],
    "biotech": ["biotech", "biology", "biomedical", "lab "],
    "research_assistant": ["research assistant"],
    "product": ["product manager", "product management"],
    "cybersecurity": ["security", "cyber"],
    "investment_banking": ["investment banking", "ibd", "m&a"],
    "finance": ["finance", "bank", "accounting", "audit", "risk"],
    "consulting": ["consulting", "consultant"],
    "operations": ["operations"],
    "marketing": ["marketing"],
    "design": ["designer", "ux", "ui "],
}
_SKILLS = ["python", "java", "javascript", "typescript", "react", "sql", "c++", "excel", "r",
           "machine learning", "statistics", "matlab", "autocad", "financial modelling", "go", "aws"]


def _guess_categories(text: str) -> list[str]:
    low = f" {text.lower()} "
    found = [cat for cat, words in _CATEGORY_WORDS.items() if any(w in low for w in words)]
    return found or ["other"]


def _guess_role_type(text: str) -> str:
    low = text.lower()
    if "intern" in low or "summer" in low or "placement" in low:
        return "internship"
    if "graduate" in low or "trainee" in low or "analyst programme" in low:
        return "graduate"
    if "part-time" in low or "part time" in low:
        return "part_time"
    return "experienced"


class FakeLLM:
    """Keyword heuristics with the same interface as ClaudeLLM. For offline runs and tests."""

    def map_roles(self, text: str) -> dict:
        types = sorted({_guess_role_type(text)} - {"experienced"}) or ["internship"]
        return {"categories": [c for c in _guess_categories(text) if c != "other"] or ["other"], "role_types": types}

    def parse_cv(self, data: bytes, mime: str) -> dict:
        text = data.decode("utf-8", errors="replace") if mime.startswith("text") else ""
        low = text.lower()
        year = re.search(r"(?:graduat\w*|class of|expected)\D{0,20}(20\d\d)", low)
        uni = next((u for u in ["HKUST", "HKU", "CUHK", "PolyU", "CityU", "HKBU"] if u.lower() in low), None)
        major = re.search(r"(?:bsc|beng|ba|bba)\w*\s+(?:in\s+)?([a-z &]+)", low)
        return {
            "name": None,
            "university": uni,
            "major": major.group(1).strip().title() if major else None,
            "year_of_study": None,
            "graduation_year": int(year.group(1)) if year else None,
            "skills": [s for s in _SKILLS if re.search(rf"(?<![a-z]){re.escape(s)}(?![a-z])", low)],
            "experience_summary": text[:300],
            "languages": [lang for lang in ["English", "Cantonese", "Mandarin"] if lang.lower() in low],
            "readable": bool(text.strip()),
        }

    def fix_profile(self, profile: dict, correction: str) -> dict:
        fixed = dict(profile)
        year = re.search(r"20\d\d", correction)
        if year:
            fixed["graduation_year"] = int(year.group(0))
        return fixed

    def extract_jobs(self, page_text: str, url: str, today: date) -> list[dict]:
        lines = [line.strip() for line in page_text.splitlines() if line.strip()]
        if not lines:
            return []
        title = lines[0][:120]
        company = next((line.split(":", 1)[1].strip() for line in lines if line.lower().startswith("company:")), "Unknown")
        deadline = re.search(r"(?:deadline|closing date|apply by)\D{0,12}(20\d\d-\d\d-\d\d)", page_text, re.I)
        rolling = re.search(r"rolling basis|until filled", page_text, re.I)
        cohort = [int(y) for y in re.findall(r"graduat\w* in (20\d\d)", page_text, re.I)]
        return [{
            "title": title, "company": company, "company_one_liner": None, "company_staff_range": None,
            "url": url, "location": "Hong Kong", "category": _guess_categories(page_text)[0],
            "role_type": _guess_role_type(page_text), "cohort_years": cohort,
            "deadline_kind": "date" if deadline else ("rolling" if rolling else "none"),
            "deadline_date": deadline.group(1) if deadline else None,
            "requirements": page_text[:1500],
            "needs_hk_right_to_work": True if re.search(r"permanent resident", page_text, re.I) else None,
            "recruiter_name": None, "recruiter_contact": None,
        }]

    def score_fit(self, profile: dict, jobs: list[dict]) -> list[dict]:
        skills = {s.lower() for s in profile.get("skills") or []}
        out = []
        for job in jobs:
            text = f"{job['title']} {job.get('requirements') or ''}".lower()
            hits = sum(1 for s in skills if re.search(rf"(?<![a-z]){re.escape(s)}(?![a-z])", text))
            base = 0.45 if job.get("category") in (profile.get("categories") or []) else 0.2
            fit = min(1.0, base + 0.12 * hits)
            out.append({"job_id": job["id"], "fit": round(fit, 2), "reason": f"{hits} matching skills"})
        return out

    def classify(self, text: str) -> dict:
        return {"intent": "other", "number": None}
