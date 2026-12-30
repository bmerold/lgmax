"""The solver's last answer for each version, kept so an unchanged one isn't worked out again.

sections.py is most of the build's time, and most changes (the page, compact.py, a guard)
are to code it never reads. It keeps what it wrote under a hash of everything that went in:
the code it imports, the data files of the steps before it, the decompilation and the LGMAX_
settings. The next build with the same hash copies that back. LGMAX_FORCE_SOLVE=1 solves anyway.

A solve is reproducible byte for byte (build.sh pins the hash seed), so the copy is what a
solve would have written. A result missing an input here would go stale unseen, so the lists
lean the other way: every module reached by an import, and every data file a solve opens
but WRITES, which it makes afresh before use (optimize.py opens the last build's on import)."""
import ast, hashlib, json, os, shutil, sys
import ball_pool
import engine as E

HERE = os.path.dirname(os.path.abspath(__file__))
KEPT = f"{E.DATA}/.solved/{E.VERSION}"
# What sections.py writes and later steps read
WRITES = ("sections.json", "wildLoad.json", "tmSupply.json", "commitments.json")
# The plans' inputs, but for the solve itself and what it writes
INPUTS = tuple(n for n in ball_pool.INPUTS if n not in WRITES)


def modules(start="sections"):
    """The files of every module of ours that `start` imports, at any depth."""
    seen, todo = set(), [start]
    while todo:
        path = f"{HERE}/{todo.pop()}.py"
        if path in seen or not os.path.exists(path): continue
        seen.add(path)
        for node in ast.walk(ast.parse(open(path, encoding="utf-8").read())):
            if isinstance(node, ast.Import): todo += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module: todo.append(node.module)
    return sorted(seen)


def key():
    return ball_pool.key_of(["solve"], modules(), INPUTS)


def restore(want):
    """Put back what a solve of these very inputs (`want`, key()) wrote. False if none is kept,
    or a solve is asked for (LGMAX_CHECK_SOLVED has nothing to check without one)."""
    if want is None or os.environ.get("LGMAX_FORCE_SOLVE") or os.environ.get("LGMAX_CHECK_SOLVED"): return False
    try:
        with open(f"{KEPT}/key.json") as f:
            if json.load(f) != want: return False
        for name in WRITES: shutil.copyfile(f"{KEPT}/{name}", f"{E.DATA}/{name}")
    except (OSError, ValueError):          # none kept, or not all of it: solve
        return False
    return True


def keep(want):
    """Keep what the solve that started from `want` has just written, unless an input was
    edited while it ran. The solve is done and written by now, so a failure here only means
    the next build solves again."""
    try:
        # an unpinned hash seed can't be had again, so neither can its result
        if want is None or os.environ.get("PYTHONHASHSEED", "random") == "random": return
        if key() != want: raise ValueError("its inputs changed while it ran")
        os.makedirs(KEPT, exist_ok=True)
        # the key goes last, and whole: a copy cut short is never taken for a finished one
        if os.path.exists(f"{KEPT}/key.json"): os.remove(f"{KEPT}/key.json")
        for name in WRITES: shutil.copyfile(f"{E.DATA}/{name}", f"{KEPT}/{name}")
        with open(f"{KEPT}/key.part", "w") as f: json.dump(want, f)
        os.replace(f"{KEPT}/key.part", f"{KEPT}/key.json")
    except (OSError, ValueError, SyntaxError) as why:      # (SyntaxError: a module half edited)
        print(f"this solve isn't kept for the next build: {why}", file=sys.stderr)
