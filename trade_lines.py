"""Where the guide tells the player to make a trade evolution.

A Haunter evolves as it arrives in another game (EVO_MODE_TRADE, src/trade_scene.c), so the
player trades it away and back upstairs in a Pokémon Center (CableClub_EventScript_TradeCenter,
data/scripts/cable_club.inc). The party strip just called it Gengar from the section that
fields it, and no line said to do anything. playthrough.Player, who follows the page's own
lines, knows the PC at which it is in the party and the new name is next used; this turns that
into the page's line. It is an annotation made after the solve, like train_stops.py.

One the section still has to raise can't be traded at that PC: a Machop entering section 19 at
Lv 16 becomes a Machoke only at 28. Its line goes on the Train stop that raises it, with the
level, and names the last town with a PC the walk came through. And one fielded with no PC
since its catch sends the player back to that town: a FireRed core catches its Haunter on Pokémon
Tower's top floor and fields a Gengar two stops later.
"""
import constraints as C
import engine as E
import progression as P
import strip


def level_for(caught, before, names):
    """The level one caught as `caught` evolves into `before` at, or 0 where no level does it."""
    def climb(sp):
        if sp == names[before]: return 0
        for ev in E.EVOS.get(sp, []):
            rest = climb(ev["to"])
            if rest is not None: return max(rest, P.evolve_level(sp, ev["to"], ev["param"]) if ev["method"] == "LEVEL" else 0)
    return climb(names[caught]) or 0


def rows(trades, sec, row, steps, stage, at, pc_on_walk, names):
    """[(packed stop, town, name before, name after, level or 0, when)], `when`: 0 before the
    walk's PC visit / 1 it only comes out on that visit / 2 the player has to go back to the
    town, no PC lying between its catch and the fight. `trades`: the section's, of
    playthrough.Player; `steps`: the route's by section; `at`: the packed stop of each step here."""
    rt, out = [x for leg in row["legs"] for x in leg["rt"]], []
    grinds = [(k, sec["training"][x[18][0]]) for k, x in enumerate(rt) if x[18]]
    def behind(stop):       # the last town with a PC on the walk so far
        return strip._last_town([x for s in sorted(steps) if s < stage for x in steps[s]]
                                + [x for k, x in zip(at, steps[stage]) if k < stop], pc_on_walk)
    for step, town, when, caught, before, after in trades:
        need, stop = level_for(caught, before, names), at[step]
        own = [(k, e) for k, e in grinds if C.line_root(e["species"]) == C.line_root(names[after])]
        raised = next((k for k, e in own if e["from"] < need <= e["to"]), None)
        if raised is not None:
            out.append((raised, rt[raised][18][2] or behind(raised), before, after, need, 0)); continue
        if when == 2: town = behind(stop)
        # a grind in that very town, made ahead of the step, already goes by the new name
        else: stop = next((k for k, _ in own if k < stop and rt[k][2].startswith(town)), stop)
        out.append((stop, town, before, after, 0, when))
    return out
