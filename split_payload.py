"""Split the merged payload into the data files the page fetches.

The whole payload is ~39 MB, which a phone had to download and parse before it could
draw anything. A visit needs a fraction of it, so inject.py writes these parts beside
the page (app-data/<part>.<hash>.json) and app_template.html fetches what it uses:

  shared          map art and sprites, the same in both versions
  <v>             one version's guide: pool, route, encounters, sections, Dex, ...
  <v>-core-<t>    its core sixes, per trading choice (no | yes); only the Core six
                  approach reads them, and they are over 40% of a version
  <v>-league      its League sixes; only the League tab reads them

Records are positional arrays and pool indices, so a page must never read data from
another build. The hash in each name is of the file's content and the page carries the
exact names it was built with. deploy.sh keeps the previous build's files for one more
deploy, because the CDN can serve the previous page for a while; an older page asks for a
name that is gone and gets a 404, which the app answers with "reload".
"""
import hashlib
import os
import shutil

import script_json

HASH_LEN = 12     # hex digits of SHA-256; names only need to differ between builds
PARTS_DIR = "app-data"      # deploy.sh, pwa/sw.js and .gitignore name it too


def split(payload):
    """{part name: data} for a merge_versions.py payload."""
    parts = {"shared": {k: v for k, v in payload.items()
                        if k not in ("byVersion", "versions", "defaultVersion")}}
    for v, data in payload["byVersion"].items():
        parts[v] = {k: x for k, x in data.items() if k not in ("coreOptions", "leagueSets")}
        # absent in a build made without the core pass or the League step
        for mode, options in (data.get("coreOptions") or {}).items():
            parts[f"{v}-core-{mode}"] = options
        if data.get("leagueSets"):
            parts[f"{v}-league"] = data["leagueSets"]
    return parts


def write(payload, outdir=PARTS_DIR):
    """Write every part, replacing the last build's, and return the manifest the page
    inlines: {versions, defaultVersion, files: {part name: path}, sizes: {part name:
    bytes}} (sizes are for the loading bar)."""
    shutil.rmtree(outdir, ignore_errors=True)
    os.makedirs(outdir)
    files, sizes = {}, {}
    for name, data in split(payload).items():
        text = script_json.dumps(data)
        digest = hashlib.sha256(text.encode()).hexdigest()[:HASH_LEN]
        sizes[name] = len(text)     # ASCII: json.dumps escapes the rest
        files[name] = f"{PARTS_DIR}/{name}.{digest}.json"
        with open(os.path.join(outdir, os.path.basename(files[name])), "w") as f:
            f.write(text)
    return {"versions": payload["versions"], "defaultVersion": payload["defaultVersion"],
            "files": files, "sizes": sizes}
