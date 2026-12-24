#!/usr/bin/env python3
"""Poké Balls along the route: what each catch throws, what the bag holds, and where to
buy more.

The route is walked stop by stop with a bag of balls:
  - Oak gives five Poké Balls with the Pokédex for the Parcel
    (PalletTown_ProfessorOaksLab scripts.inc, giveitem ITEM_POKE_BALL, 5);
  - ball item balls and hidden items the route picks up add one each;
  - each catch stop throws, per species it catches, the expected number of balls
    (capture.expected_balls) under the guide's own catch line. Every catch is weakened
    first: from catch rate CATCH_LINE_RATE up into the red, below it to 1 HP and asleep.
    Thrown at full HP the catches before Pewter cost more than the money in hand;
  - an in-game trade takes a Pokémon out of the party (ChoosePartyMon,
    data/event_scripts.s), and a run with no spare of that name catches one more at the
    last stop that has it (spares.trade_source, the guide's "Catch one more" line). Which
    trades need it depends on the run's parties, and the plan is the route's, the same for
    every run: so it throws for every trade's, and no run is short.

Poké Balls are the cheapest per catch at every catch rate under those odds, so they are
the plan's ball. A catch that would throw more than MAX_THROWS of them (the legendary
birds, catch rate 3) uses the best ball in reach instead, since every throw is a battle
turn: the Master Ball from Silph Co.'s president on the first such catch, then Ultra or
Great Balls.

Buying: each Poké Mart's stock is its `pokemart` list (data/maps/*/scripts.inc). The walk
passes a mart when a stop's path enters the mart's town (the map its door leads out to).
At each such pass the plan buys what the catches up to the next pass that sells the same
ball will throw, minus what the bag holds, rounded up. A catch reached with the bag short
and no mart passed since (Route 1, before Viridian's shop opens) is a shortfall.

Pure planning over route.json; economy.py charges the buys (they come out of the money
before any TM), compact.py writes the notes, verify.py checks the bag.
"""
import json, math, os, re, functools
import engine as E
import capture as CAP

REPO = E.REPO
BALLS = ("Poke", "Great", "Ultra")
ITEM = {"Poke": "ITEM_POKE_BALL", "Great": "ITEM_GREAT_BALL", "Ultra": "ITEM_ULTRA_BALL"}
NAME = {"Poke": "Poké Ball", "Great": "Great Ball", "Ultra": "Ultra Ball", "Master": "Master Ball"}
BETTER = {"Poke": ("Poke", "Great", "Ultra"), "Great": ("Great", "Ultra"), "Ultra": ("Ultra",)}
CATCH_LINE_RATE = 150        # app_template.html catchLine: red HP from here, else 1 HP + asleep
# The HP bar turns red at a fifth (GetHPBarLevel, src/battle_interface.c: above 20% of the
# bar's pixels is yellow), which is what a player can see without counting damage
RED_HP = 0.2
MAX_THROWS = 10              # past this many expected throws a better ball saves turns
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


def odds(catch_rate):
    """(hp fraction, status) the guide's catch line assumes for this catch rate."""
    return (RED_HP, "none") if catch_rate >= CATCH_LINE_RATE else (0.01, "sleep")


def throws(species_name, ball):
    """Expected throws of `ball` to catch one, under the catch line's odds."""
    sp = next(k for k, v in E.SPECIES.items() if v["name"] == species_name)
    cr = E.SPECIES[sp]["catchRate"]
    return CAP.expected_balls(cr, ball, *odds(cr))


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
    """{(stage, i): [species names]}: one more catch for each in-game trade, at the stop
    spares.py has a run make it (the Safari Zone's throw the park's own balls)."""
    import spares
    names = {v["name"]: k for k, v in E.SPECIES.items()}
    steps = {st["stage"]: st["steps"] for st in route["stages"]}
    out = {}
    for stage, sts in steps.items():
        for i, s in enumerate(sts):
            give = spares.GIVE.search(s["what"])
            at = give and spares.trade_source(steps, names, stage, i, give[1])
            if at and not steps[at[0]][at[1]]["map"].startswith("SafariZone"):
                out.setdefault(at[:2], []).append(at[2])
    return out


