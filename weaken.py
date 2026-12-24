#!/usr/bin/env python3
"""What a run can really do to a wild Pokémon before and between the balls, and what the
catch then costs in throws and turns.

The catch line used to assume an ideal ("at 1 HP + asleep") that needs False Swipe and a
sleep that never ends. This module plans one catch as the turns it takes:

Weakening. One member uses one damaging move up to MAX_HITS times, as often as is safe.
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
(STATUS1_SLEEP_TURN, src/battle_util.c), so one use of a sleep move is worth SLEEP_THROWS
throws at the doubled odds, not the whole catch: the turn it is used the wild Pokémon may
already count one off. Yawn (Cmd_setyawn, STATUS3_YAWN_TURN(2)) puts it to sleep at the
end of the next turn, fails if it has any status, and gives the full 2-5. Paralysis lasts
(1.5x). Either the status goes on first, by the Pokémon that leads the battle, and the
weakening is done while it sleeps (which uses the sleep up); or the weakening comes first
and every turn of sleep is a throw. The second order is only planned with a move that has
no status of its own to leave (BLOCKS): a paralysed or frozen Pokémon cannot be put to
sleep, and Yawn fails on any status. The cheaper order wins. Every use is a turn the wild Pokémon may hit the user, and coming back in
after a sleep is another: `tries` is how many uses the user survives on top rolls
(`stands`), and after them the throws are at the awake odds. A use that misses is a try
spent.

What the wild Pokémon does, from the moves a wild one of each level knows (the last four
of its level-up list, GiveBoxMonInitialMoveset):
  * FLEES (Teleport, Roar, Whirlwind, Self-Destruct, Explosion, Memento, Perish Song): the
    battle can end on its first move, so the ball is thrown at once, at full HP;
  * HEALS (Recover, Softboiled, Rest, Morning Sun, Synthesis, Moonlight, Wish): weakening does
    not hold, so there is none (a status still helps);
  * TRAPS (Wrap, Bind, Fire Spin, Clamp, Whirlpool, Sand Tomb, Mean Look; Arena Trap,
    Shadow Tag, Magnet Pull): nobody can be promised a switch, so the one that leads does
    everything, and nobody fetched from the PC is sent in.
Not modeled: what it does to the member on the field while awake (other than to the
status user and to one fetched from the PC, who are the frail ones), its own status
moves and stat changes, the 1-in-4 turn paralysis costs it, EVs, a held Berry. Moves
that hit more than once, charge, recharge, recoil or confuse are not used to weaken.
One member weakens with one move; the advice is per level the wild one turns up at.
"""
import collections, functools, re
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
# throws at the asleep odds one use buys: 2-5 turns of sleep, one of which a sleep move's
# own turn may use up; Yawn's sleep starts as a turn ends, so it keeps all of them
SLEEP_THROWS = {"SLEEP": (1, 2, 3, 4), "YAWN": (2, 3, 4, 5)}
# wild actions the user of a status move stands through: [its first use, leading the
# battle; each later use, which starts with the turn it comes back in]. After Yawn it
# leaves on the drowsy turn (billed as no throw), unless the wild one traps it.
STANDS = {"SLEEP": (1, 2), "PARALYZE": (1, 1), "YAWN": (1, 2)}
TRAPPED = {"YAWN": (2, 3)}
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


def stands(member, wild, level):
    """How many of the wild Pokémon's hardest hits `member` survives: its own moves at
    that level (IVs 31, a nature that helps the move, the top roll, no critical hit)
    against the frailest the member could be (IVs 0)."""
    me = E.make_mon(member["species"], member["level"], ivs_flat=0, moves=member["moves"])
    worst = 0
    for mv in E.default_moveset(wild, level):
        if E.MOVES[mv]["power"] <= 0: continue
        physical = E.MOVES[mv]["type"] in E.PHYSICAL_TYPES
        foe = E.make_mon(wild, level, ivs_flat=31, nature=_BOOST[physical], moves=[mv])
        worst = max(worst, max(E.damage_rolls(foe, me, mv)))
    return 99 if worst <= 0 else (me["stats"]["hp"] - 1) // worst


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


def tries_for(effect, survives, extra=0, trapped=False):
    """How many uses of a status move its user stands through (STANDS), with `extra`
    turns it also stands awake (hits it makes itself on a wild one that is not asleep,
    the turn it comes in after another's hits)."""
    first, again = (TRAPPED if trapped else {}).get(effect, STANDS[effect])
    left = survives - extra - first
    return 0 if left < 0 else 1 + left // again


