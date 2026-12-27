#!/usr/bin/env python3
"""What a run can really do to a wild Pokémon before and between the balls, and what the
catch then costs in throws and turns.

The catch line used to assume an ideal ("at 1 HP + asleep") that needs False Swipe and a
sleep that never ends. This module plans one catch as the turns it takes:

Weakening. One member uses one damaging move up to MAX_HITS times, as often as is safe;
for a long catch met at one level (the birds) a second move, of the same member or of
another, may follow it: the strong hits first, then a weaker one to creep lower
(`_combos`), every hit counted against the same worst case.
Safe means safe against the worst the game rolls (damage_rolls, engine.py): the weakest
specimen of that level (IVs 0, a nature that lowers the defense the move hits, either
ability) hit by the strongest the member could be (IVs 31, a nature that helps the move,
the Attack and Sp. Atk badge boosts, its highest possible level `top`), the top roll on
every hit. A critical hit (1 in 16 a hit, Cmd_critcalc) may still faint it: in grass the
next one is a few steps away, and before a battle that can't be had again the page says
to save. The HP it is left on is not one figure: every damage roll of every hit is
followed against a typical specimen (IVs 15), and each outcome is priced at the ROM's own
integer odds (capture.chance_at), so the cliff at half HP for catch rate 3 is real.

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
Not modeled: what it does to the member that weakens it and to whoever throws after the
status user has fainted, its own status moves on the user (a paralysed user loses turns)
and its stat changes (Agility makes no user faster than it was counted), the 1-in-4 turn
paralysis costs it, a second status user, PP, EVs, a held Berry. Moves
that hit more than once, charge, recharge, recoil or confuse are not used to weaken.
The advice is per level the wild one turns up at, and per ball: the ROM's odds are
`catchRate * ballMultiplier / 10 * (3 * maxHP - 2 * hp) / (3 * maxHP)` in integers, then
the status (Cmd_handleballthrow), so at catch rate 3 a Poké Ball gains nothing below half
HP while a Great or Ultra Ball still does. The hits and the ball are therefore chosen
together (`advise(..., ball)`): a hit is planned only where it pays for its turn with
the ball that is thrown.
"""
import collections, functools, math, re
import abilities as A
import capture as CAP
import engine as E

MAX_HITS = 8            # every hit is a turn; a resisted move needs this many to halve a bird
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
_BADGES = {"atk": True, "spatk": True}
TURN_YEN = None          # balls.py sets it: what a turn is worth, for choosing between plans


def _abilities(sp):
    return list(dict.fromkeys(a for a in E.SPECIES[sp]["abilities"] if a and a != "NONE")) or [None]


@functools.lru_cache(maxsize=None)
def wild_ways(sp, levels):
    """(flees, heals, traps) for a wild species over the levels it turns up at."""
    effects = {E.MOVES[mv]["effect"] for l in levels for mv in E.default_moveset(sp, l)}
    return (bool(effects & FLEES), bool(effects & HEALS),
            bool(effects & TRAPS) or bool(set(_abilities(sp)) & TRAP_ABILITIES))


