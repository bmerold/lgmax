#!/usr/bin/env python3
"""What the party in hand can really do to a wild Pokémon before the first ball.

The catch line used to assume an ideal ("at 1 HP + asleep") that needs False Swipe and
a sleep move nobody had. This module works it out per run from the party at the catch
stop: which member's move, used how many times, brings the wild Pokémon lowest with no
risk of fainting it, and whether somebody knows a move that puts it to sleep or
paralyses it. balls.py throws at the state this gives, so the ball count, the buys and
the money follow the same advice the page prints.

Safe means safe against the worst the game can roll (damage_rolls, engine.py):
  * the weakest specimen the encounter table can produce (its lowest level, IVs 0,
    either ability) hit by the strongest the member could be (IVs 31, a nature that
    helps the move, the Attack and Sp. Atk badge boosts on);
  * the top damage roll on every hit.
A critical hit (1 in 16 a hit, 1 in 8 for the high-crit moves, Cmd_critcalc) may still
faint it. In wild grass the next one is a few steps away; before a battle that can't be
had again (Snorlax, the birds: setwildbattle) the page says to save first. Allowing for
a critical hit instead would leave most catches unweakened, and a bird at full HP is
240 Poké Balls where two safe hits make it 120.
Both depend on the level the wild one turns up at, which the player sees before the
first move: so the advice is given per level the encounter table can roll (`levels`),
"Lv 4 or higher: Tackle once; lower: throw at full HP", and the throws are priced over
the table's own level odds (wild_levels) instead of at its weakest for all.
The HP it is left on is the typical case: an average specimen (IVs 15) of that level,
the mean roll.

A member may carry `top`: the highest level it could be at (one waiting in the PC
since it was caught is any level its own table gives). Safe is judged at `top`, the HP
left at `level`.

Not modeled, and kept out by leaving the moves out (PLAIN): moves that hit more than
once, charge or recharge, change a stat that the next hit reads, confuse, poison, burn
or trap (the wild Pokémon would faint itself between throws), and Super Fang. Poison
and burn are left out as statuses for the same reason. A status move is assumed to
land and to hold while the balls are thrown (sleep lasts 1-4 turns, so a long catch
may need it again); it is skipped where the wild Pokémon's type or ability refuses it.
What the wild Pokémon does back is modeled only for a Pokémon fetched from the PC
(inhand.py: it must outlast a hit); EVs and a member still in an earlier form than
the section fields are not. One member uses one move: no mixed sequences.
"""
import collections, functools, re
import abilities as A
import capture as CAP
import constraints as C
import engine as E

MAX_HITS = 4            # every hit is a turn the wild Pokémon answers
# Damaging effects (data/moves.json `effect`, from src/data/battle_moves.h) that do
# their damage and nothing the next hit or the wait between throws depends on.
PLAIN = frozenset({
    "HIT", "ABSORB", "ACCURACY_DOWN_HIT", "ALWAYS_HIT", "ATTACK_DOWN_HIT", "BRICK_BREAK",
    "DRAGON_RAGE", "SONICBOOM", "LEVEL_DAMAGE", "FALSE_SWIPE", "FLINCH_HIT",
    "HIGH_CRITICAL", "PARALYZE_HIT", "FREEZE_HIT", "SPEED_DOWN_HIT",
    "SPECIAL_ATTACK_DOWN_HIT", "QUICK_ATTACK", "PAY_DAY", "RAPID_SPIN", "KNOCK_OFF",
    "THIEF", "VITAL_THROW", "SKY_UPPERCUT", "GUST", "EARTHQUAKE"})
# status moves by effect -> the status capture.STATUS_MULT prices
# Yawn (EFFECT_YAWN: STATUS3_YAWN, asleep at the end of the next turn,
# src/battle_util.c) is a sleep move against a wild Pokémon, which can't switch out
STATUS = {"SLEEP": "sleep", "PARALYZE": "paralysis", "YAWN": "sleep"}

_MOVE = {v["name"]: k for k, v in E.MOVES.items()}
_NAME = {v["name"]: k for k, v in E.SPECIES.items()}
# a nature that raises the stat a move reads (NATURE_TABLE, engine.py): Adamant, Modest
_BOOST = {True: E.NATURE_NAMES.index("Adamant"), False: E.NATURE_NAMES.index("Modest")}
_BADGES = {"atk": True, "spatk": True}


def _specimens(sp, level, iv):
    """One wild specimen per ability the species can roll."""
    return [E.make_mon(sp, level, ivs_flat=iv, moves=[], ability=ab)
            for ab in dict.fromkeys(a for a in E.SPECIES[sp]["abilities"] if a and a != "NONE")
            ] or [E.make_mon(sp, level, ivs_flat=iv, moves=[])]


