#!/usr/bin/env python3
"""Money/economy model: what a run earns, and what it can buy.

Income is what the route brings in, per run, up to the last routed section:
  - The starting ¥3000 (src/new_game.c).
  - Prize money from every trainer the route beats, each once: 4 * lastMonLevel *
    classValue (Cmd_getmoneyreward, src/battle_script_commands.c), with classValue
    from gTrainerMoneyTable (src/battle_main.c). A double battle pays twice, and
    so does any battle the Amulet Coin's holder enters after the route's pickup
    (amulet.py plans the holder per run, so income differs by run).
    VS Seeker rematches and Pay Day aren't part of the route.
  - Finds whose only use is being sold (Nuggets, pearls), at half price.

Spend is the run's real purchases:
  - Poké Balls for the route's catches (balls.py), bought at the marts the walk passes.
    They are the run's own (what its party can do to each catch sets the throws) and
    come first: what the plan spends is held back before any TM is placed
    (balls.held_for, `earned`), and the TMs and stones are planned on the rest.
  - Potions, Antidotes and the like, and the League's own bag (healing.py), on the same
    Mart stops out of the same purse, held back in the same way.
  - Celadon Dept. Store evolution stones, ¥2100 each (ITEM price in items.json), only
    for the stone evolutions a run fields before the route finds that stone (stones.py;
    Moon Stones are field items, not sold).
  - The Celadon Game Corner's Pokémon prizes and TMs, whose costs are in COINS
    (prize-room script, the built version's values) and convert to money at the counter's
    ¥20/coin (50 coins per ¥1000, 500 per ¥10000).

Together these give a money-by-stage curve and a shopping list by section. The Game
Corner is the one real money sink, so the question is "can I afford this now?": the
app's Money tab shows the money left after each purchase, at the visit to Celadon where
the run makes it, and marks what the money doesn't reach (place_purchases).

TMs are billed copy by copy from the movesets, for both approaches (tm_ledger).
"""
import functools, glob, json, os, re
import balls as BALLS
import celadon
import constraints as C
import engine as E
import progression as P
import stones as ST
import tms as TM
P.use_evo_timing()     # the evolution-timing plan sections.py solved under

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
COIN_YEN = 20                       # Game Corner counter: 50 coins per ¥1000
GC_STAGE = 15                       # Celadon City opens the Game Corner + Dept. Store

# Game-Corner-exclusive Pokémon, the ones only money gets (not obtainable any other way).
# Abra/Clefairy are wild earlier (Route 24 / Mt. Moon) and Dratini is wild (Safari
# super rod), and the version's bug prize (Scyther in FireRed, Pinsir in LeafGreen)
# is in that version's Safari Zone grass, so those are caught free. Porygon is
# prize-only in both games.
# Coin costs from data/maps/CeladonCity_GameCorner_PrizeRoom/scripts.inc per #ifdef.
GC_MON_COINS = {"SPECIES_PORYGON": 9999 if E.VERSION == "fr" else 6500}
# Left until after the League by the player's choice: no party needs Porygon, and its
# coins would come out of the TM money. {species: first section the guide may suggest
# it in}. It is still obtainable from Celadon, so progression.py's table keeps that;
# compact.py drops it from the suggestions instead.
ENDGAME_ONLY = {"SPECIES_PORYGON": 33}


def suggestible(species, stage):
    """Whether the guide may suggest getting this Pokémon by this section."""
    return int(stage) >= ENDGAME_ONLY.get(species, 0)


def _money_table():
    """Trainer class constant -> prize multiplier (gTrainerMoneyTable)."""
    txt = open(f"{E.REPO}/src/battle_main.c").read()
    blk = re.search(r"gTrainerMoneyTable\[\] =\s*\{(.*?)\};", txt, re.S).group(1)
    return {c: int(v) for c, v in re.findall(r"TRAINER_CLASS_([A-Z0-9_]+),\s*(\d+)", blk)}

MONEY = _money_table()


def prize(trainer_const):
    """Prize money for beating one trainer without the Amulet Coin: 4 * last mon's
    level * class value, twice that in a double battle (Cmd_getmoneyreward,
    src/battle_script_commands.c)."""
    t = E.TRAINERS.get(trainer_const)
    if not t or not t.get("party"):
        return 0
    return (4 * t["party"][-1]["lvl"] * MONEY.get(t.get("classConst"), 0)
            * (2 if t.get("doubleBattle") else 1))


