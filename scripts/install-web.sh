#!/bin/bash
# install-web.sh – put the new pages (web/, served at /new/) in place without Docker.
#
# web/ is a SvelteKit app, so it needs a build. In order:
#   1. On a release (a checkout of a v* tag, or a source download), fetch that
#      release's spooler-web.tar.gz and check it against its .sha256.
#   2. Otherwise, or when that fails, build it with npm if Node is installed.
#   3. Otherwise go on without it: the current pages at / do not need it.
# Run by setup.sh; safe to run again. SPOOLER_WEB_RELEASES overrides the
# download address (the folder holding <tag>/spooler-web.tar.gz), for tests.

set -u

DIR="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$DIR/web/build"
STAMP="$DIR/web/.release"     # the tag the build in web/build came from

# The release this code is: the exact tag in a git checkout (a checkout between
# releases has none), or the changelog's version in a source download.
if git -C "$DIR" rev-parse --git-dir >/dev/null 2>&1; then
    TAG="$(git -C "$DIR" describe --tags --exact-match 2>/dev/null || true)"
    REPO="$(git -C "$DIR" remote get-url origin 2>/dev/null \
            | sed -E 's#^(git@github\.com:|https://github\.com/)##; s#\.git$##')"
else
    TAG="v$(python3 -c "import json; print(json.load(open('$DIR/public/changelog.json'))[0]['version'])" 2>/dev/null)"
    REPO=""
fi
[ "$TAG" = "v" ] && TAG=""
case "$REPO" in */*) ;; *) REPO="tharje/spooler-v2" ;; esac
RELEASES="${SPOOLER_WEB_RELEASES:-https://github.com/$REPO/releases/download}"

if [ -n "$TAG" ] && [ -f "$BUILD/index.html" ] && [ "$(cat "$STAMP" 2>/dev/null)" = "$TAG" ]; then
    echo "New pages: already in place for $TAG."
    exit 0
fi

sha256_ok() {   # sha256sum on Linux, shasum on macOS
    if command -v sha256sum >/dev/null; then sha256sum -c --status "$1"
    else shasum -a 256 -c --status "$1"; fi
}

if [ -n "$TAG" ]; then
    TMP="$(mktemp -d)"
    trap 'rm -rf "$TMP"' EXIT
    if curl -fsSL "$RELEASES/$TAG/spooler-web.tar.gz" -o "$TMP/spooler-web.tar.gz" \
        && curl -fsSL "$RELEASES/$TAG/spooler-web.tar.gz.sha256" -o "$TMP/spooler-web.tar.gz.sha256" \
        && (cd "$TMP" && sha256_ok spooler-web.tar.gz.sha256) \
        && mkdir -p "$TMP/build" && tar -xzf "$TMP/spooler-web.tar.gz" -C "$TMP/build" \
        && [ -f "$TMP/build/index.html" ]; then
        rm -rf "$BUILD"
        mv "$TMP/build" "$BUILD"
        echo "$TAG" > "$STAMP"
        echo "New pages: downloaded for $TAG."
        exit 0
    fi
    echo "New pages: no checked download for $TAG."
fi

if command -v npm >/dev/null; then
    echo "New pages: building with npm…"
    if (cd "$DIR/web" && npm ci --silent && npm run build --silent); then
        rm -f "$STAMP"
        echo "New pages: built."
        exit 0
    fi
    echo "New pages: the build failed."
fi

if [ -f "$BUILD/index.html" ]; then
    echo "New pages: keeping the build already in web/build."
else
    echo "New pages: not installed (no release download and no Node). Spooler runs without them; /new/ stays empty."
fi
exit 0
