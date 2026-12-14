#!/usr/bin/env python3
"""Build the web demo (docs/demo/, served by GitHub Pages) from web/.

The demo is the real frontend with demo-shim.js in front of it: the shim
answers the app's API calls and WebSocket from demo-data.js, so it runs as
plain files with no Spooler server. This script builds web/ for the demo's
address (SPOOLER_BASE), puts the build in docs/demo/ and adds the shim to
every page; demo-shim.js, demo.css, demo-data.js and data/ in docs/demo/ are
the demo's own and are left alone.

Run it after frontend changes are merged (at least for every release); it
needs Node, like web/ itself:

    python3 scripts/build_demo.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
DEMO = ROOT / "docs" / "demo"
# Where GitHub Pages serves docs/demo/: https://spooler-v2.github.io/spooler-v2/demo/
BASE = "/spooler-v2/demo"
# The demo's own files; everything else in docs/demo/ is the build of web/.
OWN = {"demo-shim.js", "demo.css", "demo-data.js", "data", "README.md"}
# Not in the demo: there is no server behind it, so no installed app, service worker or push, and the
# request page (ask.html) has nothing to ask.
LEAVE_OUT = {"sw.js", "manifest.json", "ask.html"}


def page_html(html: str) -> str:
    """A built page with the shim loaded before the app starts."""
    def sub(pattern: str, repl: str, text: str) -> str:
        new, n = re.subn(pattern, repl, text, count=1)
        if not n:
            sys.exit(f"build_demo: a page no longer has {pattern!r}; update scripts/build_demo.py")
        return new
    html = sub(r'\s*<link rel="manifest"[^>]*>', "", html)
    return sub(r"(<head>)", r"\1\n"
               '\t\t<meta name="robots" content="noindex">\n'
               f'\t\t<link rel="stylesheet" href="{BASE}/demo.css">\n'
               f'\t\t<script src="{BASE}/demo-data.js"></script>\n'
               f'\t\t<script src="{BASE}/demo-shim.js"></script>', html)


def build(out: Path) -> None:
    env = dict(os.environ, SPOOLER_BASE=BASE, SPOOLER_WEB_OUT=str(out))
    subprocess.run(["npm", "run", "build"], cwd=WEB, env=env, check=True)


def main() -> None:
    if not (DEMO / "demo-shim.js").exists():
        sys.exit("build_demo: docs/demo/demo-shim.js is missing")
    if not (WEB / "node_modules").is_dir():
        sys.exit("build_demo: run `npm ci` in web/ first")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "build"
        build(out)
        for old in DEMO.iterdir():
            if old.name not in OWN:
                shutil.rmtree(old) if old.is_dir() else old.unlink()
        for f in sorted(out.rglob("*")):
            rel = f.relative_to(out)
            if f.is_dir() or rel.as_posix() in LEAVE_OUT:
                continue
            (DEMO / rel).parent.mkdir(parents=True, exist_ok=True)
            if f.suffix == ".html":
                (DEMO / rel).write_text(page_html(f.read_text()))
            else:
                shutil.copy2(f, DEMO / rel)
    # The footer's "what's new" reads /changelog.json, which the server serves from the repo root.
    shutil.copy2(ROOT / "changelog.json", DEMO / "changelog.json")
    pages = len(list(DEMO.rglob("*.html")))
    print(f"build_demo: docs/demo/ updated from web/ ({pages} pages, for {BASE}/)")


if __name__ == "__main__":
    main()
