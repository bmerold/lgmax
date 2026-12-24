#!/usr/bin/env python3
"""Poké Balls along the route: what each catch throws, what the bag holds, and where to
buy more.

The route is walked stop by stop with a bag of balls:
  - Oak gives five Poké Balls with the Pokédex for the Parcel
    (PalletTown_ProfessorOaksLab scripts.inc, giveitem ITEM_POKE_BALL, 5);
  - ball item balls and hidden items the route picks up add one each;
  - each catch stop throws, per species it catches, the expected number of balls under
    the plan the run's own party has for it (weaken.advise): the member and move that
    weaken it without fainting it, a sleep or paralysis move if somebody who survives
    using it knows one, priced turn by turn (a sleep lasts 2-5 turns) over the damage
    rolls and the level it turns up at, and what the wild one does itself (it may flee,
    heal or trap);
  - an in-game trade takes a Pokémon out of the party (ChoosePartyMon,
    data/event_scripts.s), and a run that keeps the line it asks for has no spare of that
    name to give: it catches one more at the last stop that has it (spares.trade_source,
    the guide's "Catch one more" line), thrown for first at that stop.

The plan is one run's: parties differ by starter, trades, approach and six, so the odds,
the buys and the money do too.

Which ball: the one that makes the whole walk cheapest in money and time, a throw being
a battle turn worth TURN_YEN (`plan_run`'s last step). Poké Balls are the cheapest per
catch at every catch rate, and at any sensible price of a turn they stay the choice
(see YEN_PER_SECOND); a Great or Ultra Ball the route picks up is free, and goes to the
catch it saves the most on. The Master Ball from Silph Co.'s president is never thrown
on the route: it is kept for Mewtwo (RESERVED), which the route does not reach.

A catch that is still long gets help from the PC where that pays for the visit
(inhand.py, and `_fetches`): a Pokémon the run keeps, or the one catch helper. At honest
odds it seldom does: a helper caught 20 levels under a bird does not survive using its move.

Buying: each Poké Mart's stock is its `pokemart` list (data/maps/*/scripts.inc). The walk
passes a mart when a stop's path enters the mart's town (the map its door leads out to).
At each such pass the plan buys what the catches will throw up to the next pass, in a
later section, that sells the same ball, minus what the bag holds, rounded up: one trip
to the counter a section, not one a stop. A catch of LONG throws or more is bought for
with a reserve (`stock`): the average runs out more than one time in three. The money is
one ledger with the run's TMs and stones, which come first (`free_money`): no buy takes
what one of them needs, then or later, and a buy the money cuts is listed (`broke`).
The catch an in-game trade needs is the exception: the money for its Poké Balls is held
back before any TM is placed (`trade_hold`), and the bag keeps those balls for it. A
catch reached with the bag short is a shortfall: no mart was passed since, or the last
pass had no money to spare.

Pure planning over route.json and one run's solved sections; economy.py gives it the
money and the purchases, compact.py makes each buy a Mart stop of the walk and packs
each catch's line, verify.py checks the bag and replays the purse.
"""
import json, math, os, re, functools
import engine as E
import capture as CAP
import inhand
import pc_walk
import weaken

