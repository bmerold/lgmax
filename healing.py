#!/usr/bin/env python3
"""Potions, Antidotes and the other healing items a run should have on it: how many, and
at which shop the walk passes.

The solver fights every section without items and draws each fight as its median outcome
(sections.run_section), so what a bag is for is bad luck: a Pokémon left with less than it
can stand, or one that is poisoned, paralysed, asleep, burned or frozen before the next
heal. This plays the run's own fights again TRIALS times with real rolls, in route order:

  - every trainer battle as the section's log has it: who fights what with which move, the
    trainer's Pokémon hitting back with its best move, as the solver assumes
    (sections.threat). A turn it spends on a status move is one it does not hit in: a
    trainer's AI breaks ties between its best-scored moves at random
    (BattleAI_ChooseMoveOrAction, src/battle_ai_script_commands.c), and CHECK_BAD_MOVE
    alone scores a move down only where it can't work, so each move that can is as likely;
    TRY_TO_FAINT also scores down every hit but the strongest (data/battle_ai_scripts.s);
  - the wild battles of the walk (the section's wildPlan: who leads, how many, what
    against), and the lead runs from each (flee.py): a wild Pokémon gets a turn for every try
    that fails, with any of its moves (OpponentHandleChooseMove,
    src/battle_controller_opponent.c), and one that holds the lead there is fought. The
    others met on a hunt are run from;
  - the shorter catches, with the Pokémon the catch line keeps in front. The long ones
    (balls.LONG) have their own words on the page, and are not counted.

An item is used where a player would use it (`_Trial`): a Potion when the next hit could
knock out whoever is in front, if it helps; an Antidote and the like after the battle, on
one that fights again before the next heal, or that the walk there would knock out (poison
takes 1 HP every 5 steps (UpdatePoisonStepCounter, src/field_control_avatar.c)); a Revive the route picked up on one
that fell and fights again. None is bought for that: only the League's kit asks for them.
The heals are the route's own, where the solver has them. What the bag holds goes first, the
smallest that does the job: the route picks up a good many.

The buy: the first shop a section's walk passes that sells the item gets what makes the bag
last until the next section's in SURE of the trials, and nothing where it does already.
There it is the Potion that is the smallest sum in money and turns, of those large enough
in SURE of the trials. The League's own bag
(tactics.py: `leagueKit`), less what is left over, is bought at the last shop before it that
sells each thing or what does as much: the Plateau's own Max Potions for its Potions.

Annotation only: no party, level or battle changes. balls.plan_run pays for it, compact.py
puts it on the Mart stops, verify.py plays the fights again by itself."""
import collections, functools, math, os, random, re
import abilities as A
import constraints as C
import engine as E
import flee
import trainer_items as TI

TRIALS = 300
# How often the bag is to be enough from one shop to the next, for each item: the same as a
# Snorlax's balls (balls.SURE). A shortage costs a walk back to a Pokémon Center.
SURE = 0.85
# Nothing is bought that fewer plays than this get to use, though the plays a Potion of that
# size can't save (`ahead`) leave the count short of SURE: they take most of the 15 in 100,
# and what is left of it then asked for 19 Potions where the last was drunk 4 times in 100.
WORTH = 0.08
MAX_HEALS = 2                # Potions on one foe, as in the League (tactics.MAX_HEALS)
TURN_CAP = 40                # a fight still on after this many turns is let go
POISON_STEPS = 5             # UpdatePoisonStepCounter: 1 HP each time the count comes round
THAW, STILL = 0.2, 0.25      # CANCELLER_FROZEN's one in five; full paralysis' one in four
# What is left of a wild Pokémon's turns under the catch plan's status, and the throws go in
# those turns: a sleep of 2-5 turns that has to be given again; a paralysis for good.
ACTING = {"sleep": 0.4, "paralysis": 1 - STILL}
FULL = 999
STATUSES = ("poison", "paralysis", "sleep", "burn", "freeze")
# a status move's effect, and the added effect of one that hits (its chance: secondaryChance)
INFLICTS = {"POISON": "poison", "TOXIC": "poison", "PARALYZE": "paralysis", "SLEEP": "sleep",
            "YAWN": "sleep", "WILL_O_WISP": "burn"}
ADDS = {"POISON_HIT": "poison", "POISON_FANG": "poison", "POISON_TAIL": "poison", "TWINEEDLE": "poison",
        "PARALYZE_HIT": "paralysis", "THUNDER": "paralysis", "BURN_HIT": "burn", "THAW_HIT": "burn",
        "BLAZE_KICK": "burn", "FREEZE_HIT": "freeze", "TRI_ATTACK": "any"}
