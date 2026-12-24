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
  * the top damage roll on every hit;
  * and, in a battle that can't be had again (Snorlax, the birds: setwildbattle), one
    critical hit among them (1 in 16 a hit, 1 in 8 for the high-crit moves,
    Cmd_critcalc: two in one catch is under 1%, and the player sees the bar after the
    first). In wild grass a critical hit may still faint it; the next one is a few
    steps away, and allowing for it would leave most early catches unweakened.
The HP it is left on is the typical case: an average specimen (IVs 15) at the table's
highest level, the mean roll. That is the fuller bar of the range, so the ball count
errs towards one ball too many.

Not modeled, and kept out by leaving the moves out (PLAIN): moves that hit more than
once, charge or recharge, change a stat that the next hit reads, confuse, poison, burn
or trap (the wild Pokémon would faint itself between throws), and Super Fang. Poison
and burn are left out as statuses for the same reason. A status move is assumed to
land and to hold while the balls are thrown (sleep lasts 1-4 turns, so a long catch
may need it again); it is skipped where the wild Pokémon's type or ability refuses it.
What the wild Pokémon does back, EVs, and a member still in an earlier form than the
section fields are not modeled either. One member uses one move: no mixed sequences.
"""
import functools, re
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
STATUS = {"SLEEP": "sleep", "PARALYZE": "paralysis"}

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


def _safe_hits(member, move, weakest, once):
    """The most uses of `move` that cannot faint any of the weakest specimens. `once`:
    the battle can't be had again, so one critical hit is allowed for too."""
    if E.MOVES[move]["effect"] == "FALSE_SWIPE": return MAX_HITS     # leaves 1 HP (Cmd_adjustnormaldamage)
    physical = E.move_type_for(member, move) in E.PHYSICAL_TYPES
    top = E.make_mon(member["species"], member["level"], ivs_flat=31, nature=_BOOST[physical],
                     moves=member["moves"])
    n = MAX_HITS
    for w in weakest:
        hit = max(E.damage_rolls(top, w, move, badges=_BADGES))
        crit = max(E.damage_rolls(top, w, move, crit=True, badges=_BADGES)) \
            if once and E.crit_chance(move, w["ability"]) else hit
        if hit <= 0: return 0
        n = min(n, (w["stats"]["hp"] - 1 - crit) // hit + 1 if crit < w["stats"]["hp"] else 0)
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


def advise(species, lo, hi, party, once=False):
    """The catch advice for one wild `species` (const) found at levels lo..hi, from
    `party`: [{"species", "name", "level", "moves": [move consts]}]. -> {by, move, hits,
    hp, statusBy, statusMove, status}: who uses which move how often, the HP fraction
    that leaves, and who adds which status ("none", and by None, where nobody can; hp
    1.0 and hits 0 where no move is safe). The state with the fewest expected Poké Ball throws wins; then
    the fewest hits, then no status move (each is a turn)."""
    rate = E.SPECIES[species]["catchRate"]
    weakest, typical = _specimens(species, lo, 0), _specimens(species, hi, 15)[0]
    hits = [(None, None, 0, 1.0)]
    for m in party:
        me = E.make_mon(m["species"], m["level"], moves=m["moves"])
        for mv in m["moves"]:
            if E.MOVES[mv]["effect"] not in PLAIN: continue
            n = _safe_hits(m, mv, weakest, once)
            for k in range(1, n + 1):
                hits.append((m["name"], E.MOVES[mv]["name"], k, _left(me, mv, typical, k)))
    statuses = [("none", None, None)] + _status_moves(party, weakest)
    def cost(option):
        (by, mv, k, hp), (st, sby, smv) = option
        return (round(CAP.expected_balls(rate, "Poke", hp, st), 3), k, st != "none")
    (by, mv, k, hp), (st, sby, smv) = min(((h, s) for h in hits for s in statuses), key=cost)
    return {"by": by, "move": mv, "hits": k, "hp": round(hp, 3),
            "statusBy": sby, "statusMove": smv, "status": st}


@functools.lru_cache(maxsize=1)
def _static_levels():
    import training_cost
    return training_cost._script_levels()       # setwildbattle SPECIES, level


_TABLE = {"grass/cave": "land_mons", "surfing": "water_mons"}

def wild_levels(step, name):
    """(lowest, highest) level the stop's encounter table has `name` at: the slots of
    its method on its map (data/wild.json, from src/data/wild_encounters.json), or the
    one level of a scripted battle (setwildbattle in the map's scripts.inc)."""
    import balls
    sp = _NAME[name]
    method = re.search(r"\(([^()]*)\)$", step["what"])
    method = method[1] if method else ""
    lv = []
    for enc in E.WILD["encounters"] if step["kind"] == "catch" else []:
        if enc["version"] == E.EXCLUDE_VERSION or balls._folder(enc["map"]) != step["map"]: continue
        for table, tbl in enc["tables"].items():
            rod = E.WILD["fishingGroups"].get(method.replace(" ", "_")) if table == "fishing_mons" else None
            if table != _TABLE.get(method) and rod is None: continue
            lv += [l for s in tbl["slots"] if s["species"] == sp and (rod is None or s["slot"] in rod)
                   for l in (s["minLevel"], s["maxLevel"])]
    if not lv: lv = [_static_levels().get(sp, 5)]
    return min(lv), max(lv)


def _known(member, prev, level):
    """Move consts a section's member surely knows at a stop inside the section: what
    it knew last section, and its own level-up moves up to `level`. A TM the section
    teaches may not be taught yet, so it waits for the next section."""
    out = []
    for mv in member["moves"]:
        lv = re.fullmatch(r"Lv (\d+)", mv.get("src") or "")
        if mv["name"] in prev or mv.get("src") == "start" or (lv and int(lv[1]) <= level):
            out.append(_MOVE[mv["name"]])
    return out


def _levels_at(sec, steps, i):
    """{name: level} at a stop of a core run: the levels the next trainer fight is
    entered at (core.FightLevels writes them on each log row), which are the levels
    the fights before the stop left. {} for the maximalist party, on its section level."""
    fights = [l for l in sec["log"] if l["kind"] not in ("wild", "scripted")]
    k = sum(s["kind"] == "trainer" for s in steps[:i])
    return next((l["levels"] for l in fights[k:] if l.get("levels")), None) \
        or next((l["levels"] for l in reversed(fights[:k]) if l.get("levels")), {})


def _may_be_boxed(sec):
    """Names of the section's team that its own annotations put in the PC for part of
    it: whoever gives the Fly stand-in a seat (standin.py: `away` as the section starts,
    `out` at a PC on the way) or a field-move helper one (field_moves.py: `boxed`).
    Where in the section is the page's business; here they sit the whole section out."""
    fly = sec.get("standIn") or {}
    out = set(fly.get("away") or []) | {n for e in fly.get("events") or [] for n in e["out"]}
    for k in ("earlyMoves", "walkMoves"):
        out |= {n for x in (sec.get(k) or {}).values() for n in x.get("boxed") or []}
    return out | {n for x in sec.get("carriedHelpers") or [] for n in x.get("boxed") or []}


def party_at(run, route, handed):
    """-> f(stage, i): the fighters in hand at a route stop, for `advise`. They are the
    section's own team (its moves and levels are the solved ones), less anyone the
    route has not handed over before the stop (`handed`: line root -> (stage, step),
    standin.handed_over) and anyone the section may keep in the PC (_may_be_boxed).
    The party lines the page prints are written after the money is settled, so this
    cannot read them; verify.py checks every member the advice names against the
    player's party at that stop as those lines leave it (playthrough.Player.held)."""
    steps = {st["stage"]: st["steps"] for st in route["stages"]}
    order = sorted(int(k) for k, v in run.items() if v)
    def party(stage, i):
        sec = run.get(str(stage)) or run.get(stage)
        if not sec: return []
        k = order.index(stage)
        before = run.get(str(order[k - 1])) or run.get(order[k - 1]) if k else None
        prev = {C.line_root(t["species"]): {m["name"] for m in t["moves"]}
                for t in (before or {}).get("team", [])}
        levels = _levels_at(sec, steps[stage], i)
        out, boxed = [], _may_be_boxed(sec)
        for t in sec["team"]:
            root = C.line_root(t["species"])
            if t["name"] in boxed: continue
            if handed.get(root, (-1, 0)) >= (stage, i): continue      # unlisted: the starter, a prize
            level = levels.get(t["name"], t["level"])
            out.append({"species": t["species"], "name": t["name"], "level": level,
                        "moves": _known(t, prev.get(root, ()), level)})
        return out
    return party