REPO = E.REPO
BALLS = ("Poke", "Great", "Ultra")
ITEM = {"Poke": "ITEM_POKE_BALL", "Great": "ITEM_GREAT_BALL", "Ultra": "ITEM_ULTRA_BALL"}
NAME = {"Poke": "Poké Ball", "Great": "Great Ball", "Ultra": "Ultra Ball", "Master": "Master Ball"}
BETTER = {"Poke": ("Poke", "Great", "Ultra"), "Great": ("Great", "Ultra"), "Ultra": ("Ultra",)}
# What a battle turn is worth in yen, so that a ball's price can be weighed against the
# throws it saves. A throw is one turn of training.SEC_PER_TURN (5 s; pc_walk.py keeps
# the same figure). A second of play is priced at what a run earns in one: about
# ¥585,000 (economy.json income, LeafGreen Squirtle with trades) over about 9.5 hours
# (some 5,500 battle and training turns at 5 s and the route's 24,000 tiles at 0.28 s),
# ¥17 a second, ¥85 a throw. At that rate, and at half or double it, Poké Balls win every
# catch: a Great Ball costs three times as much for 1.5x the odds and an Ultra Ball six
# times for 2x, so the first dearer ball pays at about ¥400 a throw (a Great Ball on an
# easy catch at full HP), and an Ultra Ball on a legendary bird only above ¥830.
YEN_PER_SECOND = 17
TURN_YEN = round(YEN_PER_SECOND * pc_walk.SEC_PER_TURN)
FETCH_TURNS = 12             # a PC visit to take one Pokémon out, in battle turns (a minute)
SHORT_YEN = 10_000           # per throw the bag can't cover: no saving is worth running out
weaken.TURN_YEN = TURN_YEN
# A catch of LONG throws or more can't be topped up from a shop (the birds are days from
# one): the bag holds enough for it SURE times in 100, not just the average. A catch is
# close to geometric, so that is ln(1 - SURE) / ln(1 - 1/mean) throws.
LONG, SURE = 20, 0.85
RESERVED = "Mewtwo"          # the one Master Ball is kept for it (Cerulean Cave, after the League)
OAK_BALLS = 5
OAK_STOP = "Deliver the Parcel — Pokédex from Oak"
MASTER_STOP = "Master Ball from the President"
# ViridianCity_Mart scripts.inc: the clerk only says "say hi to Oak" while the Parcel is
# out (VAR_MAP_SCENE_VIRIDIAN_CITY_MART 1), so its shop opens after the delivery
SHOP_AFTER = {"ViridianCity_Mart": OAK_STOP}
# TwoIsland scripts.inc: the stalls start on TwoIsland_Items_ShopInitial (Great Balls) and
# add Ultra Balls once Lostelle is home (TwoIsland_EventScript_SetShopStateAfterLostelleRescue)
STOCK_UNTIL = {"TwoIsland": ("Rescue Lostelle in the Berry Forest", frozenset({"Great"}))}
FOUND = {"Poke Ball": "Poke", "Great Ball": "Great", "Ultra Ball": "Ultra"}


def price(ball):
    return E.ITEMS[ITEM[ball]]["price"]


@functools.lru_cache(maxsize=1)
def marts():
    """{mart map: (town map, frozenset of balls sold)} from every pokemart list."""
    out = {}
    root = f"{REPO}/data/maps"
    for m in sorted(os.listdir(root)):
        sp, mp = f"{root}/{m}/scripts.inc", f"{root}/{m}/map.json"
        if not (os.path.exists(sp) and os.path.exists(mp)): continue
        txt = open(sp).read()
        sold = set()
        for lst in re.findall(r"\n(\w+)::\n((?:\s*\.2byte \w+\n)+)", txt):
            if not re.search(rf"pokemart {lst[0]}\b", txt): continue
            sold |= {b for b in BALLS if ITEM[b] in lst[1]}
        if not sold: continue
        out[m] = (_town(m), frozenset(sold))
    return out


OUTDOOR = ("MAP_TYPE_TOWN", "MAP_TYPE_CITY", "MAP_TYPE_ROUTE", "MAP_TYPE_OCEAN_ROUTE")

def _map_json(m):
    return json.load(open(f"{REPO}/data/maps/{m}/map.json"))

def _town(m, depth=4):
    """The outdoor map a shop's doors lead out to (Two Island's stalls are outdoors
    already; Celadon's Dept. Store goes through its 1F)."""
    seen, frontier = {m}, [m]
    for _ in range(depth):
        nxt = []
        for x in frontier:
            if _map_json(x).get("map_type") in OUTDOOR: return x
            for w in _map_json(x).get("warp_events", []):
                d = _folder(w["dest_map"])
                if d not in seen and os.path.exists(f"{REPO}/data/maps/{d}/map.json"):
                    seen.add(d); nxt.append(d)
        frontier = nxt
    return m


