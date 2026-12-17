"""JSON that is safe to inline in an HTML <script> element.

The page carries its whole payload as the text of
`<script type="application/json" id="payload">` (app_template.html). The HTML
tokenizer ends a script element at the first `</script` and treats `<!--`
specially whatever the script's type, so a `<` inside any string in the payload
(a name, a note, a future data source) could close the element early and have
the rest of the payload parsed, and run, as markup on every visitor's page.

JSON text only ever holds `<` inside a string literal, where the escape `\\u003c`
is the same character to JSON.parse, so escaping it changes nothing the app
reads. json.dumps's default ensure_ascii already escapes U+2028/U+2029 and every
other non-ASCII character, so `<` is the only one left to handle.
"""
import json

LT_ESCAPE = "\\u003c"


def dumps(obj):
    """Compact JSON with every `<` escaped, ready to drop into a script element."""
    return json.dumps(obj, separators=(",", ":")).replace("<", LT_ESCAPE)


def dump(obj, path):
    with open(path, "w") as f:
        f.write(dumps(obj))


def is_script_safe(text):
    """True when the text can't end or comment out the script element it sits in."""
    return "<" not in text
