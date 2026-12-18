#!/usr/bin/env python3
"""Check that code-defined diagnostic capture probes match their open issues (#371).

Developer tool only -- never called by the Spooler server. Uses the `gh` CLI so
it works with whatever GitHub login the developer already has.

  python scripts/check_forensics_probes.py [--repo OWNER/NAME]

Fails when:
- a probe points at a missing or closed issue;
- an open issue labelled `needs-forensics` has no active probe.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import forensics
import project


def _gh_json(*args: str) -> object:
    out = subprocess.run(["gh", *args], capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout).strip() or f"gh {' '.join(args)} failed")
    return json.loads(out.stdout)


def check(repo: str, gh=_gh_json) -> list[str]:
    problems: list[str] = []
    probe_issues: set[int] = set()
    for probe in forensics.PROBES.values():
        issue = int(probe["issue"])
        probe_issues.add(issue)
        try:
            data = gh("issue", "view", str(issue), "--repo", repo, "--json", "state,title")
        except Exception as e:
            problems.append(f"{probe['id']}: issue #{issue} could not be read: {e}")
            continue
        if not isinstance(data, dict) or data.get("state") != "OPEN":
            problems.append(f"{probe['id']}: issue #{issue} is not open ({data.get('state') if isinstance(data, dict) else 'missing'})")
    try:
        labelled = gh("issue", "list", "--repo", repo, "--label", "needs-forensics",
                      "--state", "open", "--limit", "100", "--json", "number,title")
    except Exception as e:
        problems.append(f"could not list needs-forensics issues: {e}")
        return problems
    if isinstance(labelled, list):
        for item in labelled:
            num = int(item.get("number") or 0)
            if num and num not in probe_issues:
                problems.append(f"issue #{num} is labelled needs-forensics but has no active probe"
                                f" ({item.get('title') or ''})")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=project.REPO)
    args = parser.parse_args(argv)
    problems = check(args.repo)
    if problems:
        print("\n".join(problems))
        return 1
    print(f"OK: {len(forensics.PROBES)} probes match open issues and needs-forensics labels")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