@functools.lru_cache(maxsize=1)
def _folders():
    root = f"{REPO}/data/maps"
    out = {}
    for m in os.listdir(root):
        p = f"{root}/{m}/map.json"
        if os.path.exists(p): out[json.load(open(p))["id"]] = m
    return out


def _folder(map_const):
    return _folders().get(map_const, map_const)


# shops that aren't a town's Poké Mart, by their own map
SHOP_NAMES = {"CeladonCity_DepartmentStore_2F": "Celadon Dept. Store (2F)",
              "TwoIsland": "Two Island market stalls",
              "IndigoPlateau_PokemonCenter_1F": "Indigo Plateau Pokémon Center shop",
              "TrainerTower_Lobby": "Trainer Tower shop"}

def shop_name(mart):
    """What the guide calls a shop: a town's Poké Mart, or the shop's own name."""
    import build_graph as G
    return SHOP_NAMES.get(mart) or f"{G.pretty_location(marts()[mart][0])} Poké Mart"


MART = "mart"                # the kind of a Mart stop (compact.py makes one per buy)

@functools.lru_cache(maxsize=None)
def door(mart):
    """(town map, [x, y]) of the door a shop is entered by from its town: the town's
    warp (data/maps/<town>/map.json warp_events) that leads to the shop's map, or to
    the building it is a floor of (Celadon's Dept. Store). A shop that stands outdoors
    (Two Island's stalls) is where its clerk is."""
    town = marts()[mart][0]
    if town == mart:
        # TwoIsland_EventScript_Clerk branches to one pokemart list per shop state, so
        # the clerk is found by its graphic: the map has one
        o = next((o for o in _map_json(mart).get("object_events", [])
                  if o.get("graphics_id") == "OBJ_EVENT_GFX_CLERK"), None)
        return town, [o["x"], o["y"]] if o else [0, 0]
    def leads(m, depth=2):
        return m == mart or (depth and _map_json(m).get("map_type") not in OUTDOOR and any(
            leads(_folder(w["dest_map"]), depth - 1) for w in _map_json(m).get("warp_events", [])
            if os.path.exists(f"{REPO}/data/maps/{_folder(w['dest_map'])}/map.json")))
    w = next((w for w in _map_json(town).get("warp_events", []) if leads(_folder(w["dest_map"]))), None)
    return town, [w["x"], w["y"]] if w else [0, 0]


def what(buys):
    """A Mart stop's name: with where it stands, its tick's identity on the page."""
    return "Buy " + " and ".join(f"{b['count']} {NAME[b['ball']]}{'s' if b['count'] > 1 else ''}" for b in buys)


def _passes(step):
    """The maps a stop's walk enters."""
    return {p[0] for p in step.get("path") or []} | {step["map"]}


def _catches(step):
    """Species names one catch stop catches, or [] (trades and gifts throw nothing)."""
    what = step["what"]
    if step["kind"] == "catch" and not step["map"].startswith("SafariZone"):
        return [re.sub(r" \(\d+%\)$", "", s) for s in step.get("species", [])]
    if step["kind"] == "event" and re.match(r"(Wake & )?[Cc]atch ", what):
        return list(step.get("species", []))
    return []


def trade_catches(route):
    """{(stage, i): [(species name, the name the trade asks for, (its stage, step))]}:
    one more catch for each in-game trade, at the stop spares.py has a run make it (the
    Safari Zone's throw the park's own balls). Which of them a run makes is
    inhand.Hand.spare_gone's to say."""
    import spares
    names = {v["name"]: k for k, v in E.SPECIES.items()}
    steps = {st["stage"]: st["steps"] for st in route["stages"]}
    out = {}
    for stage, sts in steps.items():
        for i, s in enumerate(sts):
            give = spares.GIVE.search(s["what"])
            at = give and spares.trade_source(steps, names, stage, i, give[1])
            if at and not steps[at[0]][at[1]]["map"].startswith("SafariZone"):
                out.setdefault(at[:2], []).append((at[2], give[1], (stage, i)))
    return out


