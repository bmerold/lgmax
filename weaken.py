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
full effort values in the stat it hits with, the Attack and Sp. Atk badge boosts, its
highest possible level `top`), on the top roll. A move is used "until yellow" only
where that top roll is under the least HP a green bar can mean (GetHPBarLevel: more than
24 of the bar's 48 pixels, so just over half), "until red" where it is under the least
a yellow one can (more than 9 pixels, a fifth): it is only ever used while the bar is
that colour (`safe_untils`). A critical hit (1 in 16 a hit, Cmd_critcalc) may still faint
it: in grass the next one is a few steps away, and before a battle that can't be had
again the page says to save. Where the rule stops is not one figure: every damage roll
and miss of every use is followed against a typical specimen (IVs 15) with the badge
boosts the player holds at that stage and no more (`badges`: the Boulder Badge's Attack,
the Volcano Badge's Sp. Atk, optimize.badges_for), over each HP IV the wild one may have
(`_policy`), and each ending is priced at the ROM's own integer odds (capture.chance_at),
so the cliff at half HP for catch rate 3 is real: a bar just turned yellow can still be
a hair above half.
The member that weakens may faint too, and the rule is priced over that: it stands one of
the wild Pokémon's actions for every use it makes, and where it faints the next step
goes on or the balls are thrown from the HP it had reached. A move has the PP for its
uses, at two a use against Pressure (the birds), with the uses a Protect or Detect
wastes counted.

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
    not hold, so there is none (a status still helps);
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
Struggles after some 75 actions), the user's Defense badge boosts, a held Berry. Moves
that hit more than once, charge, recharge, recoil or confuse are not used to weaken.
The advice is per level the wild one turns up at, and per ball: the ROM's odds are
`catchRate * ballMultiplier / 10 * (3 * maxHP - 2 * hp) / (3 * maxHP)` in integers, then
the status (Cmd_handleballthrow), so at catch rate 3 a Poké Ball gains nothing below half
HP (yellow is enough), a Great Ball gains once more at 3/8 and an Ultra Ball at 1/4, and
none of them gains from there down to 1 HP: False Swipe buys a bird nothing a red bar
does not. The weakening and the ball are therefore chosen together (`advise(..., ball)`):
a step is planned only where it pays for its turns with the ball that is thrown.
"""
import collections, functools, math, re
import abilities as A
import capture as CAP
import engine as E

# Damaging effects (data/moves.json `effect`, from src/data/battle_moves.h) that do their
# damage and nothing the next hit depends on. The status goes on before any of them, so
# one whose secondary effect is a status cannot block it.
PLAIN = frozenset({
    "HIT", "ABSORB", "ACCURACY_DOWN_HIT", "ALWAYS_HIT", "ATTACK_DOWN_HIT", "BRICK_BREAK",
    "DRAGON_RAGE", "SONICBOOM", "LEVEL_DAMAGE", "FALSE_SWIPE", "FLINCH_HIT",
    "HIGH_CRITICAL", "PARALYZE_HIT", "FREEZE_HIT", "SPEED_DOWN_HIT",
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
CHAIN_ROUNDS = 5000     # of the last state's own equation: each round is one more sleep cycle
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
# The worst case: both boosts and full effort values (255 a stat, a quarter of them in
# the stat: CalculateMonStats), whatever the player has. The typical rolls take the
# boosts the stage has (`badges`: (Attack, Sp. Atk)).
_BADGES = {"atk": True, "spatk": True}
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
def _top_hit(species, top, moves, move, wild, level):
    """(the hardest `move` can hit the weakest wild one of `level`, that one's HP): the
    strongest the member could be on the weakest specimen, the top roll."""
    physical = E.move_type_for(E.make_mon(species, top, moves=list(moves)), move) in E.PHYSICAL_TYPES
    hitter = E.make_mon(species, top, ivs_flat=31, evs=_EVS, nature=_BOOST[physical], moves=list(moves))
    worst = hp = 0
    for ab in _abilities(wild):
        w = E.make_mon(wild, level, ivs_flat=0, nature=_SOFT[physical], moves=[], ability=ab)
        worst, hp = max(worst, max(E.damage_rolls(hitter, w, move, badges=_BADGES))), w["stats"]["hp"]
    return worst, hp


def safe_untils(species, top, moves, move, wild, levels):
    """The ways `move` can be used on a wild one of any of `levels` without fainting it,
    whatever the game rolls: False Swipe always (it leaves 1 HP, Cmd_adjustnormaldamage);
    once, where its top roll leaves the weakest specimen standing from full; until the
    bar turns yellow, where the top roll is under the least HP a green bar can mean
    (it is only used while the bar is green); until it turns red, the same for yellow."""
    if E.MOVES[move]["effect"] == "FALSE_SWIPE": return (TO_ONE_HP,)
    out = {ONCE, TO_YELLOW, TO_RED}
    for l in levels:
        worst, hp = _top_hit(species, top, tuple(moves), move, wild, l)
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


@functools.lru_cache(maxsize=None)
def _foe(species, level, moves, wild, wlevel):
    """What standing in front of a wild one of `wlevel` awake costs a status user ->
    (the chance an action of it is Protect or Detect, (the chance the user still stands
    after j actions that are not, j = 0..), does the user surely move first)."""
    me = E.make_mon(species, level, moves=list(moves))
    known = E.default_moveset(wild, wlevel)
    foe = E.make_mon(wild, wlevel, moves=known, ability=_abilities(wild)[0])
    hard = [mv for mv in known if E.MOVES[mv]["effect"] not in BLOCKED_BY]
    hit = collections.Counter()
    for mv in hard:
        prof = E.move_profile(foe, me, mv) if E.MOVES[mv]["power"] > 0 else None
        lands = (prof["accuracy"] / 100) if prof else 0.0
        hit[0] += (1 - lands) / len(hard)
        for dmg, p in (prof["dist"] if prof else {}).items(): hit[dmg] += lands * p / len(hard)
    hp, alive = {me["stats"]["hp"]: 1.0}, [1.0]
    if not hard: hit[0] = 1.0
    while alive[-1] > 1e-6 and len(alive) <= ACTIONS_CAP:
        nxt = collections.Counter()
        for h, p in hp.items():
            for dmg, q in hit.items():
                if h > dmg: nxt[h - dmg] += p * q
        hp = nxt; alive.append(sum(hp.values()))
    slow = E.make_mon(species, level, ivs_flat=0, moves=list(moves))["stats"]["speed"]
    quick = E.make_mon(wild, wlevel, ivs_flat=31, nature=_QUICK, moves=[])["stats"]["speed"]
    return 1 - len(hard) / len(known) if known else 0.0, tuple(alive), slow > quick


def _stands(alive, j):
    """The chance a Pokémon with `alive` (_foe) still stands after j actions: past the
    ones followed, it goes on falling at the last rate seen."""
    last = len(alive) - 1
    if j <= last: return alive[j]
    if alive[last] <= 1e-6 or last == 0: return alive[last] if last == 0 else 0.0
    return alive[last] * (alive[last] / alive[last - 1]) ** (j - last)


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


@functools.lru_cache(maxsize=None)
def _chain(effect, acc, first, blocked, alive, pa, px):
    """[(expected throws, expected turns that are no throw, the chance the user faints)]
    by j: from the turn the status user, standing after j wild actions that hit or
    missed, uses its move on the wild Pokémon awake. `effect`: SLEEP, YAWN or PARALYZE,
    `acc`: its accuracy; `first`: the user moves first; `blocked`: the chance a wild
    action is Protect or Detect (the move fails and nothing hits); `alive`: _foe's;
    `pa`, `px`: a throw's odds awake and with the status.
    Every action the user stands through is one more off `alive`, so the states only
    move forward and the values are filled in from the last. The last state followed
    leads back to itself: a user still standing there goes on as it was, falling at
    the last rate seen (none for one the wild Pokémon cannot hurt), so its value is
    the fixed point of its own equation."""
    last = len(alive) - 1
    safe = alive[last] > 1e-6                   # still standing after the actions followed
    tail = 1.0 if not safe else 0.0 if last == 0 else 1 - alive[last] / alive[last - 1]
    awake, fainted = (1 / pa, 0.0, 0.0), (1 / pa, 0.0, 1.0)
    turn, throw, zero = (0.0, 1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    value = {last: awake if safe else fainted}
    def ea(j): return value[min(j, last)]
    def falls(j): return tail if j >= last else 1 - alive[j + 1] / alive[j]
    def struck(j):
        """An action that is no Protect: the user faints, or stands one action on."""
        return _add((falls(j), fainted), (1 - falls(j), ea(j + 1)))
    def asleep(j, n):
        """(value, share that comes back to the same state j) of n throws at the asleep
        odds with the user standing; on the last it wakes and acts, and a Protect then
        leaves the user where it was."""
        v, back = _add((1 - blocked, struck(j))), blocked
        for _ in range(n): v, back = _add((1, throw), (1 - px, v)), (1 - px) * back
        return v, back
    def spread(pairs):
        return _add(*((1 / len(pairs), v) for v, _ in pairs)), sum(b for _, b in pairs) / len(pairs)
    def asleep_alone(n):
        """The same with the user fainted: the next member throws, then it is awake."""
        return ((1 - (1 - px) ** n) / px + (1 - px) ** n / pa, 0.0, 1.0)
    def settled(j, pairs):
        """Sleep that starts with the user at a later state: nothing comes back to here."""
        v, back = spread(pairs)
        return _add((1, v), (back, ea(j)))
    spans = SLEEP_THROWS.get(effect, ())
    alone = _add(*((1 / len(spans), asleep_alone(n)) for n in spans)) if spans else zero
    def state(j):
        f, back = falls(j), 0.0
        if effect == "PARALYZE":
            held = (1 / px, 0.0, 0.0)
            hit = _add((acc, held), (1 - acc, struck(j))) if first else \
                _add((f, fainted), ((1 - f) * acc, held), ((1 - f) * (1 - acc), ea(j + 1)))
        elif effect == "SLEEP":
            if first:
                slept, back = spread([asleep(j, n) for n in spans])
                hit, back = _add((acc, slept), (1 - acc, struck(j))), acc * back
            else:
                hit = _add((f, fainted), ((1 - f) * (1 - acc), ea(j + 1)),
                           ((1 - f) * acc, settled(j + 1, [asleep(j + 1, n) for n in SLEEP_THROWS_SECOND])))
        else:
            # Yawn: the wild Pokémon acts this turn and the next, which is a throw awake,
            # and falls asleep as that one ends whether the user still stands or not
            f2 = falls(j + 1)
            drowsy = _add((1, throw), ((1 - pa) * blocked, settled(j + 1, [asleep(j + 1, n) for n in spans])),
                          ((1 - pa) * (1 - blocked) * f2, alone),
                          ((1 - pa) * (1 - blocked) * (1 - f2), settled(j + 2, [asleep(j + 2, n) for n in spans])))
            gone = _add((1, throw), (1 - pa, alone))
            gone = (gone[0], gone[1], 1.0)
            hit = _add((acc * f, gone), (acc * (1 - f), drowsy), (1 - acc, struck(j))) if first else \
                _add((f, fainted), ((1 - f) * acc, drowsy), ((1 - f) * (1 - acc), ea(j + 1)))
        # A Protect turn is a turn lost and the same state again, and so is a wake-up
        # that was a Protect (`back`): v = turn + blocked * v + (1 - blocked) * (hit + back * v)
        share = (1 - blocked) * (1 - back)
        return _add((1 / share, turn), ((1 - blocked) / share, hit))
    for _ in range(CHAIN_ROUNDS if safe else 0):
        was, value[last] = value[last], state(last)
        if max(abs(a - b) for a, b in zip(was, value[last])) < 1e-9: break
    for j in range(last - 1, -1, -1): value[j] = state(j)
    return tuple(ea(j) for j in range(last + 1))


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


@functools.lru_cache(maxsize=100_000)
def _policy(wild, level, steps, badges):
    """What a weakening does to a wild one of `level`, played by what the player sees.
    `steps`: ((species, name, level, moves, move, until), ...), in order: each member
    uses its move until the bar says so (`until`), it faints or the move's PP is out,
    and a step with nothing to do is passed over (so a second member with the same
    `until` only steps in for one that fell). -> (
      ((odds key, the last member that hit, the wild actions it has stood, it fell,
        somebody fell), share), ...): how the hitting ends;
      (expected uses of each step's move), expected turns the hitting takes, the mean
      HP fraction it ends on).
    Followed over every damage roll and miss of each use, against a typical specimen
    (IVs 15) for the damage and each HP IV for the HP it has (hp_spread). Whoever hits is
    taken to move second (a bird outruns the lot): it stands one wild action for each
    use it makes, and one more coming in after another that still stands; coming in for
    one that fainted is free. A Protect or Detect turn wastes a use and no more."""
    rate = E.SPECIES[wild]["catchRate"]
    typical = E.make_mon(wild, level, moves=[], ability=_abilities(wild)[0])
    has, blocked = {"atk": badges[0], "spatk": badges[1]}, _blocked(wild, level)
    made = []
    for sp, name, lvl, moves, mv, until in steps:
        me = E.make_mon(sp, lvl, moves=list(moves))
        acc = (E.MOVES[mv]["accuracy"] or 100) / 100
        rolls = collections.Counter()
        dmg = E.damage_rolls(me, typical, mv, badges=has)
        for r in dmg: rolls[r] += acc / len(dmg)
        if acc < 1: rolls[0] += 1 - acc
        made.append((name, until, tuple(rolls.items()), _foe(sp, lvl, tuple(moves), wild, level)[1],
                     min(HIT_CAP, pp_uses(mv, wild))))
    ends, uses, turns, frac = collections.Counter(), [0.0] * len(steps), 0.0, 0.0
    for top, part in hp_spread(wild, level):
        # (HP, the last member that hit, the actions it stood, it fell, somebody fell) -> share
        flow = {(top, None, 0, False, False): part}
        for n, (name, until, rolls, alive, cap) in enumerate(made):
            nxt, start = collections.Counter(), collections.defaultdict(collections.Counter)
            for (hp, prev, j, fell, ever), p in flow.items():
                if _stops(until, hp, top) or (prev == name and fell):
                    nxt[hp, prev, j, fell, ever] += p
                elif prev == name: start[j, j, 0, ever][hp] += p
                elif prev is None or fell: start[0, 0, 0, ever][hp] += p
                else:
                    # the action it comes in on is a Protect or Detect as often as any
                    start[1, 0, 1, ever][hp] += p * (1 - blocked)
                    if blocked: start[0, 0, 1, ever][hp] += p * blocked
            for (base, stood, swap, ever), left in start.items():
                turns += swap * sum(left.values())
                i = 0
                while left:
                    mass = sum(left.values())
                    # the PP may be out before the next use (the Protect turns spent some)
                    had = _pp_lasts(cap, blocked, i)
                    has_pp = _pp_lasts(cap, blocked, i + 1) / had if had > 0 else 0.0
                    if has_pp < 1:
                        for hp, p in left.items(): nxt[hp, name, base + i, False, ever] += p * (1 - has_pp)
                        left = collections.Counter({hp: p * has_pp for hp, p in left.items()})
                        mass *= has_pp
                    if mass < 1e-12:
                        for hp, p in left.items(): nxt[hp, name, base + i, False, ever] += p
                        break
                    i += 1
                    turns += mass / (1 - blocked)
                    # (before its first use it has stood `stood` for sure: the action it
                    # came in on is still to be stood)
                    was = _stands(alive, stood if i == 1 else base + i - 1)
                    up = _stands(alive, base + i) / was if was > 0 else 0.0
                    uses[n] += mass * up
                    after = collections.Counter()
                    for hp, p in left.items():
                        if up < 1: nxt[hp, name, base + i - 1, True, True] += p * (1 - up)
                        for r, q in rolls: after[max(1, hp - r)] += p * up * q
                    left = collections.Counter()
                    for hp, p in after.items():
                        if until == ONCE or _stops(until, hp, top): nxt[hp, name, base + i, False, ever] += p
                        else: left[hp] += p
            flow = nxt
        for (hp, prev, j, fell, ever), p in flow.items():
            ends[_odds_key(rate, hp, top), prev, j, fell, ever] += p
            frac += p * hp / top
    return tuple(ends.items()), tuple(uses), turns, frac


def _price(ends, hitters, bi, status=None):
    """(expected throws, expected turns of the status move, the chance the status user
    faints) of the ball BALLS[bi] after a weakening that ends as `ends` (_policy).
    `hitters`: the names that hit; `status`: None or (effect, accuracy, moves first,
    blocked, alive, the user's name, lead: it uses its move before anybody hits).
    A status user that is the one that hits uses its move with the actions its hits
    cost it already taken, and where it fell hitting the balls are thrown awake. Any
    other has faced one action coming in after a hitter that still stands (none after
    one that fainted, or where it leads); that one was a Protect with chance `blocked`."""
    th = tu = fa = 0.0
    if not status:
        return sum(p / key[bi][0] for (key, *_), p in ends), 0.0, 0.0
    effect, acc, first, blocked, alive, holder, lead = status
    same, last, at = holder in hitters, len(alive) - 1, _STATUS_AT[STATUS[effect]]
    for (key, prev, j, fell, _ever), p in ends:
        pa, px = key[bi][0], key[bi][at]
        if same and fell:
            th += p / pa; fa += p
            continue
        chain = _chain(effect, acc, first, blocked, alive, pa, px)
        if same:
            t, u, f = chain[min(j, last)]
            th += p * t; tu += p * u; fa += p * f
            continue
        faced = 0 if lead or prev is None or fell else 1
        for i in range(faced + 1):
            took = math.comb(faced, i) * (1 - blocked) ** i * blocked ** (faced - i)
            stood = _stands(alive, i)
            t, u, f = chain[min(i, last)]
            th += p * took * ((1 - stood) / pa + stood * t)
            tu += p * took * stood * u
            fa += p * took * ((1 - stood) + stood * f)
    return th, tu, fa


_ITEM = {"Poke": "ITEM_POKE_BALL", "Great": "ITEM_GREAT_BALL", "Ultra": "ITEM_ULTRA_BALL"}
COMBO_FROM = 20         # expected throws from which a second weakening step is looked for
STRONG, LIGHT = 3, 2    # of each kind of step: the hardest hitters tried
RARE_STEP = 0.1         # expected uses under which a second step is left out


def advise(species, levels, party, ball="Poke", badges=NO_BADGES):
    """The catch plan for one wild `species` (const) found at `levels` ([(level, share of
    the encounters)], wild_levels), from `party`: [{"species", "name", "level", "moves":
    [move consts](, "top", "frail": one fetched from the PC)}], thrown at with `ball`,
    with the badge boosts the player holds (`badges`: (Attack, Sp. Atk)). -> {
      steps: [{by, level, move, until, uses}]: the weakening, at most two steps, each a
        member using a move `until` (ONCE, TO_YELLOW, TO_RED, TO_ONE_HP) the bar says to
        stop; `uses`: how often on average;
      by, byLevel, move, hits: the first step's member, level, move and uses (rounded,
        at least 1); then: None or {by, level, move, hits, until}: the second step's;
      hp: the mean HP fraction the weakening ends on; bands: [[lowest level, hits, hp]];
      byFaint: the chance a member that weakens faints at it (the next step goes on, or
        the balls are thrown from where it had got to: that is in the count);
      statusBy, statusMove, status ("none"), statusLevel: who uses which status move,
        at what level; faint: the chance it faints before its job is done; first: it
        surely moves before the wild Pokémon;
      wall, wallStands: on a long catch, the member of the party to keep in front while
        the balls are thrown, and how many of the wild Pokémon's actions it stands on
        average (-1: it cannot be hurt);
      walls: every member as (name, wallStands), the best wall first (absent where no
        wall is named);
      now: True where it is thrown at once (FLEES); traps: the wild one can trap;
      hitsFirst: the weakening comes before the status move (else its user leads);
      throws: {ball: expected throws under this plan}, turns: expected turns that are
        no throw, with `ball`; turnsBy, faintBy: {ball: those two, thrown at with it}}.
    The plan with the lowest expected cost in `ball`s and turns (TURN_YEN) wins, so a
    hit or a status that saves less than its turns cost with that ball is left out."""
    key = (species, tuple(levels), tuple((m["species"], m["name"], m["level"], m.get("top", m["level"]),
                                           tuple(m["moves"]), bool(m.get("frail"))) for m in party), ball, tuple(badges))
    out = dict(_advise(*key))
    return {**out, "throws": dict(out["throws"]), "turnsBy": dict(out["turnsBy"]), "faintBy": dict(out["faintBy"]),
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
            for until in safe_untils(m["species"], m["top"], m["moves"], mv, species, lv):
                kinds[until].append((-hit, n, mv, (m, mv, until)))
    for xs in kinds.values(): xs.sort(key=lambda x: x[:3])
    yellow = [x[3] for x in kinds[TO_YELLOW][:STRONG]]
    # one hit that the bar rule could not make: it takes more than a green bar is sure to hold
    once = [x[3] for x in kinds[ONCE] if TO_YELLOW not in
            safe_untils(x[3][0]["species"], x[3][0]["top"], x[3][0]["moves"], x[3][1], species, lv)][:LIGHT]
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


@functools.lru_cache(maxsize=200_000)
def _advise(species, levels, party, ball, badges):
    lv = tuple(l for l, _ in levels)
    flees, heals, traps = wild_ways(species, lv)
    party = [dict(zip(("species", "name", "level", "top", "moves", "frail"), m)) for m in party]
    def foe(m, l): return _foe(m["species"], m["level"], tuple(m["moves"]), species, l)
    bi = BALLS.index(ball)

    @functools.lru_cache(maxsize=None)
    def weakened(n, l):
        return _policy(species, l, tuple((m["species"], m["name"], m["level"], tuple(m["moves"]), mv, until)
                                         for m, mv, until in plans[n]), badges)

    def total(n, status):
        """Share-weighted (throws by ball, turns by ball, the chance the status user
        faints by ball: a dearer ball ends the battle sooner, the chance a member that
        weakens faints) of weakening n; status: (holder, move const, it leads) or None."""
        holder, smv, lead = status or (None, None, False)
        hitters = {m["name"] for m, _, _ in plans[n]}
        throws, turns, faint, falls = {b: 0.0 for b in BALLS}, {b: 0.0 for b in BALLS}, {b: 0.0 for b in BALLS}, 0.0
        for l, share in levels:
            ends, _uses, took, _frac = weakened(n, l)
            st = None
            if holder:
                blocked, alive, first = foe(holder, l)
                st = (E.MOVES[smv]["effect"], (E.MOVES[smv]["accuracy"] or 100) / 100, first, blocked, alive,
                      holder["name"], lead)
            for k, b in enumerate(BALLS):
                th, tu, fa = _price(ends, hitters, k, st)
                throws[b] += share * th
                # a change of member between the hits and the status move is a turn
                turns[b] += share * (took + tu + (1 if holder and hitters and holder["name"] not in hitters else 0))
                faint[b] += share * fa
            falls += share * sum(p for (_k, _prev, _j, _fell, ever), p in ends if ever)
        return throws, turns, faint, falls

    def cost(t): return t[0][ball] * (E.ITEMS[_ITEM[ball]]["price"] + TURN_YEN) + t[1][ball] * TURN_YEN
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
    uses = [sum(share * weakened(n_best, l)[1][k] for l, share in levels) for k in range(len(plan))]
    mean_hp = round(sum(share * weakened(n_best, l)[3] for l, share in levels), 3)
    steps = [{"by": m["name"], "level": m["level"], "move": E.MOVES[mv]["name"], "until": until, "uses": round(u, 1)}
             for (m, mv, until), u in zip(plan, uses)]
    hits = max(1, round(uses[0])) if plan else 0
    same = bool(status) and bool(plan) and status[0]["name"] == plan[0][0]["name"]
    out = {"by": steps[0]["by"] if plan else None, "move": steps[0]["move"] if plan else None,
           "byLevel": steps[0]["level"] if plan else 0,
           "hits": hits, "bands": ((lv[0], hits, mean_hp),), "hp": mean_hp,
           "steps": tuple(tuple(x.items()) for x in steps),
           "then": tuple({"by": steps[1]["by"], "level": steps[1]["level"], "move": steps[1]["move"],
                          "hits": max(1, round(uses[1])), "until": steps[1]["until"]}.items()) if len(plan) > 1 else None,
           "byFaint": 0.0 if same or not plan else falls,
           "statusBy": None, "statusMove": None, "status": "none", "statusLevel": 0,
           "faint": 0.0, "first": False, "hitsFirst": False, "wall": None, "wallStands": 0,
           "now": flees, "traps": traps, "throws": tuple(throws.items()), "turns": turns[ball],
           "turnsBy": tuple(turns.items()), "faintBy": tuple((b, faint[b] if status else 0.0) for b in BALLS)}
    if status:
        holder, smv, lead = status
        out["hitsFirst"] = bool(plan) and not lead
        out.update(statusBy=holder["name"], statusMove=E.MOVES[smv]["name"], statusLevel=holder["level"],
                   status=STATUS[E.MOVES[smv]["effect"]], faint=faint[ball],
                   first=all(foe(holder, l)[2] for l in lv))
    own = [m for m in party if not m["frail"]]
    if len(lv) == 1 and own and not flees and throws[ball] >= COMBO_FROM:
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


_TABLE = {"grass/cave": "land_mons", "surfing": "water_mons"}

def wild_levels(step, name):
    """((level, share), ...), lowest level first: the odds of each level the stop's
    encounter table has `name` at. A slot is rolled by its rate and its level evenly
    between its two ends (ChooseWildMonIndex_*, ChooseWildMonLevel, src/wild_encounter.c;
    the slots of the stop's method on its map, data/wild.json from
    src/data/wild_encounters.json). A scripted battle has the one level its script gives
    (setwildbattle in the map's scripts.inc)."""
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
    if not odds: return ((_static_levels().get(sp, 5), 1.0),)
    total = sum(odds.values())
    return tuple((l, odds[l] / total) for l in sorted(odds))
