"""Where Spooler lives on the web: the one place the repository's address is written.

Moving the repository (#214) is a change to REPO here and to REPO in
web/src/lib/spooler/project.ts; tests/test_one_repo_address.py keeps it that way.
"""

REPO = "tharje/spooler-v2"
REPO_URL = f"https://github.com/{REPO}"
ISSUES_URL = f"{REPO_URL}/issues"
RELEASES_URL = f"{REPO_URL}/releases"
LATEST_RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/latest"
