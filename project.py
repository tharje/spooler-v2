"""Where Spooler lives on the web: the one place the repository's address is written.

Moving the repository (#214) is a change to REPO here and to REPO in
web/src/lib/spooler/project.ts; tests/test_one_repo_address.py keeps it that way.
"""

import os

REPO = "spooler-v2/spooler-v2"
REPO_URL = f"https://github.com/{REPO}"
ISSUES_URL = f"{REPO_URL}/issues"
RELEASES_URL = f"{REPO_URL}/releases"
LATEST_RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/latest"

# The Docker image does not move with the repository (#214), so an install still on the old
# image is told where to go. OLD_IMAGE is what such an install says it is (the Dockerfile's
# SPOOLER_IMAGE); the notice is switched on in the release that is published to both images.
OLD_IMAGE = "ghcr.io/tharje/spooler-v2"
NEW_IMAGE = "ghcr.io/spooler-v2/spooler-v2"
HAS_MOVED = True


def moved_notice(running: str | None = None, has_moved: bool | None = None) -> dict | None:
    """{"image": the new image} for an install on the old image once Spooler has moved, else None.
    A build from source, or one already on the new image, is never told."""
    if running is None:
        running = os.environ.get("SPOOLER_IMAGE", "")
    if not (HAS_MOVED if has_moved is None else has_moved):
        return None
    return {"image": NEW_IMAGE} if running == OLD_IMAGE else None
