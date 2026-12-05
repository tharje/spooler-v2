"""The frontend is a handful of plain scripts sharing one global scope (no build
step). These checks keep the split honest: every file is loaded, in a fixed
order, and each parses."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

PUBLIC = Path(__file__).resolve().parent.parent / "public"


def _loaded_scripts():
    html = (PUBLIC / "index.html").read_text()
    return re.findall(r'<script src="(app-[\w-]+\.js)\?v=\d+"></script>', html)


def test_every_app_file_is_loaded_exactly_once():
    on_disk = sorted(p.name for p in PUBLIC.glob("app-*.js"))
    loaded = _loaded_scripts()
    assert sorted(loaded) == on_disk
    assert len(loaded) == len(set(loaded))


def test_core_first_and_boot_last():
    loaded = _loaded_scripts()
    assert loaded[0] == "app-core.js" and loaded[-1] == "app-boot.js"


def test_no_stale_monolith():
    assert not (PUBLIC / "app.js").exists()


def test_each_file_parses_and_is_strict():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for name in _loaded_scripts():
        text = (PUBLIC / name).read_text()
        assert '"use strict";' in text, name
        out = subprocess.run([node, "--check", str(PUBLIC / name)], capture_output=True, text=True, timeout=20)
        assert out.returncode == 0, f"{name}: {out.stderr}"


def test_no_two_scripts_declare_the_same_top_level_name():
    """The frontend scripts share one global scope, so the last file loaded
    wins a name collision — silently. app-files.js once declared
    _canvasTrays(printerId) after app-render.js declared _canvasTrays(printer),
    which made the card call the print-dialog helper and render "no tray data"
    for a printer whose Canvas was reporting fine."""
    import re

    declarations: dict[str, list[str]] = {}
    for path in sorted(PUBLIC.glob("app-*.js")):
        for line in path.read_text().splitlines():
            m = re.match(
                r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)"
                r"|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=",
                line,
            )
            if m:
                declarations.setdefault(m.group(1) or m.group(2), []).append(path.name)
    duplicates = {name: files for name, files in declarations.items() if len(files) > 1}
    assert not duplicates, f"declared in more than one script: {duplicates}"