def _price(rate, ball, maxhp, left, k, effect, acc, tries, switch, hits_first=False):
    """(expected throws, expected turns that are no throw) for one level and one ball.
    `left`: ((HP -> chance) after 1..n hits); `k` hits are made; `effect`: the status
    move's (None: no status), `acc` its accuracy as a fraction, `tries` its uses at
    most; `switch`: 1 if the one that hits is not the one that uses the status move;
    `hits_first`: the hits are made before a sleep move, not during the sleep."""
    hps = left[k - 1] if k else ((maxhp, 1.0),)
    cost = lambda throws, turns: throws * (E.ITEMS[_ITEM[ball]]["price"] + TURN_YEN) + turns * TURN_YEN
    tot_throws = tot_turns = 0.0
    for hp, share in hps:
        pa = CAP.chance_at(rate, ball, hp, maxhp)
        if not effect or not tries:
            th, tu = 1 / pa, k
        elif effect == "PARALYZE":
            # tried until it lands or the tries run out, then the hits, then the throws
            miss, uses = 1.0, 0.0
            for _ in range(tries): uses += miss; miss *= 1 - acc
            pp = CAP.chance_at(rate, ball, hp, maxhp, "paralysis")
            th, tu = (1 - miss) / pp + miss / pa, uses + (switch + k if k else 0)
        else:
            ps = CAP.chance_at(rate, ball, hp, maxhp, "sleep")
            spans, yawn = SLEEP_THROWS[effect], effect == "YAWN"
            def asleep(n):          # throws in n asleep turns, and the chance it is still free after
                return (1 - (1 - ps) ** n) / ps, (1 - ps) ** n
            # later uses, from awake and weakened: use it again only while that is cheaper
            rest = (1 / pa, 0.0)
            for _ in range(tries - (0 if hits_first else 1)):
                th2 = tu2 = 0.0
                for n in spans:
                    got, free = asleep(n)
                    th2 += (got + free * rest[0]) / len(spans); tu2 += free * rest[1] / len(spans)
                again = (acc * th2 + (1 - acc) * rest[0], 1 + yawn + acc * tu2 + (1 - acc) * rest[1])
                rest = min(rest, again, key=lambda x: cost(*x))
            if hits_first:
                tot_throws += share * rest[0]; tot_turns += share * (k + switch + rest[1]); continue
            # the first use: the hits are made while it sleeps, then the throws
            work = (switch + k) if k else 0
            th = tu = 0.0
            for n in spans:
                got, free = asleep(max(0, n - work))
                th += (got + free * rest[0]) / len(spans); tu += (work + free * rest[1]) / len(spans)
            # a first use that misses: the hits are made awake, then the later uses
            th, tu = acc * th + (1 - acc) * rest[0], 1 + yawn + acc * tu + (1 - acc) * (work + rest[1])
        tot_throws += share * th; tot_turns += share * tu
    return tot_throws, tot_turns


_ITEM = {"Poke": "ITEM_POKE_BALL", "Great": "ITEM_GREAT_BALL", "Ultra": "ITEM_ULTRA_BALL"}

def advise(species, levels, party):
    """The catch plan for one wild `species` (const) found at `levels` ([(level, share of
    the encounters)], wild_levels), from `party`: [{"species", "name", "level", "moves":
    [move consts](, "top", "frail": one fetched from the PC, whose every awake turn on
    the field is counted)}]. -> {
      by, byLevel, move, hits, bands: who weakens, at what level, with what; `bands` =
        [[lowest level, hits, mean HP fraction left]], one per run of levels that take
        the same number of hits;
      statusBy, statusMove, status ("none"), statusLevel, tries: who uses which status
        move, at what level, and how many times at most; stand, survives: the wild
        actions that asks its user to stand through, and how many it survives on top
        rolls;
      now: True where it is thrown at once (FLEES); hitsFirst: the weakening comes
        before the status move, not while it sleeps;
      throws: {ball: expected throws}, turns: expected turns that are no throw}.
    The plan with the lowest expected cost in Poké Balls and turns (TURN_YEN) wins, so a
    hit, a status or a second try that saves less than its turn costs is left out."""
    key = (species, tuple(levels), tuple((m["species"], m["name"], m["level"], m.get("top", m["level"]),
                                           tuple(m["moves"]), bool(m.get("frail"))) for m in party))
    out = dict(_advise(*key))
    return {**out, "throws": dict(out["throws"]), "bands": [list(b) for b in out["bands"]]}