def _plan_balls(stops, thrown):
    """{(stage, i, species): ball} the plan throws, before any buying. `thrown`: the
    species each stop throws at, by its place in `stops`."""
    out, master, ultra_by, great_by = {}, None, None, None
    sells = {}
    for k, (stage, i, s) in enumerate(stops):
        if s["what"] == MASTER_STOP and master is None: master = k
        for mart, (town, sold) in marts().items():
            if mart in _passes(s) or town in _passes(s):
                sold = STOCK_UNTIL[mart][1] if mart in STOCK_UNTIL else sold
                if "Ultra" in sold and ultra_by is None: ultra_by = k
                if "Great" in sold and great_by is None: great_by = k
        for name in thrown[k]:
            if throws(name, "Poke") <= MAX_THROWS: ball = "Poke"
            elif master is not None and "Master" not in out.values(): ball = "Master"
            elif ultra_by is not None: ball = "Ultra"
            elif great_by is not None: ball = "Great"
            else: ball = "Poke"
            out[(stage, i, name)] = ball
    return out


_PLANS = {}
def plan(route):
    """plan_route, once per route object (economy asks for it per run and per budget round)."""
    hit = _PLANS.get(id(route))
    if hit is None or hit[0] is not route:
        hit = _PLANS[id(route)] = (route, plan_route(route))
    return hit[1]


def plan_route(route):
    """{"buys": [...], "catches": [...], "short": [...]} for one version's route.
    buys: {stage, step, mart, ball, count, yen}; catches: {stage, step, species, ball,
    throws, left(, trade: 1 on the one more caught for an in-game trade)}; short: catches
    the bag can't cover with no mart passed before."""
    stops = [(st["stage"], i, s) for st in route["stages"] for i, s in enumerate(st["steps"])]
    more = trade_catches(route)
    # (species, caught for a trade) per stop: the stop's own catches, then the trades'
    thrown = [[(n, False) for n in _catches(s)] + [(n, True) for n in more.get((stage, i), [])]
              for stage, i, s in stops]
    chosen = _plan_balls(stops, [[n for n, _ in t] for t in thrown])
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
    def need(ball, k0):
        """Expected throws of `ball` from stop k0 to the next pass that sells it."""
        tot = 0.0
        for k in range(k0, len(stops)):
            if k > k0 and any(ball in sold for sold in passes[k].values()): break
            stage, i, s = stops[k]
            tot += sum(throws(n, ball) for n, _ in thrown[k] if chosen[(stage, i, n)] == ball)
        return tot
    bag = {b: 0.0 for b in (*BALLS, "Master")}
    buys, catches, short = [], [], []
    for k, (stage, i, s) in enumerate(stops):
        if s["what"] == OAK_STOP: bag["Poke"] += OAK_BALLS
        if s["what"] == MASTER_STOP: bag["Master"] += 1
        if s["kind"] in ("item", "hidden") and s["what"] in FOUND: bag[FOUND[s["what"]]] += 1
        for mart, sold in passes[k].items():
            for ball in sorted(sold):
                n = math.ceil(need(ball, k) - bag[ball] - 1e-9)
                if n > 0:
                    bag[ball] += n
                    buys.append({"stage": stage, "step": i, "mart": mart, "ball": ball,
                                 "count": n, "yen": n * price(ball)})
        for name, trade in thrown[k]:
            ball = chosen[(stage, i, name)]
            t = 1.0 if ball == "Master" else throws(name, ball)
            for b in ((ball,) if ball == "Master" else BETTER[ball]):
                use = min(t, bag[b]); bag[b] -= use; t -= use
                if t <= 1e-9: break
            if t > 1e-9: short.append({"stage": stage, "step": i, "species": name, "ball": ball,
                                       "missing": round(t, 2)})
            catches.append({"stage": stage, "step": i, "species": name, "ball": ball,
                            "throws": round(1.0 if ball == "Master" else throws(name, ball), 2),
                            "left": round(bag[ball], 1), **({"trade": 1} if trade else {})})
    return {"buys": buys, "catches": catches, "short": short}


if __name__ == "__main__":
    route = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "route.json")))
    p = plan(route)
    for b in p["buys"]: print("buy", b)
    print(len(p["catches"]), "catches;", sum(b["yen"] for b in p["buys"]), "yen on balls")
    for s in p["short"]: print("short", s)