# no status of the kind on these types (SetMoveEffect, src/battle_script_commands.c)
IMMUNE = {"poison": {"POISON", "STEEL"}, "burn": {"FIRE"}, "freeze": {"ICE"}, "paralysis": set(), "sleep": set()}
# what touching a Pokémon with the ability does (AbilityBattleEffects, src/battle_util.c)
ON_CONTACT = {"POISON_POINT": ("poison", 1 / 3), "STATIC": ("paralysis", 1 / 3), "FLAME_BODY": ("burn", 1 / 3),
              "EFFECT_SPORE": ("spore", 1 / 10)}
_MOVE = {m["name"]: k for k, m in E.MOVES.items()}


# ------------------------------------------------------------------ the items
def _effects():
    """({item: HP it gives back}, {item: the statuses it cures}) from the item effect bytes
    (src/data/pokemon/item_effects.h). A Revive is neither: it is no use on one that stands."""
    src = open(f"{E.REPO}/src/data/pokemon/item_effects.h").read()
    flags = {"ITEM3_POISON": "poison", "ITEM3_PARALYSIS": "paralysis", "ITEM3_SLEEP": "sleep",
             "ITEM3_BURN": "burn", "ITEM3_FREEZE": "freeze"}
    hp, cures = {}, {}
    for item, eff in re.findall(r"\[(ITEM_\w+)\s*-\s*ITEM_POTION\]\s*=\s*(sItemEffect_\w+)", src):
        body = re.search(r"static const u8 %s\[\d*\]\s*=\s*\{(.*?)\};" % eff, src, re.S)
        if not body or "REVIVE" in body[1]: continue
        amount = re.search(r"\[6\]\s*=\s*(\w+)", body[1])
        if "ITEM4_HEAL_HP" in body[1] and amount: hp[item] = FULL if "FULL" in amount[1] else int(amount[1])
        got = set(STATUSES) if "ITEM3_STATUS_ALL" in body[1] else {s for f, s in flags.items() if f in body[1]}
        if got: cures[item] = frozenset(got)
    # Flutes are never used up and the bitter medicines cost friendship: neither is on the route
    return hp, cures

HP, CURES = _effects()
# the boosts the League's kit is made of (tactics.py)
X_ITEMS = ("ITEM_X_ATTACK", "ITEM_X_DEFEND", "ITEM_X_SPEED", "ITEM_X_SPECIAL")
REVIVES = ("ITEM_REVIVE", "ITEM_MAX_REVIVE")
_ITEM = {v["name"]: k for k, v in E.ITEMS.items() if k in HP or k in CURES or k in REVIVES or k in X_ITEMS}
# handed over by a script the route has as an event: Route1 and ThreeIsland scripts.inc, additem
GIFTS = {"Free Potion from the Route 1 Mart clerk": "ITEM_POTION",
         "Full Restore from the Three Island defender": "ITEM_FULL_RESTORE"}


def price(item): return E.ITEMS[item]["price"]
def name(item): return E.ITEMS[item]["name"]


def plural(item, n):
    """"2 Potions", "3 Full Heals"; the items' names all take an s."""
    return f"{n} {name(item)}{'s' if n > 1 else ''}"


def found(step):
    """The healing item a route stop puts in the bag, or None."""
    return _ITEM.get(step["what"]) if step["kind"] in ("item", "hidden") else GIFTS.get(step["what"])


@functools.lru_cache(maxsize=None)
def shelf(mart, stage_of_shop=None):
    """The items a shop sells (every `pokemart` list of its map's scripts.inc).
    `stage_of_shop`: which of its lists, for the one that changes them (Two Island's)."""
    src = open(f"{E.REPO}/data/maps/{mart}/scripts.inc").read()
    lists = [re.search(rf"^{label}::?\s*\n((?:\s*\.2byte \w+\s*\n)+)", src, re.M)
             for label in dict.fromkeys(re.findall(r"pokemart (\w+)", src))]
    lists = [frozenset(i for i in re.findall(r"\.2byte (ITEM_\w+)", m[1]) if i in E.ITEMS) for m in lists if m]
    return lists[stage_of_shop] if stage_of_shop is not None else frozenset().union(*lists)


# ------------------------------------------------------------------ the fights
def _takes(status, move, mon):
    """Can a move give a Pokémon the status?"""
    if move and E.type_mult(E.MOVES[move]["type"], mon["types"]) == 0: return False
    return not (IMMUNE[status] & set(mon["types"])) and not A.immune_to_status(mon["ability"], status)


def _sample(dist):
    """(values, cumulative chances) of a {damage: chance}."""
    vals, cum, run = [], [], 0.0
    for d, p in sorted(E.bin_dist(dist).items()):
        run += p; vals.append(d); cum.append(run)
    return vals, cum


