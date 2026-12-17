#!/usr/bin/env python3
"""Money/economy model: what a LeafGreen run earns, and what it can buy.

Income is what the route brings in, per starter, up to the last routed section:
  - The starting ¥3000 (src/new_game.c).
  - Prize money from every trainer the route beats, each once: 4 * lastMonLevel *
    classValue (Cmd_getmoneyreward, src/battle_script_commands.c), with classValue
    from gTrainerMoneyTable (src/battle_main.c). A double battle pays twice, and
    so does any battle the Amulet Coin's holder enters after the route's pickup.
    VS Seeker rematches and Pay Day aren't part of the route.
  - Finds whose only use is being sold (Nuggets, pearls), at half price.

Spend is the run's real purchases:
  - Celadon Dept. Store evolution stones, ¥2100 each (ITEM price in items.json;
    Moon Stones are field items, not sold).
  - The Celadon Game Corner's Pokémon prizes and TMs, whose costs are in COINS
    (prize-room script, LeafGreen values) and convert to money at the counter's
    ¥20/coin (50 coins per ¥1000, 500 per ¥10000).

Together these give a money-by-stage curve and, for each purchase, the earliest
stage the run can afford it — the Game Corner is the one real money sink, so
"can you afford Dratini/Porygon by Celadon?" is the question this answers.
"""
import glob, json, os, re
import engine as E
import progression as P
P.use_evo_timing()     # the evolution-timing plan sections.py solved under

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
COIN_YEN = 20                       # Game Corner counter: 50 coins per ¥1000
GC_STAGE = 15                       # Celadon City opens the Game Corner + Dept. Store

# Game-Corner-exclusive Pokémon a run has to BUY (not obtainable any other way).
# Abra/Clefairy are wild earlier (Route 24 / Mt. Moon) and Dratini is wild (Safari
# super rod), so those are caught free. Porygon is prize-only in both games. The
# version split: LeafGreen's other exclusive (Pinsir) is wild in the Safari Zone,
# but FireRed's (Scyther) is prize-only, so a FireRed run must also buy Scyther.
# Coin costs from data/maps/CeladonCity_GameCorner_PrizeRoom/scripts.inc per #ifdef.
GC_MON_COINS = ({"SPECIES_PORYGON": 9999, "SPECIES_SCYTHER": 5500} if E.VERSION == "fr"
                else {"SPECIES_PORYGON": 6500})
STORE_STONES = {"ITEM_FIRE_STONE", "ITEM_WATER_STONE", "ITEM_THUNDER_STONE", "ITEM_LEAF_STONE"}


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


def route_income(graph, route, starter):
    """Every payment on the route, in walking order: [(stage, kind, source, yen)].
    `kind` is "prize", "coin" (the extra the Amulet Coin adds to that prize) or
    "sale". The route walks one rival variant; this starter's takes its place."""
    by_id = {e["id"]: e for e in graph if e.get("trainerConst")}
    variant = {(e["kind"], e["stage"], e["locationRaw"], e["starterVariant"]): e["trainerConst"]
               for e in by_id.values() if e.get("starterVariant")}
    sale = _sale_values()
    by_name = {E.ITEMS[c]["name"]: c for c in sale}
    out, coin = [], False
    for st in route["stages"]:
        for step in st["steps"]:
            found = None
            if step["kind"] == "trainer":
                e = by_id[step["enc"]]
                tc = e["trainerConst"]
                if e.get("starterVariant"):
                    tc = variant[(e["kind"], e["stage"], e["locationRaw"], starter)]
                out.append((st["stage"], "prize", tc, prize(tc)))
                if coin:
                    out.append((st["stage"], "coin", tc, prize(tc) * (COIN_MULT - 1)))
                found = SCRIPTED_FINDS.get(tc)
            elif step["kind"] in ("item", "hidden"):
                found = by_name.get(step["what"])
            elif step["kind"] == "event":
                coin = coin or step["map"] == COIN_MAP
                found = SCRIPTED_FINDS.get(step["map"])
            if found:
                out.append((st["stage"], "sale", found, sale[found]))
    return out


def income(graph, route, starter):
    """One starter's income: the cumulative total by the end of each routed stage,
    and what each kind of payment adds over the whole route."""
    start = _starting_money()
    paid = route_income(graph, route, starter)
    cum, run = {}, start
    for st in route["stages"]:
        run += sum(yen for stage, _, _, yen in paid if stage == st["stage"])
        cum[st["stage"]] = run
    by_kind = {k: sum(yen for _, kind, _, yen in paid if kind == k)
               for k in ("prize", "coin", "sale")}
    return {"total": run, "byStage": cum, "start": start, **by_kind}


def _afford_stage(cum, cost, not_before=0):
    """Earliest stage that is at or after `not_before` (when the item can first
    be bought) and whose cumulative income covers `cost`, or None if never."""
    for st in sorted(cum):
        if st >= not_before and cum[st] >= cost:
            return st
    return None


