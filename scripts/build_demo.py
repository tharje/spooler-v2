#!/usr/bin/env python3
"""Build the web demo (docs/demo/, served by GitHub Pages) from public/.

The demo is the real frontend with demo-shim.js in front of it: the shim
answers the app's API calls and WebSocket from demo-data.js, so it runs as
plain files with no Spooler server. This script copies the frontend files
and writes docs/demo/index.html; demo-shim.js, demo.css, demo-data.js and
data/ in docs/demo/ are the demo's own and are left alone.

Run it after frontend changes are merged (at least for every release):

    python3 scripts/build_demo.py
"""
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import asset_versions  # the server's own stamping, so the demo matches

PUBLIC = ROOT / "public"
DEMO = ROOT / "docs" / "demo"
# The demo's own files; everything else in docs/demo/ is a copy from public/.
OWN = {"demo-shim.js", "demo.css", "demo-data.js", "data", "README.md"}
COPY = ["style.css", "icon.svg", "changelog.json"]
WEB_STATIC = ROOT / "web" / "static"
COPY_WEB = ["icon-192.png", "icon-512.png"]      # the installed app's icons live in web/ now


def index_html(html: str) -> str:
    """public/index.html made to run without a server."""
    def sub(pattern: str, repl: str, text: str) -> str:
        new, n = re.subn(pattern, repl, text)
        if not n:
            sys.exit(f"build_demo: index.html no longer has {pattern!r}; update scripts/build_demo.py")
        return new
    html = sub(r'<script src="/config\.js"></script>',
               '<script src="demo-data.js"></script>\n  <script src="demo-shim.js"></script>', html)
    html = sub(r'(?s)\s*<script>\s*if \("serviceWorker" in navigator\) \{.*?</script>', "", html)   # no PWA here
    html = sub(r'\s*<link rel="manifest"[^>]*>', "", html)
    html = html.replace('"/icon.svg"', '"icon.svg"')
    html = sub(r"</head>", '  <meta name="robots" content="noindex">\n'
                           '  <link rel="stylesheet" href="demo.css">\n</head>', html)
    # The scripts and stylesheet are copied as they are, so their hashes match.
    return asset_versions.stamp(html, PUBLIC)


def main() -> None:
    if not (DEMO / "demo-shim.js").exists():
        sys.exit("build_demo: docs/demo/demo-shim.js is missing")
    for old in DEMO.iterdir():
        if old.name not in OWN:
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    for js in sorted(PUBLIC.glob("app-*.js")):
        shutil.copy2(js, DEMO / js.name)
    for name in COPY:
        shutil.copy2(PUBLIC / name, DEMO / name)
    for name in COPY_WEB:
        shutil.copy2(WEB_STATIC / name, DEMO / name)
    (DEMO / "index.html").write_text(index_html((PUBLIC / "index.html").read_text()))
    print(f"build_demo: docs/demo/ updated from public/ ({len(list(PUBLIC.glob('app-*.js')))} scripts)")


if __name__ == "__main__":
    main()