STARTERS = ("Bulbasaur", "Charmander", "Squirtle")
# ITEMEFFECT_ON_SWITCH_IN sets moneyMultiplier to 2 (src/battle_util.c), at the
# start of a battle or on a later switch, so the holder only has to be sent out
# once. It multiplies the double-battle factor, so a double then pays 4x, but it is
# set rather than added to: a second coin or a second entry changes nothing.
COIN_MULT = 2
COIN_MAP = "Route16_NorthEntrance_2F"   # Oak's aide, 40 caught (its scripts.inc)
# Sale items handed over by a script rather than picked up, keyed by the trainer or
# by the event stop's map: the Rocket past Nugget Bridge gives his prize before the
# battle (data/maps/Route24/scripts.inc), and the prospector strikes gold once the
# National Dex is on (data/maps/ThreeIsland_DunsparceTunnel/scripts.inc, post-game).
SCRIPTED_FINDS = {"TRAINER_TEAM_ROCKET_GRUNT_6": "ITEM_NUGGET",
                  "ThreeIsland_DunsparceTunnel": "ITEM_NUGGET"}


def _starting_money():
    txt = open(f"{E.REPO}/src/new_game.c").read()
    return int(re.search(r"SetMoney\(&gSaveBlock1Ptr->money, (\d+)\)", txt).group(1))


def _sale_values():
    """Item constant -> sale price, for items with no use but being sold: nothing
    to do in the field or in battle, no held effect (src/data/items.json), and no
    map script that takes one. That last rule leaves out the mushrooms, which are
    the Move Maniac's fee (data/maps/TwoIsland_House/scripts.inc). A Mart pays half
    the price (Task_SellItem_Yes, src/item_menu.c)."""
    wanted = set()
    for f in glob.glob(f"{E.REPO}/data/maps/*/scripts.inc"):
        wanted.update(re.findall(r"removeitem (ITEM_\w+)", open(f).read()))
    return {i["itemId"]: i["price"] // 2
            for i in json.load(open(f"{E.REPO}/src/data/items.json"))["items"]
            if i["price"] and i["pocket"] == "POCKET_ITEMS"
            and i["holdEffect"] == "HOLD_EFFECT_NONE"
            and i["fieldUseFunc"] == "FieldUseFunc_OakStopsYou"
            and i["battleUseFunc"] == "NULL" and i["itemId"] not in wanted}


def payments(graph, route, starter, run):
    """Every payment on the route, in walking order: [(stage, step, kind, source, yen)].
    `kind` is "prize", "coin" (the extra the Amulet Coin adds to that prize, where
    `run`'s plan has its holder fight), "missed" (the extra lost where it doesn't: no
    payment) or "sale". The route walks one rival variant;
    this starter's takes its place."""
    by_id = {e["id"]: e for e in graph if e.get("trainerConst")}
    variant = {(e["kind"], e["stage"], e["locationRaw"], e["starterVariant"]): e["trainerConst"]
               for e in by_id.values() if e.get("starterVariant")}
    sale = _sale_values()
    by_name = {E.ITEMS[c]["name"]: c for c in sale}
    out, coin = [], False
    for st in route["stages"]:
        held = (run.get(str(st["stage"])) or {}).get("amulet")
        for i, step in enumerate(st["steps"]):
            found = None
            if step["kind"] == "trainer":
                e = by_id[step["enc"]]
                tc = e["trainerConst"]
                if e.get("starterVariant"):
                    tc = variant[(e["kind"], e["stage"], e["locationRaw"], starter)]
                out.append((st["stage"], i, "prize", tc, prize(tc)))
                if coin:
                    doubled = held and step["enc"] not in held["plain"]
                    out.append((st["stage"], i, "coin" if doubled else "missed", tc,
                                prize(tc) * (COIN_MULT - 1)))
                found = SCRIPTED_FINDS.get(tc)
            elif step["kind"] in ("item", "hidden"):
                found = by_name.get(step["what"])
            elif step["kind"] == "event":
                coin = coin or step["map"] == COIN_MAP
                found = SCRIPTED_FINDS.get(step["map"])
            if found:
                out.append((st["stage"], i, "sale", found, sale[found]))
    return out


