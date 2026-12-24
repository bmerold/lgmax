"""What it takes to evolve the spare an in-game trade asks for.

A trade takes the species it names and nothing else (the script compares the chosen
Pokémon's species with the trade's requestedSpecies, data/event_scripts.s,
EventScript_ChooseMonForInGameTrade; src/data/ingame_trades.h lists them), and some name an
evolved form: Nidorina or Nidorino, Slowbro or Golduck, Raichu. Where the player's own one
of that line is staying, spares.py has one more caught to hand over (a `tc` row), in the
form the route's grass or water has. This module prices the way from that catch to the form
asked for: the levels to its level-up evolution, and the stone a stone evolution takes
(stones.trade_stones says which one).

Like spares.py it only annotates a solved run. The spare never fights for the plan, so no
party, level or battle changes; its grind is the player's own time, shown with the trade.
"""
import functools, json, os, re
import engine as E
import training_cost as TC

METHOD = re.compile(r"\(([^()]+)\)$")
# how tour.py words each wild table of src/data/wild_encounters.json at a catch stop
TABLES = {"grass/cave": "land_mons", "surfing": "water_mons", "Rock Smash": "rock_smash_mons"}


def catch_level(step, species):
    """The highest level a catch stop's own table has `species` at, or None where the stop
    is no wild table (a gift, a static encounter). The top of the range, as
    training_cost.obtained_level takes it: the guide names no level to catch at."""
    m = METHOD.search(step["what"])
    if step["kind"] != "catch" or not m: return None
    map_id = json.load(open(f"{E.REPO}/data/maps/{step['map']}/map.json"))["id"]
    levels = []
    for enc in E.WILD["encounters"]:
        if enc["map"] != map_id or enc["version"] == E.EXCLUDE_VERSION: continue
        if m[1] in TABLES:
            slots = (enc["tables"].get(TABLES[m[1]]) or {}).get("slots", [])
        else:
            rod = E.WILD["fishingGroups"].get(m[1].replace(" ", "_"), [])
            slots = [x for x in (enc["tables"].get("fishing_mons") or {}).get("slots", []) if x["slot"] in rod]
        levels += [x["maxLevel"] for x in slots if x["species"] == species]
    return max(levels, default=None)


@functools.lru_cache(maxsize=None)
def _itineraries():
    """species name -> its grind segments, from the file training_cost prices the grind by."""
    path = os.path.join(TC.OUT, f"training_{E.VERSION}.json")
    if not os.path.exists(path): path = os.path.join(TC.OUT, "training.json")
    data = json.load(open(path)) if os.path.exists(path) else {"itineraries": {}}
    return {n: (m.get(TC.GRIND_MODE) or {}).get(TC.GRIND_TM) or [] for n, m in data["itineraries"].items()}


def grind_areas(species, frm, to):
    """The wild areas the itinerary grinds `species` in from level frm up to level to, in
    order: the segments training_cost.grind_turns prices. It lives here because
    training_cost.py is one of the League tab's inputs (league_sets.INPUT_MODULES), and
    this needs no three-hour rerun."""
    out = []
    for seg in _itineraries().get(E.SPECIES[species]["name"], []):
        if seg["from"] < to and seg["to"] >= frm and seg["area"] not in out: out.append(seg["area"])
    return out


def path(caught, asked):
    """The evolutions from the form caught up to the one asked for, first to last."""
    steps = []
    while asked != caught:
        frm = TC._pre_evo(asked)
        if frm is None: return []          # not below it in the line
        steps.insert(0, (frm, asked, next(e for e in E.EVOS[frm] if e["to"] == asked)))
        asked = frm
    return steps


def bill(caught, asked, level):
    """{from, to, turns, sec, areas, stones} for one spare caught at `level`: the levels its
    level-up evolutions take and the grind for them, and the stones of the others.

    A LEVEL evolution is only tried on gaining a level (GetEvolutionTargetSpecies,
    EVO_MODE_NORMAL, src/pokemon.c), so one caught at or past the level evolves a level
    later (training_cost.first_level_as). The level is the game's own
    (src/data/pokemon/evolution.h), not progression.evolve_level's: the timing plan holds
    the plan's Pokémon back for a move, and a spare that is handed over wants none."""
    out = {"from": level, "to": 0, "turns": 0.0, "sec": 0, "areas": [], "stones": []}
    reached = level
    for frm, to, ev in path(caught, asked):
        if ev["method"] == "LEVEL" and isinstance(ev["param"], int):
            target = max(ev["param"], reached + 1)
            out["turns"] += TC.grind_turns(frm, reached, target)
            out["sec"] += round(TC.grind_seconds(frm, reached, target))
            out["areas"] += [a for a in grind_areas(frm, reached, target) if a not in out["areas"]]
            out["to"] = reached = target
        elif ev["method"] == "ITEM":
            out["stones"].append(ev["param"])
    return out


def bills(tc_rows, step_of, level_of, names):
    """{(trade section, trade stop): bill} for the `tc` rows whose catch is not yet the
    form its trade asks for. `tc_rows`: (section, row) as spares.Run.write packs them, with
    names for strings; `step_of(section, stop)` the route step; `level_of(species)` the
    level a species is first held at, for a stop that is no wild table."""
    out = {}
    for s, (stop, name, give, _, ts, tstop) in tc_rows:
        if name == give: continue
        caught, asked = names[name], names[give]
        level = catch_level(step_of(s, stop), caught) or level_of(caught)
        out[ts, tstop] = {"caught": name, "form": give, **bill(caught, asked, level)}
    return out
