"""Which way to fill a Pokédex entry that a level-up evolution gives: raise the earlier form
to it, or catch the evolved form itself, whichever takes the player less time.

An evolved form is usually in hand soonest by raising the first of its line, but soonest is
not quickest: a Fearow is 48 minutes of battles for a Spearow caught at 3 and two for a
quarter of Mt. Ember's grass (src/data/wild_encounters.json). It cuts the other way too: the
Safari Zone's Dragonair is one Super Rod bite in a hundred, and the Dratini beside it
evolves at 30.

The route asks this once a version (tour.harvest), before any run is solved, so the grind is
priced as training_cost prices it, alone, from the level the line is caught at. Nothing here
changes what a party may field: a run that raises the line for its fights still does, and
its row in the Pokédex list costs nothing (sections.grows_free).
"""
import functools
import engine as E
import progression as P
import training as T
import training_cost as TC
import walking as WK

# What a catch takes besides finding it: the weakening, the balls and the naming screen. The
# real plan is balls.py's, made per run once the route exists.
CATCH_SEC = 60.0


def find_seconds(method, rate):
    """The time to the next wild battle, by how the Pokémon is met."""
    if "rod" in method: return T._fish_seconds(method)
    return (WK.steps_per_encounter(rate) or 0.0) * T.SEC_PER_STEP


def hunt_seconds(method, rate, share, detour_steps=0):
    """The time to meet and catch one that `share` of the battles here are, running from the
    rest, and to walk to ground the route doesn't cross."""
    met = (find_seconds(method, rate) + T.SEC_PER_FIGHT + T.SEC_PER_TURN) / max(share, 1e-6)
    return met + CATCH_SEC + detour_steps * T.SEC_PER_STEP


def pre_evolution(species):
    """(the form that levels into this one, the level it does), or None."""
    for frm, evos in E.EVOS.items():
        for ev in evos:
            if ev["to"] == species and ev["method"] == "LEVEL" and isinstance(ev["param"], int):
                return frm, P.evolve_level(frm, species, ev["param"])
    return None


@functools.lru_cache(maxsize=None)
def _avail():
    return P.full_availability()


def raise_seconds(species, caught_level=None):
    """The time to raise the form before `species` into it, None where no level does.
    `caught_level`: the level that form is caught at, where the caller knows. A line is one
    Pokémon raised up its chain, so a form that itself evolved starts at the level it did."""
    pre = pre_evolution(species)
    if not pre or pre[0] not in _avail(): return None
    frm, level = pre
    start = caught_level or TC.obtained_level(frm, _avail())
    before = pre_evolution(frm)
    if before and (_avail()[frm].get("kind") == "evolution"): start = max(start, before[1])
    # a LEVEL evolution is tried on gaining a level alone (GetEvolutionTargetSpecies,
    # src/pokemon.c), so one caught past its level still needs the next
    return TC.grind_seconds(frm, start, max(level, start + 1), _avail())