def _tm_costs(tm_supply):
    """Purchase-only TMs (no free item-ball/gift source) -> cost record. Game
    Corner TMs cost coins; Celadon Dept. Store TMs cost money (the item price)."""
    out = {}
    for rec in tm_supply.values():
        srcs = rec.get("sources", [])
        if not srcs or any(s.get("kind") not in ("shop", "Game Corner") for s in srcs):
            continue
        gc = next((s for s in srcs if s.get("kind") == "Game Corner"), None)
        coins = gc["cost"] if gc else 0
        out[rec["name"]] = {
            "item": rec["item"], "coins": coins,
            "yen": coins * COIN_YEN if coins else E.ITEMS.get(rec["item"], {}).get("price", 0),
            "where": "Celadon Game Corner" if gc else "Celadon Dept. Store",
            "kind": "Game Corner TM" if gc else "Dept. Store TM",
        }
    return out


def tm_purchases(sections, tm_supply):
    """Per (trade mode, starter), the purchasable TMs that run actually teaches —
    one TM bought per (Pokémon, move), priced. These were previously free in the
    model because Game Corner / Dept. TMs are repeatable, so their coin/money cost
    went uncounted."""
    costs = _tm_costs(tm_supply)
    out = {}
    for mode, per in sections.items():
        out[mode] = {}
        for starter, secs in per.items():
            teaches = {}   # move name -> set of species taught it via a TM
            for sec in (secs or {}).values():
                if not sec:
                    continue
                for t in sec.get("team", []):
                    for m in t.get("moves", []):
                        nm = m.get("name")
                        # only a real TM teach — a level-up copy is free
                        if nm in costs and str(m.get("src", "")).startswith("TM"):
                            teaches.setdefault(nm, set()).add(t["species"])
            buys = []
            for nm, species in teaches.items():
                c = costs[nm]
                n = len(species)
                buys.append({
                    "what": nm, "kind": c["kind"], "where": c["where"], "stage": GC_STAGE,
                    "item": c["item"], "count": n,
                    "coins": c["coins"] * n, "yen": c["yen"] * n,
                    "unitCoins": c["coins"], "unitYen": c["yen"],
                    "teaches": sorted(E.SPECIES[s]["name"] for s in species),
                })
            out[mode][starter] = sorted(buys, key=lambda b: -b["yen"])
    return out


def build(graph, route, avail, sections, tm_supply):
    """Income per starter + the run's shopping list. Run-agnostic purchases (the
    Game-Corner-exclusive Porygon and the Celadon stones) are `fixed`; the
    purchasable TMs a run buys are per (mode, starter) in `tmBuys`. Affordability
    and per-run totals are computed in the app off each starter's `byStage`."""
    fixed = []
    for sp, coins in GC_MON_COINS.items():        # Porygon — Game-Corner-only
        if sp in avail:
            fixed.append({"what": E.SPECIES[sp]["name"], "kind": "Game Corner Pokémon",
                          "where": "Celadon Game Corner", "stage": GC_STAGE,
                          "coins": coins, "yen": coins * COIN_YEN})
    stone_price = E.ITEMS.get("ITEM_FIRE_STONE", {}).get("price", 2100)
    for item in sorted(STORE_STONES):             # buy one per stone evolution you do
        fixed.append({"what": E.ITEMS.get(item, {}).get("name", item), "kind": "Evolution stone",
                      "where": "Celadon Dept. Store", "stage": GC_STAGE,
                      "coins": 0, "yen": stone_price})

    return {
        "coinYen": COIN_YEN,
        "income": {s: income(graph, route, s) for s in STARTERS},
        "gcStage": GC_STAGE,
        "fixed": sorted(fixed, key=lambda p: -p["yen"]),
        "tmBuys": tm_purchases(sections, tm_supply),
    }


if __name__ == "__main__":
    graph = json.load(open(f"{OUT}/encounters.json"))
    route = json.load(open(f"{OUT}/route.json"))
    avail = P.full_availability()
    secs = json.load(open(f"{OUT}/sections.json"))
    tm_supply = json.load(open(f"{OUT}/tmSupply.json")) if os.path.exists(f"{OUT}/tmSupply.json") \
        else secs.get("tmSupply", {})
    econ = build(graph, route, avail, secs["sections"], tm_supply)
    with open(f"{OUT}/economy.json", "w") as f:
        json.dump(econ, f, separators=(",", ":"))
    for starter, inc in econ["income"].items():
        print(f"income, {starter}: ¥{inc['total']:,} = ¥{inc['start']:,} start + ¥{inc['prize']:,} prizes"
              f" + ¥{inc['coin']:,} Amulet Coin + ¥{inc['sale']:,} sales;"
              f" ¥{inc['byStage'].get(GC_STAGE, 0):,} by Celadon (stage {GC_STAGE})")
    # summarize a representative run (best no-trade starter)
    tot = {k: sum((v[s] or {}).get("turns", 0) or 0 for s in v)
           for k, v in secs["sections"]["no"].items()}
    ref = min(tot, key=tot.get)
    tms = econ["tmBuys"]["no"][ref]
    tm_yen = sum(b["yen"] for b in tms)
    tm_coins = sum(b["coins"] for b in tms)
    print(f"fixed purchases: {[(p['what'], p['yen']) for p in econ['fixed']][:3]} …")
    print(f"TMs bought ({ref}, solo): ¥{tm_yen:,} ({tm_coins:,} coins) — "
          + ", ".join(f"{b['what']}×{b['count']}" for b in tms))