def _rate(name):
    return E.SPECIES[next(k for k, v in E.SPECIES.items() if v["name"] == name)]["catchRate"]


def throws(name, ball, state):
    """Expected throws of `ball` to catch one, under the plan the run has for it
    (`state`: weaken.advise): its weakening, its status for as long as that lasts, over
    the damage rolls and the encounter table's own level odds."""
    return state["throws"][ball]


def stock(n):
    """Throws to have in the bag for a catch of `n` expected throws (LONG, SURE)."""
    return n if n < LONG else math.log(1 - SURE) / math.log(1 - 1 / n)


def plan_cost(state):
    """What a catch costs under its plan, in yen: Poké Balls, and a turn for each throw
    and each turn that is none."""
    return cost(state["throws"]["Poke"], "Poke") + state["turns"] * TURN_YEN


def cost(n, ball):
    """What `n` throws of a ball cost a run, in yen: the balls, and a battle turn each."""
    return n * (price(ball) + TURN_YEN)


_HANDED, _PLANS = {}, {}
KEPT_PLANS = 4               # plans cached: each holds its run, so the cache must stay small
def _handed(route):
    """line root -> (stage, step) of the stop that hands it over, once per route object."""
    hit = _HANDED.get(id(route))
    if hit is None or hit[0] is not route:
        import progression, standin
        hit = _HANDED[id(route)] = (route, standin.handed_over(
            route, progression.full_availability(), {v["name"]: k for k, v in E.SPECIES.items()}))
    return hit[1]


def hand(route, run):
    """inhand.Hand for one run: who is in its party, and in its PC, at each stop."""
    import sections
    return inhand.Hand(run, route, _handed(route), sections.pc_on_walk)


def _setting_of(route, run):
    """`setting`, once per route and run (economy asks per budget round, on a fresh copy
    of the run each time: the last few are kept)."""
    hit = _PLANS.get((id(route), id(run)))
    if hit is None or hit[0] is not route or hit[1] is not run:
        while len(_PLANS) >= KEPT_PLANS: del _PLANS[next(iter(_PLANS))]
        hit = _PLANS[(id(route), id(run))] = [route, run, setting(route, hand(route, run)), {}]
    return hit


def plan(route, run, cash, bought=(), held=()):
    """plan_run, once per route and run. `run`: one run's solved sections, {stage:
    section}; `cash`: what it is paid and where (economy.cash), `bought`: what its TMs
    and stones take and where (economy.purchases), `held`: `trade_hold`. All three are
    the run's own too."""
    hit = _setting_of(route, run)
    if "plan" not in hit[3]: hit[3]["plan"] = plan_run(hit[2], cash, bought, held)
    return hit[3]["plan"]


def trade_hold(route, run):
    """[(stage, step, yen)]: the money held back for the catches the run's in-game trades
    need, each at the last shop pass before it that sells Poké Balls, for its expected
    throws rounded up. The trade's Pokémon is needed, a TM is not: economy.earned takes
    these out before any TM or stone is placed, and the ball plan spends them there
    (`free_money`). A catch with no such pass before it has the bag alone."""
    s = _setting_of(route, run)[2]
    out = []
    for k, row in enumerate(s["thrown"]):
        for j, (name, trade) in enumerate(row):
            at = trade and next((x for x in range(k, -1, -1) if any("Poke" in sold for sold in s["passes"][x].values())), None)
            if at is not None and at is not False:
                out.append((*s["stops"][at][:2], math.ceil(throws(name, "Poke", s["states"][k][j][1])) * price("Poke")))
    return out