@functools.lru_cache(maxsize=200_000)
def _advise(species, levels, party):
    rate = E.SPECIES[species]["catchRate"]
    lv = tuple(l for l, _ in levels)
    flees, heals, traps = wild_ways(species, lv)
    party = [dict(zip(("species", "name", "level", "top", "moves", "frail"), m)) for m in party]
    maxhp = {l: E.make_mon(species, l, moves=[], ability=_abilities(species)[0])["stats"]["hp"] for l in lv}

    def total(by, mv, k, per, status):
        """Share-weighted (throws by ball, turns) of one plan; per: {level: (n, left)}."""
        holder, smv, tries, hits_first = status or (None, None, 0, False)
        eff = E.MOVES[smv]["effect"] if smv else None
        acc = (E.MOVES[smv]["accuracy"] or 100) / 100 if smv else 1.0
        switch = 1 if holder and by and by["name"] != holder["name"] else 0
        throws, turns = {b: 0.0 for b in BALLS}, 0.0
        for l, share in levels:
            n, left = per[l] if per else (0, ())
            kk = min(k, n)
            for b in BALLS:
                th, tu = _price(rate, b, maxhp[l], left, kk, eff, acc, tries, switch, hits_first and kk > 0)
                throws[b] += share * th
                if b == "Poke": turns += share * tu
        return throws, turns

    def cost(t): return t[0]["Poke"] * (E.ITEMS[_ITEM["Poke"]]["price"] + TURN_YEN) + t[1] * TURN_YEN
    # every way to weaken it, cheapest first; the status plans are tried on the best few
    hit_plans = [(None, None, 0, None)]
    for m in party if not (flees or heals) else []:
        by_level = {l: _hits(m["species"], m["level"], m["top"], m["moves"], species, l) for l in lv}
        for mv in m["moves"]:
            per = {l: next(((n, left) for x, n, left in by_level[l][0] if x == mv), (0, ())) for l in lv}
            for k in range(1, max(n for n, _ in per.values()) + 1):
                hit_plans.append((m, mv, k, per))
    # a frail one (fetched from the PC) stands every turn it is on the field awake
    def can_stand(m, turns): return not m or not m["frail"] or turns <= stands(m, species, lv[-1])
    scored = sorted(((total(m, mv, k, per, None), n) for n, (m, mv, k, per) in enumerate(hit_plans)
                     if can_stand(m, k)), key=lambda x: (cost(x[0]), x[1]))
    best = (cost(scored[0][0]), scored[0][1], hit_plans[scored[0][1]], None, scored[0][0])
    keep = [hit_plans[n] for _, n in scored[:3]] + [h for h in hit_plans if h[0] and h[0]["frail"]][:8]
    for holder, smv in _status_moves(party, species, lv[-1]) if not flees else []:
        eff = E.MOVES[smv]["effect"]
        survives = stands(holder, species, lv[-1])
        sleeps = eff in SLEEP_THROWS
        for n, (m, mv, k, per) in enumerate([hit_plans[0]] + keep):
            same = m is not None and m["name"] == holder["name"]
            if m is not None and traps and not same: continue        # no switch can be promised
            orders = (False, True) if sleeps and m is not None and E.MOVES[mv]["effect"] not in BLOCKS else (False,)
            for hits_first in orders:
                if hits_first:
                    # all k hits are turns awake: the user's own, or another's and then the turn
                    # the user comes in
                    extra, other = (k if same else 1), (0 if same else k)
                else:
                    # hits the shortest sleep covers are free; the rest are turns awake, for the
                    # user itself (off its tries) or for another, which also takes the turn it comes in
                    free = min(SLEEP_THROWS[eff]) if sleeps else 0
                    extra = max(0, k - free) if same else 0
                    other = 1 + k if m is not None and not same and 1 + k > free else 0
                tries = tries_for(eff, survives, extra, traps)
                if not tries or not can_stand(m, other): continue
                t = total(m, mv, k, per, (holder, smv, tries, hits_first))
                cand = (cost(t), len(hit_plans) + 2 * n + hits_first, (m, mv, k, per),
                        (holder, smv, tries, survives, extra, hits_first), t)
                if cand[:2] < best[:2]: best = cand
    _, _, (m, mv, k, per), status, (throws, turns) = best
    bands = []
    for l, share in levels:
        n, left = per[l] if per else (0, ())
        kk = min(k, n)
        hp = sum(h * p for h, p in left[kk - 1]) / maxhp[l] if kk else 1.0
        if bands and bands[-1][1] == kk: bands[-1][3].append((share, hp))
        else: bands.append([l, kk, 0, [(share, hp)]])
    for b in bands:
        b[2] = round(sum(p * hp for p, hp in b[3]) / sum(p for p, _ in b[3]), 3); del b[3]
    hits = max(b[1] for b in bands)
    mean_hp = sum(share * next(b[2] for b in reversed(bands) if b[0] <= l) for l, share in levels)
    out = {"by": m["name"] if hits else None, "move": E.MOVES[mv]["name"] if hits else None,
           "byLevel": m["level"] if hits else 0,
           "hits": hits, "bands": tuple(tuple(b) for b in bands), "hp": round(mean_hp, 3),
           "statusBy": None, "statusMove": None, "status": "none", "statusLevel": 0,
           "tries": 0, "stand": 0, "survives": 0,
           "now": flees, "hitsFirst": False, "throws": tuple(throws.items()), "turns": turns}
    if status:
        holder, smv, tries, survives, awake_hits, hits_first = status
        first, again = (TRAPPED if traps else {}).get(E.MOVES[smv]["effect"], STANDS[E.MOVES[smv]["effect"]])
        out["hitsFirst"] = bool(hits_first and hits)
        out.update(statusBy=holder["name"], statusMove=E.MOVES[smv]["name"], statusLevel=holder["level"],
                   status=STATUS[E.MOVES[smv]["effect"]], tries=tries,
                   stand=first + (tries - 1) * again + awake_hits, survives=survives)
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