def finds_to_sell(graph, route):
    """[(stage, step, item name, yen)]: the route's finds whose only use is the money, in order."""
    return [(st, i, E.ITEMS[src]["name"], yen)
            for st, i, kind, src, yen in payments(graph, route, "Squirtle", {}) if kind == "sale"]


def sales(finds, visits):
    """{(stage, step): [[item name, count, yen]]}: what each visit to a shop sells, everything
    found since the one before. `visits`: the (stage, step) of a run's Mart stops. A Mart buys
    what it doesn't sell (Task_SellItem_Yes, src/item_menu.c)."""
    out, last = {}, (-1, -1)
    for v in sorted(set(visits)):
        rows = {}
        for st, i, nm, yen in finds:
            if last <= (st, i) < v:
                n, y = rows.get(nm, (0, 0)); rows[nm] = n + 1, y + yen
        if rows: out[v] = [[nm, n, y] for nm, (n, y) in rows.items()]
        last = v
    return out


def route_income(graph, route, starter, run):
    """The payments by section: [(stage, kind, source, yen)]."""
    return [(st, kind, src, yen) for st, _, kind, src, yen in payments(graph, route, starter, run)]


def cash(graph, route, starter, run):
    """[(stage, step, yen)] one run is paid: the starting money, then each payment."""
    return [(0, 0, _starting_money())] + [
        (st, i, yen) for st, i, kind, _, yen in payments(graph, route, starter, run) if kind != "missed"]


def earned(graph, route, starter, run):
    """[(stage, step, yen)] for celadon.in_hand: what the run is paid, less what its Poké
    Balls and healing items take where they are bought (`held`). They come first; the TMs and stones
    are placed on the rest."""
    return cash(graph, route, starter, run) + [(st, i, -yen) for st, i, yen in held(graph, route, starter, run)]


def held(graph, route, starter, run):
    """[(stage, step, yen)]: balls.held_for on the run's own money."""
    return BALLS.held_for(route, run, cash(graph, route, starter, run))


@functools.lru_cache(maxsize=1)
def _supply():
    return _tm_supply(json.load(open(f"{OUT}/tmSupply.json")))


def purchases(graph, route, starter, run, six=()):
    """[(stage, step, yen)]: every stone and shop TM copy the run buys, where it is
    bought (place_purchases; `six`: a core run's own six, which its bill serves first)."""
    stones, tms = bills(graph, route, _supply(), starter, run, six)
    return sorted((at[0], at[1], at[2] * row.get("unitYen", row["yen"]))
                  for row in stones + tms for at in row["at"] if at[-1] == BUY)


def ball_plan(graph, route, starter, run, six=()):
    """One run's Poké Ball plan (balls.plan): the throws follow what its own party can do
    to each catch, and the buys take the money in hand: the balls come before the TMs
    and stones, which are placed on what the plan leaves (`earned`). Better balls for
    the last bird come after them all (balls.ULTRAS_FOR)."""
    # The TMs and stones are placed first, on what balls.plan leaves (held); only what is
    # left over after them goes to better balls (balls.with_ultras).
    paid = cash(graph, route, starter, run)
    return BALLS.with_ultras(route, run, paid, purchases(graph, route, starter, run, six))


def ball_buys(graph, route, starter, run, six=()):
    """One run's Poké Ball purchases."""
    return ball_plan(graph, route, starter, run, six)["buys"]


def item_buys(graph, route, starter, run, six=()):
    """One run's healing items and League bag (healing.py), as the money buys them."""
    return ball_plan(graph, route, starter, run, six)["heals"]


def income(graph, route, starter, run, six=()):
    """One run's income: the cumulative total by the end of each routed stage, and
    what each kind of payment adds over the whole route."""
    start = _starting_money()
    paid = route_income(graph, route, starter, run)
    buys = ball_buys(graph, route, starter, run, six)
    cum, total = {}, start
    for st in route["stages"]:
        total += sum(yen for stage, kind, _, yen in paid if stage == st["stage"] and kind != "missed")
        cum[st["stage"]] = total
    by_kind = {k: sum(yen for _, kind, _, yen in paid if kind == k)
               for k in ("prize", "coin", "missed", "sale")}
    return {"total": total, "byStage": cum, "start": start, **by_kind,
            "balls": sum(b["yen"] for b in buys),
            "items": sum(b["yen"] for b in item_buys(graph, route, starter, run, six)),
            "plain": sum(kind == "missed" for _, kind, _, _ in paid)}