def _fetches(stops, thrown, hand, names):
    """One state per catch, [[(species, state)] per stop]: weaken.advise from the party
    in hand and, where it pays, from one more fetched from the PC (inhand.Hand.fetch).
    A fetch pays when it makes the catch cheaper (plan_cost: balls and turns, the status
    priced for as long as it lasts) by more than the PC visit (FETCH_TURNS). The run's
    own kept Pokémon come first; of the rest, only ones that know a sleep or paralysis
    move as caught are looked at, and one of them serves the whole run: the catch helper,
    the one that saves the most. A stretch between two PCs fetches one Pokémon, the first
    catch's. Nobody is fetched for a wild Pokémon that traps (weaken.TRAPS): the fetched
    one could not be taken off the field again."""
    base, options = {}, {}
    worth = FETCH_TURNS * TURN_YEN
    for k, (stage, i, s) in enumerate(stops):
        for j, (name, _) in enumerate(thrown[k]):
            levels = weaken.wild_levels(s, name)
            along = hand.along(stage, i)
            st = base[(k, j)] = {**weaken.advise(names[name], levels, along),
                                 "level": [levels[0][0], levels[-1][0]]}
            was = plan_cost(st)
            if was <= worth or weaken.wild_ways(names[name], tuple(l for l, _ in levels))[2]: continue
            for m, kept, how in hand.fetch(stage, i):
                if not kept and not any(E.MOVES[mv]["effect"] in weaken.STATUS for mv in m["moves"]): continue
                got = weaken.advise(names[name], levels, along + [{**m, "frail": True}])
                if m["name"] not in (got["by"], got["statusBy"]): continue
                saves = was - plan_cost(got)
                if saves > worth:
                    options.setdefault((k, j), []).append((saves, m["name"], kept, {
                        **got, "level": st["level"],
                        "fetch": {"name": m["name"], "level": m["level"], "top": m.get("top", m["level"]),
                                  "kept": kept, **how}}))
    # the catch helper: over the kept ones' best, what each other name adds, run-wide
    adds = {}
    for opts in options.values():
        best = max((sv for sv, _, kept, _ in opts if kept), default=0)
        for sv, n, kept, _ in opts:
            if not kept and sv > best: adds[n] = adds.get(n, 0) + sv - best
    helper = max(sorted(adds), key=adds.get, default=None)
    out, fetched = [], {}                  # fetched: (stage, PC step) -> the one name a stretch brings
    for k, (stage, i, s) in enumerate(stops):
        row = []
        for j, (name, _) in enumerate(thrown[k]):
            st = base[(k, j)]
            for sv, n, kept, got in sorted(options.get((k, j), []), key=lambda o: (-o[0], o[1])):
                at = (stage, got["fetch"]["step"])
                if (kept or n == helper) and fetched.setdefault(at, n) == n:
                    st = got; break
            row.append((name, st))
        out.append(row)
    return _seats(stops, out, base, hand)


def _seats(stops, states, base, hand):
    """Who stays in the PC for each fetched Pokémon, now that every catch line is known:
    one of the section's team that nothing between the two PCs needs (inhand.Hand.needed)
    and no catch line there names; else nobody is named, where the stretch needs at most
    five lines with those the catch lines name counted in. A fetch with no such seat is
    undone: that catch goes back to what the party in hand can do."""
    def named(stage, lo, hi):
        return {n for (stg, i, _), row in zip(stops, states) if stg == stage and lo <= i < hi
                for _, st in row for n in (st["by"], st["statusBy"]) if n}
    for k, ((stage, i, _), row) in enumerate(zip(stops, states)):
        for j, (name, st) in enumerate(row):
            f = st.get("fetch")
            if not f: continue
            leave = hand.seat(stage, f["step"], f["until"], named(stage, f["step"], f["until"]) - {f["name"]})
            if leave is False: row[j] = (name, base[(k, j)])
            else: row[j] = (name, {**st, "fetch": {**f, "leave": leave}})
    return states


