"""Keep each run's shop TMs inside what the run earns.

economy.place_purchases is the one buying rule: it knows the income (Amulet Coin
included), when the route is in Celadon, and whose copy comes first when the money
doesn't reach. The Money tab shows what it decides. This module makes the solver follow
it: solve with every shop TM open, see which copies the run can pay for, and solve again
with only those (optimize.STORE), until nothing it teaches goes unpaid. A copy the money
comes too late for waits for the first later section it can be bought for.

Each round leaves a copy out or moves it later, so this ends. Copies left out altogether
are tried again against the money left at the end, and kept if the run is no worse.
"""
import collections, copy
import constraints as C
import economy as EC
import engine as E
import optimize as O
import sections as S

ADD_BACK_TRIES = 3      # solves spent on which of the copies left out to buy after all
MAX_ROUNDS = 8          # a run still over budget after this many solves stops the build
RESCUE_TRIES = 3        # solves spent on winning back a fight the money cost a run
_IN = {}


def bind(sections, graph, route, avail, supply):
    """Set once in the parent, before the solves fork. `sections` is the running module:
    run as a script, it isn't the one `import sections` gives."""
    global S
    S = sections
    _IN.update(graph=graph, route=route, avail=avail,
               supply=EC._tm_supply({k: v for k, v in supply.items() if v["obtainable"]}))


def _bills(result, starter, six):
    """(the run as the guide will show it, its stone rows, its TM rows with `at`)."""
    run = copy.deepcopy(result)
    S.build_party_plans(run, _IN["avail"])
    # the Pokédex rows say which form a catcher has by then, and so what the balls cost
    S.keep_lists(run, _IN["avail"])
    S.price_dex_evos(run, _IN["avail"], {C.line_root(t) for t in six})
    S.annotate(run, _IN["route"], _IN["avail"], core=bool(six))
    run = {str(s): sec for s, sec in run.items()}
    return (run, *EC.bills(_IN["graph"], _IN["route"], _IN["supply"], starter, run, six))


_MOVE = {m["name"]: k for k, m in E.MOVES.items()}
_SPECIES = {v["name"]: k for k, v in E.SPECIES.items()}

def _unpaid(rows):
    """[(line, move, stage)] of the copies the run teaches but doesn't buy: ones the money
    doesn't reach, and ones no planned battle uses. A row's copies cost the same and are
    bought in the order of `teaches`."""
    out = []
    for r in rows:
        paid = sum(a[2] for a in r["at"] if a[-1] == EC.BUY)
        out += [(C.line_root(_SPECIES[n]), _MOVE[r["what"]], r["stage"]) for n in r["teaches"][paid:]]
    return out


def _taught(run):
    """{(line, move): [sections]} where the run teaches a move a shop sells by then."""
    known, out = {}, collections.defaultdict(list)
    for st in sorted(int(s) for s, sec in run.items() if sec):
        for t in run[str(st)]["team"]:
            line = C.line_root(t["species"])
            for m in t["moves"]:
                mv = _MOVE[m["name"]]
                if m["src"].startswith("TM") and mv not in known.get(line, ()) and O.sold(mv, st):
                    out[line, mv].append(st)
            known[line] = {_MOVE[m["name"]] for m in t["moves"]}
    return out


def _last_use(run):
    """{(line, move): the last section that throws it}."""
    out = {}
    for s, sec in run.items():
        for t in (sec or {}).get("team", []):
            for m in t["moves"]:
                if m["used"] or m.get("replayUse"):
                    key = C.line_root(t["species"]), _MOVE[m["name"]]
                    out[key] = max(out.get(key, 0), int(s))
    return out


def _best_first(left_out, uses):
    """`left_out`, what the League throws first, since that sets its level, then by rank."""
    return sorted(left_out, key=lambda k: (uses.get(k[:2]) != S.TAC.LEAGUE_STAGE, left_out[k], k))


def _fits(run, stones, starter, left_out, uses, store=None, lead=None):
    """[(line, move, section)]: the copies of `left_out` ({(line, move, section): rank})
    that the money left over still pays for, after everything the run already buys: what
    the League throws first, since that sets its level, then the best. One the money came
    too late for is bought for the first later section its line fights in. `store` is what
    the run may teach, where that is less than it does; `lead` is the copy to try first."""
    paid = EC.earned(_IN["graph"], _IN["route"], starter, run)
    fields = collections.defaultdict(list)
    for s in sorted(int(s) for s, sec in run.items() if sec):
        for t in run[str(s)]["team"]: fields[C.line_root(t["species"])].append(s)

    def bought(wanted):
        own = EC.tm_ledger(run, _IN["supply"], _IN["six"])[0]
        rows = [{"what": E.MOVES[mv]["name"], "stage": st, "rank": [(EC.UNUSED - 1, 1 + n)],
                 "yen": _IN["supply"][E.MOVES[mv]["name"]]["yen"]} for n, (_l, mv, st) in enumerate(wanted)]
        EC.place_purchases([dict(r) for r in stones], own + rows,
                           _IN["route"], paid, run)
        return all(a[-1] == EC.BUY for r in rows for a in r["at"])
    taught, out = _taught(run) if store is None else store, []
    have = {k for k, v in taught.items() if v}
    for line, mv, st in sorted(_best_first(left_out, uses), key=lambda k: k != lead):
        if (line, mv) in have: continue
        at = next((s for s in fields[line] if s >= st and bought(out + [(line, mv, s)])), None)
        if at:
            out.append((line, mv, at)); have.add((line, mv))
    return out


