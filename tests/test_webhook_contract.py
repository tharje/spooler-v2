"""The webhook payload is a public contract (guide/docs/api.md, "Webhook payload").
Fields may be added within a schema_version, never removed, renamed or retyped."""

import asyncio
import json
import re
import uuid
from datetime import datetime, UTC

import pytest

from notify import channels
import config
from notify import notifiers
from notify import push
import state
from notify import Notification, reset_spam_guard


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(notifiers, "_request", lambda url, data=None, headers=None, method=None:
                        calls.append(json.loads(data)) or b"{}")
    config.set("webhook.url", "https://example.org/hook")
    return calls


# field -> type, for a notification without details
CONTRACT_V1 = {
    "schema_version": int, "id": str, "timestamp": str,
    "event": str, "printer_id": str, "printer": str,
    "title": str, "body": str, "priority": str, "time": str, "has_image": bool,
    "plugin_id": str,
}


def test_payload_has_every_v1_field_with_its_type(sent):
    notifiers.send("webhook", Notification("print_paused", "p1", "T", "B", printer_name="Bench"))
    body = sent[0]
    for key, typ in CONTRACT_V1.items():
        assert key in body, f"missing {key}"
        assert isinstance(body[key], typ), f"{key} should be {typ.__name__}"
    assert body["schema_version"] == 1
    assert "details" not in body


def test_details_only_when_there_are_some(sent):
    notifiers.send("webhook", Notification("print_error", "p1", "T", extra={"code": 704}))
    assert sent[0]["details"] == {"code": 704}


def test_id_is_a_uuid_and_unique_per_event(sent):
    a, b = Notification("x", "p", "T"), Notification("x", "p", "T")
    assert a.id != b.id
    assert str(uuid.UUID(a.id)) == a.id


def test_same_event_keeps_its_id_across_sends(sent):
    n = Notification("x", "p", "T")
    notifiers.send("webhook", n)
    notifiers.send("webhook", n)
    assert sent[0]["id"] == sent[1]["id"] == n.id


def test_timestamp_is_utc_iso8601():
    n = Notification("x", "p", "T")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", n.timestamp)
    parsed = datetime.strptime(n.timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert abs((datetime.now(UTC) - parsed).total_seconds()) < 5


def test_old_fields_still_there(sent):
    # additive change: what 2.2.x/2.3.0-beta receivers already read is unchanged
    notifiers.send("webhook", Notification("x", "p", "T", "B"))
    assert {"event", "printer_id", "printer", "title", "body", "priority", "time", "has_image"} <= set(sent[0])


# ── event → details mapping: reason events keep their v1 keys ────────────────
# The bus carries the full reason dict as one fact; the notification channel
# must still expose the legacy flat keys at the top level of `details`
# (schema_version 1: added, never removed), with the reason alongside.

REASON = {"kind": "error", "initiated_by": "printer", "category": "thermal",
          "code": 103, "message": "Hotend isn't heating", "action": "Check it.",
          "raw": {}, "since": "2026-11-29T10:00:00"}
# A standalone fault (base.py: like a reason minus "kind"/"initiated_by",
# which don't exist without a print to attribute) — code is the string form.
FAULT = {"category": "leveling", "code": "704", "message": "Bed leveling failed",
         "action": "", "since": "2026-11-29T10:00:00"}


@pytest.fixture(autouse=True)
def wired():
    state.reset_subscriptions()
    channels.wire()
    yield
    state.reset_subscriptions()
    reset_spam_guard()


@pytest.mark.parametrize("event,reason,legacy", [
    ("print_error", REASON, {"category": "thermal", "code": 103, "initiated_by": "printer"}),
    ("printer_fault", FAULT, {"category": "leveling", "code": "704"}),
])
async def test_reason_event_details_keep_the_v1_keys(sent, event, reason, legacy):
    push.save_notif_settings({"error": {"enabled": True}})
    state.publish(event, printer_id="p1", printer={"id": "p1", "name": "Bench"},
                  data={"reason": reason, "priority": "high"})

    async def _arrived():
        while not sent:
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_arrived(), 2.0)
    assert sent[0]["details"] == {**legacy, "reason": reason}
