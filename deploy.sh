#!/usr/bin/env bash
# Publish the current app.html and its data files to
# https://lgmax.arcane-collectibles.com/ (GitHub Pages, gh-pages branch). Run
# ./build.sh first.
#
# Run with --help for the options.
#
# The branch is kept at a single amended commit so the ~40 MB of data doesn't
# pile up in history with every deploy.
set -euo pipefail

usage() {
  cat <<'USAGE'
./deploy.sh               publish the built page to the live site
./deploy.sh --stage DIR   only lay the site out in DIR, to serve and try locally
./deploy.sh --help        show this
USAGE
}
STAGE=""
case "${1:-}" in
  "") [ $# -eq 0 ] || { usage >&2; exit 2; } ;;
  -h|--help) usage; exit 0 ;;
  --stage)
    [ $# -eq 2 ] && [ -n "$2" ] || { usage >&2; exit 2; }
    # relative to where the caller is, not to the repo
    case "$2" in /*) STAGE="$2" ;; *) STAGE="$PWD/$2" ;; esac ;;
  *) echo "unknown option: $1 (nothing was published)" >&2; usage >&2; exit 2 ;;
esac

cd "$(dirname "$0")"
[ -f app.html ] || { echo "no app.html — run ./build.sh first" >&2; exit 1; }

# The data files a page names, one per line; nothing for the old one-file page.
data_files() { grep -oE 'app-data/[A-Za-z0-9_-]+\.[0-9a-f]+\.json' "$1" | sort -u || true; }

# The page names its data files by content hash, so a page and a data folder from
# different builds would be a site that can't load. Refuse unless they match.
NAMED=$(data_files app.html)
[ -n "$NAMED" ] || {
  echo "app.html is an old one-file build that names no data files — run python3 inject.py" >&2; exit 1; }
[ "$NAMED" = "$(ls app-data/*.json 2>/dev/null | sort -u)" ] || {
  echo "app.html and app-data/ are from different builds — run python3 inject.py" >&2; exit 1; }

# The site's own files go in DIR; anything else there (CNAME, .nojekyll) is kept.
SITE_FILES="index.html manifest.webmanifest sw.js icon-192.png icon-512.png icon-180.png"
stage_site() {
  local dir="$1" live="" keep f
  [ ! -f "$dir/index.html" ] || live=$(data_files "$dir/index.html")
  cp app.html "$dir/index.html"
  # PWA shell: manifest, service worker, and icons ship beside index.html so the
  # app is installable and offline-capable. app_template.html references them by
  # relative path, so they must sit at the site root next to index.html.
  cp pwa/manifest.webmanifest pwa/sw.js pwa/icon-192.png pwa/icon-512.png pwa/icon-180.png "$dir/"
  mkdir -p "$dir/app-data"
  # The CDN can serve the page being replaced for another 10 minutes (max-age=600), so
  # the files that page names stay for one more deploy; anything older goes. Publishing
  # the same data again changes nothing, so it leaves the last build's files too. Either
  # way the folder holds at most two builds.
  if [ "$live" != "$NAMED" ]; then
    keep=$(printf '%s\n%s\n' "$live" "$NAMED")
    for f in "$dir"/app-data/*.json; do
      [ -e "$f" ] || continue
      grep -qxF "app-data/${f##*/}" <<<"$keep" || rm -- "$f"
    done
  fi
  cp app-data/*.json "$dir/app-data/"
}
if [ -n "$STAGE" ]; then
  mkdir -p "$STAGE"
  stage_site "$STAGE"
  echo "site laid out in $STAGE"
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
  git add -A $SITE_FILES app-data   # -A: also the removal of older data
  git commit -q --amend -m "Deploy LeafGreen Maximizer ($(date +%F))"
  # The lease pins the overwrite to the tip checked above, so a push to
  # gh-pages that lands between the fetch and here is refused, not clobbered.
  git push -q --force-with-lease="gh-pages:$REMOTE_TIP" origin gh-pages
)
echo "live at https://lgmax.arcane-collectibles.com/ (allow a minute for the CDN)"
