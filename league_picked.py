"""The League tab's rows for the sixes the player picked by hand (core.PICKED_SIXES).

The tab lists only each filter combination's SHOW_PER_COMBO lowest clears, so a six
the player chose there can drop out when a rerun finds lower ones, while the core
picker still offers it. This measures those sixes on their own, with league_sets.py's
own steps (1v1 screen, TM hand-out, full League simulation, real-roll replays), and
compact.py adds them to the listing. It is a separate step because league_sets.py is
in its own inputs hash: adding the sixes there would rerun ~3 hours a version to
place a row that takes seconds.

Usage:  LGMAX_VERSION=lg python3 league_picked.py
Writes data/league_picked_<v>.json: {starter: [row]}, rows as in league_sets_<v>.json
but with "pickedCombos" and "pickedModes" instead of "combos". Reuses its last result while its inputs
are unchanged (LGMAX_FORCE_LEAGUE=1 reruns).
"""
import hashlib, json, os
import core as K
import engine as E
import league_sets as LS
import sections as S


SOLO, TRADES = 1, 2      # pickedModes bits, read by the app


def picks_by_starter():
    """{starter: {six: modes}} for this version, modes a bitmask of the trading choices
    the core picker offers it under (SOLO, TRADES). PICKED_SIXES is per trading mode and
    the tab is not (trades are one of its filters), so the modes' picks are joined, once
    each; a row's own flags then say which filters it belongs under."""
    out = {}
    for starter in LS.STARTERS:
        modes = {}
        for trading, bit in ((False, SOLO), (True, TRADES)):
            for six in K.picked_sixes(starter, trading):
                key = tuple(sorted(six))
                modes[key] = modes.get(key, 0) | bit
        if modes: out[starter] = dict(sorted(modes.items()))
    return out


def combos_allowed(fl):
    """Bitmask of every filter combination (league_sets.COMBOS) whose rules a six with
    flags `fl` meets. Being picked waives the ranking, never a filter."""
    return sum(1 << idx for idx in LS.COMBOS if LS.in_combo(idx, fl))


def screen(six, mk, need):
    """(lowest level the six covers the League one on one, its TM hand-out), as
    league_sets.covers_at finds it; (None, {}) when it never does by LEVELS' end."""
    copies = LS.league_scarce()
    for lv in LS.LEVELS:
        plan = LS.assign_tms(six, lv, mk, need, copies)
        if plan is not None: return lv, plan
    return None, {}


def rows_for(picks):
    """{starter: [row]}: each picked six measured as league_sets.py measures its own."""
    LS.setup()
    avail, foes = S._AVAIL_TABLE, LS.league_foes()
    table = LS.fight_table(sorted({t for sixes in picks.values() for six in sixes for t in six}))
    mk, need = LS.masks(table, foes), LS.required(foes)
    jobs = []
    for starter, sixes in picks.items():
        for six in sixes:
            level, plan = screen(six, mk, need[starter])
            jobs.append((six, starter, level or LS.LEVELS[0],
                         LS.full_plan(six, plan, table, need[starter], foes), level))
    sims = LS.simulate([job[:4] for job in jobs])
    out = {starter: [] for starter in picks}
    name = lambda t: E.SPECIES[t]["name"]
    for (six, starter, _lo, plan, level), (_six, clear, info) in zip(jobs, sims):
        fl = LS.flags(six, starter, avail)
        out[starter].append({
            "six": [name(t) for t in six], "species": list(six), "screenLevel": level,
            "margin": LS.margin(six, table, need[starter], foes, plan),
            "tms": {E.MOVES[mv]["name"]: [name(t) for t in holders] for mv, holders in plan.items()},
            "clearLevel": clear, **fl, **(info or {}), "pickedCombos": combos_allowed(fl),
            "pickedModes": picks[starter][six]})
    return out


def inputs_hash():
    """The listing's inputs (core.py, so PICKED_SIXES, is one of them) plus this file."""
    h = hashlib.sha256(LS.inputs_hash().encode())
    h.update(open(os.path.abspath(__file__), "rb").read())
    return h.hexdigest()


def out_path():
    return f"{S.OUT}/league_picked_{E.VERSION}.json"


def is_current(path, want):
    try:
        return json.load(open(path)).get("inputsHash") == want
    except (OSError, ValueError):
        return False


if __name__ == "__main__":
    path, want = out_path(), inputs_hash()
    if os.environ.get("LGMAX_FORCE_LEAGUE") != "1" and is_current(path, want):
        print(f"picked sixes: inputs unchanged, reusing {path}")
    else:
        picks = picks_by_starter()
        starters = rows_for(picks) if picks else {}
        json.dump({"version": E.VERSION, "inputsHash": want, "starters": starters},
                  open(path, "w"), indent=1)
        for starter, rows in starters.items():
            for r in rows:
                print(f"[{starter}] picked: L{r['clearLevel']}  {', '.join(r['six'])}  "
                      f"(wins {r.get('clearRate')}%, faints {r.get('faints')}, "
                      f"screen L{r['screenLevel']})", flush=True)
        print(f"picked sixes: {sum(map(len, starters.values()))} written to {path}")
