"""Cache-busting versions for the plain frontend in public/.

index.html names its scripts and stylesheet plainly (`app-core.js`); this
stamps each local one with `?v=<content hash>` when the page is served (and
when the demo is built). A file that changes gets a new URL by itself, so
nobody bumps a number by hand and two pull requests can't collide on one.
Standard library only: scripts/build_demo.py imports it too.
"""

import hashlib
import re
from pathlib import Path

# src="app-core.js" or href="style.css": a bare local name, no path, no scheme.
_ASSET = re.compile(r'\b(src|href)="([\w.-]+\.(?:js|css))"')

# path -> ((mtime_ns, size), version): hash a file once, again only when it changes.
_cache: dict[Path, tuple[tuple[int, int], str]] = {}


def version(path: Path) -> str | None:
    """A short hash of the file's content, or None if there is no such file."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    hit = _cache.get(path)
    if hit is not None and hit[0] == key:
        return hit[1]
    v = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
    _cache[path] = (key, v)
    return v


def stamp(html: str, root: Path) -> str:
    """`html` with every local script and stylesheet under `root` versioned."""
    def sub(m: re.Match) -> str:
        v = version(root / m.group(2))
        return m.group(0) if v is None else f'{m.group(1)}="{m.group(2)}?v={v}"'
    return _ASSET.sub(sub, html)
