"""Where each billed grind goes in the walk, and where to make it.

A section's `training` rows say who has to be ground up and by how much
(training_cost.Roster for the maximalist party, core.FightLevels for a core six), but
the walk never had a step for it: a LeafGreen Squirtle run reached the Route 22 rival
at L9 where the core plan had L11. This module turns each row into a "Train" stop.
It is an annotation made after the solve (compact.py packs it, verify.py re-derives
it): it reads the solved section and never changes a party, a level or a battle.

  * When. A core row that names the fight it is needed before (`before`, the grind
    core.FightLevels makes partway through a section) goes just before that fight.
    Every other row goes before the first battle its Pokemon is sent into: the solver
    fights that battle at the trained level, so the grind cannot come later. Where
    that battle is wild grass on the way to a trainer, the stop goes ahead of the
    whole stretch of walk, right after the trainer before it. And only where the
    Pokemon is in the party (`insert`): a catch may wait in the PC, and a section
    may open with the swap that fetches its fighter.
  * Where. The grind simulator's journey itinerary (data/training_<v>.json, the one
    training_cost prices the row from) names the best area per level, but it gates
    areas by the level-to-stage proxy (training.stage_for_level), and a core six
    runs ahead of that curve. So an area is named only if the player has it behind
    them (`behind`, compact.py's rule); for a level whose area is still ahead, the
    stop keeps the last area that is not.
"""
import constraints as C
import training_cost as TC
import engine as E

GRIND_MODE, GRIND_TM = TC.GRIND_MODE, TC.GRIND_TM     # the itinerary the bill was priced from
KIND = "train"


def _is_fight(l):
    """A log row the route has a trainer stop for. Wild rows are the walk between
    stops, and a scripted battle (the Ghost Marowak) is a stop of its own kind."""
    return l["kind"] not in ("wild", "scripted")


def _fights_before(log, row):
    """How many trainer fights the section has had when log row `row` starts."""
    return sum(1 for l in log[:row] if _is_fight(l))


_BY_NAME = {}
def _sent(step):
    """The species a log step sends out, or None for a foe with no answer. A wild
    step names it only by its display name."""
    if not _BY_NAME: _BY_NAME.update({v["name"]: k for k, v in E.SPECIES.items()})
    return step.get("bySpecies") or _BY_NAME.get(step.get("by"))


def place(sec, entry):
    """(fight, early, needed) for one training row: the stop goes before the section's
    `fight`-th trainer fight (0-based; the section's fight count if none follows).
    `early`: it is needed for wild battles on the way there, so it goes ahead of that
    walk, straight after fight `fight - 1`. `needed`: the first trainer fight the
    Pokemon is sent into, which the stop cannot come after, or None where it fights
    no trainer here."""
    log = sec["log"]
    root = C.line_root(entry["species"])
    used = [i for i, l in enumerate(log)
            if any(_sent(x) and C.line_root(_sent(x)) == root for x in l["steps"])]
    needed = next((_fights_before(log, i) for i in used if _is_fight(log[i])), None)
    if entry.get("before"):
        row = next((i for i, l in enumerate(log) if l["id"] == entry["before"]), None)
        if row is not None: return _fights_before(log, row), False, _fights_before(log, row)
    if used: return _fights_before(log, used[0]), not _is_fight(log[used[0]]), needed
    # in the party but never sent out (it carries an HM, or is kept for a later
    # section): the bill is owed before the section's fights, once it is along
    return 0, False, None


def places(sec):
    """[(training row index, fight, early, needed)] for a section, in row order."""
    return [(i, *place(sec, e)) for i, e in enumerate(sec.get("training") or [])]


def _segment_at(species, level, itineraries):
    """The itinerary segment `species` gains `level` -> level + 1 in, read the way
    training_cost._level_value prices it: its own table, else its pre-evolution's."""
    sp = species
    while sp:
        segs = ((itineraries.get(E.SPECIES[sp]["name"]) or {}).get(GRIND_MODE) or {}).get(GRIND_TM) or []
        hit = next((s for s in segs if s["from"] <= level <= s["to"]), None)
        if hit: return hit, segs
        sp = TC._pre_evo(sp)
    own = ((itineraries.get(E.SPECIES[species]["name"]) or {}).get(GRIND_MODE) or {}).get(GRIND_TM) or []
    return None, own


