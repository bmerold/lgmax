"""Write app.html and the data files it fetches (split_payload.py): the template with
the data manifest injected and the CSP's script hashes filled in.

The Content-Security-Policy meta in app_template.html allows only inline scripts
whose SHA-256 is listed in script-src, so the hashes must track the template's
code. Computing them here (never by hand) means an edited script can't silently
stop running. Hashes are taken over the template's executable inline scripts —
the bare <script> blocks; the type="application/json" manifest is data the CSP
doesn't govern — and the manifest is injected afterwards, so it can't change them.
"""
import base64
import hashlib
import json
import re
from urllib.parse import urlsplit

import script_json
import split_payload

TEMPLATE, PAYLOAD, OUT = "app_template.html", "data/payload.json", "app.html"
HASH_SLOT = "__CSP_SCRIPT_HASHES__"
MANIFEST_SLOT = "__MANIFEST__"
# Only attribute-less <script> blocks execute here; anything with a type is data.
EXEC_SCRIPT = re.compile(r"<script>(.*?)</script>", re.S)


def script_hashes(html):
    """CSP source expressions for every executable inline script, in page order."""
    return ["'sha256-%s'" % base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
            for body in EXEC_SCRIPT.findall(html)]


def check_connect_src(html):
    """The CSP's connect-src must allow the page's own data files and the app's default
    sync Worker, or they fail on a CSP block; fail the build instead."""
    url = re.search(r'SYNC_ENDPOINT_DEFAULT = "([^"]+)"', html).group(1)
    origin = "%s://%s" % urlsplit(url)[:2]
    csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html).group(1)
    connect = next(d for d in csp.split(";") if d.strip().startswith("connect-src"))
    assert origin in connect.split(), f"CSP connect-src lacks the sync Worker {origin}"
    assert "'self'" in connect.split(), "CSP connect-src lacks 'self' (the data files)"


def main():
    tpl = open(TEMPLATE).read()
    assert tpl.count(HASH_SLOT) == 1, "CSP hash slot missing from the template"
    hashes = script_hashes(tpl)
    assert hashes, "no inline scripts found to hash"
    check_connect_src(tpl)
    html = tpl.replace(HASH_SLOT, " ".join(hashes), 1)
    with open(PAYLOAD) as f:
        manifest = script_json.dumps(split_payload.write(json.load(f)))
    # refuse a page whose manifest could close its own <script> element rather than
    # publish it (script_json.py)
    if not script_json.is_script_safe(manifest):
        raise SystemExit("the data manifest has a raw '<'; it must be written with script_json")
    assert html.count(MANIFEST_SLOT) == 1, "manifest slot missing from the template"
    open(OUT, "w").write(html.replace(MANIFEST_SLOT, manifest, 1))
    print(f"app.html and {split_payload.PARTS_DIR}/ written "
          f"({len(hashes)} inline scripts hashed for the CSP)")


if __name__ == "__main__":
    main()
