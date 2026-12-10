"""Adapters for employers' public job feeds. Each returns Postings for Hong Kong roles."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

UA = {"User-Agent": "instern-job-alerts/0.1 (student job alert service)"}
TIMEOUT = 20


@dataclass
class Posting:
    source_id: str
    title: str
    url: str
    location: str
    text: str


def html_to_text(raw: str, base_url: str | None = None) -> str:
    """Page text. With base_url, links stay inline as "text (url)" so each role keeps its own link."""
    soup = BeautifulSoup(html.unescape(raw or ""), "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()
    if base_url:
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.startswith(("#", "mailto:", "javascript:")) or not a.get_text(strip=True):
                continue
            a.append(f" ({urljoin(base_url, href)})")
    text = soup.get_text("\n")
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def is_hk(location: str) -> bool:
    low = (location or "").lower()
    return "hong kong" in low or re.search(r"\bhk\b", low) is not None


def greenhouse(entry: dict, http: httpx.Client) -> list[Posting]:
    r = http.get(f"https://boards-api.greenhouse.io/v1/boards/{entry['board']}/jobs", params={"content": "true"})
    r.raise_for_status()
    out = []
    for job in r.json().get("jobs", []):
        location = (job.get("location") or {}).get("name", "")
        if is_hk(location):
            out.append(Posting(str(job["id"]), job["title"], job["absolute_url"], location,
                               html_to_text(job.get("content", ""))))
    return out


def lever(entry: dict, http: httpx.Client) -> list[Posting]:
    r = http.get(f"https://api.lever.co/v0/postings/{entry['company']}", params={"mode": "json"})
    r.raise_for_status()
    out = []
    for job in r.json():
        location = (job.get("categories") or {}).get("location", "") or ""
        if is_hk(location):
            lists = "\n".join(f"{item.get('text', '')}\n{html_to_text(item.get('content', ''))}"
                              for item in job.get("lists", []))
            out.append(Posting(job["id"], job["text"], job["hostedUrl"], location,
                               f"{job.get('descriptionPlain', '')}\n{lists}\n{job.get('additionalPlain', '')}"))
    return out


def workday(entry: dict, http: httpx.Client, title_filter=None) -> list[Posting]:
    host, tenant, site = entry["host"], entry["tenant"], entry["site"]
    base = f"https://{host}/wday/cxs/{tenant}/{site}"
    out, offset = [], 0
    while offset < entry.get("max", 200):
        r = http.post(f"{base}/jobs", json={"appliedFacets": {}, "limit": 20, "offset": offset,
                                            "searchText": entry.get("search", "Hong Kong")})
        r.raise_for_status()
        postings = r.json().get("jobPostings", [])
        if not postings:
            break
        for p in postings:
            if not is_hk(p.get("locationsText", "")) or (title_filter and not title_filter(p["title"])):
                continue
            detail = http.get(f"{base}{p['externalPath']}")
            if detail.status_code != 200:
                continue
            info = detail.json().get("jobPostingInfo", {})
            out.append(Posting(info.get("jobReqId") or p["externalPath"], p["title"],
                               info.get("externalUrl") or f"https://{host}/{site}{p['externalPath']}",
                               p.get("locationsText", ""), html_to_text(info.get("jobDescription", ""))))
        offset += 20
    return out


def page(entry: dict, http: httpx.Client) -> list[Posting]:
    """A careers or listing page with no feed. Claude splits it into postings later."""
    r = http.get(entry["url"], follow_redirects=True)
    r.raise_for_status()
    return [Posting(entry["url"], entry.get("name", entry["url"]), entry["url"], "Hong Kong",
                    html_to_text(r.text, base_url=str(r.url)))]


ADAPTERS = {"greenhouse": greenhouse, "lever": lever, "workday": workday, "page": page}


def client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, headers=UA, follow_redirects=True)