def _afford_stage(cum, cost, not_before=0):
    """Earliest stage that is at or after `not_before` (when the item can first
    be bought) and whose cumulative income covers `cost`, or None if never."""
    for st in sorted(cum):
        if st >= not_before and cum[st] >= cost:
            return st
    return None


def _tm_supply(tm_supply):
    """Every TM by move name: the sections its free copies turn up in (item balls,
    gifts, gym leaders), and what a bought copy costs if a shop stocks it. Game
    Corner TMs cost coins; Celadon Dept. Store TMs cost money (the item price)."""
    out = {}
    for rec in tm_supply.values():
        srcs = rec.get("sources", [])
        gc = next((s for s in srcs if s["kind"] == "Game Corner"), None)
        coins = gc["cost"] if gc else 0
        out[rec["name"]] = {
            "item": rec["item"],
            "free": sorted(s["stage"] for s in srcs if s["kind"] not in TM.GAME_CORNER_STORE),
            "sold": bool(rec.get("repeatable")), "coins": coins,
            "yen": coins * COIN_YEN if coins else E.ITEMS.get(rec["item"], {}).get("price", 0),
            "where": "Celadon Game Corner" if gc else "Celadon Dept. Store",
            "kind": "Game Corner TM" if gc else "Dept. Store TM",
        }
    return out


UNUSED = 3         # the rank of a copy whose move no planned trainer battle uses
# (line, move name) copies to buy before any other, while budget.py tries whether paying for
# one first wins back a fight the money cost the run. Empty outside that try, so the
# guide's own bills never see it.
FIRST = set()
# A stone is placed ahead of every TM copy, a FIRST one included: a party fielded evolved
# can't be bought any other way, while a TM copy that goes unpaid is only left out.
STONE_RANK = (-1, 0)


def tm_ledger(run, supply, core=()):
    """Walk one run's sections and bill each TM copy its movesets need, as written:
    ([purchase per (section, move)], [copies nothing can supply]).

    A copy is spent whenever a line shows a TM move it did not know when it was last
    fielded (ItemUseCB_TMHM removes the item, src/party_menu.c). Moves belong to the
    individual and survive evolution, so the line is what knows them; a move missing
    from the last moveset was forgotten and has to be taught again. Free copies go
    first. A one-copy TM taught twice can't be bought at any price, so it is returned
    apart from the bill.

    `teaches` is in the order to buy for when the money doesn't reach every copy: the
    lines of `core`, the chosen six, before their helpers, then whoever uses the move
    most before dropping it, and last (UNUSED) whoever never does. `rank` has the same
    order, to compare copies across rows."""
    known, taken, buys, short = {}, {}, {}, []
    for stage in sorted(run, key=int):
        for t in (run[stage] or {}).get("team", []):
            line, st = C.line_root(t["species"]), int(stage)
            for m in t["moves"]:
                nm = m["name"]
                if not str(m["src"]).startswith("TM") or nm in known.get(line, ()):
                    continue
                c, used = supply[nm], taken.get(nm, 0)
                if used < sum(s <= st for s in c["free"]):
                    taken[nm] = used + 1
                elif c["sold"] and st >= GC_STAGE:
                    buys.setdefault((st, nm), []).append(t["species"])
                else:
                    short.append((st, nm, t["species"]))
            known[line] = {m["name"] for m in t["moves"]}
    six = {C.line_root(s) for s in core}

    def uses(line, nm, st):
        total = 0
        for s in sorted(int(s) for s, sec in run.items() if sec and int(s) >= st):
            for t in run[str(s)]["team"]:
                if C.line_root(t["species"]) != line: continue
                move = next((m for m in t["moves"] if m["name"] == nm), None)
                if not move: return total      # dropped: teaching it again is another copy
                # the League can show a winning replay that isn't the run `used` was counted
                # in, and a backup counts by how many of the replays throw it
                total += move.get("used") or sum(
                    x["move"] == nm and x.get("bySpecies") == t["species"]
                    for fight in run[str(s)].get("log", []) for x in fight["steps"]
                    ) or move.get("replayUse", 0)
        return total

    def rank(sp, nm, st):
        line = C.line_root(sp)
        used = uses(line, nm, st)
        return (UNUSED if not used else 0 if (line, nm) in FIRST else 1 if line in six else 2, -used)
    rows = []
    for (st, nm), species in buys.items():
        c, n = supply[nm], len(species)
        first = sorted(species, key=lambda s: (rank(s, nm, st), E.SPECIES[s]["name"]))
        rows.append({
            "what": nm, "kind": c["kind"], "where": c["where"], "stage": st,
            "item": c["item"], "count": n,
            "coins": c["coins"] * n, "yen": c["yen"] * n,
            "unitCoins": c["coins"], "unitYen": c["yen"],
            "teaches": [E.SPECIES[s]["name"] for s in first],
            "rank": [rank(s, nm, st) for s in first],
        })
    return sorted(rows, key=lambda b: (b["stage"], -b["yen"], b["what"])), short


