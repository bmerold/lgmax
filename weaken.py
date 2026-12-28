#!/usr/bin/env python3
"""What a run can really do to a wild Pokémon before and between the balls, and what the
catch then costs in throws and turns.

The catch line used to assume an ideal ("at 1 HP + asleep") that needs False Swipe and a
sleep that never ends. This module plans one catch as the turns it takes:

Weakening. The foe's HP bar is all a player sees of its HP, so a weakening is a rule to
follow by the bar, not a count of hits: a member uses a move once, until the bar turns
yellow, until it turns red, or (False Swipe) until it does no more damage. A plan is one
such step or two: the second goes lower than the first, or is another member's with the
same aim, for when the first one faints (`_step_plans`).
Safe means safe against the worst the game rolls (damage_rolls, engine.py): the weakest
specimen of that level (IVs 0, a nature that lowers the defense the move hits, either
ability) hit by the strongest the member could be (IVs 31, a nature that helps the move,
full effort values in the stat it hits with, the badge boosts the stage has, its
highest possible level `top`), on the top roll. A move is used "until yellow" only
where that top roll is under the least HP a green bar can mean (GetHPBarLevel: more than
24 of the bar's 48 pixels, so just over half), "until red" where it is under the least
a yellow one can (more than 9 pixels, a fifth): it is only ever used while the bar is
that colour (`safe_untils`). A critical hit (1 in 16 a hit, Cmd_critcalc) may still faint
it: in grass the next one is a few steps away, and before a battle that can't be had
again the page says to save. Where the rule stops is not one figure: every damage roll
and miss of every use is followed with the badge
boosts the player holds at that stage and no more (`badges`: the Boulder Badge's Attack,
the Volcano Badge's Sp. Atk, optimize.badges_for), over each HP IV the wild one may have
and across the IVs of the defense the move hits (`_policy`, EVERY_IV: a sturdy one's
bar turns yellow a hair above half more often), and each ending is priced at the ROM's
own integer odds (capture.chance_at),
so the cliff at half HP for catch rate 3 is real: a bar just turned yellow can still be
a hair above half.
The member that weakens may faint too, and the rule is priced over that: it stands one of
the wild Pokémon's actions for every use it makes, and where it faints the next step
goes on or the balls are thrown from the HP it had reached. A move has the PP for its
uses, at two a use against Pressure (the birds), with the uses a Protect or Detect
wastes counted.
A wild one's own paralysing move (Zapdos's Thunder Wave, an Oddish's Stun Spore: `_foe`)
leaves whoever stands in front paralysed: a quarter of its turns are lost
(CANCELLER_PARALYSED) and it moves second. And a wild one a lead has paralysed loses a
quarter of its own (`slowed`). What a wild one's sleep move, confusion or stat drops do
to the member in front is not followed.

Status. Sleep lasts (Random() & 3) + 2 turns and the Pokémon moves on the turn it wakes
(STATUS1_SLEEP_TURN, CANCELLER_ASLEEP, src/battle_util.c), so one use of a sleep move is
worth a few throws at the doubled odds, not the whole catch: 1-4 where the user moved
first (the wild Pokémon counts one off on the turn it is put to sleep), 2-5 where it
moved second. Yawn (Cmd_setyawn, STATUS3_YAWN_TURN(2)) puts it to sleep at the end of
the next turn, fails if it has any status, and gives the full 2-5. Paralysis lasts
(1.5x). The plan a player can follow is: the weakening first, by a member that cannot
faint it; then the status user comes in, uses its move, and stays; balls are thrown
while it sleeps; when it wakes the move is used again. A weakening move that can leave
a status of its own (BLOCKS) is not planned before a status move: a paralysed or frozen
Pokémon cannot be put to sleep.

The status user may faint, and the plan is priced over that (`_chain`), not over a worst
case. A wild Pokémon picks one of its moves at random each turn (OpponentHandleChooseMove,
src/battle_controller_opponent.c: `Random() & 3` until the slot holds a move). Each such
action is a draw from its moves' accuracy, damage rolls and critical hits
(engine.move_profile) against a typical user (IVs 15) by a typical wild one; `_foe` turns
that into the chance the user is still standing after j actions. It takes one coming in
after another's hits, one for every use it makes moving second or missing, and one each
time the wild Pokémon wakes. A Protect or Detect turn makes the move fail. Once it has
fainted the next member comes in and the balls are thrown at the awake odds: it is
healed at the next Center like anyone else. The user is counted as moving first only
where it surely does: its lowest Speed (IVs 0) above the wild one's highest (IVs 31, a
nature that raises it).

What the wild Pokémon does, from the moves a wild one of each level knows (the last four
of its level-up list, GiveBoxMonInitialMoveset):
  * FLEES (Teleport, Roar, Whirlwind, Self-Destruct, Explosion, Memento, Perish Song): the
    battle can end on its first move, so the ball is thrown at once, at full HP;
  * HEALS (Recover, Softboiled, Rest, Morning Sun, Synthesis, Moonlight, Wish): weakening does
    not hold, so it is done again whenever the bar fills up (`_mending`). Rest helps the
    catch too: it sleeps two whole turns, at the doubled odds, unless its one Chesto Berry
    (Snorlax always holds one) wakes it. Rest also takes a paralysis away, but fails at
    full HP: a healer is weakened or given a status, never both;
  * TRAPS (Wrap, Bind, Fire Spin, Clamp, Whirlpool, Sand Tomb, Mean Look; Arena Trap,
    Shadow Tag, Magnet Pull): a member it has trapped throws until it is free, which
    costs no throw, so the plan is the same (`traps` is reported, nothing more).
Status moves are not used where an ability takes their worth away: an immunity
(abilities.immune_to_status: Insomnia, Vital Spirit, Limber), Soundproof against Sing and
Grass Whistle (sSoundMovesTable, src/battle_util.c), Early Bird (it sleeps half as long)
against a sleep, Shed Skin (a third of the turns cure it) against either. A sleep move
has no type check (BattleScript_EffectSleep); a paralysis move has (`typecalc` in
BattleScript_EffectParalyze: Thunder Wave on a Ground type, Glare on a Ghost).
While the balls are thrown somebody stands in front: `wall` names the member of the
party that stands the most of the wild Pokémon's actions. What that costs in Potions and
Revives over a long catch is not counted, and the page says so.
Not modeled: its own status moves on the user (a paralysed user loses turns) and its
stat changes (Agility makes no user faster than it was counted), the 1-in-4 turn
paralysis costs it, a second status user, its own PP (an Articuno has ten Ice Beams and
Struggles after some 75 actions), the user's Defense badge boosts, a held Berry; the PP a turn lost to full paralysis does
not take (CANCELLER_PARALYSED is part of `attackcanceler`, which ends the move's script before
`ppreduce`, data/battle_scripts_1.s: `_ordered` charges it, at most 0.2% of a catch's throws);
the Thunder Badge's 10% on the player's Speed (FLAG_BADGE03_GET in GetWhoStrikesFirst,
src/battle_main.c: `outruns` goes by the stats alone, about 1% of the throws at most). Moves
that hit more than once, charge, recharge, recoil or confuse are not used to weaken.
The advice is per level the wild one turns up at, and per ball: the ROM's odds are
`catchRate * ballMultiplier / 10 * (3 * maxHP - 2 * hp) / (3 * maxHP)` in integers, then
the status (Cmd_handleballthrow), so at catch rate 3 a Poké Ball gains nothing below half
HP (yellow is enough), a Great Ball gains once more at 3/8 and an Ultra Ball at 1/4, and
none of them gains from there down to 1 HP: False Swipe buys a bird nothing a red bar
does not. The weakening and the ball are therefore chosen together (`advise(..., ball)`):
a step is planned only where it pays for its turns with the ball that is thrown.
"""
import collections, functools, math, os, random, re
import abilities as A
import capture as CAP
import walking
import engine as E

# Damaging effects (data/moves.json `effect`, from src/data/battle_moves.h) that do their
# damage and nothing the next hit depends on. The status goes on before any of them, so
# one whose secondary effect is a status cannot block it.
PLAIN = frozenset({
    "HIT", "ABSORB", "ACCURACY_DOWN_HIT", "ALWAYS_HIT", "ATTACK_DOWN_HIT", "BRICK_BREAK",
    "DRAGON_RAGE", "SONICBOOM", "LEVEL_DAMAGE", "FALSE_SWIPE", "FLINCH_HIT",
    "HIGH_CRITICAL", "LOW_KICK", "PARALYZE_HIT", "FREEZE_HIT", "SPEED_DOWN_HIT",
    "SPECIAL_ATTACK_DOWN_HIT", "QUICK_ATTACK", "PAY_DAY", "RAPID_SPIN", "KNOCK_OFF",
    "THIEF", "VITAL_THROW", "SKY_UPPERCUT", "GUST", "EARTHQUAKE"})
# of those, the ones whose secondary effect is a status: a status move used after them can fail
BLOCKS = frozenset({"PARALYZE_HIT", "FREEZE_HIT"})
# status moves by effect -> the status capture.STATUS_MULT prices
STATUS = {"SLEEP": "sleep", "PARALYZE": "paralysis", "YAWN": "sleep"}
# throws at the asleep odds one use buys, by whether the user moved before the wild
# Pokémon that turn: the counter is 2-5 and the turn it is put to sleep before moving
# counts one off (CANCELLER_ASLEEP). Yawn's sleep starts as a turn ends: all of them.
SLEEP_THROWS = {"SLEEP": (1, 2, 3, 4), "YAWN": (2, 3, 4, 5)}
SLEEP_THROWS_SECOND = (2, 3, 4, 5)
BLOCKED_BY = frozenset({"PROTECT"})     # the wild Pokémon's Protect/Detect: the status move fails
ACTIONS_CAP = 40        # wild actions followed; a user still standing after them has nothing to fear
FLEES = frozenset({"TELEPORT", "ROAR", "EXPLOSION", "MEMENTO", "PERISH_SONG"})
HEALS = frozenset({"RESTORE_HP", "SOFTBOILED", "REST", "MORNING_SUN", "SYNTHESIS", "MOONLIGHT", "WISH", "SWALLOW"})
TRAPS = frozenset({"TRAP", "MEAN_LOOK"})
TRAP_ABILITIES = frozenset({"ARENA_TRAP", "SHADOW_TAG", "MAGNET_PULL"})
BALLS = ("Poke", "Great", "Ultra")