def _safe_hits(member, move, weakest):
    """The most uses of `move` that cannot faint any of the weakest specimens."""
    if E.MOVES[move]["effect"] == "FALSE_SWIPE": return MAX_HITS     # leaves 1 HP (Cmd_adjustnormaldamage)
    physical = E.move_type_for(member, move) in E.PHYSICAL_TYPES
    top = E.make_mon(member["species"], member.get("top", member["level"]), ivs_flat=31, nature=_BOOST[physical],
                     moves=member["moves"])
    n = MAX_HITS
    for w in weakest:
        hit = max(E.damage_rolls(top, w, move, badges=_BADGES))
        if hit <= 0: return 0
        n = min(n, (w["stats"]["hp"] - 1) // hit)
    return max(0, n)


def _left(member, move, typical, hits):
    """HP fraction a typical specimen is left on after `hits` mean rolls."""
    rolls = E.damage_rolls(member, typical, move, badges=_BADGES)
    hp = typical["stats"]["hp"]
    return max(1, hp - hits * sum(rolls) / len(rolls)) / hp


def _status_moves(party, wild):
    """[(status, member name, move name)] the party can put on any specimen."""
    out = []
    for m in party:
        for mv in m["moves"]:
            st = STATUS.get(E.MOVES[mv]["effect"])
            if not st: continue
            if any(A.immune_to_status(w["ability"], st) for w in wild): continue
            # Thunder Wave on a Ground type: the status scripts run the type check
            if E.type_mult(E.MOVES[mv]["type"], wild[0]["types"]) == 0: continue
            out.append((st, m["name"], E.MOVES[mv]["name"]))
    return out


@functools.lru_cache(maxsize=None)
def _hit_plans(species, level, top, moves, wild, levels):
    """((move name, ((hits, HP fraction left) per level of `levels`)), ...): every way
    one member can weaken a wild `wild` with one move, used up to k times where that is
    safe. Cached: the same member meets the same wild Pokémon in many runs."""
    m = {"species": species, "level": level, "top": top, "moves": list(moves)}
    me = E.make_mon(species, level, moves=list(moves))
    weakest = [_specimens(wild, l, 0) for l in levels]
    typical = [_specimens(wild, l, 15)[0] for l in levels]
    out = []
    for mv in moves:
        if E.MOVES[mv]["effect"] not in PLAIN: continue
        safe = [_safe_hits(m, mv, w) for w in weakest]
        for k in range(1, max(safe) + 1):
            out.append((E.MOVES[mv]["name"], tuple(
                (min(k, n), _left(me, mv, t, min(k, n)) if n else 1.0) for n, t in zip(safe, typical))))
    return tuple(out)


def advise(species, levels, party):
    """The catch advice for one wild `species` (const) found at `levels` ([(level,
    share of the encounters)], wild_levels), from `party`: [{"species", "name", "level",
    "moves": [move consts](, "top")}]. -> {by, move, hits, hp, bands, dist, statusBy,
    statusMove, status}: who uses which move, and who adds which status ("none", and by
    None, where nobody can). `bands`: [[lowest level, hits, HP fraction left]], one per
    run of levels that take the same number of hits (0 hits: throw at full HP); `hits`
    is the most any level takes and `hp` the mean left over the encounters; `dist`:
    [(share, HP fraction)] for the ball count. The plan with the fewest expected Poké
    Ball throws wins; then the fewest hits, then no status move (each is a turn)."""
    rate = E.SPECIES[species]["catchRate"]
    lv = tuple(l for l, _ in levels)
    plans = [(None, None, tuple((0, 1.0) for _ in lv))]
    for m in party:
        plans += [(m["name"], mv, per) for mv, per in _hit_plans(
            m["species"], m["level"], m.get("top", m["level"]), tuple(m["moves"]), species, lv)]
    statuses = [("none", None, None)] + _status_moves(party, _specimens(species, lv[0], 0))
    def cost(option):
        (by, mv, per), (st, sby, smv) = option
        return (round(sum(p * CAP.expected_balls(rate, "Poke", hp, st) for (_, p), (_, hp) in zip(levels, per)), 3),
                max(k for k, _ in per), st != "none")
    (by, mv, per), (st, sby, smv) = min(((h, s) for h in plans for s in statuses), key=cost)
    bands = []
    for (l, p), (k, hp) in zip(levels, per):
        if bands and bands[-1][1] == k: bands[-1][3].append((p, hp))
        else: bands.append([l, k, 0, [(p, hp)]])
    for b in bands:
        b[2] = round(sum(p * hp for p, hp in b[3]) / sum(p for p, _ in b[3]), 3); del b[3]
    return {"by": by, "move": mv, "hits": max(k for k, _ in per),
            "hp": round(sum(p * hp for (_, p), (_, hp) in zip(levels, per)), 3), "bands": bands,
            "dist": [(p, hp) for (_, p), (_, hp) in zip(levels, per)],
            "statusBy": sby, "statusMove": smv, "status": st}


@functools.lru_cache(maxsize=1)
def _static_levels():
    import training_cost
    return training_cost._script_levels()       # setwildbattle SPECIES, level


_TABLE = {"grass/cave": "land_mons", "surfing": "water_mons"}

def wild_levels(step, name):
    """[(level, share)], lowest level first: the odds of each level the stop's encounter
    table has `name` at. A slot is rolled by its rate and its level evenly between its
    two ends (ChooseWildMonIndex_*, ChooseWildMonLevel, src/wild_encounter.c; the slots
    of the stop's method on its map, data/wild.json from src/data/wild_encounters.json).
    A scripted battle has the one level its script gives (setwildbattle in the map's
    scripts.inc)."""
    import balls
    sp = _NAME[name]
    method = re.search(r"\(([^()]*)\)$", step["what"])
    method = method[1] if method else ""
    odds = collections.Counter()
    for enc in E.WILD["encounters"] if step["kind"] == "catch" else []:
        if enc["version"] == E.EXCLUDE_VERSION or balls._folder(enc["map"]) != step["map"]: continue
        for table, tbl in enc["tables"].items():
            rod = E.WILD["fishingGroups"].get(method.replace(" ", "_")) if table == "fishing_mons" else None
            if table != _TABLE.get(method) and rod is None: continue
            for s in tbl["slots"]:
                if s["species"] != sp or (rod is not None and s["slot"] not in rod): continue
                span = range(s["minLevel"], s["maxLevel"] + 1)
                for l in span: odds[l] += s["rate"] / len(span)
    if not odds: return [(_static_levels().get(sp, 5), 1.0)]
    total = sum(odds.values())
    return [(l, odds[l] / total) for l in sorted(odds)]
