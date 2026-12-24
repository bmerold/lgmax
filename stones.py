#!/usr/bin/env python3
"""Evolution stones: which ones a run has to buy, and where the others come from.

The Celadon Dept. Store sells the Fire, Water, Thunder and Leaf Stone
(data/maps/CeladonCity_DepartmentStore_4F/scripts.inc), but the route also finds two
of each: an item ball (data/scripts/item_ball_scripts.inc) and a hidden item
(data/maps/*/map.json). Using one spends it, and the evolved Pokémon keeps its form,
so a run needs one stone per stone evolution, the first time its parties field it.

A stone found in an earlier section is free. One found later can't help that party,
so it is bought. An evolution wanted only for the Pokédex has no fight to be ready
for, so it waits for the stones the parties leave over. Moon Stones aren't sold and
stay with the solver's own budget (sections.moon_budget).
"""
import re
import build_graph as G
import celadon
import constraints as C
import engine as E

STORE_STONES = ("ITEM_FIRE_STONE", "ITEM_WATER_STONE", "ITEM_THUNDER_STONE", "ITEM_LEAF_STONE")
# evolved form -> (what it evolves from, the stone)
STONE_EVOS = {ev["to"]: (src, ev["param"]) for src, evos in E.EVOS.items() for ev in evos
              if ev["method"] == "ITEM" and ev["param"] in STORE_STONES}
BUY_HINT = " (buy at Celadon)"      # how sections.dex_evolutions words a store stone
BOUGHT_HINT = " (bought at Celadon before this section)"     # its purchase is listed at that visit
TRIP_HINT = " (needs a trip to Celadon to buy it)"


def found(route):
    """{stone: [(stage, map)]} for every store stone the route picks up, in order."""
    names = {i[len("ITEM_"):].replace("_", " ").title(): i for i in STORE_STONES}
    out = {i: [] for i in STORE_STONES}
    for st in route["stages"]:
        for step in st["steps"]:
            if step["kind"] in ("item", "hidden") and step["what"] in names:
                out[names[step["what"]]].append((st["stage"], step["map"]))
    return out


def party_uses(run):
    """[(stage, species)]: each stone-evolved form, at the section that first fields it."""
    first = {}
    for stage in sorted(run, key=int):
        for t in (run[stage] or {}).get("team", []):
            if t["species"] in STONE_EVOS:
                first.setdefault(t["species"], int(stage))
    return sorted((st, sp) for sp, st in first.items())


TRADE = re.compile(r"Trade for .+? \(give (.+?)\)")


def trade_uses(run, route):
    """[(stage, step, species)]: each in-game trade that asks for a stone-evolved form
    (Raichu for the Electrode, src/data/ingame_trades.h) in a run whose parties seat that
    line. The player's own one is the plan's then, before the trade or after it, so one
    more is caught to hand over (spares.Run.giver), and it needs a stone of its own. A run
    that never seats the line hands over its Pokédex one, whose stone plan() counts.
    verify.py holds this to the spare catches the page really words."""
    by_name = {E.SPECIES[sp]["name"]: sp for sp in STONE_EVOS}
    seated = {C.line_root(m["species"]) for sec in run.values() if sec
              for k in ("team", "partyPlan") for m in sec.get(k, [])}
    return [(st["stage"], i, sp) for st in route["stages"] for i, step in enumerate(st["steps"])
            if (sp := (m := TRADE.match(step["what"])) and by_name.get(m[1])) and C.line_root(sp) in seated]


def plan(run, route):
    """(buys, free) for one run: buys is [(stage, species)], the stones to pay for;
    free is {species: (stage, map)}, the found stone each other evolution uses."""
    return _allot(run, route)[:2]


def trade_stones(run, route):
    """{(stage, step) of the trade: (species, (stage, map) of the found stone its spare
    uses, or None where the run has to buy one)}. Kept apart from plan(): the run's own
    Pokémon of that species has a stone there under the same name."""
    return _allot(run, route)[2]