def safe_hits(species, top, moves, move, wild, level):
    """The most uses of `move` that cannot faint the weakest wild one of `level`."""
    if E.MOVES[move]["effect"] == "FALSE_SWIPE": return MAX_HITS     # leaves 1 HP (Cmd_adjustnormaldamage)
    physical = E.move_type_for(E.make_mon(species, top, moves=list(moves)), move) in E.PHYSICAL_TYPES
    hitter = E.make_mon(species, top, ivs_flat=31, nature=_BOOST[physical], moves=list(moves))
    n = MAX_HITS
    for ab in _abilities(wild):
        w = E.make_mon(wild, level, ivs_flat=0, nature=_SOFT[physical], moves=[], ability=ab)
        hit = max(E.damage_rolls(hitter, w, move, badges=_BADGES))
        if hit <= 0: return 0
        n = min(n, (w["stats"]["hp"] - 1) // hit)
    return max(0, n)


@functools.lru_cache(maxsize=None)
def _hits(species, level, top, moves, wild, wlevel):
    """((move const, safe uses, (HP left -> chance) per number of uses 1..safe), ...) and
    the typical wild one's HP: every way one member can weaken a wild one of one level."""
    me = E.make_mon(species, level, moves=list(moves))
    typical = E.make_mon(wild, wlevel, moves=[], ability=_abilities(wild)[0])
    hp, out = typical["stats"]["hp"], []
    for mv in moves:
        if E.MOVES[mv]["effect"] not in PLAIN: continue
        n = safe_hits(species, top, moves, mv, wild, wlevel)
        rolls, left, after = E.damage_rolls(me, typical, mv, badges=_BADGES), {hp: 1.0}, []
        for _ in range(n):
            nxt = collections.Counter()
            for h, p in left.items():
                for r in rolls: nxt[max(1, h - r)] += p / len(rolls)
            left = dict(nxt); after.append(tuple(sorted(left.items())))
        if n: out.append((mv, n, tuple(after)))
    return tuple(out), hp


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


def _status_moves(party, wild, level):
    """[(member, move const)] for the status moves the party can put on the wild one."""
    types, out = E.SPECIES[wild]["types"], []
    for m in party:
        for mv in m["moves"]:
            st = STATUS.get(E.MOVES[mv]["effect"])
            if not st or any(a and A.immune_to_status(a, st) for a in _abilities(wild)): continue
            # Thunder Wave on a Ground type: the status scripts run the type check
            if E.type_mult(E.MOVES[mv]["type"], types) == 0: continue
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
    move forward and the values are filled in from the last."""
    last = len(alive) - 1
    safe = alive[last] > 1e-6                   # never fainted within the cap: it stands
    awake, fainted = (1 / pa, 0.0, 0.0), (1 / pa, 0.0, 1.0)
    turn, throw, zero = (0.0, 1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    value = {}
    def ea(j): return value[j] if j < last else (awake if safe else fainted)
    def falls(j): return (0.0 if safe else 1.0) if j >= last else 1 - alive[j + 1] / alive[j]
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
    for j in range(last - 1, -1, -1):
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
        value[j] = _add((1 / share, turn), ((1 - blocked) / share, hit))
    return tuple(ea(j) for j in range(last + 1))


def _price(rate, ball, maxhp, left, k, status=None):
    """(expected throws, expected turns that are no throw, the chance the status user
    faints) for one level and one ball. `left`: ((HP -> chance) after 1..n hits); `k`
    hits are made; `status`: None or (effect, accuracy, moves first, blocked, alive,
    same: the status user is the one that hits, lead: it leads the battle and uses its
    move before another's hits)."""
    def awake(hits):
        """Expected throws at the awake odds after `hits` hits."""
        hps = left[hits - 1] if hits else ((maxhp, 1.0),)
        return sum(share / CAP.chance_at(rate, ball, hp, maxhp) for hp, share in hps)
    if not status: return awake(k), k, 0.0
    effect, acc, first, blocked, alive, same, lead = status
    # The wild actions the user has faced when it first uses its move: every hit it made
    # itself, the turn it came in after another's, or none where it leads. Each was a
    # Protect with chance `blocked`, and the rest are off `alive`. One that faints while
    # it is still hitting leaves the HP where its hits had brought it (taken as the one
    # before the last: it is seldom the one that hits).
    faced, last = (0 if lead else k if same else (1 if k else 0)), len(alive) - 1
    odds = collections.Counter()
    for hp, share in (left[k - 1] if k else ((maxhp, 1.0),)):
        odds[CAP.chance_at(rate, ball, hp, maxhp), CAP.chance_at(rate, ball, hp, maxhp, STATUS[effect])] += share
    th = tu = fa = 0.0
    for i in range(faced + 1):
        took = math.comb(faced, i) * (1 - blocked) ** i * blocked ** (faced - i)
        stood = alive[min(i, last)] if i <= last or alive[last] > 1e-6 else 0.0
        th += took * (1 - stood) * awake(max(0, k - 1) if same else k)
        fa += took * (1 - stood)
        for (pa, px), share in odds.items():
            t, u, f = _chain(effect, acc, first, blocked, alive, pa, px)[min(i, last)]
            th += took * stood * share * t
            tu += took * stood * share * u
            fa += took * stood * share * f
    return th, tu + k + (1 if k and not same else 0), fa


_ITEM = {"Poke": "ITEM_POKE_BALL", "Great": "ITEM_GREAT_BALL", "Ultra": "ITEM_ULTRA_BALL"}

def _top_hit(species, top, moves, move, wild, level):
    """(the hardest `move` can hit the weakest wild one of `level`, that one's HP): the
    worst case of safe_hits, for adding up the hits of more than one move."""
    physical = E.move_type_for(E.make_mon(species, top, moves=list(moves)), move) in E.PHYSICAL_TYPES
    hitter = E.make_mon(species, top, ivs_flat=31, nature=_BOOST[physical], moves=list(moves))
    worst = hp = 0
    for ab in _abilities(wild):
        w = E.make_mon(wild, level, ivs_flat=0, nature=_SOFT[physical], moves=[], ability=ab)
        worst, hp = max(worst, max(E.damage_rolls(hitter, w, move, badges=_BADGES))), w["stats"]["hp"]
    return worst, hp


COMBO_FROM = 20         # expected throws from which a second weakening move is looked for
STRONG, CHIPS = 3, 6    # of the party's moves: the hardest hitters tried first, the lightest to creep with

@functools.lru_cache(maxsize=None)
def _combos(wild, level, party):
    """Two-move weakenings of a wild one of `level`: ((member index, move, hits, member
    index, move, hits, turns, (HP -> chance)), ...), the cheapest few for each ball.
    `party`: ((species, name, level, top, moves), ...), nobody fetched from the PC. The
    first move is one of the party's STRONG hardest, used 1..n times; the second is a
    lighter one, used as often as the same worst case allows: all the top rolls together
    leave the weakest specimen standing. A change of member is a turn."""
    rate = E.SPECIES[wild]["catchRate"]
    typical = E.make_mon(wild, level, moves=[], ability=_abilities(wild)[0])
    maxhp, opts = typical["stats"]["hp"], []
    for i, (sp, _name, lvl, top, moves) in enumerate(party):
        me = E.make_mon(sp, lvl, moves=list(moves))
        for mv in moves:
            if E.MOVES[mv]["effect"] not in PLAIN or E.MOVES[mv]["effect"] == "FALSE_SWIPE": continue
            worst, weak = _top_hit(sp, top, moves, mv, wild, level)
            if worst > 0: opts.append((worst, i, mv, weak, tuple(E.damage_rolls(me, typical, mv, badges=_BADGES))))
    opts.sort(key=lambda o: (-o[0], o[1], o[2]))
    def after(dist, rolls):
        nxt = collections.Counter()
        for h, p in dist.items():
            for r in rolls: nxt[max(1, h - r)] += p / len(rolls)
        return nxt
    best = {b: [] for b in BALLS}
    for worst_a, ia, mva, weak, rolls_a in opts[:STRONG]:
        dist_a = {maxhp: 1.0}
        for ka in range(1, MAX_HITS):
            if ka * worst_a > weak - 1: break
            dist_a = after(dist_a, rolls_a)
            for worst_b, ib, mvb, _, rolls_b in opts[-CHIPS:]:
                if worst_b >= worst_a or (ib, mvb) == (ia, mva): continue
                dist = dist_a
                for kb in range(1, MAX_HITS - ka + 1):
                    if ka * worst_a + kb * worst_b > weak - 1: break
                    dist = after(dist, rolls_b)
                    turns = ka + kb + (ia != ib)
                    for b in BALLS:
                        throws = sum(p / CAP.chance_at(rate, b, h, maxhp) for h, p in dist.items())
                        yen = throws * (E.ITEMS[_ITEM[b]]["price"] + TURN_YEN) + turns * TURN_YEN
                        best[b].append((yen, ia, mva, ka, ib, mvb, kb, turns, tuple(sorted(dist.items()))))
    out = []
    for b in BALLS:
        for c in sorted(best[b])[:2]:
            if c[1:] not in out: out.append(c[1:])
    return tuple(out)


def advise(species, levels, party, ball="Poke"):
    """The catch plan for one wild `species` (const) found at `levels` ([(level, share of
    the encounters)], wild_levels), from `party`: [{"species", "name", "level", "moves":
    [move consts](, "top", "frail": one fetched from the PC)}], thrown at with `ball`. -> {
      by, byLevel, move, hits, bands: who weakens, at what level, with what; `bands` =
        [[lowest level, hits, mean HP fraction left]], one per run of levels that take
        the same number of hits;
      then: None or {by, level, move, hits}: a second move that follows, creeping lower;
      statusBy, statusMove, status ("none"), statusLevel: who uses which status move,
        at what level; faint: the chance it faints before its job is done; first: it
        surely moves before the wild Pokémon;
      now: True where it is thrown at once (FLEES); traps: the wild one can trap;
      hitsFirst: the weakening comes before the status move (else its user leads);
      throws: {ball: expected throws under this plan}, turns: expected turns that are
        no throw, with `ball`; turnsBy, faintBy: {ball: those two, thrown at with it}}.
    The plan with the lowest expected cost in `ball`s and turns (TURN_YEN) wins, so a
    hit or a status that saves less than its turns cost with that ball is left out."""
    key = (species, tuple(levels), tuple((m["species"], m["name"], m["level"], m.get("top", m["level"]),
                                           tuple(m["moves"]), bool(m.get("frail"))) for m in party), ball)
    out = dict(_advise(*key))
    return {**out, "throws": dict(out["throws"]), "turnsBy": dict(out["turnsBy"]), "faintBy": dict(out["faintBy"]),
            "bands": [list(b) for b in out["bands"]],
            "then": dict(out["then"]) if out["then"] else None}


@functools.lru_cache(maxsize=200_000)
def _advise(species, levels, party, ball):
    rate = E.SPECIES[species]["catchRate"]
    lv = tuple(l for l, _ in levels)
    flees, heals, traps = wild_ways(species, lv)
    party = [dict(zip(("species", "name", "level", "top", "moves", "frail"), m)) for m in party]
    maxhp = {l: E.make_mon(species, l, moves=[], ability=_abilities(species)[0])["stats"]["hp"] for l in lv}

    def total(by, mv, k, per, status):
        """Share-weighted (throws by ball, turns by ball, the chance the status user
        faints by ball: a dearer ball ends the battle sooner) of one plan; per: {level: (n, left)}; status: (holder, move const, it
        leads) or None."""
        holder, smv, lead = status or (None, None, False)
        throws, turns, faint = {b: 0.0 for b in BALLS}, {b: 0.0 for b in BALLS}, {b: 0.0 for b in BALLS}
        for l, share in levels:
            n, left = per[l] if per else (0, ())
            kk = min(k, n)
            st = None
            if holder:
                blocked, alive, first = _foe(holder["species"], holder["level"], tuple(holder["moves"]), species, l)
                st = (E.MOVES[smv]["effect"], (E.MOVES[smv]["accuracy"] or 100) / 100, first, blocked, alive,
                      bool(by) and kk > 0 and by["name"] == holder["name"], lead)
            for b in BALLS:
                th, tu, fa = _price(rate, b, maxhp[l], left, kk, st)
                throws[b] += share * th; turns[b] += share * tu
                faint[b] += share * fa
        return throws, turns, faint

    def cost(t): return t[0][ball] * (E.ITEMS[_ITEM[ball]]["price"] + TURN_YEN) + t[1][ball] * TURN_YEN
    # every way to weaken it, cheapest first; the status plans are tried on the best few
    hit_plans, second = [(None, None, 0, None)], {}
    for m in party if not (flees or heals) else []:
        by_level = {l: _hits(m["species"], m["level"], m["top"], m["moves"], species, l) for l in lv}
        for mv in m["moves"]:
            per = {l: next(((n, left) for x, n, left in by_level[l][0] if x == mv), (0, ())) for l in lv}
            for k in range(1, max(n for n, _ in per.values()) + 1):
                hit_plans.append((m, mv, k, per))
    # One fetched from the PC (`frail`) weakens only where it is the status user too: what
    # the wild Pokémon does to it is then counted. The party's own stand their hits (not modeled).
    own = [m for m in party if not m["frail"]]
    scored = sorted(((total(m, mv, k, per, None), n) for n, (m, mv, k, per) in enumerate(hit_plans)
                     if not (m and m["frail"])), key=lambda x: (cost(x[0]), x[1]))
    if len(lv) == 1 and own and not (flees or heals) and scored[0][0][0]["Poke"] >= COMBO_FROM:
        # a long catch met at one level: a second move may creep lower. It is a plan of
        # `turns` hits whose HP is the pair's; `second` remembers what the pair is.
        for ia, mva, ka, ib, mvb, kb, turns, dist in _combos(species, lv[0], tuple(
                (m["species"], m["name"], m["level"], m["top"], tuple(m["moves"])) for m in own)):
            second[len(hit_plans)] = (ka, own[ib], mvb, kb)
            hit_plans.append((own[ia], mva, turns, {lv[0]: (turns, (dist,) * turns)}))
            scored.append((total(own[ia], mva, turns, hit_plans[-1][3], None), len(hit_plans) - 1))
        scored.sort(key=lambda x: (cost(x[0]), x[1]))
    best = (cost(scored[0][0]), scored[0][1], scored[0][1], None, scored[0][0])
    keep = [n for _, n in scored[:4]]
    for holder, smv in _status_moves(party, species, lv[-1]) if not flees else []:
        mine = [n for n, h in enumerate(hit_plans) if h[0] and h[0]["name"] == holder["name"] and n not in second][:MAX_HITS]
        for n in [0] + keep + mine:
            m, mv, k, per = hit_plans[n]
            pair = second.get(n)
            # the status user does not also take part in a pair of moves: one thing at a time
            if pair and holder["name"] in (m["name"], pair[1]["name"]): continue
            other = m is not None and m["name"] != holder["name"]
            leaves = m is not None and (E.MOVES[mv]["effect"] in BLOCKS or bool(pair and E.MOVES[pair[2]]["effect"] in BLOCKS))
            # Paralysis lasts, so its user may lead and leave the hits to another: it has
            # stood through nothing yet. A sleep is spent while another hits, so a sleep
            # move comes after the hits, and not after one that may paralyse or freeze it
            # first: the sleep move would fail.
            for lead in ((True, False) if other and E.MOVES[smv]["effect"] == "PARALYZE" else (False,)):
                if leaves and not lead: continue
                t = total(m, mv, k, per, (holder, smv, lead))
                cand = (cost(t), len(hit_plans) + 2 * n + lead, n, (holder, smv, lead), t)
                if cand[:2] < best[:2]: best = cand
    _, _, n_best, status, (throws, turns, faint) = best
    m, mv, k, per = hit_plans[n_best]
    pair = second.get(n_best)
    bands = []
    for l, share in levels:
        n, left = per[l] if per else (0, ())
        kk = min(k, n)
        hp = sum(h * p for h, p in left[kk - 1]) / maxhp[l] if kk else 1.0
        if pair: kk = pair[0]
        if bands and bands[-1][1] == kk: bands[-1][3].append((share, hp))
        else: bands.append([l, kk, 0, [(share, hp)]])
    for b in bands:
        b[2] = round(sum(p * hp for p, hp in b[3]) / sum(p for p, _ in b[3]), 3); del b[3]
    hits = max(b[1] for b in bands)
    mean_hp = sum(share * next(b[2] for b in reversed(bands) if b[0] <= l) for l, share in levels)
    out = {"by": m["name"] if hits else None, "move": E.MOVES[mv]["name"] if hits else None,
           "byLevel": m["level"] if hits else 0,
           "hits": hits, "bands": tuple(tuple(b) for b in bands), "hp": round(mean_hp, 3),
           "then": tuple({"by": pair[1]["name"], "level": pair[1]["level"], "move": E.MOVES[pair[2]]["name"],
                          "hits": pair[3]}.items()) if pair else None,
           "statusBy": None, "statusMove": None, "status": "none", "statusLevel": 0,
           "faint": 0.0, "first": False, "hitsFirst": False,
           "now": flees, "traps": traps, "throws": tuple(throws.items()), "turns": turns[ball],
           "turnsBy": tuple(turns.items()), "faintBy": tuple((b, faint[b] if status else 0.0) for b in BALLS)}
    if status:
        holder, smv, lead = status
        out["hitsFirst"] = bool(hits) and not lead
        out.update(statusBy=holder["name"], statusMove=E.MOVES[smv]["name"], statusLevel=holder["level"],
                   status=STATUS[E.MOVES[smv]["effect"]], faint=faint[ball],
                   first=all(_foe(holder["species"], holder["level"], tuple(holder["moves"]), species, l)[2] for l in lv))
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