def free_money(cash, bought, held=()):
    """f(stage, step) -> the money a ball buy on the walk to that step may take, before
    any ball is paid for. It is one ledger with the run's TMs and stones (`bought`:
    [(stage, step, yen)], economy.purchases), and they come first: what is in hand
    before the step (celadon.in_hand's rule) less every purchase made by then, and no
    more than is left over at each purchase still ahead, so none of them is starved.
    `held` (trade_hold) is money the TMs were placed around: it counts as spent until
    its own step, and is there to spend from that step on."""
    def left(point):
        return (sum(yen for st, i, yen in cash if (st, i) < point)
                - sum(yen for st, i, yen in (*bought, *held) if (st, i) <= point))
    ahead = sorted({(st, i) for st, i, _ in (*bought, *held)})
    return lambda stage, step: (min(left(q) for q in [(stage, step), *(q for q in ahead if q > (stage, step))])
                                + sum(yen for st, i, yen in held if (st, i) <= (stage, step)))


def setting(route, hand):
    """What one run's ball plan is made over, before any money: {stops: [(stage, step,
    the step)], thrown: [[(species, caught for a trade)] per stop], states: [[(species,
    its catch plan, weaken.advise)] per stop], passes: [{mart: the balls it sells then}
    per stop], found: [the ball picked up at the stop or None], reach: [the balls a
    catch there could be]}."""
    stops = [(st["stage"], i, s) for st in route["stages"] for i, s in enumerate(st["steps"])]
    more = trade_catches(route)
    names = {v["name"]: k for k, v in E.SPECIES.items()}
    # A run with no spare of the name a trade asks for catches one more (spares.py's `tc`);
    # any other trades the one it caught for the Pokédex. The trade's own comes first, so
    # that a bag the money left short is short on a Pokédex catch, which can wait, and
    # not on the one the trade needs.
    thrown = [[(n, True) for n, asked, t in more.get((stage, i), []) if hand.spare_gone(n, asked, t)] + [(n, False) for n in _catches(s)]
              for stage, i, s in stops]
    states = _fetches(stops, thrown, hand, names)
    opened, done = set(), set()
    def open_marts(k):
        """{mart: balls it sells now} for the marts this stop passes, shop open."""
        s = stops[k][2]
        out = {}
        for m, (town, sold) in marts().items():
            if not (m in _passes(s) or town in _passes(s)): continue
            if m in SHOP_AFTER and m not in opened: continue
            until = STOCK_UNTIL.get(m)
            out[m] = until[1] if until and until[0] not in done else sold
        # the stop itself comes at the end of its walk, so what it opens opens after
        opened.update(m for m, w in SHOP_AFTER.items() if w == s["what"])
        done.add(s["what"])
        return out
    passes = [open_marts(k) for k in range(len(stops))]
    found = [FOUND[s["what"]] if s["kind"] in ("item", "hidden") and s["what"] in FOUND else None
             for _, _, s in stops]
    # the balls a catch could be: sold by an open shop passed by then, or picked up
    reach, seen = [], set()
    for k in range(len(stops)):
        seen |= {b for sold in passes[k].values() for b in sold} | ({found[k]} if found[k] else set())
        reach.append([b for b in BALLS if b in seen])
    return {"stops": stops, "thrown": thrown, "states": states, "passes": passes, "found": found, "reach": reach}


