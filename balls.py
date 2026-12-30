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
(inhand.py, and `_fetches`): a Pokémon the run keeps, or its one catcher, which may be
raised a few levels for a sleep or paralysis move. The catcher may faint: the plan is
priced over the chance (weaken.py), and against a bird 20 levels above it paralysis,
which has to land once, is worth more than a sleep that has to be renewed.

Buying: each Poké Mart's stock is its `pokemart` list (data/maps/*/scripts.inc). The walk
passes a mart when a stop's path enters the mart's town (the map its door leads out to).
At each such pass the plan buys what the catches will throw up to the next pass, in a
later section, that sells the same ball, minus what the bag holds, rounded up: one trip
to the counter a section, not one a stop. A one-chance catch (`setting`'s `once`: a
scripted battle, gone for good if it is won, and Snorlax's if it is run from) of LONG throws or more has
its balls kept in the bag for it, never fewer than its average (`stock`). A Snorlax gets a
reserve over that: the average runs out more than one time in three. A bird is there again
after a run, so it gets about the average (BIRDS_SURE). The healing items are bought at the same
counters out of the same purse (healing.py; whose money comes first is said above
ULTRAS_FOR), and what the plan spends is held back from the run's TMs and stones
(`held_for`, economy.earned), which the solve plans on the rest. A buy the money in hand
did not reach is listed (`broke`). A catch reached with the bag short is a shortfall: no
mart was passed since, or the run had not the price of a ball at the last pass.

Pure planning over route.json and one run's solved sections; economy.py gives it the
money and the purchases, compact.py makes each buy a Mart stop of the walk and packs
each catch's line, verify.py checks the bag and replays the purse.
"""
import json, math, os, re, functools
import engine as E
import capture as CAP
import healing
import inhand
import pc_walk
import tactics as TAC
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
# ¥17 a second, ¥85 a throw. At that rate Poké Balls win every catch the plans make. A
# Great Ball costs three times as much and an Ultra Ball six times; their 1.5x and 2x are
# of a ball bonus, and at catch rate 3 the game's integer odds (capture.chance_at) make
# them worth more than that: a Great Ball is about 2x and an Ultra Ball about 3x on a
# bird weakened to yellow (LeafGreen Squirtle's Moltres: 154, 75 and 49 throws). So the
# first dearer ball pays at about ¥180 a throw (a Great Ball on that Moltres), and on
# most birds an Ultra Ball pays before a Great one, at ¥450-700.
YEN_PER_SECOND = 17
TURN_YEN = round(YEN_PER_SECOND * pc_walk.SEC_PER_TURN)
# A second catcher is one more Pokémon to keep track of: it is taken only where it saves
# the run's catches this much over the first (a caught Zapdos's Thunder Wave on Moltres does).
SECOND_CATCHER_YEN = 4_000
FETCH_TURNS = 12             # a PC visit to take one Pokémon out, in battle turns (a minute)
SHORT_YEN = 10_000           # per throw the bag can't cover: no saving is worth running out
weaken.TURN_YEN = TURN_YEN
# A catch of LONG throws or more can't be topped up from a shop (the birds are days from
# one): the bag holds enough for it this often (`stock`). SURE is for one that is gone
# however its battle ends (Snorlax), so it is over the average.
LONG, SURE = 20, 0.85
# The legendary birds get about their average, the owner's choice. One you run from is there
# again: only a knock-out or a catch sets its FLAG_FOUGHT_<bird>, and with that unset the map's
# ON_TRANSITION clears the flag that hides it (scripts.inc of SeafoamIslands_B4F, PowerPlant
# and MtEmber_Summit). So running short costs a trip to a shop, not the bird, and the reserve's
# money goes to TMs. `stock` never holds less than the average, and 0.63 is about how often the
# average is enough: 1 - 1/e, for many throws at a small chance each.
BIRDS_SURE = 0.63
# Whose money comes first at a counter, balls or healing items (healing.py): a catch that
# can't be had again, or whose Pokémon another catch's plan or a trade uses, takes what it
# wants, and the bag gets what is left (it runs short of a Potion once in a while; the catch
# never comes back, and the trade waits for its Pokémon). Then the healing items, then the balls of the catches that can be made any day:
# those wait, and the fights on the way do not. The TMs and stones come after them all.
# The owner's rule for the last bird: Moltres is thrown at with Ultra Balls first, as many
# as the money that is left over buys, and with Poké Balls after them. It is no price of
# time (TURN_YEN, by which Poké Balls win): the money has nothing better to do by then.
# "Left over" is after every TM, stone, healing item and other ball the run buys
# (with_ultras), so it takes nothing from them. Articuno and Zapdos keep Poké Balls.
ULTRAS_FOR = "Moltres"
RESERVED = "Mewtwo"          # the one Master Ball is kept for it (Cerulean Cave, after the League)
OAK_BALLS = 5
# (Oak has five more for a player who comes back to the lab after the Route 22 rival with
# no Poké Ball left in the bag: PlayerOutOfBalls -> GivePlayerMoreBalls, `checkitem
# ITEM_POKE_BALL` and VAR_MAP_SCENE_ROUTE22 >= 2, PalletTown_ProfessorOaksLab scripts.inc.
# The route is not in Pallet again before it has passed three shops, so none are counted.)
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


@functools.lru_cache(maxsize=1)
def drugstores():
    """{shop map: its town} of every shop that sells something for the bag of healing items
    (healing.py) or an X item, the League's kit: the ball shops and Celadon's 5F."""
    out = {}
    for m in sorted(os.listdir(f"{REPO}/data/maps")):
        sp = f"{REPO}/data/maps/{m}/scripts.inc"
        if not os.path.exists(sp) or "pokemart " not in open(sp).read(): continue
        if any(i in healing.HP or i in healing.CURES or i in healing.REVIVES or i in healing.X_ITEMS
               for i in healing.shelf(m)): out[m] = _town(m)
    return out


OUTDOOR = ("MAP_TYPE_TOWN", "MAP_TYPE_CITY", "MAP_TYPE_ROUTE", "MAP_TYPE_OCEAN_ROUTE")

def _map_json(m):
    return json.load(open(f"{REPO}/data/maps/{m}/map.json"))

@functools.lru_cache(maxsize=None)
def _way_out(m, depth=6):
    """(the outdoor map a shop's doors lead out to, the map its street door opens on): Two
    Island's stalls are outdoors already, and Celadon's Dept. Store goes down floor by
    floor to its 1F, its 5F being five warps from the street."""
    seen, frontier = {m}, [(m, m)]
    for _ in range(depth):
        nxt = []
        for x, inside in frontier:
            if _map_json(x).get("map_type") in OUTDOOR: return x, inside
            for w in _map_json(x).get("warp_events", []):
                d = _folder(w["dest_map"])
                if d not in seen and os.path.exists(f"{REPO}/data/maps/{d}/map.json"):
                    seen.add(d); nxt.append((d, x))
        frontier = nxt
    return m, m


def _town(m): return _way_out(m)[0]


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
              "CeladonCity_DepartmentStore_5F": "Celadon Dept. Store (5F)",
              "TwoIsland": "Two Island market stalls",
              "IndigoPlateau_PokemonCenter_1F": "Indigo Plateau Pokémon Center shop",
              "TrainerTower_Lobby": "Trainer Tower shop"}

def shop_name(mart):
    """What the guide calls a shop: a town's Poké Mart, or the shop's own name."""
    import build_graph as G
    if not isinstance(mart, str):          # several floors on one visit: Celadon's Dept. Store
        floors = sorted(re.search(r"\dF$", m)[0] for m in mart if re.search(r"_\dF$", m))
        return shop_name(next(iter(mart))) if len(mart) == 1 else f"Celadon Dept. Store ({' and '.join(floors)})"
    return SHOP_NAMES.get(mart) or f"{G.pretty_location(_town(mart))} Poké Mart"


MART = "mart"                # the kind of a Mart stop (compact.py makes one per buy)

@functools.lru_cache(maxsize=None)
def door(mart):
    """(town map, [x, y]) of the door a shop is entered by from its town: the town's
    warp (data/maps/<town>/map.json warp_events) that leads to the shop's map, or to
    the building it is a floor of (Celadon's Dept. Store). A shop that stands outdoors
    (Two Island's stalls) is where its clerk is."""
    town = _town(mart)
    if town == mart:
        # TwoIsland_EventScript_Clerk branches to one pokemart list per shop state, so
        # the clerk is found by its graphic: the map has one
        o = next((o for o in _map_json(mart).get("object_events", [])
                  if o.get("graphics_id") == "OBJ_EVENT_GFX_CLERK"), None)
        return town, [o["x"], o["y"]] if o else [0, 0]
    w = next((w for w in _map_json(town).get("warp_events", []) if _folder(w["dest_map"]) == _way_out(mart)[1]), None)
    return town, [w["x"], w["y"]] if w else [0, 0]


def basket(buys, heals):
    """[[name, count, yen], ...] of what one visit buys: the balls, then the bag's items,
    one row each."""
    out = {}
    for nm, b in [(NAME[b["ball"]], b) for b in buys] + [(healing.name(h["item"]), h) for h in heals]:
        row = out.setdefault(nm, [nm, 0, 0])
        row[1] += b["count"]; row[2] += b["yen"]
    return list(out.values())


def what(rows):
    """A Mart stop's name, from its `basket`: with where it stands, its tick's identity on
    the page. "Buy 10 Poké Balls, 2 Potions and 4 Antidotes"."""
    said = [f"{n} {nm}{'s' if n > 1 else ''}" for nm, n, _ in rows]
    return "Buy " + " and ".join(filter(None, [", ".join(said[:-1]), said[-1]]))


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


def scripted_battle(step):
    """Whether an event stop is a wild battle (a Snorlax, a bird)."""
    return step["kind"] == "event" and bool(_catches(step))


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
    the damage rolls and the encounter table's own level odds. A long catch has a plan
    of its own for a dearer ball (`alt`: the hits and the ball are chosen together)."""
    return state.get("alt", {}).get(ball, state)["throws"][ball]


def _with_alts(state, species, levels, party, badges, again=None):
    """`state` (weaken.advise for Poké Balls) with, for a long catch, the plan that is
    cheapest with each dearer ball where that takes fewer of them (`alt`: {ball: plan}).
    At catch rate 3 a Poké Ball gains nothing below half HP and a Great or Ultra Ball
    does, so the dearer ball's plan may hit more. A plan that would not use the Pokémon
    this one fetches is not offered: the fetch is settled."""
    if state["throws"]["Poke"] < weaken.COMBO_FROM: return state
    alt, f = {}, state.get("fetch")
    for ball in BALLS:
        if ball == "Poke": continue
        got = weaken.advise(species, levels, party, ball, badges, again)
        named = (got["by"], got["statusBy"], (got["then"] or {}).get("by"))
        if got["throws"][ball] < state["throws"][ball] - 1e-9 and (not f or f["name"] in named) \
                and (f or not any(m.get("frail") and m["name"] in named for m in party)):
            alt[ball] = got
    return {**state, "alt": alt} if alt else state


def sure_of(name):
    """How often a catch's reserve is to be enough (BIRDS_SURE, SURE)."""
    return BIRDS_SURE if name in BIRDS else SURE


def _spread(plan):
    """How a plan's throws are spread over its battles (weaken.advise); all alike where the
    weakening is done again and again (Snorlax): the whole catch is close to geometric."""
    return plan.get("spread") or ((1.0, tuple(plan["throws"][b] for b in BALLS)),)


def missed(spread, thrown):
    """The chance a catch is still not made after `thrown` ({ball: how many}): over the ways
    its battles go (weaken.advise's `spread`), each of them geometric."""
    return sum(share * math.prod((1 - 1 / ts[BALLS.index(b)]) ** n for b, n in thrown.items()) for share, ts in spread)


def _enough(sure, chance):
    """The fewest throws x for which chance(x), of missing with all of them, is no more
    than 1 - sure."""
    lo, hi = 0, 1
    while chance(hi) > 1 - sure: lo, hi = hi, hi * 2
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if chance(mid) > 1 - sure: lo = mid
        else: hi = mid
    return hi


def stock(name, state, ball):
    """Throws of `ball` to have in the bag for a catch of `name` under its plan `state`: its
    average below LONG, else what catches it sure_of(name) of the time, and never fewer
    than the average."""
    plan = state.get("alt", {}).get(ball, state)
    n = plan["throws"][ball]
    if n < LONG: return n
    return max(n, _enough(sure_of(name), lambda x: missed(_spread(plan), {ball: x})))


def plan_cost(state):
    """What a catch costs under its plan, in yen: Poké Balls, and a turn for each throw
    and each turn that is none."""
    return cost(state["throws"]["Poke"], "Poke") + state["turns"] * TURN_YEN


def cost(n, ball):
    """What `n` throws of a ball cost a run, in yen: the balls, and a battle turn each."""
    return n * (price(ball) + TURN_YEN)


_HANDED, _PLANS, _READY = {}, {}, {}
KEPT_PLANS = 4               # plans cached: each holds its run, so the cache must stay small
def reset_caches():
    """Forget what was worked out under one run's solve (budget.settle calls this first).
    `_PLANS` holds whole runs, so it must not outlive them. `_handed` is the same for
    every run of a route (standin.handed_over places each line at the first stop that
    lists it, whoever the run keeps); it goes too, since a route object may be another's
    by its id. What a catch costs a given party
    (weaken._advise and below) is a pure function of its arguments and is kept: it is
    most of a plan's time, and the budget's rounds ask for the same catches again."""
    _HANDED.clear(); _PLANS.clear(); _READY.clear()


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


def planned(route, run):
    """(the `setting`, {"plan", "ultras"}) of a run whose plan has been asked for, to hand
    to `ready` in another process. The route's steps stay behind: they are its own."""
    _route, _run, made, plans = _setting_of(route, run)
    return {**made, "stops": None, "script": None}, plans


def ready(route, run, made, plans):
    """Take what `planned` gave for this route and run, and keep it until reset_caches:
    unlike the budget's, these are the finished runs, asked for again and again."""
    stops = [(st["stage"], i, s) for st in route["stages"] for i, s in enumerate(st["steps"])]
    _READY[(id(route), id(run))] = [route, run, {**made, "stops": stops}, plans]


def _setting_of(route, run):
    """`setting`, once per route and run (economy asks per budget round, on a fresh copy
    of the run each time: the last few are kept, with the ones handed in by `ready`)."""
    hit = _READY.get((id(route), id(run))) or _PLANS.get((id(route), id(run)))
    if hit is None or hit[0] is not route or hit[1] is not run:
        while len(_PLANS) >= KEPT_PLANS: del _PLANS[next(iter(_PLANS))]
        hit = _PLANS[(id(route), id(run))] = [route, run, setting(route, hand(route, run)), {}]
    return hit


def plan(route, run, cash):
    """plan_run, once per route and run. `run`: one run's solved sections, {stage:
    section}; `cash`: what it is paid and where (economy.cash), the run's own too."""
    hit = _setting_of(route, run)
    if "plan" not in hit[3]: hit[3]["plan"] = plan_run(hit[2], cash)
    return hit[3]["plan"]


def held_for(route, run, cash):
    """[(stage, step, yen)]: the money the run's Poké Balls and healing items take, at each
    shop pass that buys them. They come first: every planned catch, and what the fights
    may take out of the bag, is funded before any TM or stone, so economy.earned takes
    these out and the solve plans its TMs around them
    (budget.py, economy.place_purchases). It is the plan's own buys, no estimate."""
    out = {}
    got = plan(route, run, cash)
    for x in got["buys"] + got["heals"]:
        out[(x["stage"], x["step"])] = out.get((x["stage"], x["step"]), 0) + x["yen"]
    return [(st, i, yen) for (st, i), yen in sorted(out.items())]


def _badges(stage):
    """(Attack, Sp. Atk): the badge boosts the player holds in a stage (optimize.badges_for)."""
    import optimize as O
    has = O.badges_for(stage)
    return has["atk"], has["spatk"]


# effects that do a set amount whatever the stats and the roll (Dragon Rage's 40, Sonic
# Boom's 20, Night Shade's and Seismic Toss's level): the hits a long catch can count on
# and False Swipe, which cannot faint anything (Cmd_adjustnormaldamage)
SET_DAMAGE = frozenset({"DRAGON_RAGE", "SONICBOOM", "LEVEL_DAMAGE", "FALSE_SWIPE"})


def _fetches(stops, thrown, hand, names):
    """One state per catch, [[(species, state)] per stop]: weaken.advise from the party
    in hand and, where it pays, from one more fetched from the PC (inhand.Hand.fetch).
    A fetch pays when it makes the catch cheaper (plan_cost: balls and turns, the status
    user's chance of fainting priced in) by more than the PC visit (FETCH_TURNS).

    A Pokémon the run keeps comes as it is, for nothing. The catcher is one more: of
    everything else the route has handed over, as caught, as its Pokédex evolutions left
    it, or raised to the level it learns a sleep or paralysis move at, the one that saves
    the run the most over all its catches, with the time of its grind (`grind`, at
    YEN_PER_SECOND) taken off once. One that the run raised anyway wins a tie. A second
    is taken where it saves SECOND_CATCHER_YEN over the first. A stretch between two PCs
    fetches one Pokémon: the one that saves its catches the most together."""
    base, options = {}, {}
    worth = FETCH_TURNS * TURN_YEN
    for k, (stage, i, s) in enumerate(stops):
        for j, (name, _) in enumerate(thrown[k]):
            levels = weaken.wild_levels(s, name)
            along, has = hand.along(stage, i), _badges(stage)
            again = weaken.find_again(s, name)
            st = base[(k, j)] = _with_alts({**weaken.advise(names[name], levels, along, "Poke", has, again),
                                            "level": [levels[0][0], levels[-1][0]]}, names[name], levels, along, has, again)
            was = plan_cost(st)
            if was <= worth: continue
            for m, kept, how in hand.fetch(stage, i):
                if not kept and not any(E.MOVES[mv]["effect"] in weaken.STATUS or E.MOVES[mv]["effect"] in SET_DAMAGE
                                        for mv in m["moves"]): continue
                got = weaken.advise(names[name], levels, along + [{**m, "frail": True}], "Poke", has, again)
                if m["name"] not in (got["by"], got["statusBy"]): continue
                saves = was - plan_cost(got)
                if saves > worth:
                    grind = m.get("grind")
                    options.setdefault((k, j), []).append((saves, (m["name"], m["level"]), kept, _with_alts({
                        **got, "level": st["level"],
                        "fetch": {"name": m["name"], "level": m["level"], "top": m.get("top", m["level"]),
                                  "kept": kept, "role": bool(kept or m.get("role")),
                                  "grind": list(grind) if grind else None,
                                  "was": grind[0] if grind else m["level"],
                                  # raised by the player since it was caught, with more moves
                                  # learnt than it holds: the page says which to keep
                                  "keep": bool(m.get("keep")), "caughtAs": m.get("caughtAs"),
                                  # the move a raised one is raised for
                                  "learns": m.get("learns"), **how}},
                        names[name], levels, along + [{**m, "frail": True}], has, again)))
    # the catcher: over the kept ones' best, what each other candidate adds run-wide, less its grind
    bill, role = {}, {}
    def pick(over, least):
        """The candidate that adds the most over the kept ones and `over` (catchers
        already taken), if that is more than `least`."""
        adds = {}
        for opts in options.values():
            best = max((sv for sv, key, kept, _ in opts if kept or key in over), default=0)
            for sv, key, kept, got in opts:
                if kept or key in over: continue
                grind = got["fetch"]["grind"]
                bill[key], role[key] = (grind[2] * YEN_PER_SECOND if grind else 0), got["fetch"]["role"]
                if sv > best: adds[key] = adds.get(key, 0) + sv - best
        one = max(sorted(adds), key=lambda c: (adds[c] - bill[c], role[c]), default=None)
        return one if one and adds[one] - bill[one] > least else None
    helper = pick((), 0)
    helpers = {helper, pick((helper,), SECOND_CATCHER_YEN)} - {None} if helper else set()
    # A stretch brings the one that saves its catches the most together (the first
    # catch's own best may do little for the bird at the end of the cave).
    saved = {}                             # (stage, PC step) -> {name: what it saves the stretch}
    for (k, j), opts in options.items():
        mine = {}
        for sv, key, kept, got in opts:
            if kept or key in helpers: mine[key[0]] = max(mine.get(key[0], 0), sv)
        if not mine: continue
        at = saved.setdefault((stops[k][0], opts[0][3]["fetch"]["step"]), {})
        for n, sv in mine.items(): at[n] = at.get(n, 0) + sv
    fetched = {at: max(sorted(by), key=by.get) for at, by in saved.items()}
    out = []
    for k, (stage, i, s) in enumerate(stops):
        row = []
        for j, (name, _) in enumerate(thrown[k]):
            st = base[(k, j)]
            for sv, key, kept, got in sorted(options.get((k, j), []), key=lambda o: (-o[0], o[1])):
                if (kept or key in helpers) and fetched[stage, got["fetch"]["step"]] == key[0]:
                    st = got; break
            row.append((name, st))
        out.append(row)
    def without(k, j, st, gone):
        """The plan `st` of a catch, made again for a party that left `gone` in the PC
        for its catcher; None where the catch is no cheaper than without the catcher."""
        (stage, i, s), (name, _), f = stops[k], thrown[k][j], st["fetch"]
        m = next(m for m, *_ in hand.fetch(stage, i) if (m["name"], m["level"]) == (f["name"], f["level"]))
        levels = weaken.wild_levels(s, name)
        args = ([x for x in hand.along(stage, i) if x["name"] != gone] + [{**m, "frail": True}],)
        has, again = _badges(stage), weaken.find_again(s, name)
        got = weaken.advise(names[name], levels, *args, "Poke", has, again)
        if f["name"] not in (got["by"], got["statusBy"]) or plan_cost(base[(k, j)]) - plan_cost(got) <= worth: return None
        return _with_alts({**got, "level": st["level"], "fetch": f}, names[name], levels, *args, has, again)
    return _seats(stops, out, base, hand, without)


# The birds a core six gives up a seat for: one battle each (`setwildbattle` in the
# scripts.inc of SeafoamIslands_B4F, PowerPlant and MtEmber_Summit), catch rate 3.
# Knocked out, one is gone for good (B_OUTCOME_WON sets FLAG_FOUGHT_<bird>). Run from, it is
# not: EventScript_MonFlewAway only takes it off the map, and with that flag unset the map's
# ON_TRANSITION shows it again the next time it is entered. Nor if the whole party faints:
# CB2_EndScriptedWildBattle (src/battle_setup.c) goes to the white out, not back to the script.
# A Snorlax hides itself before its battle starts, so it is gone however that ends.
BIRDS = ("Articuno", "Zapdos", "Moltres")

# From this chance of fainting, or this many balls thrown with one member in front, the
# player's party is not fit for the next trainer without a heal, and the line says so.
HURT, HURT_THROWS = 0.25, 20


def heal_after(route, catch, team):
    """What the party needs after a catch that costs it (`team`: the names the section
    fights with): None, or {who: the member likely
    down or worn out, before: the next trainer's stop, town, steps}. `town` is the
    Pokémon Center the walk passes before that trainer (steps 0), else the last town with
    one, `steps` tiles there and back (pc_walk.walk_back). The section's fights are
    solved with the party as its last heal left it, so a fighter this catch costs has to
    be healed first. No trainer left in the section: the next one opens with its heal."""
    import sections
    stage = catch["stage"]
    steps = next(st["steps"] for st in route["stages"] if st["stage"] == stage)
    then = catch.get("then") or {}
    who = next((n for n, p in ((catch["by"], catch["byFaint"]), (then.get("by"), catch["byFaint"]),
                               (catch["statusBy"], catch["faint"])) if n in team and p >= HURT), None) \
        or (catch["wall"] if catch["throws"] >= HURT_THROWS and catch["wall"] in team
            and catch["wallStands"] >= 0 else None)          # (-1: nothing the wild one has can hurt it)
    if not who: return None
    i = catch["step"]
    at = next((j for j in range(i + 1, len(steps)) if steps[j]["kind"] == "trainer"), None)
    if at is None: return None
    out = {"who": who, "before": steps[at]["what"]}
    passed = next((pc for j in range(i + 1, at + 1) if (pc := sections.pc_on_walk(steps[j]))), None)
    if passed: return {**out, "town": passed[0], "steps": 0}
    walked = [(st["stage"], j, s) for st in route["stages"] for j, s in enumerate(st["steps"])]
    before = [s for st, j, s in walked if (st, j) <= (stage, i)]
    back = pc_walk.walk_back(before, sections.pc_on_walk, any(s.get("fly") for s in before))
    return {**out, "town": back[1], "steps": back[0]} if back else None


def used_by(catch, name):
    """The moves (names) a catch plan has `name` use: its status move, its hits."""
    then = catch.get("then") or {}
    return [mv for who, mv in ((catch["statusBy"], catch["statusMove"]), (catch["by"], catch["move"]),
                               (then.get("by"), then.get("move"))) if who == name and mv]


def _rewall(plan, gone):
    """The catch plan with the best wall (weaken.advise's `walls`) that is not in `gone`,
    its other balls' plans (`alt`) too."""
    out = dict(plan)
    if plan.get("wall") in gone:
        name, stands = next((w for w in plan["walls"] if w[0] not in gone), (None, 0))
        out.update(wall=name, wallStands=stands)
    if plan.get("alt"): out["alt"] = {b: _rewall(p, gone) for b, p in plan["alt"].items()}
    return out


def _seats(stops, states, base, hand, without=None):
    """Who stays in the PC for each fetched Pokémon, now that every catch line is known:
    one of the section's team that nothing between the two PCs needs (inhand.Hand.needed)
    and no catch line there names; else nobody is named, where the stretch needs at most
    five lines with those the catch lines name counted in. A fetch with no such seat is
    undone: that catch goes back to what the party in hand can do. For a legendary bird a
    core six leaves one of its own behind past trainers too (inhand.Hand.bench)."""
    benched = []
    def named(stage, lo, hi, but=None):
        return {n for (stg, i, _), row in zip(stops, states) if stg == stage and lo <= i < hi
                for _, st in row if st is not but for plan in (st, *st.get("alt", {}).values())
                for n in (plan["by"], plan["statusBy"], (plan["then"] or {}).get("by")) if n}
    for k, ((stage, i, _), row) in enumerate(zip(stops, states)):
        for j, (name, st) in enumerate(row):
            f = st.get("fetch")
            if not f: continue
            others = named(stage, f["step"], f["until"]) - {f["name"]}
            leave = hand.seat(stage, f["step"], f["until"], others)
            if leave is False and name in BIRDS:
                b = hand.bench(stage, f["step"], f["until"], others, benched)
                if not b:
                    # the one free to sit out may be the one this plan hits with: another does it
                    b = hand.bench(stage, f["step"], f["until"], named(stage, f["step"], f["until"], st) - {f["name"]}, benched)
                    st = b and without and without(k, j, st, b["name"])
                if b and st:
                    benched.append(b)
                    row[j] = (name, {**st, "fetch": {**st["fetch"], "leave": b["name"], "bench": b}})
                    continue
                st = row[j][1]
            # (`noSeat`: the page says why a long catch is made without its catcher)
            # (`withSeat`: what the catch would have taken with it, for the report)
            if leave is False:
                row[j] = (name, {**base[(k, j)], "noSeat": f["name"],
                                 "withSeat": {x: st[x] for x in ("throws", "turns", "steps", "statusBy", "statusMove")}})
            else: row[j] = (name, {**st, "fetch": {**f, "leave": leave}})
    # nobody left in the PC stands in front: the next best wall of the stretch does
    away = [(stage, f["step"], f["until"], f["leave"]) for (stage, _, _), row in zip(stops, states)
            for _, st in row for f in [st.get("fetch")] if f and f["leave"]]
    for (stage, i, _), row in zip(stops, states):
        gone = {n for stg, lo, hi, n in away if stg == stage and lo <= i < hi}
        if gone: row[:] = [(name, _rewall(st, gone)) for name, st in row]
    # the catcher is raised once: the first catch line that fetches it says so
    done = set()
    for row in states:
        for j, (name, st) in enumerate(row):
            f = st.get("fetch")
            if not f or not f["grind"]: continue
            if f["name"] in done: row[j] = (name, {**st, "fetch": {**f, "grind": None}})
            done.add(f["name"])
    return states


def setting(route, hand):
    """What one run's ball plan is made over, before any money: {stops: [(stage, step,
    the step)], thrown: [[(species, caught for a trade)] per stop], states: [[(species,
    its catch plan, weaken.advise)] per stop], passes: [{mart: the balls it sells then}
    per stop], found: [the ball picked up at the stop or None], reach: [the balls a
    catch there could be], once: {(stop, catch)}: the one-chance catches, feeds: {(stop,
    catch)}: the ones whose Pokémon a later catch line takes out of the PC}."""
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
    # what the same shops, and the ones without balls, sell for the bag (healing.py): Two
    # Island's stalls go from their first list to their second when Lostelle is home, and
    # the later ones wait for the League (VAR_MAP_SCENE_TWO_ISLAND, TwoIsland scripts.inc)
    def open_shelves(k):
        s, here = stops[k][2], _passes(stops[k][2])
        return {m: healing.shelf(m, (STOCK_UNTIL[m][0] in done) + 0 if m in STOCK_UNTIL else None)
                for m, town in drugstores().items() if {m, town} & here and (m not in SHOP_AFTER or m in opened)}
    passes, shelves = [], []
    for k in range(len(stops)):
        shelves.append(open_shelves(k)); passes.append(open_marts(k))
    found = [FOUND[s["what"]] if s["kind"] in ("item", "hidden") and s["what"] in FOUND else None
             for _, _, s in stops]
    # the balls a catch could be: sold by an open shop passed by then, or picked up
    reach, seen = [], set()
    for k in range(len(stops)):
        seen |= {b for sold in passes[k].values() for b in sold} | ({found[k]} if found[k] else set())
        reach.append([b for b in BALLS if b in seen])
    # One chance: a scripted battle (`setwildbattle`). There is one of each: a Snorlax is
    # gone after its battle however it ends, a bird if it is knocked out (BIRDS), and there
    # is no shop near one to go on from after running. So its balls are kept in the bag for
    # it, enough to catch it `sure_of` of the time (`stock`).
    once = {(k, j) for k, (stage, _, s) in enumerate(stops) for j, (n, trade) in enumerate(thrown[k])
            if s["kind"] == "event" and not trade and stage in hand.run}
    # A plan that fetches a catcher counts on having caught it: the catch that hands it
    # over is paid for like one that cannot be had again.
    feeds = set()
    for (stage, i, _), row in zip(stops, states):
        for _, st in row:
            f = st.get("fetch")
            if not f or f["kept"]: continue
            name = f.get("caughtAs") or f["name"]
            at = [(k, j) for k, (stg, x, _s) in enumerate(stops) for j, (n, trade) in enumerate(thrown[k])
                  if n == name and not trade and (stg, x) < (stage, i)]
            # (of a line the run raises the first one is raised: the second is the catcher, Hand.fetch)
            feeds |= set(at[hand.is_raised(name):][:1])
    return {"stops": stops, "thrown": thrown, "states": states, "passes": passes, "found": found, "reach": reach,
            "once": once, "feeds": feeds, "shelves": shelves, "script": healing.script(route, hand.run, hand, states),
            "kit": ((hand.run.get(TAC.LEAGUE_STAGE) or {}).get("leagueKit") or {}).get("items") or {},
            "leagueAt": next(((stage, i) for stage, i, s in stops if stage == TAC.LEAGUE_STAGE and s["kind"] == "trainer"),
                             (10 ** 6, 0))}


def plan_run(setting, cash):
    """One run's shopping (`_plan_run`): its balls and its healing items out of one purse.
    healing.plan reckons what the bag is to hold without the money; where the money did not
    reach one of its buys the plan is made again with only what it bought there, since the
    next shop then finds less in the bag."""
    caps, best = {}, None
    # (each round settles the first cut that was still wrong: what a shop sells is paid with
    # what the shops before it left)
    for _ in range(12):
        wants = healing.plan(setting, caps)
        best = {**_plan_run(setting, cash, wants), "wants": wants}
        cut = {(x["stop"], x["mart"], x["item"]): x["count"] for x in best["healCut"] if not x.get("league")}
        if cut == caps: break
        caps = cut
    return best


def _plan_run(setting, cash, wants=(), mix=None):
    """{"buys": [...], "catches": [...], "short": [...], "broke": [...], "heals": [...],
    "healCut": [...]} for one run of
    one version's route, over its `setting`. `cash`: [(stage, step, yen)] the run is
    paid. The balls come first, and the TMs and stones are planned on what is left
    (held_for): a buy for a catch that can't be had again, or whose Pokémon a later
    catch's plan takes out of the PC or a trade asks for, may take all the money in hand; any other leaves
    the price of the healing items bought at that stop (`wants`: healing.plan), which come
    next. heals: those buys, as `wants` has them; healCut: the same rows where the money did
    not reach them all, with `count` what it did and `missing` the rest.
    buys: {stage, step, mart, ball, count, yen(, sure: the one-chance catch whose reserve
    it holds, `stock`)}, made on the walk to that step; broke:
    {stage, step, mart, ball, missing, pocket: the yen left in the purse after the balls,
    which the stop's healing items take}, the balls
    a pass wanted and the money in hand did not reach (it may have bought none);
    catches: {stage, step, species, ball: the one thrown, want: the one the plan chose
    (the bag may hold none of it and go on to a better one a pickup put there), throws,
    used: {ball: throws taken from the bag, its own first and then a better one}(, spare:
    {ball: found ones nobody throws, for this catch first, _name_spares}), left:
    of that ball in the bag after,
    missing: throws the bag could not cover, reach: the balls it could have been (sold
    by a shop passed, or picked up), level: [lowest, highest] the wild one is found
    at, by, move, hits, hp, bands, dist, statusBy, statusMove, status: the weakening
    (weaken.advise)(, fetch: {name, level, top, kept, step, town, leave}: the Pokémon
    to take out of the PC for it, inhand.Hand.fetch)(, noSeat: the catcher it would
    have fetched, had the stretch a seat for it)(, trade: 1 on the one more caught
    for an in-game trade)(, once: 1 on a one-chance catch, 2 where it is there again
    after running from it: BIRDS)}; short:
    {stage, step, species, ball, want, missing(, must: 1 on a one-chance catch or one
    that hands over a catcher or what a trade asks for)}, catches the bag can't cover.
    mix (with_ultras): the catch thrown at with Ultra Balls first and Poké Balls after:
    {"key": (stop, catch), "state": its plan, "pass": the stop whose walk passes the shop,
    "mart", "count": Ultra Balls bought there, "ultras": those and the found ones,
    "ultra": expected throws of those, "left": what is still to catch after them (`mixed`),
    "backup": Poké Balls to have for it}. It has those Poké Balls to throw, or what the bag
    holds past the later catches' until the next shop with Poké Balls, and a battle that
    outlasts them is run from (`outlast`). Its row says
    `mix`: {"ultras", "backup", "each": {ball: throws of that ball alone}}."""
    stops, thrown, states, passes, found, reach = (setting[k] for k in ("stops", "thrown", "states", "passes", "found", "reach"))
    # what is in hand before a step (celadon.in_hand's rule)
    purse = [sum(yen for st, x, yen in cash if (st, x) < (stage, i)) for stage, i, _ in stops]
    odds = {(k, j, b): throws(n, b, st) for k in range(len(stops))
            for j, (n, st) in enumerate(states[k]) for b in BALLS}
    # what a one-chance catch wants in the bag beyond its average (stock): a catch that
    # can be tried again is bought for at its average
    extra = {(k, j, b): stock(*states[k][j], b) - n if (k, j) in setting["once"] else 0.0 for (k, j, b), n in odds.items()}
    if mix:
        (mk, mj), poke = mix["key"], (*mix["key"], "Poke")
        states = [[(n, mix["state"]) if (k, j) == mix["key"] else (n, st) for j, (n, st) in enumerate(row)]
                  for k, row in enumerate(states)]
        odds[poke] = outlast(mix["left"], mix["backup"]); extra[poke] = mix["backup"] - odds[poke]
    # where a ball's need stops being counted: the next pass, in a later section, that sells it
    sells = {b: [k for k in range(len(stops)) if any(b in sold for sold in passes[k].values())] for b in BALLS}

    here = {}
    for w in wants: here.setdefault(w["stop"], []).append(w)

    def walk(chosen):
        """The bag along the route with one ball per catch -> (the plan, what it costs:
        the buys, a turn a throw, and SHORT_YEN for each throw the bag can't cover)."""
        def need(ball, k0):
            end = next((k for k in sells[ball] if stops[k][0] > stops[k0][0]), len(stops))
            mine = [(k, j, ball) for k in range(k0, end) for j in range(len(states[k]))
                    if chosen.get((k, j), "Poke") == ball]
            # the reserve is one: what the longest catch ahead wants over its average
            long = max(mine, key=lambda x: extra[x], default=None)
            # what the bag keeps back for a catch past that pass is not there to throw before
            # it, unless it is only bought at a later one (`bought_by`)
            past = sum(odds[(k, j, ball)] for k, j in kept_back - setting["once"]
                       if k >= end and bought_by[k, j] < end and chosen.get((k, j), "Poke") == ball)
            # What must be had: the one-chance catches with their reserve, the ones whose
            # Pokémon another catch's plan uses, and the ones an in-game trade asks for
            must = sum(odds[x] for x in mine if x[:2] in must_have) \
                + sum(odds[(k, j, ball)] for k, j in (kept_back - setting["once"]) & must_have
                      if k >= end and bought_by[k, j] < end and chosen.get((k, j), "Poke") == ball) \
                + (extra[long] if long else 0)
            sure = states[long[0]][long[1]][0] if long and extra[long] > 0 else ULTRAS_FOR if mix and mix["backup"] and poke in mine else None
            return sum(odds[x] for x in mine) + past + (extra[long] if long else 0), sure, must
        bag = {b: 0.0 for b in (*BALLS, "Master")}
        buys, catches, short, broke, spent, thrown_n, lacking = [], [], [], [], 0, 0.0, 0.0
        heals, heal_cut, healed = [], [], 0
        for k, (stage, i, s) in enumerate(stops):
            if s["what"] == OAK_STOP: bag["Poke"] += OAK_BALLS
            # the President's Master Ball stays in the bag: it is Mewtwo's (RESERVED)
            if s["what"] == MASTER_STOP: bag["Master"] += 1
            if found[k]: bag[found[k]] += 1
            pocket = sum(w["yen"] for w in here.get(k, ()))
            for mart, sold in passes[k].items():
                for ball in sorted(sold):
                    wanted, sure, must = need(ball, k)
                    want = math.ceil(wanted - bag[ball] - 1e-9)
                    money = max(0, purse[k] - spent - healed)
                    # everything for what must be had, and the rest down to the healing items'
                    n = min(want, max(min(math.ceil(must - bag[ball] - 1e-9), money // price(ball)),
                                      max(0, money - pocket) // price(ball)))
                    if n > 0:
                        bag[ball] += n; spent += n * price(ball)
                        buys.append({"stage": stage, "step": i, "mart": mart, "ball": ball,
                                     "count": n, "yen": n * price(ball), **({"sure": sure} if sure else {}),
                                     **({"backup": 1} if mix and sure == ULTRAS_FOR else {})})
                    if want > n:
                        broke.append({"stage": stage, "step": i, "mart": mart, "ball": ball, "missing": want - n,
                                      "pocket": purse[k] - spent - healed})
            for w in here.get(k, ()):
                n = min(w["count"], max(0, purse[k] - spent - healed) // healing.price(w["item"]))
                healed += n * healing.price(w["item"])
                if n: heals.append({**w, "count": n, "yen": n * healing.price(w["item"])})
                if n < w["count"]: heal_cut.append({**w, "count": n, "missing": w["count"] - n})
            if mix and k == mix["pass"] and mix["count"]:
                bag["Ultra"] += mix["count"]; spent += mix["count"] * price("Ultra")
                buys.append({"stage": stage, "step": i, "mart": mix["mart"], "ball": "Ultra", "count": mix["count"],
                             "yen": mix["count"] * price("Ultra"), "ultras": ULTRAS_FOR})
            for j, ((name, st), (_, trade)) in enumerate(zip(states[k], thrown[k])):
                ball = chosen.get((k, j), "Poke")
                # what the bag keeps back for the trades' catches still ahead (`kept_back`)
                owed = {}
                for k2, j2 in kept_back:
                    # a one-chance catch's balls are in the bag from the pass that buys them
                    if (k2, j2) > (k, j) and bought_by[k2, j2] <= k:
                        b2 = chosen.get((k2, j2), "Poke"); owed[b2] = owed.get(b2, 0.0) + odds[(k2, j2, b2)]
                # and every Ultra Ball for the catch that has them
                if mix and (k, j) < mix["key"]: owed["Ultra"] = bag["Ultra"]
                have = lambda b: bag[b] - owed.get(b, 0.0)
                # a ball the bag holds: the plan's, else a better one a pickup put there
                held = ball if have(ball) > 1e-9 else next((b for b in BETTER[ball] if have(b) > 1e-9), ball)
                total = t = odds[(k, j, held)]
                mixed = mix and (k, j) == mix["key"]
                if mixed:
                    held = "Poke"; end = next((x for x in sells[held] if x > k), len(stops))
                    later = sum(odds[(x, y, held)] for x in range(k, end) for y in range(len(states[x]))
                                if (x, y) > (k, j) and chosen.get((x, y), "Poke") == held)
                    total = t = outlast(mix["left"], max(mix["backup"], have(held) - later))
                used = {}
                for b in BETTER[held] if not mixed else (held,):
                    use = min(t, max(0.0, have(b))); bag[b] -= use; t -= use
                    if use > 0: used[b] = use
                    if t <= 1e-9: break
                # (`must`: a catch the healing items' money is not kept from)
                if t > 1e-9: short.append({"stage": stage, "step": i, "species": name, "ball": held,
                                           "want": ball, "missing": round(t, 2),
                                           **({"must": 1} if (k, j) in must_have else {})})
                # in Poké Ball throws, so that a dearer ball is not chosen for missing fewer
                if t > 0: lacking += t * odds[(k, j, "Poke")] / total
                thrown_n += total
                if mixed:
                    held = ball = "Ultra"; used = {"Ultra": mix["ultra"], **used}
                    total += mix["ultra"]; bag["Ultra"] -= mix["ultra"]
                # the plan is the one made for the ball that is thrown (`alt`)
                mine = {**st, **{x: v for x, v in st.get("alt", {}).get(held, {}).items() if x != "throws"}}
                mine.pop("alt", None)
                # and its turns and its status user's risk are the thrown ball's
                mine["turns"], mine["faint"] = mine["turnsBy"][held], mine["faintBy"][held]
                if mine["byFaintBy"]: mine["byFaint"] = mine["byFaintBy"][held]
                del mine["turnsBy"], mine["faintBy"], mine["byFaintBy"]
                mine.pop("spread", None)
                catches.append({**mine, "odds": {b: throws(name, b, st) for b in BALLS}, "stage": stage, "step": i, "species": name,
                                "ball": held, "want": ball, "throws": total, "used": used, "left": bag[held], "reach": reach[k],
                                "missing": t if t > 1e-9 else 0,
                                **({"mix": {"ultras": mix["ultras"], "backup": mix["backup"], "left": bag["Poke"],
                                            "each": {b: st["throws"][b] for b in ("Ultra", "Poke")}}} if mixed else {}),
                                **({"trade": 1} if trade else {}),
                                **({"feeds": 1} if (k, j) in setting["feeds"] else {}),
                                **({"once": 2 if name in BIRDS else 1} if (k, j) in setting["once"] else {})})
        return ({"buys": buys, "catches": catches, "short": short, "broke": broke, "heals": heals, "healCut": heal_cut},
                spent + TURN_YEN * thrown_n + SHORT_YEN * lacking)

    # A one-chance catch and a catch for an in-game trade come before the Pokédex's. The balls
    # a one-chance catch throws are kept back from every catch before it; so are a trade's, and
    # one that hands over a catcher, where the bag would run short at it, and the walk is
    # planned again (its Pokémon is needed; a Pokédex catch can wait). They are kept from
    # the last shop before it that sells Poké Balls, like a one-chance catch's, so that the
    # first catches of the game are not left without for one three towns on.
    must_have = setting["once"] | setting["feeds"] | {(k, j) for k, xs in enumerate(setting["thrown"]) for j, (_, trade) in enumerate(xs) if trade}
    kept_back = set(setting["once"])
    def last_shop(k): return next((x for x in range(k, -1, -1) if any("Poke" in sold for sold in passes[x].values())), 0)
    bought_by = {(k, j): last_shop(k) for k, j in setting["once"]}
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
                    if mix and ((k, j) == mix["key"] or b == "Ultra" and (k, j) < mix["key"]): continue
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
                if not last or last[2]: continue
                if chosen.get(key, "Poke") != last[3]: fix = (key, last[3]); break
                # it is planned with the shop's ball and still short: a catch before it,
                # planned with another ball the bag did not hold, threw the ones bought
                # for this one. That catch takes the shop's ball in the plan too.
                took = next((k2 for k2, c2 in zip(order, best["catches"])
                             if last[:2] <= (c2["stage"], c2["step"]) and k2 < key
                             and c2["used"].get(last[3]) and chosen.get(k2, "Poke") != last[3]), None)
                if took: fix = (took, last[3]); break
            if not fix: break
            chosen[fix[0]] = fix[1]
            best, total = walk(chosen)
        late = {key for key, c in zip(order, best["catches"]) if (c.get("trade") or c.get("feeds")) and c["missing"]} - kept_back
        if not late: break
        for key in late: bought_by[key] = last_shop(key[0])
        kept_back |= late
    _name_spares(best, [(stops[k][0], stops[k][1], found[k]) for k in range(len(stops))
                        if found[k] and found[k] != "Poke" and not (mix and found[k] == "Ultra")])
    return best


def mixed(state, count):
    """A catch of ULTRAS_FOR under its plan `state`, thrown at with `count` Ultra Balls and
    then Poké Balls -> (expected Ultra throws, [(share of the battles still on after them,
    the Poké Balls such a one takes)], Poké Balls to have so that the two together catch it
    sure_of of the time: none where the Ultra Balls do that alone). All are reckoned over the
    ways its battles go (`spread`): the ones the Ultra Balls miss are mostly the ones that
    ended badly, and the hardest for Poké Balls."""
    spread, u, k = _spread(state), BALLS.index("Ultra"), BALLS.index("Poke")
    left = [(share * (1 - 1 / ts[u]) ** count, ts) for share, ts in spread]
    first = sum((share - gone) * ts[u] for (share, ts), (gone, _) in zip(spread, left))
    sure = sure_of(ULTRAS_FOR)
    need = _enough(sure, lambda x: missed(spread, {"Ultra": count, "Poke": x})) if missed(spread, {"Ultra": count}) > 1 - sure else 0
    return first, [(gone, ts[k]) for gone, ts in left], need


def outlast(left, balls):
    """Expected throws of `balls` Poké Balls at what `left` (`mixed`) says is still to catch:
    each battle ends at its catch or when the balls are gone, so a kind that takes `n` a
    catch throws the geometric sum n * (1 - (1 - 1/n)^balls), not the lesser of n and them."""
    return sum(share * n * (1 - (1 - 1 / n) ** balls) for share, n in left)


def with_ultras(route, run, cash, spends):
    """The run's plan as it is played: `plan` with Ultra Balls first for ULTRAS_FOR, bought
    with what is left over at the last shop before it that sells them. `spends`: [(stage,
    step, yen)] of every TM and stone the run buys (economy.bills), which were placed with
    `plan`'s own buys taken out (held_for). So the purse is walked with everything the run
    buys from that shop on, the healing items too, and never comes to less than nothing.
    Nothing here goes back into held_for: the TMs come first, and the solve never sees these balls."""
    hit = _setting_of(route, run)
    if "ultras" in hit[3]: return hit[3]["ultras"]
    base = hit[3]["ultras"] = plan(route, run, cash)
    s = hit[2]
    key = next(((k, j) for k, row in enumerate(s["states"]) for j, (n, _) in enumerate(row) if n == ULTRAS_FOR and (k, j) in s["once"]), None)
    shop = key and next(((k, m) for k in range(key[0], -1, -1) for m, sold in s["passes"][k].items() if "Ultra" in sold), None)
    if not shop: return base
    at = lambda k: s["stops"][k][:2]
    found = sum(1 for k in range(key[0]) if s["found"][k] == "Ultra")
    def purse(buys):
        """{point: money left once everything bought there is paid} from the shop on."""
        out = [*spends, *((b["stage"], b["step"], b["yen"]) for b in buys)]
        points = {(st, i) for st, i, _ in out} | {at(shop[0])}
        return {p: sum(y for st, i, y in cash if (st, i) < p) - sum(y for st, i, y in out if (st, i) <= p)
                for p in points if p >= at(shop[0])}
    lack = sum(c["missing"] for c in base["catches"])
    # the next shop with Poké Balls, bought at or not: the bag's own can all go before it
    resupply = next((at(k) for k in range(key[0] + 1, len(s["stops"])) if any("Poke" in sold for sold in s["passes"][k].values())), (math.inf, 0))
    first = s["states"][key[0]][key[1]][1]
    def tried(state, count):
        """(the plan with `count` Ultra Balls bought, does the money reach, are the Poké Balls
        behind them ones the bag has anyway, left over from the birds before)."""
        ultra, left, backup = mixed(state, count + found)
        got = _plan_run(s, cash, base["wants"], {"key": key, "state": state, "pass": shop[0], "mart": shop[1], "count": count,
                                 "ultras": count + found, "ultra": ultra, "left": left, "backup": backup})
        low, c = purse(got["buys"] + got["heals"]), next(c for c in got["catches"] if c.get("mix"))
        # (the bag has the whole backup, not only what it is expected to throw of it)
        # and what the catches after it throw before the next shop is not there for it
        later = sum(x["used"].get("Poke", 0.0) for x in got["catches"] if at(key[0]) < (x["stage"], x["step"]) < resupply)
        ok = sum(c["missing"] for c in got["catches"]) <= lack + 1e-6 \
            and c["mix"]["left"] + c["used"].get("Poke", 0.0) - later >= backup - 1e-6 \
            and all(y >= 0 for y in low.values()) \
            and got["heals"] == base["heals"]      # a buy cut for want of money leaves the purse at nothing, not below
        return got, ok, not any(b.get("backup") for b in got["buys"])
    def least(yes, lo, hi):
        """The smallest count from lo to hi that `yes` holds for (it does for hi)."""
        while lo < hi:
            mid = (lo + hi) // 2
            if yes(mid): hi = mid
            else: lo = mid + 1
        return lo
    best = None
    # the weakening is chosen for the mix: a Poké Ball gains nothing below half HP and an Ultra Ball does
    for state in (first, *({**first, **alt} for alt in first.get("alt", {}).values())):
        state = {x: v for x, v in state.items() if x != "alt"}
        if not tried(state, 0)[1]: continue
        # Up to where they and the Poké Balls the bag has left catch it sure_of of the time
        # with no more bought (at the most, the Ultra Balls alone), or as far as the money goes.
        top = least(lambda n: tried(state, n)[2], 0, max(0, math.ceil(stock(ULTRAS_FOR, state, "Ultra")) - found))
        if not tried(state, top)[1]: top = least(lambda n: not tried(state, n)[1], 1, top) - 1
        got = tried(state, top)[0]
        c = next(c for c in got["catches"] if c.get("mix"))
        took = c["throws"] + c["turns"]
        if best is None or took < best[0] - 1e-9: best = (took, got)
    if best: hit[3]["ultras"] = best[1]
    return hit[3]["ultras"]


def _name_spares(plan, pickups):
    """The better balls the route picked up that no catch throws, named on the one-chance
    catch they shorten the most (`spare`: {ball: how many}): free, so the line says to
    throw them first. The count of throws, and the buys, stay without them."""
    for ball in BALLS[1:]:
        had = lambda at: sum(1 for st, i, b in pickups if b == ball and (st, i) < at) \
            + sum(b["count"] for b in plan["buys"] if b["ball"] == ball and (b["stage"], b["step"]) <= at)
        gone, idle = 0.0, []
        for c in plan["catches"]:
            gone += c["used"].get(ball, 0.0)
            idle.append(had((c["stage"], c["step"])) - gone)
        # what is in the bag at a catch and never thrown after it either
        free = [math.floor(min(idle[n:]) + 1e-6) for n in range(len(idle))]
        ahead = [(c["odds"]["Poke"] / c["odds"][ball], -n) for n, c in enumerate(plan["catches"])
                 if c.get("once") and free[n] > 0 and c["ball"] == "Poke"]
        # each goes to one catch: the best of those it is there for, then the rest of
        # them (found later) to the best after that
        given = 0
        for _r, n in sorted(ahead, reverse=True):
            if free[-n] > given:
                plan["catches"][-n].setdefault("spare", {})[ball] = free[-n] - given
                given = free[-n]



if __name__ == "__main__":
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    route = json.load(open(os.path.join(here, "route.json")))
    import economy
    graph = json.load(open(os.path.join(here, "encounters.json")))
    for mode, by in json.load(open(os.path.join(here, "sections.json")))["sections"].items():
        for starter, run in by.items():
            p = economy.ball_plan(graph, route, starter, run)
            print(mode, starter, sum(h["yen"] for h in p["heals"]), "yen on healing items;", len(p["catches"]), "catches;", sum(b["yen"] for b in p["buys"]),
                  "yen on", sum(b["count"] for b in p["buys"]), "balls in", len(p["buys"]), "buys;",
                  len(p["short"]), "short")
