import pytest

from instern.ingest import is_student_title


@pytest.mark.parametrize("title", [
    "Wealth - Citigold, Summer Analyst, Hong Kong, 2027",
    "Software Engineering Intern",
    "Internship - Data",
    "Graduate Engineer (HKIE Scheme A) 2027",
    "Binance Accelerator Program - Internal Audit (Technology)",
    "Junior Product Manager",
])
def test_student_titles_kept(title):
    assert is_student_title(title)


@pytest.mark.parametrize("title", [
    "VP, Internal Audit Manager- Investments",
    "Equity Research – Analyst, China Internet (Hong Kong)",
    "AI Engineer (internal tool)",
    "SVP, International Personal Banking Advisory Head",
])
def test_senior_titles_dropped(title):
    assert not is_student_title(title)


def test_unchanged_page_is_not_reread(tmp_path):
    """A `page` source is sent to Claude only when its text changed since the last successful read."""
    from datetime import date

    import httpx

    from instern.db import connect
    from instern.ingest import run_ingest

    employers = tmp_path / "employers.yaml"
    employers.write_text("employers:\n  - name: Page Co\n    type: page\n    url: https://careers.example/hk\n")
    page = {"html": "<html><body><h1>Software Engineer Intern</h1><p>Apply by 1 Dec.</p></body></html>"}
    http = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=page["html"])))

    class CountingLLM:
        calls = 0

        def extract_jobs(self, page_text, url, today):
            self.calls += 1
            return [{"title": "Software Engineer Intern", "company": "Page Co", "url": url, "location": "Hong Kong",
                     "category": "software", "role_type": "internship", "deadline_kind": "none"}]

    conn, llm, today = connect(":memory:"), CountingLLM(), date(2026, 11, 25)
    run_ingest(conn, llm, str(employers), today, http)
    assert llm.calls == 1

    page["html"] = page["html"].replace("<p>", "\n\n  <p>")  # whitespace-only change
    summary = run_ingest(conn, llm, str(employers), today, http)
    assert llm.calls == 1
    assert summary["sources"]["Page Co"]["unchanged"] == 1

    page["html"] = page["html"].replace("1 Dec", "8 Dec")
    run_ingest(conn, llm, str(employers), today, http)
    assert llm.calls == 2