def _priced(result, starter, six, label):
    """(the run as the guide shows it, stone rows, TM rows, unpaid copies, {unpaid copy:
    rank} of those worth offering back)."""
    run, stones, tms = _bills(result, starter, six)
    ranks = {(C.line_root(_SPECIES[n]), _MOVE[r["what"]], r["stage"]): k
             for r in EC.tm_ledger(run, _IN["supply"], six)[0]
             for n, k in zip(r["teaches"], r["rank"])}
    unpaid = _unpaid(tms)
    if any(a[-1] != EC.BUY for r in stones for a in r["at"]):
        raise SystemExit(f"{label}: the run can't pay for its evolution stones")
    # a copy no planned battle uses is never bought (economy lists it as optional): it
    # goes, and isn't offered back for the money left
    return run, stones, tms, unpaid, {k: ranks[k] for k in unpaid if ranks[k][0] != EC.UNUSED}


def _rounds(solve, label, starter, six, result, left_out, uses, first_round=False, p=None):
    """Solve again with only the copies paid for until none goes unpaid. -> (result,
    priced, rounds), or None past MAX_ROUNDS when `first_round` is False (a try that
    may fail); the first settle of a run stops the build there. `p` is `result` priced."""
    p, rounds = p or _priced(result, starter, six, label), 0
    again = first_round and any(len(v) > 1 for v in _taught(p[0]).values())  # a second copy to save
    while p[3] or (again and not rounds):
        rounds += 1
        if rounds > MAX_ROUNDS:
            if not first_round: return None
            raise SystemExit(f"{label}: still over budget after {MAX_ROUNDS} solves: {p[3]}")
        run, stones, _tms, unpaid, ranks = p
        left_out.update(ranks)
        uses.update(_last_use(run))
        store = _taught(run)
        for line, mv, st in unpaid:
            if st in store[line, mv]: store[line, mv].remove(st)
        # too dear by then isn't too dear for good: let it wait for the money
        for line, mv, st in _fits(run, stones, starter, ranks, uses, store):
            store[line, mv].append(st)
        O.set_store(store, uses)
        result = solve()
        p = _priced(result, starter, six, label)
    return result, p, rounds


def _losses(result):
    """{section: fights lost}: foes left unanswered, and one more for a League whose
    real-roll replays clear under core.LEAGUE_RATE."""
    import core as K
    out = {}
    for s, sec in result.items():
        if not sec: continue
        rate = sec.get("clearRate") if int(s) == S.TAC.LEAGUE_STAGE else None
        out[int(s)] = sec.get("unanswered", 0) + (rate is not None and rate < K.LEAGUE_RATE)
    return out


def newly_lost(unbudgeted, result):
    """The sections the paid-for run loses more fights in than the run with every shop TM."""
    was, now = _losses(unbudgeted), _losses(result)
    return sorted(s for s, n in now.items() if n > was.get(s, 0))


def cut_used(unbudgeted, result, st):
    """[(line, move, yen)]: the shop copies the unbudgeted party fought section `st` with
    that the paid-for one doesn't have there, the most thrown first."""
    def fought(res):
        out = {}
        for t in (res.get(st) or res.get(str(st)) or {}).get("team", []):
            for m in t["moves"]:
                out[C.line_root(t["species"]), _MOVE[m["name"]]] = (m["used"] or 0) + m.get("replayUse", 0), m["src"]
        return out
    had, have = fought(unbudgeted), fought(result)
    cut = [(-n, line, mv) for (line, mv), (n, src) in had.items()
           if n and str(src).startswith("TM") and O.sold(mv, st) and (line, mv) not in have]
    return [(line, mv, _IN["supply"][E.MOVES[mv]["name"]]["yen"]) for _n, line, mv in sorted(cut)]


def _league(result):
    """A League to compare runs by, lower is better: missing the replay rate, then level."""
    import core as K
    sec = result.get(S.TAC.LEAGUE_STAGE) or {}
    rate = sec.get("clearRate")
    return (rate is not None and rate < K.LEAGUE_RATE), sec.get("level", 0)


