"""Telegram commands: parsing, who is answered, printer matching, the status
text, and what gets sent back — all without touching Telegram."""

import asyncio
import time
from pathlib import Path

import pytest

import config
import features
import state
import telegram_commands as tc


# ── parsing ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("/status", ("status", "")),
    ("/status CC1", ("status", "CC1")),
    ("/status@SpoolerBot  CC 2 ", ("status", "CC 2")),
    ("/PICTURE cc1", ("picture", "cc1")),
    ("status", None),
    ("", None),
    ("/", None),
    ("/@bot", None),
])
def test_parse_command(text, expected):
    assert tc.parse_command(text) == expected


# ── who is answered ──────────────────────────────────────────────────────────

def _msg(chat=42, text="/status", age=0, thread=None):
    m = {"chat": {"id": chat}, "text": text, "date": int(time.time() - age)}
    if thread is not None:
        m["message_thread_id"] = thread
    return m


def test_only_the_configured_chat_is_answered():
    now = time.time()
    assert tc.accepts(_msg(42), "42", "", now)
    assert tc.accepts(_msg(-1001), " -1001 ", "", now)
    assert not tc.accepts(_msg(43), "42", "", now)
    assert not tc.accepts(_msg(42), "", "", now)                     # no chat set: nobody


def test_a_topic_limits_it_to_that_topic():
    now = time.time()
    assert tc.accepts(_msg(42, thread=7), "42", "7", now)
    assert not tc.accepts(_msg(42, thread=8), "42", "7", now)
    assert not tc.accepts(_msg(42), "42", "7", now)
    assert tc.accepts(_msg(42, thread=8), "42", "", now)             # no topic set: any topic


def test_old_commands_are_not_answered():
    now = time.time()
    assert tc.accepts(_msg(age=60), "42", "", now)
    assert not tc.accepts(_msg(age=tc.MAX_AGE_S + 5), "42", "", now)


# ── printer matching ─────────────────────────────────────────────────────────

_PRINTERS = [{"id": "a", "name": "CC1"}, {"id": "b", "name": "CC2"}, {"id": "c", "name": "Prusa"}]


@pytest.mark.parametrize("arg,ids", [
    ("", ["a", "b", "c"]),
    ("cc1", ["a"]),
    ("CC", ["a", "b"]),
    ("pru", ["c"]),
    ("x", []),
])
def test_match_printers(arg, ids):
    assert [p["id"] for p in tc.match_printers(arg, _PRINTERS)] == ids


def test_an_exact_name_wins_over_a_prefix():
    printers = [{"id": "a", "name": "CC"}, {"id": "b", "name": "CC2"}]
    assert [p["id"] for p in tc.match_printers("cc", printers)] == ["a"]


# ── status text ──────────────────────────────────────────────────────────────

def _printing(**over):
    d = {"id": "a", "name": "CC1", "state": "printing", "phase": "printing",
         "status": {"PrintInfo": {"Filename": "benchy.gcode"}},
         "progress": 42, "layer": 84, "total_layer": 200, "time_remaining": 5400,
         "nozzle_temp": 219.6, "nozzle_target": 220, "bed_temp": 60.2, "bed_target": 60,
         "chamber_temp": 0, "chamber_target": 0}
    return {**d, **over}


def test_status_while_printing():
    now = time.mktime((2026, 12, 2, 10, 0, 0, 0, 0, -1))
    text = tc.format_status(_printing(), now=now)
    assert text.splitlines()[0] == "CC1: Printing"
    assert "File: benchy.gcode" in text
    assert "Progress: 42 %" in text
    assert "Layer: 84 of 200" in text
    assert "Time left: 1 h 30 min (done about 11:30)" in text
    assert "Nozzle 220/220 °C, Bed 60/60 °C" in text
    assert "Chamber" not in text                                        # no chamber reading


def test_status_idle_and_offline():
    idle = tc.format_status(_printing(state="idle", nozzle_target=0, bed_target=0, chamber_temp=25.4))
    assert idle.splitlines()[0] == "CC1: Idle"
    assert "File" not in idle and "Progress" not in idle
    assert "Nozzle 220 °C, Bed 60 °C, Chamber 25 °C" in idle
    assert tc.format_status(_printing(state="offline")) == "CC1: Offline"


def test_status_after_a_finished_print_names_the_file():
    text = tc.format_status(_printing(state="complete"))
    assert "CC1: Finished" in text and "File: benchy.gcode" in text and "Progress" not in text


# ── answering ────────────────────────────────────────────────────────────────