def stone_ledger(run, route):
    """One purchase per stone this run has to pay for (stones.plan, stones.trade_stones)."""
    rows = []
    for stage, sp in ST.plan(run, route)[0]:
        item = ST.STONE_EVOS[sp][1]
        rows.append({"what": E.ITEMS[item]["name"], "kind": "Evolution stone",
                     "where": "Celadon Dept. Store", "stage": stage, "item": item,
                     "coins": 0, "yen": E.ITEMS[item]["price"],
                     "teaches": [E.SPECIES[sp]["name"]]})
    # one more for a spare an in-game trade asks for evolved, where the route's own
    # stones are spoken for (stones.trade_stones). `trade` keeps it apart from the stone
    # of the run's own Pokémon of that name (compact.py's party strip reads those)
    for (stage, _), (sp, got) in sorted(ST.trade_stones(run, route).items()):
        if got: continue
        item = ST.STONE_EVOS[sp][1]
        rows.append({"what": E.ITEMS[item]["name"], "kind": "Evolution stone",
                     "where": "Celadon Dept. Store", "stage": stage, "item": item,
                     "coins": 0, "yen": E.ITEMS[item]["price"],
                     "teaches": [E.SPECIES[sp]["name"]], "trade": 1})
    return rows


SKIP, BUY, OPTIONAL = 0, 1, 2


def place_purchases(stones, tms, route, paid, run):
    """Say where the run makes each purchase, as `at` on its row, in the order of `teaches`:
    [[stage, step, copies, 1 on an extra trip, money left there, BUY, SKIP or OPTIONAL]].

    Every purchase goes to the last visit to Celadon before the section that needs it.
    Where the money isn't there yet, it waits for a flight that has enough (celadon.trips):
    one the run already detours from, or else the last, so one trip serves the most. Failing
    that it is skipped, and costs nothing. A move no planned trainer battle uses (UNUSED) is
    never bought, only listed as optional.

    The money doesn't reach every copy, so it goes by what a copy is worth over the whole
    run: the stones its parties evolve with, then `rank`. Buying the cheapest first, or
    section by section, spends it early on moves the plan hardly uses."""
    walked = {(int(s), h["to"]) for s, sec in run.items()
              for h in ((sec or {}).get("standIn") or {}).get("hops", []) if not h["ok"]}
    made = []                           # (point, yen) of every copy bought

    def left(point):
        return celadon.in_hand(paid, point) - sum(yen for at, yen in made if at <= point)

    # money held on the way (`paid`'s payments out: the catches the run must make, balls.held_for)
    # is spent at its own step: a copy bought at or before one must leave it there
    holds = sorted((st, i) for st, i, yen in paid if yen < 0)

    def at_hold(q):
        return (sum(yen for st, i, yen in paid if (st, i) < q or (st, i) == q and yen < 0)
                - sum(yen for at, yen in made if at <= q))

    def spare(point):
        """Money free at a point, with everything already planned for later still paid."""
        return min([left(q) for q in [point, *(at for at, _ in made if at > point)]]
                   + [at_hold(q) for q in holds if q >= point])
    copies = [(rank, row["stage"], n, row) for n, row in enumerate(stones + tms)
              for rank in row.pop("rank", [STONE_RANK])]
    parts = {}                          # (row, point, verdict) -> copies
    for rank, need, n, row in sorted(copies, key=lambda c: c[:3]):
        unit = row.get("unitYen", row["yen"])
        visit, _ = celadon.buying_point(route, need, paid)
        planned = {at for at, _ in made}
        trips = sorted(celadon.trips(route, visit, need, walked)[::-1], key=lambda p: p not in planned)
        optional = rank[0] == UNUSED
        point = None if optional else next((p for p in [visit, *trips] if spare(p) >= unit), None)
        if point: made.append((point, unit))
        key = n, point or visit, OPTIONAL if optional else BUY if point else SKIP
        parts[key] = parts.get(key, 0) + 1
        row["at"] = []
    then = {}                           # money left as the purchases at each point go by
    for (n, point, verdict), count in parts.items():
        row = (stones + tms)[n]
        if verdict == BUY:
            before = then.get(point, left(point) + sum(yen for at, yen in made if at == point))
            then[point] = before - count * row.get("unitYen", row["yen"])
        row["at"].append([*point, count, int(point > celadon.last_visit(route, row["stage"])),
                          then[point] if verdict == BUY else left(point), verdict])
    return stones, tms