_NO_HIT = ([0], [1.0])
def _entry(move, hit, acc, mon, foe):
    """One thing the foe may do: (the damage it does, how often it lands, the status, how
    often a hit gives it, whether it is nothing but the status)."""
    m = E.MOVES[move]
    if s := INFLICTS.get(m["effect"]):
        return (_NO_HIT, (m["accuracy"] or 100) / 100, s if _takes(s, move, mon) else None, 1.0, True)
    s, p = ADDS.get(m["effect"]), (m["secondaryChance"] or 0) / 100 * A.secondary_scale(foe["ability"], mon["ability"])
    if s and (p <= 0 or s != "any" and not _takes(s, move, mon)): s = None
    return (hit, acc / 100, s, p, False)


def _trainer_acts(foe, mon, flags, badges):
    """[the foe's choices, each as likely] for a trainer's Pokémon, and its top roll."""
    import sections as S
    thr = S.threat(foe, mon, badges)
    if not thr["const"]: best, hit = None, _NO_HIT
    else: best, hit = _entry(thr["const"], _sampler(thr), thr["acc"], mon, foe), _sampler(thr)
    out = []
    for mv in foe["moves"]:
        m = E.MOVES[mv]
        if m["effect"] in INFLICTS:
            e = _entry(mv, None, None, mon, foe)
            if e[2]: out.append(e)             # one that can't work is a "bad move"
        elif m["power"] <= 0: out.append(best or (_NO_HIT, 1.0, None, 0.0, False))
        elif mv != thr["const"] and "TRY_TO_FAINT" in flags: continue
        elif thr["const"]:
            p = E.move_profile(foe, mon, mv, badges)
            if p and not p["immune"]: out.append(_entry(mv, hit, thr["acc"], mon, foe))
    return tuple(out) or (best or (_NO_HIT, 1.0, None, 0.0, False),), thr["max"], thr["avg"]


def _sampler(thr):
    """rolls.py's sampler of a threat's binned damage."""
    import rolls
    return rolls._sampler(thr)


def _wild_acts(foe, mon, badges):
    # only the player's side has badge boosts (ShouldGetStatBadgeBoost, src/pokemon.c): of
    # ours, those that defend. Our Intimidate lowers its Attack (sections.threat has both)
    badges = {"def": badges["def"], "spdef": badges["spdef"]}
    hits, us = E.with_entry_boosts(foe, mon)
    out, top, avg = [], 0, 0.0
    for mv in foe["moves"]:
        p = E.move_profile(hits, us, mv, badges) if E.MOVES[mv]["power"] > 0 or E.MOVES[mv]["effect"] in E.FIXED_DAMAGE_EFFECTS else None
        if p and not p["immune"]:
            out.append(_entry(mv, _sample(p["dist"]), p["accuracy"], mon, foe))
            top, avg = max(top, p["max"]), avg + p["avg"] * p["accuracy"] / 100
        else: out.append(_entry(mv, _NO_HIT, 100, mon, foe))
    return tuple(out) or ((_NO_HIT, 1.0, None, 0.0, False),), top, avg / max(1, len(foe["moves"]))


def _touch(move, foe, mon):
    """(status, chance) of the foe's ability on whoever uses a move that touches it."""
    got = ON_CONTACT.get(foe["ability"])
    if not got or "FLAG_MAKES_CONTACT" not in E.MOVES[move]["flags"]: return None
    return got if got[0] == "spore" or _takes(got[0], None, mon) else None


# (root, max HP, our move's (hits, accuracy), sure KO's least damage, foe HP from, to, moves
#  first, comes in on a hit, foe's choices, its top roll, its average, touch, sent to fall
# on purpose, how fast it wakes, how much of its turns a wild one with a status acts in, and for
# one that is run from: the chance of each try, how often it can't be run from, how often a
# turn of its own ends the running)
Duel = collections.namedtuple("Duel", "root max ours least hp to first late acts top avg touch falls early acting run held traps",
                              defaults=((), 0.0, (0.0, 0.0)))


def _duel(root, mon, foe, move, acts, badges, hp=None, to=0, late=False, falls=False):
    import sections as S
    p = S.profile(mon, foe, move, badges)
    if not p: return None
    tpu = 2 if E.MOVES[move]["effect"] in E.CHARGE_EFFECTS else 1
    return Duel(root, mon["stats"]["hp"], (_sampler(p), p["acc"] / 100, tpu), p["min"] if p["acc"] >= 100 and tpu == 1 else 0,
                hp or foe["stats"]["hp"], to, mon["stats"]["speed"] > foe["stats"]["speed"], late, *acts,
                _touch(move, foe, mon), falls, A.sleep_wake_mult(mon["ability"]), 1.0)


