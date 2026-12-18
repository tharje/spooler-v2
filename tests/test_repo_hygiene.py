"""Nothing that a tool generates belongs in the repository."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent

# Backend modules still at the repository root. New backend modules go into a
# package (printers/, power/, ...); #231 moves the remaining groups out one at a
# time and shrinks this list. server.py stays as the entry point.
ROOT_MODULES = {
    "api_tokens.py",
    "auth.py",
    "backup.py",
    "buttons.py",
    "camera_hub.py",
    "canvas_autolink.py",
    "capabilities.py",
    "channels.py",
    "config.py",
    "control.py",
    "dataset.py",
    "diagnostics.py",
    "discovery.py",
    "eta.py",
    "export.py",
    "features.py",
    "firmware.py",
    "forensics.py",
    "gcode.py",
    "http_admin.py",
    "http_common.py",
    "http_external.py",
    "http_forensics.py",
    "http_handler.py",
    "http_moonraker.py",
    "http_proxy.py",
    "http_requests.py",
    "idle_guard.py",
    "job_queue.py",
    "ledger.py",
    "ledger_store.py",
    "logs.py",
    "me.py",
    "moonraker_host.py",
    "mqtt_bridge.py",
    "notifiers.py",
    "notify.py",
    "persistence.py",
    "planned.py",
    "print_requests.py",
    "printaccount.py",
    "printer_actions.py",
    "prints.py",
    "project.py",
    "push.py",
    "records.py",
    "server.py",
    "service.py",
    "slicer_upload.py",
    "snapshot.py",
    "spaghetti.py",
    "spool_watch.py",
    "spoolman.py",
    "state.py",
    "stats.py",
    "store.py",
    "telegram_commands.py",
    "tray_links.py",
    "update_check.py",
    "uploads.py",
    "user_channels.py",
    "users.py",
    "visibility.py",
    "warmup.py",
    "ws_handler.py",
}


def test_no_node_modules_are_tracked():
    if not shutil.which("git") or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
    assert [f for f in tracked if "node_modules/" in f] == []


def test_the_web_sources_do_not_point_at_the_removed_interface():
    """public/ and its app-*.js files were removed in #223; a comment that names them sends the reader to nothing."""
    import re
    stale = re.compile(r"public/|\bapp-[a-z]+\.js\b")
    found = []
    for path in sorted((ROOT / "web" / "src").rglob("*")):
        if path.suffix in (".ts", ".svelte", ".js", ".css") and stale.search(path.read_text()):
            found.append(str(path.relative_to(ROOT)))
    assert found == []


def test_the_web_sources_have_no_links_or_labels_for_the_removed_interface():
    """The previous interface is gone: a link to its '/#settings' page lands on Printers, and a
    'current page' label or an 'old' flag on a menu item describes something that no longer exists."""
    import re
    stale = re.compile(r"/#settings|current Spooler|current page|\bold: (?:true|false)|n\.old\b|oldPage")
    found = []
    for path in sorted((ROOT / "web" / "src").rglob("*")):
        if path.suffix in (".ts", ".svelte", ".js", ".css") and stale.search(path.read_text()):
            found.append(str(path.relative_to(ROOT)))
    assert found == []


def test_no_script_or_guide_promises_the_previous_pages():
    """With no build, Spooler's page at / says how to build the web pages; there is no previous interface to fall back on."""
    for name in ("CONTRIBUTING.md", "README.md", "scripts/install-web.sh", "scripts/mock_spooler.py", "setup.sh"):
        assert "previous pages" not in (ROOT / name).read_text(), name


def test_backend_modules_live_in_packages_not_the_root():
    """A new top-level module joins a package instead of widening the root (#231)."""
    actual = {path.name for path in ROOT.glob("*.py")}
    added = sorted(actual - ROOT_MODULES)
    stale = sorted(ROOT_MODULES - actual)
    assert added == [] and stale == [], (
        f"new root modules belong in a package: {added}; "
        f"update the list for moved or removed modules: {stale}")