def _allot(run, route):
    """(buys, free, trade stones): every stone the route finds goes to one evolution."""
    left, buys, free, trades = found(route), [], {}, {}
    uses = party_uses(run)
    for stage, sp in uses:
        spare = left[STONE_EVOS[sp][1]]
        if spare and spare[0][0] < stage:
            free[sp] = spare.pop(0)
        else:
            buys.append((stage, sp))
    # a spare evolved for a trade is handed over there, so it comes before the Pokédex's
    # own evolutions, which can wait for any later stone
    for stage, step, sp in trade_uses(run, route):
        spare = left[STONE_EVOS[sp][1]]
        trades[stage, step] = (sp, spare.pop(0) if spare and spare[0][0] < stage else None)
    # What the parties never field, by what it evolves from: one Pokémon, so several
    # targets (Eevee's) are a choice, already made if the party fields one of them.
    by_name = {E.SPECIES[sp]["name"]: sp for sp in STONE_EVOS}
    fielded, groups = {STONE_EVOS[sp][0] for _, sp in uses}, {}
    for stage in sorted(run, key=int):
        for r in (run[stage] or {}).get("dexEvos", []):
            sp = by_name.get(r["to"])
            if sp and STONE_EVOS[sp][0] not in fielded:
                groups.setdefault(STONE_EVOS[sp][0], []).append((int(stage), sp))
    # the choice goes last, so it takes whichever stone nothing else needs
    for opts in sorted(groups.values(), key=lambda o: (len(o), o)):
        spare = [(sp, left[STONE_EVOS[sp][1]]) for _, sp in opts if left[STONE_EVOS[sp][1]]]
        for sp, stones in spare:
            free[sp] = stones[0]
        if len(opts) == 1 and spare:
            spare[0][1].pop(0)
        elif not spare:
            buys.append(opts[0])
    return sorted(buys), free, trades


def seat_forms(run, route):
    """Rewrite each party plan's waiting seats (role "next") to the form really held: the
    pre-evolution until the stone is in hand, which is the section it is billed in, or
    the one after the route finds it. Fighters need no change: plan() buys for them."""
    buys, free = plan(run, route)
    ready = {**{sp: got + 1 for sp, (got, _) in free.items()}, **{sp: st for st, sp in buys}}
    for stage, sec in run.items():
        for m in (sec or {}).get("partyPlan", []):
            sp = m["species"]
            if sp in STONE_EVOS and int(stage) < ready[sp]:
                pre = STONE_EVOS[sp][0]
                m.update(species=pre, name=E.SPECIES[pre]["name"], becomes=m["name"])


def dex_rows(run, buys, free, route):
    """{stage: the run's Pokédex evolution rows}, with each stone evolution in the section
    where its stone is in hand: the one that buys it, or the one after the pickup, which
    the row then names. Eevee's options stay together, where the first of them is ready.
    A row in a section the route doesn't shop in says so."""
    by_name = {E.SPECIES[sp]["name"]: sp for sp in STONE_EVOS}
    stages = sorted(int(s) for s, sec in run.items() if sec)
    billed, found_at = {STONE_EVOS[sp][0]: st for st, sp in buys}, {}
    for sp, (got, _) in free.items():
        src = STONE_EVOS[sp][0]
        found_at[src] = min(got, found_at.get(src, got))
    out = {st: [] for st in stages}
    for st in stages:
        for r in run[str(st)].get("dexEvos", []):
            sp, at = by_name.get(r["to"]), st
            src = STONE_EVOS[sp][0] if sp else None
            if src in billed:
                at = billed[src]
            elif src in found_at:
                at = next((s for s in stages if s > found_at[src] and s >= st), st)
            if sp in free:
                got, mp = free[sp]           # a later option of the choice isn't in hand yet
                where = f" {'found' if got < at else 'you find later'} at {G.pretty_location(mp)}"
                r = {**r, "how": r["how"].replace("use a ", "use the ", 1).replace(BUY_HINT, where)}
            elif BUY_HINT in r["how"] and celadon.last_visit(route, at)[0] != at:
                r = {**r, "how": r["how"].replace(BUY_HINT, BOUGHT_HINT if (at, sp) in buys else TRIP_HINT)}
            out[at].append(r)
    return {st: sorted(rows, key=lambda r: r["to"]) for st, rows in out.items()}
