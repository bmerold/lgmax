"""What it costs to change party where the route passes no PC -- the walk back to one.

The party can only change at a PC: a Pokemon that isn't one of the six sits in Bill's
storage system, which is used from the computer in a Pokemon Center (a tile with the PC
metatile behavior runs EventScript_PC: GetInteractedMetatileScript,
src/field_control_avatar.c, and data/scripts/pc.inc). The guide makes each section's
party change at the first PC the section's walk passes (strip.swap_at, ON_THE_WAY). When
somebody who has to come out of the PC is needed before that -- sent into a trainer fight,
or carrying a field move the walk uses -- the player has to go back to the last town
first (GO_BACK). Victory Road is the clearest case: the walk enters it from Route 23 and
passes no PC until the Indigo Plateau, so every newcomer to its party costs the walk from
Viridian City again.

This module prices that walk in the solver's currency, turns, so a section's party is
chosen knowing it (sections.Objective). It is strip.swap_at's rule, read before the
section is solved; like the training bill it only ranks parties, and nothing in the
guide's wording depends on it.
"""
import collections

# A step of the walk in battle turns: the grind simulator's time model
# (training.SEC_PER_STEP = 0.28 s a tile at running speed, SEC_PER_TURN = 5 s a turn with
# the battle scene off), which is how training.py already weighs a walk to a Pokemon
# Center against the turns of a fight. Not imported: training.py does work at import.
# verify.py checks the two agree.
SEC_PER_STEP, SEC_PER_TURN = 0.28, 5.0
TURNS_PER_STEP = SEC_PER_STEP / SEC_PER_TURN

# turns: the walk's price. steps/town: the walk it stands for. fights: battle keys of
# the trainers the section meets before its first PC. moves: field moves used before it.
Detour = collections.namedtuple("Detour", "turns steps town fights moves")


def last_pc(before, pc_on_walk):
    """(index, town) of the last of these route steps whose walk goes through a town with
    a PC (strip._last_town's rule: a route's own Center doesn't count, the walk may be on
    the wrong side of it), or None."""
    for i in range(len(before) - 1, -1, -1):
        step = before[i]
        for p in reversed(step["path"]):
            if p[0].startswith("Route"): continue
            pc = pc_on_walk({**step, "fly": None, "path": [p]})
            if pc: return i, pc[0]
    return None


def walk_back(before, pc_on_walk, flown):
    """(steps, town): the least the player walks to change party in the last town before
    a section and be back where it starts, or None where no town came before. The way out
    again retraces the route's own steps since that town. The way there is the same walk
    until the route has flown (`flown`): after that Fly lands at the town's Pokemon
    Center (sMapFlyDestinations' heal locations, src/region_map.c), so only the way out
    is on foot."""
    at = last_pc(before, pc_on_walk)
    if at is None: return None
    out = sum(s.get("walk", 0) for s in before[at[0] + 1:])
    return (out if flown else 2 * out), at[1]


def detour(steps, before, pc_on_walk, battle_key, field_used, flown):
    """The Detour a section's party pays if it changes before the section's first PC, or
    None where that can't cost anything: no town came before, or the section starts at
    one. `steps` are the section's route steps, `before` every earlier one, in order;
    `field_used` is field_moves.used. A flight is left out: it lands at a PC, and where
    its carrier is the newcomer the guide walks to the town next door or flies from the
    last one (strip.swap_at's WALK_THERE), neither of which is this walk."""
    first = next(((i, pc[1]) for i, s in enumerate(steps) if (pc := pc_on_walk(s))), None)
    back = walk_back(before, pc_on_walk, flown)
    if back is None or not back[0]: return None
    fights, moves = set(), set()
    for i, s in enumerate(steps):
        if first and i > first[0]: break
        # a fight comes after the whole walk to it (strip.uses)
        if s.get("enc") and (not first or i < first[0]):
            fights.add(battle_key(s["enc"].split(":")[-1]))
        for mv, at in field_used(s).items():
            if not first or (i, at[0][0]) < first: moves.add(mv)
    if not (fights or moves): return None
    return Detour(round(back[0] * TURNS_PER_STEP, 1), back[0], back[1],
                  frozenset(fights), frozenset(moves))


def owed(d, stored, log, battle_key, line_root, carriers=None, seats=0):
    """Turns of walking a party owes: d.turns if more of the line roots `stored` (party
    members the last section didn't field) are needed before the section's first PC than
    the `seats` that section's party left free. Needed: sent into a trainer fight there
    (`log`: the section simulator's, who fought whom), or carrying a field move used
    there (`carriers`: move -> line root, once the HMs are placed). The free seats carry
    whoever is needed soonest (sections.build_party_plans fills them that way), so only
    the overflow is in the PC. The walk is made once however many come out."""
    if d is None or len(stored) <= seats: return 0.0
    early = {r for mv, r in (carriers or {}).items() if mv in d.moves and r in stored}
    for e in log:
        if battle_key(e["id"].split(":")[-1]) not in d.fights: continue
        early |= {r for st in e["steps"] if st.get("bySpecies")
                  for r in [line_root(st["bySpecies"])] if r in stored}
    return d.turns if len(early) > seats else 0.0