def _fight(row, sec, badges):
    """The duels of one trainer battle, from its log row."""
    import optimize as O
    tc = row["id"].split(":", 1)[-1]
    t = E.TRAINERS.get(tc)
    if not t: return []
    foes = [E.realize_trainer_mon(tc, i) for i in range(len(t["party"]))]
    level = {m["name"]: m["level"] for m in sec["team"]}
    out, at, hp = [], 0, None
    for x in row["steps"]:
        if not x.get("by") or x.get("tactics"): continue
        at = next((i for i in range(at, len(foes)) if foes[i]["name"] == x["opp"]), at)
        foe, sp = foes[min(at, len(foes) - 1)], x["bySpecies"]
        mon = O.player_mon(sp, (row.get("levels") or {}).get(x["by"], level.get(x["by"], sec["level"])))
        d = _duel(C.line_root(sp), mon, foe, _MOVE[x["move"]], _trainer_acts(foe, mon, t["aiFlags"], badges),
                  badges, hp, x.get("foeHpLeft") or 0, x.get("switched"), bool(x.get("faint")))
        if d: out.append(d)
        hp = x.get("foeHpLeft") or None
        if not hp: at += 1
    return out


def _tiles(step):
    """{map: tiles of a stop's walk on it}."""
    out = collections.Counter()
    for a, b in zip(step["path"], step["path"][1:]):
        if a[0] == b[0]: out[a[0]] += max(abs(a[1] - b[1]), abs(a[2] - b[2]))
    return out


def script(route, run, hand, states):
    """The run as the trials play it: one entry a route stop, in order: {"stage", "heal": before
    the walk's end, "steps", "wild": [(battles expected, [(share, duel)])], "duels": the stop's
    trainer battle, "catch": [(duel, turns)], "after": healed once it is won}, and with "used":
    the lines each stop still needs before the next heal, "ahead": the steps to that heal."""
    import balls, optimize as O, sections as S
    names = {v["name"]: k for k, v in E.SPECIES.items()}
    cold, doors, zones = S.cold_stage_starts(), S._center_doors(), S._heal_zones()
    out, n = [], 0
    for st in route["stages"]:
        stage, sec = st["stage"], run.get(st["stage"]) or run.get(str(st["stage"]))
        league = stage == S.TAC.LEAGUE_STAGE
        badges = O.badges_for(stage)
        rows = [r for r in (sec or {}).get("log", []) if r["kind"] not in ("wild", "scripted") and not r.get("catchOnly")]
        walked = collections.Counter()
        for s in st["steps"]: walked.update(_tiles(s))
        lead = {}
        for w in (sec or {}).get("wildPlan") or []:
            t = next((t for t in sec["team"] if t["name"] == w["lead"]), None)
            if not t or not walked[w["map"]] or w["map"].startswith("SafariZone"): continue
            level = next((r["levels"][t["name"]] for r in reversed(rows) if t["name"] in (r.get("levels") or {})), t["level"])
            mon, met = O.player_mon(t["species"], level), []
            for r in w["rows"]:
                foe = E.make_mon(r["species"], r["level"])
                acts = _wild_acts(foe, mon, badges)
                d = _duel(C.line_root(t["species"]), mon, foe, _MOVE[r["by"]], acts, badges) if r.get("by") else \
                    Duel(C.line_root(t["species"]), mon["stats"]["hp"], None, 0, foe["stats"]["hp"], 0, False, False, *acts, None, False, 1, 1.0)
                if d: met.append((r["share"], d._replace(run=tuple(flee.tries(mon, foe)), held=flee.held(mon, r["species"]), traps=flee.traps(mon, foe))))
            if met: lead[w["map"]] = (w["battles"] / walked[w["map"]], met)
        fought, fights = 0, sum(s["kind"] == "trainer" for s in st["steps"])
        for i, s in enumerate(st["steps"]):
            e = {"stage": stage, "steps": s["walk"], "wild": [], "duels": [], "catch": [], "after": False, "mends": (),
                 # the heals the solver has: the section's start (unless the walk passes none),
                 # the route's own stops, the ones the log puts after a battle, and one the walk
                 # passes after the section's last trainer: the next section's start, which the
                 # solver has healed there already (cold_stage_starts)
                 "heal": s["kind"] == "heal" or (not fought and stage not in cold or fought == fights)
                 and bool(S._step_heal(s, doors, zones))}
            for m, tiles in _tiles(s).items():
                if m in lead: e["wild"].append((lead[m][0] * tiles, lead[m][1]))
            if s["kind"] == "trainer":
                if fought < len(rows):
                    # a core run's Potions before the battle (field_bag.py); the ones in it
                    # are used by the trials' own rule
                    e["mends"] = [(C.line_root(names[u["on"]]), u["item"]) for u in rows[fought].get("bagUse", ())
                                  if not u["when"] and u["item"] in HP]
                    if not league: e["duels"] = _fight(rows[fought], sec, badges)
                    e["after"] = bool(rows[fought].get("healedAfter"))
                fought += 1
            along = {m["name"]: m for m in hand.along(stage, i)} if states[n] else {}
            for who, plan in states[n]:
                m = along.get(plan.get("wall")) or along.get(plan["by"])
                turns = plan["throws"]["Poke"] + plan["turns"]
                if not m or turns >= balls.LONG: continue
                mon, foe = O.player_mon(m["species"], m["level"]), E.make_mon(names[who], plan["level"][-1])
                acts = _wild_acts(foe, mon, badges)
                e["catch"].append((Duel(C.line_root(m["species"]), mon["stats"]["hp"], None, 0, 1, 0, True, False,
                                        *acts, None, False, 1, ACTING.get(plan.get("status"), 1.0)), turns))
            out.append(e); n += 1
    need, ahead = frozenset(), 0
    for e in reversed(out):
        e["used"], e["ahead"] = need if not e["after"] else frozenset(), ahead if not e["after"] else 0
        if e["after"]: need, ahead = frozenset(), 0
        # (a walk's wild lead is needed where it is likelier than not to meet something)
        need |= {d.root for d in e["duels"]} | {d.root for d, _ in e["catch"]} \
            | {met[0][1].root for n, met in e["wild"] if n >= 0.5}
        ahead += e["steps"]
        if e["heal"]: need, ahead = frozenset(), 0
    return out


