"""Outbound channels: the local simulator, and the WhatsApp Cloud API."""

from __future__ import annotations

import itertools
import logging
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import httpx

from .config import settings

log = logging.getLogger("instern.whatsapp")
Button = tuple[str, str]  # (id sent back to us, title shown, max 20 chars)
INTERACTIVE_BODY_LIMIT = 1024


class Channel(Protocol):
    def send_text(self, wa_id: str, text: str, buttons: list[Button] | None = None) -> str: ...
    def send_template(self, wa_id: str, name: str, params: list[str], buttons: list[Button] | None = None) -> str:
        """Button titles are fixed in the approved template; only the ids (payloads) go per send."""
        ...
    def download_media(self, media_id: str) -> tuple[bytes, str]: ...


@dataclass
class Sent:
    id: str
    wa_id: str
    kind: str  # text | template
    text: str
    buttons: list[Button] = field(default_factory=list)
    template: str | None = None


class SimulatorChannel:
    """Keeps every outbound message in memory and optionally prints it."""

    def __init__(self, echo: bool = True):
        self.echo = echo
        self.outbox: list[Sent] = []
        self._ids = itertools.count(1)
        self._media: dict[str, tuple[bytes, str]] = {}

    def _record(self, sent: Sent) -> str:
        self.outbox.append(sent)
        if self.echo:
            label = f"[template {sent.template}]" if sent.kind == "template" else "[message]"
            print(f"\n── instern → {sent.wa_id} {label} ({sent.id})\n{sent.text}")
            if sent.buttons:
                print("   " + "  ".join(f"[{title}]" for _, title in sent.buttons))
        return sent.id

    def send_text(self, wa_id, text, buttons=None):
        return self._record(Sent(f"sim-{next(self._ids)}", wa_id, "text", text, list(buttons or [])))

    def send_template(self, wa_id, name, params, buttons=None):
        text = " | ".join(params)
        return self._record(Sent(f"sim-{next(self._ids)}", wa_id, "template", text, list(buttons or []),
                                 template=name))

    def add_media(self, path: str) -> str:
        data = Path(path).read_bytes()
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        media_id = f"media-{len(self._media) + 1}"
        self._media[media_id] = (data, mime)
        return media_id

    def download_media(self, media_id):
        return self._media[media_id]


class WhatsAppError(RuntimeError):
    """A Graph API error, with Meta's code so callers can tell token, window and template problems apart."""

    def __init__(self, status: int, code: int | None, message: str, details: str = "", trace: str = ""):
        self.status, self.code, self.details, self.trace = status, code, details, trace
        super().__init__(f"WhatsApp API error {code} (HTTP {status}): {message}" + (f" — {details}" if details else ""))


# Codes worth recognising (from Meta's error reference)
HINTS = {
    190: "access token expired or invalid: generate a new one, or use a System User token",
    131047: "outside the 24-hour window: send a template instead",
    131030: "recipient is not on the test number's allowed list",
    132001: "template name or language doesn't match an approved template",
    132000: "wrong number of template parameters",
    131049: "Meta held back a marketing message to keep engagement healthy; wait 24h",
    368: "account restricted by Meta",
}


def raise_for_graph(response: httpx.Response) -> None:
    if response.is_success:
        return
    try:
        err = response.json().get("error", {})
    except ValueError:
        err = {}
    code = err.get("code")
    details = (err.get("error_data") or {}).get("details", "") or HINTS.get(code, "")
    error = WhatsAppError(response.status_code, code, err.get("message", response.text[:200]), details,
                          err.get("fbtrace_id", ""))
    log.error("%s (fbtrace_id %s)", error, error.trace)
    raise error


class WhatsAppCloudChannel:
    """Meta's WhatsApp Cloud API."""

    def __init__(self, http: httpx.Client | None = None):
        if not (settings.wa_token and settings.wa_phone_number_id):
            raise RuntimeError("Set WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID in .env")
        self.base = f"https://graph.facebook.com/{settings.wa_graph_version}"
        self.http = http or httpx.Client(timeout=30)
        self.http.headers["Authorization"] = f"Bearer {settings.wa_token}"

    def _post(self, payload: dict) -> str:
        payload = {"messaging_product": "whatsapp", **payload}
        r = self.http.post(f"{self.base}/{settings.wa_phone_number_id}/messages", json=payload)
        raise_for_graph(r)
        message_id = r.json()["messages"][0]["id"]
        log.info("sent %s to %s: %s", payload.get("type"), payload.get("to"), message_id)
        return message_id

    def phone_number_info(self) -> dict:
        """Read-only check that the token and phone number ID work."""
        r = self.http.get(f"{self.base}/{settings.wa_phone_number_id}",
                          params={"fields": "display_phone_number,verified_name,quality_rating,code_verification_status"})
        raise_for_graph(r)
        return r.json()

    def send_text(self, wa_id, text, buttons=None):
        if buttons and len(text) <= INTERACTIVE_BODY_LIMIT:
            return self._post({"to": wa_id, "type": "interactive", "interactive": {
                "type": "button", "body": {"text": text},
                "action": {"buttons": [
                    {"type": "reply", "reply": {"id": bid, "title": title[:20]}} for bid, title in buttons[:3]]},
            }})
        return self._post({"to": wa_id, "type": "text", "text": {"body": text, "preview_url": False}})

    def send_template(self, wa_id, name, params, buttons=None, lang: str | None = None):
        components = [{"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}]
        for i, (payload, _title) in enumerate(buttons or []):
            components.append({"type": "button", "sub_type": "quick_reply", "index": str(i),
                               "parameters": [{"type": "payload", "payload": payload}]})
        return self._post({"to": wa_id, "type": "template", "template": {
            "name": name, "language": {"code": lang or settings.wa_template_lang}, "components": components}})

    def download_media(self, media_id):
        meta = self.http.get(f"{self.base}/{media_id}")
        raise_for_graph(meta)
        info = meta.json()
        file = self.http.get(info["url"])  # the URL expires within minutes: fetch at once
        raise_for_graph(file)
        return file.content, info.get("mime_type", "application/octet-stream")
