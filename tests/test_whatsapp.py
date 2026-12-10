from dataclasses import replace
from datetime import datetime

import httpx
import pytest

from instern import messaging, render
from instern.config import HKT


@pytest.fixture
def channel(monkeypatch):
    test_settings = replace(messaging.settings, wa_token="test-token", wa_phone_number_id="100000000000001",
                            wa_graph_version="v25.0")
    monkeypatch.setattr(messaging, "settings", test_settings)

    def build(handler):
        return messaging.WhatsAppCloudChannel(http=httpx.Client(transport=httpx.MockTransport(handler)))
    return build


def test_template_request_matches_metas_working_shape(channel):
    seen = {}

    def handler(request):
        seen["url"], seen["auth"], seen["body"] = str(request.url), request.headers["Authorization"], request.read()
        return httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})

    ch = channel(handler)
    assert ch.send_template("85290000001", "jaspers_market_order_confirmation_v1",
                            ["John Doe", "123456", "Nov 25, 2026"], lang="en_US") == "wamid.1"
    assert seen["url"] == "https://graph.facebook.com/v25.0/100000000000001/messages"
    assert seen["auth"] == "Bearer test-token"
    body = httpx.Response(200, content=seen["body"]).json()
    assert body["template"]["language"] == {"code": "en_US"}
    assert [p["text"] for p in body["template"]["components"][0]["parameters"]] == ["John Doe", "123456", "Nov 25, 2026"]


def test_graph_errors_carry_code_and_hint(channel):
    def handler(request):
        return httpx.Response(400, json={"error": {"message": "Re-engagement message", "code": 131047,
                                                   "fbtrace_id": "abc"}})

    with pytest.raises(messaging.WhatsAppError) as err:
        channel(handler).send_text("85290000001", "hi")
    assert err.value.code == 131047 and "24-hour window" in str(err.value)


def test_alert_params_for_one_role():
    job = {"title": "Summer Analyst", "company_name": "Citi", "one_liner": "global bank", "staff": None,
           "deadline_kind": "date", "deadline_date": "2026-11-30"}
    params = render.alert_params(job, "http://l/x", datetime(2026, 11, 25, 9, tzinfo=HKT))
    assert params == ["Summer Analyst", "Citi · global bank", "Closes in 5 days (Mon 30 Nov)", "http://l/x"]
