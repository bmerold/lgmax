#!/usr/bin/env bash
# Publish the current app.html to https://lgmax.arcane-collectibles.com/
# (GitHub Pages, gh-pages branch). Run ./build.sh first.
#
# The branch is kept at a single amended commit so the 10 MB page doesn't
# pile up in history with every deploy.
set -euo pipefail
cd "$(dirname "$0")"
[ -f app.html ] || { echo "no app.html — run ./build.sh first" >&2; exit 1; }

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
cp app.html "$W/index.html"
# PWA shell: manifest, service worker, and icons ship beside index.html so the
# app is installable and offline-capable. app_template.html references them by
# relative path, so they must sit at the site root next to index.html.
cp pwa/manifest.webmanifest pwa/sw.js pwa/icon-192.png pwa/icon-512.png pwa/icon-180.png "$W/"
(
  cd "$W"
  git add index.html manifest.webmanifest sw.js icon-192.png icon-512.png icon-180.png
  git commit -q --amend -m "Deploy LeafGreen Maximizer ($(date +%F))"
  # The lease pins the overwrite to the tip checked above, so a push to
  # gh-pages that lands between the fetch and here is refused, not clobbered.
  git push -q --force-with-lease="gh-pages:$REMOTE_TIP" origin gh-pages
)
echo "live at https://lgmax.arcane-collectibles.com/ (allow a minute for the CDN)"