def _rescue(solve, label, starter, six, unbudgeted, result, p, left_out, uses):
    """A run that loses fights its unbudgeted solve won tries paying first for a copy that
    solve fought the first such section with, letting what it displaces wait (RESCUE_TRIES
    of them, the most thrown first). A try is kept only if every copy is paid for by the
    guide's own ranking, it loses fewer fights, and its League is no worse.
    -> (result, priced, tries)."""
    lost = newly_lost(unbudgeted, result)
    if not lost: return result, p, 0
    st, base = lost[0], sum(_losses(result).values())
    best, tries = None, 0
    for line, mv, _yen in cut_used(unbudgeted, result, st)[:RESCUE_TRIES]:
        tries += 1
        store = collections.defaultdict(list, {k: list(v) for k, v in _taught(p[0]).items()})
        store[line, mv].append(st)
        EC.FIRST.clear(); EC.FIRST.add((line, E.MOVES[mv]["name"]))
        O.set_store(store, uses)
        try:
            got = _rounds(solve, label, starter, six, solve(), dict(left_out), dict(uses))
        finally:
            EC.FIRST.clear()
        if got is None: continue
        other = got[0]
        n = sum(_losses(other).values())
        w = n, S.run_cost(other)
        # (its price last: that is a whole ball plan, half a minute's work)
        if n >= base or _league(other) > _league(result) or best and w >= best[0]: continue
        q = _priced(other, starter, six, label)
        if not q[3]: best = w, other, q
    O.set_store(None)
    return (best[1], best[2], tries) if best else (result, p, tries)


def settle(solve, label, starter, six=()):
    """The run `solve()` gives once every shop TM in it is paid for. Its solves share what
    they have in common (sections.SOLVED)."""
    S.remember_sections(True)
    try: return _settle(solve, label, starter, six)
    finally: S.remember_sections(False)


def _settle(solve, label, starter, six):
    _IN["six"] = six
    O.set_store(None)
    # A run's ball plan is asked for on every budget round (economy.earned). What it
    # keeps are whole runs, looked up by identity: forget the last solve's here, where
    # each run's begins (one worker settles several core options in a row). sections.py's
    # reset_solve_caches is not the place: league_sets.py hashes that file.
    EC.BALLS.reset_caches()
    left_out, uses = {}, {}
    unbudgeted = result = solve()
    p = _priced(result, starter, six, label)
    first = sum(r["count"] for r in p[2])
    result, (run, stones, tms, _u, _r), rounds = _rounds(solve, label, starter, six, result,
                                                         left_out, uses, first_round=True, p=p)

    uses.update(_last_use(run))
    # The ranking prices a copy in the run that had them all, and the money may reach only
    # one of two: try the best set, then sets led by a copy not tried yet.
    def worth(x):
        return (x.get(S.TAC.LEAGUE_STAGE) or {}).get("level", 0), S.run_cost(x)
    base, taught, tried, best = worth(result), _taught(run), [], None
    for lead in [None, *_best_first(left_out, uses)]:
        if len(tried) == ADD_BACK_TRIES: break
        if lead and any(lead[:2] == k[:2] for back in tried for k in back): continue
        back = _fits(run, stones, starter, left_out, uses, lead=lead)
        if not back or back in tried or lead and lead[:2] != back[0][:2]: continue
        tried.append(back)
        store = collections.defaultdict(list, {k: list(v) for k, v in taught.items()})
        for line, mv, st in back: store[line, mv].append(st)
        O.set_store(store, uses)
        other = solve()
        w = worth(other)
        if w[0] > base[0] or w[1] > base[1] or best and w >= best[0]: continue     # no better
        p = _priced(other, starter, six, label)       # (last: it takes a whole ball plan)
        if not p[3]: best = w, other, p                # and paid for
    if best: result, (run, stones, tms) = best[1], best[2][:3]
    O.set_store(None)
    result, (run, stones, tms, _u, _r), rescues = _rescue(
        solve, label, starter, six, unbudgeted, result, (run, stones, tms, [], {}), left_out, uses)
    # what the money still costs the run, for verify.py to price: each copy must be one
    # the run couldn't have bought for that section
    for st in newly_lost(unbudgeted, result):
        result[st]["budgetLost"] = [{"line": line, "move": mv, "yen": yen}
                                    for line, mv, yen in cut_used(unbudgeted, result, st)]
    bill = sum(r["yen"] for r in stones + tms)
    left = sum(yen for _s, _i, yen in EC.earned(_IN["graph"], _IN["route"], starter, run)) - bill
    second = sum(len(v) - 1 for v in _taught(run).values())
    print(f"  budget {label}: {rounds} more solve(s), {first} -> {sum(r['count'] for r in tms)} copies"
          f" ({second} bought again), {len(tried)} sets tried again{', one kept' if best else ''},"
          f" {rescues} rescue(s), {len(newly_lost(unbudgeted, result))} section(s) lost to money,"
          f" ¥{bill:,} spent, ¥{left:,} left", flush=True)
    return result