_NAME = {v["name"]: k for k, v in E.SPECIES.items()}
_N = E.NATURE_NAMES.index
# natures (NATURE_TABLE, engine.py) by whether the move is physical: the attacker's best,
# the defender's worst
_BOOST = {True: _N("Adamant"), False: _N("Modest")}
_SOFT = {True: _N("Lonely"), False: _N("Naughty")}      # -Defense, -Sp. Def
_QUICK = _N("Timid")                                     # +Speed
# The worst case has full effort values (255 a stat, a quarter of them in the stat:
# CalculateMonStats): what a member has beaten is the player's business. Its badge boosts
# are the ones the stage has (`badges`: (Attack, Sp. Atk)), like the typical rolls'.
_EVS = {"attack": 255, "spAttack": 255}
NO_BADGES = (False, False)
# moves Soundproof stops (sSoundMovesTable, src/battle_util.c), of the status moves
SOUND = frozenset({"MOVE_SING", "MOVE_GRASS_WHISTLE"})
TURN_YEN = None          # balls.py sets it: what a turn is worth, for choosing between plans


def _abilities(sp):
    return list(dict.fromkeys(a for a in E.SPECIES[sp]["abilities"] if a and a != "NONE")) or [None]


@functools.lru_cache(maxsize=None)
def wild_ways(sp, levels):
    """(flees, heals, traps) for a wild species over the levels it turns up at."""
    effects = {E.MOVES[mv]["effect"] for l in levels for mv in E.default_moveset(sp, l)}
    return (bool(effects & FLEES), bool(effects & HEALS),
            bool(effects & TRAPS) or bool(set(_abilities(sp)) & TRAP_ABILITIES))


# The foe's HP bar is all a player sees of its HP (GetHPBarLevel, src/battle_interface.c):
# hp * B_HEALTHBAR_NUM_PIXELS / maxhp in integers (never 0 while it lives), green above
# 50% of the pixels (24), yellow above 20% (9, in integers), else red; full is green too.
BAR_PIXELS = 48
RED, YELLOW, GREEN = 1, 2, 3