class _Printer:
    def __init__(self, pid, name, st="idle", jpeg=b"JPEG"):
        self.id, self.name, self._state, self._jpeg = pid, name, st, jpeg
        self.pictures = 0

    def to_dict(self):
        return _printing(id=self.id, name=self.name, state=self._state)

    async def _camera_picture(self, max_age_s=20.0, force=False):
        self.pictures += 1
        return self._jpeg


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(tc, "_send_text", lambda chat, thread, text: out.append(("text", chat, thread, text)))
    monkeypatch.setattr(tc, "_send_photo", lambda chat, thread, jpeg, cap: out.append(("photo", chat, thread, cap)))
    return out


@pytest.fixture
def printers(monkeypatch):
    prs = {"a": _Printer("a", "CC1", "printing"), "b": _Printer("b", "CC2", "offline", jpeg=None)}
    monkeypatch.setattr(state, "printers", prs)
    return prs


def _run(msg):
    asyncio.run(tc.handle(msg))


def test_status_sends_every_printer_with_a_picture_where_there_is_one(sent, printers):
    _run(_msg(text="/status", thread=7))
    assert [s[0] for s in sent] == ["photo", "text"]
    assert sent[0][1] == "42" and sent[0][2] == 7                         # back to the same chat and topic
    assert sent[0][3].startswith("CC1: Printing")
    assert sent[1][3] == "CC2: Offline"
    assert printers["b"].pictures == 0                                    # an offline printer isn't asked


def test_status_for_one_printer(sent, printers):
    _run(_msg(text="/status cc2"))
    assert sent == [("text", "42", None, "CC2: Offline")]


def test_no_picture_when_the_camera_feature_is_off(sent, printers):
    features.set_enabled("camera", False)
    _run(_msg(text="/status cc1"))
    assert sent[0][0] == "text" and printers["a"].pictures == 0


def test_picture_needs_a_name_when_there_are_several(sent, printers):
    _run(_msg(text="/picture"))
    assert "Which printer?" in sent[0][3] and printers["a"].pictures == 0
    sent.clear()
    _run(_msg(text="/picture cc1"))
    assert sent == [("photo", "42", None, "CC1")]
    sent.clear()
    _run(_msg(text="/picture cc2"))
    assert sent[0][0] == "text" and "offline" in sent[0][3]


def test_unknown_printer_and_command_and_help(sent, printers):
    _run(_msg(text="/status nope"))
    assert 'No printer called "nope"' in sent[-1][3] and "CC1, CC2" in sent[-1][3]
    _run(_msg(text="/pause cc1"))
    assert sent[-1][3].startswith("Unknown command /pause.")
    _run(_msg(text="/help"))
    assert sent[-1][3] == tc.HELP_TEXT
    _run(_msg(text="hello"))                                              # not a command: no answer
    assert len(sent) == 3


def test_nothing_in_the_commands_can_reach_printer_control():
    # Read only: the module must not import the control paths.
    source = Path(tc.__file__).read_text()
    for name in ("import control", "printer_actions", "send_command", "ws_handler"):
        assert name not in source


# ── the poll loop ────────────────────────────────────────────────────────────

def test_off_by_default_and_needs_the_bot_settings():
    assert features.FEATURES["telegram_commands"].default is False
    assert not tc._ready()
    config.set("telegram.token", "123:abc")
    config.set("telegram.chat_id", "42")
    assert not tc._ready()                                                # still off
    features.set_enabled("telegram_commands", True)
    assert tc._ready()


class _Stop(Exception):
    pass


def test_loop_answers_only_the_configured_chat_and_moves_the_offset(monkeypatch, sent, printers):
    config.set("telegram.token", "123:abc")
    config.set("telegram.chat_id", "42")
    features.set_enabled("telegram_commands", True)
    offsets, batches = [], [[
        {"update_id": 10, "message": _msg(chat=99, text="/status")},      # a stranger
        {"update_id": 11, "message": _msg(text="/status cc2")},
        {"update_id": 12, "edited_message": {}},
    ]]

    def fake_updates(offset):
        offsets.append(offset)
        if batches:
            return batches.pop(0)
        raise _Stop                                                       # end the test loop
    monkeypatch.setattr(tc, "_get_updates", fake_updates)
    monkeypatch.setattr(tc, "_set_commands", lambda: None)
    with pytest.raises(_Stop):
        asyncio.run(tc.poll_loop())
    assert offsets == [None, 13]
    assert sent == [("text", "42", None, "CC2: Offline")]


def test_api_errors_never_contain_the_token(monkeypatch):
    config.set("telegram.token", "123:secret")

    def boom(req, timeout=0):
        raise OSError(f"cannot open {req.full_url}")
    monkeypatch.setattr(tc.urllib.request, "urlopen", boom)
    with pytest.raises(tc.TelegramError) as e:
        tc._api("getMe")
    assert "secret" not in str(e.value)
