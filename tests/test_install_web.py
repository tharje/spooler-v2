"""scripts/install-web.sh -- the new pages without Docker, and without Node on a release.

Each test copies the script into a throwaway checkout and serves the "release"
from a local folder (SPOOLER_WEB_RELEASES=file://...), so nothing is fetched
from the internet. npm is kept off PATH unless a test puts a fake one there.
"""

import hashlib
import io
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

# What the script uses, and nothing else: npm is in /usr/bin on many machines,
# so the tests build their own PATH instead of trusting /usr/bin:/bin.
TOOLS = ["bash", "git", "curl", "sha256sum", "tar", "gzip", "mktemp", "mkdir", "rm", "mv", "cat",
         "sed", "python3", "dirname"]

ROOT = Path(__file__).resolve().parent.parent
TAG = "v9.9.9"

pytestmark = pytest.mark.skipif(not all(shutil.which(t) for t in TOOLS), reason="needs " + ", ".join(TOOLS))


@pytest.fixture
def tools(tmp_path) -> str:
    """A PATH with only the script's tools in it: no npm unless a test adds one."""
    d = tmp_path / "tools"
    d.mkdir()
    for t in TOOLS:
        (d / t).symlink_to(shutil.which(t))
    return str(d)


def _tarball(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"./{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "spooler"
    (repo / "scripts").mkdir(parents=True)
    (repo / "web").mkdir()
    shutil.copy(ROOT / "scripts" / "install-web.sh", repo / "scripts")
    (repo / "changelog.json").write_text(json.dumps([{"version": TAG[1:]}]))
    return repo


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


def _tag(repo: Path, tag: str | None = TAG) -> None:
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "x")
    if tag:
        _git(repo, "tag", tag)


def _release(tmp_path: Path, files: dict[str, str], checksum: str | None = None) -> str:
    folder = tmp_path / "releases" / TAG
    folder.mkdir(parents=True)
    blob = _tarball(files)
    (folder / "spooler-web.tar.gz").write_bytes(blob)
    digest = checksum or hashlib.sha256(blob).hexdigest()
    (folder / "spooler-web.tar.gz.sha256").write_text(f"{digest}  spooler-web.tar.gz\n")
    return f"file://{tmp_path / 'releases'}"


def _run(repo: Path, releases: str, path: str) -> str:
    out = subprocess.run(["bash", str(repo / "scripts" / "install-web.sh")], capture_output=True, text=True,
                         env={"PATH": path, "HOME": str(repo), "SPOOLER_WEB_RELEASES": releases})
    assert out.returncode == 0, out.stderr
    return out.stdout


def test_a_release_checkout_gets_the_release_build(checkout, tmp_path, tools):
    _tag(checkout)
    out = _run(checkout, _release(tmp_path, {"index.html": "<p>new</p>"}), tools)
    assert "downloaded for v9.9.9" in out
    assert (checkout / "web" / "build" / "index.html").read_text() == "<p>new</p>"
    assert "already in place" in _run(checkout, _release(tmp_path / "again", {"index.html": "x"}), tools)


def test_a_download_that_fails_its_checksum_is_not_used(checkout, tmp_path, tools):
    _tag(checkout)
    out = _run(checkout, _release(tmp_path, {"index.html": "<p>tampered</p>"}, checksum="0" * 64), tools)
    assert "no checked download" in out and "not installed" in out
    assert not (checkout / "web" / "build").exists()


def test_a_source_download_uses_the_changelog_version(checkout, tmp_path, tools):
    out = _run(checkout, _release(tmp_path, {"index.html": "<p>new</p>"}), tools)     # no .git at all
    assert "downloaded for v9.9.9" in out


def test_between_releases_it_builds_with_npm_when_node_is_there(checkout, tmp_path, tools):
    _tag(checkout, tag=None)
    fake = Path(tools) / "npm"      # stands in for npm ci / npm run build
    fake.write_text('#!/bin/bash\n[ "$1" = run ] && mkdir -p build && echo built > build/index.html\nexit 0\n')
    fake.chmod(0o755)
    out = _run(checkout, "file:///nowhere", tools)
    assert "built." in out
    assert (checkout / "web" / "build" / "index.html").read_text().strip() == "built"


def test_without_a_release_or_node_it_carries_on(checkout, tools):
    _tag(checkout, tag=None)
    out = _run(checkout, "file:///nowhere", tools)
    assert "not installed" in out
    # There is no previous interface to fall back on any more: it says how to build the pages.
    assert "previous pages" not in out
    assert "npm run build" in out
    # Copy-pasteable from anywhere: the checkout's own web/ folder, not a path relative to the caller.
    assert f"cd {checkout.resolve()}/web" in out