def bar(hp, maxhp):
    """The colour of a Pokémon's HP bar (GetHPBarLevel; HP_BAR_FULL counts as green)."""
    if hp == maxhp: return GREEN
    px = max(1, hp * BAR_PIXELS // maxhp)            # GetScaledHPFraction
    return GREEN if px > BAR_PIXELS * 50 // 100 else YELLOW if px > BAR_PIXELS * 20 // 100 else RED


def bar_floor(colour, maxhp):
    """The least HP at which the bar is still `colour` (GREEN or YELLOW) or better."""
    px = (BAR_PIXELS * 50 // 100 if colour == GREEN else BAR_PIXELS * 20 // 100) + 1
    return min(maxhp, -(-px * maxhp // BAR_PIXELS))


# How long a move is used (`until`): once, until the bar turns yellow, until it turns
# red, or (False Swipe) until it does no more damage: the foe is at 1 HP.
ONCE, TO_YELLOW, TO_RED, TO_ONE_HP = 0, 1, 2, 3
HIT_CAP = 40            # uses of one move followed

def _stops(until, hp, maxhp):
    """Has a step that goes on `until` nothing more to do at this HP?"""
    if until == TO_ONE_HP: return hp <= 1
    if until == TO_YELLOW: return bar(hp, maxhp) < GREEN
    if until == TO_RED: return bar(hp, maxhp) <= RED
    return False


@functools.lru_cache(maxsize=None)
def _top_hit(species, top, moves, move, wild, level, badges=(True, True)):
    """(the hardest `move` can hit the weakest wild one of `level`, that one's HP): the
    strongest the member could be on the weakest specimen, the top roll."""
    physical = E.move_type_for(E.make_mon(species, top, moves=list(moves)), move) in E.PHYSICAL_TYPES
    hitter = E.make_mon(species, top, ivs_flat=31, evs=_EVS, nature=_BOOST[physical], moves=list(moves))
    worst, hp, has = 0, 0, {"atk": badges[0], "spatk": badges[1]}
    for ab in _abilities(wild):
        w = E.make_mon(wild, level, ivs_flat=0, nature=_SOFT[physical], moves=[], ability=ab)
        worst, hp = max(worst, max(E.damage_rolls(hitter, w, move, badges=has))), w["stats"]["hp"]
    return worst, hp


# Moves whose damage is a set amount: the level (Night Shade, Seismic Toss), 40 (Dragon
# Rage), 20 (Sonic Boom), half the HP left (Super Fang). Each of their scripts still runs
# `typecalc` first (BattleScript_EffectLevelDamage, EffectDragonRage, EffectSonicboom,
# EffectSuperFang, data/battle_scripts_1.s), so Seismic Toss does nothing to a Gastly
# and Night Shade nothing to a Ditto. engine.damage_rolls gives them their amount
# whatever the types, so the catch planner asks the type chart itself.
# False Swipe is offered without its damage being looked at, so it is asked here too (a
# Normal move, nothing to a Ghost).
SET_AMOUNT = frozenset(E.FIXED_DAMAGE_EFFECTS) | frozenset(E.LEVEL_DAMAGE_EFFECTS) | {"SUPER_FANG", "FALSE_SWIPE"}


def no_effect(move, wild):
    """Is `move` a set-amount move (or False Swipe) of a type the wild one is immune to?"""
    if E.MOVES[move]["effect"] not in SET_AMOUNT: return False
    return E.type_mult(E.MOVES[move]["type"], E.SPECIES[wild]["types"]) == 0


def safe_untils(species, top, moves, move, wild, levels, badges=(True, True)):
    """The ways `move` can be used on a wild one of any of `levels` without fainting it,
    whatever the game rolls: False Swipe always (it leaves 1 HP, Cmd_adjustnormaldamage);
    once, where its top roll leaves the weakest specimen standing from full; until the
    bar turns yellow, where the top roll is under the least HP a green bar can mean
    (it is only used while the bar is green); until it turns red, the same for yellow."""
    if no_effect(move, wild): return ()
    if E.MOVES[move]["effect"] == "FALSE_SWIPE": return (TO_ONE_HP,)
    out = {ONCE, TO_YELLOW, TO_RED}
    for l in levels:
        worst, hp = _top_hit(species, top, tuple(moves), move, wild, l, tuple(badges))
        if worst <= 0: return ()
        if worst > hp - 1: out.discard(ONCE)
        if worst > bar_floor(GREEN, hp) - 1: out.discard(TO_YELLOW)
        if worst > bar_floor(YELLOW, hp) - 1: out.discard(TO_RED)
    return tuple(sorted(out))


def _blocked(wild, wlevel):
    """The chance an action of a wild one of `wlevel` is Protect or Detect."""
    known = E.default_moveset(wild, wlevel)
    return sum(E.MOVES[mv]["effect"] in BLOCKED_BY for mv in known) / len(known) if known else 0.0


def pp_uses(move, wild):
    """The uses `move` has the PP for: one costs two against Pressure (PressurePPLose,
    src/battle_util.c). A use a Protect or Detect wastes is spent like any other."""
    return E.MOVES[move]["pp"] // (2 if "PRESSURE" in _abilities(wild) else 1)


def _pp_lasts(uses, blocked, n):
    """The chance a move with PP for `uses` still has one for its n-th use that is no
    Protect turn: at least n of its uses were none."""
    if n <= 0: return 1.0
    return sum(math.comb(uses, k) * (1 - blocked) ** k * blocked ** (uses - k) for k in range(n, uses + 1))


# A paralysed Pokémon cannot move one turn in four (CANCELLER_PARALYSED, src/battle_util.c:
# `Random() % 4 == 0`), and its Speed is quartered (GetWhoStrikesFirst, src/battle_main.c: `speedBattler1 /= 4`).
PARALYSED_MOVES = 0.75


# A nature raises Speed in 4 of 25, lowers it in 4 (gNatureStatTable, src/pokemon.c).
_SPEED_NATURES = ((_N("Timid"), 4 / 25), (_N("Hardy"), 17 / 25), (_N("Brave"), 4 / 25))

@functools.lru_cache(maxsize=None)
def _speeds(species, level):
    """((Speed, share), ...) over the IV, 0-31, and the nature: neither is known."""
    out = collections.Counter()
    for nature, share in _SPEED_NATURES:
        for iv in range(32):
            out[E.make_mon(species, level, ivs_flat=iv, nature=nature, moves=[])["stats"]["speed"]] += share / 32
    return tuple(sorted(out.items()))


@functools.lru_cache(maxsize=None)
def outruns(species, level, wild, wlevel, slowed=False):
    """The chance a member moves before a wild one of `wlevel` (GetWhoStrikesFirst,
    src/battle_main.c: the higher Speed, a tie at random). `slowed`: the wild one is
    paralysed, and its Speed is a quarter."""
    theirs = [(s // 4 if slowed else s, p) for s, p in _speeds(wild, wlevel)]
    return sum(p * q * (1.0 if mine > s else 0.5 if mine == s else 0.0)
               for mine, p in _speeds(species, level) for s, q in theirs)


def _survival(hp, hit):
    """(the chance a Pokémon with `hp` still stands after j draws from `hit`
    ({damage: chance}), j = 0..), followed until it is all but sure to have fallen."""
    left, alive = {hp: 1.0}, [1.0]
    hit = list(hit.items())
    while alive[-1] > 1e-6 and len(alive) <= ACTIONS_CAP:
        nxt = {}
        for h, p in left.items():
            for dmg, q in hit:
                if h > dmg: nxt[h - dmg] = nxt.get(h - dmg, 0.0) + p * q
        left = nxt; alive.append(sum(left.values()))
    return tuple(alive)


@functools.lru_cache(maxsize=None)
def _foe(species, level, moves, wild, wlevel, slowed=False):
    """What standing in front of a wild one of `wlevel` awake costs a member -> (
      the chance an action of it is Protect or Detect,
      (the chance the member still stands after j actions that are not, j = 0..),
      does the member surely move first,
      the chance such an action paralyses the member: a status move of the wild one's own
        (Thunder Wave, Stun Spore, Glare: a wild Zapdos knows Thunder Wave), which does
        no damage,
      (the standing chances while none of them has: after j actions that neither were a
        Protect nor paralysed it)).
    `slowed`: the wild one is paralysed itself, so a quarter of its turns it does
    nothing (PARALYSED_MOVES) and it is slower.
    A paralysing move works on the member unless its type is immune to the move's
    (`typecalc`, BattleScript_EffectParalyze) or its ability to paralysis (Limber)."""
    me = E.make_mon(species, level, moves=list(moves))
    known = E.default_moveset(wild, wlevel)
    foe = E.make_mon(wild, wlevel, moves=known, ability=_abilities(wild)[0])
    acts = PARALYSED_MOVES if slowed else 1.0
    blocked = stuns = 0.0
    other = collections.Counter()
    if slowed: other[0] += 1 - PARALYSED_MOVES
    for mv in known:
        share, move = acts / len(known), E.MOVES[mv]
        if move["effect"] in BLOCKED_BY: blocked += share; continue
        if move["effect"] == "PARALYZE":
            works = E.type_mult(move["type"], me["types"]) != 0 and not A.immune_to_status(me["ability"], "paralysis")
            lands = (move["accuracy"] or 100) / 100 if works else 0.0
            stuns += share * lands; other[0] += share * (1 - lands)
            continue
        prof = E.move_profile(foe, me, mv) if move["power"] > 0 else None
        lands = (prof["accuracy"] / 100) if prof else 0.0
        other[0] += share * (1 - lands)
        for dmg, p in (prof["dist"] if prof else {}).items(): other[dmg] += share * lands * p
    if not known: other[0] = 1.0
    free = 1 - blocked                       # an action that is no Protect
    hit = {d: p / free for d, p in other.items()}
    hit[0] = hit.get(0, 0.0) + stuns / free
    calm = {d: p / (free - stuns) for d, p in other.items()} if free - stuns > 1e-12 else {0: 1.0}
    slow = E.make_mon(species, level, ivs_flat=0, moves=list(moves))["stats"]["speed"]
    quick = E.make_mon(wild, wlevel, ivs_flat=31, nature=_QUICK, moves=[])["stats"]["speed"]
    return (blocked, _survival(me["stats"]["hp"], hit), slow > (quick // 4 if slowed else quick),
            stuns / free, _survival(me["stats"]["hp"], calm) if stuns else None)


def _stands_at(alive, x):
    """_stands between two whole numbers of actions."""
    j = int(x)
    return _stands(alive, j) if x - j < 1e-9 else _stands(alive, j) * (1 - (x - j)) + _stands(alive, j + 1) * (x - j)


def _stands(alive, j):
    """The chance a Pokémon with `alive` (_foe) still stands after j actions: past the
    ones followed, it goes on falling at the last rate seen."""
    last = len(alive) - 1
    if j <= last: return alive[j]
    if alive[last] <= 1e-6 or last == 0: return alive[last] if last == 0 else 0.0
    return alive[last] * (alive[last] / alive[last - 1]) ** (j - last)


@functools.lru_cache(maxsize=200_000)
def _falls_throwing(foe, stood, par, chance):
    """The chance a member in front, that has stood `stood` wild actions (each no Protect),
    falls while balls of catch chance `chance` are thrown: the wild one acts after every
    ball that misses. `foe`: _foe of the two; `par`: it is paralysed (its actions are then
    counted as `hurt` counts them, a paralysing one among them)."""
    blocked, hurt, _first, stuns, _calm = foe
    # of the balls and the actions that can hurt, the next to come is an action:
    more = (1 - chance) * (1 - blocked) / (chance + (1 - chance) * (1 - blocked))
    at = stood if par else stood / max(1 - stuns, 1e-9)
    up = was = _stands_at(hurt, at)
    if was <= 0: return 1.0
    out, left, n = 0.0, 1.0, 0
    while left > 1e-4 and up > 0:
        n += 1; left *= more
        now = _stands_at(hurt, at + n)
        out += left * (up - now) / was; up = now
    return min(1.0, out)


def _status_moves(party, wild, level):
    """[(member, move const)] for the status moves the party can put on the wild one."""
    types, mine, out = E.SPECIES[wild]["types"], _abilities(wild), []
    for m in party:
        for mv in m["moves"]:
            st = STATUS.get(E.MOVES[mv]["effect"])
            if not st or any(a and A.immune_to_status(a, st) for a in mine): continue
            if "SHED_SKIN" in mine or (st == "sleep" and "EARLY_BIRD" in mine): continue
            if mv in SOUND and "SOUNDPROOF" in mine: continue
            # only the paralysis script runs the type check (BattleScript_EffectParalyze)
            if E.MOVES[mv]["effect"] == "PARALYZE" and E.type_mult(E.MOVES[mv]["type"], types) == 0: continue
            out.append((m, mv))
    return out


def _add(*terms):
    """Sum of weight * (throws, turns, chance the user faints)."""
    return tuple(sum(wt * v[i] for wt, v in terms) for i in range(3))


class _Tabs:
    """One status user's turn chain (_tabs): `values[j]`, and the pieces another chain
    steps into when the user is paralysed."""
    __slots__ = ("acc", "ea", "slept", "drowsy", "struck", "values")


@functools.lru_cache(maxsize=None)
def _tabs(effect, acc, first, blocked, alive, pa, px, stuns=0.0, hurt=None):
    """The chain of turns from the one a status user, standing after j wild actions that
    hit or missed, uses its move on the wild Pokémon awake. `effect`: SLEEP, YAWN or
    PARALYZE, `acc`: its accuracy; `first`: the user moves first; `blocked`: the chance
    a wild action is Protect or Detect (the move fails and nothing hits); `alive`:
    _foe's; `pa`, `px`: a throw's odds awake and with the status.
    `stuns`: the chance a wild action that is no Protect paralyses the user (_foe);
    `alive` are then its standing chances while it is not paralysed, and `hurt` the ones
    once it is. A paralysed user goes on in a chain of its own (`_tabs` of `hurt`): its
    move comes off three times in four and it moves second. It steps into that chain
    at the j it has stood: the action that paralysed it did no damage.
    Every action the user stands through is one more off `alive`, so the states only
    move forward, and a state's value leads back to itself only through turns that
    change nothing (a Protect, a wake-up that was one): it is linear in itself, and is
    solved from two evaluations. The last state followed stands for all after it: a
    user still standing there goes on falling at the last rate seen (none for one the
    wild Pokémon cannot hurt)."""
    par = _tabs(effect, acc * PARALYSED_MOVES, False, blocked, hurt, pa, px) if stuns else None
    last = len(alive) - 1
    safe = alive[last] > 1e-6                   # still standing after the actions followed
    tail = 1.0 if not safe else 0.0 if last == 0 else 1 - alive[last] / alive[last - 1]
    fainted, held = (1 / pa, 0.0, 1.0), (1 / px, 0.0, 0.0)
    turn, throw = (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)
    value, me = {}, _Tabs()
    me.acc = acc
    def ea(j): return value[min(j, last)]
    def falls(j): return tail if j >= last else 1 - alive[j + 1] / alive[j]
    def acted(j, go, dead=fainted):
        """An action that is no Protect, on the user standing at j: it is paralysed,
        faints, or stands one action on. `go(j, chain)` is what follows."""
        f = falls(j)
        out = _add(((1 - stuns) * f, dead), ((1 - stuns) * (1 - f), go(j + 1, me)))
        # (its table counts every action, the paralysing ones among them: the j it stood,
        # none of them such, weigh as j / (1 - stuns) there)
        return _add((1, out), (stuns, go(round(j / max(1 - stuns, 1e-9)), par))) if stuns else out
    def struck(j):
        """...after which the user uses its move again."""
        return acted(j, lambda j2, t: t.ea(j2))
    def asleep(j, n):
        """n throws at the asleep odds with the user standing; then it wakes and acts,
        and a Protect leaves the user where it was."""
        v = _add((blocked, ea(j)), (1 - blocked, struck(j)))
        for _ in range(n): v = _add((1, throw), (1 - px, v))
        return v
    def slept(j, spans):
        return _add(*((1 / len(spans), asleep(j, n)) for n in spans))
    def asleep_alone(n):
        """The same with the user fainted: the next member throws, then it is awake."""
        return ((1 - (1 - px) ** n) / px + (1 - px) ** n / pa, 0.0, 1.0)
    spans = SLEEP_THROWS.get(effect, ())
    alone = _add(*((1 / len(spans), asleep_alone(n)) for n in spans)) if spans else (0.0, 0.0, 0.0)
    gone = _add((1, throw), (1 - pa, alone))
    gone = (gone[0], gone[1], 1.0)
    def drowsy(j):
        """Yawn has landed and the user stands at j: the next turn is a throw awake, the
        wild Pokémon acts, and it falls asleep as that turn ends whether the user still
        stands or not."""
        return _add((1, throw), ((1 - pa) * blocked, slept(j, spans)),
                    ((1 - pa) * (1 - blocked), acted(j, lambda j2, t: t.slept(j2, spans), alone)))
    def state(j):
        if effect == "PARALYZE":
            hit = _add((acc, held), (1 - acc, struck(j))) if first else \
                acted(j, lambda j2, t: _add((t.acc, held), (1 - t.acc, t.ea(j2))))
        elif effect == "SLEEP":
            hit = _add((acc, slept(j, spans)), (1 - acc, struck(j))) if first else \
                acted(j, lambda j2, t: _add((t.acc, t.slept(j2, SLEEP_THROWS_SECOND)), (1 - t.acc, t.ea(j2))))
        else:
            # Yawn: the wild Pokémon acts this turn too, drowsy or not
            hit = _add((acc, acted(j, lambda j2, t: t.drowsy(j2), gone)), (1 - acc, struck(j))) if first else \
                acted(j, lambda j2, t: _add((t.acc, t.drowsy(j2)), (1 - t.acc, t.ea(j2))))
        # a Protect turn is a turn lost and the same state again
        return _add((1, turn), (blocked, ea(j)), (1 - blocked, hit))
    def solve(j):
        """value[j] = state(j), which is a + c * value[j]."""
        value[j] = (0.0, 0.0, 0.0); a = state(j)
        value[j] = (1.0, 1.0, 1.0); c = state(j)[0] - a[0]
        value[j] = tuple(x / (1 - c) for x in a)
    me.ea, me.slept, me.drowsy, me.struck = ea, slept, drowsy, struck
    if safe: solve(last)
    else: value[last] = fainted
    for j in range(last - 1, -1, -1): solve(j)
    me.values = tuple(ea(j) for j in range(last + 1))
    return me


def _chain(effect, acc, first, blocked, alive, pa, px, stuns=0.0, hurt=None):
    """[(expected throws, expected turns that are no throw, the chance the user faints)]
    by j, the wild actions the user has stood (_tabs)."""
    return _tabs(effect, acc, first, blocked, alive, pa, px, stuns, hurt).values


@functools.lru_cache(maxsize=None)
def hp_spread(wild, level):
    """((max HP, share), ...) of a wild one of `level` over its HP IV, 0-31 and each as
    likely (CreateBoxMon): the half-HP step is at half of its own HP, so the same
    damage halves a low roll and not a high one."""
    seen = collections.Counter(E.make_mon(wild, level, ivs_flat=iv, moves=[])["stats"]["hp"] for iv in range(32))
    return tuple((hp, n / 32) for hp, n in sorted(seen.items()))


@functools.lru_cache(maxsize=None)
def _odds_key(rate, hp, top):
    """((a throw's chance awake, asleep, paralysed) per ball of BALLS) at this HP."""
    return tuple((CAP.chance_at(rate, b, hp, top), CAP.chance_at(rate, b, hp, top, "sleep"),
                  CAP.chance_at(rate, b, hp, top, "paralysis")) for b in BALLS)

_STATUS_AT = {"sleep": 1, "paralysis": 2}       # where _odds_key has a status's odds


@functools.lru_cache(maxsize=None)
def _rolls_by_iv(species, level, moves, move, wild, wlevel, badges):
    """(the move hits the wild one's Defense, {IV of the defense it hits:
    ((damage, chance), ...)}): every damage roll of one use, a miss as 0, against a wild
    one of `wlevel` whose IVs are all that value (the damage depends on the one defense)."""
    me = E.make_mon(species, level, moves=list(moves))
    acc = (E.MOVES[move]["accuracy"] or 100) / 100
    has, out = {"atk": badges[0], "spatk": badges[1]}, {}
    for iv in EVERY_IV:
        rolls = collections.Counter()
        dmg = E.damage_rolls(me, E.make_mon(wild, wlevel, ivs_flat=iv, moves=[], ability=_abilities(wild)[0]), move, badges=has)
        for r in dmg: rolls[r] += acc / len(dmg)
        if acc < 1: rolls[0] += 1 - acc
        out[iv] = tuple(sorted(rolls.items()))
    return E.move_type_for(me, move) in E.PHYSICAL_TYPES, out


# The wild one's IV in the defense a move hits is 0-31, each as likely (CreateBoxMon,
# src/pokemon.c), and a weakening is followed for all of them, those with the same rolls
# together (_classes). At catch rate 3 a ball's chance has few steps, and the one at half HP
# is just under where the bar turns yellow: four IVs spread over the range put 4% too few
# throws on a Zapdos hit until yellow.
EVERY_IV = tuple(range(32))


def _classes(by_iv, also=None):
    """[(share, rolls(, the other step's rolls))]: the wild one's IV in one defense
    (the ones `by_iv` has), with those that give the step (and `also`, a second step that hits
    the same defense) the same rolls as one class."""
    seen = collections.Counter((by_iv[iv], also[iv]) if also else (by_iv[iv],) for iv in by_iv)
    return [(n / len(by_iv), *rolls) for rolls, n in seen.items()]


def _use_on(step, rolls, flow, top, blocked):
    """One step of a weakening (_ordered), over who moves first: the member does in
    `ahead` of the battles (`outruns`)."""
    ahead = step[-1]
    if ahead <= 1e-3 or ahead >= 1 - 1e-3: return _ordered(step, rolls, flow, top, blocked, ahead > 0.5)
    (a, u1, t1), (b, u2, t2) = (_ordered(step, rolls, flow, top, blocked, first) for first in (True, False))
    out = {k: p * ahead for k, p in a.items()}
    for k, p in b.items(): out[k] = out.get(k, 0.0) + p * (1 - ahead)
    return out, ahead * u1 + (1 - ahead) * u2, ahead * t1 + (1 - ahead) * t2


# Who stands in front when the hits start behind a status user that led and still stands:
# somebody that makes none of them. A switch is an action of the turn, made before any move
# (SetActionsAndBattlersTurnOrder, src/battle_main.c), so the first to hit comes in to a move
# of the wild one's, like any member that takes over from one still standing.
LEAD = ""


def _ordered(step, rolls, flow, top, blocked, first, scale=1.0):
    """One step of a weakening on a wild one whose full HP is `top` -> (the flow after
    it, expected uses, expected turns). `step`: (name, until, the member's standing
    chances (_foe), the chance a wild action paralyses it, its standing chances until
    one does, the uses its PP allows, [the chance the PP lasts for an i-th use], _use_on's
    chance it moves first); `first`: it does. It then makes its use before the wild one
    acts, and the last use is never lost to a faint (a Protect or Detect wastes it either
    way: they go before any Speed, .priority = 3 in src/data/battle_moves.h); once it is
    paralysed itself it moves second;
    `rolls`: ((damage, chance), ...) of one use; `flow`: {(HP, the last member that hit,
    the actions it stood, it fell, somebody fell, it is paralysed): share}, each times
    `scale`; the member is None where nobody stood in front before (coming in is free),
    and LEAD where a status user does."""
    name, until, hurt, stuns, calm, cap, lasts, _ahead = step
    limit = {ONCE: 0, TO_YELLOW: bar_floor(GREEN, top), TO_RED: bar_floor(YELLOW, top), TO_ONE_HP: 2}[until]
    # a paralysed member's use: lost one turn in four
    lost = tuple((r, q * PARALYSED_MOVES) for r, q in rolls) + ((0, 1 - PARALYSED_MOVES),)
    nxt, start, uses, turns = {}, {}, 0.0, 0.0
    def end(key, p): nxt[key] = nxt.get(key, 0.0) + p
    get = nxt.get
    def begin(group, hp, p):
        if p > 0:
            g = start.setdefault(group, {})
            g[hp] = g.get(hp, 0.0) + p
    for (hp, prev, j, fell, ever, par), p in flow.items():
        p *= scale
        if hp < limit or (prev == name and fell): end((hp, prev, j, fell, ever, par), p)
        elif prev == name: begin((j, 0, ever, par), hp, p)
        elif prev is None or fell: begin((0, 0, ever, False), hp, p)
        else:
            # it comes in while another stands, and the wild one acts: a Protect or
            # Detect as often as any turn, a paralysing move, or a hit
            free, s1 = p * (1 - blocked), _stands(calm, 1)
            begin((0, 1, ever, False), hp, p * blocked)
            begin((0, 1, ever, True), hp, free * stuns)
            begin((1, 1, ever, False), hp, free * (1 - stuns) * s1)
            if s1 < 1:
                end((hp, name, 0, True, True, False), free * (1 - stuns) * (1 - s1))
                turns += free * (1 - stuns) * (1 - s1)
    # (a share this small is not followed through its uses: it ends as it stands)
    cutoff = 1e-7 * scale * sum(flow.values())
    tiny = cutoff * 1e-2                     # nor is so small a share of one HP
    for (base, swap, ever, par0), left in start.items():
        turns += swap * sum(left.values())
        calmly, stunned = ({}, left) if par0 else (left, {})
        i, fallen = 0, ({}, {})              # fallen: {HP: share} of the member down, by `par`
        # Where the paralysed ones stand in `hurt`, on average: that table counts every
        # action, a paralysing one (no damage) among them, so the c actions one stood
        # before it was paralysed (none of them such) weigh as c / (1 - stuns) there,
        # and each action after it as one.
        mean = float(base)
        while calmly or stunned:
            mass = sum(calmly.values()) + sum(stunned.values())
            # the PP may be out before the next use (the Protect turns spent some); and
            # what is left of a share after many uses is not followed further
            has_pp = lasts[i + 1] / lasts[i] if i <= cap and lasts[i] > 0 else 0.0
            if has_pp < 1 or mass < cutoff:
                out = 1.0 if mass < cutoff else 1 - has_pp
                for group, par in ((calmly, False), (stunned, True)):
                    for hp, p in group.items(): end((hp, name, round(mean) if par else base + i, False, ever, par), p * out)
                if out >= 1: break
                calmly = {hp: p * has_pp for hp, p in calmly.items()}
                stunned = {hp: p * has_pp for hp, p in stunned.items()}
                mass *= has_pp
            i += 1
            turns += mass / (1 - blocked)
            went = ({}, {})                  # after this use: not paralysed, paralysed
            joined = stayed = 0.0            # the paralysed after this action: new, and from before
            for group, par, alive in ((calmly, False, calm), (stunned, True, hurt)):
                if not group: continue
                if first and not par:
                    # the use, then the wild one's action, on the member that made it
                    was = _stands(alive, base + i - 1)
                    up = _stands(alive, base + i) / was if was > 0 else 0.0
                    numb, stay, down = stuns, (1 - stuns) * up, (1 - stuns) * (1 - up)
                    whole = sum(group.values())
                    uses += whole; joined = whole * numb
                    for hp, p in group.items():
                        for r, q in rolls:
                            h = hp - r if hp > r else 1
                            w = p * q
                            if down > 0: fallen[0][h] = fallen[0].get(h, 0.0) + w * down
                            if numb: went[1][h] = went[1].get(h, 0.0) + w * numb
                            went[0][h] = went[0].get(h, 0.0) + w * stay
                    continue
                was = _stands_at(alive, mean) if par else _stands(alive, base + i - 1)
                up = (_stands_at(alive, mean + 1) if par else _stands(alive, base + i)) / was if was > 0 else 0.0
                # this turn's action: it paralyses the member (no damage), or the member
                # stands it or falls; then the use is made
                hit_p = 0.0 if par else stuns
                stay, down = (1 - hit_p) * up, (1 - hit_p) * (1 - up)
                whole = sum(group.values())
                uses += whole * (hit_p + stay)
                if par: stayed = whole * stay
                else: joined = whole * hit_p
                mine, dealt, into, fall = went[par], (lost if par else rolls), went[1], fallen[par]
                for hp, p in group.items():
                    if down > 0: fall[hp] = fall.get(hp, 0.0) + p * down
                    if hit_p:
                        w = p * hit_p
                        for r, q in lost:
                            h = hp - r if hp > r else 1
                            into[h] = into.get(h, 0.0) + w * q
                    w = p * stay
                    if w > 0:
                        for r, q in dealt:
                            h = hp - r if hp > r else 1
                            mine[h] = mine.get(h, 0.0) + w * q
            if joined + stayed > 0:
                mean = (stayed * (mean + 1) + joined * (base + i - 1) / max(1 - stuns, 1e-9)) / (joined + stayed)
            calmly, stunned = {}, {}
            once = until == ONCE
            for group, par, keep in ((went[0], False, calmly), (went[1], True, stunned)):
                stood = round(mean) if par else base + i
                for hp, p in group.items():
                    if once or hp < limit or p < tiny:
                        key = (hp, name, stood, False, ever, par)
                        nxt[key] = get(key, 0.0) + p
                    else: keep[hp] = p
        # (the actions a member that fell had stood are nobody's business any more)
        for par in (False, True):
            for hp, p in fallen[par].items(): end((hp, name, 0, True, True, par), p)
    return nxt, uses, turns


def _made(wild, level, step, slowed):
    """A step as _use_on takes it."""
    sp, name, lvl, moves, mv, until = step
    blocked, hurt, _first, stuns, calm = _foe(sp, lvl, tuple(moves), wild, level, slowed)
    cap = min(HIT_CAP, pp_uses(mv, wild))
    return (name, until, hurt, stuns, calm or hurt, cap, tuple(_pp_lasts(cap, blocked, i) for i in range(cap + 2)),
            outruns(sp, lvl, wild, level, slowed))


@functools.lru_cache(maxsize=20_000)
def _first(wild, level, step, badges, slowed):
    """The first step of a weakening, from full HP -> {rolls: (share of the wild ones the
    step has these rolls against, {full HP: (flow after it, uses, turns)})}, the flows
    weighed by the share of that full HP (hp_spread) and not by the class's. Kept: every
    plan that begins with the step shares it."""
    blocked = _foe(step[0], step[2], tuple(step[3]), wild, level, slowed)[0]
    made = _made(wild, level, step, slowed)
    by_iv = _rolls_by_iv(step[0], step[2], tuple(step[3]), step[4], wild, level, badges)[1]
    return {rolls: (share, {top: _use_on(made, rolls, {(top, LEAD if slowed else None, 0, False, False, False): part}, top, blocked)
                            for top, part in hp_spread(wild, level)})
            for share, rolls in _classes(by_iv)}


@functools.lru_cache(maxsize=100_000)
def _policy(wild, level, steps, badges, slowed=False):
    """What a weakening does to a wild one of `level`, played by what the player sees.
    `steps`: ((species, name, level, moves, move, until), ...), at most two, in order:
    each member uses its move until the bar says so (`until`), it faints or the move's
    PP is out, and a step with nothing to do is passed over (so a second member with
    the same `until` only steps in for one that fell). `slowed`: the wild one is
    paralysed already (a lead's Thunder Wave or Stun Spore, and the lead still stands:
    LEAD) and loses a quarter of its turns. -> (
      ((odds key, the last member that hit, the wild actions it has stood, it fell,
        somebody fell, it is paralysed), share), ...): how the hitting ends;
      (expected uses of each step's move), expected turns the hitting takes, the mean
      HP fraction it ends on).
    Followed over every damage roll and miss of each use, each HP IV the wild one may
    have (hp_spread) and each IV of the defense a move hits (_classes): "until yellow"
    ends a hair above half more often against a sturdy one. The two IVs are rolled
    apart, so a second step that hits the other defense starts from the first one's
    endings over all of its classes; one that hits the same defense is followed class
    by class. Whoever hits moves first as often as its Speed says (`outruns`: a member
    all but never outruns a bird, and often a paralysed one): it stands one wild action
    for each use it makes, before it or after, and one more coming in after another that
    still stands; coming in for one that fainted is free. A Protect or Detect turn
    wastes a use and no more. A paralysing move of the wild one's (_foe) leaves the
    member that hits paralysed: from then on a quarter of its turns are lost like a
    miss (and "once" is that one turn, landed or not)."""
    rate, tops = E.SPECIES[wild]["catchRate"], hp_spread(wild, level)
    uses, turns, flows = [0.0] * len(steps), 0.0, []           # flows: [(share, {top: flow})]
    if not steps: flows = [(1.0, {top: {(top, None, 0, False, False, False): part} for top, part in tops})]
    else:
        first = _first(wild, level, steps[0], badges, slowed)
        for share, by_top in first.values():
            uses[0] += share * sum(u for _f, u, _t in by_top.values())
            turns += share * sum(t for _f, _u, t in by_top.values())
        flows = [(share, {top: f for top, (f, _u, _t) in by_top.items()}) for share, by_top in first.values()]
    if len(steps) > 1:
        (phys1, iv1), (phys2, iv2) = (_rolls_by_iv(sp, lvl, tuple(mvs), mv, wild, level, badges) for sp, _n, lvl, mvs, mv, _u in steps)
        blocked, made = _foe(steps[1][0], steps[1][2], tuple(steps[1][3]), wild, level, slowed)[0], _made(wild, level, steps[1], slowed)
        if phys1 != phys2:
            # the other defense: its IV is rolled apart, so the first step's endings are one flow
            merged = {top: {} for top, _ in tops}
            for share, by_top in flows:
                for top, flow in by_top.items():
                    for key, p in flow.items(): merged[top][key] = merged[top].get(key, 0.0) + share * p
            todo = [(share, rolls, merged, 1.0) for share, rolls in _classes(iv2)]
        else:
            # the same defense: the second step's rolls go with the first one's, IV by IV
            todo = [(share, rolls2, first[rolls1][1], 1.0) for share, rolls1, rolls2 in _classes(iv1, iv2)]
            todo = [(share, rolls2, {top: f for top, (f, _u, _t) in by_top.items()}, 1.0) for share, rolls2, by_top, _ in todo]
        flows = []
        for share, rolls, by_top, _ in todo:
            after = {}
            for top, flow in by_top.items():
                after[top], u, t = _use_on(made, rolls, flow, top, blocked)
                uses[1] += share * u; turns += share * t
            flows.append((share, after))
    ends, frac = collections.defaultdict(float), 0.0
    for share, by_top in flows:
        for top, flow in by_top.items():
            for (hp, prev, j, fell, ever, par), p in flow.items():
                ends[_odds_key(rate, hp, top), prev, j, fell, ever, par] += share * p
                frac += share * p * hp / top
    return tuple(ends.items()), tuple(uses), turns, frac


def _price(ends, hitters, bi, status=None):
    """(expected throws, expected turns of the status move, the chance the status user
    faints) of the ball BALLS[bi] after a weakening that ends as `ends` (_policy).
    `hitters`: the names that hit; `status`: None or (effect, accuracy, moves first,
    blocked, alive, the user's name, lead: it uses its move before anybody hits, the
    chance a wild action paralyses it, its standing chances until one does: _foe).
    A status user that is the one that hits uses its move with the actions its hits
    cost it already taken (paralysed, if the hitting left it so), and where it fell
    hitting the balls are thrown awake. Any other has faced one action coming in after
    a hitter that still stands (none after one that fainted, or where it leads); that
    one was a Protect with chance `blocked`."""
    th = tu = fa = 0.0
    if not status:
        return sum(p / key[bi][0] for (key, *_), p in ends), 0.0, 0.0
    effect, acc, first, blocked, alive, holder, lead, stuns, calm = status
    same, at = holder in hitters, _STATUS_AT[STATUS[effect]]
    for (key, prev, j, fell, _ever, par), p in ends:
        pa, px = key[bi][0], key[bi][at]
        if same and fell:
            th += p / pa; fa += p
            continue
        tabs = _tabs(effect, acc, first, blocked, calm, pa, px, stuns, alive) if stuns else \
            _tabs(effect, acc, first, blocked, alive, pa, px)
        if same:
            # (paralysed while it hit: its own chain, at the actions it has stood)
            mine = _tabs(effect, acc * PARALYSED_MOVES, False, blocked, alive, pa, px).values if par else tabs.values
            t, u, f = mine[min(j, len(mine) - 1)]
        elif lead or prev is None or fell: t, u, f = tabs.values[0]
        else: t, u, f = _add((blocked, tabs.values[0]), (1 - blocked, tabs.struck(0)))
        th += p * t; tu += p * u; fa += p * f
    return th, tu, fa


# ---- a wild one that heals itself
MENDS = {"REST": 1.0, "RESTORE_HP": 0.5, "SOFTBOILED": 0.5, "MORNING_SUN": 0.5, "SYNTHESIS": 0.5, "MOONLIGHT": 0.5, "WISH": 0.5}
REST_TURNS = 3               # Cmd_trysetrest: STATUS1_SLEEP_TURN(3), it moves on the turn that reaches 0
MENDING_TRIALS, MENDING_TRY = 6000, 600        # battles played for the plan told, and to choose it
# The share of battles still on at which the rest is taken to go on alike. Small, because
# they do not: the long ones are those whose hitters are down (at 0.05 a Dewgong's throws
# came out 6% low against verify.py's replay).
MENDING_TAIL = 0.002


@functools.lru_cache(maxsize=None)
def _chesto(species):
    """The chance a wild one holds a Chesto Berry (SetWildMonHeldItem, src/pokemon.c): all
    of the time where both of its items are the one, else 50 or 5 in 100."""
    src = open(os.path.join(E.REPO, "src/data/pokemon/species_info.h")).read()
    body = src.split(f"[{species}] =", 1)[1].split("[SPECIES_", 1)[0]
    has = [re.search(rf"\.{k} = ITEM_CHESTO_BERRY", body) is not None for k in ("itemCommon", "itemRare")]
    return 1.0 if all(has) else 0.5 * has[0] + 0.05 * has[1]


@functools.lru_cache(maxsize=None)
def _mending(wild, level, steps, badges, trials):
    """A catch of a wild one that heals itself, weakened again each time: `steps` as
    _policy's, the second a stand-in for the first. The member in front uses its move
    whenever the bar says it is not weak enough yet (_stops), and balls are thrown
    otherwise, asleep or not. -> ([throws per ball of BALLS], [turns that are no throw],
    [the chance a member that hits faints before the catch], [uses per step], the mean HP
    fraction it is thrown at), those two with Poké Balls.

    Played out rather than solved: its HP, its sleep, its berry, the member's HP, sleep
    and paralysis all move at once. The random numbers are seeded, so a plan is the same
    every time. A throw is not rolled: the share of battles still on is carried as a
    weight. The wild one acts each turn: one of its moves at random; Rest fills its HP,
    does nothing at full HP and puts it to sleep (REST_TURNS), unless the berry wakes it
    at once; Snore works only asleep. Its Yawn, sleep and paralysis moves on the member
    count: a member that sleeps loses its turns until it wakes. Whose Speed is higher
    moves first."""
    rng, sp = random.Random(f"{wild} {level} {steps} {trials}"), E.SPECIES[wild]
    known = E.default_moveset(wild, level)
    foe = E.make_mon(wild, level, moves=known, ability=_abilities(wild)[0])
    berry, rate = _chesto(wild), sp["catchRate"]
    hps = [E.make_mon(wild, level, ivs_flat=iv, moves=[])["stats"]["hp"] for iv in range(32)]
    made = []
    for species, _name, lvl, moves, mv, until in steps:
        me = E.make_mon(species, lvl, moves=list(moves))
        _phys, by_iv = _rolls_by_iv(species, lvl, tuple(moves), mv, wild, level, badges)
        acts = []
        for m in known:
            eff, acc = E.MOVES[m]["effect"], (E.MOVES[m]["accuracy"] or 100) / 100
            prof = E.move_profile(foe, me, m) if E.MOVES[m]["power"] > 0 else None
            if eff in ("SLEEP", "YAWN") and A.immune_to_status(me["ability"], "sleep"): acc = 0.0
            if eff == "PARALYZE" and (E.type_mult(E.MOVES[m]["type"], me["types"]) == 0
                                      or A.immune_to_status(me["ability"], "paralysis")): acc = 0.0
            acts.append((eff, prof["accuracy"] / 100 if prof else acc,
                         list(prof["dist"]) if prof else None, list(prof["dist"].values()) if prof else None))
        made.append((until, me["stats"]["hp"], acts, [([r for r, _ in x], [q for _, q in x]) for x in by_iv.values()],
                     outruns(species, lvl, wild, level), pp_uses(mv, wild)))
    odds = {}
    def odds_at(hp, top, asleep):
        k = hp, top, asleep
        if k not in odds: odds[k] = tuple(CAP.chance_at(rate, b, hp, top, "sleep") if asleep else CAP.chance_at(rate, b, hp, top) for b in BALLS)
        return odds[k]
    n = len(BALLS)
    throws, turns, falls, uses, at_hp, thrown = [0.0] * n, [0.0] * n, [0.0] * n, [0.0] * len(steps), 0.0, 0.0
    for _ in range(trials):
        top = rng.choice(hps); hp = top
        sleep, chesto, on = 0, rng.random() < berry, [1.0] * n
        th, tu, who, down = [0.0] * n, [0.0] * n, 0, None
        until, mine, acts, by_iv, ahead, pp = made[0]
        rolls, first = rng.choice(by_iv), rng.random() < ahead
        drowsy = nap = 0; numb = False
        def wild_acts():
            nonlocal hp, sleep, chesto, mine, drowsy, nap, numb
            if sleep: sleep -= 1
            eff, acc, dmg, odd = rng.choice(acts)
            if (eff == "SNORE") != bool(sleep): return         # asleep only Snore works, awake it fails
            if eff in MENDS:
                if eff == "REST":
                    if hp == top: return
                    hp, sleep = top, REST_TURNS
                    if chesto: sleep, chesto = 0, False
                else: hp = min(top, hp + int(top * MENDS[eff]))
                return
            if who is None or rng.random() >= acc: return
            if eff == "YAWN":
                if not (drowsy or nap or numb): drowsy = 2
            elif eff == "SLEEP":
                if not (nap or numb): nap = rng.randint(2, 5)
            elif eff == "PARALYZE":
                if not nap: numb = True
            elif dmg: mine -= rng.choices(dmg, odd)[0]
        def use():
            nonlocal hp, nap, pp
            if nap:
                nap -= 1
                if nap: return
            if numb and rng.random() < 1 - PARALYSED_MOVES: return
            # (a turn slept through or lost to paralysis is no use and takes no PP: a move's
            # script runs `attackcanceler` before `ppreduce`, data/battle_scripts_1.s)
            pp -= 1
            uses[who] += on[0]
            hp = max(1, hp - rng.choices(*rolls)[0])
        while on[0] > MENDING_TAIL:
            if who is not None and pp > 0 and not _stops(until, hp, top):
                for b in range(n): tu[b] += on[b]
                if first and not numb: use(); wild_acts()
                else:
                    wild_acts()
                    if mine > 0: use()
            else:
                p = odds_at(hp, top, bool(sleep))
                at_hp += on[0] * hp / top; thrown += on[0]
                for b in range(n):
                    th[b] += on[b]; on[b] *= 1 - p[b]
                wild_acts()
            if drowsy:
                drowsy -= 1
                if not drowsy: nap = rng.randint(2, 5)
            if who is not None and mine <= 0:
                if down is None: down = list(on)
                # the stand-in comes in for free; with nobody left the balls go on alone
                who = who + 1 if who + 1 < len(made) else None
                if who is not None:
                    until, mine, acts, by_iv, ahead, pp = made[who]
                    rolls, first = rng.choice(by_iv), rng.random() < ahead
                drowsy = nap = 0; numb = False
        for b in range(n):
            # what is left of the battle goes on as it went
            more = 1 / (1 - on[b])
            throws[b] += th[b] * more; turns[b] += tu[b] * more; falls[b] += down[b] if down else 0.0
    return ([x / trials for x in throws], [x / trials for x in turns], [x / trials for x in falls],
            [x / trials for x in uses], at_hp / thrown if thrown else 1.0)


_ITEM = {"Poke": "ITEM_POKE_BALL", "Great": "ITEM_GREAT_BALL", "Ultra": "ITEM_ULTRA_BALL"}
COMBO_FROM = 20         # expected throws from which a second weakening step is looked for
# Of each kind of step, the hardest hitters tried. The strongest three can be moves that go
# badly together: Shock Wave and then Surf, not among them, saves 8 throws on one Zapdos.
STRONG, LIGHT = 4, 2
# A hit no member can make safely is still worth making on a catch that can be tried again:
# most of the time it leaves the wild one standing, and a knock-out costs only the walk to
# the next one (`again`). Up to this chance of one, at the highest level the member may have.
RISK_MAX = 0.25
RARE_STEP = 0.1         # expected uses under which a second step is left out


def advise(species, levels, party, ball="Poke", badges=NO_BADGES, again=None):
    """The catch plan for one wild `species` (const) found at `levels` ([(level, share of
    the encounters)], wild_levels), from `party`: [{"species", "name", "level", "moves":
    [move consts](, "top", "frail": one fetched from the PC)}], thrown at with `ball`,
    with the badge boosts the player holds (`badges`: (Attack, Sp. Atk)); `again`: the
    turns it takes to meet another one (find_again), None where there is no other. -> {
      steps: [{by, level, move, until, uses}]: the weakening, at most two steps, each a
        member using a move `until` (ONCE, TO_YELLOW, TO_RED, TO_ONE_HP) the bar says to
        stop; `uses`: how often on average;
      by, byLevel, move, hits: the first step's member, level, move and uses (rounded,
        at least 1); then: None or {by, level, move, hits, until}: the second step's;
      hp: the mean HP fraction the weakening ends on; bands: [[lowest level, hits, hp]];
      byFaint: the chance a member that weakens faints (the next step goes on, or the
        balls are thrown from where it had got to: that is in the count): before its hits
        are done where another stands in front after them (`wall`, or the status user), else
        before the catch;
      statusBy, statusMove, status ("none"), statusLevel: who uses which status move,
        at what level; faint: the chance it faints before its job is done; first: it
        surely moves before the wild Pokémon;
      wall, wallStands: on a long catch, the member of the party to keep in front while
        the balls are thrown, and how many of the wild Pokémon's actions it stands on
        average (-1: it cannot be hurt);
      walls: every member as (name, wallStands), the best wall first (absent where no
        wall is named);
      mends: the wild one heals itself, and the weakening is done again each time its
        bar fills up (_mending: `uses` and `turns` are the whole battle's);
      risk: the chance the one hit knocks it out, where no member has a safe one (never 0
        there: a member raised with full effort values may still do it; _risked:
        `throws` and `turns` then count finding the next one), else 0;
      now: True where it is thrown at once (FLEES); traps: the wild one can trap;
      hitsFirst: the weakening comes before the status move (else its user leads);
      spread: on a long catch, how those throws are spread over its battles, ((share,
        (expected throws per ball of BALLS)), ...): what a reserve is reckoned on;
      throws: {ball: expected throws under this plan}, turns: expected turns that are
        no throw, with `ball`; turnsBy, faintBy: {ball: those two, thrown at with it}}.
    The plan with the lowest expected cost in `ball`s and turns (TURN_YEN) wins, so a
    hit or a status that saves less than its turns cost with that ball is left out."""
    key = (species, tuple(levels), tuple((m["species"], m["name"], m["level"], m.get("top", m["level"]),
                                           tuple(m["moves"]), bool(m.get("frail"))) for m in party), ball, tuple(badges), again)
    out = dict(_advise(*key))
    return {**out, "throws": dict(out["throws"]), "turnsBy": dict(out["turnsBy"]), "faintBy": dict(out["faintBy"]), "byFaintBy": dict(out["byFaintBy"] or ()),
            "bands": [list(b) for b in out["bands"]], "steps": [dict(x) for x in out["steps"]],
            "then": dict(out["then"]) if out["then"] else None}


def _step_plans(species, lv, party, badges):
    """Every weakening tried: [()] and tuples of one or two steps (member, move, until).
    Of each kind of step the hardest hitters (the fewest turns): STRONG that go on until
    the bar is yellow, LIGHT that are used once, LIGHT that go on until it is red, and
    every False Swipe. A second step goes lower than the first (red or 1 HP after
    yellow or one hit), carries on after a single hit, or is another member's with the
    same aim, for when the first one faints."""
    typical = E.make_mon(species, lv[0], moves=[], ability=_abilities(species)[0])
    has = {"atk": badges[0], "spatk": badges[1]}
    kinds = {ONCE: [], TO_YELLOW: [], TO_RED: [], TO_ONE_HP: []}
    for n, m in enumerate(party):
        me = E.make_mon(m["species"], m["level"], moves=list(m["moves"]))
        for mv in m["moves"]:
            if E.MOVES[mv]["effect"] not in PLAIN: continue
            hit = (lambda rolls: sum(rolls) / len(rolls))(E.damage_rolls(me, typical, mv, badges=has)) * (E.MOVES[mv]["accuracy"] or 100)
            if hit <= 0: continue
            for until in safe_untils(m["species"], m["top"], m["moves"], mv, species, lv, badges):
                kinds[until].append((-hit, n, mv, (m, mv, until)))
    for xs in kinds.values(): xs.sort(key=lambda x: x[:3])
    yellow = [x[3] for x in kinds[TO_YELLOW][:STRONG]]
    # one hit that the bar rule could not make: it takes more than a green bar is sure to hold
    once = [x[3] for x in kinds[ONCE] if TO_YELLOW not in
            safe_untils(x[3][0]["species"], x[3][0]["top"], x[3][0]["moves"], x[3][1], species, lv, badges)][:LIGHT]
    red = [x[3] for x in kinds[TO_RED][:LIGHT]]
    swipe = [x[3] for x in kinds[TO_ONE_HP]]
    singles = yellow + once + red + swipe
    pairs = []
    for a in yellow + once:
        for b in red + swipe + yellow:
            if b is a: continue
            # the same aim twice is a stand-in: another member's
            if b[2] == a[2] and b[0]["name"] == a[0]["name"]: continue
            pairs.append((a, b))
    return [()] + [(x,) for x in singles], pairs


@functools.lru_cache(maxsize=None)
def _knocks_out(member, move, wild, levels, badges, at):
    """The chance one use of a move knocks a wild one out, over its level, HP and IVs,
    the damage rolls, critical hits and misses: `member` (species, moves) at level `at`."""
    out = 0.0
    for l, share in levels:
        for part, rolls in _classes(_crits(member, at, move, wild, l, badges, _rolls_by_iv(member[0], at, member[1], move, wild, l, badges)[1])):
            out += share * part * sum(p * q for top, p in hp_spread(wild, l) for r, q in rolls if r >= top)
    return out


def _crits(member, at, move, wild, l, badges, by_iv):
    """`by_iv` (_rolls_by_iv's: {defense IV: rolls}) with the critical hits a move makes at its own rate (Cmd_critcalc) in: the
    other weakenings stop far enough above 0 HP for one (safe_untils), this one does not."""
    me = E.make_mon(member[0], at, moves=list(member[1]))
    if E.MOVES[move]["effect"] in SET_AMOUNT: return by_iv
    acc, out = (E.MOVES[move]["accuracy"] or 100) / 100, {}
    for iv, rolls in by_iv.items():
        foe = E.make_mon(wild, l, ivs_flat=iv, moves=[], ability=_abilities(wild)[0])
        p = E.crit_chance(move, foe["ability"])
        hard = E.damage_rolls(me, foe, move, crit=True, badges={"atk": badges[0], "spatk": badges[1]})
        out[iv] = tuple([(r, q * (1 - p) if r else q) for r, q in rolls] + [(r, acc * p / len(hard)) for r in hard])
    return out


def _risked(species, levels, m, mv, badges, again):
    """One use of a move that may knock the wild one out, then balls: ({ball: throws},
    turns, {ball: the chance the member faints before the catch}, the chance of the knock-out, the mean HP fraction
    the balls are thrown at) of the whole catch. After a knock-out the next one is looked
    for (`again` turns) and it starts over. A member that faints, or is paralysed and
    loses the turn, before its use leaves the balls to be thrown at full HP."""
    member, rate = (m["species"], tuple(m["moves"])), E.SPECIES[species]["catchRate"]
    ko, turns, hp, throws, falls = 0.0, 0.0, 0.0, [0.0] * len(BALLS), [0.0] * len(BALLS)
    for l, share in levels:
        blocked, alive, _f, stuns, _calm = against = _foe(m["species"], m["level"], member[1], species, l)
        ahead = outruns(m["species"], m["level"], species, l)
        # it acts first and stands, or the wild one does and leaves it able to
        used = ahead + (1 - ahead) * alive[1] * (1 - stuns * (1 - PARALYSED_MOVES))
        turns += share / (1 - blocked)
        out = 0.0
        for part, rolls in _classes(_crits(member, m["level"], mv, species, l, badges,
                                           _rolls_by_iv(m["species"], m["level"], member[1], mv, species, l, badges)[1])):
            for top, p in hp_spread(species, l):
                for r, q in [(r, q * used) for r, q in rolls] + [(0, 1 - used)]:
                    w = part * p * q
                    if r >= top: out += w; continue
                    hp += share * w * (top - r) / top
                    for k, b in enumerate(BALLS):
                        chance = CAP.chance_at(rate, b, top - r, top)
                        throws[k] += share * w / chance
                        # it stays in front while the balls are thrown
                        falls[k] += share * w * alive[1] * _falls_throwing(against, 1, False, chance)
        ko += share * out
        for k in range(len(BALLS)): falls[k] += share * ((1 - ahead) * (1 - alive[1]) + ahead * (1 - alive[1]) * (1 - out))
    more = 1 / (1 - ko)
    return {b: t * more for b, t in zip(BALLS, throws)}, (turns + ko * again) * more, {b: min(1.0, f * more) for b, f in zip(BALLS, falls)}, ko, hp * more


@functools.lru_cache(maxsize=200_000)
def _advise(species, levels, party, ball, badges, again):
    lv = tuple(l for l, _ in levels)
    flees, heals, traps = wild_ways(species, lv)
    party = [dict(zip(("species", "name", "level", "top", "moves", "frail"), m)) for m in party]
    def foe(m, l): return _foe(m["species"], m["level"], tuple(m["moves"]), species, l)

    @functools.lru_cache(maxsize=None)
    def weakened(n, l, slowed=False):
        return _policy(species, l, tuple((m["species"], m["name"], m["level"], tuple(m["moves"]), mv, until)
                                         for m, mv, until in plans[n]), badges, slowed)

    def led(holder, smv, l):
        """A paralysis put on before anybody hits -> (the chance its user faints before
        the move lands, the turns that takes). Neither depends on the ball."""
        blocked, alive, first, stuns, calm = foe(holder, l)
        _t, u, f = _chain(E.MOVES[smv]["effect"], (E.MOVES[smv]["accuracy"] or 100) / 100, first, blocked,
                          calm if stuns else alive, 1.0, 1.0, stuns, alive if stuns else None)[0]
        return f, u

    def blend(n, l, status):
        """[(share, _policy's answer)]: how the hitting goes. After a lead whose paralysis
        landed the wild Pokémon loses a quarter of its turns; where the lead fainted
        first it loses none."""
        if not (status and status[2] and plans[n]): return [(1.0, weakened(n, l))]
        f, _u = led(status[0], status[1], l)
        return [(1 - f, weakened(n, l, True)), (f, weakened(n, l))]

    def total(n, status):
        """Share-weighted (throws by ball, turns by ball, the chance the status user
        faints by ball: a dearer ball ends the battle sooner, the chance a member that
        weakens faints) of weakening n; status: (holder, move const, it leads) or None."""
        holder, smv, lead = status or (None, None, False)
        hitters = {m["name"] for m, _, _ in plans[n]}
        throws, turns, faint, falls = {b: 0.0 for b in BALLS}, {b: 0.0 for b in BALLS}, {b: 0.0 for b in BALLS}, 0.0
        for l, share in levels:
            st = None
            if holder:
                blocked, alive, first, stuns, calm = foe(holder, l)
                st = (E.MOVES[smv]["effect"], (E.MOVES[smv]["accuracy"] or 100) / 100, first, blocked, alive,
                      holder["name"], lead, stuns, calm)
            if lead and hitters:
                # paralysis first: it is on for the hits and the throws, or its user fainted
                # and both are made on a wild Pokémon that is awake and well
                at = _STATUS_AT[STATUS[st[0]]]
                f, u = led(holder, smv, l)
                slow, plain = weakened(n, l, True), weakened(n, l)
                for k, b in enumerate(BALLS):
                    throws[b] += share * ((1 - f) * sum(p / key[k][at] for (key, *_), p in slow[0])
                                          + f * sum(p / key[k][0] for (key, *_), p in plain[0]))
                    # (the change to the first that hits is a turn, and in _policy's; for a
                    # lead that fainted there is none)
                    turns[b] += share * (u + (1 - f) * slow[2] + f * plain[2])
                    faint[b] += share * f
                falls += share * sum(w * p for w, res in ((1 - f, slow), (f, plain)) for (*_x, ever, _par), p in res[0] if ever)
                continue
            ends, _uses, took, _frac = weakened(n, l)
            # a change of member between the hits and the status move is a turn, but for one
            # that comes in where the last to hit fainted
            swap = sum(p for (_o, _prev, _j, fell, *_), p in ends if not fell) if holder and hitters and holder["name"] not in hitters else 0.0
            for k, b in enumerate(BALLS):
                th, tu, fa = _price(ends, hitters, k, st)
                throws[b] += share * th
                turns[b] += share * (took + tu + swap)
                faint[b] += share * fa
            falls += share * sum(p for (*_x, ever, _par), p in ends if ever)
        return throws, turns, faint, falls

    def fallen(n, status, b):
        """The chance a member that hits has fainted by the time ball `b` catches it, where
        the last of them stays in front (nobody, or a lead, has the status move)."""
        by, k, out = {m["name"]: m for m, _, _ in plans[n]}, BALLS.index(b), 0.0
        for l, share in levels:
            f = led(status[0], status[1], l)[0] if status else 1.0
            for part, slow in ((1 - f, True), (f, False)):
                if part <= 0: continue
                at = _STATUS_AT[STATUS[E.MOVES[status[1]]["effect"]]] if slow else 0
                for (key, prev, j, _fell, ever, par), p in weakened(n, l, slow)[0]:
                    m = by[prev]
                    out += share * part * p * (1.0 if ever else _falls_throwing(
                        _foe(m["species"], m["level"], tuple(m["moves"]), species, l, slow), j, par, key[k][at]))
        return out

    def spread(n, status):
        """((share of the battles, (expected throws per ball of BALLS)), ...) of a plan, by
        how its weakening and its status end. The throws of one battle are geometric; those
        of all of them together are not, as the ones that ended badly take the long tail."""
        holder, smv, lead = status or (None, None, False)
        hitters, out = {m["name"] for m, _, _ in plans[n]}, collections.Counter()
        def put(p, key, at): out[tuple(1 / key[k][at] for k in range(len(BALLS)))] += p
        at = _STATUS_AT[STATUS[E.MOVES[smv]["effect"]]] if holder else 0
        for l, share in levels:
            if lead and hitters:
                f, _u = led(holder, smv, l)
                for part, res, x in ((1 - f, weakened(n, l, True), at), (f, weakened(n, l), 0)):
                    for (key, *_), p in res[0]: put(share * part * p, key, x)
                continue
            if holder:
                blocked, alive, first, stuns, calm = foe(holder, l)
                st = (E.MOVES[smv]["effect"], (E.MOVES[smv]["accuracy"] or 100) / 100, first, blocked, alive,
                      holder["name"], lead, stuns, calm)
            for end, p in weakened(n, l)[0]:
                if not holder: put(share * p, end[0], 0); continue
                one = [_price(((end, 1.0),), hitters, k, st) for k in range(len(BALLS))]
                if STATUS[st[0]] == "paralysis":
                    # it is on for every throw, or its user fainted first and it is on for none
                    put(share * p * (1 - one[0][2]), end[0], at); put(share * p * one[0][2], end[0], 0)
                else: out[tuple(t for t, _u, _f in one)] += share * p
        return tuple((p, ts) for ts, p in sorted(out.items()) if p > 0)

    def cost(t): return t[0][ball] * (E.ITEMS[_ITEM[ball]]["price"] + TURN_YEN) + t[1][ball] * TURN_YEN
    def rank_of(t): return cost(t)
    # a second step is one more thing to follow: it has to save a turn's worth to be said
    def rank(t, n): return cost(t) + TURN_YEN * max(0, len(plans[n]) - 1)
    # every way to weaken it, cheapest first; the status plans are tried on the best few
    plans, pairs = _step_plans(species, lv, party, badges) if not (flees or heals) else ([()], [])
    scored = sorted(((total(n, None), n) for n in range(len(plans))), key=lambda x: (rank(*x), x[1]))
    if scored[0][0][0]["Poke"] >= COMBO_FROM:
        # a long catch: a second step may go lower, or stand in for the first
        for pair in pairs:
            plans.append(pair)
            # a second step that is all but never reached (a stand-in for a member that
            # all but never faints) is not worth saying
            if sum(share * weakened(len(plans) - 1, l)[1][1] for l, share in levels) < RARE_STEP:
                plans.pop(); weakened.cache_clear()
                continue
            scored.append((total(len(plans) - 1, None), len(plans) - 1))
        scored.sort(key=lambda x: (rank(*x), x[1]))
    best = (rank(*scored[0]), scored[0][1], scored[0][1], None, scored[0][0])
    # the cheapest few, and the one that goes lowest: a status is worth most there
    keep = [n for _, n in scored[:6]]
    low = min(range(len(plans)), key=lambda n: (sum(share * weakened(n, l)[3] for l, share in levels), n))
    for holder, smv in _status_moves(party, species, lv[-1]) if not flees else []:
        mine = [n for n, plan in enumerate(plans) if plan and all(m["name"] == holder["name"] for m, _, _ in plan)]
        for n in dict.fromkeys([0] + keep + [low] + mine):
            names = {m["name"] for m, _, _ in plans[n]}
            # the status user either makes every hit itself or none: one thing at a time
            if holder["name"] in names and len(names) > 1: continue
            other = bool(names) and holder["name"] not in names
            leaves = any(E.MOVES[mv]["effect"] in BLOCKS for _, mv, _ in plans[n])
            # Paralysis lasts, so its user may lead and leave the hits to another: it has
            # stood through nothing yet. A sleep is spent while another hits, so a sleep
            # move comes after the hits, and not after one that may paralyse or freeze it
            # first: the sleep move would fail.
            for lead in ((True, False) if other and E.MOVES[smv]["effect"] == "PARALYZE" else (False,)):
                if leaves and not lead: continue
                t = total(n, (holder, smv, lead))
                cand = (rank(t, n), len(plans) + 2 * n + lead, n, (holder, smv, lead), t)
                if cand[:2] < best[:2]: best = cand
    _, _, n_best, status, (throws, turns, faint, falls) = best
    plan = plans[n_best]
    # one that heals: weakened again each time its bar fills up, where that is cheaper
    # than its best awake at full HP or with a status
    mend = None
    if heals and not flees:
        singles = [p for p in _step_plans(species, lv, party, badges)[0] if len(p) == 1 and p[0][2] in (TO_YELLOW, TO_RED)]
        singles += [(a, b) for (a,) in singles for (b,) in singles if a[2] == b[2] and a[0]["name"] != b[0]["name"]]
        def mending(plan, trials):
            """_mending over the levels it turns up at, weighed by the table's odds."""
            args = tuple((m["species"], m["name"], m["level"], tuple(m["moves"]), mv, until) for m, mv, until in plan)
            res = [(share, _mending(species, l, args, badges, max(trials // 5, round(trials * share)))) for l, share in levels]
            add = lambda k: [sum(share * r[k][x] for share, r in res) for x in range(len(res[0][1][k]))]
            return dict(zip(BALLS, add(0))), dict(zip(BALLS, add(1))), dict(zip(BALLS, add(2))), add(3), sum(share * r[4] for share, r in res)
        tried = sorted(((rank_of(mending(p, MENDING_TRY)) + TURN_YEN * (len(p) - 1), k) for k, p in enumerate(singles)))
        if tried:
            chosen = singles[tried[0][1]]
            got = mending(chosen, MENDING_TRIALS)
            if rank_of(got) + TURN_YEN * (len(chosen) - 1) < best[0]: mend = got; plan = chosen; status = None
    if mend: throws, turns = mend[0], mend[1]
    # nobody has a safe hit: one that probably leaves it standing, where there is another
    # to meet if it does not, and where that is cheaper than what there is
    risk = None
    if again is not None and not (plan or flees or heals):
        for m in party:
            if m["frail"]: continue
            for mv in m["moves"]:
                if E.MOVES[mv]["effect"] not in PLAIN or no_effect(mv, species): continue
                if _knocks_out((m["species"], tuple(m["moves"])), mv, species, levels, badges, m["top"]) > RISK_MAX: continue
                got = _risked(species, levels, m, mv, badges, again)
                price_of = got[0][ball] * (E.ITEMS[_ITEM[ball]]["price"] + TURN_YEN) + got[1] * TURN_YEN
                if got[4] < 1 - 1e-9 and price_of < min(best[0], risk[0] if risk else math.inf): risk = (price_of, m, mv, got)
    if risk:
        _, m, mv, (throws, took, falls, _ko, _hp) = risk
        plan, status, turns = ((m, mv, ONCE),), None, {b: took for b in BALLS}
    uses = [1.0] if risk else mend[3] if mend else [sum(share * w * res[1][k] for l, share in levels for w, res in blend(n_best, l, status)) for k in range(len(plan))]
    mean_hp = round(risk[3][4], 3) if risk else round(mend[4], 3) if mend else round(sum(share * w * res[3] for l, share in levels for w, res in blend(n_best, l, status)), 3)
    steps = [{"by": m["name"], "level": m["level"], "move": E.MOVES[mv]["name"], "until": until, "uses": round(u, 1)}
             for (m, mv, until), u in zip(plan, uses)]
    hits = max(1, round(uses[0])) if plan else 0
    # Who stands in front while the balls are thrown is told on a long catch (`wall`). On any
    # other it is the last that hit, and what may befall it until the catch counts too.
    own = [m for m in party if not m["frail"]]
    walled = len(lv) == 1 and bool(own) and not flees and throws[ball] >= COMBO_FROM
    falls_by = falls if risk else mend[2] if mend else \
        {b: falls if walled or not plan or (status and not status[2]) else fallen(n_best, status, b) for b in BALLS}
    same = bool(status) and bool(plan) and status[0]["name"] == plan[0][0]["name"]
    out = {"by": steps[0]["by"] if plan else None, "move": steps[0]["move"] if plan else None,
           "byLevel": steps[0]["level"] if plan else 0,
           "hits": hits, "bands": ((lv[0], hits, mean_hp),), "hp": mean_hp,
           "steps": tuple(tuple(x.items()) for x in steps),
           "then": tuple({"by": steps[1]["by"], "level": steps[1]["level"], "move": steps[1]["move"],
                          "hits": max(1, round(uses[1])), "until": steps[1]["until"]}.items()) if len(plan) > 1 else None,
           "byFaint": 0.0 if same or not plan else falls_by[ball],
           # (it stays in front for as long as the balls miss, so that goes by the ball)
           "byFaintBy": tuple(falls_by.items()) if plan and not same else None,
           "statusBy": None, "statusMove": None, "status": "none", "statusLevel": 0,
           "faint": 0.0, "first": False, "hitsFirst": False, "wall": None, "wallStands": 0,
           "now": flees, "traps": traps, "mends": bool(mend), "risk": max(1e-4, round(risk[3][3], 4)) if risk else 0, "throws": tuple(throws.items()), "turns": turns[ball],
           "turnsBy": tuple(turns.items()), "faintBy": tuple((b, faint[b] if status else 0.0) for b in BALLS)}
    if status:
        holder, smv, lead = status
        out["hitsFirst"] = bool(plan) and not lead
        out.update(statusBy=holder["name"], statusMove=E.MOVES[smv]["name"], statusLevel=holder["level"],
                   status=STATUS[E.MOVES[smv]["effect"]], faint=faint[ball],
                   first=all(foe(holder, l)[2] for l in lv))
    if not (mend or risk or flees) and throws["Poke"] >= COMBO_FROM: out["spread"] = spread(n_best, status)
    if walled:
        # who stands in front while the balls are thrown: the one that stands the most actions
        stands = lambda x: sum(foe(x, lv[0])[1][1:])
        # best first, so that whoever a fetch leaves in the PC can be passed over (balls._seats)
        walls = tuple((x["name"], -1 if foe(x, lv[0])[1][-1] > 1 - 1e-9 else round(stands(x)))
                      for x in sorted(own, key=lambda x: (-stands(x), x["name"])))
        out.update(wall=walls[0][0], wallStands=walls[0][1], walls=walls)
    return tuple(out.items())


@functools.lru_cache(maxsize=1)
def _static_levels():
    import training_cost
    return training_cost._script_levels()       # setwildbattle SPECIES, level


def find_again(step, name):
    """The turns it takes to meet another one at a stop, None where there is none (a
    scripted battle): the encounters it takes at the table's odds, each found as a grind
    finds its fights (training.py: the walk between two, or the casts) and the ones of
    something else run from in a turn."""
    import training as T
    got = _table_odds(step, name)
    if not got: return None
    odds, (rate, method) = got
    find = T._fish_seconds(method) if "rod" in method else (walking.steps_per_encounter(rate) or 0) * T.SEC_PER_STEP
    return round(100 / sum(odds.values()) * (find + T.SEC_PER_FIGHT + T.SEC_PER_TURN) / T.SEC_PER_TURN, 1)


_TABLE = {"grass/cave": "land_mons", "surfing": "water_mons"}

def wild_levels(step, name):
    """((level, share), ...), lowest level first: the odds of each level the stop's
    encounter table has `name` at. A slot is rolled by its rate and its level evenly
    between its two ends (ChooseWildMonIndex_*, ChooseWildMonLevel, src/wild_encounter.c;
    the slots of the stop's method on its map, data/wild.json from
    src/data/wild_encounters.json). A scripted battle has the one level its script gives
    (setwildbattle in the map's scripts.inc)."""
    got = _table_odds(step, name)
    if not got: return ((_static_levels().get(_NAME[name], 5), 1.0),)
    odds = got[0]
    total = sum(odds.values())
    return tuple((l, odds[l] / total) for l in sorted(odds))


def _table_odds(step, name):
    """({level: its odds in 100 encounters}, (the table's encounter rate, the method)) of
    the stop's encounter table, None where the stop has none."""
    import balls
    sp, seen = _NAME[name], None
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
                seen = tbl.get("encounterRate", 0), method
    return (odds, seen) if odds else None
