"""Running from a wild battle: how sure it is, and what holds a Pokémon there.

The guide runs from every wild battle of a walk that isn't a catch, so none of them is counted
on for experience: where a section can't be cleared at the level the trainers' experience
gives, a grind is planned and billed (sections.TC, core.py). One as fast as the wild Pokémon,
or faster, always gets away; a slower one by Speed, surer for the next few tries (TryRunFromBattle,
src/battle_main.c), and the wild one moves after a try that fails. The Speeds are the plain
ones: a badge boosts Speed only in the order of moves (GetWhoStrikesFirst). What holds
somebody there (IsRunningFromBattleImpossible): an ability of the wild one, and a move it gets to
use after a try that fails (Wrap and its like, Mean Look). Which of its species' two abilities
the player's own has isn't known, so Run Away counts only where it is the one it can have.
"""
import engine as E

RUN_ROLL = 256      # Random() & 0xFF
SURER = 30          # runTries * 30
TRIES = 24          # tries looked at: hardly any battle lasts as long
# STATUS2_WRAPPED_TURN((Random() & 3) + 3), counted down from the end of the turn it lands
# (src/battle_util.c), so it can't run for one turn less; 1/16 of its HP each
BOUND = (2, 5)
BOUND_CHIP = 16


def _abilities(species): return {a for a in E.SPECIES[species]["abilities"] if a and a != "NONE"}


def runs_away(mon): return _abilities(mon["species"]) == {"RUN_AWAY"}


def tries(mon, foe):
    """[chance of each try to get away]: one sure try, or the first `TRIES`. speedVar is a u8, so
    it climbs with every try that fails until it passes 255 and starts again near 0."""
    mine, its = mon["stats"]["speed"], foe["stats"]["speed"]
    if runs_away(mon) or mine >= its: return [1.0]
    return [(mine * 128 // its + SURER * n) % RUN_ROLL / RUN_ROLL for n in range(TRIES)]


def fails(mon, foe):
    """How many tries fail, on average: as many turns the wild one has."""
    stay, total = 1.0, 0.0
    for p in tries(mon, foe): stay *= 1 - p; total += stay
    return total


def traps(mon, foe):
    """(how often a turn of a wild Pokémon binds it for some turns, how often for the battle):
    a trapping move, picked as likely as any of its others, that lands. Wrap and its like do
    nothing to a type they can't touch; Mean Look asks for no type."""
    if runs_away(mon) or not foe["moves"]: return 0.0, 0.0
    def lands(effect):
        got = [E.MOVES[mv] for mv in foe["moves"] if E.MOVES[mv]["effect"] == effect]
        return sum((m["accuracy"] or 100) / 100 for m in got
                   if effect == "MEAN_LOOK" or E.type_mult(m["type"], mon["types"])
                   and (m["type"], mon["ability"]) != ("GROUND", "LEVITATE")) / len(foe["moves"])
    return lands("TRAP"), lands("MEAN_LOOK")


def held(mon, species):
    """The share of a wild species' specimens that `mon` can't run from: a personality's last
    bit picks the ability (GetAbilityBySpecies)."""
    if runs_away(mon): return 0.0
    holds = {"SHADOW_TAG": True, "ARENA_TRAP": mon["ability"] != "LEVITATE" and "FLYING" not in mon["types"],
             "MAGNET_PULL": "STEEL" in mon["types"]}
    kinds = _abilities(species)
    return sum(holds.get(a, False) for a in kinds) / max(1, len(kinds))
