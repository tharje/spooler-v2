"""Cross-process safety for the file-backed ledger, active print and instance (#397)."""

import os
import subprocess
import sys
import time
from pathlib import Path

import ledger
import persistence
import printaccount

ROOT = Path(__file__).resolve().parent.parent
NOW = 1_760_000_000


def _wait_for(path: Path, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {path.name}")


def _spawn(code: str, tmp_path: Path, *args: str) -> subprocess.Popen:
    env = {**os.environ, "DATA_DIR": str(tmp_path), "PYTHONPATH": str(ROOT)}
    return subprocess.Popen([sys.executable, "-c", code, *args], cwd=ROOT, env=env)


def test_ledger_add_waits_for_another_process_lock(tmp_path):
    started, result = tmp_path / "started", tmp_path / "result"
    with persistence.file_lock(ledger._file()):
        child = _spawn(
            "import pathlib, sys, ledger\n"
            "pathlib.Path(sys.argv[1]).write_text('1')\n"
            "ok = ledger.add('h2', 'p1', 12, 1.0, 330.0)\n"
            "pathlib.Path(sys.argv[2]).write_text(str(ok))\n",
            tmp_path, str(started), str(result))
        try:
            _wait_for(started)
            time.sleep(0.25)
            assert not result.exists()          # blocked by the file lock
        finally:
            pass
    try:
        assert child.wait(timeout=5) == 0
        assert result.read_text() == "True"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_ledger_claim_is_cross_process_atomic(tmp_path):
    ledger.add("h1", "p1", 12, 41.3, 13629.0, now=NOW)
    started, result = tmp_path / "started", tmp_path / "result"
    with persistence.file_lock(ledger._file()):
        child = _spawn(
            "import pathlib, sys, ledger\n"
            "pathlib.Path(sys.argv[1]).write_text('1')\n"
            "claimed = ledger.mark_sending('h1:12')\n"
            "pathlib.Path(sys.argv[2]).write_text('yes' if claimed else 'no')\n",
            tmp_path, str(started), str(result))
        try:
            _wait_for(started)
            time.sleep(0.25)
            assert not result.exists()
        finally:
            pass
    try:
        assert child.wait(timeout=5) == 0
        assert result.read_text() == "yes"      # nobody else claimed it
        assert ledger.get("h1:12")["status"] == "sending"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_active_print_save_waits_for_another_process_lock(tmp_path):
    started, result = tmp_path / "started", tmp_path / "result"
    with persistence.file_lock(printaccount._file()):
        child = _spawn(
            "import pathlib, sys, printaccount\n"
            "from printaccount import PrintAccounting\n"
            "pathlib.Path(sys.argv[1]).write_text('1')\n"
            "a = PrintAccounting(filename='x.gcode')\n"
            "printaccount.save_active('p1', a)\n"
            "pathlib.Path(sys.argv[2]).write_text(a.print_id)\n",
            tmp_path, str(started), str(result))
        try:
            _wait_for(started)
            time.sleep(0.25)
            assert not result.exists()
        finally:
            pass
    try:
        assert child.wait(timeout=5) == 0
        assert printaccount.load_active("p1").print_id == result.read_text()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_only_one_process_can_hold_the_instance_lock(tmp_path):
    locked, release = tmp_path / "locked", tmp_path / "release"
    child = _spawn(
        "import pathlib, sys, time, persistence\n"
        "persistence.acquire_instance_lock()\n"
        "pathlib.Path(sys.argv[1]).write_text('1')\n"
        "while not pathlib.Path(sys.argv[2]).exists():\n"
        "    time.sleep(0.02)\n",
        tmp_path, str(locked), str(release))
    try:
        _wait_for(locked)
        assert persistence.try_acquire_instance_lock() is False
        release.write_text("1")
        assert child.wait(timeout=5) == 0
        assert persistence.try_acquire_instance_lock() is True
    finally:
        persistence.release_instance_lock()
        if child.poll() is None:
            child.kill()
            child.wait()


def test_appending_the_same_history_id_is_a_noop():
    persistence.append_history({"id": "same", "filename": "a.gcode", "filament_mm": 10.0})
    persistence.append_history({"id": "same", "filename": "a.gcode", "filament_mm": 10.0})
    assert len(persistence.load_history()) == 1


def test_history_append_waits_for_another_process_lock(tmp_path):
    started, result = tmp_path / "started", tmp_path / "result"
    with persistence.file_lock(persistence.HISTORY_FILE):
        child = _spawn(
            "import pathlib, sys, persistence\n"
            "pathlib.Path(sys.argv[1]).write_text('1')\n"
            "persistence.append_history({'id': 'cross', 'filename': 'x.gcode'})\n"
            "pathlib.Path(sys.argv[2]).write_text('done')\n",
            tmp_path, str(started), str(result))
        try:
            _wait_for(started)
            time.sleep(0.25)
            assert not result.exists()
        finally:
            pass
    try:
        assert child.wait(timeout=5) == 0
        assert result.read_text() == "done"
        assert persistence.get_history_entry("cross")["filename"] == "x.gcode"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_acquire_instance_lock_waits_for_the_existing_owner(tmp_path):
    locked, release = tmp_path / "locked", tmp_path / "release"
    child = _spawn(
        "import pathlib, sys, time, persistence\n"
        "persistence.acquire_instance_lock()\n"
        "pathlib.Path(sys.argv[1]).write_text('1')\n"
        "while not pathlib.Path(sys.argv[2]).exists():\n"
        "    time.sleep(0.02)\n",
        tmp_path, str(locked), str(release))
    try:
        _wait_for(locked)
        waited = []

        def owner_steps_down():
            waited.append(True)
            release.write_text("1")

        persistence.acquire_instance_lock(on_wait=owner_steps_down)
        assert waited == [True]
        assert child.wait(timeout=5) == 0
    finally:
        persistence.release_instance_lock()
        if child.poll() is None:
            child.kill()
            child.wait()