def bills(graph, route, supply, starter, run, six=()):
    """One run's stones and shop TMs, each with where it is bought (place_purchases)."""
    return place_purchases(stone_ledger(run, route), tm_ledger(run, supply, six)[0],
                           route, earned(graph, route, starter, run), run)


def build(graph, route, avail, sections, core, tm_supply):
    """Income and shopping list per run. The Game-Corner-exclusive Pokémon are left
    until after the League: `endgame`, outside every bill. The TM copies a run
    buys are per (mode, starter) in `tmBuys`, and per core option (same order as
    `core`) in `coreBuys`; `stoneBuys` and `coreStoneBuys`, and `income` and
    `coreIncome`, have the same two shapes. Each purchase says where it is made
    (place_purchases); `visits` lists the sections the route is in Celadon in.
    Affordability and per-run totals are computed in the app off each run's `byStage`."""
    supply = _tm_supply(tm_supply)
    endgame = [{"what": E.SPECIES[sp]["name"], "kind": "Game Corner Pokémon",
                "where": "Celadon Game Corner", "stage": ENDGAME_ONLY[sp],
                "coins": coins, "yen": coins * COIN_YEN}
               for sp, coins in GC_MON_COINS.items() if sp in avail]

    bought = {m: {s: bills(graph, route, supply, s, run) for s, run in per.items()}
              for m, per in sections.items()}
    core_bought = {m: {s: [bills(graph, route, supply, s, o["result"], o["team"]) for o in opts]
                       for s, opts in per.items()} for m, per in core.items()}
    def ball_rows(starter, run, six=()):
        return [{"what": BALLS.NAME[b["ball"]], "kind": "Poké Balls", "ball": b["ball"],
                 "where": BALLS.shop_name(b["mart"]), "stage": b["stage"], "stop": b["step"],
                 "count": b["count"], "yen": b["yen"]} for b in ball_buys(graph, route, starter, run, six)]
    def item_rows(starter, run, six=()):
        return [{"what": BALLS.healing.name(b["item"]), "kind": "League items" if b.get("league") else "Healing items",
                 "item": b["item"], "where": BALLS.shop_name(b["mart"]), "stage": b["stage"], "stop": b["step"],
                 "count": b["count"], "yen": b["yen"]} for b in item_buys(graph, route, starter, run, six)]
    def with_balls(bill, starter, run, six=()):
        """The money left at each purchase is the purse's: less the Poké Balls and healing
        items bought by then (place_purchases saw them as money held, at the step each is
        bought on)."""
        buys = ball_buys(graph, route, starter, run, six) + item_buys(graph, route, starter, run, six)
        kept = held(graph, route, starter, run)
        for row in bill[0] + bill[1]:
            for at in row["at"]:
                # the money held for a catch is in those buys: not taken off twice
                at[4] += (sum(yen for st, i, yen in kept if (st, i) < (at[0], at[1]))
                          - sum(b["yen"] for b in buys if (b["stage"], b["step"]) <= (at[0], at[1])))
        return bill
    bought = {m: {s: with_balls(b, s, sections[m][s]) for s, b in per.items()} for m, per in bought.items()}
    core_bought = {m: {s: [with_balls(b, s, o["result"], o["team"]) for b, o in zip(opts, core[m][s])]
                       for s, opts in per.items()} for m, per in core_bought.items()}
    return {
        # each run's Poké Balls (balls.py), bought at the route step whose walk passes the
        # shop: `ballBuys` per (mode, starter), `coreBallBuys` per core option
        "ballBuys": {m: {s: ball_rows(s, run) for s, run in per.items()} for m, per in sections.items()},
        "coreBallBuys": {m: {s: [ball_rows(s, o["result"], o["team"]) for o in opts] for s, opts in per.items()}
                         for m, per in core.items()},
        # and its healing items (healing.py), in the same two shapes
        "itemBuys": {m: {s: item_rows(s, run) for s, run in per.items()} for m, per in sections.items()},
        "coreItemBuys": {m: {s: [item_rows(s, o["result"], o["team"]) for o in opts] for s, opts in per.items()}
                         for m, per in core.items()},
        "coinYen": COIN_YEN,
        "visits": sorted({st for st, _ in celadon.visits(route)}),
        "income": {m: {s: income(graph, route, s, run) for s, run in per.items()}
                   for m, per in sections.items()},
        "coreIncome": {m: {s: [income(graph, route, s, o["result"], o["team"]) for o in opts]
                           for s, opts in per.items()} for m, per in core.items()},
        "gcStage": GC_STAGE,
        "stoneBuys": {m: {s: b[0] for s, b in per.items()} for m, per in bought.items()},
        "coreStoneBuys": {m: {s: [b[0] for b in opts] for s, opts in per.items()}
                          for m, per in core_bought.items()},
        "tmBuys": {m: {s: b[1] for s, b in per.items()} for m, per in bought.items()},
        "endgame": endgame,
        "coreBuys": {m: {s: [b[1] for b in opts] for s, opts in per.items()}
                     for m, per in core_bought.items()},
    }


