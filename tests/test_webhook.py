from instern.app import parse_messages


def payload(*messages):
    return {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": "85290000001", "profile": {"name": "Alex"}}],
        "messages": list(messages)}}]}]}


def test_parses_text_document_buttons_and_reply_context():
    msgs = parse_messages(payload(
        {"from": "85290000001", "type": "text", "text": {"body": "save 2"}, "context": {"id": "wamid.X"}},
        {"from": "85290000001", "type": "document", "document": {"id": "m1", "mime_type": "application/pdf"}},
        {"from": "85290000001", "type": "interactive",
         "interactive": {"type": "button_reply", "button_reply": {"id": "save:3:1", "title": "Save 1"}}},
        {"from": "85290000001", "type": "button", "button": {"payload": "more:3", "text": "More"}},
        {"from": "85290000001", "type": "sticker", "sticker": {"id": "s"}},
    ))
    assert [(m.kind, m.text, m.button_id, m.media_id) for m in msgs] == [
        ("text", "save 2", None, None),
        ("document", "", None, "m1"),
        ("button", "", "save:3:1", None),
        ("button", "", "more:3", None),
    ]
    assert msgs[0].context_id == "wamid.X" and msgs[0].name == "Alex"
