"""The project's address (the repository, its issues and releases) is written in one place
in the backend (project.py) and one in web/ (src/lib/spooler/project.ts), so that moving
the repository (#214) is a change in two lines, not a hunt through the code."""
import re
from pathlib import Path

import project

ROOT = Path(__file__).parent.parent
ADDRESS = re.compile(r"(tharje|spooler-v2)/spooler-v2|\.github\.io/spooler-v2")

# Where the address may be spelled out. The shell scripts cannot import it; the static site
# in docs/, the user guide's config and the files for people (README, changelog) are moved
# by hand.
ALLOWED = {
    "project.py", "web/src/lib/spooler/project.ts",
    "scripts/install-web.sh", "scripts/docker-tags.sh", "scripts/build_demo.py",
    "docker-compose.yml", "docker-compose.beta.yml",
    "guide/docusaurus.config.ts",
}
SKIP_DIRS = {"venv", "node_modules", ".git", ".svelte-kit", "build", "docs", "tests", "public", "__pycache__", ".docusaurus"}


def _code_files():
    for pattern in ("*.py", "*.ts", "*.svelte", "*.js"):
        for path in ROOT.rglob(pattern):
            rel = path.relative_to(ROOT)
            if SKIP_DIRS & set(rel.parts) or rel.name.endswith(".test.ts"):
                continue
            yield rel.as_posix(), path


def test_the_address_is_spelled_out_in_one_place_in_the_code():
    spelled = sorted(rel for rel, path in _code_files()
                     if rel not in ALLOWED and ADDRESS.search(path.read_text(errors="ignore")))
    assert not spelled, (
        f"the repository address is written out in {spelled}: use project.py (backend) or "
        f"web/src/lib/spooler/project.ts (web/) instead")


def test_the_address_comes_from_one_repository_name():
    assert project.REPO == "spooler-v2/spooler-v2"
    assert project.REPO_URL == "https://github.com/spooler-v2/spooler-v2"
    assert project.RELEASES_URL == "https://github.com/spooler-v2/spooler-v2/releases"
    assert project.LATEST_RELEASE_API == "https://api.github.com/repos/spooler-v2/spooler-v2/releases/latest"


def test_spooler_has_moved_so_the_old_image_is_told():
    """#214: the repository lives in the spooler-v2 organization now."""
    assert project.HAS_MOVED is True


def test_the_web_address_is_the_same_one():
    ts = (ROOT / "web/src/lib/spooler/project.ts").read_text()
    assert f"'{project.REPO}'" in ts
