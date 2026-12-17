#!/usr/bin/env bash
# Publish the current app.html and its data files to
# https://lgmax.arcane-collectibles.com/ (GitHub Pages, gh-pages branch). Run
# ./build.sh first.
#
#   ./deploy.sh               publish
#   ./deploy.sh --stage DIR   only lay the site out in DIR, to serve and try locally
#
# The branch is kept at a single amended commit so the 39 MB of data doesn't
# pile up in history with every deploy.
set -euo pipefail
cd "$(dirname "$0")"
[ -f app.html ] || { echo "no app.html — run ./build.sh first" >&2; exit 1; }

# The page names its data files by content hash, so a page and a data folder from
# different builds would be a site that can't load. Refuse unless they match.
NAMED=$(grep -oE 'app-data/[A-Za-z0-9_-]+\.[0-9a-f]+\.json' app.html | sort -u)
[ -n "$NAMED" ] && [ "$NAMED" = "$(ls app-data/*.json | sort -u)" ] || {
  echo "app.html and app-data/ are from different builds — run python3 inject.py" >&2; exit 1; }

# The site's own files go in DIR; anything else there (CNAME, .nojekyll) is kept.
SITE_FILES="index.html manifest.webmanifest sw.js icon-192.png icon-512.png icon-180.png"
stage_site() {
  cp app.html "$1/index.html"
  # PWA shell: manifest, service worker, and icons ship beside index.html so the
  # app is installable and offline-capable. app_template.html references them by
  # relative path, so they must sit at the site root next to index.html.
  cp pwa/manifest.webmanifest pwa/sw.js pwa/icon-192.png pwa/icon-512.png pwa/icon-180.png "$1/"
  # Replaced whole, so the last build's files don't stay behind. A page still open
  # from that build gets a 404 and asks for a reload.
  rm -rf "$1/app-data"
  cp -R app-data "$1/app-data"
}
if [ "${1:-}" = "--stage" ]; then
  mkdir -p "${2:?usage: ./deploy.sh --stage DIR}"
  stage_site "$2"
  echo "site laid out in $2"
  exit 0
fi

# Amending and force-pushing would silently discard anything committed to
# gh-pages on GitHub's side (e.g. a CNAME set through the Pages UI). Fetch the
# remote tip and refuse to deploy unless the local branch we amend is exactly
# it, so such a change is surfaced instead of overwritten.
git fetch -q origin +refs/heads/gh-pages:refs/remotes/origin/gh-pages
REMOTE_TIP=$(git rev-parse refs/remotes/origin/gh-pages)
if [ "$(git rev-parse refs/heads/gh-pages)" != "$REMOTE_TIP" ]; then
  echo "local gh-pages differs from origin/gh-pages ($REMOTE_TIP);" \
       "reconcile it (e.g. git branch -f gh-pages origin/gh-pages) and rerun" >&2
  exit 1
fi

W=$(mktemp -d)
# A failed commit or push must not leave the worktree registered: gh-pages
# would stay checked out there and the next deploy's `worktree add` would fail.
trap 'git worktree remove -f "$W" 2>/dev/null || rm -rf "$W"; git worktree prune' EXIT
git worktree add -q "$W" gh-pages
stage_site "$W"
(
  cd "$W"
  git add -A $SITE_FILES app-data   # -A: also the removal of the last build's data
  git commit -q --amend -m "Deploy LeafGreen Maximizer ($(date +%F))"
  # The lease pins the overwrite to the tip checked above, so a push to
  # gh-pages that lands between the fetch and here is refused, not clobbered.
  git push -q --force-with-lease="gh-pages:$REMOTE_TIP" origin gh-pages
)
echo "live at https://lgmax.arcane-collectibles.com/ (allow a minute for the CDN)"
