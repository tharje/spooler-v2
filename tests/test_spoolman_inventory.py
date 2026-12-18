"""spoolman.py — tray inventory: index total, snapshot refresh, canonical join.

The join tests fake `get_spool_index` (the module seam); the index test mocks
`urllib` so no test ever touches a real Spoolman.
"""

import asyncio
import json
from unittest.mock import MagicMock, patch

import features
import spoolman
import state


FAKE_INDEX = {
    7: {
        "name": "Elegoo PETG Pro",
        "material": "PETG",
        "vendor": "Elegoo",
        "color_hex": "FF0000",
        "remaining_g": 250.0,
        "total_g": 1000.0,
        "location": None,
        "archived": False,
    },
}


# ── get_spool_index(): the total behind the percentage ───────────────────────

@patch("spoolman.urllib.request.urlopen")
def test_spool_index_carries_initial_weight_as_total_g(mock_urlopen):
    resp = MagicMock()
    resp.__enter__.return_value.read.return_value = json.dumps([{
        "id": 7,
        "remaining_weight": 412.5,
        "initial_weight": 1000.0,
        "filament": {
            "material": "PETG", "name": "Pro", "color_hex": "FF0000",
            "vendor": {"name": "Elegoo"},
        },
    }]).encode()
    mock_urlopen.return_value = resp

    index = spoolman.get_spool_index(force=True)

    assert index[7]["remaining_g"] == 412.5
    assert index[7]["total_g"] == 1000.0


# ── the snapshot + join ──────────────────────────────────────────────────────

def _fake_index(monkeypatch, index=FAKE_INDEX):
    monkeypatch.setattr(spoolman, "fetch_spool_index", lambda: index)


def test_refresh_builds_tray_inventory_with_status_and_percentage(monkeypatch):
    monkeypatch.setattr(state, "tray_map", {"p1": {"0": 7, "3": 99}})
    _fake_index(monkeypatch)

    spoolman.refresh_spool_snapshot()

    trays = state.tray_spools["p1"]
    assert [t["tray_id"] for t in trays] == [0, 3]
    linked, missing = trays
    assert linked["spool_id"] == 7
    assert linked["name"] == "Elegoo PETG Pro"
    assert linked["vendor"] == "Elegoo"
    assert linked["material"] == "PETG"
    assert linked["color_hex"] == "#FF0000"
    assert linked["remaining_g"] == 250.0
    assert linked["total_g"] == 1000.0
    assert linked["remaining_pct"] == 25
    assert linked["archived"] is False
    assert linked["link_status"] == "ok"
    assert linked["stale"] is False
    assert missing["spool_id"] == 99
    assert missing["name"] is None
    assert missing["link_status"] == "missing"


def test_failed_refresh_serves_last_known_with_stale(monkeypatch):
    monkeypatch.setattr(state, "tray_map", {"p1": {"0": 7}})
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            return FAKE_INDEX
        raise RuntimeError("Spoolman is down")

    monkeypatch.setattr(spoolman, "fetch_spool_index", flaky)
    spoolman.refresh_spool_snapshot()
    spoolman.refresh_spool_snapshot()

    tray = state.tray_spools["p1"][0]
    assert tray["remaining_g"] == 250.0      # last known, not blanked
    assert tray["stale"] is True
    assert tray["link_status"] == "ok"


def test_no_snapshot_at_all_marks_the_link_unreachable(monkeypatch):
    monkeypatch.setattr(state, "tray_map", {"p1": {"0": 7}})

    def down():
        raise RuntimeError("Spoolman is down")

    monkeypatch.setattr(spoolman, "fetch_spool_index", down)
    spoolman.refresh_spool_snapshot()

    tray = state.tray_spools["p1"][0]
    assert tray["remaining_g"] is None
    assert tray["link_status"] == "unreachable"


def test_archived_spool_is_published_and_marked(monkeypatch):
    monkeypatch.setattr(state, "tray_map", {"p1": {"0": 7}})
    _fake_index(monkeypatch, {7: dict(FAKE_INDEX[7], archived=True)})

    spoolman.refresh_spool_snapshot()

    tray = state.tray_spools["p1"][0]
    assert tray["archived"] is True
    assert tray["link_status"] == "archived"
    assert tray["remaining_g"] == 250.0


