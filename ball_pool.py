"""Every run's catch plans, worked out side by side.

A run's ball plan takes about 50 seconds, nearly all of it what its catches cost its party
(`balls.setting`: who weakens what, who comes out of the PC for it), and needs nothing from
any other run. economy.py, compact.py and verify.py each ask
for all 31 runs of a version, so each calls `prepare` first: one forked worker per run, and
balls.py then finds them ready. A plan is the same either way (a pure function of
the route and the run).

economy.py also keeps them for compact.py, the next step to ask, under a hash of everything
they are made from. verify.py never reads that file: it works its own out, so a stale or a
broken one shows there as catch lines that are not the plan's."""
import concurrent.futures as cf, glob, hashlib, multiprocessing as mp, os, pickle, subprocess
import balls, engine as E

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = f"{HERE}/data"
KEPT = f"{OUT}/.ball_plans_{E.VERSION}.pkl"
# LGMAX_ variables that change how a build runs, never what comes out
NO_SETTING = ("LGMAX_WORKERS", "LGMAX_RESUME", "LGMAX_VERSIONS", "LGMAX_REUSE_ROUTE", "LGMAX_TRAINING",
              "LGMAX_LEAGUE", "LGMAX_FORCE_LEAGUE", "LGMAX_FORCE_SOLVE", "LGMAX_CHECK_SOLVED")
# What the solve and the extraction hand to a plan; the rest of what it reads is the
# decompilation (its commit and any edits are hashed), the code (every module is) and the
# LGMAX_ settings (progression.py's LGMAX_MAX_STAGE).
INPUTS = ("sections.json", "route.json", "encounters.json", "wild.json", "species.json", "moves.json",
          "items.json", "constants.json", "trainers.json", "evolutions.json", "typeChart.json",
          "levelUpLearnsets.json", "tmhmLearnsets.json", "tutorLearnsets.json", "tmhmMoves.json", "tmSupply.json",
          "itemStages.json", "weights.json", "expTables.json", f"training_{E.VERSION}.json", "training.json", f"evo_timing_{E.VERSION}.json")


def _key(labels):
    return key_of(labels, sorted(glob.glob(f"{HERE}/*.py")), INPUTS)


def _decomp():
    """The decompilation's commit, its edits and its untracked files, or None."""
    out = []
    # (--show-prefix: empty only at the top of a checkout, not in a folder inside another)
    for ask in (("rev-parse", "--show-prefix"), ("rev-parse", "HEAD"), ("diff", "HEAD"),
                ("ls-files", "-z", "--others", "--exclude-standard")):
        got = subprocess.run(["git", "-C", E.REPO, *ask], capture_output=True)
        if got.returncode: return None
        out.append(got.stdout)
    if out[0].strip(): return None
    for name in sorted(filter(None, out[-1].split(b"\0"))):
        path = os.path.join(os.fsencode(E.REPO), name)
        if os.path.isfile(path):
            with open(path, "rb") as f: out.append(hashlib.sha256(f.read()).digest())
    return out


def key_of(labels, modules, inputs):
    """A hash of `modules` (paths), `inputs` (names in data/), the decompilation as it
    stands, the version, Python's hash seed and the LGMAX_ settings: what a result kept on
    disk was made from. None where git can't say what the decompilation holds (an unpacked
    zip of it): nothing is kept or reused then."""
    decomp = _decomp()
    if decomp is None: return None
    # an unpinned seed may break the solver's ties another way
    seed = os.environ.get("PYTHONHASHSEED")
    settings = sorted((k, v) for k, v in os.environ.items() if k.startswith("LGMAX_") and k not in NO_SETTING)
    h = hashlib.sha256(repr((E.VERSION, E.REPO, decomp, seed, settings, labels)).encode())
    for p in modules + [f"{OUT}/{n}" for n in inputs]:
        h.update(os.path.basename(p).encode())
        if os.path.exists(p): h.update(open(p, "rb").read())
    return h.hexdigest()


def runs_of(secs):
    """{label: the solved sections} for every run of sections.json, core options too."""
    out = {f"{m}/{s}": run for m, per in secs["sections"].items() for s, run in per.items()}
    out.update({f"core{i}/{m}/{s}": o["result"]
                for m, per in ((secs.get("core") or {}).get("options") or {}).items()
                for s, opts in per.items() for i, o in enumerate(opts)})
    return out


def sixes_of(secs):
    """{label: its six} for the core options (economy.ball_plan's `six`)."""
    return {f"core{i}/{m}/{s}": o["team"] for m, per in ((secs.get("core") or {}).get("options") or {}).items()
            for s, opts in per.items() for i, o in enumerate(opts)}


def fan_out(fn, items):
    """[fn(x) for x in items], one forked worker each: they inherit whatever `fn` reads, so
    only the items and the answers are copied. LGMAX_WORKERS caps the pool, as in sections.py."""
    items = list(items)
    workers = int(os.environ.get("LGMAX_WORKERS", os.cpu_count() or 1)) or 1
    global _FN
    _FN = fn
    # one item a task: the slowest run takes three times the quickest
    with cf.ProcessPoolExecutor(max_workers=max(1, min(workers, len(items))), mp_context=mp.get_context("fork")) as ex:
        return list(ex.map(_call, items))


_FN = None
def _call(x): return _FN(x)


def prepare(graph, route, runs, sixes, keep=False, reuse=False):
    """Have balls.py hold the plan of each of `runs` ({label: solved sections}, the very
    objects the plans will be asked for) until its caches are reset. `keep`: leave them on
    disk for the next step; `reuse`: take the ones left there, if they are of these inputs."""
    made, key = None, _key(list(runs)) if keep or reuse else None
    if reuse and key and os.path.exists(KEPT):
        with open(KEPT, "rb") as f:
            if pickle.load(f) == key: made = pickle.load(f)
    if made is None:
        import economy
        def one(label):
            economy.ball_plan(graph, route, label.split("/")[-1], runs[label], sixes.get(label, ()))
            return balls.planned(route, runs[label])
        made = fan_out(one, runs)
    if keep and key:
        with open(f"{KEPT}.part", "wb") as f:
            pickle.dump(key, f); pickle.dump(made, f)
        os.replace(f"{KEPT}.part", KEPT)      # never half a file under the name that is read
    for run, (setting, plans) in zip(runs.values(), made): balls.ready(route, run, setting, plans)
