"""Web server: the WhatsApp webhook, tracked short links, and the review page.

Run: uvicorn instern.app:app --port 8000
"""

from __future__ import annotations

import hashlib
import hmac
import html
import os
from datetime import datetime, timezone

from fastapi import BackgroundTasks, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from .bot import Bot, Inbound
from .config import settings
from .db import connect, loads, log_event, utcnow
from .llm import ClaudeLLM, FakeLLM
from .messaging import SimulatorChannel, WhatsAppCloudChannel
from .outbox import deliver, digest_jobs


def build_llm():
    return FakeLLM() if os.getenv("INSTERN_FAKE_LLM") == "1" else ClaudeLLM(settings.model)


def build_channel():
    if settings.wa_token and settings.wa_phone_number_id:
        return WhatsAppCloudChannel()
    return SimulatorChannel(echo=True)


app = FastAPI(title="instern")
conn = connect(settings.db_path)
_bot: Bot | None = None


def bot() -> Bot:
    global _bot
    if _bot is None:
        _bot = Bot(conn, build_channel(), build_llm())
    return _bot


# --- WhatsApp webhook ---------------------------------------------------------------

@app.get("/webhook")
def verify(request: Request):
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == settings.wa_verify_token:
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403)


def parse_messages(payload: dict) -> list[Inbound]:
    out = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c["wa_id"]: c.get("profile", {}).get("name") for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                msg = Inbound(wa_id=m["from"], name=names.get(m["from"]),
                              context_id=(m.get("context") or {}).get("id"))
                kind = m.get("type")
                if kind == "text":
                    msg.text = m["text"]["body"]
                elif kind in ("document", "image"):
                    msg.kind, msg.media_id, msg.mime = kind, m[kind]["id"], m[kind].get("mime_type")
                elif kind == "interactive":
                    reply = m["interactive"].get("button_reply") or m["interactive"].get("list_reply") or {}
                    msg.kind, msg.button_id = "button", reply.get("id")
                elif kind == "button":  # quick-reply tap on a template
                    msg.kind, msg.button_id = "button", m["button"].get("payload")
                else:
                    continue
                out.append(msg)
    return out


@app.post("/webhook")
async def receive(request: Request, tasks: BackgroundTasks):
    raw = await request.body()
    if settings.wa_app_secret:
        expected = "sha256=" + hmac.new(settings.wa_app_secret.encode(), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, request.headers.get("X-Hub-Signature-256", "")):
            raise HTTPException(401)
    for msg in parse_messages(await request.json()):
        tasks.add_task(bot().handle, msg)  # reply 200 at once; Meta retries slow webhooks
    return {"ok": True}


# --- Tracked links ------------------------------------------------------------------

@app.get("/j/{code}")
def follow(code: str):
    send = conn.execute("SELECT s.*, j.url FROM sends s JOIN jobs j ON j.id = s.job_id WHERE s.code = ?",
                        (code,)).fetchone()
    if not send:
        raise HTTPException(404)
    if not send["clicked_at"]:
        conn.execute("UPDATE sends SET clicked_at = ? WHERE id = ?", (utcnow(), send["id"]))
        conn.commit()
    log_event(conn, send["user_id"], "click", {"job_id": send["job_id"]})
    return RedirectResponse(send["url"], status_code=302)


# --- Review page --------------------------------------------------------------------

def _check(token: str) -> None:
    if not settings.admin_token or not hmac.compare_digest(token, settings.admin_token):
        raise HTTPException(403, "Set INSTERN_ADMIN_TOKEN and pass ?token=")


@app.get("/admin", response_class=HTMLResponse)
def admin(token: str = ""):
    _check(token)
    rows = []
    for d in conn.execute("SELECT d.*, u.wa_id, u.name FROM digests d JOIN users u ON u.id = d.user_id "
                          "WHERE d.status = 'pending_review' ORDER BY d.id").fetchall():
        items = "".join(
            f"<li>{html.escape(j['title'])} · {html.escape(j.get('company_name') or '')} · "
            f"fit {s['fit']:.2f} · total {s['total']:.2f} · {html.escape(j['deadline_kind'])} "
            f"{html.escape(j.get('deadline_date') or '')} · <a href='{html.escape(j['url'])}'>posting</a></li>"
            for (j, _), s in zip(digest_jobs(conn, d["id"]),
                                 conn.execute("SELECT * FROM sends WHERE digest_id = ? ORDER BY position", (d["id"],))))
        rows.append(
            f"<section><h3>Digest {d['id']} for {html.escape(d['name'] or d['wa_id'])}</h3><ol>{items}</ol>"
            f"<form method='post' action='/admin/digests/{d['id']}?token={html.escape(token)}'>"
            f"<button name='action' value='approve'>Approve and send</button> "
            f"<button name='action' value='skip'>Skip</button></form></section>")
    runs = conn.execute("SELECT * FROM runs WHERE kind = 'ingest' ORDER BY id DESC LIMIT 5").fetchall()
    run_list = "".join(f"<li>{html.escape(r['started_at'])}: added {loads(r['summary'], {}).get('added', 0)}, "
                       f"errors {len(loads(r['summary'], {}).get('errors', []))}</li>" for r in runs)
    review = conn.execute("SELECT name, one_liner, staff_range FROM companies WHERE needs_review = 1").fetchall()
    company_list = "".join(f"<li>{html.escape(c['name'])}: {html.escape(c['one_liner'] or '(no description)')}</li>"
                           for c in review)
    return (f"<html><body style='font-family:sans-serif;max-width:900px;margin:auto'>"
            f"<h1>instern review</h1><h2>Digests waiting ({len(rows)})</h2>{''.join(rows) or '<p>None.</p>'}"
            f"<h2>Recent job searches</h2><ul>{run_list}</ul>"
            f"<h2>Companies to check ({len(review)})</h2><ul>{company_list}</ul></body></html>")


@app.post("/admin/digests/{digest_id}")
def review_digest(digest_id: int, token: str = "", action: str = Form(...)):
    _check(token)
    if action == "approve":
        conn.execute("UPDATE digests SET status = 'approved' WHERE id = ? AND status = 'pending_review'", (digest_id,))
        conn.commit()
        deliver(conn, bot().channel, digest_id, datetime.now(timezone.utc))
    else:
        conn.execute("UPDATE digests SET status = 'skipped' WHERE id = ?", (digest_id,))
        conn.execute("DELETE FROM sends WHERE digest_id = ?", (digest_id,))
        conn.commit()
    return RedirectResponse(f"/admin?token={token}", status_code=303)
