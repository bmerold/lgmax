"""Prof. Oak's aides: how many caught species each one asks for, and how many the route
has by the time it reaches him.

Each aide counts the Pokédex's caught entries (GetPokedexCount in his map's scripts.inc)
and hands nothing over below his number, so a stop placed too early turns the player away.
"""
import functools, os, re
import engine as E
import standin

# the number is an .equ in the aide's own script: SEEN in Route 2's name for it and OWNED
# in Route 10's, but all five compare the caught count (VAR_0x8006)
_NEEDED = re.compile(r"\.equ REQUIRED_(?:CAUGHT|SEEN|OWNED)_MONS, (\d+)")


@functools.lru_cache(maxsize=None)
def species_needed(map_name):
    """Caught species the aide on this map asks for, or None where there is no aide."""
    path = f"{E.REPO}/data/maps/{map_name}/scripts.inc"
    m = _NEEDED.search(open(path).read()) if os.path.exists(path) else None
    return int(m.group(1)) if m else None


def is_aide(step):
    """Is this route step the aide's hand-over (not another stop on his floor)?"""
    return "Oak's aide" in (step.get("what") or "") and species_needed(step["map"]) is not None


def caught_at(step, names):
    """Species a route step registers: what it catches or is given, and a trade's
    give-away, which had to be caught too."""
    return standin.received(step, names) | {n for n, _ in standin.species_of(step) if n in names}


def species_caught(route, names, map_name):
    """How many species the route alone has registered when it reaches the aide on this
    map: the starter, each catch stop, gift and in-game trade. The same for every run;
    evolutions come on top and differ. None when the route has no such stop."""
    seen = set()
    for step in (s for st in route["stages"] for s in st["steps"]):
        if step["map"] == map_name and is_aide(step): return 1 + len(seen)
        seen |= caught_at(step, names)
    return None


def species_grown(run, stage, avail):
    """Species one run has registered before `stage` by raising its party: each form it
    has fielded and the ones that form evolved from, down to the one it was caught as.
    An evolution is a new caught entry (src/evolution_scene.c)."""
    out = set()
    for s, sec in run.items():
        if not sec or int(s) >= stage: continue
        for m in sec["team"]:
            sp = m["species"]
            while sp:
                out.add(E.SPECIES[sp]["name"])
                rec = avail.get(sp) or {}
                sp = rec.get("from") if rec.get("kind") == "evolution" else None
    return out


def caught_in_run(run, starter, route, names, avail, map_name):
    """How many species one run has registered when it reaches the aide on this map."""
    seen = {starter}
    for st in route["stages"]:
        for step in st["steps"]:
            if step["map"] == map_name and is_aide(step):
                return len(seen | species_grown(run, st["stage"], avail))
            seen |= caught_at(step, names)
    return None