def test_percentage_is_clamped_and_null_without_a_total(monkeypatch):
    monkeypatch.setattr(state, "tray_map", {"p1": {"0": 8, "1": 9}})
    _fake_index(monkeypatch, {
        8: dict(FAKE_INDEX[7], total_g=None, remaining_g=100.0),
        9: dict(FAKE_INDEX[7], total_g=1000.0, remaining_g=1200.0),
    })

    spoolman.refresh_spool_snapshot()

    no_total, overfull = state.tray_spools["p1"]
    assert no_total["remaining_pct"] is None
    assert overfull["remaining_pct"] == 100


def test_spoolman_feature_off_marks_links_disabled_without_fetching(monkeypatch):
    features.set_enabled("spoolman", False)
    monkeypatch.setattr(state, "tray_map", {"p1": {"0": 7}})
    calls = {"n": 0}

    def counted():
        calls["n"] += 1
        return FAKE_INDEX

    monkeypatch.setattr(spoolman, "fetch_spool_index", counted)
    spoolman.refresh_spool_snapshot()

    assert calls["n"] == 0
    tray = state.tray_spools["p1"][0]
    assert tray["tray_id"] == 0
    assert tray["spool_id"] == 7
    assert tray["link_status"] == "disabled"
    assert tray["name"] is None


# ── background refresher lifecycle ──────────────────────────────────────────

def test_refresher_runs_in_the_background_and_stops(monkeypatch):
    import time
    calls = []
    monkeypatch.setattr(spoolman, "refresh_spool_snapshot", lambda: calls.append(1))

    spoolman.start_refresher(interval=0.01)
    spoolman.start_refresher(interval=0.01)        # idempotent: still one thread
    try:
        deadline = time.time() + 2.0
        while not calls and time.time() < deadline:
            time.sleep(0.005)
        assert calls, "the refresher never ran"
        assert spoolman.refresher_running()
    finally:
        spoolman.stop_refresher()
    assert not spoolman.refresher_running()


# ── assembly: the wired channels rebuild the join ───────────────────────────

async def test_tray_map_changed_rebuilds_the_join_through_channels_wire(monkeypatch):
    """The production wiring (channels.wire, called by the server) rebuilds the
    join on the bus event — not a direct call from ws_handler."""
    from notify import channels
    monkeypatch.setattr(state, "tray_map", {"p1": {"0": 7}})
    monkeypatch.setattr(spoolman, "_spool_snapshot", FAKE_INDEX)
    monkeypatch.setattr(spoolman, "_spool_snapshot_at", 1.0)
    monkeypatch.setattr(spoolman, "_spool_snapshot_stale", False)

    channels.wire()
    seen = []
    state.subscribe("tray_inventory_updated", lambda payload: seen.append(payload["printer_id"]))
    await state.publish_now("tray_map_changed", printer_id="p1")

    tray = state.tray_spools["p1"][0]
    assert tray["tray_id"] == 0
    assert tray["spool_id"] == 7
    assert tray["name"] == "Elegoo PETG Pro"
    for _ in range(50):
        if seen:
            break
        await asyncio.sleep(0.01)
    assert seen == ["p1"]        # the rebuilt inventory is announced after the join


def test_a_deduction_refreshes_the_shown_remaining_immediately(monkeypatch):
    """After a booking the card must not keep showing the pre-deduction grams
    until the next 60 s refresh — the ledger sender asks for a refresh."""
    monkeypatch.setattr(state, "tray_map", {"p1": {"0": 7}})
    _fake_index(monkeypatch)
    spoolman.refresh_spool_snapshot()
    assert state.tray_spools["p1"][0]["remaining_g"] == 250.0

    after = {7: {**FAKE_INDEX[7], "remaining_g": 228.3}}
    _fake_index(monkeypatch, after)
    spoolman.refresh_after_deduction()
    assert state.tray_spools["p1"][0]["remaining_g"] == 228.3
    assert state.tray_spools["p1"][0]["remaining_pct"] == 23