# ------------------------------------------------------------------ the trials
class _Trial:
    """One playing of the run: who is hurt, how, and what is in the bag. `open_`: {item
    class: the item a shop would sell without end}: what a buy is reckoned from."""
    def __init__(self, n):
        self.n, self.lost, self.status, self.bag = n, {}, {}, collections.Counter()
        # wanted: what the bag had not and the shop (`open`) gave; lacked: {"hp": times a Potion would
        # have helped and none in reach was large enough, status: times it had no cure}
        self.open, self.used, self.wanted, self.fell = {}, collections.Counter(), collections.Counter(), 0
        self.lacked, self.gap = collections.Counter(), FULL  # gap: the least HP that Potion had to give back

    def copy(self):
        t = _Trial(self.n)
        t.lost, t.status, t.bag = dict(self.lost), dict(self.status), self.bag.copy()
        return t

    def _take(self, item):
        self.used[item] += 1
        if self.bag[item] > 0: self.bag[item] -= 1
        else: self.wanted[item] += 1                       # out of the shop's (`open`)

    def potion(self, d, hp, chip):
        """The HP a Potion gives `d`'s Pokémon at `hp`, 0 where none is used: the smallest in
        reach (the bag's, or the shop's) that puts it out of the next hit's reach, else the
        largest; each only if it gives back more than the turn it costs takes (`chip`: what a
        poison or burn takes of it). The bag is used in the same order whether the shop's are
        endless or bought, or the count bought would not be the count used."""
        lost, reach = d.max - hp, d.top + chip
        have = sorted({i for i in HP if self.bag[i] > 0} | ({self.open["hp"]} if self.open.get("hp") else set()),
                      key=lambda i: (HP[i], price(i), i))
        gives = [i for i in have if min(HP[i], lost) > d.avg + chip]
        if not gives:
            if lost > d.avg + chip: self.lacked["hp"] += 1; self.gap = min(self.gap, d.avg + chip)
            return 0
        item = next((i for i in gives if hp + min(HP[i], lost) > reach), max(gives, key=HP.get))
        self._take(item)
        return min(HP[item], lost)

    def cure(self, status):
        """Use what cures a status: its own item or berry, what cures them all, the shop's."""
        have = sorted((i for i in CURES if self.bag[i] > 0 and status in CURES[i] and i not in HP),
                      key=lambda i: (len(CURES[i]), price(i))) or [i for s, i in self.open.get("cures", {}).items() if s == status]
        if not have: self.lacked[status] += 1; return False
        self._take(min(have, key=lambda i: (len(CURES[i]), price(i), i)))
        return True

    def give(self, rng, root, status, early=1):
        if self.status.get(root): return
        if status == "any": status = rng.choice(("burn", "freeze", "paralysis"))
        if status == "spore": status = rng.choice(("sleep", "poison", "paralysis"))
        # STATUS1_SLEEP_TURN((Random() & 3) + 2), counted down as it tries to move
        self.status[root] = (status, math.ceil(rng.randint(2, 5) / early) - 1 if status == "sleep" else 0)

    def foe_acts(self, rng, d, hp):
        if d.acting < 1 and rng.random() >= d.acting: return hp
        (vals, cum), acc, status, chance, only = d.acts[int(rng.random() * len(d.acts))] if len(d.acts) > 1 else d.acts[0]
        if acc < 1 and rng.random() >= acc: return hp
        if not only:
            r = rng.random()
            hp -= next((v for v, c in zip(vals, cum) if r <= c), vals[-1])
        if status and hp > 0 and (chance >= 1 or rng.random() < chance): self.give(rng, d.root, status, d.early)
        return hp

    def flee(self, rng, d):
        """One wild Pokémon run from: it moves after each try that fails."""
        if d.held and rng.random() < d.held: return self.duel(rng, d)
        lost, healed = self.lost.get(d.root, 0), 0
        if lost is None or lost >= d.max: return           # down since the last heal
        hp, tries = d.max - lost, iter(d.run)
        while hp > 0:
            chip = max(1, d.max // 8) if self.status.get(d.root, (None,))[0] in ("poison", "burn") else 0
            # as in `duel`: a Potion where the next hit could knock it out, and it isn't sure to be away first
            sure = len(d.run) == 1
            if not sure and hp <= d.top + chip and hp < d.max and healed < MAX_HEALS and (got := self.potion(d, hp, chip)):
                hp += got; healed += 1
            elif rng.random() < next(tries, d.run[-1]): break
            hp = self.foe_acts(rng, d, hp)
            if hp > 0 and self.status.get(d.root, (None,))[0] in ("poison", "burn"): hp -= max(1, d.max // 8)
            roll = rng.random() if hp > 0 and any(d.traps) else 1.0
            if roll < sum(d.traps):
                # held for the battle, or bound for some turns, which it fights out if it can hit
                if d.ours or roll < d.traps[1]:
                    self.lost[d.root] = d.max - hp
                    return self.duel(rng, d)
                for _ in range(rng.randint(*flee.BOUND)):
                    if hp > 0: hp = self.foe_acts(rng, d, hp) - max(1, d.max // flee.BOUND_CHIP)
        if hp <= 0: self.fell += 1; self.lost[d.root] = None; self.status.pop(d.root, None)
        else: self.lost[d.root] = d.max - hp

    def duel(self, rng, d, turns=None):
        """One foe. `turns`: a catch: nobody hits it, it is thrown at for that long, and
        one that no Potion helps is switched out, not left to fall."""
        lost = self.lost.get(d.root, 0)
        if lost is None or lost >= d.max: return           # down since the last heal
        hp, foe, healed, winding = d.max - lost, d.hp, 0, False
        if d.falls: self.lost[d.root] = None; return       # the plan sends it to fall
        if d.late: hp = self.foe_acts(rng, d, hp)
        left = TURN_CAP if turns is None else turns
        while hp > 0 and foe > d.to and left > 0:
            left -= 1
            s, n = self.status.get(d.root, (None, 0))
            first, moves = d.first and s != "paralysis", True
            # a hit that ends it before the foe moves needs no Potion
            ends = turns is None and first and d.least >= foe - d.to and s in (None, "poison", "burn")
            chip = max(1, d.max // 8) if s in ("poison", "burn") else 0
            low = not ends and hp <= d.top + chip
            if low and chip and hp > d.top and self.cure(s): del self.status[d.root]; moves = False; first = True
            elif low and hp < d.max and healed < MAX_HEALS and (got := self.potion(d, hp, chip)):
                hp += got; healed += 1; moves = False; first = True
            elif low and turns is not None: break
            elif s == "freeze":
                if rng.random() < THAW: del self.status[d.root]
                else: moves = False
            elif s == "sleep":
                if n <= 0: del self.status[d.root]
                else: self.status[d.root] = (s, n - 1); moves = False
            elif s == "paralysis" and rng.random() < STILL: moves = False
            if not first: hp = self.foe_acts(rng, d, hp)
            if hp <= 0: break
            if moves and d.ours and turns is None:
                (vals, cum), acc, per = d.ours
                if per == 2 and not winding: winding = True
                else:
                    winding = False
                    if rng.random() < acc:
                        r = rng.random()
                        foe -= next((v for v, c in zip(vals, cum) if r <= c), vals[-1])
                        if d.touch and rng.random() < d.touch[1]: self.give(rng, d.root, d.touch[0], d.early)
            if foe <= d.to: break
            if first: hp = self.foe_acts(rng, d, hp)
            if self.status.get(d.root, (None,))[0] in ("poison", "burn"): hp -= max(1, d.max // 8)
        if hp <= 0: self.fell += 1; self.lost[d.root] = None; self.status.pop(d.root, None)
        else: self.lost[d.root] = d.max - hp

    def mend(self, e, tops, root, last):
        """After a battle: cure one that is needed again before the next heal, or that the
        walk there would knock out, and use a Revive the route picked up on one that fell.
        `last`: the lines this very stop still needs."""
        if self.lost.get(root, 0) is None and (root in e["used"] or root in last):
            item = next((i for i in REVIVES if self.bag[i] > 0), None)
            if item: self._take(item); self.lost[root] = tops[root] // 2 if item == "ITEM_REVIVE" else 0
        s = self.status.get(root)
        if not s: return
        hp = tops[root] - (self.lost.get(root) or 0)
        if root in e["used"] or root in last or s[0] == "poison" and e["ahead"] // POISON_STEPS >= hp:
            if self.cure(s[0]): del self.status[root]

    def stop(self, k, e, tops):
        """One route stop: its walk, then its battle or its catches."""
        rng = random.Random(self.n * 100_003 + k)
        if e["heal"]: self.lost.clear(); self.status.clear()
        later = {d.root for d in e["duels"]} | {d.root for d, _ in e["catch"]}
        for n, met in e["wild"]:
            while n > 0 and rng.random() < n:              # n is well under one on nearly every walk
                n -= 1; r, root = rng.random() * sum(x for x, _ in met), met[0][1].root
                for share, d in met:
                    r -= share
                    if r <= 0: break
                self.flee(rng, d); self.mend(e, tops, root, later)
        for root, (s, _) in list(self.status.items()):     # not cured, or nothing to cure it with
            if s != "poison" or self.lost.get(root, 0) is None: continue
            self.lost[root] = self.lost.get(root, 0) + e["steps"] // POISON_STEPS
            if self.lost[root] >= tops[root]: self.lost[root] = None; del self.status[root]
        for d, turns in e["catch"]: self.duel(rng, d, math.ceil(turns)); self.mend(e, tops, d.root, ())
        for root, item in e["mends"]:
            lost = self.lost.get(root, 0)
            # skipped by one that these rolls left with little to heal
            if not lost or 2 * lost < min(HP[item], tops.get(root, FULL)): continue
            # the closest in size of the bag's and the shop's, in the one order `potion` keeps to
            have = {i for i in HP if self.bag[i] > 0} | ({self.open["hp"]} if self.open.get("hp") else set())
            use = min(have, key=lambda i: (abs(HP[i] - HP[item]), i), default=None)
            if use is None: self.lacked["hp"] += 1; self.gap = min(self.gap, lost); continue
            self._take(use); self.lost[root] = max(0, lost - HP[use])
        for d in e["duels"]: self.duel(rng, d)
        for root in {d.root for d in e["duels"]}: self.mend(e, tops, root, ())
        if e["after"]: self.lost.clear(); self.status.clear()


def _enough(uses, lost=()):
    """The fewest of an item that are enough in SURE of the trials. `lost`: the trials no count
    of it is enough in; where those alone are more than 1 - SURE, SURE of the others. The last
    one is used in WORTH of the trials at least."""
    at = lambda xs, share: sorted(xs)[max(0, math.ceil(share * len(xs)) - 1)]
    if not any(lost): return at(uses, SURE)
    left = [u for u, x in zip(uses, lost) if not x]
    if math.ceil(SURE * len(uses)) > len(left): return at(left or [0], SURE)
    worth = sorted(left, reverse=True)[math.ceil(WORTH * len(uses)) - 1]
    return min(at(left + [math.inf] * (len(uses) - len(left)), SURE), worth)


def as_good(item):
    """The items that do as much as one of the League's kit, itself first, then from the
    cheapest: a Potion of the same size or larger, a Max Revive for a Revive."""
    if item in HP: rest = sorted((i for i in HP if HP[i] >= HP[item] and i != item), key=lambda i: (price(i), i))
    else: rest = ["ITEM_MAX_REVIVE"] if item == "ITEM_REVIVE" else []
    return [item, *rest]


def league_wants(kit, bag):
    """{item: how many of the League's own bag (`kit`: {item name: count}, the section's
    leagueKit) are not in `bag`}, what is as good standing in, the largest Potions first."""
    bag, out = bag.copy(), collections.Counter()
    for nm, n in sorted(kit.items(), key=lambda x: (-HP.get(_ITEM[x[0]], 0), x[0])):
        for _ in range(math.ceil(n)):
            i = next((i for i in as_good(_ITEM[nm]) if bag[i] > 0), None)
            if i: bag[i] -= 1
            else: out[_ITEM[nm]] += 1
    return out


def plan(made, caps=None):
    """[{stop: index, stage, step, mart, item, count, yen(, league: 1 on the League's own)}]:
    one run's healing items over its `balls.setting`, in walking order. `caps`: {(stop,
    mart, item): the most the money bought there}, for a plan made again once that is known
    (balls.plan_run)."""
    import balls
    caps, buys = caps or {}, []
    acts, stops = made["script"], made["stops"]
    tops = {}                      # line -> its max HP at each stop, as last fought with
    peaks = []
    for e in acts:
        for d in [*(d for _, met in e["wild"] for _, d in met), *(d for d, _ in e["catch"]), *e["duels"]]: tops[d.root] = d.max
        peaks.append(dict(tops))
    shelves = made["shelves"]
    sells = lambda k, c: {i: m for m, items in sorted(shelves[k].items()) for i in items
                          if (i in HP and i not in CURES if c == "hp" else i in CURES and i not in HP and c in CURES[i])}
    classes = ("hp", *STATUSES)
    first = {c: [k for n, k in enumerate(ks) if not n or stops[ks[n - 1]][0] < stops[k][0]]
             for c in classes for ks in [[k for k in range(len(stops)) if sells(k, c)]]}
    trials = [_Trial(n) for n in range(TRIALS)]
    def ahead(k, due, hp):
        """(what each trial wants of the shop, over its own bag, from stop k until each due
        class is next on sale; the share that wanted a larger Potion than `hp`)."""
        ends = {c: next((x for x in first[c] if x > k), len(stops)) for c in due}
        cure = {c: min((i for i in sells(k, c)), key=lambda i: (price(i), i)) for c in due if c != "hp"}
        cures = set(cure.values())
        used, weak, small, was_small = [], [], 0, 0
        for t in trials:
            t = t.copy()
            t.open = {"hp": hp}
            seen = collections.Counter()
            for x in range(k, max(ends.values())):
                was = t.wanted.copy()
                # a Full Heal is wanted for each status only until that one's own cure is on
                # sale: Cinnabar's was bought for a poisoning after Vermilion's Antidotes
                t.open["cures"] = {c: i for c, i in cure.items() if x < ends[c]}
                if x == ends.get("hp"): small += t.lacked["hp"] > 0
                if (i := found(stops[x][2])): t.bag[i] += 1
                t.stop(x, acts[x], peaks[x])
                for i, n in (t.wanted - was).items():
                    if any(x < ends[c] for c in due if (i == hp if c == "hp" else i in cures and c in CURES[i])): seen[i] += n
            if ends.get("hp") == max(ends.values()): small += t.lacked["hp"] > 0
            used.append({i: seen[i] for i in cures | ({hp} if hp else set())})
            weak.append(small > was_small); was_small = small
        return used, weak
    for k in range(len(stops)):
        due = [c for c in classes if k in first[c]]
        if due:
            best = None
            for hp in sorted(sells(k, "hp")) if "hp" in due else [None]:
                used, weak = ahead(k, due, hp)
                small = sum(weak) / TRIALS
                # a play that a Potion of this size can't save is short however many are bought,
                # so it comes out of the same 1 - SURE as the plays that run out of them
                n = _enough([u[hp] for u in used], weak) if hp else 0
                cost = n * price(hp) + balls.TURN_YEN * sum(u[hp] for u in used) / TRIALS if hp else 0
                # one too small to help costs nothing, so it has to be large enough first
                cost = max(0, small - (1 - SURE)), cost
                if best is None or cost < best[0]: best = cost, used, hp, weak
            where = {i: m for c in due for i, m in sells(k, c).items()}
            for item in sorted(best[1][0], key=lambda i: (i not in HP, price(i), i)):
                want = _enough([u[item] for u in best[1]], best[3] if item == best[2] else ())
                if want: buys.append({"stop": k, "stage": stops[k][0], "step": stops[k][1], "mart": where[item],
                                      "item": item, "count": want, "yen": want * price(item)})
                for t in trials: t.bag[item] += min(want, caps.get((k, where[item], item), want))
        for t in trials:
            if (i := found(stops[k][2])): t.bag[i] += 1
            t.stop(k, acts[k], peaks[k])
    # the League's own bag, over what the walk leaves in it: each thing, or the cheapest that
    # is as good, at the last shop with one. That is the Plateau's for a Potion: dearer there
    # (a Max Potion), but nothing is left to spend that money on, and before it there is
    wants = [league_wants(made["kit"], t.bag) for t in trials]
    kit = {}
    for item in sorted(set().union(*wants)):
        ks = {k for k in range(len(stops)) if stops[k][:2] < made["leagueAt"]
              and any(i in items for items in shelves[k].values() for i in as_good(item))}
        if not ks: continue
        k = max(ks)
        # as that visit begins: its later stops may set off from the water (Celadon's pond)
        while k - 1 in ks and stops[k - 1][0] == stops[k][0]: k -= 1
        got = min((i for i in as_good(item) if any(i in items for items in shelves[k].values())), key=lambda i: (price(i), i))
        kit.setdefault((k, next(m for m, items in sorted(shelves[k].items()) if got in items), got), []).append(item)
    for (k, mart, got), items in sorted(kit.items(), key=lambda x: (x[0][0], x[0][2] not in HP, price(x[0][2]), x[0][2])):
        n = _enough([sum(w[i] for i in items) for w in wants])
        if n: buys.append({"stop": k, "stage": stops[k][0], "step": stops[k][1], "mart": mart, "item": got,
                           "count": n, "yen": n * price(got), "league": 1})
    return sorted(buys, key=lambda b: b["stop"])