def areas(entry, itineraries, behind):
    """[[area, method, fromLevel, toLevel], ...] covering the row's grind, in order.
    `behind(area, method)` says whether the player can already stand in that area.
    A level whose own area is still ahead (or that the itinerary skips: it starts at
    L5) takes the highest-level area of the itinerary that is behind, falling back to
    the lowest one above it; [] where the itinerary names none the player has."""
    out = []
    # (the last levels may be Rare Candies: nothing is ground for those)
    for lv in range(int(entry["from"]), int(entry["to"]) - entry.get("candies", 0)):
        seg, segs = _segment_at(entry["species"], lv, itineraries)
        if not (seg and behind(seg["area"], seg["method"])):
            ok = [s for s in segs if behind(s["area"], s["method"])]
            below = [s for s in ok if s["from"] <= lv]
            seg = below[-1] if below else ok[0] if ok else None
        if seg is None: continue
        if out and out[-1][:2] == [seg["area"], seg["method"]] and out[-1][3] == lv:
            out[-1][3] = lv + 1
        else:
            out.append([seg["area"], seg["method"], lv, lv + 1])
    return out


def what(entry):
    """The stop's name. With where it stands this is its tick's identity (the page's
    stopKey), so it must not change with anything but the row itself."""
    return f"Train {entry['name']} to Lv {entry['to']}"


def insert(legs, sec, make, steps, held=None):
    """Put the section's Train stops into `legs` (one list of stops per leg, in walk
    order), in place. `steps`: the section's route steps, the same objects the legs
    hold. `make(row index, entry, stops before it in the section, the stop after it or
    None, town)` builds the stop.

    `held`: who is in the party at each step, by the page's own party lines
    (playthrough.Player.held): one (line roots along as the walk to the step sets off,
    {root: town of the PC it comes out at on that walk}) per step, and one more for the
    section's end. Nobody trains a Pokemon that is in the PC: a Safari Zone Kangaskhan
    caught with six along waits there for thirteen stops, and a section may open with
    the swap that fetches its fighter. So the stop goes to the first step from its own
    on, and no later than the fight that needs it, that the Pokemon sets off for; where
    there is none, to the first one whose walk passes the PC it comes out at, and the
    stop then says to make the grind after that PC (`town`). Without `held` (the first
    packing pass, before the party lines exist) it stays at its own step.

    A stop before a fight also goes before the heals that directly precede it in the
    same leg, while the Pokemon is along there: grind, heal, then fight."""
    n, order = len(steps), {id(s): i for i, s in enumerate(steps)}
    trainers = [i for i, s in enumerate(steps) if s["kind"] == "trainer"]
    at = {order[id(s)]: (li, si) for li, stops in enumerate(legs)
          for si, s in enumerate(stops) if id(s) in order}
    todo = []
    for i, fight, early, needed in places(sec) if legs else []:
        root = C.line_root(sec["training"][i]["species"])
        along = lambda k: held is None or root in held[k][0]
        first = trainers[fight] if not early and fight < len(trainers) \
            else trainers[min(fight, len(trainers)) - 1] + 1 if fight and trainers else 0
        last = trainers[needed] if needed is not None and needed < len(trainers) else n
        span = range(first, max(first, last) + 1)
        step = next((k for k in span if along(k)), None)
        town = None
        if step is None:
            step = next((k for k in span if root in held[k][1]), first)
            town = held[step][1].get(root)
        li, si = at.get(step, (len(legs) - 1, len(legs[-1])))
        while (not early and town is None and si and legs[li][si - 1]["kind"] == "heal"
               and along(order.get(id(legs[li][si - 1]), step))):
            si -= 1
        todo.append((li, si, i, town))
    # back to front, so an insertion never moves a place still to be filled; rows
    # that share a place keep their order
    for li, si, i, town in sorted(todo, key=lambda t: (-t[0], -t[1], -t[2])):
        before = [s for stops in legs[:li] for s in stops] + legs[li][:si]
        after = next((s for stops in [legs[li][si:]] + legs[li + 1:] for s in stops), None)
        legs[li].insert(si, make(i, sec["training"][i], before, after, town))
    return legs