if __name__ == "__main__":
    graph = json.load(open(f"{OUT}/encounters.json"))
    route = json.load(open(f"{OUT}/route.json"))
    avail = P.full_availability()
    secs = json.load(open(f"{OUT}/sections.json"))
    tm_supply = json.load(open(f"{OUT}/tmSupply.json")) if os.path.exists(f"{OUT}/tmSupply.json") \
        else secs.get("tmSupply", {})
    core = (secs.get("core") or {}).get("options") or {}
    import ball_pool
    ball_pool.prepare(graph, route, ball_pool.runs_of(secs), ball_pool.sixes_of(secs), keep=True)
    econ = build(graph, route, avail, secs["sections"], core, tm_supply)
    with open(f"{OUT}/economy.json", "w") as f:
        json.dump(econ, f, separators=(",", ":"))
    for m, starter, inc in ((m, s, i) for m, per in econ["income"].items() for s, i in per.items()):
        print(f"income, {starter}, trades={m}: ¥{inc['total']:,} = ¥{inc['start']:,} start + ¥{inc['prize']:,} prizes"
              f" + ¥{inc['coin']:,} Amulet Coin"
              f" (¥{inc['missed']:,} missed) + ¥{inc['sale']:,} sales;"
              f" ¥{inc['byStage'].get(GC_STAGE, 0):,} by Celadon (stage {GC_STAGE})")
    supply = _tm_supply(tm_supply)
    print(f"after the League: {[(p['what'], p['yen']) for p in econ['endgame']]}")
    for m in secs["sections"]:
        for s, run in secs["sections"][m].items():
            opts = core.get(m, {}).get(s, [])
            for label, r, buys, stones in [
                    ("maximalist", run, econ["tmBuys"][m][s], econ["stoneBuys"][m][s])] + [
                    (f"core {i}", o["result"], econ["coreBuys"][m][s][i], econ["coreStoneBuys"][m][s][i])
                    for i, o in enumerate(opts)]:
                short = len(tm_ledger(r, supply)[1])
                print(f"TM bill, {s}, trades={m}, {label}: ¥{sum(b['yen'] for b in buys):,}"
                      f" for {sum(b['count'] for b in buys)} copies"
                      + (f"; {short} re-teaches of a spent one-copy TM" if short else "")
                      + f"; stones ¥{sum(b['yen'] for b in stones):,}"
                      + f" {[(b['stage'], b['what'], b['teaches'][0]) for b in stones]}")