def plan_run(setting, cash, bought=(), held=()):
    """{"buys": [...], "catches": [...], "short": [...], "broke": [...]} for one run of
    one version's route, over its `setting`. `cash`: [(stage, step, yen)] the run is
    paid, `bought`: the same for its TMs and stones, `held`: for its trades' catches
    (trade_hold); a buy never takes more than `free_money` has for it.
    buys: {stage, step, mart, ball, count, yen(, sure: the long catch whose reserve it
    holds, `stock`)}, made on the walk to that step; broke:
    {stage, step, mart, ball, missing}, the balls a pass wanted and the money did not
    reach (it may have bought none);
    catches: {stage, step, species, ball, throws, used: {ball: throws taken from the
    bag, its own first and then a better one}, left: of that ball in the bag after,
    missing: throws the bag could not cover, reach: the balls it could have been (sold
    by a shop passed, or picked up), level: [lowest, highest] the wild one is found
    at, by, move, hits, hp, bands, dist, statusBy, statusMove, status: the weakening
    (weaken.advise)(, fetch: {name, level, top, kept, step, town, leave}: the Pokémon
    to take out of the PC for it, inhand.Hand.fetch)(, trade: 1 on the one more caught
    for an in-game trade)}; short: {stage, step, species, ball, missing}, catches the
    bag can't cover."""
    stops, thrown, states, passes, found, reach = (setting[k] for k in ("stops", "thrown", "states", "passes", "found", "reach"))
    free = free_money(cash, bought, held)
    purse = [free(stage, i) for stage, i, _ in stops]
    odds = {(k, j, b): throws(n, b, st) for k in range(len(stops))
            for j, (n, st) in enumerate(states[k]) for b in BALLS}
    # what a long catch wants in the bag beyond its average (stock)
    extra = {key: stock(n) - n for key, n in odds.items()}
    # where a ball's need stops being counted: the next pass, in a later section, that sells it
    sells = {b: [k for k in range(len(stops)) if any(b in sold for sold in passes[k].values())] for b in BALLS}

    def walk(chosen):
        """The bag along the route with one ball per catch -> (the plan, what it costs:
        the buys, a turn a throw, and SHORT_YEN for each throw the bag can't cover)."""
        def need(ball, k0):
            end = next((k for k in sells[ball] if stops[k][0] > stops[k0][0]), len(stops))
            mine = [(k, j, ball) for k in range(k0, end) for j in range(len(states[k]))
                    if chosen.get((k, j), "Poke") == ball]
            # the reserve is one: what the longest catch ahead wants over its average
            long = max(mine, key=lambda x: extra[x], default=None)
            # what the bag keeps back for trades past that pass is not there to throw before it
            past = sum(odds[(k, j, ball)] for k, j in kept_back if k >= end and chosen.get((k, j), "Poke") == ball)
            return sum(odds[x] for x in mine) + past + (extra[long] if long else 0), \
                long and extra[long] > 0 and states[long[0]][long[1]][0]
        bag = {b: 0.0 for b in (*BALLS, "Master")}
        buys, catches, short, broke, spent, thrown_n, lacking = [], [], [], [], 0, 0.0, 0.0
        for k, (stage, i, s) in enumerate(stops):
            if s["what"] == OAK_STOP: bag["Poke"] += OAK_BALLS
            # the President's Master Ball stays in the bag: it is Mewtwo's (RESERVED)
            if s["what"] == MASTER_STOP: bag["Master"] += 1
            if found[k]: bag[found[k]] += 1
            for mart, sold in passes[k].items():
                for ball in sorted(sold):
                    wanted, sure = need(ball, k)
                    want = math.ceil(wanted - bag[ball] - 1e-9)
                    n = min(want, max(0, purse[k] - spent) // price(ball))
                    if n > 0:
                        bag[ball] += n; spent += n * price(ball)
                        buys.append({"stage": stage, "step": i, "mart": mart, "ball": ball,
                                     "count": n, "yen": n * price(ball), **({"sure": sure} if sure else {})})
                    if want > n:
                        broke.append({"stage": stage, "step": i, "mart": mart, "ball": ball, "missing": want - n})
            for j, ((name, st), (_, trade)) in enumerate(zip(states[k], thrown[k])):
                ball = chosen.get((k, j), "Poke")
                # what the bag keeps back for the trades' catches still ahead (`kept_back`)
                owed = {}
                for k2, j2 in kept_back:
                    if (k2, j2) > (k, j):
                        b2 = chosen.get((k2, j2), "Poke"); owed[b2] = owed.get(b2, 0.0) + odds[(k2, j2, b2)]
                have = lambda b: bag[b] - owed.get(b, 0.0)
                # a ball the bag holds: the plan's, else a better one a pickup put there
                held = ball if have(ball) > 1e-9 else next((b for b in BETTER[ball] if have(b) > 1e-9), ball)
                total = t = odds[(k, j, held)]
                used = {}
                for b in BETTER[held]:
                    use = min(t, max(0.0, have(b))); bag[b] -= use; t -= use
                    if use > 0: used[b] = use
                    if t <= 1e-9: break
                if t > 1e-9: short.append({"stage": stage, "step": i, "species": name, "ball": held,
                                           "missing": round(t, 2)})
                # in Poké Ball throws, so that a dearer ball is not chosen for missing fewer
                lacking += t * odds[(k, j, "Poke")] / total
                thrown_n += total
                catches.append({**st, "odds": st["throws"], "stage": stage, "step": i, "species": name,
                                "ball": held, "throws": total, "used": used, "left": bag[held], "reach": reach[k],
                                "missing": t if t > 1e-9 else 0,
                                **({"trade": 1} if trade else {})})
        return ({"buys": buys, "catches": catches, "short": short, "broke": broke},
                spent + TURN_YEN * thrown_n + SHORT_YEN * lacking)

    # A catch for an in-game trade comes before the Pokédex's: where the bag would run
    # short at one, the balls it throws are kept back from every catch before it, and the
    # walk is planned again (the trade's Pokémon is needed; a Pokédex catch can wait).
    kept_back = set()
    for _ in range(sum(len(s) for s in states) + 1):
        # Poké Balls for every catch, then each change of one catch's ball that makes the
        # whole walk cheaper, the biggest saving first: a dearer ball where the turns it
        # saves are worth its price, a found one (free in the bag) where it saves the most
        chosen, (best, total) = {}, walk({})
        lacking = {(c["stage"], c["step"], c["species"]) for c in best["short"]}
        tries = []
        for k in range(len(stops)):
            for j, (name, st) in enumerate(states[k]):
                for b in reach[k]:
                    free = any(found[x] == b for x in range(k + 1))
                    # a dearer ball where it is cheaper for the catch or free, and where the bag
                    # has no Poké Ball for it: the shop passed since may sell only the dearer one
                    lacks = (stops[k][0], stops[k][1], name) in lacking
                    if b != "Poke" and (free or lacks or cost(odds[(k, j, b)], b) < cost(odds[(k, j, "Poke")], "Poke")):
                        tries.append((walk({(k, j): b})[1], k, j, b))
        for was, k, j, b in sorted(tries):
            if was >= total: break
            got, now = walk({**chosen, (k, j): b})
            if now < total: chosen[(k, j)], best, total = b, got, now
        # The money goes to the catches in the order the walk meets them. Where the last shop
        # passed before a catch sold only a dearer ball than its own and was not cut short by
        # the money, the bag has no business being short there: that catch takes the shop's
        # ball, and the pass buys it or is cut (verify.py holds the plan to this).
        order = [(k, j) for k in range(len(stops)) for j in range(len(states[k]))]     # as walk lists them
        for _ in order:
            fix = None
            for key, c in zip(order, best["catches"]):
                if not c["missing"]: continue
                last = max(((x["stage"], x["step"], kind == "cut", x["ball"])
                            for kind, xs in (("buy", best["buys"]), ("cut", best["broke"])) for x in xs
                            if x["ball"] in BETTER[c["ball"]] and (x["stage"], x["step"]) <= (c["stage"], c["step"])),
                           default=None)
                if last and not last[2] and chosen.get(key, "Poke") != last[3]: fix = (key, last[3]); break
            if not fix: break
            chosen[fix[0]] = fix[1]
            best, total = walk(chosen)
        late = {key for key, c in zip(order, best["catches"]) if c.get("trade") and c["missing"]} - kept_back
        if not late: break
        kept_back |= late
    return best



if __name__ == "__main__":
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    route = json.load(open(os.path.join(here, "route.json")))
    import economy
    graph = json.load(open(os.path.join(here, "encounters.json")))
    for mode, by in json.load(open(os.path.join(here, "sections.json")))["sections"].items():
        for starter, run in by.items():
            p = economy.ball_plan(graph, route, starter, run)
            print(mode, starter, len(p["catches"]), "catches;", sum(b["yen"] for b in p["buys"]),
                  "yen on", sum(b["count"] for b in p["buys"]), "balls in", len(p["buys"]), "buys;",
                  len(p["short"]), "short")
