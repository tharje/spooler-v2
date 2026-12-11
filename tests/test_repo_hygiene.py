"""Nothing that a tool generates belongs in the repository."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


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
