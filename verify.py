#!/usr/bin/env python3
"""Guard rails. Run after the pipeline; every check must print OK.

These encode the legality rules that are easy to break silently:
LeafGreen-only availability, one Pokemon per evolution line, one per
thing the game hands you once, and no other-starter Pokemon in a run.
"""
import functools, json, math, os, sys, collections, re, types
import engine as E
import progression as P
# the evolution-timing plan (evo_timing.py) shapes availability and move pools
# from sections.py on, so the guards read the same plan
P.use_evo_timing()
import constraints as C
import world as WORLD
import script_json

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
fails = []

def _line_names(option_name):
    """Every form that counts as having made this choice, by display name."""
    for opts in C.COMMIT_GROUPS.values():
        for opt, members in opts.items():
            if E.SPECIES[opt]["name"] == option_name:
                return {E.SPECIES[m]["name"] for m in members}
    return {option_name}

def check(name, ok, detail=""):
    # (LGMAX_VERIFY_DETAIL=1 prints a passing check's detail too: its counters)
    print(("  OK   " if ok else "  FAIL ") + name + (("  " + detail) if detail and (not ok or os.environ.get("LGMAX_VERIFY_DETAIL")) else ""))
    if not ok: fails.append(name)

# ------------------------------------------------------------------ availability
# The build targets one version (E.VERSION) and must not leak the OTHER version's
# exclusives. Derive them from the ROM rather than a hand list: a species that only
# ever appears in wild tables tagged with the excluded version -- never in a shared
# ("Both") or this-version table, and not a static/gift/prize source -- is a true
# exclusive of the other game and must be absent from availability.
av = P.full_availability()
import training_cost as TC
# bill a line from the form the route hands over first, as sections.py does
TC.use_route_handover(json.load(open(f"{OUT}/route.json")), av)
_excl_tbl, _incl_tbl = set(), set()
for _enc in E.WILD["encounters"]:
    for _tbl in (_enc.get("tables") or {}).values():
        for _slot in _tbl.get("slots", []):
            (_excl_tbl if _enc["version"] == E.EXCLUDE_VERSION else _incl_tbl).add(_slot["species"])
_static_sp = {s[0] for s in P.STATIC_SOURCES}
# A species that appears only in the excluded version's wild slots can still be
# legitimately obtainable here by EVOLUTION from a pre-evo this version does have
# (e.g. FireRed has no wild Kingler slot but gets it from a shared Krabby) -- so
# anything reachable by evolving something already in availability is not a leak.
_evo_targets = {ev["to"] for src in av for ev in E.EVOS.get(src, [])}
other_only = {sp for sp in _excl_tbl
              if sp not in _incl_tbl and sp not in _static_sp and sp not in _evo_targets}
leaks = [E.SPECIES[sp]["name"] for sp in sorted(other_only) if sp in av]
check(f"no {E.EXCLUDE_VERSION} exclusives are obtainable in this {E.VERSION_NAME} build",
      not leaks, str(leaks))

traded = [s for s, r in av.items() if r.get("requiresTrade")]
recs = json.load(open(f"{OUT}/recommendations.json"))
rec_species = {t["species"] for r in recs.values() for t in r["team"]}
rec_species |= {b["species"] for r in recs.values() for c in r["counters"] for b in c["best"]}
check(f"every recommended species is obtainable in {E.VERSION_NAME}",
      rec_species <= set(av), str(sorted(rec_species - set(av))[:6]))
# The encounter rankings are built WITH trading and each entry tagged, so the
# page can hide the trade evolutions. Assert the tagging is honest rather than
# that they are absent.
mistagged = [t["name"] for r in recs.values() for t in r["team"]
             if bool(t.get("requiresTrade")) != (t["species"] in set(traded))]
check("every trade-only recommendation is tagged as needing a trade",
      not mistagged, str(sorted(set(mistagged))[:6]))
trade_free = {t["species"] for r in recs.values() for t in r["team"]
              if not t.get("requiresTrade")}
check("a no-trade run's rankings still contain no trade evolutions",
      not (trade_free & set(traded)), str(sorted(trade_free & set(traded))[:6]))

# An evolution needing a held item cannot be had before the item can. In
# LeafGreen all four trade-evolution items (Metal Coat, Dragon Scale, King's
# Rock, Up-Grade) are item balls in the POST-GAME Sevii Islands, so Porygon2,
# Steelix, Kingdra, Politoed and Slowking cannot exist before then.
early_evo = []
for sp, r in av.items():
    if r.get("evoMethod") not in ("ITEM", "TRADE_ITEM"): continue
    need = (P.evo_item_stage() if r["evoMethod"] == "TRADE_ITEM"
            else P.STONE_STAGE).get(r.get("evoParam"))
    if need is None or r["stage"] < need:
        early_evo.append((E.SPECIES[sp]["name"], r["stage"], r.get("evoParam"), need))
check("no evolution is reachable before the item it needs",
      not early_evo, str(early_evo[:5]))

# ------------------------------------------------------------------ one per line
dupe_lists = 0
for r in recs.values():
    roots = [C.line_root(t["species"]) for t in r["team"]]
    if len(roots) != len(set(roots)): dupe_lists += 1
    for c in r["counters"]:
        cr = [C.line_root(b["species"]) for b in c["best"]]
        if len(cr) != len(set(cr)): dupe_lists += 1
check("no ranked list repeats an evolution line", dupe_lists == 0, f"{dupe_lists} lists")

# ------------------------------------------------------------------ section parties
_raw_all = json.load(open(f"{OUT}/sections.json"))
_raw_secs = _raw_all["sections"]
# sections are now solved once per trade mode; flatten to "<mode>/<starter>".
# The core approach's runs (core.py) ride along as "core/<mode>/<starter>", so
# every party guard below holds for them too.
secs = {f"{m}/{s}": per for m, by in _raw_secs.items() for s, per in by.items()}
_core_raw = (_raw_all.get("core") or {}).get("options") or {}
# keyed "core<i>/<mode>/<starter>" so the starter stays the last path part
CORE_RUNS = {f"core{i}/{m}/{s}": o["result"] for m, by in _core_raw.items()
             for s, opts in by.items() for i, o in enumerate(opts)}
CORE_TEAMS = {f"core{i}/{m}/{s}": o["team"] for m, by in _core_raw.items()
              for s, opts in by.items() for i, o in enumerate(opts)}
secs.update(CORE_RUNS)
NAME_TO_SPECIES = {v["name"]: k for k, v in E.SPECIES.items()}

def _level_grown(sp, st, level):
    """A core run levels by its own experience, so a LEVEL evolution is held as
    soon as the core's level reaches it -- possibly before the availability
    table (derived from the maximalist curve) says. Legal when every LEVEL step
    of the chain is met and the line's base is obtainable by then."""
    pre = {e["to"]: f for f, evs in E.EVOS.items() for e in evs}
    cur = sp
    while cur in pre:
        e = next(e for e in E.EVOS[pre[cur]] if e["to"] == cur)
        if e["method"] == "LEVEL" and isinstance(e["param"], int):
            if P.evolve_level(pre[cur], cur, e["param"]) > level: return False
        elif cur not in av or av[cur]["stage"] > st:
            return False
        cur = pre[cur]
        if cur in av and av[cur]["stage"] <= st and av[cur].get("kind") != "evolution":
            return True
    return cur in av and av[cur]["stage"] <= st
wrong_starter, dupe_party, unavailable = [], 0, []
for starter, per_stage in secs.items():
    for st, sec in per_stage.items():
        if not sec: continue
        sps = [NAME_TO_SPECIES.get(t["name"]) for t in sec["team"]]
        lv_by = {NAME_TO_SPECIES.get(t["name"]): t.get("level", sec["level"]) for t in sec["team"]}
        for sp in sps:
            if sp is None: continue
            own = C.starter_of(sp)
            if own and own != starter.split("/")[-1]:
                wrong_starter.append((starter, int(st), E.SPECIES[sp]["name"]))
            if sp not in av: unavailable.append(E.SPECIES[sp]["name"])
            elif av[sp]["stage"] > int(st) and not (
                    starter in CORE_RUNS and _level_grown(sp, int(st), lv_by[sp])):
                unavailable.append(f"{E.SPECIES[sp]['name']}@{st}")
        roots = [C.line_root(s) for s in sps if s]
        if len(roots) != len(set(roots)): dupe_party += 1
check("no other-starter Pokemon in a party", not wrong_starter, str(wrong_starter[:5]))
# FRLG cancels every evolution past Mew until Oak's post-League National Dex
# upgrade (src/evolution_scene.c), so no Crobat/Steelix/Scizor/Bellossom/Blissey
# may stand in a party up to and including the League. Checked against the dex
# numbers directly, not the availability table that once got it wrong.
_natdex_early = sorted({(starter, int(st), t["name"]) for starter, per_stage in secs.items()
                        for st, sec in per_stage.items() if sec and int(st) < P.NATIONAL_DEX_STAGE
                        for t in sec["team"]
                        if P.NAT_DEX.get(NAME_TO_SPECIES.get(t["name"]), 0) > 151})
_natdex_core = sorted({(k, E.SPECIES[t]["name"]) for k, team in CORE_TEAMS.items() for t in team
                       if P.NAT_DEX.get(t, 0) > 151})
# The playtime estimate adds the grind: every training row and every level-up
# Pokedex evolution the run's parties don't reach must carry real seconds
# (training.py's secLo/secHi via training_cost.grind_seconds), or the estimate
# silently drops it (sections.price_dex_evos).
_untimed = []
for _run, _per in secs.items():
    for _st, _sec in _per.items():
        if not _sec: continue
        _untimed += [(_run, int(_st), b["name"]) for b in _sec.get("training", [])
                     if b["to"] - b.get("candies", 0) > b["from"] and not b.get("sec")]
        _untimed += [(_run, int(_st), r["to"]) for r in _sec.get("dexEvos", [])
                     if "sec" not in r]
check("every grind the playtime estimate counts carries a time", not _untimed, str(_untimed[:4]))
check("no post-National-Dex evolution (Crobat, Steelix, ...) before the League is beaten",
      not _natdex_early and not _natdex_core, str((_natdex_early + _natdex_core)[:5]))
check("no party repeats an evolution line", dupe_party == 0, f"{dupe_party} parties")
# An evolution can't be undone, so an earlier form fielded after its evolved one would be
# a second catch, with its own levels and TM copies, which no run plans or bills.
_devolved = []
for run, per in secs.items():
    _form = {}
    for st in sorted(int(k) for k, sec in per.items() if sec):
        for t in per[str(st)]["team"]:
            was = _form.get(C.line_root(t["species"]))
            if C.evolves_into(t["species"], was):
                _devolved.append((run, st, t["name"], "after " + E.SPECIES[was]["name"]))
            _form[C.line_root(t["species"])] = t["species"]
check("no party fields an earlier form after the evolved one", not _devolved,
      f"{len(_devolved)}: {_devolved[:4]}")
check("every party member is obtainable by that section",
      not unavailable, str(sorted(set(unavailable))[:6]))

# ------------------------------------------------------------------ run-wide commitments
raw = json.load(open(f"{OUT}/sections.json"))
raw["sections"] = secs

# The legendary birds are caught for the Dex but excluded from team comps by request
# (sections.NO_TEAM_SPECIES). No stage's recommended party may field one.
_birds = {"SPECIES_ARTICUNO", "SPECIES_ZAPDOS", "SPECIES_MOLTRES"}
_bird_team = [(sk, st, t["name"]) for sk, per in raw["sections"].items()
              for st, sec in per.items() if sec
              for t in sec.get("team", [])
              if NAME_TO_SPECIES.get(t["name"]) in _birds]
check("no recommended team fields a legendary bird (Dex only, by request)",
      not _bird_team, str(_bird_team[:4]))

# Self-Destruct and Explosion faint the user (setatkhptozero in
# BattleScript_EffectExplosion, data/battle_scripts_1.s), so a member can use them
# at most once per faint; the sim once charged a Golem 2.7 Explosions on one foe.
_SELF_KO = {E.MOVES[m]["name"] for m in E.MOVES if E.MOVES[m]["effect"] == "EXPLOSION"}
def _boom_over(team):
    return [(t["name"], mv["name"], round(mv.get("used", 0), 1), t.get("fainted", 0))
            for t in team for mv in t.get("moves", [])
            if mv["name"] in _SELF_KO and mv.get("used", 0) > t.get("fainted", 0) + 1e-6]
_boom_bad = [(sk, st, b) for sk, per in raw["sections"].items()
             for st, sec in per.items() if sec for b in _boom_over(sec.get("team", []))]
check("no section uses Explosion / Self-Destruct more often than the user faints",
      not _boom_bad, str(_boom_bad[:4]))

# A member knocked out before it moves deals nothing: the foe stays at the HP the
# step before left it. hp_after once read "no work done" off the DP's staircase
# as the lowest HP on the step -- a Cloyster one-shot on its switch-in "left" the
# Champion's Arcanine at 1 HP -- and the planner chose plans for that phantom.
def _phantom(log):
    out = []
    for e in log or []:
        prev = {}
        for s in e.get("steps", []):
            # sections.json drops _oppIdx, so foes are told apart by name; a
            # foe that went down frees its name for the next one (Bruno's two
            # Onix, Agatha's two Gengar)
            k = s.get("opp")
            if (s.get("by") and not s.get("landed") and s.get("turns", 0) == 0
                    and k in prev and s.get("foeHpLeft") != prev[k]):
                out.append((s["opp"], s["by"], prev[k], s.get("foeHpLeft")))
            if s.get("foeHpLeft") == 0: prev.pop(k, None)
            else: prev[k] = s.get("foeHpLeft")
    return out
_ph_bad = [(sk, st, b) for sk, per in raw["sections"].items()
           for st, sec in per.items() if sec for b in _phantom(sec.get("log"))]
check("a member knocked out before moving leaves the foe's HP untouched",
      not _ph_bad, str(_ph_bad[:4]))

# A trainer's bag is its src/data/trainers.h `.items`, copied once per battle
# (battle_ai_script_commands.c); ShouldUseItem zeroes a slot when it uses it, and
# skips slot i > 0 while validMons > (itemsNo - i) + 1. So within one battle each
# slot is spent at most once (the E4's two Full Restores are two heals, not one
# per Pokemon), the second only once the trainer is down to its last two, and a
# wild Pokemon never heals at all.
def _bag_over(log):
    out = []
    for e in log or []:
        n, spent = e.get("bag", 0), collections.defaultdict(float)
        for s in e.get("steps", []):
            use = s.get("itemUse")
            if not use: continue
            if e.get("kind") == "wild" or len(use) != n:
                out.append((e["enc"], s["opp"], "no bag", use)); continue
            for i, u in enumerate(use):
                spent[i] += u
                if i and u > 1e-6 and s["validMons"] > (n - i) + 1:
                    out.append((e["enc"], s["opp"], f"slot {i} early", s["validMons"]))
        out += [(e["enc"], i, "slot overspent", v)
                for i, v in spent.items() if v > 1 + 1e-6]
    return out
_bag_bad = [(sk, st, b) for sk, per in raw["sections"].items()
            for st, sec in per.items() if sec for b in _bag_over(sec.get("log"))]
check("no trainer uses an item more often than its bag and ShouldUseItem allow",
      not _bag_bad, str(_bag_bad[:4]))
# The planner prices fights by their chances (sections.win_chance). Its KO curve
# is turn_table's DP kept as a distribution, so its mean must be the expected
# uses turn_table prices (the bins keep the mean to a rounding), it can only
# rise with more uses, and more HP for the member can only help.
import sections as _SEC
def _curve_drift():
    out = []
    pairs = [("SPECIES_STARMIE", "MOVE_SURF", "SPECIES_RHYDON"),
             ("SPECIES_OMASTAR", "MOVE_HYDRO_PUMP", "SPECIES_RHYDON"),
             ("SPECIES_JOLTEON", "MOVE_THUNDERBOLT", "SPECIES_GYARADOS"),
             ("SPECIES_SNORLAX", "MOVE_BODY_SLAM", "SPECIES_ALAKAZAM")]
    for a, mv, d in pairs:
        if a not in E.SPECIES or d not in E.SPECIES or mv not in E.MOVES: continue
        atk, dfn = E.make_mon(a, 55), E.make_mon(d, 55)
        pr = E.move_profile(atk, dfn, mv)
        if not pr or pr["immune"]: continue
        hp = dfn["stats"]["hp"]
        tt = E.turn_table(pr["dist"], pr["accuracy"], hp)[hp]
        cur = E.KoCurve(E.bin_dist(pr["dist"]), pr["accuracy"], hp).upto(80)
        mean = sum(1.0 - c for c in cur[:-1])
        if abs(mean - tt) > 0.03 * tt + 0.02 or any(y < x - 1e-12 for x, y in zip(cur, cur[1:])):
            out.append((a, mv, d, round(mean, 3), round(tt, 3)))
        thr = {"const": mv, "dist": E.bin_dist(pr["dist"]), "acc": pr["accuracy"], "max": pr["max"]}
        p = {"move": mv, "dist": thr["dist"], "acc": pr["accuracy"]}
        ws = [_SEC.win_chance(p, hp, thr, x, 0, True) for x in range(10, 400, 30)]
        if any(y < x - 1e-9 for x, y in zip(ws, ws[1:])):
            out.append((a, mv, d, "win chance falls as HP rises"))
    return out, len(pairs)
_cd_bad, _cd_n = _curve_drift()
check("the KO-chance curve matches turn_table's expected turns and is monotone",
      not _cd_bad, str(_cd_bad[:3]))
_bag_seen = sum(1 for per in raw["sections"].values() for sec in per.values() if sec
                for e in sec.get("log") or [] for s in e.get("steps", []) if s.get("itemUse"))
check("trainer item use is recorded per foe (the bag guard has data to check)",
      _bag_seen > 0, "no step carries itemUse")

conflicts = []
for starter, per_stage in raw["sections"].items():
    used = collections.defaultdict(set)
    for st, sec in per_stage.items():
        if not sec: continue
        for t in sec["team"]:
            sp = NAME_TO_SPECIES.get(t["name"])
            if not sp: continue
            g = C.commitment_of(sp)
            if g: used[g].add(C._SPECIES_COMMIT[sp][1])
    for g, opts in used.items():
        if len(opts) > 1:
            conflicts.append((starter, g, sorted(E.SPECIES[o]["name"] for o in opts)))
check("a run never uses two options of a one-time choice", not conflicts, str(conflicts[:4]))

_dec = raw.get("tradeCommitments", {})
declared_by = {f"{m}/{s}": _dec.get(m, {}) for m in _dec for s in ("Bulbasaur", "Charmander", "Squirtle")}
mismatch = []
for starter, per_stage in raw["sections"].items():
    for st, sec in per_stage.items():
        if not sec: continue
        for t in sec["team"]:
            sp = NAME_TO_SPECIES.get(t["name"])
            g = C.commitment_of(sp) if sp else None
            dec = declared_by.get(starter, {})
            if g and dec.get(g) and t["name"] not in _line_names(dec[g]):
                mismatch.append((starter, int(st), t["name"], dec[g]))
check("parties match the declared commitments", not mismatch, str(mismatch[:4]))

# ------------------------------------------------------------------ single-use TMs
supply = raw.get("tmSupply", {})
plans = {f"{m}/{s}": p for m, by in raw.get("tmPlans", {}).items() for s, p in by.items()}
# each core option spends the single-use TMs on its own six (sections._worker_core_solve)
plans.update({f"core{i}/{m}/{s}": o["tmPlan"] for m, by in _core_raw.items()
              for s, opts in by.items() for i, o in enumerate(opts)})
import tms as TMOD
scarce = TMOD.scarce_moves(supply)
MOVE_BY_NAME = {m["name"]: k for k, m in E.MOVES.items()}

over, unassigned = [], []
for starter, plan in plans.items():
    for p in plan:
        if len(p["teach"]) > p["copies"]:
            over.append((starter, p["name"], len(p["teach"]), p["copies"]))
check("no TM is taught more often than the run can obtain it", not over, str(over[:4]))

# every scarce TM move a party actually knows must have been assigned to it
for starter, per_stage in raw["sections"].items():
    owned = collections.defaultdict(set)
    for p in plans.get(starter, []):
        for t in p["teach"]:
            owned[p["move"]].add(C.line_root(t["species"]))
    for st, sec in per_stage.items():
        if not sec: continue
        for t in sec["team"]:
            sp = NAME_TO_SPECIES.get(t["name"])
            for mv in t["moves"]:
                const = MOVE_BY_NAME.get(mv["name"])
                if not const or const not in scarce: continue
                # a level-up copy of the move spends nothing
                if (mv.get("src") or "").split()[0] in ("start", "Lv"): continue
                ss = scarce[const].get("shopStage")
                if ss is not None and int(st) >= ss: continue   # buyable now
                if C.line_root(sp) not in owned.get(const, set()):
                    unassigned.append((starter, int(st), t["name"], mv["name"]))
check("no party knows a single-use TM move it was not given",
      not unassigned, str(unassigned[:4]))

hm_free = [p["name"] for pl in plans.values() for p in pl
           if p["item"].startswith("ITEM_HM")]
check("HMs are never treated as scarce (they are not consumed)", not hm_free, str(hm_free[:4]))

# ------------------------------------------------------------------ bench sanity
bad_bench = []
for starter, per_stage in raw["sections"].items():
    for st, sec in per_stage.items():
        if not sec: continue
        for b in sec["bench"]:
            if b.get("soloFailed"):
                bad_bench.append((starter, int(st), b["name"]))
check("the bench only lists Pokemon that could actually clear the section",
      not bad_bench, str(bad_bench[:4]))

# ------------------------------------------------------------------ switching
# Every Pokemon named in a battle log has to be one the party actually holds --
# mid-fight handovers must hand over to a team mate, not to a stranger.
strangers = []
for starter, per_stage in raw["sections"].items():
    for st, sec in per_stage.items():
        if not sec: continue
        roster = {t["name"] for t in sec["team"]}
        for l in sec["log"]:
            for s in l["steps"]:
                if s.get("by") and s["by"] not in roster:
                    strangers.append((starter, int(st), s["by"]))
check("every Pokemon in a battle log is on that section's team",
      not strangers, str(strangers[:4]))

# The encounter odds are the game's (src/wild_encounter.c): GetMapBaseEncounterCooldown
# gives 8 - rate/10 steps (Route 1, rate 21: 6), and the first grass step after a map
# load gets past the 5% cooldown, the 60% tile-change gate and the 21% roll.
import walking as _WK
_first, _, _ = _WK.walk_encounters([(0, False), (1, True)], 21)
check("wild encounters follow the game's cooldown and tile-change gate",
      [_WK.cooldown_steps(r) for r in (5, 21, 45, 80)] == [8, 6, 4, 0]
      and abs(_first - 0.05 * 0.6 * 0.21) < 1e-12
      and 9 < _WK.steps_per_encounter(21) < 12, f"{_first} {_WK.steps_per_encounter(21)}")
# A playthrough meets 1-3 wild battles crossing Route 1 to deliver the Parcel; the
# old per-step model, without the cooldown, gave section 1 10.5 there.
_r1 = sum(m["battles"] for m in _SEC.route_wild_load().get(1, []) if m["map"] == "Route1")
check("section 1's Route 1 walks cost a few wild battles, not ten", 2 < _r1 < 5, str(_r1))

# On the Bicycle DoWildEncounterRateTest cuts the rate (x16) to 80/100 before the buff
# is added (src/wild_encounter.c lines 312-313): rate 21 rolls 268/1600, not 336, and
# twenty steps of one grass ride at 1.409 battles against 1.594 on foot. The route
# rides from the Bike Shop on, wherever the map header allows cycling.
_grass = [(0, False)] + [(1, True)] * 20
_foot, _ride = (_WK.walk_encounters(_grass, 21, riding=r)[0] for r in (False, True))
_leg = lambda m, y, x0, x1, **kw: dict({"kind": "item", "map": m, "at": [x1, y],
                                        "path": [[m, x0, y], [m, x1, y]]}, **kw)
_info = {m: {"rate": 21} for m in ("Route1", "PowerPlant")}
_r1row = max({y for _, y in _WK.encounter_tiles("Route1")},
             key=lambda y: sum(1 for _, yy in _WK.encounter_tiles("Route1") if yy == y))
def _synthetic(steps, has_bike=False):
    _, _, w, bike = _SEC._stage_walk_encounters(steps, _info, has_bike)
    return dict(w), bike
_shop = {"kind": "event", "map": "CeruleanCity_BikeShop", "at": [4, 9], "path": []}
_r1leg = _leg("Route1", _r1row, 0, 23)
_r1tiles = [(_WK.tile_behaviours("Route1").get((x, _r1row)), (x, _r1row) in _WK.encounter_tiles("Route1"))
            for x in range(1, 24)]
_walked, _ridden = (_WK.walk_encounters(_r1tiles, 21, riding=r)[0] for r in (False, True))
_bike_stops = [st["stage"] for st in json.load(open(f"{OUT}/route.json"))["stages"]
               for s in st["steps"] if s["kind"] == "event" and _WK.hands_over_bicycle(s["map"])]
check("a ridden walk rolls wild battles at the Bicycle's 80% rate, from the Bike Shop on",
      _WK._roll(21, 0, True) * _WK.MAX_ENCOUNTER_RATE == 268
      and abs(_foot - 1.5935) < 1e-3 and abs(_ride - 1.4093) < 1e-3
      and 0 < _ridden < _walked
      and _synthetic([_r1leg]) == ({"Route1": _walked}, False)
      and _synthetic([_shop, _r1leg]) == ({"Route1": _ridden}, True)
      and _synthetic([_r1leg], True) == ({"Route1": _ridden}, True)
      and _WK.allows_cycling("Route1") and not _WK.allows_cycling("PowerPlant")
      and _synthetic([_leg("PowerPlant", 5, 1, 9)], True) == _synthetic([_leg("PowerPlant", 5, 1, 9)], False)[:1] + (True,)
      and len(_bike_stops) == 1,
      f"{_foot} {_ride} {_walked} {_ridden} {_bike_stops}")

# Every battle restarts the cooldown and the buff, not just a trainer's or a catch's:
# all of them start through Task_BattleStart (src/battle_setup.c), which calls
# RestartWildEncounterImmunitySteps. Zapdos stands at (5,11) in the Power Plant
# (PowerPlant_EventScript_Zapdos runs dowildbattle): the walk on from him starts cold,
# 0.42 battles over eight steps where a walk that had not fought would meet 0.77.
_pp = lambda x0, x1: [(_WK.tile_behaviours("PowerPlant").get((x, 5)), (x, 5) in _WK.encounter_tiles("PowerPlant"))
                      for x in range(x0 + 1, x1 + 1)]
_n1, _d1, _p1 = _WK.walk_encounters(_pp(1, 9), 21)
_cold = _n1 + _WK.walk_encounters(_pp(9, 17), 21, None, _p1)[0]
_warm = _n1 + _WK.walk_encounters(_pp(9, 17), 21, _d1, _p1)[0]
_zap = lambda kind, at: _synthetic([_leg("PowerPlant", 5, 1, 9, kind=kind, at=at),
                                    _leg("PowerPlant", 5, 9, 17)])[0]["PowerPlant"]
_fights = sorted({s["what"] for st in json.load(open(f"{OUT}/route.json"))["stages"]
                  for s in st["steps"] if s["kind"] not in ("trainer", "catch")
                  and _SEC._stop_starts_battle(s)})
check("the encounter cooldown restarts after every stop that starts a battle",
      abs(_cold - _n1 - 0.4220) < 1e-3 and abs(_warm - _n1 - 0.7706) < 1e-3
      and _zap("event", [5, 11]) == _cold and _zap("event", [5, 12]) == _warm
      and _zap("hidden", [5, 11]) == _warm
      and _zap("trainer", [9, 5]) == _cold and _zap("catch", [9, 5]) == _cold
      and _WK.script_battle_at("PokemonTower_6F", 11, 15)
      and _WK.script_battle_at("ThreeIsland_BerryForest", 4, 8)
      and not _WK.script_battle_at("VermilionCity_PokemonFanClub", 5, 4)
      and {"Catch Articuno", "Catch Zapdos", "Catch Moltres", "Wake & catch Snorlax (Poké Flute)",
           "Rescue Lostelle in the Berry Forest"} <= set(_fights)
      and any(f.startswith("Ghost Marowak") for f in _fights) and len(_fights) == 6,
      f"{_cold - _n1} {_warm - _n1} {_fights}")

# The Safari Zone is catch-only: you throw Safari Balls and never battle, so its
# encounters must cost nothing in the section sim -- they keep the section non-empty
# (so it still fields HM carriers for the walk) but are never fought. Any battle
# steps logged against a catch-only encounter would be spent PP/turns that don't
# happen.
fought_safari = []
for starter, per_stage in raw["sections"].items():
    for st, sec in per_stage.items():
        if not sec: continue
        for l in sec["log"]:
            if l.get("catchOnly") and l.get("steps"):
                fought_safari.append((starter, int(st), l["enc"]))
check("the Safari Zone's catch-only encounters are never fought",
      not fought_safari, str(fought_safari[:4]))

# ------------------------------------------------------------------ starter forms
# The starter is force-added to every section's candidate pool; it must be the
# form you would be holding by then, never a base form left behind by evolution.
stale = []
for starter, per_stage in raw["sections"].items():
    base = f"SPECIES_{starter.upper()}"
    for st, sec in per_stage.items():
        if not sec: continue
        for t in sec["team"]:
            if starter in CORE_RUNS:
                # a core levels by its own experience: it has outgrown a form
                # only once its own level reaches the LEVEL evolution
                grown = TC.level_evolved(t["species"], t.get("level", sec["level"]), av)
            else:
                # ...and a party on the curve once the section's level is one its own
                # Pokemon can have evolved at: a Koffing caught at 40 is one until 41
                grown = TC.outgrown(t["species"], int(st), t.get("level", sec["level"]), av)
            if grown:
                stale.append((starter, int(st), t["name"]))
check("no section recommends a form it would have levelled out of",
      not stale, str(stale[:4]))

# ------------------------------------------------------------------ obedience
# `IsMonDisobedient`: caps of 10/30/50/70 from badges 2/4/6/8, the eighth badge
# lifting it entirely, and it obeys when ((level + cap) * rnd >> 8) < cap.
def _odds(level, badges):
    if badges >= 8: return 1.0
    cap = 70 if badges >= 6 else 50 if badges >= 4 else 30 if badges >= 2 else 10
    if level <= cap: return 1.0
    return sum(1 for r in range(256) if ((level + cap) * r >> 8) < cap) / 256.0
bad_odds = [(lv, b) for lv in range(2, 101) for b in range(9)
            if abs(E.obedience_odds(lv, b) - _odds(lv, b)) > 1e-12]
check("the obedience roll matches the ROM at every level and badge count",
      not bad_odds, str(bad_odds[:4]))

# A traded Pokemon over the cap wastes roughly half its turns, so it should
# never win a section outright. If one does, the penalty has stopped being applied.
import optimize as _O
disobedient = []
for starter, per_stage in raw["sections"].items():
    for st, sec in per_stage.items():
        if not sec: continue
        cap = E.obedience_cap(_O.badges_for(int(st))["count"])
        if cap is None: continue
        for t in sec["team"]:
            rec = av.get(t["species"]) or {}
            if rec.get("source", "").startswith("In-game trade") and t["level"] > cap:
                disobedient.append((starter, int(st), t["name"], t["level"], cap))
check("no party leans on a traded Pokemon that would disobey",
      not disobedient, str(disobedient[:4]))

# ------------------------------------------------------------------ HM coverage
import hms as HM
missing, wrong_set, cant_learn = [], [], []
for starter, per_stage in raw["sections"].items():
    for st, sec in per_stage.items():
        if not sec: continue
        want = set(HM.moves_here(int(st)))
        # a core run borrows a bird until one of its six can carry Fly (it fights
        # nothing, so it is not on the party: core.solve_core_run's skip_hms,
        # standin.py), so Fly is demanded of the party only once a core member on
        # it can learn it; the stand-in guard below covers the flights before that
        if starter in CORE_RUNS:
            _croots = {C.line_root(t) for t in CORE_TEAMS[starter]}
            if not any(HM.can_learn(t["species"], "MOVE_FLY") for t in sec["team"]
                       if C.line_root(t["species"]) in _croots):
                want.discard("MOVE_FLY")
        plan = sec.get("hms", [])
        got = {p["move"] for p in plan}
        if want != got:
            wrong_set.append((starter, int(st), sorted(want ^ got)))
        for p in plan:
            if p["how"] == "uncovered" or not p.get("species"):
                missing.append((starter, int(st), p["name"]))
            elif not HM.can_learn(p["species"], p["move"]):
                cant_learn.append((starter, int(st), p["by"], p["name"]))
check("every HM a section's own maps demand is on that section's party",
      not missing, str(missing[:4]))
check("each section plans for exactly the HMs its maps demand",
      not wrong_set, str(wrong_set[:3]))
check("the Pokemon assigned an HM can actually learn it",
      not cant_learn, str(cant_learn[:4]))

# A field-move row speaks of the moves the player sees change (sections.as_played):
# what the line had going in is the moveset it was last shown with, or for a line
# fielded here first the moves it has learnt by its level (optimize.levelup_moveset,
# which the solver reads too). A row that gives a move up must name one of those that
# the section's moveset no longer has, and a move the line already knew costs nothing.
def _gave_wrong(per_stage, full):
    """Rows that give up a move wrongly; "free slot" rows with no free slot go in `full`."""
    out, last = [], {}
    for st in sorted((s for s in per_stage if per_stage[s]), key=int):
        sec = per_stage[st]
        now = {t["species"]: [m["name"] for m in t["moves"]] for t in sec["team"]}
        lv = {t["species"]: t["level"] for t in sec["team"]}
        for p in sec.get("hms", []):
            if p["how"] not in ("sacrifice", "spare") or p.get("species") not in now: continue
            sp = p["species"]
            before = last.get(C.line_root(sp)) or [
                E.MOVES[mv]["name"] for mv in _O.levelup_moveset(sp, lv[sp], av)]
            if p["how"] == "spare":
                # no slot was free if it came with four and one of them is gone
                if len(before) >= 4 and set(before) - set(now[sp]) and p["name"] not in before:
                    full.append((int(st), p["by"], p["name"], before))
                continue
            if p["name"] in before or p["gave"] not in before or p["gave"] in now[sp]:
                out.append((int(st), p["by"], p["name"], p["gave"], before))
        last.update({C.line_root(sp): mv for sp, mv in now.items()})
    return out
_not_free = []
_bad_gave = [(_k, *x) for _k, _per in raw["sections"].items() for x in _gave_wrong(_per, _not_free)]
check("no field-move row calls a slot free on a Pokemon that came with four moves",
      not _not_free, f"{len(_not_free)} rows, e.g. {_not_free[:2]}")
check("every move a field-move row gives up is one its carrier had going in",
      not _bad_gave, f"{len(_bad_gave)} rows, e.g. {_bad_gave[:2]}")
# A Gyarados first fielded at 25 was a Magikarp until 20 (src/data/pokemon/evolution.h):
# it has Splash and Tackle, and never the Thrash of its own level-1 learnset. No real run
# fields one with an HM, so the solver's rows and the guard are both tried on a made-up one.
_GYARA = "SPECIES_GYARADOS"
def _gyara_rows(gave, *moves):
    """as_played's rows for that Gyarados, shown with `moves` after Surf and Strength
    each took the slot of `gave`, a move its own learnset lists."""
    member = types.SimpleNamespace(species=_GYARA, level=25, moves=list(moves))
    return _SEC.as_played([{"move": mv, "species": _GYARA, "by": "Gyarados", "how": "sacrifice", "gave": gave}
                           for mv in ("MOVE_SURF", "MOVE_STRENGTH")], [member], 22)
def _gyara_run(gave):
    return {"22": {"team": [{"species": _GYARA, "level": 25, "moves": [
                       {"name": n} for n in ("Surf", "Strength", "Bite", "Dragon Rage")]}],
                   "hms": [{"how": "sacrifice", "species": _GYARA, "by": "Gyarados", "name": "Surf", "gave": gave}]}}
check("a Gyarados first fielded at 25 gives up only moves it learnt on the way there",
      [E.MOVES[mv]["name"] for mv in _O.levelup_moveset(_GYARA, 25, av)] == ["Splash", "Tackle", "Bite", "Dragon Rage"]
      and [r["gave"] for r in _gyara_rows("Thrash", "MOVE_SURF", "MOVE_STRENGTH", "MOVE_BITE", "MOVE_DRAGON_RAGE")]
      == ["Splash", "Tackle"]
      and _gave_wrong(_gyara_run("Thrash"), []) and not _gave_wrong(_gyara_run("Splash"), []),
      str(_gyara_rows("Thrash", "MOVE_SURF", "MOVE_STRENGTH", "MOVE_BITE", "MOVE_DRAGON_RAGE")))

# A slot free only in the solve's moveset: a Voltorb caught at 16 comes with four moves, so
# Flash replaces one of them. One that came with three (at 8) has a slot free for it.
def _volt_row(level, *moves):
    sp = "SPECIES_VOLTORB"
    return _SEC.as_played([{"move": "MOVE_FLASH", "species": sp, "by": "Voltorb", "how": "spare", "gave": None}],
                          [types.SimpleNamespace(species=sp, level=level, moves=list(moves))], 13)[0]
_volt = [_volt_row(16, "MOVE_SONIC_BOOM", "MOVE_TACKLE", "MOVE_FLASH"),
         _volt_row(8, "MOVE_CHARGE", "MOVE_TACKLE", "MOVE_FLASH")]
check("a field move taught to a Pokemon with four moves names the one it replaces",
      [(r["how"], r["gave"]) for r in _volt] == [("sacrifice", "Charge"), ("spare", None)],
      str([(r["how"], r["gave"]) for r in _volt]))

# A base form caught past its evolution level evolves at its next level-up, so it learns
# what it would have as itself until then (optimize.levelup_known).
def _late_evolver(base, evolved, caught, level, has, lacks):
    """Whether `evolved` at `level` has one move and not the other, its base caught at `caught`."""
    recs = {base: {"stage": 1, "source": "Route 1 (grass)", "levels": [caught, caught]},
            evolved: {"stage": 1, "source": "Evolve " + E.SPECIES[base]["name"]}}
    real = _O.TC.obtained_level
    _O.TC.obtained_level = lambda sp, _av: caught
    try: known = {E.MOVES[mv]["name"] for mv in _O.levelup_moveset(evolved, level, recs)}
    finally: _O.TC.obtained_level = real
    return has in known and lacks not in known, sorted(known)
_late = [_late_evolver("SPECIES_HORSEA", "SPECIES_SEADRA", 35, 37, "Agility", "Smokescreen"),
         _late_evolver("SPECIES_KOFFING", "SPECIES_WEEZING", 40, 42, "Explosion", "Self-Destruct"),
         _late_evolver("SPECIES_REMORAID", "SPECIES_OCTILLERY", 25, 30, "Aurora Beam", "Octazooka")]
check("a Pokemon caught past its evolution level evolves at its next level-up",
      all(ok for ok, _ in _late), str([k for ok, k in _late if not ok]))

# Koffing surfs in at 30-40 (Celadon), so one caught below the top can be a Weezing at 40.
# The solver no longer shows that (the guard on forms shown too early, below), but a form
# recorded as fielded at 40 had evolved by then, and at 42 it lacks Koffing's Explosion (41)
# until Weezing's own (44).
_shown = {E.MOVES[mv]["name"] for mv in _O.levelup_known(
    "SPECIES_WEEZING", 42, av, {"SPECIES_WEEZING": 40})}
check("a form already shown evolved learns nothing more as its base",
      "Explosion" not in _shown and "Sludge" in _shown, str(sorted(_shown)))

# The battle log and the moveset beside it are the same fight: every move the log
# has a Pokemon pick, including one it faints before using, is in the moves the
# section shows for it (sections.logged_moves keeps it there).
_off_log = []
for starter, per_stage in raw["sections"].items():
    for st, sec in per_stage.items():
        if not sec: continue
        _now = {t["species"]: {m["name"] for m in t["moves"]} for t in sec["team"]}
        _off_log += [(starter, int(st), f["enc"], x["by"], x["move"])
                     for f in sec.get("log", []) for x in f["steps"]
                     if x.get("bySpecies") in _now and x.get("move")
                     and x["move"] not in _now[x["bySpecies"]]]
check("every move a battle log picks is in that Pokemon's shown moveset",
      not _off_log, f"{len(_off_log)} picks, e.g. {_off_log[:2]}")

# ------------------------------------------------------------------ Teleport
# Teleport goes to the Center last healed at (SetWarpDestinationToLastHealLocation,
# src/overworld.c), from the open air only (Overworld_MapTypeAllowsTeleportAndFly), and
# somebody along has to know it. The route's heals are replayed here, and so are the ones the
# page adds at a leg's end (`endsAt`), which move the landing too.
import world as _WT
from build_graph import pretty_location as _WT_pretty
# The place is set by walking in, healed or not, and by a few maps that are no Center (both
# gyms with a pool or a quiz, the player's room): every map whose script says `setrespawn`.
_respawn = {}
for _m in _WT.R.maps():
    _p = os.path.join(_WT.R.REPO, "data", "maps", _m, "scripts.inc")
    _hit = re.search(r"setrespawn HEAL_LOCATION_(\w+)", open(_p).read()) if os.path.exists(_p) else None
    if _hit: _respawn[_m] = _hit.group(1).replace("_", "").lower()
_tele_bad, _tele_n, _tele_who = [], 0, []
_tele_rt, _at_heal, _stood = json.load(open(f"{OUT}/route.json"))["stages"], None, None
for _ts in _tele_rt:
    if bool(_ts.get("teleport")) != any(s.get("teleport") for s in _ts["steps"]): _tele_bad.append((_ts["stage"], "flag"))
    for s in _ts["steps"]:
        if s.get("teleport"):
            _tele_n += 1
            if s["teleport"].lower() != _at_heal: _tele_bad.append((_ts["stage"], s["what"], s["teleport"], "last healed at", _at_heal))
            if not _WT.is_outdoors(_stood) and "Step outside" not in (s.get("note") or ""): _tele_bad.append((_ts["stage"], "from inside", _stood))
            if s["path"][0][0] != s["teleport"]: _tele_bad.append((_ts["stage"], "drawn from", s["path"][0]))
            for _name, _sec in ((k, r[str(_ts["stage"])]) for k, r in secs.items() if r.get(str(_ts["stage"]))):
                _by = (_sec.get("teleport") or {}).get("by")
                _m = next((t for t in _sec["team"] if t["name"] == _by), None)
                if not _m or "Teleport" not in {x["name"] for x in _m["moves"]}: _tele_who.append((_name, _ts["stage"], _by))
                if any(l.get("endsAt") and _WT_pretty(s["teleport"]) not in str(l["endsAt"]) for l in _sec["legs"][:-1]):
                    _tele_bad.append((_name, _ts["stage"], "a leg heals somewhere else first"))
        for _p in s["path"]: _at_heal = _respawn.get(_p[0], _at_heal)
        if s["kind"] == "heal": _at_heal = s["map"].lower()
        _stood = s["path"][-1][0] if s["path"] else _stood
check("Teleport lands at the Center last walked into, from the open air", not _tele_bad and _tele_n > 0,
      f"{_tele_n} used, {_tele_bad[:4]}")
check("every run has somebody along that knows Teleport where the route uses it", not _tele_who, f"{len(_tele_who)}: {_tele_who[:4]}")

# No party may carry an HM field move before that HM is usable (the HM item and
# its badge in hand at the START of the stage). Fly is the subtle one: HM02 is
# picked up partway through stage 20 at the Route 16 house and answers no
# obstacle, so it's only reliably in hand from stage 21 and must not appear on
# the stage-20 party. The obstacle HMs are obtained before their puzzle in the
# same stage, so they're legal at their pickup stage.
_HM_MOVE_KEY = {"Fly": "FLY", "Cut": "CUT", "Surf": "SURF", "Strength": "STRENGTH",
                "Flash": "FLASH", "Rock Smash": "ROCK_SMASH", "Waterfall": "WATERFALL"}
# A badge gates an HM's field use, not its battle use, so a Pokemon that learns the
# move by its own level-up may carry it (src/data/pokemon/level_up_learnsets.h: Seaking
# learns Waterfall at 41). A copy only the HM can teach stays gated.
import optimize as _O
def _hm_too_early(sp, level, name, st):
    _hm = _HM_MOVE_KEY.get(name)
    return bool(_hm and st < P.HM_STAGE[_hm]
                and "MOVE_" + _hm not in _O.levelup_known(sp, level, av))
check("an HM move before its HM is allowed only by the Pokemon's own level-up",
      not _hm_too_early("SPECIES_SEAKING", 41, "Waterfall", 23)
      and _hm_too_early("SPECIES_SEAKING", 40, "Waterfall", 23)
      and _hm_too_early("SPECIES_LAPRAS", 41, "Waterfall", 23))
_hm_early = [(_sk, int(_st), _m["species"], _mv["name"])
             for _sk, _per in raw["sections"].items() for _st, _sec in _per.items() if _sec
             for _m in _sec.get("team", []) for _mv in _m.get("moves", [])
             if _hm_too_early(_m["species"], _m["level"], _mv.get("name"), int(_st))]
check("no party carries an HM move before that HM is usable",
      not _hm_early, str(_hm_early[:4]))

# ------------------------------------------------------------------ the core approach
# core.py: one fixed six per run, seated in every section once held, with a
# specialist or extra grinding only where the six alone could not clear.
import hms as HMG
import training_cost as TC
_core_bad, _core_left, _core_spec, _core_raise, _core_fall, _core_base = [], [], [], [], [], []
_route_hms = sorted({mv for st in P.STAGES if st["id"] <= P.ROUTE_MAX_STAGE
                     for mv in HMG.moves_here(st["id"])})
def _chain(sp):
    pre = {e["to"]: f for f, evs in E.EVOS.items() for e in evs}
    out = [sp]
    while out[0] in pre: out.insert(0, pre[out[0]])
    return out
# a six picked by hand from the League tab may lean on a helper for an HM (the
# section guards above still demand every obstacle HM on each party), so only
# the solver's own sixes must learn them all
_core_picked = {f"core{i}/{m}/{s}" for m, by in _core_raw.items()
                for s, opts in by.items() for i, o in enumerate(opts) if o.get("picked")}
for _sk, _team in CORE_TEAMS.items():
        _s = _sk.split("/")[-1]
        _roots = {C.line_root(t) for t in _team}
        if (len(_team) != 6 or C.starter_of(_team[0]) != _s
                or any(t in _birds for t in _team)
                or (_sk not in _core_picked
                    and not all(any(HMG.can_learn(f, mv) for t in _team for f in _chain(t))
                                for mv in _route_hms))):
            _core_bad.append(_sk)
        seen, prev_lv = set(), 0
        for _st in sorted(CORE_RUNS.get(_sk, {}), key=int):
            _sec = CORE_RUNS[_sk][_st]
            if not _sec or not _sec.get("team"): continue
            here = {C.line_root(NAME_TO_SPECIES[t["name"]]) for t in _sec["team"]}
            # a traded line over the badge obedience cap sits a section out
            # (core.over_obey_cap); any other absence is a dropped core line
            benched = set((_sec.get("approach") or {}).get("obeyBench", []))
            if seen - here - benched:
                _core_left.append((_sk, int(_st), sorted(seen - here - benched)))
            seen |= here & _roots
            ap = _sec.get("approach") or {}
            alone = ap.get("coreAlone", 0)
            core_here = [NAME_TO_SPECIES[t["name"]] for t in _sec["team"]
                         if C.line_root(NAME_TO_SPECIES[t["name"]]) in _roots]
            for sp in ap.get("specialists", []):
                carries = [h["move"] for h in _sec.get("hms", []) if h.get("species") == sp]
                # Teleport is needed like an HM where the route uses it (sections.assign_hms)
                if (_sec.get("teleport") or {}).get("species") == sp: carries.append("MOVE_TELEPORT")
                needed = any(not any(_SEC.field_can_learn(c, mv) for c in core_here) for mv in carries)
                if not alone and not needed:
                    _core_spec.append((_sk, int(_st), E.SPECIES[sp]["name"]))
            if _sec["level"] > ap.get("ledgerLevel", _sec["level"]) and not alone:
                _core_raise.append((_sk, int(_st)))
            # each line fights at the level its own XP reached (a newcomer: the
            # level it was caught at); grinding one above that is only for a
            # section the six couldn't clear. A shared level once billed five
            # members a grind to the leader's level every section.
            _led = ap.get("ledger") or {}
            for t in _sec["team"]:
                _r = C.line_root(NAME_TO_SPECIES[t["name"]])
                if _r not in _roots: continue
                _have = _led.get(_r, TC.obtained_level(NAME_TO_SPECIES[t["name"]], av))
                if t["level"] > _have and not alone:
                    _core_base.append((_sk, int(_st), t["name"], _have, t["level"]))
            if _sec["level"] < prev_lv: _core_fall.append((_sk, int(_st)))
            prev_lv = _sec["level"]
# LGMAX_APPROACHES="max" skips pass 3 (sections.py), so the core must exist only
# when it was asked for -- the same switch sections.py reads
_core_built = "core" in os.environ.get("LGMAX_APPROACHES", "max core").split()
check("each core is six lines: the starter's, no bird, every route HM learnable inside it "
      "(a hand-picked one may use helpers)",
      (bool(CORE_TEAMS) or not _core_built) and not _core_bad, str(_core_bad[:4]))
_core_n = collections.Counter("/".join(k.split("/")[1:]) for k in CORE_TEAMS)
check("every run offers at least two League-viable cores to choose from",
      not _core_built or (len(_core_n) == len(_raw_secs) * len(next(iter(_raw_secs.values())))
                          and min(_core_n.values()) >= 2),
      str(dict(_core_n)))
check("a core line, once in the party, stays in every later party",
      not _core_left, str(_core_left[:4]))
check("a specialist joins the core only where the six alone can't clear (or carry an HM)",
      not _core_spec, str(_core_spec[:4]))
check("the core grinds past its own experience only where it couldn't clear",
      not _core_raise, str(_core_raise[:4]))
check("the core's level never falls", not _core_fall, str(_core_fall[:4]))
check("a core line fights at its own XP's level, ground higher only where the six couldn't clear",
      not _core_base, str(_core_base[:4]))
# Where the six can't hold a field move yet, one helper keeps the job: a run
# must not rotate a new carrier in each section (Squirtle runs once cycled
# Raticate, Beedrill, Nidoking, Dugtrio through Cut, one line each).
_core_rot = []
for _sk, _team in CORE_TEAMS.items():
    _roots = {C.line_root(t) for t in _team}
    helper_lines, helped = set(), set()
    for _sec in CORE_RUNS[_sk].values():
        for h in (_sec or {}).get("hms", []):
            # a helper is a body brought in TO carry it (core.solve_core_run's
            # rule); a specialist fielded for a fight that already knows Cut is
            # not a rotated carrier
            if h.get("species") and C.line_root(h["species"]) not in _roots \
                    and h.get("how") in ("carrier", "swap"):
                helper_lines.add(C.line_root(h["species"])); helped.add(h["move"])
    if len(helper_lines) > len(helped):
        _core_rot.append((_sk, len(helper_lines), sorted(helped)))
check("a core run keeps one HM helper per field move it can't carry, not a new one each section",
      not _core_rot, str(_core_rot[:3]))

# Play each core run from HM02's section on, seat by seat, following only the party
# changes the guide shows (standin.py's `start` and `events`). Every flight needs a
# member that knows Fly, every fight its fighters, every wild patch its lead and every
# section its field-move carriers; the party never passes six and only changes at a PC.
_fly_avail = P.full_availability()
_fly_route = json.load(open(f"{OUT}/route.json"))["stages"]
_fly_hm02 = next((st["stage"], i) for st in _fly_route for i, s in enumerate(st["steps"])
                 if s["what"].startswith("HM02"))
_fly_pc = {(st["stage"], i): _SEC.pc_on_walk(s) for st in _fly_route for i, s in enumerate(st["steps"])}
def _fly_gives(step):
    """Lines a catch or gift stop hands over."""
    if step["kind"] == "catch": got = [str(x).split(" (")[0] for x in step.get("species") or []]
    elif step["kind"] == "event": got = [n for n in NAME_TO_SPECIES if n in step["what"].split(" (give ")[0]]
    else: got = []
    if step["map"] == "CinnabarIsland_PokemonLab_ExperimentRoom":
        got += [E.SPECIES[r]["name"] for r, a in _fly_avail.items() if a["kind"] == "fossil"]
    return {C.line_root(NAME_TO_SPECIES[n]) for n in got}
_fly_given = {}                                   # line -> first stop that hands it over
for _rst in _fly_route:
    for _i, _x in enumerate(_rst["steps"]):
        for _r in _fly_gives(_x): _fly_given.setdefault(_r, []).append((_rst["stage"], _i))
def _play_party(run):
    """Every way one core run's shown party instructions fail it, and its hops to walk."""
    run = {int(s): x for s, x in run.items() if x}
    bad, party, walked = [], None, []
    fielded = {}                                  # line -> first section it is on the team
    for s in sorted(run):
        for t in run[s]["team"]: fielded.setdefault(C.line_root(t["species"]), s)
    def held(r, at):
        """Is this line in the player's hands by now? A plan can field one before its gift."""
        new = [g for g in _fly_given.get(r, []) if g[0] == fielded.get(r, g[0])]
        return not new or new[0] <= at
    line = lambda n: C.line_root(NAME_TO_SPECIES[n])
    for rst in _fly_route:
        s, sec = rst["stage"], run.get(rst["stage"])
        if not sec or s < _fly_hm02[0]: continue
        plan = sec.get("standIn")
        team = {C.line_root(t["species"]) for t in sec["team"]}
        carry = {C.line_root(h["species"]) for h in sec.get("hms", []) if h.get("species")}
        own = next((C.line_root(h["species"]) for h in sec.get("hms", [])
                    if h["move"] == "MOVE_FLY" and h.get("species")), None)
        shown = plan and plan["start"] is not None
        if not shown:
            # the section shows its own party: nobody may still be in the PC for the bird
            # (one the section before didn't field waited there anyway: this one's own party change
            # takes it out, and playthrough.py plays that)
            _before = {C.line_root(t["species"]) for t in run[max(p for p in run if p < s)]["team"]}
            if party is not None and {r for r in team & _before if held(r, (s, -1))} - party:
                bad.append((s, "left in the PC", sorted(team - party)))
            party = None
        else:
            start = {line(n) for n in plan["start"]}
            if party not in (None, start): bad.append((s, "starts with", sorted(start ^ party)))
            if {line(n) for n in plan["away"]} != {r for r in team - start if held(r, (s, -1))}:
                bad.append((s, "away", plan["away"]))
            party = start
        bird = plan and plan["bird"] and line(plan["bird"]["name"])
        if bird and not HMG.can_learn(plan["bird"]["species"], "MOVE_FLY"): bad.append((s, "can't fly", bird))
        log = {_SEC.R.battle_key(e["id"].split(":")[-1]):
               {C.line_root(x["bySpecies"]) for x in e["steps"] if x.get("bySpecies")} for e in sec["log"]}
        leads = {w["map"]: line(w["lead"]) for w in sec.get("wildPlan", [])}
        todo, hops = list((plan or {}).get("events", [])), list((plan or {}).get("hops", []))
        for i, x in enumerate(rst["steps"]):
            at = (s, i)
            def needs(who, why):
                # a catch isn't in hand yet on the walk to it
                miss = {r for r in who if held(r, (s, i - 1) if why == "wild" else at)} - party if party is not None else ()
                if miss: bad.append((s, i, why, sorted(miss)))
            mine = [e for e in todo if e["i"] == i]
            todo = [e for e in todo if e["i"] != i]
            pc = _fly_pc[at]
            if x.get("fly"):
                if not (own and held(own, (s, i - 1))):
                    hop = hops.pop(0) if hops else None
                    if not hop or hop["to"] != x["fly"]: bad.append((s, i, "nobody flies", x["fly"]))
                    elif hop["ok"]:
                        if at <= _fly_hm02 or not any(g < at for g in _fly_given.get(bird, [])):
                            bad.append((s, i, "flies before it can", bird))
                        needs({bird}, "flight")
                    else: walked.append((s, i))
                else: needs({own}, "flight")
            elif pc: needs({leads[p[0]] for p in x["path"][:pc[1]] if p[0] in leads}, "wild")
            for e in (e for e in mine if e["how"] == "pc"):
                ins, outs = {line(n["name"]) for n in e["in"]}, {line(n) for n in e["out"]}
                if not pc or ins & party or outs - party or not all(held(r, (s, i - 1)) for r in ins):
                    bad.append((s, i, "can't swap", e))
                party = party - outs | ins
            needs({leads[p[0]] for p in x["path"][pc[1] if pc else 0:] if p[0] in leads}, "wild")
            for e in (e for e in mine if e["how"] != "pc"):
                got = {line(n["name"]) for n in e["in"]}
                if got - _fly_gives(x): bad.append((s, i, "not handed over here", e))
                if x.get("species") and not {n["name"] for n in e["in"]} <= {str(n).split(" (")[0] for n in x["species"]}:
                    bad.append((s, i, "not the name it is caught under", e))
                if e["how"] == "joins": party = party | got
                elif len(party) < 6: bad.append((s, i, "boxed with a seat free", e))
            needs(log.get(_SEC.R.battle_key(x["enc"].split(":")[-1]), set()) if x.get("enc") else (), "fight")
            needs(carry, "field move")
            needs({C.line_root(h["species"]) for k in ("earlyMoves", "walkMoves") for h in (sec.get(k) or {}).values()
                   if i in {u[0] for u in h["at"]}}, "field move")
            if party is not None and len(party) > 6: bad.append((s, i, "over six", sorted(party)))
        if todo or hops: bad.append((s, "never used", todo, hops))
    if party is not None and {r for r in team if held(r, (99, 0))} - party: bad.append((s, "left in the PC"))
    return bad, walked
_fly_bad, _fly_walked = [], []
for _sk, _run in CORE_RUNS.items():
    _b, _w = _play_party(_run)
    _fly_bad += [(_sk, *x) for x in _b]
    _fly_walked += [(_sk, *x) for x in _w]
check("following a core run's party changes, everyone needed is there and the party is never over six",
      not _fly_bad, f"{len(_fly_bad)}: {_fly_bad[:4]}")
_maps_dir = os.path.join(os.environ.get("LGMAX_POKEFIRERED", os.path.expanduser("~/pokefirered")), "data/maps")
def _has_center(town):
    """Is `town` a Pokémon Center, or a map with a door into one (its map.json warps)?"""
    path = os.path.join(_maps_dir, town.split("_PokemonCenter")[0] if "PokemonCenter" in town else town, "map.json")
    if "PokemonCenter" in town: return os.path.isdir(os.path.join(_maps_dir, town.split("_PokemonCenter")[0] + "_PokemonCenter_1F"))
    return os.path.exists(path) and any(w.get("dest_map", "").endswith("POKEMON_CENTER_1F")
                                        for w in json.load(open(path)).get("warp_events", []))
# A hop is walked only where the bird can't have a slot: all six have work between the
# last PC and the flight. One landing has no PC to change the party at: Pallet Town, whose
# fly spot is the player's house (no door of the town leads into a Pokémon Center, read
# here from the decompilation's own map.json; sections.pc_on_walk). There, and only
# there, the bird would ride on to the next PC, so the work up to that one counts too.
def _seat_free(run, s, i):
    busy, at = set(), [(st["stage"], n, x) for st in _fly_route for n, x in enumerate(st["steps"])]
    k = next(k for k, y in enumerate(at) if y[:2] == (s, i))
    def work(stage, n, x, lo, hi, fight):
        sec = run.get(str(stage)) or {}
        leads = {w["map"]: w["lead"] for w in sec.get("wildPlan", [])}
        out = {C.line_root(h["species"]) for h in sec.get("hms", []) if h.get("species")}
        out |= {C.line_root(NAME_TO_SPECIES[leads[p[0]]]) for p in x["path"][lo:hi] if p[0] in leads}
        if fight and x.get("enc"):
            out |= {C.line_root(y["bySpecies"]) for e in sec.get("log", []) for y in e["steps"] if y.get("bySpecies")
                    and _SEC.R.battle_key(e["id"].split(":")[-1]) == _SEC.R.battle_key(x["enc"].split(":")[-1])}
        return out
    for stage, n, x in reversed(at[:k]):
        pc = _fly_pc[stage, n]
        busy |= work(stage, n, x, pc[1] if pc else 0, None, True)
        if pc: break
    if not _fly_pc[s, i] and not _has_center(at[k][2]["fly"]):
        for stage, n, x in at[k:]:
            pc = _fly_pc[stage, n] if (stage, n) != (s, i) else None
            busy |= work(stage, n, x, 0, pc[1] if pc else None, not pc)
            if pc: break
    return len(busy) < 6
_fly_lazy = [(k, s, i) for k, s, i in _fly_walked if _seat_free(CORE_RUNS[k], s, i)]
check("a core run walks instead of flying only where its whole party is needed on the way",
      not _fly_lazy, str(_fly_lazy[:4]))

# The League level is the one the real-roll replays accept (core.league_replays):
# set from the typical run alone, most offered sixes won under 90% of replays.
import core as _K
_core_weak = [(k, (CORE_RUNS[k].get(str(_K.TAC.LEAGUE_STAGE)) or {}).get("clearRate"))
              for k in CORE_TEAMS
              if (CORE_RUNS[k].get(str(_K.TAC.LEAGUE_STAGE)) or {}).get("clearRate", 0)
              < _K.LEAGUE_RATE]
check("every offered core wins at least 90% of its League replays at the guide's level",
      not _core_weak, str(_core_weak[:4]))
# The six gain their levels fight by fight on the route (core.FightLevels), and each
# fight's log row says what level they go in at. Replayed here from the published run
# alone: start from the experience the section says it began with (never less than the
# last one left), add each grind at the fight it is billed before, and credit each
# trainer's XP as its fight ends to the lines in the party for it. Nobody may be shown
# going into a fight above the level that gives -- the fight was simulated at the level
# shown -- and nobody throws a level-up move in a fight it enters below that move's level.
_lv_low, _lv_gap, _lv_bill, _lv_move, _lv_none = [], [], [], [], []
for _sk, _team in CORE_TEAMS.items():
    _line = {C.line_root(t): t for t in _team}
    _end, _pool = {}, 0.0
    for _st in sorted(CORE_RUNS[_sk], key=int):
        _sec = CORE_RUNS[_sk][_st]
        if not _sec or not _sec.get("team"): continue
        ap = _sec.get("approach") or {}
        led = _K.CoreLedger(_team)
        led.exp = {_line[r]: x for r, x in (ap.get("exp") or {}).items()}
        led.pool = ap.get("pool", 0.0)
        _lv_gap += [(_sk, int(_st), E.SPECIES[t]["name"]) for t, x in _end.items()
                    if led.exp.get(t, 0) < x - 1e-6]
        if abs(led.pool - _pool) > 1e-6: _lv_gap.append((_sk, int(_st), "pool"))
        here = {t["name"]: t for t in _sec["team"] if C.line_root(t["species"]) in _line}
        tgt = {n: _line[C.line_root(t["species"])] for n, t in here.items()}
        _lv_low += [(_sk, int(_st), "start", n, led.level(tgt[n]), t["level"])
                    for n, t in here.items() if led.level(tgt[n]) != t["level"]]
        src = {n: {mv["name"]: mv["src"] for mv in t["moves"]} for n, t in here.items()}
        on_way = [b for b in _sec.get("training", []) if b.get("before")]
        placed = 0
        for l in _sec["log"]:
            if "levels" not in l:
                if (l["kind"] != "wild" and l["steps"]
                        and int(_st) != _K.TAC.LEAGUE_STAGE):
                    _lv_none.append((_sk, int(_st), l["enc"]))
                continue
            for b in on_way:
                if b["before"] != l["id"]: continue
                placed += 1
                if (b["name"] not in tgt or led.level(tgt[b["name"]]) != b["from"]
                        or b["to"] <= b["from"] or not ap.get("coreAlone")
                        or b["turns"] != round(TC.join_cost(b["species"], b["to"], b["from"], av), 1)):
                    _lv_bill.append((_sk, int(_st), l["enc"], b["name"], b["from"], b["to"]))
                else:
                    led.raise_to(tgt[b["name"]], b["to"])
            _lv_low += [(_sk, int(_st), l["enc"], n, led.level(tgt[n]), x)
                        for n, x in l["levels"].items() if n not in tgt or led.level(tgt[n]) < x]
            for x in l["steps"]:
                how = src.get(x.get("by"), {}).get(x.get("move"), "").split()
                if how[:1] == ["Lv"] and int(how[1]) > max(l["levels"].get(x["by"], 0),
                                                           here[x["by"]]["level"]):
                    _lv_move.append((_sk, int(_st), l["enc"], x["by"], x["move"]))
            for _sp, _xp in _K.fight_xp(l, {t["species"] for t in here.values()}, av).items():
                led.earn(_line[C.line_root(_sp)], _xp)
        if placed != len(on_way):
            _lv_bill.append((_sk, int(_st), "a grind on the way names no fight of the section"))
        _end, _pool = dict(led.exp), led.pool
# Nobody in a core run earns by being along: a level comes from being sent out, the Exp. Share
# (one holder, up, and only once the walk has it) or a grind on the page. And whoever fights
# outside the League is kept over field_bag.HP_FLOOR, by what the bag holds or a shop sells.
import candies as _CAN, field_bag as _FB, healing as _HL
_route_xp = json.load(open(f"{OUT}/route.json"))
_idle_xp, _share_bad, _low_bad, _bag_bad, _candy_bad, _leads, _low_n = [], [], [], [], [], 0, 0
_share_from = next((st["stage"] for st in _route_xp["stages"] for s in st["steps"] if "Exp. Share" in str(s.get("what"))), 99)
for _sk in CORE_TEAMS:
    _roots = {C.line_root(t) for t in CORE_TEAMS[_sk]}
    for _st, _sec in sorted(CORE_RUNS[_sk].items(), key=lambda q: int(q[0])):
        if not _sec or not _sec.get("team"): continue
        _six = {t["name"]: t["species"] for t in _sec["team"] if C.line_root(t["species"]) in _roots}
        _was, _paid, _can_have = {}, set(), None
        for l in _sec["log"]:
            if "levels" not in l: continue
            _ground = {b["name"] for b in _sec["training"] if b.get("before") == l["id"]}
            _idle_xp += [(_sk, _st, l["enc"], n, _was[n], lv) for n, lv in l["levels"].items()
                         if n in _was and lv > _was[n] and n not in _paid | _ground]
            _leads += sum(1 for x in l["steps"] if x.get("leadFor"))
            _idle_xp += [(_sk, _st, l["enc"], x["leadFor"], "leads and is not along") for x in l["steps"]
                         if x.get("leadFor") and x["leadFor"] not in l["levels"]]
            _h = l.get("expShare")
            if _h and (int(_st) <= _share_from or _h not in _six.values()): _share_bad.append((_sk, _st, l["enc"], _h))
            for n, lv in l["levels"].items():
                if lv > _was.get(n, 0): _was[n] = lv; _paid.discard(n)
            _paid |= {x.get("by") for x in l["steps"]} | {x.get("leadFor") for x in l["steps"]} | {
                n for n, sp in _six.items() if sp == _h}
        _low = [(l["enc"], x["by"], x["hpLeft"]) for l in _sec["log"] if l["kind"] not in ("wild", "scripted")
                for x in l["steps"] if x.get("by") and not x.get("selfKO") and x["hpLeft"] < 100 * _FB.HP_FLOOR - 1]
        if int(_st) != _K.TAC.LEAGUE_STAGE and _low:
            _low_n += len(_low)
            # one the solver could not keep up is counted, and the page's danger badge says so
            if not (_sec.get("bagUse") or {}).get("low") and not _sec["faints"]: _low_bad.append((_sk, _st, _low[:2]))
        if int(_st) == _K.TAC.LEAGUE_STAGE:
            _n = sum(b.get("candies", 0) for b in _sec["training"])
            if _n > _CAN.held(_route_xp["stages"]) or any(b.get("candies", 0) > b["to"] - b["from"] for b in _sec["training"]):
                _candy_bad.append((_sk, _n))
        elif any(b.get("candies") for b in _sec.get("training", [])): _candy_bad.append((_sk, _st))
    # the bag: nothing is used that the walk has not found by then or a shop reached before sells
    _held = collections.Counter()
    for st in _route_xp["stages"]:
        _sec = CORE_RUNS[_sk].get(str(st["stage"])) or {}
        _rows = [l for l in _sec.get("log", []) if l["kind"] not in ("wild", "scripted") and not l.get("catchOnly")]
        _on_sale = {i for i in _FB.TAC.buyable_by(_route_xp, st["stage"] - 1) if i in _HL.HP}
        _k = 0
        for s in st["steps"]:
            if s["kind"] == "trainer":
                l = _rows[_k] if _k < len(_rows) else {}; _k += 1
                for u in [*l.get("bagUse", ()), *l.get("ppUse", ())]:
                    if _held[u["item"]] > 0: _held[u["item"]] -= 1
                    elif u["item"] not in _on_sale: _bag_bad.append((_sk, st["stage"], l["enc"], u["what"]))
            else:
                _it = _HL.found(s) or (_FB._ETHER.get(s["what"]) if s["kind"] in ("item", "hidden") else None)
                if _it: _held[_it] += 1
check("nobody in a core run gains a level without being sent out, holding the Exp. Share or a grind",
      not _idle_xp and (not CORE_TEAMS or _leads > 0), f"{_leads} leads, {len(_idle_xp)}: {_idle_xp[:4]}")
check("the Exp. Share is held by one of the six, and only once the walk has it", not _share_bad, str(_share_bad[:4]))
check("outside the League nobody fights on under a quarter of their HP unless the plan says it could not be helped",
      not _low_bad, f"{_low_n} that could not, {len(_low_bad)}: {_low_bad[:4]}")
check("every Potion, Ether and Elixir a core run uses was found or on sale by then", not _bag_bad, f"{len(_bag_bad)}: {_bag_bad[:4]}")
check("Rare Candies are spent once each, on levels before the League", not _candy_bad, str(_candy_bad[:4]))
check("no core fight is entered below the level its simulated result assumed",
      not _lv_low, f"{len(_lv_low)}: {_lv_low[:4]}")
check("a core section starts with the experience the last one left",
      not _lv_gap, f"{len(_lv_gap)}: {_lv_gap[:4]}")
check("a grind on the way is billed from the level reached at its fight, only where the six couldn't clear",
      not _lv_bill, f"{len(_lv_bill)}: {_lv_bill[:4]}")
check("no core member throws a level-up move in a fight it enters below that move's level",
      not _lv_move, f"{len(_lv_move)}: {_lv_move[:4]}")
check("every route fight of a core run says what level the six go in at",
      not _lv_none, f"{len(_lv_none)}: {_lv_none[:4]}")
_want_picked = {(m, s): _K.picked_sixes(s, m == "yes") for m, by in _core_raw.items() for s in by}
_lost_picked = [(m, s, t) for (m, s), ts in _want_picked.items() for t in ts
                if t not in [o["team"] for o in _core_raw[m][s]]]
check("every hand-picked six made it into the guide", not _core_built or not _lost_picked,
      str(_lost_picked[:2]))

# Every line of an offered six earns its seat in the League it was picked for: a
# line never sent in there (or only by Explosion) still eats a sixth of the
# pooled XP and every grind bill (core.league_idle; a Weezing once rode along).
import tactics as TAC
_league_kinds_core = {"elite4", "champion"}
_core_idle = []
for _sk, _team in CORE_TEAMS.items():
    _lsec = CORE_RUNS[_sk].get(str(TAC.LEAGUE_STAGE)) or {}
    _hit = {C.line_root(s["bySpecies"]) for e in _lsec.get("log", [])
            if e.get("kind") in _league_kinds_core
            for s in e.get("steps", []) if s.get("landed") and not s.get("selfKO")}
    _idle = sorted(C.line_root(t) for t in _team if C.line_root(t) not in _hit)
    if _idle: _core_idle.append((_sk, _idle))
check("every line of an offered six lands a League KO (no passengers)",
      not _core_idle, str(_core_idle[:4]))

# ------------------------------------------------------------------ the League tab
# league_sets.py's sixes are a list the player picks a team from, so each must be
# one the game allows: six distinct lines, no starter but the one whose Champion
# it faces, one fossil and one Dojo prize, the Moon Stones the route holds, and
# no one-copy TM handed to more members than there are copies.
_lsp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data",
                    f"league_sets_{E.VERSION}.json")
if os.path.exists(_lsp):
    import tms as _TMS_L
    _sc = _TMS_L.scarce_moves(_TMS_L.extract())
    _name_to_move = {E.MOVES[m]["name"]: m for m in _sc if m in E.MOVES}
    _moon_evos = {"SPECIES_NIDOKING", "SPECIES_NIDOQUEEN", "SPECIES_CLEFABLE", "SPECIES_WIGGLYTUFF"}
    _moon_cap = sum(1 for st in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                           "data", "route.json")))["stages"]
                    if st["stage"] <= TAC.LEAGUE_STAGE
                    for s in st["steps"] if "Moon Stone" in str(s.get("what", ""))
                    and s.get("kind") in ("item", "hidden"))     # sections.moon_budget's count
    # The hand-picked sixes (league_picked.py) sit in the same tab, so the per-row
    # guards below hold for them too; the ranking ones are about the listing alone.
    import league_picked as _LP
    _lpj = json.load(open(_LP.out_path())) if os.path.exists(_LP.out_path()) else {"starters": {}}
    _ls_rows = [(_st, _r) for _st, _blk in json.load(open(_lsp))["starters"].items()
                for _r in _blk["sixes"] + _lpj["starters"].get(_st, [])]
    _ls_bad = []
    _ls_empty = [_st for _st, _blk in json.load(open(_lsp))["starters"].items() if not _blk["sixes"]]
    for _st, _r in _ls_rows:
        _six = _r["species"]
        _roots = [C.line_root(t) for t in _six]
        _groups = [g for g in (C.exclusive_group(t) for t in _six) if g and g != "starter"]
        _why = []
        if len(_six) != 6 or len(set(_roots)) != 6: _why.append("lines")
        if any(C.starter_of(t) not in (None, _st) for t in _six): _why.append("starter")
        if len(_groups) != len(set(_groups)): _why.append("exclusive")
        if sum(1 for t in _six if t in _moon_evos) > max(_moon_cap, 0): _why.append("moon")
        for _mv, _hs in (_r.get("tms") or {}).items():
            _c = _sc.get(_name_to_move.get(_mv), {}).get("copies")
            if _c is not None and len(_hs) > _c: _why.append(f"{_mv} x{len(_hs)}")
        if _why: _ls_bad.append((_st, _r["six"], _why))
    check("every League-tab six is legal (lines, starter, fossil/Dojo, Moon Stones, TM copies)",
          not _ls_bad and not _ls_empty, str((_ls_empty, _ls_bad[:3])))
    # The tab filters birds out ("none"), so every Champion must offer bird-free
    # sixes; ranking by screen level once let Moltres fill all of Squirtle's.
    _ls_birdonly = [_st for _st, _blk in json.load(open(_lsp))["starters"].items()
                    if _blk["sixes"] and all(_r.get("bird") for _r in _blk["sixes"])]
    check("every starter's League tab offers sixes without a legendary bird",
          not _ls_birdonly, str(_ls_birdonly))
    # The tab's moves panel reads each clearing run's team: six members, each with
    # its moves, and every foe it finished one the run really fought.
    _ls_nodetail = [(_st, _r["six"]) for _st, _r in _ls_rows if _r["clearLevel"]
                    and (len(_r.get("team", [])) != 6
                         or any(not 1 <= len(_m["moves"]) <= 4 for _m in _r["team"])
                         or not any(_b[3] == 1 for _m in _r["team"] for _b in _m["beats"]))]
    check("every League-tab six that clears carries its members' moves and finishes",
          not _ls_nodetail, str(_ls_nodetail[:3]))
    # Each member's level-up moves are ones a single Pokemon of that species holds at
    # the clear level (optimize.levelup_known); the rest are TMs or HMs it can learn.
    import build_graph as _BG
    _ls_mv = {m["name"]: k for k, m in E.MOVES.items()}
    def _ls_can(sp, mv, lv):
        return (mv in _O.levelup_known(sp, lv, av)
                or any(_BG.TMHM_MOVE.get("ITEM_" + t.split("_")[0]) == mv for t in E.TMHM.get(sp, [])))
    def _cant_hold(starters):
        return [(_st, _r["six"], _m["name"], _n) for _st, _rs in starters.items()
                for _r in _rs if _r["clearLevel"] for _m in _r.get("team", [])
                for _n, _u in _m["moves"] if not _ls_can(_m["species"], _ls_mv[_n], _r["clearLevel"])]
    _ls_cant = _cant_hold({_st: _blk["sixes"] for _st, _blk in json.load(open(_lsp))["starters"].items()})
    # A listing built by older code is checked once it is rerun (league_sets caches on its
    # inputs). Until then it passes only where this build chose to skip the League.
    import league_sets as _LS
    _ls_fresh = json.load(open(_lsp)).get("inputsHash") == _LS.inputs_hash()
    check("a League listing that carries this code's hash was made under its rules (a fight that ends with both sides down is a loss)",
          not _ls_fresh or json.load(open(_lsp)).get("rules") == _LS.RULES, "an older listing was kept")
    _ls_skipped = os.environ.get("LGMAX_LEAGUE") == "0"
    check("every League-tab member's moves are ones one Pokemon can hold at its level"
          + ("" if _ls_fresh else "  (League listing predates this code; rerun with #12)"),
          not _ls_cant if _ls_fresh else _ls_skipped,
          f"{len(_ls_cant)}: {_ls_cant[:3]}" if _ls_fresh else "stale listing, and the League was not skipped")
    # The picked sixes are measured on every build, so a stale listing excuses none of theirs.
    _pick_cant = _cant_hold(_lpj["starters"])
    check("every hand-picked member's moves are ones one Pokemon can hold at its level",
          not _pick_cant, f"{len(_pick_cant)}: {_pick_cant[:3]}")
    _ls_boom = [(_st, _r["six"], _m["name"], _mv, _u)
                for _st, _r in _ls_rows for _m in _r.get("team", [])
                for _mv, _u in _m["moves"] if _mv in _SELF_KO and _u > _m.get("fainted", 0) + 1e-6]
    check("no League-tab six uses Explosion / Self-Destruct more often than the user faints",
          not _ls_boom, str(_ls_boom[:3]))
    # "Clears at" is the lowest level that wins league_sets.CLEAR_RATE of the
    # real-roll replays; a row must say so, with the replays behind it
    import league_sets as _LS
    _ls_rate = [(_st, _r["six"], _r.get("clearRate"), _r.get("trials"))
                for _st, _r in _ls_rows if _r["clearLevel"]
                and (_r.get("clearRate", 0) < _LS.CLEAR_RATE * 100 - 0.5
                     or _r.get("trials") != _LS.TRIALS)]
    check("every League-tab clear level wins at least 90% of its real-roll replays",
          not _ls_rate, str(_ls_rate[:3]))
    # the clear chance must hold above a six's clear level (the level search
    # walks down from the median sim's level, so it assumes it), within the
    # replays' noise (ABOVE_SLACK)
    _ls_above = [(_st, _a[0], _a[1], _x[0], _x[2])
                 for _st, _blk in json.load(open(_lsp))["starters"].items()
                 for _a in _blk.get("aboveClear", []) for _x in _a[2] if not _x[1]]
    _ls_noabove = [_st for _st, _blk in json.load(open(_lsp))["starters"].items()
                   if any(_r["clearLevel"] for _r in _blk["sixes"]) and not _blk.get("aboveClear")]
    check("a League-tab six still wins its replays one and two levels above its clear level",
          not _ls_above and not _ls_noabove, str((_ls_noabove, _ls_above[:3])))
    # The tab shows, per yes/no filter combination (trades, must hold the starter,
    # birds), that combination's SHOW_PER_COMBO lowest clears (row "combos" bits).
    # Every shipped row is shown somewhere, only where its flags allow it, no
    # combination lists more than its quota, and none comes up empty.
    # The quota is the one the file was picked with, which a later edit may change;
    # files from before it was saved were picked with 100.
    _lsj = json.load(open(_lsp))
    _ls_quota = _lsj.get("showPerCombo", 100)
    _ls_combo = []
    for _st, _blk in json.load(open(_lsp))["starters"].items():
        for _i in _LS.COMBOS:
            _in = [_r for _r in _blk["sixes"] if _r.get("combos", 0) >> _i & 1]
            if not _in or len(_in) > _ls_quota:
                _ls_combo.append((_st, _i, len(_in)))
            _ls_combo += [(_st, _i, _r["six"]) for _r in _in
                          if not _r["clearLevel"] or not _LS.in_combo(_i, _r)]
        _ls_combo += [(_st, "unshown", _r["six"]) for _r in _blk["sixes"] if not _r.get("combos")]
    check(f"each League-tab filter combination lists at most {_ls_quota} clearing sixes it allows, and some",
          not _ls_combo, str(_ls_combo[:4]))
    # The above-clear replays vouch for levels the player reads, so they sample shown
    # rows; and the tab's "N sixes" counts every listing, not just the capped first one.
    # Files without showPerCombo were written before either rule.
    if "showPerCombo" in _lsj:
        _ls_report = []
        for _st, _blk in _lsj["starters"].items():
            _shown = [_r["six"] for _r in _blk["sixes"]]
            _ls_report += [(_st, "sampled but not shown", _a[0]) for _a in _blk["aboveClear"]
                           if _a[0] not in _shown]
            if _blk["listed"] != sum(_blk["countsByLevel"].values()) or _blk["listed"] < _blk["birdless"]:
                _ls_report.append((_st, "listed", _blk["listed"]))
        check("the League tab's replay sample is of shown sixes and its count covers every listing",
              not _ls_report, str(_ls_report[:3]))
    # A six the player picked from the tab (core.PICKED_SIXES) stays in it: a rerun once
    # ranked Squirtle's out while the core picker still offered it. Read from the payload,
    # where the page looks: one row each, clearing, under every filter it meets and no other.
    _ls_pay = json.load(open(f"{OUT}/payload.json"))
    _ls_pay = _ls_pay.get("byVersion", {}).get(E.VERSION, _ls_pay)      # after merge_versions.py
    _pl_pool = _ls_pay["pool"]
    _pick_bad = [] if _lpj.get("inputsHash") == _LP.inputs_hash() else ["league_picked.py needs a rerun"]
    for _st, _picks in _LP.picks_by_starter().items():
        if _st not in _ls_pay["leagueSets"]: continue     # LGMAX_LEAGUE_STARTERS left its tab out
        for _six, _modes in _picks.items():
            _names = {E.SPECIES[_t]["name"] for _t in _six}
            _rows = [_r for _r in _ls_pay["leagueSets"][_st]["rows"]
                     if {_pl_pool[_n] for _n in _r[0]} == _names]
            _want = _LP.combos_allowed(_LS.flags(_six, _st, av))
            if len(_rows) != 1 or not _rows[0][1] or _rows[0][11:] != [_want, _modes]:
                _pick_bad.append((_st, sorted(_names), len(_rows)))
    check("every hand-picked six is in its League tab, marked, under each filter it meets",
          not _pick_bad, str(_pick_bad[:3]))

# ------------------------------------------------------------------ walk order
# The completionist route decides the order battles happen in, and the
# section simulation must fight in exactly that order — the checklist, the
# maps and the PP ledger all have to describe the same line.
import route_order as RO
tiles = RO.trainer_tiles()
_routej = json.load(open(f"{OUT}/route.json"))
# name -> (section, map) of the catch stop that first lists it
_route_got = {}
for _st in _routej["stages"]:
    for _x in _st["steps"]:
        if _x["kind"] == "catch":
            for _n in _x.get("species") or []:
                _route_got.setdefault(str(_n).split(" (")[0], (_st["stage"], _x["map"]))
_rt_keys = {}
for st in _routej["stages"]:
    _rt_keys[st["stage"]] = [RO.battle_key((s.get("enc") or "").split(":")[-1])
                             for s in st["steps"] if s["kind"] == "trainer"]
_graph_tmp = json.load(open(f"{OUT}/encounters.json"))
_const_by_id = {e["id"]: e.get("trainerConst", "") for e in _graph_tmp}
out_of_line = []
for starter, per_stage in raw["sections"].items():
    for st, sec in per_stage.items():
        if not sec: continue
        # wild rows are ambient; scripted one-offs (the Ghost Marowak) are paired
        # to their own route stop by map, not by trainer-order position -- both
        # sit outside the trainer sequence this guard checks
        seq = [RO.battle_key(_const_by_id.get(l["id"], ""))
               for l in sec["log"] if l["kind"] not in ("wild", "scripted")]
        if seq != _rt_keys.get(int(st), seq):
            out_of_line.append((starter, int(st)))
check("every section fights in the route's exact order",
      not out_of_line, str(out_of_line[:5]))

check("every trainer the model orders has a real tile on a real map",
      len(tiles) > 400, f"only {len(tiles)} placed")

# ------------------------------------------------------------------ the route
# The completionist walk: every stop exactly once, in one continuous line,
# never before its stage, always in straight tile runs.
routej = json.load(open(f"{OUT}/route.json"))
import tour as TOUR
route_nodes = TOUR.harvest()

# A section that ends on an ordinary trainer ends on the one the walk out passes
# last (tour.exit_anchor). Viridian Forest once ended on Bug Catcher Rick, the first
# trainer inside the south door (data/maps/ViridianForest/map.json: Rick 47,45 by the
# way in, Sammy 7,22 by the north gate at 5,9): the walk fought Sammy first, came back
# for Rick, and the next section crossed the whole forest again, 201 steps to Pewter.
_forest = [s["what"] for s in routej["stages"][3]["steps"]
           if s["kind"] == "trainer" and s["map"] == "ViridianForest"]
_out = sum(1 for p in routej["stages"][4]["steps"][0]["path"] if p[0] == "ViridianForest")
check("Viridian Forest is walked once: Rick by the way in first, Sammy by the way out last",
      _forest and (_forest[0], _forest[-1]) == ("Bug Catcher Rick", "Bug Catcher Sammy") and _out <= 4,
      f"{_forest}, {_out} forest corners on the way to Pewter")
check("the route leaves nothing uncollected", not routej.get("left"),
      str(routej.get("left", [])[:4]))

want = collections.Counter((n["kind"], n["what"], n["map"]) for n in route_nodes)
got = collections.Counter()
for st in routej["stages"]:
    for s in st["steps"]:
        if s["kind"] == "heal": continue    # deliberate Center detours, not harvest nodes
        got[(s["kind"], s["what"], s["map"])] += 1
check("the route visits every stop exactly once", want == got,
      str(list(((want - got) + (got - want)).items())[:3]))

# A stage that opens with fights owed heals first when a Center is a short detour
# (tour.insert_heal). The detour used to be dropped without a word when the leg from
# the Center could not be drawn -- the Route 22 rival ran straight into Viridian
# Forest, and Nugget Bridge into the Cerulean Gym. Ask the finished route again:
# any detour heal_detour still finds is a heal the walk lost. A stage gets one such
# stop at most, so one that already heals before its first trainer has had its turn
# (a catch between that Center and the trainer doesn't earn a second trip).
def _heals_first(steps):
    kinds = [s["kind"] for s in steps]
    return "heal" in kinds[:kinds.index("trainer")] if "trainer" in kinds else False
_lost, _fought = [], False
for st in routej["stages"]:
    _d = None if _heals_first(st["steps"]) else \
        TOUR.heal_detour(st["steps"], st["stage"], tuple(st["startsAt"]), _fought, saved=True)
    if _d: _lost.append((st["stage"], _d[0], _d[2][0]))
    for s in st["steps"]:
        if TOUR._passes_heal(s): _fought = False
        if s["kind"] in ("trainer", "catch"): _fought = True
check("no stage skips a Pokémon Center a short detour away with fights owed",
      not _lost, str(_lost[:4]))

# The Route 12/16 Leftovers sits on the exact tile the Snorlax blocks (both
# underfoot, same coords in the decomp), so it can only be dug up after that
# Snorlax is woken and beaten -- the route must order it after, never before.
_bad_snorlax = []
for st in routej["stages"]:
    steps = st["steps"]
    snor = next((i for i, s in enumerate(steps) if "Snorlax" in str(s.get("what", ""))), None)
    left = next((i for i, s in enumerate(steps) if str(s.get("what", "")) == "Leftovers"), None)
    if snor is not None and left is not None and left < snor:
        _bad_snorlax.append(st["stage"])
check("the Leftovers is collected after the Snorlax that blocks it",
      not _bad_snorlax, f"stages {_bad_snorlax}")

# Silph Co is one climb to a boss: you take the tower floor by floor, beat Giovanni
# on 11F, and only once he flees does the freed Silph president hand over the Master
# Ball (SilphCo_11F scripts.inc) -- so the ball can't be taken before the fight. The
# walk must not clear the building, fly off to this stage's far Cerulean/Route
# cluster, and ride back up for the boss. Between the first and last Silph Co stop
# nothing foreign may be done -- only Silph stops and a pre-boss heal -- and the
# Master Ball comes after Giovanni, never before. Mr. Psychic's TM29 (Psychic) is a
# Saffron house open on arrival; it must be grabbed before the climb so this stage's
# team can legally carry the move it hands out (the moveset planner is stage-granular).
_silph_detour, _ball_early, _tm_late = [], [], []
for st in routej["stages"]:
    steps = st["steps"]
    sidx = [i for i, s in enumerate(steps) if str(s.get("map", "")).startswith("SilphCo")]
    if not sidx:
        continue
    lo, hi = sidx[0], sidx[-1]
    for i in range(lo, hi + 1):
        s = steps[i]
        if not str(s.get("map", "")).startswith("SilphCo") and s["kind"] != "heal":
            _silph_detour.append((st["stage"], s.get("what")))
    gio = next((i for i, s in enumerate(steps) if str(s.get("what", "")) == "Boss Giovanni"), None)
    ball = next((i for i, s in enumerate(steps)
                 if str(s.get("what", "")) == "Master Ball from the President"), None)
    if gio is not None and ball is not None and ball < gio:
        _ball_early.append(st["stage"])
    tm = next((i for i, s in enumerate(steps)
               if str(s.get("what", "")) == "TM29 Psychic from Mr. Psychic"), None)
    if tm is not None and tm > lo:
        _tm_late.append(st["stage"])
check("Silph Co is cleared in one visit, no detour mid-climb",
      not _silph_detour, str(_silph_detour[:4]))
check("the Silph Co Master Ball is taken only after Giovanni is beaten",
      not _ball_early, f"stages {_ball_early}")
check("Mr. Psychic's TM29 is grabbed before the Silph Co climb that uses it",
      not _tm_late, f"stages {_tm_late}")

# Beating a gym leader flags every other trainer in that gym as defeated
# (set_gym_trainers -> settrainerflag for each, data/scripts/set_gym_trainers.inc),
# so a junior skipped before the leader can never be fought. To battle everyone, the
# leader must be the LAST trainer in its gym. (Silph Co's Giovanni removeobjects only
# the two grunts beside him and is fought last anyway; the Rocket Hideout grunts
# survive until the Viridian Gym sets FLAG_HIDE_MISC_KANTO_ROCKETS, long after it.)
_gym_leader_early = []
for st in routej["stages"]:
    bymap = {}
    for s in st["steps"]:
        if s["kind"] == "trainer" and str(s.get("map", "")).endswith("_Gym"):
            bymap.setdefault(s["map"], []).append(str(s.get("what", "")))
    for gym, ws in bymap.items():
        lead = [j for j, w in enumerate(ws) if w.startswith(("Leader ", "Boss "))]
        if lead and max(lead) != len(ws) - 1:
            _gym_leader_early.append((st["stage"], gym, ws[max(lead) + 1:]))
check("every gym leader is fought last in its gym", not _gym_leader_early,
      str(_gym_leader_early[:3]))

# A hidden/underfoot item on a trainer's exact tile (the Macho Brace under Viridian's
# Giovanni, hidden_item ITEM_MACHO_BRACE at his (2,2)) is pinned under the body until
# that trainer removeobjects on defeat -- so it must be collected AFTER the fight, not
# before (a playthrough caught it taken first). Within each stage, an item co-located
# with a trainer must come later in the step order.
_item_before_trainer = []
for st in routej["stages"]:
    tpos = {(s["map"], tuple(s["at"])): i for i, s in enumerate(st["steps"])
            if s["kind"] == "trainer"}
    for i, s in enumerate(st["steps"]):
        if s["kind"] in ("item", "hidden"):
            ti = tpos.get((s["map"], tuple(s["at"])))
            if ti is not None and ti > i:
                _item_before_trainer.append((st["stage"], s["what"], s["at"]))
check("an item under a trainer is taken after that trainer is beaten",
      not _item_before_trainer, str(_item_before_trainer[:4]))

# The Route 22 rival is a coord-trigger scene across the route's Viridian mouth, so the
# walk sets it off the moment it steps onto Route 22 -- before any Route 22/23 errand.
# The guide must therefore list the fight ahead of any stop whose path crosses that
# trigger line (a playthrough hit the battle at node 2 with it ordered last).
_r22_trig = {(c.get("x"), c.get("y"))
             for c in WORLD.R.maps().get("Route22", {}).get("coord_events", [])
             if "Rival" in (c.get("script") or "")}
def _crosses_r22(step, tiles):
    prev = None
    for m, x, y in step.get("path", []):
        if m == "Route22":
            if prev and prev[0] == "Route22":
                n = max(abs(x - prev[1]), abs(y - prev[2]), 1)
                for t in range(n + 1):
                    if (round(prev[1] + (x - prev[1]) * t / n),
                            round(prev[2] + (y - prev[2]) * t / n)) in tiles:
                        return True
            elif (x, y) in tiles:
                return True
        prev = (m, x, y)
    return False
_rival_late = []
for st in routej["stages"]:
    steps = st["steps"]
    ri = next((i for i, s in enumerate(steps)
               if "RIVAL_ROUTE22" in str(s.get("enc", ""))), None)
    if ri is None:
        continue
    if any(_crosses_r22(steps[i], _r22_trig) for i in range(ri)):
        _rival_late.append(st["stage"])
check("the Route 22 rival is fought where its trigger fires, not after its errands",
      not _rival_late, f"stages {_rival_late}")

# A one-off legendary (Zapdos, Articuno, Moltres, Mewtwo) may only sit on a stage's
# recommended team if the route has already caught it when that stage's fighting
# starts -- otherwise the guide fields a Pokémon not yet in the bag. The route catches
# each at a fixed spot; require that spot to precede the stage's first battle wherever
# the stage also fields the legendary. (The catch stays reachability-gated by tour; this
# only pins its order within the stage.)
_LEGENDS = {"Zapdos", "Articuno", "Moltres", "Mewtwo"}
# route step index where each legendary is caught, by stage
_caught_at = {}
for st in routej["stages"]:
    for i, s in enumerate(st["steps"]):
        w = str(s.get("what", ""))
        for L in _LEGENDS:
            if f"Catch {L}" in w:
                _caught_at[(L, st["stage"])] = i
_legend_early = []
for sk, per_stage in secs.items():
    for stg, sec in per_stage.items():
        if not sec:
            continue
        team = {t["name"] for t in sec.get("team", [])}
        st = next((x for x in routej["stages"] if x["stage"] == int(stg)), None)
        if not st:
            continue
        ft = next((i for i, s in enumerate(st["steps"]) if s["kind"] == "trainer"), None)
        if ft is None:
            continue
        for L in _LEGENDS & team:
            cp = _caught_at.get((L, int(stg)))
            if cp is not None and cp > ft:
                _legend_early.append((sk, int(stg), L))
check("no stage fields a legendary caught after that stage's first battle",
      not _legend_early, str(_legend_early[:4]))

# A rock or stump sitting on surfable water keeps collision 1 while its behavior still
# reads as water; the walk must surf AROUND it, never through. Replay every drawn path
# and flag any tile it crosses that is collision-1 AND a surfable behavior (the exact
# rock-on-water class -- surf-mount/dive transitions are collision-1 but not surfable,
# so they're excluded and don't false-flag).
_rock_cross = []
_grid_cache = {}
def _gridc(m):
    if m not in _grid_cache:
        try: _grid_cache[m] = WORLD.grid(m)
        except Exception: _grid_cache[m] = None
    return _grid_cache[m]
for st in routej["stages"]:
    for s in st["steps"]:
        path = s.get("path") or []
        for j in range(len(path) - 1):
            (m0, x0, y0), (m1, x1, y1) = path[j], path[j + 1]
            if m0 != m1:
                continue
            g = _gridc(m0)
            if g is None:
                continue
            n = max(abs(x1 - x0), abs(y1 - y0), 1)
            for t in range(n + 1):
                x = round(x0 + (x1 - x0) * t / n); y = round(y0 + (y1 - y0) * t / n)
                if g.inb(x, y) and g.c(x, y) == 1 and g.b(x, y) in WORLD.SURFABLE:
                    _rock_cross.append((st["stage"], m0, x, y))
                    break
check("the walk never surfs through a rock (collision-1 water tile)",
      not _rock_cross, str(_rock_cross[:4]))

# Seafoam Islands' currents only still once you push its Strength boulders into the
# B3F holes (scripts.inc: FLAG_STOPPED_SEAFOAM_B3F_CURRENT at NUM_BOULDERS_PRESENT==2).
# The cascade is done per floor (1F -> B1F -> B2F) on the way down, and the walk routes
# the stilled layout, so EVERY boulder-push stop must land before anything on B3F/B4F --
# otherwise the guide rides a current it never stopped, straight back out, and can't
# reach Articuno.
_seafoam_bad = []
for st in routej["stages"]:
    steps = st["steps"]
    pushes = [i for i, s in enumerate(steps)
              if "boulders into the holes" in str(s.get("what", ""))
              and str(s.get("map", "")).startswith("SeafoamIslands")]
    deep = next((i for i, s in enumerate(steps)
                 if str(s.get("map", "")) in ("SeafoamIslands_B3F", "SeafoamIslands_B4F")
                 and i not in pushes), None)
    if deep is not None and (not pushes or max(pushes) > deep):
        _seafoam_bad.append(st["stage"])
check("Seafoam's boulders are pushed before the walk rides down to B3F/B4F",
      not _seafoam_bad, f"stages {_seafoam_bad}")

# Mt Ember's Fire Stone and its Summit Path climb are walled off by plain Strength
# boulders you shove aside (no holes/switches). boulders.mt_ember_steps solves the
# shove from the map geometry; the route must carry that solve and draw it, so the
# walk never silently glides through a boulder it never tells you to move -- a
# playthrough caught the Fire Stone reached with no push narrated.
import boulders as _BLD_V
_me_phrases, _me_paths = _BLD_V.mt_ember_steps()
_me_stops = [s for st in routej["stages"] for s in st["steps"]
             if str(s.get("map", "")) == "MtEmber_Exterior" and s.get("boulderPaths")]
check("Mt Ember's Strength-boulder shove is solved and drawn on the route",
      bool(_me_paths) and any(len(s["boulderPaths"]) == len(_me_paths)
                              for s in _me_stops),
      f"solved_paths={len(_me_paths)} drawn_stops={len(_me_stops)}")

# Victory Road's barriers open ONLY when a Strength boulder is pushed onto each floor
# switch (MB_STRENGTH_BUTTON -> HandleBoulderActivateVictoryRoadSwitch; a player step
# never fires it -- the coord event's trigger value, 99, is one nothing sets). The model
# must (a) gate every barrier closed, not read it as always-open; (b) solve the boulder
# push for every switch (2F's second via the 3F cascade); (c) draw them, plus the 1F
# two-item fork; and (d) NEVER draw a walk THROUGH a Strength boulder -- a playthrough
# caught the 2F Guard Spec leg routed up a dead-end column onto a boulder that only jams.
import world as _W_V
_vr_barriers = _BLD_V.victory_barriers()
_vr_switch = _BLD_V.victory_switch_steps()
_n_barriers = sum(len(m) for m in _vr_barriers.values())
_n_solved = sum(len(steps) for _fl, steps in _vr_switch)
_unsolved = [(fl, sw) for fl, steps in _vr_switch
             for (_b, sw, _barr, runs, _traj, _casc) in steps if not runs]
check("Victory Road: a boulder push is solved for every floor switch",
      _n_barriers > 0 and _n_solved == _n_barriers and not _unsolved,
      f"solved={_n_solved} barriers={_n_barriers} unsolved={_unsolved}")

# gated closed, not always-open
_vr_gate_bad = []
for _fl in _W_V._VR_FLOORS:
    _g = _W_V.grid(_fl)
    for _t in _W_V._vr_barrier_tiles(_fl):
        if _t in _g.scripted_open or _t not in _g.barrier_gates:
            _vr_gate_bad.append((_fl, _t))
check("Victory Road's rock barriers are gated closed, not read as always-open",
      not _vr_gate_bad and any(_W_V._vr_barrier_tiles(f) for f in _W_V._VR_FLOORS),
      f"bad={_vr_gate_bad}")

# every switch push, the 3F->2F cascade, and the 1F fork are DRAWN on the route
_vr_cascades = sum(1 for _fl, steps in _vr_switch
                   for (*_r, _casc) in steps if _casc)
_vr_fork_paths = [flat for _fl, _sw, forks in _BLD_V.victory_steps()
                  for _b, picks in forks for _n, _t, _r, flat in picks]
_vr_expect = _n_solved + _vr_cascades + len(_vr_fork_paths)
_vr_drawn = sum(len(s["boulderPaths"]) for st in routej["stages"] for s in st["steps"]
                if str(s.get("map", "")) in _W_V._VR_FLOORS and s.get("boulderPaths"))
check("Victory Road's switch pushes, cascade and 1F fork are all drawn on the route",
      len(_vr_fork_paths) == 2 and _vr_expect > 0 and _vr_drawn == _vr_expect,
      f"drawn={_vr_drawn} expected={_vr_expect} (switch={_n_solved} "
      f"cascade={_vr_cascades} fork={len(_vr_fork_paths)})")

# no drawn WALK threads a Strength boulder (expand the corner path to tiles and check)
def _vr_path_tiles(path):
    # Expand a corner path to tiles. Same-map segments are axis-aligned grid runs; a
    # non-aligned pair (map change, or a non-straight corner) is left as its endpoints,
    # never stepped (stepping a diagonal would never land on the end -> infinite loop).
    out = []
    for (ma, ax, ay), (mb, bx, by) in zip(path, path[1:]):
        out.append((ma, ax, ay))
        if ma != mb or (ax != bx and ay != by):
            continue
        dx = (bx > ax) - (bx < ax); dy = (by > ay) - (by < ay)
        x, y = ax, ay
        while (x, y) != (bx, by):
            x += dx; y += dy; out.append((ma, x, y))
    if path:
        out.append(tuple(path[-1]))
    return out
_vr_walls = _W_V._vr_draw_walls()
_vr_through = []
for st in routej["stages"]:
    for s in st["steps"]:
        for t in _vr_path_tiles([tuple(p) for p in s.get("path", [])]):
            if t in _vr_walls:
                _vr_through.append((s.get("what"), t))
check("No Victory Road walk is drawn through a Strength boulder (the dead-end trap)",
      not _vr_through, f"through={_vr_through[:5]}")

prev_end, disc = None, []
for st in routej["stages"]:
    if prev_end is not None and st["startsAt"] != prev_end:
        disc.append(st["stage"])
    prev_end = st["endsAt"]
check("the route is one continuous walk", not disc, str(disc[:5]))

# Fly and Teleport only work in the open air. You may launch from a building that
# opens straight onto it -- step out the door, then fly (WORLD.fly_origin, e.g. the
# Safari Zone's Secret House onto the outdoor West area) -- but never from a
# multi-floor interior or an escapable dungeon, where the route Digs or Escape-Ropes
# out instead. A hop departs from where you were standing, i.e. the previous stop's
# tile.
import world as WORLD
_indoor_hop, _bad_dig, _bad_digland, _sevii_fly = [], [], [], []
_way_in, _south = None, False
for st in routej["stages"]:
    _pe = st["startsAt"]
    for s in st["steps"]:
        # Fly is unavailable on the Sevii Islands -- no Fly/Teleport/Dig-then-Fly may
        # launch from one, you ride the Seagallop ferry back to Kanto.
        if (s.get("fly") or s.get("teleport") or s.get("digFly")) \
                and _pe and WORLD.is_sevii(_pe[0]):
            _sevii_fly.append((st["stage"], _pe[0], s["what"]))
        # A digFly hop Escape-Ropes out of the cave first and launches Fly from the
        # mouth (open air), so it is vetted like a Dig (a valid single mouth) rather
        # than like a Fly (a fly-origin departure tile).
        if s.get("digFly"):
            if _pe and not WORLD.escapable_to_air(_pe):
                _bad_dig.append((st["stage"], _pe[0], s["what"]))
            # and it may only Fly back to a town cleared in an EARLIER stage (one you
            # have surely visited), never one whose content is this very stage -- that
            # would be a first-visit-by-Fly (flying into the Elite Four from inside
            # Victory Road, before ever reaching Indigo Plateau).
            land = s.get("fly")
            if isinstance(land, str) and not ((WORLD.content_stage(land) or 0) < st["stage"]):
                _bad_digland.append((st["stage"], land, s["what"]))
        elif (s.get("fly") or s.get("teleport")) and _pe and not WORLD.fly_origin(_pe[0]):
            _indoor_hop.append((st["stage"], _pe[0], s["what"]))
        # Dig / Escape Rope is the inverse: it only works INSIDE a cave or building that
        # can be escaped (allow_escaping), and comes out at the last door the walk went in
        # by from the open air (UpdateEscapeWarp, src/overworld.c), replayed here from the
        # drawn walks: below a door, or on its tile if walked in facing down.
        if s.get("dig") and _pe and (not WORLD.R.maps()[_pe[0]].get("allow_escaping") or st["stage"] < 9
                                     or s["path"][0] != _way_in or s["dig"] != _way_in[0]):
            _bad_dig.append((st["stage"], _pe[0], s["what"], s["path"][0], _way_in))
        for _a, _b in zip(s["path"], s["path"][1:]):
            if _a[0] == _b[0]: _south = _b[2] > _a[2]; continue
            _outside = [WORLD.R.maps()[_m]["map_type"] in ("MAP_TYPE_ROUTE", "MAP_TYPE_TOWN", "MAP_TYPE_CITY") for _m in (_a[0], _b[0])]
            if _b[0] == "ThreeIsland_BerryForest": _way_in = ["ThreeIsland_BondBridge", 12, 6]     # its scripts.inc
            elif _outside == [True, False] and _a[0] != "ViridianForest":
                _way_in = [_a[0], _a[1], _a[2] + (tuple(_a[1:]) in WORLD.grid(_a[0]).warp_tiles and not _south)]
            _south = False
        if s["path"]: _pe = s.get("warpTo") or s["path"][-1]
check("the walk never Flies or Teleports out of a cave or building",
      not _indoor_hop, str(_indoor_hop[:4]))
check("the walk never Flies off the Sevii Islands (ferry only)",
      not _sevii_fly, str(_sevii_fly[:4]))
check("every Dig or Escape Rope sets off where it can be used and comes out at the door walked in by",
      not _bad_dig, str(_bad_dig[:4]))
check("Dig-then-Fly only returns to a town cleared in an earlier stage",
      not _bad_digland, str(_bad_digland[:4]))

# A fall-warp hole (the Pokemon Mansion's floor holes) is strictly one-way DOWN:
# you can step onto it and drop, but nothing can warp you UP onto it. In a path a
# warp shows as two consecutive tiles on different maps; flag any whose arrival
# tile is a fall hole (that would be climbing up through a hole you can only fall
# through).
_up_hole = []
for st in routej["stages"]:
    for s in st["steps"]:
        p = s["path"]
        for (ma, xa, ya), (mb, xb, yb) in zip(p, p[1:]):
            if mb != ma and WORLD.grid(mb).b(xb, yb) == WORLD.MB_FALL_WARP:
                _up_hole.append((st["stage"], mb, (xb, yb), s["what"]))
check("the walk never warps up onto a one-way fall hole",
      not _up_hole, str(_up_hole[:4]))

# Pokémon Mansion secret switch: one global flag toggles barriers<->floor across
# all four floors (world models the pressed config as ~pressed variant maps, flipped
# at a statue). Walk the Mansion tracking that flag -- it enters unpressed (state 0)
# -- flipping as the walk reaches each recorded press tile (step["presses"]), and
# require every tile to be floor in the switch state it has pressed into. Catches any
# path that strolls through a barrier the switch hasn't opened.
_m_reset = {f: WORLD.grid(f).coll for f in WORLD.MANSION_FLOORS}
_m_pressed = {f: WORLD.grid(WORLD.pressed_map(f)).coll for f in WORLD.MANSION_FLOORS}
_m_state, _m_bad = 0, []
for st in routej["stages"]:
    for s in st["steps"]:
        cs = s["path"]
        presses = {tuple(p) for p in s.get("presses", [])}
        tiles = [tuple(cs[0])] if cs else []
        for (ma, xa, ya), (mb, xb, yb) in zip(cs, cs[1:]):
            if ma != mb:                       # a warp jump between floors
                tiles.append((mb, xb, yb)); continue
            dx, dy = (xb > xa) - (xb < xa), (yb > ya) - (yb < ya)
            if dx and dy: continue              # non-orthogonal corner (shouldn't happen)
            cx, cy = xa, ya
            for _ in range(400):
                if (cx, cy) == (xb, yb): break
                cx += dx; cy += dy; tiles.append((ma, cx, cy))
        for (m, x, y) in tiles:
            if m in WORLD.MANSION_FLOORS:
                g = WORLD.grid(m)
                if (x, y) not in g.warp_tiles \
                        and (_m_pressed if _m_state else _m_reset)[m][y * g.w + x] != 0:
                    _m_bad.append((st["stage"], m, (x, y), f"state{_m_state}", s["what"]))
            if (x, y) in presses:
                _m_state ^= 1
check("the Mansion walk stays on floor for the switch state it has pressed into",
      not _m_bad, str(_m_bad[:4]))

# HM06 Rock Smash is picked up partway through stage 28 (the Ember Spa), so no rock
# may be broken before that stop is reached. Walk the whole route in order, flipping
# a flag on at the Ember Spa, and flag any Rock Smash rock tile the path crosses
# while it's still off.
_have_rs, _rs_bad = False, []
for st in routej["stages"]:
    for s in st["steps"]:
        if not _have_rs:
            for m, x, y in s["path"]:
                g = WORLD.grid(m)
                if (x, y) in g.rock_smash:
                    _rs_bad.append((st["stage"], m, (x, y), s["what"]))
                    break
        if str(s.get("what", "")).startswith("HM06 Rock Smash"):
            _have_rs = True
check("no Rock Smash rock is broken before HM06 is obtained",
      not _rs_bad, str(_rs_bad[:4]))

bad_tot = [st["stage"] for st in routej["stages"]
           if not (0 <= st["stepTotal"] < 10 ** 7)]
check("every stage's step total is finite", not bad_tot, str(bad_tot))

intrinsic = {}
for n in route_nodes:
    k = (n["kind"], n["what"], n["map"])
    intrinsic[k] = min(intrinsic.get(k, 99), TOUR.node_stage(n))
early = [(st["stage"], s["what"]) for st in routej["stages"]
         for s in st["steps"]
         if st["stage"] < intrinsic.get((s["kind"], s["what"], s["map"]), 0)]
check("no stop is routed before its stage", not early, str(early[:4]))

# Straight-run check. Exempt the maps where a single edge legitimately lands
# elsewhere: spin-floor slides bend (Rocket Hideout, the Five Island
# warehouse), and teleporter pads (Sabrina's gym, the Silph Co. pads) are
# same-map warps. Spin floors are detected from the tiles themselves.
import world as WORLD
def _bendy(m):
    if m == "SaffronCity_Gym" or m.startswith("SilphCo_"): return True
    try:
        return any(b in WORLD.MB_SPIN for b in WORLD.grid(m).beh)
    except Exception:
        return False
diag = []
for st in routej["stages"]:
    for s in st["steps"]:
        p = s["path"]
        for a, b in zip(p, p[1:]):
            if a[0] == b[0] and not _bendy(a[0]) and a[1] != b[1] and a[2] != b[2]:
                diag.append((st["stage"], s["what"])); break
check("route paths run straight, tile to tile, never diagonally",
      not diag, str(diag[:4]))

# ------------------------------------------------------------------ sight & stones
# The walk must never cross the sight line of a trainer it hasn't fought yet
# -- in the game that forces the battle on the spot, at the wrong level.
_aggro = __import__("tour").aggro_cones()
_wt = __import__("tour").walked_tiles
_t2c = {v: k for k, v in RO.trainer_tiles().items()}
_seen_early = []
_fought_walk = set()
for _st in _routej["stages"]:
    _steps = _st["steps"]
    for _i, _s in enumerate(_steps):
        _w = _wt([(m, x, y) for m, x, y in _s["path"]])
        _next_enc = _steps[_i + 1].get("enc") if _i + 1 < len(_steps) else None
        for _name, _tiles, _pos in _aggro:
            if _name not in _w or not (_tiles & _w[_name]): continue
            _c = _t2c.get((_name, _pos[0], _pos[1]))
            if not _c or _c in _fought_walk: continue
            if (_s.get("enc") or "").endswith(":" + _c): continue   # the hop INTO this fight
            # a side-by-side pair: brushing the partner who is fought next step
            if (_next_enc or "").endswith(":" + _c): continue
            _seen_early.append((_st["stage"], _c, _s["what"]))
        if _s["kind"] == "trainer" and _s.get("enc"):
            _fought_walk.add(_s["enc"].split(":")[-1])
check("the walk never enters an unfought trainer aggro zone (sight or body)",
      not _seen_early, str(sorted(set(_seen_early))[:4]))

# A trainer with a body on the map is fought from the tile beside it (or by
# tripping its sight line), never by standing on it -- so the walk stops one tile
# short: its last tile is orthogonally adjacent to the body, not the body itself.
# Scripted battles with no object-event body (the Rival, some one-offs) trigger on
# their own tile and are exempt.
_stand_on = []
for _st in _routej["stages"]:
    for _s in _st["steps"]:
        if _s["kind"] != "trainer" or not _s["path"]: continue
        _bxy = (_s["at"][0], _s["at"][1])
        try:
            if _bxy not in WORLD.grid(_s["map"]).bodies: continue   # scripted, no body
        except Exception:
            continue
        _end = tuple(_s["path"][-1])
        if _end == (_s["map"],) + _bxy or _end[0] != _s["map"] or \
           abs(_end[1] - _bxy[0]) + abs(_end[2] - _bxy[1]) != 1:
            _stand_on.append((_st["stage"], _s["map"], _bxy))
check("every trainer with a body is reached from the tile beside it, not on it",
      not _stand_on, str(_stand_on[:5]))

# A standing trainer never yields its tile -- fought or not, it stays put -- so no
# walked tile anywhere may land on one, not just at a stop's end (the walk to a
# LATER stop must route around it too, or trip its sight line). Restricted to
# stationary trainers (pacers step off their spawn tile). The one allowance is a
# trainer planted in a one-wide corridor -- the only tile through, so the game
# marches it up to battle you there; exempt where its tile is the sole passage.
def _choke(g, x, y):
    fl = {(dx, dy) for dx, dy in WORLD.DIRS if g.inb(x + dx, y + dy) and g.c(x + dx, y + dy) == 0}
    return fl in ({(1, 0), (-1, 0)}, {(0, 1), (0, -1)})
_tbody = {}
for _m, _mj in RO.maps().items():
    try: _g = WORLD.grid(_m)
    except Exception: continue
    for _o in _mj.get("object_events", []):
        if _o.get("trainer_type", "TRAINER_TYPE_NONE") == "TRAINER_TYPE_NONE": continue
        _xy = (_o.get("x", 0), _o.get("y", 0))
        if _xy in _g.blockers and not _choke(_g, _xy[0], _xy[1]):
            _tbody.setdefault(_m, set()).add(_xy)
_cross = []
for _st in _routej["stages"]:
    for _s in _st["steps"]:
        for _m, _ts in TOUR.walked_tiles(_s["path"]).items():
            # same-map warp/spin maps (Saffron & Silph teleport pads, arrow floors)
            # jump between distant tiles, so walked_tiles draws a false straight
            # line across them -- the straight-run guard skips them for the same
            # reason, so trust the route there rather than the interpolation.
            if _bendy(_m): continue
            hit = _ts & _tbody.get(_m, set())
            if hit: _cross.append((_st["stage"], _m, sorted(hit)[0]))
check("the walk never crosses a standing trainer's tile (outside a one-wide choke)",
      not _cross, str(_cross[:5]))

# Trainer-gated doors (the Rocket Hideout's two barriers) open only once their
# fight is won, so the walk must never step on a still-locked barrier tile.
# Replayed in route order, accumulating the trainers beaten so far.
_tile_gate = {}
for _m, _bl in WORLD.gated_barriers().items():
    for _tiles, _gates in _bl:
        for _t in _tiles:
            _tile_gate[(_m, _t[0], _t[1])] = _gates
_door_bad, _door_fought = [], set()
for _st in _routej["stages"]:
    for _s in _st["steps"]:
        for _m, _ts in __import__("tour").walked_tiles(_s["path"]).items():
            for _x, _y in _ts:
                _g = _tile_gate.get((_m, _x, _y))
                if _g and not _g <= _door_fought:
                    _door_bad.append((_st["stage"], _m, (_x, _y)))
        if _s["kind"] == "trainer" and _s.get("enc"):
            _door_fought.add(_s["enc"].split(":")[-1])
check("the walk never crosses a trainer-gated door before winning its fight",
      not _door_bad, str(_door_bad[:4]))

# The Rocket Hideout elevator needs the Lift Key, and B4F's stair-less right wing
# (Giovanni, the Silph Scope) is reachable only by riding it -- so the walk must
# grab the key first. An elevator ride is a path edge between two of the lift's
# floor tiles; the key is the "Lift Key" event stop. Replayed in route order.
_lift_tiles = set()
for _f in ("RocketHideout_B1F", "RocketHideout_B2F", "RocketHideout_B4F"):
    _mj = RO.maps().get(_f) or {}
    for _w in _mj.get("warp_events", []):
        if "ELEVATOR" in _w.get("dest_map", ""):
            _lift_tiles.add((_f, _w.get("x", 0), _w.get("y", 0)))
_lift_bad, _have_key, _key_seen = [], False, False
for _st in _routej["stages"]:
    for _s in _st["steps"]:
        _p = _s["path"]
        for _a, _b in zip(_p, _p[1:]):
            if tuple(_a) in _lift_tiles and tuple(_b) in _lift_tiles and _a[0] != _b[0] \
                    and not _have_key:
                _lift_bad.append((_st["stage"], _s["what"]))
        if "Lift Key" in _s["what"]:
            _have_key = True; _key_seen = True
check("the Rocket Hideout Lift Key is collected on the route", _key_seen, "not found")
check("the walk never rides the hideout elevator before the Lift Key",
      not _lift_bad, str(_lift_bad[:4]))

# Overworld sprites: every item ball on the route has the game's on-map graphic
# anchored to its tile, and every anchor resolves to an embedded sprite. (Trainer
# stops without a static object event -- scripted rivals, Elite Four rematches --
# legitimately have none and fall back to the numbered pin, so they're exempt.)
_mapart = json.load(open(f"{OUT}/mapart/index.json"))
_ow, _owby = _mapart.get("ow", {}), _mapart.get("owByMap", {})
_ow_dangling = [(m, k, a[0]) for m, anc in _owby.items() for k, a in anc.items()
                if a[0] not in _ow]
check("every overworld sprite anchor resolves to a real sprite",
      not _ow_dangling, str(_ow_dangling[:4]))
# Everybody else on the maps (npcs.py). Followed here stop by stop: whoever has no hide flag is
# there from the first stop to the last, once; one with a flag is there, a scene's own, or never
# shown by the route; nobody shares a tile; and every flag, person and stop the module names is
# one the scripts really hide, show or move, on that map.
import npcs as _NPC
_people = _mapart.get("people", {})
_npc_story, _npc_wrong, _npc_seen = _NPC.Story(_routej), [], collections.Counter()
_stop_n = collections.defaultdict(list)
for _n, (_stg, _s) in enumerate(_npc_story.steps): _stop_n[(_stg, _s["what"], _s["map"], *_s["at"])].append(_n)
def _npc_look(gfx):
    """Who a graphics id or sprite key is, whichever way they face or lie."""
    return re.sub("OLD_MAN_LYING_DOWN$", "OLD_MAN_1", re.sub(r"_(up|down|left|right)$", "", gfx.replace("OBJ_EVENT_GFX_", "")))
def _npc_there(row, n):
    """Is this row's person there on the way to stop `n`?"""
    since, until = (_stop_n[tuple(x)][-1] if x else None for x in row[5:7])
    return (since is None or since < n) and (until is None or until >= n)
for _m, _rows in _people.items():
    for _r in _rows:
        if _r[0] not in _ow: _npc_wrong.append((_m, _r[0], "no sprite"))
        _npc_wrong += [(_m, _r[0], x, "no such stop") for x in _r[5:7] if x and tuple(x) not in _stop_n]
if not _npc_wrong:
    _turns = sorted({k for rows in _people.values() for r in rows for x in r[5:7] if x for n in _stop_n[tuple(x)] for k in (n, n + 1)} | {0})
    for _m in _mapart["maps"]:
        _stand = [(o, _npc_look(_NPC.GFX.get((_m, o.get("local_id")), [o["graphics_id"]])[0])) for o in RO.maps()[_m].get("object_events", [])
                  if o.get("type") != "clone" and "INVISIBLE" not in o.get("movement_type", "") and not any(t in o["graphics_id"] for t in _NPC.THINGS)
                  and (not o["graphics_id"].startswith("OBJ_EVENT_GFX_VAR") or (_m, o.get("local_id")) in _NPC.GFX)]
        _always = collections.Counter(g for o, g in _stand if o.get("flag", "0") == "0")
        _ever = collections.Counter(g for o, g in _stand if o.get("flag", "0") not in _NPC.SCENES)
        _lost = _ever - collections.Counter(_npc_look(r[0]) for r in _people.get(_m, []))
        if _lost: _npc_wrong.append((_m, "never there", dict(_lost)))
        for _n in _turns:
            _here = [r for r in _people.get(_m, []) if _npc_there(r, _n)]
            _now = [tuple(r[3:5]) for r in _here]
            _npc_seen[_m] = max(_npc_seen[_m], len(_now))
            if len(set(_now)) < len(_now): _npc_wrong.append((_m, _n, "two on one tile"))
            _lost = _always - collections.Counter(_npc_look(r[0]) for r in _here)
            if _lost: _npc_wrong.append((_m, _n, "missing", dict(_lost)))
_drawn_flags = {o["flag"] for m in _mapart["maps"] for o in RO.maps()[m].get("object_events", []) if o.get("flag", "0") != "0"}
_npc_wrong += [(f, "is not on a drawn map") for f in {*_NPC.SCENES, *_NPC.BY_STORY} - _drawn_flags]
_npc_wrong += [(f, k, "by no script") for f, how in _NPC.BY_STORY.items() for k in how
               if not any(h == (k == "hidden") for h, *_ in _NPC.changes().get(f, ()))]
_npc_wrong += [(f, "starts hidden, and nothing says when it shows") for f in _drawn_flags & _NPC.start_flags()
               if f not in _NPC.SCENES and _npc_story.shown(f) is False
               and any(o.get("flag") == f and not any(t in o.get("graphics_id", "") for t in _NPC.THINGS)
                       for m in _mapart["maps"] for o in RO.maps()[m].get("object_events", []))]
# whoever a script stands elsewhere is placed, or moves only inside a scene
_NPC_MOVE_OK = {("PalletTown_ProfessorOaksLab", "LOCALID_OAKS_LAB_PROF_OAK"),     # by the door, for the starter scene
                ("PalletTown_ProfessorOaksLab", "LOCALID_OAKS_LAB_RIVAL"),        # his battle on the way out
                ("Route25_SeaCottage", "LOCALID_BILL_HUMAN"),                     # inside the teleporter, before he steps out
                ("IndigoPlateau_PokemonCenter_1F", "LOCALID_LEAGUE_DOOR_GUARD")}  # aside for the National Dex and One Island done
for _m in _mapart["maps"]:
    _sp = f"{E.REPO}/data/maps/{_m}/scripts.inc"
    _at = {(l, int(x), int(y)) for l, x, y in re.findall(r"setobjectxyperm (\w+), (\d+), (\d+)", open(_sp).read())} if os.path.exists(_sp) else set()
    _npc_wrong += [(_m, l, x, y, "is where no script puts them") for (mp, l), places in _NPC.MOVED.items() if mp == _m
                   for x, y, *_ in places if (l, x, y) not in _at]
    _flag_of = {o.get("local_id"): o.get("flag") for o in RO.maps()[_m].get("object_events", [])}
    _npc_wrong += [(_m, l, "is moved by a script and not placed") for l in {l for l, *_ in _at}
                   if (_m, l) not in _NPC.MOVED and (_m, l) not in _NPC_MOVE_OK and _flag_of.get(l) not in _NPC.SCENES]
# whoever a stop's pin draws is one of them, so the page knows when to stop drawing them there
_npc_wrong += [(m, k, a[0], "is drawn at a stop whether there or not") for m, anc in _owby.items() if m in _mapart["maps"] for k, a in anc.items()
               for o in RO.maps()[m].get("object_events", []) if f"{o['x']},{o['y']}" == k and o.get("type") != "clone"
               and o.get("flag", "0") not in _NPC.SCENES and not any(t in o["graphics_id"] for t in _NPC.THINGS)
               and k not in {f"{r[3]},{r[4]}" for r in _people.get(m, [])}]
check("everybody the game has on a map is on it at each point of the route, on a tile of their own, and nobody the story hides",
      sum(_npc_seen.values()) > 600 and not _npc_wrong, f"{sum(_npc_seen.values())} people; {len(_npc_wrong)}: {_npc_wrong[:5]}")
# known by the story: Saffron's streets belong to Team Rocket until Giovanni is beaten in Silph Co.
_silph = _npc_story.at(("SilphCo_11F", "Boss Giovanni"))
_saffron = [sum(r[0].startswith("ROCKET") for r in _people.get("SaffronCity", []) if _npc_there(r, n)) for n in (0, _silph, _silph + 1)]
check("Cerulean Cave is guarded the whole route (its guard leaves after the League)",
      [r[5:] for r in _people.get("CeruleanCity", []) if r[0].startswith("COOLTRAINER_M")] == [[0, 0]],
      str([r for r in _people.get("CeruleanCity", []) if r[0].startswith("COOLTRAINER_M")]))
check("Team Rocket stands in Saffron until Giovanni is beaten at Silph Co., and not after",
      _saffron[0] == _saffron[1] > 0 == _saffron[2], str(_saffron))
_item_nosprite = []
for _st in _routej["stages"]:
    for _s in _st["steps"]:
        if _s["kind"] != "item": continue
        if f"{_s['at'][0]},{_s['at'][1]}" not in _owby.get(_s["map"], {}):
            _item_nosprite.append((_st["stage"], _s["map"], _s["what"]))
check("every item ball on the route carries its overworld sprite",
      not _item_nosprite, str(_item_nosprite[:4]))
# Every interacted-NPC stop -- a gift/HM/story event that names its giver, plus
# every in-game trade -- must show that NPC's real overworld sprite on their tile,
# standing on ground the walk can reach. This locks the script-substring anchors
# (the 4th field of tour.EVENTS and INGAME_TRADE_NPC): a typo that stopped matching
# would silently fall back to the map's door and drop the sprite. Scripted one-offs
# (the Ghost Marowak coord_event) have no object-event sprite and are exempt above.
_giver_labels = {(ev[1], ev[0]) for ev in TOUR.EVENTS
                 if len(ev) > 3 and ev[3] and (len(ev) <= 4 or ev[4] == "event")}
_giver_labels |= {(m, f"Trade for {got} (give {give})")
                  for got, give, _s2, m, _n2 in TOUR.INGAME_TRADE_STOPS}
_npc_bad = []
for _st in _routej["stages"]:
    for _s in _st["steps"]:
        if (_s["map"], _s["what"]) not in _giver_labels: continue
        _ax, _ay = _s["at"][0], _s["at"][1]
        _a = _owby.get(_s["map"], {}).get(f"{_ax},{_ay}")
        if not _a or _a[0] not in _ow:
            _npc_bad.append((_s["map"], _s["what"], "no sprite")); continue
        # you must be able to stand next to the giver: an orthogonal neighbour is
        # walkable AND not itself an object body (an NPC stands ON a solid tile,
        # so _tile_open alone -- which ignores bodies -- isn't enough; the walk
        # talks from the open tile beside them). Counter clerks fail this, which
        # is why they stay door-anchored and out of _giver_labels above.
        _g = WORLD.grid(_s["map"]); _surf = WORLD._surf_ok(_g, _st["stage"])
        _stand = any(
            _g.inb(_ax + dx, _ay + dy)
            and WORLD._tile_open(_g, _ax + dx, _ay + dy, _st["stage"], _surf)
            and (_ax + dx, _ay + dy) not in _g.bodies
            for dx, dy in WORLD.DIRS)
        if not _stand:
            _npc_bad.append((_s["map"], _s["what"], "no reachable tile"))
check("every interacted-NPC stop shows its giver's overworld sprite on a reachable tile",
      not _npc_bad, str(_npc_bad[:4]))

# Daisy hands over the Town Map from the table (MoveDaisyToTable, PalletTown_RivalsHouse
# scripts.inc), not from where map.json spawns her (10,6).
_daisy = [tuple(_s["at"]) for _st in _routej["stages"] for _s in _st["steps"]
          if _s["what"] == "Town Map from Daisy"]
check("the Town Map stop is at Daisy's seat by the table", _daisy == [(5, 4)], str(_daisy))
# Bill gives the S.S. Ticket after walking out of the teleporter at (3,3): down one,
# right four, down two (Route25_SeaCottage scripts.inc), not from map.json's (7,5).
_bill = [tuple(_s["at"]) for _st in _routej["stages"] for _s in _st["steps"]
         if _s["what"] == "S.S. Ticket from Bill"]
check("the S.S. Ticket stop is where Bill walks to after the teleporter", _bill == [(7, 6)], str(_bill))
# Every route stop anchored on a script-moved NPC is one SCRIPT_SEATS has reviewed: a
# new giver that a script moves must be checked against its scene and added there
# (or listed here as already at its map.json tile when the route meets it).
_SEATED_OK = {("PalletTown_ProfessorOaksLab", "LOCALID_OAKS_LAB_PROF_OAK"),  # at his desk for the Parcel
              ("OneIsland_PokemonCenter_1F", "LOCALID_CELIO")}               # first meeting seat is (15,6)
_moved_by_script = {}
for _mf in os.listdir(f"{E.REPO}/data/maps"):
    _sp = f"{E.REPO}/data/maps/{_mf}/scripts.inc"
    if os.path.exists(_sp):
        for _lid in re.findall(r"setobjectxyperm (\w+),", open(_sp).read()):
            _moved_by_script.setdefault(_mf, set()).add(_lid)
_unreviewed = sorted({(_s["map"], _o["local_id"], _s["what"])
                      for _st in _routej["stages"] for _s in _st["steps"]
                      for _o in RO.maps().get(_s["map"], {}).get("object_events", [])
                      if (_o["x"], _o["y"]) == tuple(_s["at"])
                      and _o.get("local_id") in _moved_by_script.get(_s["map"], ())
                      and _s["map"] not in RO.SCRIPT_SEATS
                      and (_s["map"], _o["local_id"]) not in _SEATED_OK})
check("every stop on a script-moved NPC is seated where the scene leaves them",
      not _unreviewed, str(_unreviewed[:4]))

# The Route 1 clerk's Potion is a one-time gift (FLAG_GOT_POTION_ON_ROUTE_1): one stop,
# in the first section, at him.
_potion = [(_st["stage"], tuple(_s["at"])) for _st in _routej["stages"] for _s in _st["steps"]
           if _s["what"] == "Free Potion from the Route 1 Mart clerk"]
check("the route takes the Route 1 clerk's free Potion once, in section 1",
      _potion == [(1, (6, 28))], str(_potion))
_after = [(TOUR.STRAIGHT_AFTER[_s["what"]], _st["steps"][_i - 1]["what"] if _i else None)
          for _st in _routej["stages"] for _i, _s in enumerate(_st["steps"])
          if _s["what"] in TOUR.STRAIGHT_AFTER]
check("a stop the scene makes next comes straight after it",
      _after and all(want == got for want, got in _after), str(_after))

# Every NPC on a map the route visits whose script hands over an item (giveitem /
# additem, here or one label down) has a stop on its tile, or is reviewed below. A
# missed one-time gift is otherwise silent: the Route 1 Potion went unnoticed until a
# playthrough asked about it.
_GIFT_OK = {("CeruleanCity_BikeShop", "CeruleanCity_BikeShop_EventScript_Clerk"),  # counter clerk: door stop
            ("MtMoon_B2F", "MtMoon_B2F_EventScript_HelixFossil"),                  # one of the fossil pick
            ("Route25_SeaCottage", "Route25_SeaCottage_EventScript_Bill")}         # Clefairy-Bill: the ticket stop
def _gift_items(txt, label):
    if f"\n{label}::" not in txt: return set()
    body = txt.split(f"\n{label}::", 1)[1].split("\n\n", 1)[0]
    out = set(re.findall(r"(?:giveitem(?:_msg)?\s+(?:\w+,\s*)?|additem\s+)(ITEM_\w+)", body))
    for sub in re.findall(r"(?:goto|call)(?:_if_\w+)?\s+(?:[\w ,]+,\s*)?(\w+)", body):
        if sub != label and f"\n{sub}::" in txt:
            b2 = txt.split(f"\n{sub}::", 1)[1].split("\n\n", 1)[0]
            out |= set(re.findall(r"(?:giveitem(?:_msg)?\s+(?:\w+,\s*)?|additem\s+)(ITEM_\w+)", b2))
    return out
_stop_tiles = {(_s["map"], tuple(_s["at"])) for _st in _routej["stages"] for _s in _st["steps"]}
_missed_gifts = []
for _gm in sorted({m for m, _ in _stop_tiles}):
    _sp = f"{E.REPO}/data/maps/{_gm}/scripts.inc"
    if not os.path.exists(_sp): continue
    _txt = open(_sp).read()
    for _o in RO.maps().get(_gm, {}).get("object_events", []):
        _sc = _o.get("script") or ""
        if (_sc and _o.get("graphics_id") != "OBJ_EVENT_GFX_ITEM_BALL"
                and (_gm, (_o["x"], _o["y"])) not in _stop_tiles and (_gm, _sc) not in _GIFT_OK
                and _gift_items(_txt, _sc)):
            _missed_gifts.append((_gm, _sc, sorted(_gift_items(_txt, _sc))))
check("every NPC item gift on a map the route visits has a stop, or is reviewed",
      not _missed_gifts, str(_missed_gifts[:4]))

# Moon Stones are finite: a party can only hold as many stone evolutions as
# the route has picked up stones by that stage.
_stones = 0; _stones_by = {}
for _st in _routej["stages"]:
    for _s in _st["steps"]:
        if "Moon Stone" in _s["what"] and _s["kind"] in ("item", "hidden"):
            _stones += 1
    _stones_by[_st["stage"]] = _stones
_MOON = {"Nidoking", "Nidoqueen", "Clefable", "Wigglytuff"}
_short = []
for starter, per_stage in raw["sections"].items():
    _ever = set()
    for st in sorted(per_stage, key=int):
        sec = per_stage[st]
        if not sec: continue
        _ever |= {t["name"] for t in sec["team"] if t["name"] in _MOON}
        if len(_ever) > _stones_by.get(int(st), 0):
            _short.append((starter, int(st), sorted(_ever)))
check("no party uses more Moon Stone evolutions than stones held",
      not _short, str(_short[:4]))

# ------------------------------------------------------------------ mid-stage catches
# A species first caught mid-stage does not exist for the fights before its
# catch stop: nothing of Abra's line may answer a Nugget Bridge trainer, since
# the grass is on the far side of the bridge.
_early_by = []
for run, per_stage in raw["sections"].items():
    for stg, sec in per_stage.items():
        if not sec: continue
        _j = sec.get("joins") or {}
        if not _j: continue
        t = 0
        for row in sec["log"]:
            if row["kind"] == "wild": continue
            for x in row["steps"]:
                by = x.get("by")
                if by and _j.get(by, 0) > t:
                    _early_by.append((run, int(stg), by, row.get("enc")))
            # the solver's ordinal counts the route's trainer stops, not the Tower's Marowak
            t += row["kind"] != "scripted"
check("no fight is answered by a Pokémon not yet caught at that point",
      not _early_by, str(_early_by[:4]))

# Nor one the game sent to the PC: a catch made with six along is stored
# (GiveMonToPlayer -> SendMonToPC, src/pokemon.c) until the walk next passes a PC.
# LeafGreen's Route 12 Venonat once fought straight after its catch in a party of
# five that had woken and kept Snorlax seven stops earlier (sections.crowds). The count
# is the solver's own (sections.finds_full): the members in hand by that stop, and
# before the stage's first PC the party the section before ended with.
_no_room = []
for run, per_stage in raw["sections"].items():
    _carried = set()
    for stg in sorted(per_stage, key=int):
        sec = per_stage[stg]
        if not sec or not sec["team"]: continue
        _crowd = _SEC.crowds(av).get(int(stg)) or {}
        _mine = {C.line_root(m["species"]) for m in sec["team"]}
        t = 0
        for row in sec["log"] if _crowd else []:
            if row["kind"] == "wild": continue
            for x in row["steps"]:
                _r = C.line_root(x["bySpecies"]) if x.get("bySpecies") else None
                _c = _crowd.get(_r)
                if _c and t < _c[1] and _SEC.finds_full(_c, _r, _mine, _carried):
                    _no_room.append((run, int(stg), x["by"], row.get("enc")))
            t += row["kind"] != "scripted"
        _carried = _SEC.party_out(int(stg), _mine, _carried, av)
check("no fight is answered by a catch the full party sent to the PC",
      not _no_room, str(_no_room[:4]))

# A stop may list two forms of a line: Diglett's Cave gives Diglett and Dugtrio. Which of
# them the party's is goes by one rule (standin.caught_as) for the bill and for the page's
# party lines: the most evolved that no in-game trade asks for. Each once took the first
# by spelling on its own, so a fielded Dugtrio was billed a Diglett's grind while the
# field-move notes had it caught as Dugtrio.
import field_moves as _FM, standin as _SI
_sp_of = {v["name"]: k for k, v in E.SPECIES.items()}
_walks = {st["stage"]: st["steps"] for st in json.load(open(f"{OUT}/route.json"))["stages"]}
_owed = {_want for _sp, _want, *_ in P.INGAME_TRADES}
_two_forms, _split = 0, []
for _root, (_stg, _i) in _SEC.handed_stops(av).items():
    _listed = {_sp_of[n] for n in _SI.received(_walks[_stg][_i], _sp_of) if C.line_root(_sp_of[n]) == _root}
    if len(_listed) < 2: continue
    _two_forms += 1
    _page = _sp_of[_FM.handed_as(_walks[_stg][_i], _root, _sp_of)]
    _kept = _listed - _owed or _listed
    if (_sp_of[_SI.caught_as(_walks[_stg][_i], _root, _sp_of)] != _page or _page not in _kept
            or any(C.evolves_into(_page, o) for o in _kept)):
        _split.append((_stg, _i, "page", _page))
    for sp in C.line_members(_root):
        # a form the stop gives is its own catch; a later one grew from the page's
        _from = sp if sp in _kept else _page if C.evolves_into(_page, sp) else None
        if _from and TC.first_form(sp) != _from:
            _split.append((_stg, _i, sp, "bill", TC.first_form(sp), "page", _from))
check("the bill and the page start a line from the same form at every stop that lists two of it",
      _two_forms and not _split, f"{_two_forms} stops  {_split[:4]}")

# The same in route order, for every way a line is handed over (catch, gift, trade,
# fossil lab) and across sections: Jynx was planned from 14, five sections before
# the Poliwhirl its trade asks for.
import standin as _standin, route_order as _route_order
_names = {v["name"]: k for k, v in E.SPECIES.items()}
_got_at, _fought_at = {}, {}
_waiting = {C.line_root(sp) for sp in av}
for _st in json.load(open("data/route.json"))["stages"]:
    for _i, _s in enumerate(_st["steps"]):
        if _s.get("enc"):
            _fought_at[_route_order.battle_key(_s["enc"].split(":")[-1])] = (_st["stage"], _i)
        for _r in [r for r in _waiting if _standin.gives(_s, r, _names, av)]:
            _waiting.discard(_r)
            _got_at[_r] = (_st["stage"], _i)
_unheld = []
for run, per_stage in raw["sections"].items():
    for stg, sec in per_stage.items():
        for row in (sec or {}).get("log", []):
            _at = _fought_at.get(_route_order.battle_key(row["id"].split(":")[-1]))
            for _sp in {x["bySpecies"] for x in row["steps"] if x.get("bySpecies")}:
                _first = _got_at.get(C.line_root(_sp))
                if _at and _first and _at < _first:
                    _unheld.append((run, int(stg), _sp, row.get("enc")))
check("no fight is answered by a Pokémon the route has not handed over yet",
      not _unheld, f"{len(_unheld)}: {_unheld[:4]}")

# A move whose only TM is picked up mid-stage cannot be thrown in the fights
# before the pickup: Secret Power waits for the far end of Route 25.
_early_mv = []
for run, per_stage in raw["sections"].items():
    for stg, sec in per_stage.items():
        if not sec: continue
        _mj = sec.get("moveJoins") or {}
        if not _mj: continue
        t = 0
        for row in sec["log"]:
            if row["kind"] == "wild": continue
            for x in row["steps"]:
                mv = x.get("move")
                if mv and _mj.get(mv, 0) > t:
                    _early_mv.append((run, int(stg), mv, row.get("enc")))
            t += 1
check("no move is thrown before its TM is picked up",
      not _early_mv, str(_early_mv[:4]))

# ------------------------------------------------------------------ TM supply
# A single-use TM can only be taught to as many Pokemon as copies exist -- and
# a Dept.-store TM (Dig, Brick Break, Secret Power) has only its finite gift
# copies until the Celadon shop opens at stage 15. The `tm` marker on a team
# move means "this run spends that TM here", already gated to the scarce window.
import tms as _TM
_scarce_tm = _TM.scarce_moves(json.load(open(f"{OUT}/tmSupply.json")))
_copies_of = {r["item"]: r["copies"] for r in _scarce_tm.values()}
_over = []
for run, per_stage in raw["sections"].items():
    _spent = collections.defaultdict(set)
    for st, sec in per_stage.items():
        if not sec: continue
        for t in sec["team"]:
            for mv in t["moves"]:
                if mv.get("tm"): _spent[mv["tm"]].add(C.line_root(t["species"]))
    for item, sps in _spent.items():
        cop = _copies_of.get(item)
        if cop is not None and len(sps) > cop:
            _over.append((run, item, sorted(sps), cop))
check("no run spends more copies of a single-use TM than it holds",
      not _over, str(_over[:4]))

# Only a fifth move pushes one out, and evolving pushes out none: a moveset with a slot
# free still has everything the line was shown with before.
_lost = []
for run, per in secs.items():
    _had = {}
    for st in sorted(int(k) for k, sec in per.items() if sec):
        for t in per[str(st)]["team"]:
            root, now = C.line_root(t["species"]), {mv["name"] for mv in t["moves"]}
            if len(now) < 4 and _had.get(root, set()) - now:
                _lost.append((run, st, t["name"], sorted(_had[root] - now)))
            _had[root] = now
check("no Pokemon loses a move while it has a slot free, by evolving or otherwise",
      not _lost, f"{len(_lost)}: {_lost[:4]}")

# An HM move can't be overwritten (IsHMMove2, src/pokemon.c): until the
# Move Deleter in Fuchsia, a line that has been shown with one always has it.
_unstuck = []
for run, per in secs.items():
    _stuck = collections.defaultdict(set)
    for st in sorted(int(k) for k, sec in per.items() if sec and int(k) < _SEC.MOVE_DELETER_STAGE):
        for t in per[str(st)]["team"]:
            root, now = C.line_root(t["species"]), {mv["name"] for mv in t["moves"]}
            if _stuck[root] - now: _unstuck.append((run, st, t["name"], sorted(_stuck[root] - now)))
            _stuck[root] |= {n for n in now if MOVE_BY_NAME[n] in HM.HM_MOVE.values()}
check("no HM move leaves a Pokemon before the Move Deleter",
      not _unstuck, f"{len(_unstuck)}: {_unstuck[:4]}")

# Every move shown, from a Pokemon's first fielding on, is one it can have there. A level-up
# move: among the last four at the level it was obtained (GiveBoxMonInitialMoveset,
# src/pokemon.c) or learnt since by the form shown or an earlier one. No plan counts on the
# Move Maniac. A TM or HM move: on one of those forms' lists, its item in hand.
import training_cost as _TC
import build_graph as _BG
_TM_ITEM = {mv: item for item, mv in _BG.TMHM_MOVE.items()}
def _could_have(sp, level, stage, mv, src, evolved):
    forms = [f for f in C.line_members(C.line_root(sp)) if f == sp or C.evolves_into(f, sp)]
    if src.startswith(("TM", "HM")):
        item = _TM_ITEM[mv]
        when = _BG.ITEM_STAGE.get(item)
        return when and when[0] <= stage and any(
            t.startswith(item.replace("ITEM_", "") + "_") for f in forms for t in E.TMHM.get(f, []))
    if src.split()[0] not in ("start", "Lv"):
        return stage >= 28 and mv.replace("MOVE_", "") in E.TUTOR.get(sp, [])
    caught = sp
    while (av.get(caught) or {}).get("kind") == "evolution": caught = av[caught]["from"]
    got = min(_TC.obtained_level(caught, av), level)
    return (mv in E.default_moveset(caught, got)
            or any(got < lv <= min([level] + [at for e, at in evolved.items() if C.evolves_into(f, e)])
                   and m == mv for f in forms for lv, m in E.LEVELUP.get(f, [])))
# A core member's own level is the highest it goes into a fight of the section at: it
# levels fight by fight (the guard above holds those levels to the XP really earned), and
# a move learnt on the way is shown with the party.
def _reached(sec, t):
    return max([t["level"]] + [l["levels"][t["name"]] for l in sec["log"]
                               if t["name"] in (l.get("levels") or {})])
_cant_have = []
for run, per in secs.items():
    _evolved = {}       # form -> level first shown at: its earlier forms learn nothing after that
    for st in sorted(int(k) for k, sec in per.items() if sec):
        for t in per[str(st)]["team"]:
            _evolved.setdefault(t["species"], t["level"])
            _cant_have += [(run, st, t["name"], t["level"], mv["name"], mv["src"]) for mv in t["moves"]
                           if not _could_have(t["species"], _reached(per[str(st)], t), st,
                                              MOVE_BY_NAME[mv["name"]], mv["src"], _evolved)]
check("every move shown is one the Pokemon can have at its own level by then",
      not _cant_have, f"{len(_cant_have)}: {_cant_have[:4]}")

# A level evolution is only tried on a level-up (GetEvolutionTargetSpecies, EVO_MODE_NORMAL,
# src/pokemon.c), so nobody is shown as a form the Pokemon the route hands over can't have
# levelled into yet: not below the evolution level, and not at or below its catch level (the
# top of a wild range, as the guide bills it: training_cost.obtained_level).
_too_early = [(run, st, t["name"], t["level"], _TC.first_level_as(t["species"], av))
              for run, per in secs.items() for st in sorted(int(k) for k, sec in per.items() if sec)
              for t in per[str(st)]["team"] if not _TC.evolved_by(t["species"], t["level"], av)
              # (one the route has caught as it is by then, at that level or below, is another matter)
              and not ((_got := _SEC.later_catches(av).get(t["species"])) and _got[0] < st and t["level"] >= _got[1])]
check("nobody is shown evolved before the one caught can have levelled into that form",
      not _too_early, f"{len(_too_early)}: {_too_early[:6]}")
# ...nor asked to keep one in the PC as such a form (sections.held_form, at the section's level)
_kept_early = [(run, st, k["name"], per[str(st)]["level"])
               for run, per in secs.items() for st in sorted(int(k) for k, sec in per.items() if sec)
               for k in per[str(st)].get("keep", [])
               if not _TC.evolved_by(k["species"], per[str(st)]["level"], av)]
check("nobody is kept in the PC as a form the one caught can't be yet",
      not _kept_early, f"{len(_kept_early)}: {_kept_early[:6]}")
# ...nor to keep the other side of a one-time choice: Bulbasaur's trade run was told to keep
# a Jolteon that "becomes" the Flareon it had made of its one Eevee (the parent scored the
# keep lists under the last build's commitments).
_two_picks = []
for _sk, _per in secs.items():
    _sides = {}
    for _sec in _per.values():
        for _t in (_sec["team"] + _sec.get("keep", [])) if _sec else ():
            _g, _side = C._SPECIES_COMMIT.get(_t["species"], (None, None))
            if _g: _sides.setdefault(_g, set()).add(_side)
    _two_picks += [(_sk, sorted(v)) for v in _sides.values() if len(v) > 1]
check("no run fields or keeps both sides of a one-time choice (Eevee, fossil, Dojo)", not _two_picks, str(_two_picks[:3]))
# ...nor to keep one levelled for a section that only takes it along for a field move: a
# Raticate wanted for Cut fights nobody there and goes in at the level it has (sections.settle_idle).
_kept_idle = [(run, st, k["name"], k["next"]) for run, per in secs.items() for st in per if per[st]
              for k in per[st].get("keep", [])
              if not any(C.line_root(t["species"]) == C.line_root(k["species"]) and not t.get("idle")
                         for t in per[str(k["next"])]["team"])]
check("nobody is to be kept levelled for a section it fights nobody in",
      not _kept_idle, f"{len(_kept_idle)}: {_kept_idle[:6]}")
def _first_as(caught, *chain):
    """first_level_as down `chain` (base first), its base caught at `caught`."""
    recs = {chain[0]: {"stage": 1, "kind": "wild"}}
    recs.update({to: {"stage": 1, "kind": "evolution", "from": frm} for frm, to in zip(chain, chain[1:])})
    real, first = _TC.obtained_level, dict(_TC._FIRST)
    _TC.obtained_level = lambda sp, _av, _seen=None: caught
    _TC._FIRST.clear()
    try: return [_TC.first_level_as(sp, recs) for sp in chain]
    finally: _TC.obtained_level = real; _TC._FIRST.update(first)
_firsts = [_first_as(40, "SPECIES_KOFFING", "SPECIES_WEEZING"),          # caught past its 35
           _first_as(20, "SPECIES_KOFFING", "SPECIES_WEEZING"),
           _first_as(55, "SPECIES_DRATINI", "SPECIES_DRAGONAIR", "SPECIES_DRAGONITE"),
           _first_as(25, "SPECIES_EEVEE", "SPECIES_JOLTEON")]            # a stone: any level
check("a late catch evolves a level at a time, from the level after it is caught",
      _firsts == [[0, 41], [0, 35], [0, 56, 57], [0, 0]], str(_firsts))

# By the League nobody is still waiting to evolve (evo_timing.HOLD_BY): a Rhyhorn held for
# a move it learns at 52 would fight there in its weaker form.
_held_back = [(run, t["name"], t["level"], E.SPECIES[ev["to"]]["name"])
              for run, per in secs.items() if per.get(str(_SEC.TAC.LEAGUE_STAGE))
              for t in per[str(_SEC.TAC.LEAGUE_STAGE)]["team"] for ev in E.EVOS.get(t["species"], [])
              if ev["method"] == "LEVEL" and ev["to"] in av and ev["param"] <= t["level"]]
check("no evolution is held into the League", not _held_back, str(_held_back[:4]))

# A forgotten move needs its TM again, and a single-use one is spent: once a section
# shows a Pokemon without it, no later section may show it back on that line, until a
# shop stocks the TM. Every run counts, core options and their helpers included.
_regained = []
for run, per in secs.items():
    _knows, _dropped = {}, collections.defaultdict(set)
    for st in sorted(int(k) for k, sec in per.items() if sec):
        for t in per[str(st)]["team"]:
            root = C.line_root(t["species"])
            now = {mv["name"] for mv in t["moves"]}
            _dropped[root] |= _knows.get(root, set()) - now
            for mv in t["moves"]:
                rec = _scarce_tm.get(MOVE_BY_NAME.get(mv["name"]))
                if (rec and mv["name"] in _dropped[root]
                        and MOVE_BY_NAME[mv["name"]] not in _O.own_moves(t["species"], t["level"], st)
                        and st < rec.get("shopStage", 99)):
                    _regained.append((run, st, t["name"], mv["name"]))
            _knows[root] = now
            _dropped[root] -= now
check("no single-use TM move comes back after its Pokemon dropped it",
      not _regained, f"{len(_regained)}: {_regained[:4]}")

# The same for a Pokemon's own moves: it learns each at one level, and only the Move
# Maniac on Two Island gives one back, for a mushroom no plan counts on. So a level-up
# move that is new to a line's moveset must have been learnt since it was last fielded.
_relearned = []
for run, per in secs.items():
    _was = {}
    for st in sorted(int(k) for k, sec in per.items() if sec):
        for t in per[str(st)]["team"]:
            root = C.line_root(t["species"])
            level, knew = _was.get(root, (None, ()))
            for mv in t["moves"]:
                src = mv["src"].split()
                if level is None or mv["name"] in knew or src[0] not in ("Lv", "start"): continue
                if src[0] == "start" or int(src[1]) <= level:
                    _relearned.append((run, st, t["name"], mv["name"]))
            _was[root] = (t["level"], [mv["name"] for mv in t["moves"]])
check("no level-up move comes back once a Pokemon let it go",
      not _relearned, f"{len(_relearned)}: {_relearned[:4]}")

# ------------------------------------------------------------------ abilities
# Every ability the ROM defines must have a function, or the engine is silently
# treating an unknown ability as no-op. Parsed straight from the decomp header.
import abilities as AB
check("every ROM ability has an implementation",
      set(AB.ABILITY_NAMES) == set(AB.ABILITIES),
      str(sorted(set(AB.ABILITY_NAMES) ^ set(AB.ABILITIES))[:6]))

# The damage-negating abilities must actually zero a move — and Gen 3's
# Lightning Rod must NOT (it only redirects in doubles). Locks the mechanics so
# a future refactor can't quietly drop an immunity or invent one.
_neg = AB.negates_damage
_ability_cases = [
    ("Levitate negates Ground", _neg("LEVITATE", "GROUND", 100, "MOVE_EARTHQUAKE", 2.0), True),
    ("Levitate ignores Water", _neg("LEVITATE", "WATER", 100, "MOVE_SURF", 1.0), False),
    ("Volt Absorb negates Electric", _neg("VOLT_ABSORB", "ELECTRIC", 90, "MOVE_THUNDERBOLT", 1.0), True),
    ("Water Absorb negates Water", _neg("WATER_ABSORB", "WATER", 80, "MOVE_SURF", 1.0), True),
    ("Flash Fire negates Fire", _neg("FLASH_FIRE", "FIRE", 95, "MOVE_FLAMETHROWER", 1.0), True),
    ("Wonder Guard negates non-super", _neg("WONDER_GUARD", "NORMAL", 80, "MOVE_TACKLE", 1.0), True),
    ("Wonder Guard allows super", _neg("WONDER_GUARD", "FIRE", 80, "MOVE_EMBER", 2.0), False),
    ("Lightning Rod is no-op in 1v1", _neg("LIGHTNING_ROD", "ELECTRIC", 90, "MOVE_THUNDERBOLT", 1.0), False),
]
_bad = [n for n, got, want in _ability_cases if got != want]
check("damage-immunity abilities behave as the ROM does", not _bad, str(_bad))
check("Battle/Shell Armor block crits, others don't",
      AB.blocks_crit("BATTLE_ARMOR") and AB.blocks_crit("SHELL_ARMOR")
      and not AB.blocks_crit("NONE"))

# A status-immunity ability must actually spare its status in the tempo model:
# Body Slam can't slow a Limber mon, Bite can't make Inner Focus flinch.
check("status-immunity abilities neutralize the matching secondary",
      E.status_tempo("MOVE_BODY_SLAM", True, 4, def_ability="LIMBER")[0] == 1.0
      and E.status_tempo("MOVE_BITE", True, 4, def_ability="INNER_FOCUS")[0] == 1.0
      and E.status_tempo("MOVE_BODY_SLAM", True, 4, def_ability="NONE")[0] < 1.0)

# ------------------------------------------------------------------ stat stages
# Stat-stage multipliers must match gStatStageRatios exactly (src/pokemon.c).
check("stat-stage multipliers match the ROM table",
      E.stage_stat(100, 1) == 150 and E.stage_stat(100, 2) == 200
      and E.stage_stat(100, -1) == 66 and E.stage_stat(100, -6) == 25
      and E.stage_stat(100, 6) == 400)

# A critical hit ignores the attacker's own Attack drops (src/pokemon.c crit rule):
# a -1 Attack attacker's crit damage equals a neutral attacker's crit damage.
_geo = E.make_mon("SPECIES_GEODUDE", 30)
_mac = E.make_mon("SPECIES_MACHOP", 30)
_mac_dn = {**_mac, "boosts": {"attack": -1}}
check("a crit ignores the attacker's Attack drop",
      E.damage_rolls(_mac_dn, _geo, "MOVE_KARATE_CHOP", crit=True)[8]
      == E.damage_rolls(_mac, _geo, "MOVE_KARATE_CHOP", crit=True)[8]
      and E.damage_rolls(_mac_dn, _geo, "MOVE_KARATE_CHOP", crit=False)[8]
      < E.damage_rolls(_mac, _geo, "MOVE_KARATE_CHOP", crit=False)[8])

# Intimidate must actually reduce the physical damage its holder faces: an
# opponent with Intimidate takes longer for a physical attacker to KO.
_t_plain = E.make_mon("SPECIES_TAUROS", 30, ability="NONE")
_t_intim = E.make_mon("SPECIES_TAUROS", 30, ability="INTIMIDATE")
check("Intimidate lowers the foe's Attack at entry",
      E.matchup(_mac, _t_intim)["turnsToKO"] > E.matchup(_mac, _t_plain)["turnsToKO"])

# ------------------------------------------------------------------ graph sanity
graph = json.load(open(f"{OUT}/encounters.json"))
ids = [e["id"] for e in graph]
check("encounter ids are unique", len(ids) == len(set(ids)))
check("every encounter has an analysis",
      all(e["id"] in recs for e in graph),
      str([e["id"] for e in graph if e["id"] not in recs][:4]))

# ------------------------------------------------------------------ dex
# The Dex tab lists every obtainable species; the payload must carry one entry
# per obtainable species, each with a National Dex number and a resolvable
# evolves-from link, so the app's chain-based registration can't dangle.
_pl_text = open(f"{OUT}/payload.json").read()
_pl = json.loads(_pl_text)
# A raw "<" (say "</script>" in a name) would end a <script> element the data was
# inlined in and run the rest as markup. The page fetches the payload now and inlines
# only its manifest (inject.py checks that), but the data stays safe to inline.
check("the payload has no raw '<' (script-safe for the page)",
      script_json.is_script_safe(_pl_text),
      f"{_pl_text.count('<')} raw '<'")
_dex, _pool = _pl.get("dex", []), _pl["pool"]
_dex_names = {_pool[d[1]] for d in _dex}
check("the dex covers every obtainable species",
      len(_dex) == len(av) and len(_dex_names) == len(_dex),
      f"dex={len(_dex)} obtainable={len(av)}")
check("every dex entry has a National Dex number",
      all(isinstance(d[0], int) and d[0] > 0 for d in _dex),
      str([_pool[d[1]] for d in _dex if not (isinstance(d[0], int) and d[0] > 0)][:6]))
check("every dex evolves-from link resolves to another dex species",
      all(d[7] == -1 or _pool[d[7]] in _dex_names for d in _dex),
      str([_pool[d[1]] for d in _dex if d[7] != -1 and _pool[d[7]] not in _dex_names][:6]))

# ------------------------------------------------------------------ money
# Prize money follows the ROM: 4 * last-mon level * class value, twice that in a
# double battle (Cmd_getmoneyreward, src/battle_script_commands.c). Known trainers
# anchor the formula: two leaders, and Twins Eli & Anne (L22, class value 3).
import economy as EC
check("prize money matches the ROM for known trainers",
      EC.prize("TRAINER_LEADER_BROCK") == 1400 and EC.prize("TRAINER_LEADER_MISTY") == 2100,
      f"Brock={EC.prize('TRAINER_LEADER_BROCK')} Misty={EC.prize('TRAINER_LEADER_MISTY')}")
check("a double battle pays double", EC.prize("TRAINER_TWINS_ELI_ANNE") == 4 * 22 * 3 * 2,
      f"Eli & Anne={EC.prize('TRAINER_TWINS_ELI_ANNE')}")
_econ = _pl.get("economy", {})
_tmbuys = [b for per in _econ.get("tmBuys", {}).values() for buys in per.values() for b in buys]
def _per_run(runs, core):
    """{key as in `secs`: that run's row} of one of the money model's per-run tables."""
    out = {f"{m}/{s}": x for m, per in _econ.get(runs, {}).items() for s, x in per.items()}
    out.update({f"core{i}/{m}/{s}": x for m, per in _econ.get(core, {}).items()
                for s, opts in per.items() for i, x in enumerate(opts)})
    return out
_income = _per_run("income", "coreIncome")
check("the money model ships an income curve per run and a shopping list",
      set(_income) == set(secs)
      and all(i["total"] > 0 for i in _income.values())
      and len(_tmbuys) > 0)
check("cumulative income never decreases across stages",
      all(i["byStage"][a] <= i["byStage"][b] for i in _income.values()
          for _ks in [sorted(i["byStage"], key=int)] for a, b in zip(_ks, _ks[1:])))
_inc_bad = [s for s, i in _income.items()
            if i["start"] != 3000 or i["total"] != i["start"] + i["prize"] + i["coin"] + i["sale"]
            or max(map(int, i["byStage"])) != P.ROUTE_MAX_STAGE
            or i["total"] != i["byStage"][str(P.ROUTE_MAX_STAGE)]]
check("income starts at 3000, adds up, and stops at the last routed section",
      bool(_income) and not _inc_bad, str(_inc_bad))
_paid = {s: EC.route_income(graph, _routej, s, secs[f"no/{s}"]) for s in EC.STARTERS}
_prizes = {s: [(src, y) for _, kind, src, y in p if kind == "prize"] for s, p in _paid.items()}
# At each rival stop you meet one of three trainers, named for HIS starter: the one
# that beats yours (src/data/trainers.h).
_RIVAL_HAS = {"Bulbasaur": "_CHARMANDER", "Charmander": "_SQUIRTLE", "Squirtle": "_BULBASAUR"}
_is_rival = lambda c: "_RIVAL_" in c or "_CHAMPION_" in c
_walk = [x for st in _routej["stages"] for x in st["steps"]]
_rival_stops = sum(_is_rival(x.get("enc", "")) for x in _walk)
_rival_due = sum(e.get("starterVariant") == "Bulbasaur" and e["stage"] <= P.ROUTE_MAX_STAGE
                 for e in graph)
_rival_bad = [s for s, p in _prizes.items()
              for r in [[c for c, _ in p if _is_rival(c)]]
              if not (len(r) == len(set(r)) == _rival_stops
                      and all(c.endswith(_RIVAL_HAS[s]) for c in r))]
check("income counts one rival fight per stop, the chosen starter's",
      _rival_stops == _rival_due > 0 and not _rival_bad,
      f"{_rival_stops} stops of {_rival_due}, {_rival_bad}")
# The Amulet Coin (amulet.py) doubles the prize of every battle walked after its pickup
# whose log sends its holder out, and no other (src/battle_util.c, ITEMEFFECT_ON_SWITCH_IN).
# Follow the packed plan the app reads (compact.py's "ac") through each run's own parties,
# gifts and logs: the coin only passes between Pokémon that are there, it comes off one
# that goes in the PC, the battles it misses are exactly the ones listed, and the income
# counts the rest. A route capped before Route 16 has no pickup.
import amulet as AM
_coin_due = P.ROUTE_MAX_STAGE >= WORLD._map_stage(EC.COIN_MAP)
_coin_at = [i for i, x in enumerate(_walk) if "Amulet Coin" in x["what"]]
def _older_form(a, b):
    """Is b an earlier form of a? Then it is a second catch, without a's item."""
    while a := _SEC._pre_evo(a):
        if a == b: return True
    return False
_coin_rows = {f"{m}/{s}": per for m, by in _pl["sections"].items() for s, per in by.items()}
_coin_rows.update({f"core{i}/{m}/{s}": o["s"] for m, by in _pl.get("coreOptions", {}).items()
                   for s, opts in by.items() for i, o in enumerate(opts)})
def _coin_parties(run, rst):
    """Route step -> (line -> species in the party on arrival, there to hand it over), -1
    for the section's start."""
    s, sec = rst["stage"], run[str(rst["stage"])]
    form = {C.line_root(x["species"]): x["species"] for x in sec["team"] + sec["partyPlan"]}
    fly = sec.get("standIn") or {}
    line = lambda n: C.line_root(NAME_TO_SPECIES[n])
    first = {r: min(int(k) for k, x in run.items() if x and r in {C.line_root(t["species"]) for t in x["team"]})
             for r in {C.line_root(t["species"]) for t in sec["team"]}}
    late = {r: next((i for i, x in enumerate(rst["steps"]) if r in _fly_gives(x)), -2)
            for r, k in first.items() if k == s}
    seats = {line(n) for n in fly["start"]} if fly.get("start") else set(form)
    out = {}
    for i in range(-1, len(rst["steps"])):
        events = [e for e in fly.get("events", []) if e["i"] == i]
        for e in (e for e in events if e["how"] == "pc"):
            seats = seats - {line(n) for n in e["out"]} | {line(n["name"]) for n in e["in"]}
        out[i] = {r: form.get(r) for r in seats if late.get(r, -2) < i}
        for e in (e for e in events if e["how"] == "joins"): seats = seats | {line(n["name"]) for n in e["in"]}
    return out
def _follow_coin(run, rows, yen):
    """(what is wrong with one run's packed plan, its battles listed wrongly, the extra money)."""
    bad, missed, extra, got, has, inside = [], [], 0, False, None, True
    def there(here):                             # is the holder itself here, not a second catch
        return C.line_root(has) in here and not _older_form(has, here[C.line_root(has)])
    name = lambda i: NAME_TO_SPECIES.get(_pool[i], _pool[i]) if i != -1 else None
    for rst in _routej["stages"]:
        s = rst["stage"]
        if not run.get(str(s)): continue
        ac = rows[str(s)].get("ac")
        rt = [x for L in rows[str(s)]["legs"] for x in L["rt"]]
        stop, j = {-1: -1}, 0                    # route step -> packed stop
        for i, x in enumerate(rst["steps"]):
            while [_pool[rt[j][0]], *rt[j][2:5]] != [x["kind"], x["map"], *x["at"]]: j += 1
            stop[i] = j; j += 1
        log = {_SEC.R.battle_key(e["id"].split(":")[-1]):
               {C.line_root(x["bySpecies"]) for x in e["steps"] if x.get("bySpecies")} for e in run[str(s)]["log"]}
        parties = _coin_parties(run, rst)
        todo, due, fights = list(ac[1]) if ac else [], [], []
        if ac:
            now = name(ac[0])
            if (now is None) != (has is None) or (now and (C.line_root(now) != C.line_root(has) or _older_form(has, now))):
                bad.append((s, "holds", now, has))
            has = now
            where = [stop[i] for i, x in enumerate(rst["steps"]) if x["map"] == EC.COIN_MAP] or [-1]
            if ac[3] != where[0]: bad.append((s, "pickup", ac[3], where))
        for i in range(-1, len(rst["steps"])):
            x, here = rst["steps"][i] if i >= 0 else None, parties[i]
            got = got or (i >= 0 and x["map"] == EC.COIN_MAP)
            prize = next(yen)[1] if i >= 0 and x["kind"] == "trainer" else 0
            was, inside = inside, has is None or there(here)
            while todo and todo[0][0] == stop[i]:
                to, frm, leaves = name(todo[0][1]), name(todo[0][2]), todo.pop(0)[3]
                if not got or to == frm or (frm is None) != (has is None) \
                        or (has and C.line_root(frm) != C.line_root(has)) \
                        or (to and here.get(C.line_root(to)) != to):
                    bad.append((s, i, "can't give it to", to, "from", frm, has))
                # an old holder is either there to hand it over, or goes in the PC just now
                if has and (bool(leaves) == inside or (leaves and not was)):
                    bad.append((s, i, "leaves" if leaves else "isn't here", frm))
                has, inside = to, True
            if not (got and prize): continue
            fights.append(prize)
            if has and there(here) \
                    and C.line_root(has) in log.get(_SEC.R.battle_key(x["enc"].split(":")[-1]), ()):
                extra += prize
            else: due.append(stop[i])
        if todo: bad.append((s, "never made", todo))
        if fights and not ac: bad.append((s, "no plan"))
        if ac and due != ac[2]: missed.append((s, due, ac[2]))
        # a section may go without only where fetching the coin and handing it back costs more
        if fights and len(due) == len(fights) and max(fights) > 2 * AM.HANDOVER_YEN:
            bad.append((s, "doubles nothing", fights))
    return bad, missed, extra
_coin_hold, _coin_missed, _coin_pay = [], [], []
for _k, _run in secs.items():
    _b, _m, _extra = _follow_coin(_run, _coin_rows[_k], iter(_prizes[_k.split("/")[-1]]))
    _coin_hold += [(_k, *x) for x in _b]
    _coin_missed += [(_k, *x) for x in _m]
    if _extra != _income[_k]["coin"] or (_extra > 0) != _coin_due:
        _coin_pay.append((_k, _extra, _income[_k]["coin"]))
check("the Amulet Coin only passes between Pokemon in the party and in hand, in every run's packed plan",
      len(_coin_at) == _coin_due and not _coin_hold, f"{_coin_at} {len(_coin_hold)}: {_coin_hold[:4]}")
check("its holder is sent out in every later prize battle, or the plan lists that battle as normal",
      not _coin_missed, f"{len(_coin_missed)}: {_coin_missed[:2]}")
check("the Amulet Coin doubles the prizes of the battles its holder enters, and no others",
      not _coin_pay, str(_coin_pay[:3]))
# No Pokémon leads the wild battles of a map the walk enters before its own stop, or makes
# a flight before it: section 26 flies to Cinnabar to revive the Aerodactyl it lists for Fly.
# A core run's stand-in makes the first flights (checked with its party changes above).
_enters, _fly_at = {}, collections.defaultdict(list)
for _st in _routej["stages"]:
    for _i, _s in enumerate(_st["steps"]):
        if _s.get("fly"): _fly_at[_st["stage"]].append((_st["stage"], _i))
        for _p in _s.get("path") or []: _enters.setdefault((_st["stage"], _p[0]), (_st["stage"], _i))
_held_by = lambda name, at: _got_at.get(C.line_root(_names[name]), (-1, 0)) < at
_lead_early, _fly_early = [], []
for run, per_stage in secs.items():
    for stg, sec in ((int(k), x) for k, x in per_stage.items() if x):
        _lead_early += [(run, stg, w["map"], w["lead"]) for w in sec["wildPlan"]
                        if not _held_by(w["lead"], _enters[stg, w["map"]])]
        _bird, _n = None, len((sec.get("standIn") or {}).get("hops", []))
        if not run.startswith("core"):
            _row = _pl["sections"][run.split("/")[0]][run.split("/")[1]][str(stg)]
            _bird, _n = (_pool[_row["ef"][0]], _row["ef"][1]) if _row.get("ef") else (None, 0)
        _own = next((h["by"] for h in sec.get("hms", []) if h["move"] == "MOVE_FLY"), None)
        _knows = {t["name"] for t in sec["team"] if any(mv["name"] == "Fly" for mv in t["moves"])}
        for _k, _at in enumerate(_fly_at[stg]):
            _who = _bird if _k < _n else _own
            if run.startswith("core") and _k < _n: continue
            if _who not in _knows or not _held_by(_who, _at): _fly_early.append((run, _at, _who))
check("no wild plan is led by a Pokémon the route has not handed over yet",
      not _lead_early, f"{len(_lead_early)}: {_lead_early[:4]}")
_blown = [(run, stg, w["map"], w["lead"], r["by"]) for run, per_stage in secs.items()
          for stg, sec in per_stage.items() if sec for w in sec["wildPlan"] for r in w["rows"]
          if r["by"] and _SEC.self_ko(MOVE_BY_NAME[r["by"]])]
check("no wild plan knocks out its own leader with Self-Destruct or Explosion",
      not _blown, f"{len(_blown)} rows on {len({x[:3] for x in _blown})} maps: {_blown[:3]}")
check("every flight names a Pokémon in hand that knows Fly, or a stand-in",
      not _fly_early, f"{len(_fly_early)}: {_fly_early[:4]}")
# The same for the moves the walk itself needs: the Pokémon the page names at each tree, rock,
# boulder, dark floor and stretch of water is in hand there, and knows the move or was caught
# and can learn it. Silph Co.'s Lapras once carried Surf through the Safari Zone, 69 stops
# before the gift. Section 17 once left Erika's Gym through two trees with no word about Cut.
# A helper from outside the party needs a seat at each use, and goes back in the PC only after.
import field_moves as _FM
_moves_at = {(st["stage"], i): _FM.used(s) for st in _routej["stages"] for i, s in enumerate(st["steps"])}
_move_early, _unlisted, _no_seat = [], set(), []
for run, per_stage in secs.items():
    _part = run.split("/")
    _packed = (_pl["coreOptions"][_part[1]][_part[2]][int(_part[0][4:])]["s"] if run.startswith("core")
               else _pl["sections"][_part[0]][_part[1]])
    _last = {}                                    # line -> its moves when last fielded
    for stg, sec in sorted((int(k), x) for k, x in per_stage.items() if x):
        _help = {_pool[x[0]]: x for x in _packed[str(stg)].get("em", [])}
        _rows = {_pool[h[0]]: _pool[h[2]] for h in _packed[str(stg)]["hm"] if h[2] != -1}
        _was, _now = _last, {C.line_root(t["species"]): {mv["name"] for mv in t["moves"]} for t in sec["team"]}
        _last = {**_was, **_now}
        for _at, _mv in ((a, mv) for a, ms in _moves_at.items() if a[0] == stg for mv in ms):
            _move, _x = E.MOVES[_mv]["name"], _help.get(E.MOVES[_mv]["name"])
            if _move not in _rows: _unlisted.add((run, stg, _move)); continue
            _who = _rows[_move] if _held_by(_rows[_move], _at) else _x and _pool[_x[1]]
            _root = _who and C.line_root(_names[_who])
            if not _who or not _held_by(_who, _at) or not (
                    _move in _now.get(_root, set()) | _was.get(_root, set())
                    if _root in _last else HM.can_learn(_names[_who], _mv)):
                _move_early.append((run, _at, _move, _who or _rows[_move]))
            if _x and _x[3] == 1 and _who == _pool[_x[1]]:
                # the member its line says to take out when it goes back is in the PC until then
                _waits = {C.line_root(_names[_pool[_x[6][2][1]]])} if _x[6] and _x[6][2] != -1 else set()
                _seats = {C.line_root(t["species"]) for t in sec["team"] if _held_by(t["name"], _at)} - _waits | {_root}
                # the packed stops hold the route's own plus added heals, so a stop's place is
                # at least its route step's
                if len(_seats) > 6 or (_x[6] and 0 <= _x[6][0] < _at[1]): _no_seat.append((run, _at, _who))
check("every field move the walk needs is in its section's table",
      not _unlisted, f"{len(_unlisted)}: {sorted(_unlisted)[:4]}")
check("every field move the walk needs names a Pokémon in hand that can use it there",
      not _move_early, f"{len({(r, a[0], m) for r, a, m, _ in _move_early})} carriers: {_move_early[:4]}")
# And the HM and the badge it asks for (CursorCB_FieldMove, src/party_menu.c) are
# in the bag by then: a redrawn walk once crossed Kindle Road's rocks on the way to the Ember
# Spa, where HM06 is.
_hm_got = {"MOVE_" + m.group(1).upper().replace(" ", "_"): (st["stage"], i) for st in _routej["stages"]
           for i, s in enumerate(st["steps"]) if (m := re.match(r"HM0\d (Cut|Fly|Surf|Strength|Flash|Rock Smash)", s["what"]))}
_gym_of = {g["chapter"].split(" Badge")[0]: g["gym"] for g in P.STAGES if g.get("gym")}
_won = {s["what"].removeprefix("Leader "): (st["stage"], i) for st in _routej["stages"]
        for i, s in enumerate(st["steps"]) if s["what"].startswith("Leader ")}
_hm_early = [(a, E.MOVES[mv]["name"]) for a, ms in _moves_at.items() for mv in ms
             if max(_hm_got.get(mv, (99, 0)), _won.get(_gym_of.get(HM.HM_BADGE[HM._hm_of(mv)]), (99, 0))) >= a]
check("the walk uses a field move only once its HM and badge are in hand",
      len(_won) == 8 and len(_hm_got) == 6 and not _hm_early, f"{len(_won)} {len(_hm_got)} {_hm_early[:6]}")
check("a helper brought along for a field move has a seat, and stays until its last use",
      not _no_seat, str(_no_seat[:4]))
# A party changes at a PC, so the walk has to be able to reach it. A town's Center was
# counted from the corner the walk comes into the town at, but Celadon's Gym is behind a cut
# tree (CeladonCity's object_events, EventScript_CutTree): section 17 opens inside the Gym,
# and its six were "at the PC" before that tree, so a full party left it with nobody named
# for Cut. Where a tree, rock or boulder of the town is still ahead, the PC is past it.
_walled = [(st["stage"], i, s["what"], pc) for st in _routej["stages"] for i, s in enumerate(st["steps"])
           if (pc := _SEC.pc_on_walk(s)) and not s.get("fly") and s["path"][pc[1]][0] == pc[0]
           and not WORLD.center_on_foot(tuple(s["path"][pc[1]]))
           and any(c >= pc[1] and (m, x, y) in _FM._obstacles()[0] for c, m, x, y in _FM._tiles(s["path"]) if m == pc[0])]
_gym_exit = [(pc[1], [c for c, m in _FM.used(s).get("MOVE_CUT", [])]) for st in _routej["stages"] for s in st["steps"]
             if s["path"] and s["path"][0][0] == "CeladonCity_Gym" and (pc := _SEC.pc_on_walk(s)) and pc[0] == "CeladonCity"]
check("no walk changes party at a PC behind a tree, rock or boulder it has still to clear",
      not _walled and _gym_exit and all(cuts and max(cuts) < at for at, cuts in _gym_exit),
      f"{len(_walled)}: {_walled[:4]}  leaving Celadon Gym: {_gym_exit[:3]}")
# The field-move notes name each Pokémon as the player has it there: one the route hands over
# in the same section is still the form its stop names. Section 19 once had a Krabby caught at
# stop 55 taken out of the PC at Vermilion as "Kingler". A helper from outside the party sits
# in Play's party strip while it is along (a strip of four once sat beside "Raticate is already
# in your party"), and one the next section doesn't want is told where to go back in the PC.
_steps_of = {st["stage"]: st["steps"] for st in _routej["stages"]}
def _forms_at(root, stg):
    """The names the route hands this line over as, if it does so in this section."""
    g = _got_at.get(root)
    return g and g[0] == stg and {n for n in _standin.received(_steps_of[stg][g[1]], _names)
                                  if C.line_root(_names[n]) == root}
_caught_as = {n: (st["stage"], i) for st in reversed(_routej["stages"]) for i, s in reversed(list(enumerate(st["steps"])))
              for n in _standin.received(s, _names)}
_misnamed, _no_strip, _no_box, _no_carry, _wrong_verb = [], [], [], [], []
def _boxed_ok(per_stage, back):
    """The member a full party sent to the PC, named [as you have it, as the section calls
    it]: the section it goes back in fields it, and handed it over in the first form."""
    _sec = per_stage.get(str(back[3])) or {"team": []}
    _as, _now = _pool[back[2][1]], _pool[back[2][0]]
    _r = C.line_root(_names[_as])
    # or a member still in the PC from an earlier section, whose seat a helper that walked
    # in with the last party had until the section's first PC: under its name or an earlier form's
    _waited = _got_at.get(_r, (99, 0))[0] < back[3] and (_now == _as or C.evolves_into(_names[_now], _names[_as]))
    return _as in {t["name"] for t in _sec["team"]} and (_now in (_forms_at(_r, back[3]) or ()) or _waited)
def _pp_role_of(row): return {C.line_root(_names[_pool[p[0]]]): p[1] for p in row.get("pp", [])}
for run, per_stage in secs.items():
    _part = run.split("/")
    _packed = (_pl["coreOptions"][_part[1]][_part[2]][int(_part[0][4:])]["s"] if run.startswith("core")
               else _pl["sections"][_part[0]][_part[1]])
    _fielded, _order, _came_with = {}, sorted(int(k) for k, x in per_stage.items() if x), set()
    for stg in _order:
        sec, row = per_stage[str(stg)], _packed[str(stg)]
        _help = {_pool[x[0]]: x for x in row.get("em", [])}
        _team = {C.line_root(t["species"]): t["name"] for t in sec["team"]}
        _told = (sec.get("standIn") or {}).get("start") is not None
        _pp = [_pool[p[0]] for p in row.get("pp", [])]
        _pp_role = {C.line_root(_names[_pool[p[0]]]): p[1] for p in row.get("pp", [])}   # 0 fights, 1 carries
        _carrier = {h["move"]: h for h in sec.get("hms", []) if h.get("species")}
        for mv, x in (x for k in ("earlyMoves", "walkMoves") for x in (sec.get(k) or {}).items()):
            _x, _root = _help[E.MOVES[mv]["name"]], C.line_root(x["species"])
            _h = _carrier.get(mv)       # "use it until <the section's own carrier> joins"
            _until = _h and (_h["by"] if _x[10] == -1 else _pool[_x[10]])
            if _h and _until not in (_forms_at(C.line_root(_h["species"]), stg) or {_h["by"]}):
                _misnamed.append((run, stg, mv, "until", _until))
            _shown, _at = _pool[_x[1] if _x[8] == -1 else _x[8]], (stg, x["at"][0][0])
            # one no section has fielded goes by what the Pokédex rows since its catch made of it
            _grown = {_shown} if _root not in _team and _root not in _fielded and any(
                _FM.grown_as({int(k): [{"from": _pool[d[0]], "to": _pool[d[1]]} for d in x["de"]] for k, x in _packed.items()}, n, g[0], stg) == _shown for n, g in _caught_as.items()
                if g[0] < stg and C.line_root(_names[n]) == _root) else set()
            _ok = (_forms_at(_root, stg) or {_team.get(_root) or _fielded.get(_root)} - {None} or _grown
                   or ({_shown} if _caught_as.get(_shown, _at) < _at else set()))
            if _shown not in _ok: _misnamed.append((run, stg, mv, _shown, sorted(_ok)))
            if _x[6] and _x[6][2] != -1 and not _boxed_ok(per_stage, _x[6]):
                _misnamed.append((run, stg, mv, "boxed", [_pool[n] for n in _x[6][2]]))
            if _x[3] != 1 or _told: continue
            if not _x[9] and _pp_role.get(_root) not in (0, 1):
                _no_strip.append((run, stg, mv, _shown))
            if not (_x[6] or _x[7]) and stg != _order[-1]: _no_box.append((run, stg, mv, _shown))
            if _x[6] and _x[6][0] < 0:
                # it rides into a later section: that one, and any between with no PC, seats
                # it until the PC it goes back at
                _via = [s2 for s2 in _order if stg < s2 <= _x[6][3]]
                if not _via or _via[-1] != _x[6][3]: _no_carry.append((run, stg, mv, _shown, _x[6][3]))
                for s2 in _via:
                    _then = _packed.get(str(s2)) or {}
                    _ride = [c for c in _then.get("ch", []) if c[11] == stg and c[0] == _x[0]]
                    if (len(_ride) != 1 or (_ride[0][6][0] < 0) != (s2 != _x[6][3])
                            or _then.get("si") and _then["si"][9] or _pool[_ride[0][1]] != _shown
                            or not _ride[0][9] and _pp_role_of(_then).get(_root) not in (0, 1)):
                        _no_carry.append((run, stg, mv, _shown, s2))
        for _c in row.get("ch", []):
            if _c[6][2] != -1 and not _boxed_ok(per_stage, _c[6]):
                _misnamed.append((run, stg, "carried", "boxed", [_pool[n] for n in _c[6][2]]))
        _rows = row.get("em", []) + row.get("ch", [])
        # a fill-in the helper keeps out is "put" in the PC if it comes in with the party
        for _e in _rows:
            if _e[9] and _e[9][2] != -1 and not _e[9][0]:
                _in = C.line_root(_names[_pool[_e[9][2]]]) in _came_with
                if _e[9][3] != int(_in): _wrong_verb.append((run, stg, _pool[_e[9][2]], "put" if _in else "leave"))
        _came_with = ({C.line_root(t["species"]) for t in sec["team"]}
                      | {C.line_root(_names[_pool[p[0]]]) for p in row.get("pp", [])})
        _came_with -= {C.line_root(_names[_pool[_e[9][2]]]) for _e in _rows
                       if _e[9] and _e[9][2] != -1 and not (_e[6] and _e[6][0] >= 0)}
        if len(_pp) + sum(1 for x in _rows if x[9] and x[9][1] < 0) > 6:
            _no_strip.append((run, stg, "seven seats"))
        _fielded.update(_team)
check("every field-move note names a Pokémon as the player has it at that stop",
      not _misnamed, f"{len(_misnamed)}: {_misnamed[:4]}")
check("a field-move helper from outside the party sits in Play's party strip while it is along",
      not _no_strip, f"{len(_no_strip)}: {_no_strip[:4]}")
check("a field-move helper the next section doesn't want is told which PC it goes back in",
      not _no_box, f"{len(_no_box)}: {_no_box[:4]}")
check("a helper told to go back in a later section's PC sits in that section's strip until then",
      not _no_carry, f"{len(_no_carry)}: {_no_carry[:4]}")
check("a fill-in a helper keeps out is put in the PC if it comes in with the party, else left there",
      not _wrong_verb, f"{len(_wrong_verb)}: {_wrong_verb[:4]}")
# Oak isn't in his lab until the player steps on Pallet Town's north exit, so the starter
# stop must send them there first. The exit's tiles come from the map, so a guide that
# names the wrong side of town fails too.
_oak_tiles = [e for e in json.load(open(f"{E.REPO}/data/maps/PalletTown/map.json"))["coord_events"]
              if "OakTrigger" in e["script"]]
def _rows_at(x, what):
    """Every packed stop named `what`, wherever a run keeps its route (both approaches)."""
    if isinstance(x, dict):
        return [s for k, v in x.items() for s in (
            [r for r in v if _pool[r[1]] == what] if k == "rt" else _rows_at(v, what))]
    return [s for v in x for s in _rows_at(v, what)] if isinstance(x, list) else []
_starter_rows = _rows_at([_pl["sections"], _pl["coreOptions"]], "Choose your starter")
_runs_shown = sum(len(per) for per in _pl["sections"].values()) + sum(
    len(opts) for per in _pl["coreOptions"].values() for opts in per.values())
check("the starter stop says to meet Oak at the north exit first",
      _oak_tiles and all(e["y"] <= 1 for e in _oak_tiles) and len(_starter_rows) == _runs_shown
      and all(s[12] != -1 and "north exit" in _pool[s[12]] for s in _starter_rows),
      f"{len(_starter_rows)} rows for {_runs_shown} runs, {len(_oak_tiles)} tiles")
# ...and the walk drawn to the starter really goes there.
_to_oak = _routej["stages"][0]["steps"][0]
check("the walk to the starter passes the exit tile where Oak appears",
      _to_oak["what"] == "Choose your starter"
      and {(e["x"], e["y"]) for e in _oak_tiles} & {(x, y) for m, x, y in _to_oak["path"] if m == "PalletTown"},
      str(_to_oak["path"]))
# The first Poké Balls are the five Oak gives for his Parcel, so no catch stop may come
# before it. Read in walking order from each run's own packed stops.
_early_catch, _runs_with_parcel = [], 0
for _run in [r for per in _pl["sections"].values() for r in per.values()] + [
        o["s"]
        for per in _pl["coreOptions"].values() for opts in per.values() for o in opts]:
    for _s in [s for k in sorted((k for k in _run if str(k).isdigit()), key=int)
               for L in _run[k]["legs"] for s in L["rt"]]:
        if _pool[_s[1]].startswith("Deliver the Parcel"): _runs_with_parcel += 1; break
        if _pool[_s[0]] == "catch": _early_catch.append((_pool[_s[1]], _s[2]))
check("no run sends the player to catch Pokémon before the first Poké Balls",
      not _early_catch and _runs_with_parcel == _runs_shown
      and "ITEM_POKE_BALL, 5" in open(f"{E.REPO}/data/maps/PalletTown_ProfessorOaksLab/scripts.inc").read(),
      f"{len(_early_catch)}: {_early_catch[:3]}; {_runs_with_parcel} of {_runs_shown} runs")
# Each of Oak's aides hands his item over only at a number of caught species (his
# scripts.inc, compared with GetPokedexCount). Count what each run has by his stop: the
# route's catch stops, gifts and trades, plus the evolutions of the parties fielded before.
# A run that is short must read how many it is missing at the stop.
# No note excuses the Exp. Share: the route holds that stop back until it has his 50
# (tour.HELD_BACK).
import functools, glob as _glob
def _aide_caught(run, map_name):
    seen = {run_starter}
    for st in _routej["stages"]:
        for x in st["steps"]:
            if x["map"] == map_name and "Oak's aide" in x["what"]:
                for k, sec in run.items():
                    if not sec or int(k) >= st["stage"]: continue
                    for t in sec["team"]:
                        sp = t["species"]
                        while sp:
                            seen.add(sp)
                            sp = av[sp]["from"] if av.get(sp, {}).get("kind") == "evolution" else None
                return len(seen)
            seen |= {NAME_TO_SPECIES[str(n).split(" (")[0]] for n in x.get("species") or []}
            if x["kind"] == "event":
                seen |= {sp for n, sp in NAME_TO_SPECIES.items() if n in x["what"].split(" (give ")[0]}
    return None
# An aide is known by the refusal all five share (data/scripts/aide.inc), not by the name of
# his number, which is CAUGHT, SEEN or OWNED: one whose number can't be read fails below.
_aide_maps = {os.path.basename(os.path.dirname(f)): int((re.findall(r"REQUIRED_\w+_MONS, (\d+)", t) or [0])[0])
              for f in _glob.glob(f"{E.REPO}/data/maps/*/scripts.inc")
              for t in [open(f).read()] if "Aide_EventScript_HaventCaughtEnough" in t}
_aide_stops = [x for x in _walk if "Oak's aide" in x["what"]]
_aide_notes = {s[2]: _pool[s[12]] for per in _pl["sections"]["no"].values() for sec in per.values()
               for L in sec["legs"] for s in L["rt"] if "Oak's aide" in _pool[s[1]] and s[12] != -1}
_aide_short, _aide_least = [], collections.Counter()
for _k, _run in secs.items():
    run_starter = "SPECIES_" + _k.split("/")[-1].upper()
    for _x in _aide_stops:
        _n, _need = _aide_caught(_run, _x["map"]), _aide_maps.get(_x["map"])
        _note = _aide_notes.get(_x["map"], "")
        _aide_least[_x["map"]] = min(_n, _aide_least.get(_x["map"], _n))
        if not _need or f"caught {_need} species" not in _note \
                or _need - _n > (0 if "Exp. Share" in _x["what"] else
                                 int((re.findall(r"catch up to (\d+) more", _note) or [0])[0])):
            _aide_short.append((_k, _x["what"], _n, _need))
for _m, _n in _aide_least.items():               # what the note says the evolutions bring
    _said = re.findall(r"bring it to (\d+) or more", _aide_notes.get(_m, ""))
    if _said and int(_said[0]) != _n: _aide_short.append((_m, "note says", _said[0], _n))
_aide_due = {m for m in _aide_maps if WORLD._map_stage(m) <= P.ROUTE_MAX_STAGE}
check("every run has the species each of Oak's aides asks for, or the stop says how many are missing",
      len(_aide_maps) == 5 and {x["map"] for x in _aide_stops} == _aide_due and not _aide_short,
      f"{len(_aide_short)}: {_aide_short[:3]} {sorted(_aide_due)}")
# Sold finds are the Nuggets, pearls and the like, never the mushrooms (a fee on
# Two Island). The Nugget Bridge Rocket's Nugget has no stop of its own; the
# prospector's is an event stop, on a route that reaches the post-game.
_sold = [src for _, kind, src, _ in _paid["Bulbasaur"] if kind == "sale"]
_nuggets = sum("Nugget" in x["what"] or x.get("enc", "").endswith("_ROCKET_GRUNT_6") for x in _walk)
check("sale-only finds are sold once each, Nugget Bridge's included",
      _sold.count("ITEM_NUGGET") == _nuggets and not any("MUSHROOM" in i for i in _sold),
      f"{_sold.count('ITEM_NUGGET')} sold, {_nuggets} on the route")
# every purchase is a Celadon shop (Game Corner / Dept. Store), so nothing is
# buyable before that city opens.
_corebuys = [b for per in _econ.get("coreBuys", {}).values() for opts in per.values()
             for buys in opts for b in buys]
# a stone for the spare an in-game trade asks for evolved has its own guard ("each evolved
# trade spare...", below); `_stonebuys` are the ones the run's own parties need
_all_stonebuys = _per_run("stoneBuys", "coreStoneBuys")
_stonebuys = {k: [b for b in buys if not b.get("trade")] for k, buys in _all_stonebuys.items()}
_trade_stonebuys = {k: [b for b in buys if b.get("trade")] for k, buys in _all_stonebuys.items()}
_buys = [b for buys in _all_stonebuys.values() for b in buys] + _econ.get("endgame", []) + _tmbuys + _corebuys
check("nothing is buyable before its shop opens",
      all(p.get("stage", 0) >= _econ.get("gcStage", 15) for p in _buys),
      str([p["what"] for p in _buys if p.get("stage", 0) < _econ.get("gcStage", 15)][:5]))
# the run really does buy the coin-only TMs the model now prices (regression on
# the Game Corner / Dept. TM gap)
check("purchasable TMs the run teaches are priced",
      all(b["count"] > 0 and b["unitYen"] > 0 and b["yen"] == b["unitYen"] * b["count"]
          for b in _tmbuys + _corebuys))
# The bill, worked out again from the movesets: a copy for every TM move a line shows
# that its last moveset didn't have, less the free copies found by then. Both
# approaches: every run in `secs`, core options and their helpers included.
_sup = {r["name"]: r for r in json.load(open(f"{OUT}/tmSupply.json")).values()}
def _bill_of(per):
    last, taught, bill = {}, collections.Counter(), collections.Counter()
    for st in sorted(int(k) for k, sec in per.items() if sec):
        for t in per[str(st)]["team"]:
            root = C.line_root(t["species"])
            for mv in t["moves"]:
                nm = mv["name"]
                if nm in last.get(root, []) or not mv["src"].startswith("TM"): continue
                got = [s for s in _sup[nm]["sources"]
                       if s["kind"] not in ("shop", "Game Corner") and s["stage"] <= st]
                if taught[nm] < len(got): taught[nm] += 1
                elif _sup[nm]["repeatable"] and st >= 15: bill[(st, nm)] += 1
            last[root] = [mv["name"] for mv in t["moves"]]
    return bill
_bills = _per_run("tmBuys", "coreBuys")
_bill_bad = [k for k in secs if {(b["stage"], b["what"]): b["count"] for b in _bills.get(k, [])}
             != dict(_bill_of(secs[k]))]
check("the TM bill matches the movesets in every run, core options included",
      set(_bills) == set(secs) and not _bill_bad, str(_bill_bad[:4]))
# The stones, worked out again: the route finds each store stone where the decomp puts
# it, and a party's stone evolution is billed exactly when no stone is left from an
# earlier section. What only the Pokédex wants waits for the found stones that remain,
# and buys one only where none does; its guide row comes after the pickup it names.
_SHOP = {"ITEM_FIRE_STONE": "Fire Stone", "ITEM_WATER_STONE": "Water Stone",
         "ITEM_THUNDER_STONE": "Thunder Stone", "ITEM_LEAF_STONE": "Leaf Stone"}
_balls = open(f"{E.REPO}/data/scripts/item_ball_scripts.inc").read()
def _placed(mp):
    """Store stones on one map: item balls by their script, hidden ones by the map."""
    txt = open(f"{E.REPO}/data/maps/{mp}/map.json").read()
    ball = [i for s, i in re.findall(r"(\w+)::\s+finditem (ITEM_\w+)", _balls) if f'"{s}"' in txt]
    return sorted(i for i in ball + re.findall(r'"item": "(ITEM_\w+)"', txt) if i in _SHOP)
_stone_at = {i: [(s["stage"], x["map"]) for s in _routej["stages"] for x in s["steps"]
                 if x["kind"] in ("item", "hidden") and x["what"] == n] for i, n in _SHOP.items()}
_stone_maps = {m for got in _stone_at.values() for _, m in got}
_stone_map_bad = [m for m in _stone_maps
                  if _placed(m) != sorted(i for i, got in _stone_at.items() for _, g in got if g == m)]
check("every evolution stone the route finds is one the decomp places there",
      len(_stone_maps) > 0 and not _stone_map_bad, str(_stone_map_bad))
# Where each purchase is made, worked out again from the walk: the last time the route is
# in Celadon City before the section's first trainer, or a flight after that, marked as a
# trip.
_econ_raw = json.load(open(f"{OUT}/economy.json"))     # places as route steps; the payload has stops
_steps_at = {s["stage"]: s["steps"] for s in _routej["stages"]}
_in_city = [(s, i) for s, xs in _steps_at.items() for i, x in enumerate(xs)
            if "CeladonCity" in [p[0] for p in x.get("path") or []]]
def _before(st):
    return st, next((i for i, x in enumerate(_steps_at[st]) if x["kind"] == "trainer"), 99)
def _shop_by(st): return max(p for p in _in_city if p <= _before(st))
def _uses(run, st, name, mv):
    """(line, PP its planned fights spend on a move) from section st until it is dropped."""
    line, total = next(C.line_root(t["species"]) for t in run[str(st)]["team"] if t["name"] == name), 0
    for s in sorted(int(s) for s, sec in run.items() if sec and int(s) >= st):
        for t in run[str(s)]["team"]:
            if C.line_root(t["species"]) != line: continue
            if mv not in [m["name"] for m in t["moves"]]: return line, total
            # a League backup counts by how many replays throw it, as economy prices it
            total += sum(m["used"] or 0 for m in t["moves"] if m["name"] == mv) or sum(
                x["move"] == mv and x.get("bySpecies") == t["species"] for f in run[str(s)]["log"] for x in f["steps"]
            ) or sum(m.get("replayUse", 0) for m in t["moves"] if m["name"] == mv)
    return line, total
# (yen, coins) a copy costs: the prize counter's coins, else the item's price
_price = {E.ITEMS[i]["name"]: (E.ITEMS[i]["price"], 0) for i in _SHOP}
for _r in _TM.extract().values():
    _c = next((s["cost"] for s in _r["sources"] if s["kind"] == "Game Corner"), 0)
    _price[_r["name"]] = (_c * EC.COIN_YEN if _c else E.ITEMS[_r["item"]]["price"], _c)
_place_bad, _order_bad, _queues = [], [], {}
for _k, _run in secs.items():
    _mode = _k.split("/")
    _pick = lambda e, a, b: (e[b][_mode[1]][_mode[2]][int(_mode[0][4:])] if _k.startswith("core")
                             else e[a][_mode[0]][_mode[1]])
    _rows, _sent = ([b for a in (("stoneBuys", "coreStoneBuys"), ("tmBuys", "coreBuys")) for b in _pick(e, *a)]
                    for e in (_econ_raw, _econ))
    _packed_run = (_pl["coreOptions"][_mode[1]][_mode[2]][int(_mode[0][4:])]["s"] if _k.startswith("core")
                   else _pl["sections"][_mode[0]][_mode[1]])
    _lines, _queue = [], []
    _six = ({C.line_root(s) for s in _core_raw[_mode[1]][_mode[2]][int(_mode[0][4:])]["team"]}
            if _k.startswith("core") else set())
    _walked = {(int(s), h["to"]) for s, sec in _run.items()
               for h in ((sec or {}).get("standIn") or {}).get("hops", []) if not h["ok"]}
    for _n_row, (_b, _p) in enumerate(zip(_rows, _sent)):
        # what the page shows costs what the shop's own tables say
        if (_p["what"], _p["stage"], _p.get("unitYen", _p["yen"]), _p["yen"], _p["coins"]) != (
                _b["what"], _b["stage"], _price[_b["what"]][0], _price[_b["what"]][0] * _b.get("count", 1),
                _price[_b["what"]][1] * _b.get("count", 1)):
            _place_bad.append((_k, _b["what"], "price", _p["yen"]))
        _opts = [_shop_by(_b["stage"])]
        _opts += [(s, i) for s, xs in _steps_at.items() for i, x in enumerate(xs)
                  if _opts[0] < (s, i) <= _before(_b["stage"]) and x.get("fly")
                  and x["fly"] != "CeladonCity" and (s, x["fly"]) not in _walked]
        _each = [(tuple(a[:2]), a[5]) for a in _b["at"] for _ in range(a[2])]
        for _who, (_pt, _can) in zip(_b["teaches"], _each):
            _worth = _uses(_run, _b["stage"], _who, _b["what"]) if "count" in _b else None
            if (_can == 2) != (_worth is not None and not _worth[1]):
                _place_bad.append((_k, _b["what"], _who, "optional is for a move no battle uses"))
            _key = (0, 0) if _worth is None else (1 if _worth[0] in _six else 2, -_worth[1])
            _queue.append((_key, _b["stage"], _n_row, _b.get("unitYen", _b["yen"]), _pt, _can, _opts, _b["what"]))
        if sum(a[2] for a in _b["at"]) != _b.get("count", 1): _place_bad.append((_k, _b["what"], "copies"))
        for (_s, _i, _n, _trip, _left, _can), (_s2, _stop, *_rest) in zip(_b["at"], _p["at"]):
            _lines.append(((_s, _i), -_left, _n * _b.get("unitYen", _b["yen"]), _can, _b))
            _x = _steps_at[_s][_i]
            _stops = [x for leg in _packed_run[str(_s)]["legs"] for x in leg["rt"]]
            if (_s, _i) not in (_opts[1:] if _trip else _opts[:1]):
                _place_bad.append((_k, _b["what"], _b["stage"], (_s, _i)))
            if _s != _s2 or _rest != [_n, _trip, _left, _can] or _stops[_stop][2] != _x["map"] \
                    or (_x["what"] and _pool[_stops[_stop][1]] != _x["what"]):
                _place_bad.append((_k, _b["what"], "stop", _s, _stop))
    # What the run has in hand for a TM or stone, worked out here and not taken from the
    # rule under test (economy.earned): what it is paid (economy.cash) less the Poké
    # Balls and healing items the Money tab lists by then (economy.json's own rows, each
    # replayed against the purse and the bag further down). Such a buy is made on the walk to its
    # step, so it is gone from the money of that step's own shop visit.
    _paid_in = EC.cash(graph, _routej, _k.split("/")[-1], _run)
    _ball_rows = [(b["stage"], b["stop"], b["yen"]) for keys in (("ballBuys", "coreBallBuys"), ("itemBuys", "coreItemBuys"))
                  for b in _pick(_econ_raw, *keys)]
    _bought = [(pt, yen) for pt, _, yen, can, _ in _lines if can == 1]
    # the Poké Balls and healing items the Money tab has the run buy by then are out of the same purse
    _balls_by = lambda pt: sum(y for s, i, y in _ball_rows if (s, i) <= pt)
    _left_at = {pt: sum(y for s, i, y in _paid_in if (s, i) < pt) - sum(y for q, y in _bought if q <= pt) - _balls_by(pt)
                for pt in {l[0] for l in _lines}}
    # the money left is what following the list really leaves, Poké Balls and all: never
    # below zero, and a copy that isn't bought takes nothing
    for _pt, _end in _left_at.items():
        _now = _end + sum(y for q, y in _bought if q == _pt)
        for _neg, _yen in sorted((l[1], l[2]) for l in _lines if l[0] == _pt and l[3] == 1):
            _now -= _yen
            if -_neg != _now or _now < 0: _place_bad.append((_k, _pt, "money left", -_neg, _now))
    for _pt, _neg, _, _can, _b in _lines:
        if _can != 1 and -_neg != _left_at[_pt]: _place_bad.append((_k, _pt, "a skipped copy takes money"))
    _queues[_k] = _queue                 # who gets the money first: below, with the ball plans
check("every Celadon purchase is listed at the route's last visit before it is needed, or on a marked trip",
      len(_in_city) > 0 and not _place_bad, str(_place_bad[:4]))
check("the Money tab names every section the route is in Celadon",
      _econ["visits"] == sorted({s for s, _ in _in_city}), str(_econ["visits"]))

# Poké Balls (balls.py), per run: the throws follow what the run's own party can do to
# each catch (weaken.py). Each buy is at a shop the stop's walk passes, selling that ball
# by then (its pokemart list; Viridian only after the Parcel, Two Island's Ultra Balls
# only after Lostelle). The money is one purse: every stone and TM copy the Money tab has
# the run buy (economy.json, each at its own route point) and every ball buy, replayed in
# route order against what the run is paid, never take it below zero. The balls come
# first: every planned catch is funded before any TM or stone (economy.held is the plan's
# own buys, taken out of `earned`), so a ball buy is cut (`broke`) only where the run had
# not the price of one ball more in hand, over what the healing items bought at that stop
# cost (healing.py), TMs or no TMs. A catch runs the bag short only
# where no shop selling its ball has opened since the game began, or the last pass of
# one was cut that way: a run is not left short where a mart was open and it had money.
import balls as _BALLS
import celadon as _CEL
import ball_pool as _POOL
_POOL.prepare(graph, _routej, secs, CORE_TEAMS)                # worked out here, never read from economy.py's
_ball_plans = {_k: EC.ball_plan(graph, _routej, _k.split("/")[-1], _run, CORE_TEAMS.get(_k, ()))
               for _k, _run in secs.items()}
_bp = next(iter(_ball_plans.values()))       # for what is the route's alone: the trades' catches
_stops = {(st["stage"], i): x for st in _routej["stages"] for i, x in enumerate(st["steps"])}
_order = sorted(_stops)
_bad_buy, _late_short, _ball_debt, _bag_bad, _master_bad, _dominated = [], [], [], [], [], []
SHORT_UNTIL = 5              # Mt. Moon: the last section a run is too poor for its balls in
_spare_seen = 0              # found balls named on a one-chance catch
_pocket_seen = 0             # passes cut with a ball's price in hand: the healing items' money kept
_short_seen = collections.Counter()      # short catches: {False: after a pass that was cut, True: before any shop}
_without = {}                            # run -> (its plan without Moltres's Ultra Balls, the TMs and stones it buys)
_mix_bag = {}                            # run -> the bag as the catch thrown at with Ultra and Poké Balls begins
_bag_before = {}                         # (run, stage, step, species, nth) -> the named ball in the bag as the catch begins
_ballbuys, _itembuys = _per_run("ballBuys", "coreBallBuys"), _per_run("itemBuys", "coreItemBuys")
# economy.json itself: the page's copy has each purchase at a stop of the walk, not a route step
def _raw_run(runs, core):
    out = {f"{m}/{s}": x for m, per in _econ_raw.get(runs, {}).items() for s, x in per.items()}
    out.update({f"core{i}/{m}/{s}": x for m, per in _econ_raw.get(core, {}).items()
                for s, opts in per.items() for i, x in enumerate(opts)})
    return out
_shop_rows = {keys: _raw_run(*keys) for keys in (("tmBuys", "coreBuys"), ("stoneBuys", "coreStoneBuys"), ("ballBuys", "coreBallBuys"), ("itemBuys", "coreItemBuys"))}
_ON_THE_WAY = ("ballBuys", "itemBuys")   # bought at a Mart stop, where the others are placed by economy.place_purchases
def _purse_low(cash, spends):
    """The lowest the money gets: `cash` and `spends` are [(stage, step, yen)]; what is
    spent at a point is paid from what was earned before it (celadon.in_hand)."""
    low, have = 0, 0
    for _st, _i, _out, _yen in sorted([(st, i, 1, y) for st, i, y in cash] + [(st, i, 0, y) for st, i, y in spends]):
        have += -_yen if _out == 0 else _yen
        low = min(low, have)
    return low
# What each shop sells, read here from the maps' own scripts and not from balls.py: a
# `pokemart <list>` command and the `.2byte ITEM_*` lines under that label. A shop opens
# late or sells more later by a flag its script reads: Viridian's clerk hands over the
# Parcel first (VAR_MAP_SCENE_VIRIDIAN_CITY_MART), Two Island's stalls add Ultra Balls
# after Lostelle (TwoIsland_EventScript_SetShopStateAfterLostelleRescue).
_PF = os.environ.get("LGMAX_POKEFIRERED", os.path.expanduser("~/pokefirered"))
_BALL_ITEMS = {"ITEM_POKE_BALL": "Poke", "ITEM_GREAT_BALL": "Great", "ITEM_ULTRA_BALL": "Ultra"}
@functools.lru_cache(maxsize=None)
def _shop_items(mart):
    """[{ITEM_*}] of every list a map's clerks open, in the script's order."""
    src = open(f"{_PF}/data/maps/{mart}/scripts.inc").read()
    out = []
    for label in dict.fromkeys(re.findall(r"^\s*pokemart (\w+)", src, re.M)):
        body = re.split(r"^\w+::?", src.split(f"{label}::", 1)[1], maxsplit=1, flags=re.M)[0]
        out.append(set(re.findall(r"\.2byte (ITEM_\w+)", body)))
    return out
def _shop_lists(mart): return [{_BALL_ITEMS[i] for i in items if i in _BALL_ITEMS} for items in _shop_items(mart)]
_BALL_YEN = {_BALL_ITEMS[i["itemId"]]: i["price"] for i in json.load(open(f"{_PF}/src/data/items.json"))["items"] if i.get("itemId") in _BALL_ITEMS}
def _shop_town(mart):
    """The outdoor map its door leads out to (a floor of Celadon's store through its 1F)."""
    if os.path.exists(f"{_PF}/data/maps/{mart}/map.json") and "_" not in mart: return mart
    return mart.split("_")[0] if mart != "IndigoPlateau_PokemonCenter_1F" else "IndigoPlateau_Exterior"
def _sold_at(mart, before):
    """The balls a shop sells once the stops named in `before` are done."""
    lists = _shop_lists(mart)
    if mart == "ViridianCity_Mart" and not any(w.startswith("Deliver the Parcel") for w in before): return set()
    if mart == "TwoIsland" and not any("Lostelle" in w for w in before): return lists[0]
    return set().union(*lists)
for _k, _plan in _ball_plans.items():
    for _b in _plan["buys"]:
        _there = _stops[(_b["stage"], _b["step"])]
        _maps = {p[0] for p in _there["path"]} | {_there["map"]}
        if not {_b["mart"], _shop_town(_b["mart"])} & _maps \
                or _b["ball"] not in _sold_at(_b["mart"], [_stops[k]["what"] for k in _order if k < (_b["stage"], _b["step"])]) \
                or _b["yen"] != _b["count"] * _BALL_YEN[_b["ball"]]:
            _bad_buy.append((_k, _b["stage"], _b["step"], _b["mart"], _b["ball"], "by the shop's own script"))
        _town, _sold = _BALLS.marts()[_b["mart"]]
        _s = _stops[(_b["stage"], _b["step"])]
        _here = _BALLS._passes(_s)
        _seen_stops = {_stops[k]["what"] for k in _order if k < (_b["stage"], _b["step"])}
        _sold = (_BALLS.STOCK_UNTIL[_b["mart"]][1]
                 if _b["mart"] in _BALLS.STOCK_UNTIL and _BALLS.STOCK_UNTIL[_b["mart"]][0] not in _seen_stops else _sold)
        if (not (_b["mart"] in _here or _town in _here) or _b["ball"] not in _sold
                or (_b["mart"] in _BALLS.SHOP_AFTER and _BALLS.SHOP_AFTER[_b["mart"]] not in _seen_stops)
                or _b["yen"] != _b["count"] * _BALLS.price(_b["ball"])):
            _bad_buy.append((_k, _b["stage"], _b["step"], _b["mart"], _b["ball"]))
    if [(b["stage"], b["stop"], b["ball"], b["count"], b["yen"]) for b in _ballbuys.get(_k, [])] != \
            [(b["stage"], b["step"], b["ball"], b["count"], b["yen"]) for b in _plan["buys"]]:
        _bad_buy.append((_k, "the Money tab's buys are not the plan's"))
    if [(b["stage"], b["stop"], b["item"], b["count"], b["yen"], b["kind"]) for b in _itembuys.get(_k, [])] != \
            [(b["stage"], b["step"], b["item"], b["count"], b["yen"], "League items" if b.get("league") else "Healing items") for b in _plan["heals"]]:
        _bad_buy.append((_k, "the Money tab's healing items are not the plan's"))
    _cash = EC.cash(graph, _routej, _k.split("/")[-1], secs[_k])
    # every purchase the Money tab bills the run, where it says it is made
    _spends = [(x[0], x[1], x[2] * b.get("unitYen", b["yen"])) for keys, rows in _shop_rows.items() if keys[0] not in _ON_THE_WAY
               for b in rows.get(_k, []) for x in b["at"] if x[-1] == EC.BUY]
    _spends += [(b["stage"], b["stop"], b["yen"]) for keys, rows in _shop_rows.items() if keys[0] in _ON_THE_WAY for b in rows.get(_k, [])]
    if _purse_low(_cash, _spends) < 0: _ball_debt.append((_k, _purse_low(_cash, _spends)))
    # a pass is cut only with less than one ball's price in hand over what that stop's
    # healing items cost, bought or not (which a catch that must be made does not leave them:
    # the guard on the short catches below): all the run was paid before that step, less the
    # balls bought by then and the healing items bought before it (nothing else: both come
    # before the TMs)
    def _hand_at(pt, _cash=_cash, _plan=_plan):
        return sum(y for st, i, y in _cash if (st, i) < pt) - sum(b["yen"] for b in _plan["buys"] if (b["stage"], b["step"]) <= pt) \
            - sum(b["yen"] for b in _plan["heals"] if (b["stage"], b["step"]) < pt)
    def _kept_for_items(pt, _plan=_plan):
        return sum(b["yen"] for b in _plan["heals"] if (b["stage"], b["step"]) == pt) \
            + sum(b["missing"] * E.ITEMS[b["item"]]["price"] for b in _plan["healCut"] if (b["stage"], b["step"]) == pt)
    for _x in _plan["broke"]:
        _pt = (_x["stage"], _x["step"])
        if _hand_at(_pt) >= _BALLS.price(_x["ball"]) + _kept_for_items(_pt) or _x["pocket"] != _hand_at(_pt):
            _bad_buy.append((_k, *_pt, _x["ball"], f"cut with {_hand_at(_pt)} yen in hand"))
        _pocket_seen += _hand_at(_pt) >= _BALLS.price(_x["ball"])
    # what the plan spends is what the TMs are planned around: held where it is bought
    _kept = collections.Counter()
    for _b in _plan["buys"] + _plan["heals"]: _kept[(_b["stage"], _b["step"])] += _b["yen"]
    # (the TMs' plan holds the Poké-Ball-only plan's buys: the Ultra Balls for the last bird
    # come out of what the TMs leave, and never go into it. The guard on them is below)
    _mix_c = next((c for c in _plan["catches"] if c.get("mix")), None)
    if _mix_c: _kept = collections.Counter()
    # (both worked out here, while this run's plan is still kept: balls.KEPT_PLANS)
    if _mix_c: _without[_k] = _BALLS.plan(_routej, secs[_k], _cash), EC.purchases(graph, _routej, _k.split("/")[-1], secs[_k], CORE_TEAMS.get(_k, ()))
    for _b in _without[_k][0]["buys"] + _without[_k][0]["heals"] if _mix_c else (): _kept[(_b["stage"], _b["step"])] += _b["yen"]
    # The money goes by worth: stones, the chosen six, then the move used most. So a copy is
    # skipped only if it doesn't fit beside the ones worth more, wherever they are bought.
    # The purse is the one the TMs are placed on: what the run is paid less the buys above,
    # without the Ultra Balls, which take what the TMs leave (and change the Poké Balls bought).
    _earned = _cash + [(s, i, -y) for (s, i), y in _kept.items()]
    def _purse(pt, _earned=_earned): return sum(y for s, i, y in _earned if (s, i) < pt)
    _ahead = []
    for _, _, _, _unit, _pt, _can, _opts, _what in sorted(_queues[_k], key=lambda q: q[:3]):
        if _can == 1: _ahead.append((_pt, _unit))
        elif _can == 0 and any(min([_purse(q) - sum(y for a, y in _ahead if a <= q)
                                    for q in [p, *(a for a, _ in _ahead if a > p)]]
                                   # and the money held for a trade's catch at or after it stays there
                                   + [sum(y for s, i, y in _earned if (s, i) < h or (s, i) == h and y < 0)
                                      - sum(y for a, y in _ahead if a <= h)
                                      for h in {(s, i) for s, i, y in _earned if y < 0} if h >= p]) >= _unit for p in _opts):
            _order_bad.append((_k, _what, _pt, "skipped for a copy worth less"))
    if EC.held(graph, _routej, _k.split("/")[-1], secs[_k]) != [(st, i, y) for (st, i), y in sorted(_kept.items())] \
            or sum(y for *_, y in EC.earned(graph, _routej, _k.split("/")[-1], secs[_k])) != sum(y for *_, y in _cash) - sum(_kept.values()):
        _bad_buy.append((_k, "the money held is not the plan's buys"))
    for _c in _plan["short"]:
        # The last pass, up to the catch, of a shop the plan dealt with for the ball it
        # chose for this catch (`want`: what is thrown may be a better one the bag picked
        # up) or a better one. One thing excuses the shortfall: that pass was cut for that
        # very ball, with less than its price in hand: over the healing items' money for a
        # catch that can be made any day, and with nothing kept for one that
        # cannot (`must`: a one-chance battle, the one a later catch's plan fetches, or
        # one a trade asks for). A cut of another, dearer ball does not: a Poké Ball catch is
        # not short because the money did not reach a Great Ball.
        _last = max(((x["stage"], x["step"], kind, x["ball"]) for kind, xs in (("buy", _plan["buys"]), ("cut", _plan["broke"]))
                     for x in xs if x["ball"] in _BALLS.BETTER[_c["want"]]
                     and (x["stage"], x["step"]) <= (_c["stage"], _c["step"])), default=None)
        _short_seen[_last is None] += 1
        _is_must = any(c["missing"] and (c["stage"], c["step"], c["species"]) == (_c["stage"], _c["step"], _c["species"])
                       and (c.get("once") or c.get("feeds") or c.get("trade")) for c in _plan["catches"])
        # past Mt. Moon the run has the money: nothing later is short at all
        if _c["stage"] > SHORT_UNTIL: _late_short.append((_k, _c["stage"], _c["step"], _c["species"], _c["missing"], f"short after section {SHORT_UNTIL}"))
        if bool(_c.get("must")) != _is_must: _late_short.append((_k, _c["stage"], _c["step"], _c["species"], "must"))
        if _last and (_last[2] != "cut" or _last[3] != _c["want"] or _hand_at(_last[:2]) >= _BALLS.price(_c["want"])
                      + (0 if _is_must else _kept_for_items(_last[:2]))):
            _late_short.append((_k, _c["stage"], _c["step"], _c["species"], _c["ball"], _last))
    # and the bag is short by no more than the money cut: after each pass that was cut,
    # the throws the catches miss up to the next pass that sells that ball are within what
    # the pass could not pay for (a buy is rounded up, so a ball's worth of slack per ball)
    for _x in _plan["broke"]:
        _pt = (_x["stage"], _x["step"])
        if any((b["stage"], b["step"]) == _pt and (b["mart"], b["ball"]) > (_x["mart"], _x["ball"]) for b in _plan["broke"]): continue
        # (the next pass, bought at or cut in its turn: with the money gone, the one after
        # a cut pass is often cut to nothing, and what is missed after it is its own)
        _next = min(((b["stage"], b["step"]) for bs in (_plan["buys"], _plan["broke"]) for b in bs
                     if (b["stage"], b["step"]) > _pt and b["ball"] in _BALLS.BETTER[_x["ball"]]), default=(10 ** 6, 0))
        _missed = sum(c["missing"] for c in _plan["short"] if _pt <= (c["stage"], c["step"]) < _next and c["ball"] == _x["ball"])
        _cut = sum(b["missing"] for b in _plan["broke"] if (b["stage"], b["step"]) == _pt and b["ball"] == _x["ball"])
        if _missed > _cut + 1e-6: _late_short.append((_k, *_pt, _x["ball"], f"short {_missed:.2f}, cut {_cut}"))
    # The Master Ball is Mewtwo's (balls.RESERVED): nothing on the route is planned with it.
    _master_bad += [(_k, c["stage"], c["step"], c["species"]) for c in _plan["catches"]
                    if c["ball"] == "Master" and c["species"] != _BALLS.RESERVED]
    # Money plus time: no catch throws a ball when another it could have had there (sold
    # by a shop passed, or picked up) is both cheaper for the catch and fewer throws.
    for _c in _plan["catches"]:
        if _c.get("mix"): continue      # the owner's rule for the last bird, not a price (balls.ULTRAS_FOR)
        _mine_yen = _c["throws"] * _BALLS.price(_c["ball"])
        for _b in _c["reach"]:
            _n = _c["odds"][_b]
            if _b != _c["ball"] and _n < _c["throws"] - 1e-9 and _n * _BALLS.price(_b) < _mine_yen - 1e-9:
                _dominated.append((_k, _c["stage"], _c["step"], _c["species"], _c["ball"], _b))
    # The bag, walked again from the route and the plan's own records: Oak's five, the
    # Master Ball, each ball the route picks up, each buy on the walk to its step, less
    # the throws each catch takes (`used`: the ball its line names, then a better one).
    # It never goes below zero, the throws taken are the catch's less the ones it is short,
    # the count each catch reports is the bag's, and a catch that goes on to a better ball
    # or is short leaves in the bag no more of a ball than the catches for in-game trades
    # and the one-chance ones still ahead take of it: those are kept back (the trade needs
    # its Pokémon, and a battle that cannot be had again had its balls bought for it).
    _bag = collections.Counter()
    _short = {(c["stage"], c["step"], c["species"]) for c in _plan["short"]}
    for _pt in _order:
        _s = _stops[_pt]
        if _s["what"] == _BALLS.OAK_STOP: _bag["Poke"] += _BALLS.OAK_BALLS
        if _s["what"] == _BALLS.MASTER_STOP: _bag["Master"] += 1
        if _s["kind"] in ("item", "hidden") and _s["what"] in _BALLS.FOUND: _bag[_BALLS.FOUND[_s["what"]]] += 1
        for _b in _plan["buys"]:
            if (_b["stage"], _b["step"]) == _pt: _bag[_b["ball"]] += _b["count"]
        for _n_c, _c in enumerate(_plan["catches"]):
            if (_c["stage"], _c["step"]) != _pt: continue
            _key = (*_pt, _c["species"])
            if _bag[_c["ball"]] < 1e-9 and _key not in _short: _bag_bad.append((_k, *_key, "names a ball not in the bag"))
            _bag_before[_k, _n_c] = _bag[_c["ball"]]
            if _c.get("mix"): _mix_bag[_k] = dict(_bag)
            _chain = ["Ultra", "Poke"] if _c.get("mix") else list(_BALLS.BETTER.get(_c["ball"], ()))
            if set(_c["used"]) - set(_chain): _bag_bad.append((_k, *_key, "throws a ball worse than its line names"))
            if abs(sum(_c["used"].values()) - (_c["throws"] - _c["missing"])) > 1e-6:
                _bag_bad.append((_k, *_key, "the throws taken from the bag are not the catch's"))
            for _x, _use in _c["used"].items():
                if _use > _bag[_x] + 1e-6: _bag_bad.append((_k, *_key, f"throws {_use - _bag[_x]:.2f} {_x} the bag does not hold"))
                _bag[_x] -= _use
            for _n_x, _x in enumerate(_chain):
                # (the mix's throws are averages: caught early, it leaves Ultra Balls, and only a
                # battle that used them all goes on to Poké Balls. The Poké Balls it leaves are
                # held to what it was owed, below: _mix_bag)
                if _c.get("mix") and _x == "Ultra": continue
                _went_on = _c["missing"] or any(_c["used"].get(_y) for _y in _chain[_n_x + 1:])
                _for_trades = sum(x["used"].get(_x, 0) for x in _plan["catches"][_n_c + 1:] if x.get("trade") or x.get("once"))
                if _went_on and _bag[_x] > _for_trades + 0.01:
                    _bag_bad.append((_k, *_key, f"leaves {_x} in the bag that no trade's catch is waiting for"))
            if abs(_bag[_c["ball"]] - _c["left"]) > 1e-6: _bag_bad.append((_k, *_key, f"reports {_c['left']}, holds {_bag[_c['ball']]:.1f}"))
    # the found balls a line says to throw first are there, and are nobody else's
    for _x in ("Great", "Ultra"):
        _there, _lines = 0.0, [(c["stage"], c["step"], c) for c in _plan["catches"]]
        for _pt in _order:
            _s = _stops[_pt]
            _there += _s["kind"] in ("item", "hidden") and _BALLS.FOUND.get(_s["what"]) == _x
            _there += sum(b["count"] for b in _plan["buys"] if (b["stage"], b["step"]) == _pt and b["ball"] == _x)
            for _st, _i, _c in _lines:
                if (_st, _i) != _pt: continue
                _n_sp = (_c.get("spare") or {}).get(_x, 0)
                _there -= _c["used"].get(_x, 0) + _n_sp; _spare_seen += _n_sp
                if _there < -1e-6 or _n_sp and not _c.get("once"): _bag_bad.append((_k, *_pt, _c["species"], _x, "a spare ball the bag has not got to spare"))
    if _bag["Master"] != 1: _master_bad.append((_k, "the bag ends with", _bag["Master"]))
    if collections.Counter((c["stage"], c["step"], c["species"]) for c in _plan["catches"] if c["missing"]) != \
            collections.Counter((c["stage"], c["step"], c["species"]) for c in _plan["short"]):
        _bag_bad.append((_k, "the short catches are not the ones that miss throws"))
# Healing items (healing.py): on the same stops, out of the same purse (the guards above).
# Here: each is sold at a shop the walk passes, by then, at its price; and the bag, walked
# again with the route's own pickups, the plan's buys and dice of its own, is enough and no
# more. From each shop on, up to the next that sells the kind, it lacks a Potion of
# that shop that would help, or a cure, in no more than 1 - SURE of the plays (where the money reached), and the
# last one bought is used in no fewer; the same for the League's own bag, over what the walk
# leaves. A pickup counted twice, a shop passed by or a buy too many shows in either.
import healing as _HEAL
HEAL_PLAYS = 300
# two samples of 300 plays, at 15 in 100, differ by 3 in 100 (one sigma); the runs have about
# a thousand such numbers
HEAL_MARGIN = 0.1
_MEDICINE = {E.ITEMS[i]["name"]: i for i in (*_HEAL.HP, *_HEAL.CURES, *_HEAL.REVIVES, *_HEAL.X_ITEMS)}
_league_first = next((q for q in _order if _stops[q]["kind"] == "trainer" and q[0] == 32), (10 ** 6, 0))
def _items_at(pt):
    """{item: shop} a stop's walk passes a shop for, by the shops' own scripts."""
    maps = {p[0] for p in _stops[pt]["path"]} | {_stops[pt]["map"]}
    before = [_stops[q]["what"] for q in _order if q < pt]
    out = {}
    for mart in sorted(_BALLS.drugstores()):
        if not {mart, _shop_town(mart)} & maps: continue
        lists = _shop_items(mart)
        if mart == "ViridianCity_Mart" and not any(w.startswith("Deliver the Parcel") for w in before): continue
        # Two Island: one more list each time the story moves on; the third waits for the League
        if mart == "TwoIsland": lists = [lists[1 if any("Lostelle" in w for w in before) else 0]]
        for i in set().union(*lists): out.setdefault(i, mart)
    return out
# The trials heal wherever the solver has the party healed: a section that starts warm
# (sections.cold_stage_starts) is healed between the last trainer before it and its first. A
# Center passed after a section's last trainer was once left out, and the hurt it had healed was
# paid for in Potions.
_heal_run = next(iter(CORE_TEAMS), next(iter(secs)))
_heal_acts = _HEAL.script(_routej, secs[_heal_run], _BALLS.hand(_routej, secs[_heal_run]),
                          _BALLS._setting_of(_routej, secs[_heal_run])[2]["states"])
_unhealed, _at, _since, _n = [], 0, True, 0
for _st in _routej["stages"]:
    _first = True
    for _s in _st["steps"]:
        _since = _since or _heal_acts[_at]["heal"]
        if _s["kind"] == "trainer":
            if _first and not _since and _st["stage"] not in _SEC.cold_stage_starts(): _unhealed.append(_st["stage"])
            _n += _first; _first, _since = False, _heal_acts[_at]["after"]
        _at += 1
check("the healing trials start a section healed wherever the solver does", _n and not _unhealed, f"{_n} sections, {_unhealed}")
# A wild Pokemon hits without the player's badge boosts (ShouldGetStatBadgeBoost, src/pokemon.c)
# and with its Attack lowered by our Intimidate.
_wild_foe, _all_badges = E.make_mon("SPECIES_RATICATE", 30), {"atk": True, "def": False, "spatk": True, "spdef": False}
_top = lambda sp, b: _HEAL._wild_acts(_wild_foe, _O.player_mon(sp, 30), b)[1]
_plain = max(p["max"] for mv in _wild_foe["moves"] if E.MOVES[mv]["power"] > 0
             for p in [E.move_profile(_wild_foe, _O.player_mon("SPECIES_GYARADOS", 30), mv, {})] if p and not p["immune"])
check("in the healing trials a wild Pokemon has no badge boosts, and our Intimidate lowers its Attack",
      _top("SPECIES_PIKACHU", _all_badges) == _top("SPECIES_PIKACHU", {**_all_badges, "atk": False, "spatk": False})
      and 0 < _top("SPECIES_GYARADOS", _all_badges) < _plain, f"{_top('SPECIES_GYARADOS', _all_badges)} of {_plain}")
_items_sold = {pt: _items_at(pt) for pt in _order}
_kinds = {i: ("hp",) if i in _HEAL.HP and i not in _HEAL.CURES else tuple(sorted(_HEAL.CURES[i]))
          for i in (*_HEAL.HP, *_HEAL.CURES) if not (i in _HEAL.HP and i in _HEAL.CURES)}
def _bag_plays(label):
    """One run's bag, HEAL_PLAYS times: ([(stop, kind or item, bought, share of plays short
    of the kind, share that use the last one)], [(League item, bought, short, uses the last)])."""
    run, plan = secs[label], _ball_plans[label]
    states = _BALLS._setting_of(_routej, run)[2]["states"]
    acts = _HEAL.script(_routej, run, _BALLS.hand(_routej, run), states)
    bought = collections.defaultdict(dict)
    for b in plan["heals"]:
        if not b.get("league"): bought[(b["stage"], b["step"])][b["item"]] = b["count"]
    cut = {(b["stage"], b["step"], b["item"]) for b in plan["healCut"]}
    seen_at, opens, tops, peaks = {}, [], {}, []
    for pt, e in zip(_order, acts):
        new = {c for i in _items_sold[pt] for c in _kinds.get(i, ())}
        new = {c for c in new if seen_at.get(c, -1) < pt[0]}
        for c in new: seen_at[c] = pt[0]
        # what it bought there of each kind; None: the bag it comes with is to be enough
        opens.append({c: next((i for i in _items_sold[pt] if c in _kinds.get(i, ()) and i in bought[pt]), None) for c in sorted(new)})
        for d in [*(d for _, met in e["wild"] for _, d in met), *(d for d, _ in e["catch"]), *e["duels"]]: tops[d.root] = d.max
        peaks.append(dict(tops))
    short, last, plays = collections.Counter(), collections.Counter(), []
    kit = ((run.get("32") or run.get(32) or {}).get("leagueKit") or {}).get("items") or {}
    for n in range(HEAL_PLAYS):
        t, sold = _HEAL._Trial(1_000_000 + n), {}
        ran_out, used_up = set(), set()
        for k, pt in enumerate(_order):
            for i, x in bought[pt].items(): t.bag[i] += x
            sold.update({c: (pt, i) for c, i in opens[k].items()})
            s = _stops[pt]
            i = _MEDICINE.get(s["what"]) if s["kind"] in ("item", "hidden") else _HEAL.GIFTS.get(s["what"])
            if i: t.bag[i] += 1
            lacked, t.gap = t.lacked.copy(), _HEAL.FULL
            t.stop(k, acts[k], peaks[k])
            # (a hit no Potion of that shop makes up for is not the bag's fault)
            if "hp" in sold and t.gap >= max(_HEAL.HP.get(i, 0) for i in _items_sold[sold["hp"][0]]): t.lacked["hp"] = lacked["hp"]
            ran_out |= {(sold[c][0], c) for c in t.lacked - lacked if c in sold}
            used_up |= {x for x in sold.values() if x[1] and t.bag[x[1]] <= 0}
        short.update(ran_out); last.update(used_up); plays.append(t.bag)
    # (a pass is one row a kind, and one a thing bought; none where the money cut it)
    rows = [(pt, i, bought[pt].get(i, 0), short[pt, i] / HEAL_PLAYS, last[pt, i] / HEAL_PLAYS)
            for pt, got in zip(_order, opens) for i in sorted({*got, *got.values()} - {None}) if not any(x[:2] == pt for x in cut)]
    own = {b["item"]: b["count"] for b in plan["heals"] if b.get("league")}
    # what the kit still wants once these are in the bag, a larger Potion standing in for a
    # smaller and a Max Revive for a Revive: [Potions, and each other thing]
    kind = lambda i: "a Potion" if i in _HEAL.HP else i
    def lacking(buys):
        out = collections.Counter()
        for bag in plays:
            have, miss = bag + collections.Counter(buys), set()
            for nm, x in sorted(kit.items(), key=lambda q: -_HEAL.HP.get(_MEDICINE[q[0]], 0)):
                want = _MEDICINE[nm]
                fits = sorted((i for i in have if i in _HEAL.HP and _HEAL.HP[i] >= _HEAL.HP[want]), key=lambda i: _HEAL.HP[i]) \
                    if want in _HEAL.HP else ["ITEM_REVIVE", "ITEM_MAX_REVIVE"] if want == "ITEM_REVIVE" else [want]
                for _ in range(math.ceil(x)):
                    i = next((i for i in fits if have[i] > 0), None)
                    if i: have[i] -= 1
                    else: miss.add(kind(want))
            out.update(miss)
        return {i: n / len(plays) for i, n in out.items()}
    left = lacking(own)
    return rows, [(i, own.get(i, 0), left.get(kind(i), 0), lacking({**own, i: own[i] - 1}).get(kind(i), 0) if own.get(i) else 1)
                  for i in sorted(set(own) | {k for k in left if k not in map(kind, own)})]
_heal_bad, _heal_rows = [], 0
_bag_seen = dict(zip(_ball_plans, _POOL.fan_out(_bag_plays, _ball_plans)))
for _k, _plan in _ball_plans.items():
    for _b in _plan["heals"]:
        _pt = (_b["stage"], _b["step"])
        if _items_sold[_pt].get(_b["item"]) is None or _b["item"] not in set().union(*_shop_items(_b["mart"])) \
                or not {_b["mart"], _shop_town(_b["mart"])} & ({p[0] for p in _stops[_pt]["path"]} | {_stops[_pt]["map"]}) \
                or _b["count"] < 1 or _b["yen"] != _b["count"] * E.ITEMS[_b["item"]]["price"]:
            _heal_bad.append((_k, *_pt, _b["mart"], _b["item"], "not sold there then"))
        if _b.get("league"):
            # the last visit: the stops on from there that still pass such a shop, and no more
            _later = [q for q in _order if _pt < q < _league_first]
            _sells_on = [any(i in _items_sold[q] for i in _HEAL.as_good(_b["item"])) for q in _later]
            if any(_sells_on[(_sells_on + [False]).index(False):]): _heal_bad.append((_k, *_pt, _b["item"], "sold later too, or one as good"))
    _rows, _own = _bag_seen[_k]
    _heal_rows += len(_rows)
    for _pt, _i, _n, _out, _all in _rows:
        if _out > 1 - _HEAL.SURE + HEAL_MARGIN: _heal_bad.append((_k, *_pt, _i, f"{_n} bought, short in {_out:.2f}"))
        if _n and _all < 1 - _HEAL.SURE - HEAL_MARGIN: _heal_bad.append((_k, *_pt, _i, f"{_n} bought, the last used in {_all:.2f}"))
    for _i, _n, _out, _all in _own:
        if _out > 1 - _HEAL.SURE + HEAL_MARGIN: _heal_bad.append((_k, "League", _i, f"{_n} bought, short in {_out:.2f}"))
        if _n and _all < 1 - _HEAL.SURE - HEAL_MARGIN: _heal_bad.append((_k, "League", _i, f"{_n} bought, the last needed in {_all:.2f}"))
check("the healing items bought are sold there then, at their price, and with the pickups are enough from shop to shop and for the League, with none to spare",
      all(_p["heals"] for _p in _ball_plans.values()) and _heal_rows > 0 and not _heal_bad,
      f"{_heal_rows} shop passes, {sum(b['yen'] for p in _ball_plans.values() for b in p['heals'])} yen over {len(_ball_plans)} runs; {len(_heal_bad)}: {_heal_bad[:6]}")
check("no purchase is skipped while the money goes to one worth less",
      not _order_bad, f"{len(_order_bad)} {_order_bad[:4]}")
check("every Poké Ball buy is at a shop the walk passes, selling that ball then, at its price",
      all(_p["buys"] for _p in _ball_plans.values()) and not _bad_buy, str(_bad_buy[:4]))
check("no catch runs short of balls unless no shop was passed yet or the last pass was cut for that very ball with less than its price in hand (over the healing items' money, for a catch that can wait), nor by more than the money cut",
      not _late_short and _short_seen[False] > 0 and _pocket_seen > 0,
      f"{len(_late_short)}: {_late_short[:4]}; short after a cut pass {_short_seen[False]}, before any shop {_short_seen[True]}; passes cut with the healing items' money kept {_pocket_seen}")
check("no catch but Mewtwo is planned with the Master Ball, and the bag still holds it at the end",
      not _master_bad, str(_master_bad[:4]))
check("no catch throws a ball that another in reach beats on both money and throws",
      not _dominated, f"{len(_dominated)}: {_dominated[:4]}")
check("every run pays for its Poké Balls, healing items, TMs and stones out of one purse, in route order, without going below zero",
      not _ball_debt, str(_ball_debt[:4]))
# the replay on its own: a buy the money before it does not cover is seen, whatever comes after
check("the purse replay sees a purchase made before the money for it is earned",
      _purse_low([(0, 0, 3000), (2, 5, 500)], [(2, 5, 3200)]) == -200
      and _purse_low([(0, 0, 3000), (2, 5, 500)], [(2, 6, 3200), (1, 0, 300)]) == 0)
# Is a scripted Pokémon on its map again after its battle? It is while the hide flag of its
# object (map.json) is unset, so the map's own scripts are run for the flags they leave: from
# its `setwildbattle` on, with the battle ending as given; ON_RESUME as the field comes back,
# before the script goes on; then ON_TRANSITION, as the map is entered again. `removeobject`
# sets the object's flag (RemoveObjectEventByLocalIdAndMap, src/event_object_movement.c). A
# lost battle never comes back to either (CB2_EndScriptedWildBattle, src/battle_setup.c, goes
# to the white out), so it leaves only what was set before it.
def _map_scripts(map_name):
    """({label: [its lines]} of a map's scripts.inc and the shared static-Pokémon scripts,
    {script: the hide flag of the object that runs it})."""
    blocks, cur = {}, None
    for f in (f"data/maps/{map_name}/scripts.inc", "data/scripts/static_pokemon.inc"):
        for ln in open(os.path.join(_PF, f)):
            ln = ln.split("@")[0].strip()
            if ln.endswith("::"): cur = blocks.setdefault(ln[:-2], [])
            elif ln and cur is not None: cur.append(ln.replace(",", " ").split())
    objects = json.load(open(os.path.join(_PF, f"data/maps/{map_name}/map.json")))["object_events"]
    return blocks, {o["script"]: o["flag"] for o in objects if o.get("flag", "0") != "0"}

def _there_again(map_name, species, outcome):
    """Is the scripted `species` of this map there again after its battle ended so? None
    where the map has no such battle, or no flag hides it."""
    blocks, hides = _map_scripts(map_name)
    label = next((n for n, b in blocks.items() if ["setwildbattle", species] in [x[:2] for x in b]), None)
    if label is None or label not in hides: return None
    flags = set()
    def run(body):
        """Follow a script to its end; False where the battle in it is lost."""
        for op in body:
            if op[0] == "setflag": flags.add(op[1])
            elif op[0] == "clearflag": flags.discard(op[1])
            elif op[0] == "removeobject" and op[1] == "VAR_LAST_TALKED": flags.add(hides[label])
            elif op[0] == "dowildbattle" or op[:2] == ["special", "StartLegendaryBattle"]:
                if outcome == "B_OUTCOME_LOST": return False
                for n, b in blocks.items():
                    if n.endswith("_OnResume"): run(b)
            elif op[0] in ("call_if_set", "call_if_unset"):
                if (op[1] in flags) == (op[0] == "call_if_set"): run(blocks.get(op[2], []))
            elif op[0] in ("goto_if_eq", "goto_if_ne") and op[2].startswith("B_OUTCOME"):
                if (op[2] == outcome) == (op[0] == "goto_if_eq"): return run(blocks.get(op[3], []))
            elif op[0] == "goto": return run(blocks.get(op[1], []))
            elif op[0] in ("end", "return"): break
        return True
    fight = blocks[label]
    run(fight[next(i for i, x in enumerate(fight) if x[:2] == ["setwildbattle", species]):])
    for n, b in blocks.items():
        if n.endswith("_OnTransition"): run(b)
    return hides[label] not in flags

# A scripted battle is one chance (`setwildbattle`: the legendary birds, and each Snorlax).
# Each is marked (`once`: 1 gone however it ends, 2 there again after a run), is bought for
# with the reserve, and is short only where the last shop pass was cut.
_once_bad, _once_seen, _after = [], 0, {}
_reserves = {}                           # (run, stage, step, species) -> the balls a long one-chance catch begins with
for _k, _plan in _ball_plans.items():
    _solved = {int(x) for x, sec in secs[_k].items() if sec}
    _want = {(c["stage"], c["step"], c["species"]) for c in _plan["catches"]
             if _stops[(c["stage"], c["step"])]["kind"] == "event" and not c.get("trade") and c["stage"] in _solved}
    _have = {(c["stage"], c["step"], c["species"]) for c in _plan["catches"] if c.get("once")}
    if _want != _have: _once_bad.append((_k, "marked", sorted(_want ^ _have)))
    _cash = EC.cash(graph, _routej, _k.split("/")[-1], secs[_k])
    for _n_c, _c in enumerate(_plan["catches"]):
        if not _c.get("once"): continue
        _once_seen += 1
        _pt = (_c["stage"], _c["step"])
        _where = (_stops[_pt]["map"], next(sp for sp, x in E.SPECIES.items() if x["name"] == _c["species"]))
        if _where not in _after:
            _after[_where] = [_there_again(*_where, f"B_OUTCOME_{x}") for x in ("WON", "RAN", "PLAYER_TELEPORTED", "LOST")]
        _won, _ran, _tele, _lost = _after[_where]
        # (a win loses it for good either way, which is what "Save first" is for)
        if _won is not False or _ran != _tele or _ran != _lost or _c["once"] != (2 if _ran else 1):
            _once_bad.append((_k, *_pt, _c["species"], f"marked {_c['once']}; there again after a win, a run, a teleport, a loss: {_after[_where]}"))
        _last = max(((x["stage"], x["step"], kind, x["ball"]) for kind, xs in (("buy", _plan["buys"]), ("cut", _plan["broke"]))
                     for x in xs if x["ball"] in _BALLS.BETTER[_c["want"]] and (x["stage"], x["step"]) <= _pt), default=None)
        # (the money in hand at that pass, as the guard above works it out)
        _cut = _last and _last[2] == "cut" and _last[3] == _c["want"] and (
            sum(y for st, i, y in _cash if (st, i) < _last[:2])
            - sum(b["yen"] for b in _plan["buys"] if (b["stage"], b["step"]) <= _last[:2])
            - sum(b["yen"] for b in _plan["heals"] if (b["stage"], b["step"]) < _last[:2]) < _BALLS.price(_c["want"]))
        if _c["missing"] and _last and not _cut:
            _once_bad.append((_k, *_pt, _c["species"], f"short {_c['missing']:.1f} with a shop passed"))
        # The reserve is really in the bag: a long one-chance catch begins with the balls
        # that catch it as often as they should (balls.sure_of), counted in the bag walked
        # above from the route and the buys, unless the last pass was cut with less than a
        # ball's price in hand. One that heals itself is weakened again and again, and its
        # throws are close to geometric, as are all of one thrown at as it is (ln(1 - sure) /
        # ln(1 - 1/throws), worked out here); any other is held to its battle played out,
        # with the catch lines below.
        if _c["throws"] >= _BALLS.LONG and not _cut and not _c.get("mix"):
            if not _c["mends"] and (_c["by"] or _c["statusBy"]): _reserves[_k, *_pt, _c["species"]] = _bag_before[_k, _n_c]; continue
            _sure = math.log(1 - _BALLS.sure_of(_c["species"])) / math.log(1 - 1 / _c["throws"])
            if _bag_before[_k, _n_c] < _sure - 1e-6:
                _once_bad.append((_k, *_pt, _c["species"], f"begins with {_bag_before[_k, _n_c]:.1f} balls, the reserve is {_sure:.1f}"))
    # a catch that can be tried again is bought for at its average: no reserve names it
    _names_once = {c["species"] for c in _plan["catches"] if c.get("once")}
    _once_bad += [(_k, b["stage"], b["step"], b["sure"], "a reserve for a catch that can be tried again")
                  for b in _plan["buys"] if b.get("sure") and b["sure"] not in _names_once]
check("a one-chance battle is marked as its map's script leaves it (the birds are there again after a run, a Snorlax is not), "
      "and is never short where a shop was passed with money",
      _once_seen > 0 and len(_reserves) > 0 and {bool(x[1]) for x in _after.values()} == {True, False} and not _once_bad, f"{_once_seen} seen, {len(_once_bad)}: {_once_bad[:4]}")
# Moltres alone is thrown at with Ultra Balls first and Poké Balls after (the owner's rule,
# balls.ULTRAS_FOR), bought with what is left over. Worked out here from the bag walked
# above, the shops' own scripts and the Money tab's rows (how often the two balls together
# catch it is worked out with the catch lines below, from the battle played out): the shop is
# the last one before it that sells Ultra Balls; every TM and stone the run had without them is
# still bought, at the same stops, every healing item too, and the purse never comes to less
# than nothing; and no other catch pays for a dearer ball.
_mix_bad, _mix_n, _mix_none = [], [], []
_mixes = {}                              # run -> (Ultra Balls, Poké Balls it has for Moltres, Ultra Balls bought)
for _k, _plan in _ball_plans.items():
    _ultra_buys = [b for b in _plan["buys"] if b["ball"] == "Ultra"]
    _c = next((c for c in _plan["catches"] if c.get("mix")), None)
    for _b in _plan["buys"]:
        # a dearer ball bought by then is not one another bird is thrown at with
        if _b["ball"] != "Poke" and (_b.get("sure") in ("Articuno", "Zapdos") or any(
                c["species"] in ("Articuno", "Zapdos") and _b["ball"] in c["used"] and (_b["stage"], _b["step"]) <= (c["stage"], c["step"])
                for c in _plan["catches"])): _mix_bad.append((_k, "buys", _b["ball"], "for another bird"))
    if not _c:
        if any(c["species"] == "Moltres" for c in _plan["catches"]): _mix_none.append(_k)
        continue
    _pt, _x = (_c["stage"], _c["step"]), _c["mix"]
    if _c["species"] != "Moltres": _mix_bad.append((_k, _c["species"], "is not Moltres"))
    _have = _mix_bag[_k]
    if abs(_have.get("Poke", 0) - _c["used"].get("Poke", 0) - _x["left"]) > 1e-6: _mix_bad.append((_k, "Poké Balls left", _x["left"]))
    _nu, _np = round(_have.get("Ultra", 0)), _have.get("Poke", 0)     # whole balls once the later catches' are out
    # the Poké Balls it can have: what the catches after it do not throw, up to the next shop
    _then_buy = next((p for p in _order if p > _pt for m in _BALLS.marts()
                      if {m, _shop_town(m)} & ({q[0] for q in _stops[p]["path"]} | {_stops[p]["map"]})
                      and "Poke" in _sold_at(m, [_stops[q]["what"] for q in _order if q < p])), (10 ** 6, 0))
    _np = math.floor(_np - sum(c["used"].get("Poke", 0) for c in _plan["catches"] if _pt < (c["stage"], c["step"]) < _then_buy) + 1e-6)
    _mixes[_k] = (_nu, _np, sum(b["count"] for b in _ultra_buys))
    if _nu != _x["ultras"] or _np < _x["backup"]: _mix_bad.append((_k, "the bag holds", _nu, _np, "for", _x))
    # the last stop up to it whose walk passes a shop with Ultra Balls, by the scripts
    _sellers = [(p, m) for p in _order if p <= _pt for m in _BALLS.marts()
                if {m, _shop_town(m)} & ({q[0] for q in _stops[p]["path"]} | {_stops[p]["map"]})
                and "Ultra" in _sold_at(m, [_stops[q]["what"] for q in _order if q < p])]
    for _b in _ultra_buys:
        if (_b["stage"], _b["step"]) != _sellers[-1][0]: _mix_bad.append((_k, "bought at", _b["mart"], "the last shop is", _sellers[-1]))
    _cash, (_was_plan, _was_shop) = EC.cash(graph, _routej, _k.split("/")[-1], secs[_k]), _without[_k]
    _shop = [(x[0], x[1], x[2] * b.get("unitYen", b["yen"])) for keys, rows in _shop_rows.items() if keys[0] not in _ON_THE_WAY
             for b in rows.get(_k, []) for x in b["at"] if x[-1] == EC.BUY]
    # (what the TMs' own planner buys on the plan without the Ultra Balls)
    if sorted(_shop) != sorted(_was_shop) or _plan["heals"] != _was_plan["heals"]:
        _mix_bad.append((_k, "changes a TM, a stone or a healing item"))
    def _after(plan, p, _cash=_cash, _shop=_shop):
        return sum(y for st, i, y in _cash if (st, i) < p) - sum(y for st, i, y in _shop if (st, i) <= p) \
            - sum(b["yen"] for b in plan["buys"] + plan["heals"] if (b["stage"], b["step"]) <= p)
    for _p in {(st, i) for st, i, _ in _shop} | {(b["stage"], b["step"]) for b in _plan["buys"] + _plan["heals"]} if _ultra_buys else ():
        if _p < (_ultra_buys[0]["stage"], _ultra_buys[0]["step"]): continue
        if _after(_plan, _p) < 0: _mix_bad.append((_k, "leaves", _after(_plan, _p), "at", _p))
    if sum(c["missing"] for c in _plan["catches"]) > sum(c["missing"] for c in _was_plan["catches"]) + 1e-6: _mix_bad.append((_k, "leaves a catch short"))
    _mix_n.append(sum(b["count"] for b in _ultra_buys))
check("Moltres is thrown at with Ultra Balls first and Poké Balls after, paid from what every TM, stone, healing item and other ball leaves; no other bird has a dearer ball bought",
      len(_mix_n) > 0 and max(_mix_n) > 0 and not _mix_bad, f"{len(_mix_n)} runs, {min(_mix_n, default=0)}-{max(_mix_n, default=0)} Ultra Balls bought, {len(_mix_none)} runs without: {_mix_none[:3]}; {len(_mix_bad)}: {_mix_bad[:4]}")
check("the bag never goes below zero, and every catch names a ball it holds",
      not _bag_bad and _spare_seen > 0, f"{_spare_seen} spare found balls named on a one-chance catch; {len(_bag_bad)}: {_bag_bad[:4]}")
# The rule on its own: what the visit can't pay for waits for a flight that can, unless
# the battle comes first or the run walks that stretch; and the money goes to the copy
# used most, even one needed later, with the chosen six before a helper.
_toy_route = {"stages": [
    {"stage": 15, "steps": [{"kind": "item", "path": [["CeladonCity", 0, 0]]}, {"kind": "trainer", "path": []}]},
    {"stage": 16, "steps": [{"kind": "item", "path": []}, {"kind": "item", "path": [], "fly": "PalletTown"},
                            {"kind": "trainer", "path": []}]}]}
def _toy_at(paid, walked=(), rows=((16, 200, 2, [(1, -5), (1, -5)]),)):
    rows = [{"stage": st, "yen": y, "unitYen": y // n, "count": n, "rank": r} for st, y, n, r in rows]
    EC.place_purchases([], rows, _toy_route, paid,
                       {"16": {"standIn": {"hops": [{"to": t, "ok": False} for t in walked]}}})
    return [r["at"] for r in rows]
check("a purchase waits for a flight that can pay for it, and is skipped when none can",
      _toy_at([(0, 0, 250)]) == [[[15, 0, 2, 0, 50, 1]]]
      and _toy_at([(0, 0, 150), (15, 1, 60)]) == [[[15, 0, 1, 0, 50, 1], [16, 1, 1, 1, 10, 1]]]
      and _toy_at([(0, 0, 150), (16, 2, 60)]) == [[[15, 0, 1, 0, 50, 1], [15, 0, 1, 0, 50, 0]]]
      and _toy_at([(0, 0, 150), (15, 1, 60)], ["PalletTown"]) == [[[15, 0, 1, 0, 50, 1], [15, 0, 1, 0, 50, 0]]])
check("the money goes to the six first, then to the move used most, whenever it is needed",
      _toy_at([(0, 0, 100)], (), ((15, 10, 1, [(1, -3)]), (16, 100, 1, [(1, -9)])))
      == [[[15, 0, 1, 0, 0, 0]], [[15, 0, 1, 0, 0, 1]]]
      and _toy_at([(0, 0, 100)], (), ((15, 10, 1, [(2, -9)]), (16, 100, 1, [(1, -3)])))
      == [[[15, 0, 1, 0, 0, 0]], [[15, 0, 1, 0, 0, 1]]])
_needs = {v["to"]: (src, v["param"]) for src, evs in E.EVOS.items() for v in evs if v.get("param") in _SHOP}
_stone_bad = []
for _k, _per in secs.items():
    _first = {}
    for _st in sorted((int(s) for s, sec in _per.items() if sec), reverse=True):
        _first.update({t["species"]: _st for t in _per[str(_st)]["team"] if t["species"] in _needs})
    _due, _held = [], {i: [s for s, _ in got] for i, got in _stone_at.items()}
    for _sp, _st in sorted(_first.items(), key=lambda x: (x[1], x[0])):
        _ready = [s for s in _held[_needs[_sp][1]] if s < _st]
        if _ready: _held[_needs[_sp][1]].remove(_ready[0])
        else: _due.append((_st, E.ITEMS[_needs[_sp][1]]["name"], E.SPECIES[_sp]["name"]))
    _dex_only = {E.SPECIES[t]["name"]: (src, i) for t, (src, i) in _needs.items()
                 if src not in {_needs[s][0] for s in _first}}
    _want = collections.Counter(_dex_only[r["to"]] for sec in _per.values() if sec
                                for r in sec.get("dexEvos", []) if r["to"] in _dex_only)
    _one = collections.Counter(i for (src, i) in _want if src != "SPECIES_EEVEE")
    _eevee = {i for (src, i) in _want if src == "SPECIES_EEVEE"}
    # Where the parties take every stone of a kind the route finds, the Pokédex's own
    # evolution has none to wait for and buys one too (stones.plan): a run that fields
    # Vaporeon and Poliwrath leaves no Water Stone for Cloyster. So the rest of the bill is
    # one stone for each such evolution past the stones left over, bought in the section
    # that lists its row, and one for a Pokédex Eevee that has none of its three left.
    _mine = [(b["stage"], b["what"], b["teaches"][0]) for b in _stonebuys.get(_k, [])]
    _extra = [b for b in _mine if b not in _due]
    _listed = {(int(s), r["to"]) for s, sec in _per.items() if sec for r in sec.get("dexEvos", [])}
    _short = collections.Counter({i: n - len(_held[i]) for i, n in _one.items() if n > len(_held[i])})
    _dex_bought = collections.Counter(_dex_only[to][1] for _, _, to in _extra
                                      if to in _dex_only and _dex_only[to][0] != "SPECIES_EEVEE")
    _eevee_buys = [to for _, _, to in _extra if _dex_only.get(to, ("",))[0] == "SPECIES_EEVEE"]
    if (sorted(b for b in _mine if b in _due) != sorted(_due)
            or any(b["yen"] != 2100 for b in _stonebuys.get(_k, []))
            or any(to not in _dex_only or (st, to) not in _listed for st, _, to in _extra)
            or _dex_bought != _short
            or len(_eevee_buys) != (1 if _eevee and not any(len(_held[i]) > _one[i] for i in _eevee) else 0)):
        _stone_bad.append((_k, sorted(_due), _stonebuys.get(_k)))
check("each run buys the stones its parties need before the route finds them, and no others",
      set(_stonebuys) == set(secs) and not _stone_bad, str(_stone_bad[:3]))
_packed = {**{f"{m}/{s}": run for m, by in _pl["sections"].items() for s, run in by.items()},
           **{f"core{i}/{m}/{s}": o["s"] for m, by in _pl.get("coreOptions", {}).items()
              for s, opts in by.items() for i, o in enumerate(opts)}}
import build_graph as _BG
_by_to = {E.SPECIES[t]["name"]: (src, i) for t, (src, i) in _needs.items()}
_row_bad, _seat_bad = [], []
for _k, _run in _packed.items():
    _rows = [(int(st), _pool[r[1]], _pool[r[2]]) for st, sec in _run.items() for r in sec["de"]]
    _billed = {b["teaches"][0]: b["stage"] for b in _stonebuys.get(_k, [])}
    if sorted(n for _, n, _ in _rows) != sorted(r["to"] for sec in secs[_k].values() if sec
                                                for r in sec.get("dexEvos", [])):
        _row_bad.append((_k, "rows lost"))
    if len({st for st, to, _ in _rows if _by_to.get(to, ("",))[0] == "SPECIES_EEVEE"}) > 1:
        _row_bad.append((_k, "Eevee's options split up"))
    # a pickup a row names must be that stone, there, in an earlier section, and serve one
    # Pokemon only; "you find later" is for an Eevee option whose stone is still ahead
    _spare = {i: [(s, _BG.pretty_location(m)) for s, m in got] for i, got in _stone_at.items()}
    for _st, _to, _how in _rows:
        if _to not in _by_to: continue
        _src, _item = _by_to[_to]
        _named = re.search(r"use the (.+?) (found|you find later) at (.+)$", _how)
        if _named:
            _got = next((g for g in _spare[_item] if g[1] == _named[3]), None)
            _ok = (_got and _named[1] == E.ITEMS[_item]["name"]
                   and (_got[0] < _st if _named[2] == "found"
                        else _got[0] >= _st and _src == "SPECIES_EEVEE"))
            if _got: _spare[_item].remove(_got)
        else:
            # no "buy at Celadon" where the route isn't there before the section's battles
            _said = ("buy at Celadon" if _shop_by(_st)[0] == _st else
                     "bought at Celadon before" if _to in _billed else "needs a trip to Celadon")
            _ok = _said in _how and (_billed[_to] == _st if _to in _billed else _src == "SPECIES_EEVEE")
        if not _ok: _row_bad.append((_k, _st, _to, _how))
    # the six-slot party: stone evolutions shown so far, against the stones in hand
    for _item in _SHOP:
        _shown = set()
        for _st in sorted(map(int, _run)):
            _shown |= {n for n in (_pool[p[0]] for p in _run[str(_st)]["pp"])
                       if _by_to.get(n, ("", ""))[1] == _item}
            _hand = (sum(s < _st for s, _ in _stone_at[_item])
                     + sum(st <= _st and _by_to[n][1] == _item for n, st in _billed.items()))
            if len(_shown) > _hand or any(_billed.get(n, 0) > _st for n in _shown):
                _seat_bad.append((_k, _st, sorted(_shown)))
check("a stone evolution's row is where its stone is bought, or after the pickup it names",
      set(_packed) == set(secs) and not _row_bad, str(_row_bad[:4]))
# Grind it or catch it (issue #235). A Fearow is 48 minutes of battles for a Spearow caught
# at 3, and a quarter of Mt. Ember's grass. Priced here from the encounter tables directly
# (src/data/wild_encounters.json): the battles it takes to meet one, each found, run from in
# a turn, and a minute for the catch. No run may be sent to grind for longer than the quickest
# of those the route could stand at afterwards, and what a run leaves for later has to be
# caught where it says. Rock Smash is left out: a map has a handful of rocks a visit.
import walking as _WKD, training as _TRD
_hunts = collections.defaultdict(list)
_walked = {(_x["map"], _st["stage"]) for _st in _routej["stages"] for _x in _st["steps"]}
_first_at = {}
for _m, _s in sorted(_walked, key=lambda x: x[1]): _first_at.setdefault(_m, _s)
for _enc in E.WILD["encounters"]:
    _m = WORLD._const_to_folder().get(_enc["map"])
    if _enc["version"] == E.EXCLUDE_VERSION or _m not in _first_at: continue
    for _kind, _tbl in (_enc["tables"] or {}).items():
        if not _tbl or not _tbl.get("slots") or _kind == "rock_smash_mons": continue
        for _how, _slots in ([(r, [x for x in _tbl["slots"] if x["slot"] in ix])
                              for r, ix in E.WILD["fishingGroups"].items()]
                             if _kind == "fishing_mons" else [(_kind, _tbl["slots"])]):
            _open = max(_first_at[_m], P.ROD_STAGE.get(_how, 0), P.METHOD_GATE.get(_how, 0))
            _find = (_TRD._fish_seconds(_how.replace("_", " ")) if _kind == "fishing_mons" else
                     (_WKD.steps_per_encounter(_tbl["encounterRate"]) or 0) * _TRD.SEC_PER_STEP)
            _all = sum(x["rate"] for x in _slots)
            for _sp in {x["species"] for x in _slots}:
                _p = sum(x["rate"] for x in _slots if x["species"] == _sp) / _all
                _hunts[E.SPECIES[_sp]["name"]].append(
                    ((_find + _TRD.SEC_PER_FIGHT + _TRD.SEC_PER_TURN) / _p + 60, _open, _m))
# what a detour off the walk may add before the grind counts as the slower of the two
_DETOUR = 120
_slow, _lost, _early, _wait_rows = [], [], [], 0
for _k, _run in secs.items():
    _per = {int(st): sec for st, sec in _run.items() if sec}
    _rows = {r["to"]: (st, r) for st, sec in _per.items() for r in sec.get("dexEvos", [])}
    for _to, (_st, _r) in _rows.items():
        _best = min((h for h in _hunts.get(_to, []) if h[1] <= P.ROUTE_MAX_STAGE), default=None)
        # (one a party has along before then can't wait for it)
        if _best and any(int(st) <= _best[1] for st, sec in _per.items() for t in sec["team"]
                         if t["species"] == NAME_TO_SPECIES[_to] or C.evolves_into(NAME_TO_SPECIES[_to], t["species"])): continue
        if _best and (_r.get("sec") or 0) > _best[0] + _DETOUR: _slow.append((_k, _st, _to, _r["sec"], _best))
    _waits = [(st, w) for st, sec in _per.items() for w in sec.get("dexWaits", [])]
    for _st, _w in _waits:
        _wait_rows += 1
        if _route_got.get(_w["to"]) != (_w["stage"], _w["map"]) or _w["stage"] < _st or _w["to"] in _rows:
            _lost.append((_k, _st, _w["to"]))
        _sp = NAME_TO_SPECIES[_w["to"]]
        _early += [(_k, st, _w["to"]) for st, sec in _per.items() if st < _w["stage"]
                   for t in sec["team"] if t["species"] == _sp or C.evolves_into(_sp, t["species"])]
    # every form a level brings is made, waited for or already caught by the route
    for _st, _rs in _SEC.dex_evolutions(av).items():
        for _r in _rs if _st <= P.ROUTE_MAX_STAGE else ():
            if _r["to"] not in _rows and _r["to"] not in _route_got: _lost.append((_k, _st, _r["to"], "nowhere"))
# nothing evolves from a form a later row makes: a core's Dratini -> Dragonair row moves on to
# where the six has one, and the Dragonite row must not stay behind
_ahead = []
for _k, _rows_by in _packed.items():
    _made = {_pool[d[1]]: int(st) for st, r in _rows_by.items() for d in r["de"]}
    _ahead += [(_k, st, _pool[d[0]], _pool[d[1]]) for st, r in _rows_by.items() for d in r["de"]
               if _made.get(_pool[d[0]], 0) > int(st)]
check("no Pokédex evolution is listed before the one that makes the form it starts from", not _ahead, f"{len(_ahead)}: {_ahead[:4]}")
check("no run grinds for an evolved form that is quicker to catch",
      not _slow, f"{len(_slow)}: {_slow[:4]}")
check("a form left for a later catch is caught where the row says, and no party has it before",
      _wait_rows and not _lost and not _early, f"{len(_lost)}: {_lost[:4]} {len(_early)}: {_early[:4]}")
# The grind plan of a level-up evolution row (evo_grind.py, the packed "gp" rows; issue
# #190). A wild Kakuna or Metapod knows Harden alone (src/data/pokemon/level_up_learnsets.h,
# GiveBoxMonInitialMoveset in src/pokemon.c), so "level it to 10" was no plan: the row now
# says which form to raise, where, alone or leading and switching, and for how long.
_gp_av = P.full_availability()
_gp_sp = {v["name"]: k for k, v in E.SPECIES.items()}
_gp_mv = {v["name"]: k for k, v in E.MOVES.items()}
def _gp_levels(to):
    """Whether the row into `to` is a level-up step: a LEVEL evolution, or one held for a move."""
    rec = _gp_av.get(_gp_sp.get(to)) or {}
    return bool(rec.get("holdTo")) or (str(rec.get("evoMethod", "")).startswith("LEVEL")
                                       and isinstance(rec.get("evoParam"), int))
def _gp_knows(base, got, level):
    """The level-up moves a Pokemon got as `base` at `got` can know at `level`: its wild
    moveset, and what the forms of its line learn on the levels after."""
    line = C.line_members(C.line_root(base))
    return set(E.default_moveset(base, got)) | {mv for f in line for lv, mv in E.LEVELUP.get(f, [])
                                                  if got < lv <= level}
def _gp_partner_ok(run, stage, to, name, level, move, trained):
    """Whether the solved sections have this partner in hand as the section starts, at
    this level or above and knowing this move. Read from the sections themselves, not
    from evo_grind's own rule: the section's team entry is the member AFTER the training
    the section asks for first, so one with a training row counts only at the level that
    row starts from. A move must be a level-up one the line knows by that level, or one
    an earlier section already showed it with. `trained`: the plan says to do the
    section's training first, so the team entry itself is what it may count on."""
    sp = _gp_sp.get(name)
    if not sp or not move or E.MOVES[move]["power"] <= 0: return False
    root = C.line_root(sp)
    if root == C.line_root(_gp_sp[to]): return False
    entry = lambda st: next((t for t in run[str(st)]["team"] if C.line_root(t["species"]) == root), None)
    fought = sorted(int(st) for st, sec in run.items() if sec and sec["team"] and int(st) <= stage)
    here = entry(stage) if stage in fought else None
    if here and here["name"] not in (run[str(stage)].get("joins") or {}):
        row = next((b for b in run[str(stage)].get("training", []) if not b.get("before")
                    and C.line_root(b["species"]) == root and b["to"] > b["from"]), None)
        top, form = (row["from"] if row and not trained else here["level"]), here["species"]
        if trained and row and E.MOVES[move]["name"] in {m["name"] for m in here["moves"]}:
            return level <= top and sp == form and root != C.line_root(_gp_sp[to])
    else:
        # nobody of this section's party is in hand yet: the last party before it
        at = next((st for st in reversed(fought) if st < stage and entry(st)), None)
        if at is None or any(st > at for st in fought if st < stage): return False
        top, form = entry(at)["level"], entry(at)["species"]
    if level > top or not (sp == form or C.evolves_into(sp, form)): return False
    by_level = {mv for f in C.line_members(root) if f == sp or C.evolves_into(f, sp)
                for lv, mv in E.LEVELUP.get(f, []) if lv <= level}
    shown = {m["name"] for st in fought if st < stage for t in run[str(st)]["team"]
             if C.line_root(t["species"]) == root for m in t["moves"]}
    return move in by_level or E.MOVES[move]["name"] in shown
_gp_missing, _gp_unarmed, _gp_partner, _gp_shape, _gp_reason = [], [], [], [], []
for _k, _run in _packed.items():
    _teams = {int(st): [t for t in sec["team"]] for st, sec in secs[_k].items() if sec and sec["team"]}
    for _st, _sec in _run.items():
        _plans = {_pool[p[0]]: p for p in _sec.get("gp", [])}
        _steps = {_pool[r[1]]: r for r in _sec["de"] if _gp_levels(_pool[r[1]])}
        if set(_plans) != set(_steps) or len(_plans) != len(_sec.get("gp", [])):
            _gp_missing.append((_k, int(_st), sorted(set(_plans) ^ set(_steps))))
        for _to, _p in _plans.items():
            _legs, _base, _got = _p[10], _gp_sp[_pool[_p[11]]], _p[12]
            # a billed row has a climb that runs from its start to the evolution, level
            # by level; a row the parties reach has none
            if (bool(_legs) != bool(_steps.get(_to, [0] * 5)[4])
                    or (_legs and ([l[0] for l in _legs] + [_p[3]] != [_p[2]] + [l[1] for l in _legs]
                                   or _p[6] < sum(l[9] for l in _legs) - len(_legs)
                                   or any(l[1] <= l[0] or l[9] <= 0 for l in _legs)))):
                _gp_shape.append((_k, int(_st), _to))
            # the reason to pick a form is the plan's own: "it knows no attack" (slot 5) only
            # where a stretch has it fight alone, "any caught form does" (slot 14) only where
            # it leads and switches all the way. The Beedrill plan once said to raise the
            # Weedle for its Poison Sting and then had Squirtle win every fight.
            if (_p[5] and all(l[4] for l in _legs)) or (_p[14] and not all(l[4] for l in _legs)):
                _gp_reason.append((_k, int(_st), _to))
            for _l in _legs:
                _mv = _gp_mv.get(_pool[_l[6]])
                if _l[4] == 0 and not (_mv and E.MOVES[_mv]["power"] > 0 and _l[5] == -1
                                       and _mv in _gp_knows(_base, _got, _l[0])):
                    _gp_unarmed.append((_k, int(_st), _to, _l[0], _pool[_l[6]]))
                if _l[4] == 1 and not _gp_partner_ok(secs[_k], int(_st), _to, _pool[_l[5]] if _l[5] != -1 else None,
                                                     _l[12], _mv, _p[13]):
                    _gp_partner.append((_k, int(_st), _to, _pool[_l[5]], _l[12], _pool[_l[6]]))
check("every level-up evolution step has a grind plan, and only those",
      not _gp_missing, str(_gp_missing[:4]))
check("a grind plan climbs level by level from its start to the evolution, where one is billed",
      not _gp_shape, str(_gp_shape[:4]))
check("a grind plan picks a form for its attack only where it has it fight alone",
      not _gp_reason, str(_gp_reason[:4]))
check("no grind plan has a Pokemon fight alone with no attack it can know by then",
      not _gp_unarmed, str(_gp_unarmed[:4]))
check("the partner a grind plan switches to is in hand then, at that level, knowing that move",
      not _gp_partner, str(_gp_partner[:4]))
# A core six's experience between sections. Its levels once came from trainers alone, and a
# player who followed the guide's own evolution grinds went into Mt. Moon four levels above
# them (issue #228). Recounted here from the page's rows and the ROM's yields: a section starts
# with what the last one's fights left (the fight-by-fight replay above), and half of each
# lead-and-switch fight of this section's evolution grinds (Cmd_getexp, src/battle_script_commands.c: yield * level / 7,
# split between the ones sent out, a traded one's half as much again).
def _pays(sp, level, share): return max(1, E.SPECIES[sp]["expYield"] * level // 7 // share)
_wild_pays = {}
for _n in json.load(open(f"{OUT}/encounters.json")):
    if _n.get("kind") == "wild":
        _wild_pays[_n.get("location") or _n.get("name"), _n.get("method")] = sum(
            _s["chance"] / 100 * _pays(_s["species"], round((_s["minLevel"] + _s["maxLevel"]) / 2), 2)
            for _s in _n.get("wildMons") or [] if _s.get("chance") and _s["species"] in E.SPECIES)
_xp_wrong, _xp_halves = [], 0
for _sk, _team in CORE_TEAMS.items():
    _line = {C.line_root(t): t for t in _team}
    _order = [C.line_root(t) for t in _team]
    _end, _way = {}, _sk.split("/")
    _took = {_gp_sp[n] for n in _pl["coreOptions"][_way[1]][_way[2]][int(_way[0][4:])]["c"].values()} | set(_team)
    for _st in sorted(CORE_RUNS[_sk], key=int):
        _sec = CORE_RUNS[_sk][_st]
        if not _sec: continue
        for _p in _packed[_sk][_st].get("gp", []):
            _to = _gp_sp[_pool[_p[0]]]
            _r, _group = C.line_root(_to), C.exclusive_group(_to)
            # not one this run has nobody to raise for, nor one planned as the section's own
            # training leaves the party: the levels don't count on those
            if (_r in _line or C.starter_of(_to) not in (None, _way[-1]) or _p[13]
                    or (_group and not any(C.line_root(x) == _r for x in _took))): continue
            for _l in _p[10]:
                if not _l[4]: continue
                _who = _gp_sp[_pool[_l[5]]]
                _xp_halves += 1
                if C.line_root(_who) not in _end: _xp_wrong.append((_sk, _st, _pool[_l[5]], "a partner that is not one of the six")); continue
                _end[C.line_root(_who)] += _l[10] * _wild_pays[_pool[_l[2]], _pool[_l[3]]] * TC.exp_factor(_who, _gp_av)
        ap = _sec.get("approach")
        if not ap or not _sec.get("team"): continue
        _ground = {C.line_root(b["species"]): b["to"] for b in _sec.get("training", []) if not b.get("before")}
        for r, x in ap["exp"].items():
            _due = _end.get(r)
            if _due is None: continue                # it joins here, at its obtain level
            if r in _ground: _due = max(_due, _K._exp().exp_at_level(E.SPECIES[_line[r]]["growthRate"], _ground[r]))
            if abs(x - _due) > 0.5: _xp_wrong.append((_sk, _st, r.removeprefix("SPECIES_"), round(x), round(_due)))
        led = _K.CoreLedger(_order); led.growth = lambda r, _line=_line: E.SPECIES[_line[r]]["growthRate"]
        led.exp, led.pool = dict(ap["exp"]), ap["pool"]
        _here = {t["name"]: C.line_root(t["species"]) for t in _sec["team"] if C.line_root(t["species"]) in _line}
        for l in _sec["log"]:
            if "levels" not in l: continue
            for b in _sec.get("training", []):
                if b.get("before") == l["id"] and b["name"] in _here: led.raise_to(_here[b["name"]], b["to"])
            for _sp, _xp in _K.fight_xp(l, {t["species"] for t in _sec["team"] if t["name"] in _here}, _gp_av).items():
                led.earn(C.line_root(_sp), _xp)
        _end = dict(led.exp)
check("a core six starts each section with the experience of its fights and its half of the evolution grinds, and none from the walk's wild battles",
      not _xp_wrong and (not _core_built or _xp_halves > 0), f"{_xp_halves} halves, {len(_xp_wrong)}: {_xp_wrong[:4]}")
# The guide runs from every wild battle: none is in a section's log, and the page's chance to get
# away is the ROM's, recounted here (TryRunFromBattle, src/battle_main.c: Speed * 128 / its Speed
# against Random() & 0xFF; sure for one as fast; IsRunningFromBattleImpossible's Arena Trap).
_run_wrong, _run_rows, _run_held = [], 0, 0
for run, per_stage in secs.items():
    for stg, sec in per_stage.items():
        if not sec: continue
        if any(l["kind"] == "wild" and l["steps"] for l in sec["log"]) or sec.get("wildTurns"): _run_wrong.append((run, stg, "fights a wild battle"))
        _lv = {t["name"]: (t["species"], t["level"]) for t in sec["team"]}
        for w in sec.get("wildPlan", []):
            _us = _O.player_mon(*_lv[w["lead"]])
            for r in w["rows"]:
                _it, _run_rows = E.make_mon(r["species"], r["level"]), _run_rows + 1
                _a, _b = _us["stats"]["speed"], _it["stats"]["speed"]
                if abs(r["run"] - (1 if _a >= _b or set(E.SPECIES[_us["species"]]["abilities"]) <= {"RUN_AWAY", "NONE", None} else min(1, _a * 128 // _b / 256))) > 0.001:
                    _run_wrong.append((run, stg, w["lead"], r["species"], r["run"]))
                _trap = "ARENA_TRAP" in E.SPECIES[r["species"]]["abilities"] and "FLYING" not in _us["types"] and _us["ability"] != "LEVITATE" and not set(E.SPECIES[_us["species"]]["abilities"]) <= {"RUN_AWAY", "NONE", None}
                _run_held += _trap
                if bool(r["held"]) < _trap: _run_wrong.append((run, stg, w["lead"], r["species"], "holds the lead there"))
check("no wild battle of a walk is fought, and the chance to run from each is the game's",
      _run_rows and not _run_wrong, f"{_run_rows} rows, {_run_held} that may hold the lead, {len(_run_wrong)}: {_run_wrong[:4]}")
# An evolution grind is the player's to skip, so a section the six clear only with its
# experience says so on the page, with the levels they would have without it.
_short_bad = []
for _sk in CORE_TEAMS:
    for _st, _sec in CORE_RUNS[_sk].items():
        _low = ((_sec or {}).get("approach") or {}).get("needsGrinds")
        _said = {C.line_root(_gp_sp[_pool[n]]): (lv, at) for n, lv, at in next(iter((_packed[_sk][_st].get("ap") or [])[3:]), [])} if _sec else {}
        # (or, with nobody a level lower at its start, who would level up too late on the way)
        _led = _low and [(lv, _sec["approach"]["ledger"][r]) for r, lv in _low.items()]
        if _low is not None and (not _low or not (all(a < b for a, b in _led) or all(a == b for a, b in _led))):
            _short_bad.append((_sk, _st, _low))
        _lv = {C.line_root(t["species"]): t["level"] for t in (_sec or {}).get("team", [])}
        if _said != {r: (lv, _lv[r]) for r, lv in (_low or {}).items() if r in _lv}: _short_bad.append((_sk, _st, _said))
check("a section that counts on the evolution grinds' experience says what the six would be without it",
      not _short_bad, f"{len(_short_bad)}: {_short_bad[:4]}")
check("no seat in the party shows a stone evolution before its stone is in hand",
      not _seat_bad, str(_seat_bad[:4]))
# Play's party strip at every stop, on the walk there, after that walk's PC visit and at the
# stop itself (strip.seats draws it as the app's seatPlan does). Section 19 once listed "Kingler
# · L35" from its first stop, with the Krabby 55 stops away, and section 14 listed a Beedrill as a
# fill-in right after section 13 had put it in the PC. A seat names only a Pokémon the route has
# handed over, by a form it has: as caught or fielded before, evolved by a Pokédex row up to this
# section, or the section's own form from its first battle or its stone on. And every Pokémon that
# comes or goes, from one section to the next too, does so where a guide line says it.
import strip as _STRIP
_line_of = lambda n: C.line_root(_names[_pool[n]])
def _stops_of(stg, row):
    """Route step -> packed stop, which counts the added heal stops too."""
    rt, out, j = [x for L in row["legs"] for x in L["rt"]], [], 0
    for x in _steps_of[stg]:
        while [_pool[rt[j][0]], *rt[j][2:5]] != [x["kind"], x["map"], *x["at"]]: j += 1
        out.append(j); j += 1
    return out
def _party_lines(row, k, pc, done):
    """Line roots the guide names at this point of a section: a helper that arrives or goes
    back (with the fill-in or boxed member whose seat it has), a catch or gift that takes its
    seat, and a stand-in's party change."""
    out = set()
    for e in row.get("em", []) + row.get("ch", []):
        if not e[9] or not ((k == e[9][0] and (done or not k)) or (e[6] and k == e[6][0] and pc)): continue
        out.add(_line_of(e[1]))
        if e[9][2] != -1: out.add(_line_of(e[9][2]))
        if e[6] and e[6][2] != -1: out.add(_line_of(e[6][2][1]))
    if done: out |= {_line_of(p[0]) for p in row["pp"] if len(p) > 6 and p[6] and p[6][0] == k}
    for b in row.get("bx", []):
        if b[0] == k and (done or pc): out |= {_line_of(n) for n in b[2]} | {_line_of(x[0]) for x in b[3]}
    # one put away for an in-game trade (a `bx` line's seventh field) and not taken out since:
    # its seat goes to a bird's catcher at the visit it would have come back at
    lent = {}
    for b in row.get("bx", []):
        if b[0] < k: lent.update({_line_of(n): 1 for n in (b[6:] and b[6])}); [lent.pop(_line_of(x[0]), 0) for x in b[3]]
    if any(w[0] == k for w in row.get("bw", [])): out |= {_line_of(w[2]) for w in row["bw"] if w[0] == k} & set(lent)
    for stop, how, _, ins, outs, *_ in (row.get("si") or [0] * 12)[11] or []:
        if stop == k and (done or (pc and not how)): out |= {_line_of(x[0]) for x in ins} | {_line_of(n) for n in outs}
    return out
_seat_early, _seat_form, _seat_free, _strip_moves, _swap_bad = [], [], [], [], []
for run, per_stage in secs.items():
    _starter = run.split("/")[-1]
    _hand = _STRIP.handed_over(_routej, av, _names, _starter)
    _forms, _was, _rows_of = collections.defaultdict(set), [], _packed[run]
    for _r, _at in _hand.items():
        _forms[_r] = ({n for n in _standin.received(_steps_of[_at[0]][_at[1]], _names) if C.line_root(_names[n]) == _r}
                      or {E.SPECIES[_r]["name"]})
    _stone_stop = {n: b["at"][0][:2] for b in _stonebuys.get(run, []) for n in b["teaches"]}
    for stg in sorted(int(k) for k, x in per_stage.items() if x):
        sec, row = per_stage[str(stg)], _rows_of[str(stg)]
        _at, _last = _stops_of(stg, row), sum(len(L["rt"]) for L in row["legs"])
        for _de in row["de"]: _forms[C.line_root(_names[_pool[_de[1]]])].add(_pool[_de[1]])
        # an evolved form the route has caught since is one the player has too
        for _n, (_s, _) in _route_got.items():
            if _s < stg: _forms[C.line_root(_names[_n])].add(_n)
        _used = _STRIP.uses(sec, _steps_of[stg], _names, _SEC.R.battle_key, wild=True)
        _from = {}                                  # the section's own form -> the stop it is that from
        for t in sec["team"]:
            _r = C.line_root(t["species"])
            _got, _buy = _hand.get(_r, (-1, 0)), _stone_stop.get(t["name"], (0, 0))
            if _got[0] < stg: _from[t["name"]] = _buy[1] if _buy[0] == stg else 0
            elif _got[0] == stg:
                _first = min((_at[i] for i, _ in _used.get(_r, ()) if i > _got[1]), default=99999)
                _from[t["name"]] = min(_first, max(_buy[1], _at[_got[1]] + 1) if _buy[0] == stg else 99999)
        for p in row["pp"]:
            _got = _hand.get(_line_of(p[0]), (-1, 0))
            # one whose slot a spare catch has names that stop last, and joins at a PC after it
            if (p[6][3 if len(p[6]) > 3 else 0] if len(p) > 6 and p[6] else -1) != (_at[_got[1]] if _got[0] == stg else -1):
                _seat_free.append((run, stg, _pool[p[0]]))
        for _k in range(_last):
            for _pc, _done in ((False, False), (True, False), (True, True)):
                _now = _STRIP.seats(row, _k, _done, _pc)
                for n in (n for n in _now if n is not None):
                    _r, _n = _line_of(n), _pool[n]
                    _got = _hand.get(_r, (-1, 0))
                    if _got[0] > stg or (_got[0] == stg and (_k, _done) < (_at[_got[1]], True)):
                        _seat_early.append((run, stg, _k, _n))
                    elif _n not in _forms[_r] and _k < _from.get(_n, 99999):
                        _seat_form.append((run, stg, _k, _n))
                _said = _party_lines(row, _k, _pc, _done)
                if not (_k or _pc) and _was:        # the change from the section before
                    _sw = row.get("sw") or [0, 0, 0, [], []]
                    _said |= {_line_of(n) for n in _sw[3]} | {_line_of(x[0]) for x in _sw[4]}
                    _said |= {_line_of(n) for n in row.get("al", [])}     # "is in your party already"
                _a, _b = {_line_of(n) for n in _was if n is not None}, {_line_of(n) for n in _now if n is not None}
                if (_a ^ _b) - _said and (_was or _k):
                    _strip_moves.append((run, stg, _k, sorted(x.removeprefix("SPECIES_") for x in (_a ^ _b) - _said)))
                _was = _now
        if row.get("sw"):
            # the PC it names is one the walk reaches before anybody who comes out is needed,
            # or else the page sends the player back to one
            _how, _stop, _town, _out, _in = row["sw"]
            _every = _STRIP.uses(sec, _steps_of[stg], _names, _SEC.R.battle_key, field=True)
            # a seat left for a catch or gift has to be free by then
            _due = [(g[1], 99999) for p in row["pp"] if _out and (g := _hand.get(_line_of(p[0]), (-1, 0)))[0] == stg]
            _need = min([u for n, *_ in _in for u in _every.get(_line_of(n), ())] + _due, default=(99999, 0))
            _pcs_here = [(i, pc[1], pc[0]) for i, s in enumerate(_steps_of[stg]) if (pc := _SEC.pc_on_walk(s))]
            _in_time = [p for p in _pcs_here if p[:2] <= _need]
            if _how == 0 and not any(_at[p[0]] == _stop and p[2] == _town for p in _in_time) or _how and _in_time:
                _swap_bad.append((run, stg, _how, _town, _need))
        for t in sec["team"]: _forms[C.line_root(t["species"])].add(t["name"])
check("no seat in Play's party strip names a Pokémon the route has not handed over by that stop",
      not _seat_early, f"{len({x[:2] + x[3:] for x in _seat_early})} seats: {_seat_early[:4]}")
check("no seat in Play's party strip names a form the Pokémon has not reached by that stop",
      not _seat_form, f"{len({x[:2] + x[3:] for x in _seat_form})} seats: {_seat_form[:4]}")
check("a free seat is filled at the stop that hands its Pokémon over",
      not _seat_free, f"{len(_seat_free)}: {_seat_free[:4]}")
check("every change Play's party strip makes, within and between sections, is one a guide line explains",
      not _strip_moves, f"{len(_strip_moves)}: {_strip_moves[:4]}")
check("a party change between sections is made at a PC before anybody who joins is needed",
      not _swap_bad, f"{len(_swap_bad)}: {_swap_bad[:4]}")
# The checks above compare the lines with the modules that wrote them. This one plays every run
# by the page alone (playthrough.py), with each Pokédex catch in the party or the PC where the
# game puts it. Seats kept for Geodude once filled with a Zubat, a line took a Kingler out of the
# PC that was still a Krabby, and one sent the player back down Victory Road to Viridian City for
# a Pokémon that only led wild battles.
import playthrough as _PT
_played = collections.defaultdict(list)
_held_by = {}            # run -> who is in the party at each step (Player.held)
for run, per_stage in secs.items():
    _way = run.split("/")
    _picks = (_pl["commitments"][_way[0]] if len(_way) == 2
              else _pl["coreOptions"][_way[1]][_way[2]][int(_way[0][4:])]["c"])
    _player = _PT.Player(_packed[run], per_stage, _steps_of, _stops_of, _SEC.pc_on_walk, _names,
                         _pool, _SEC.R.battle_key)
    for _kind, _what in _player.play(run, _way[-1], _picks).items():
        _played[_kind] += _what
    _held_by[run] = _player.held
for _kind, _name in _PT.CHECKS.items():
    _what = list(dict.fromkeys(map(str, _played[_kind])))
    check(f"played by the page alone, {_name}", not _what, f"{len(_what)}: {'; '.join(_what[:4])}")
# What the lines above rest on. A party change with nobody in it reads "go back to the
# Pokémon Center and ."; and a party that has shrunk before a Pokémon put away for a trade
# comes back needs no spare boxed (a negative count once sliced most of them off).
import spares as _SP
_empty = [(run, s, k) for run, rows in _packed.items() for s, row in rows.items()
          for k, lines in (("sw", [row["sw"][3:5]] if row.get("sw") else []),
                           ("bx", [b[2:4] + b[5:] for b in row.get("bx", [])]),
                           ("tb", [t[2:4] for t in row.get("tb", [])]))
          if any(not any(x) for x in lines)]
check("every party-change line has somebody to put in the PC or take out", not _empty, f"{len(_empty)}: {_empty[:4]}")
check("no spare is boxed for a returning Pokémon the party already has room for",
      [_SP.surplus(*x) for x in ((5, 1, 1), (4, 3, 1), (2, 1, 1), (3, 0, 2))] == [1, 2, 0, 0])
# A Pokémon can't evolve in the PC, so it comes out under the name it went in by, or one that a
# Pokédex row listed since gives it (the player has it out to train it). Told by the lines alone,
# so that neither the module that words them nor the player above can explain a change away: a
# core's Graveler went in the PC in section 19 and a "Golem" came out in section 20, its trade
# (which needs it in the party) being nobody's step.
def _renamed_in_pc(rows):
    """([(section, stop, name taken out, names it went in as, where)], how many were followed)."""
    bad, seen, box = [], 0, {}      # box: line root -> [where, names it went in as, rows since]
    made = set()                    # every form a Pokédex row has made by this section
    root = lambda n: C.line_root(_names[n])
    for s in sorted(rows, key=int):
        row, at = rows[s], []
        si = row.get("si") or []
        bird = lambda n: si[12] if len(si) > 12 and n == si[0] else n    # the name it goes by now
        if sw := row.get("sw"): at.append((0 if sw[0] else sw[1], sw[3], sw[4]))
        at += [(b[0], b[2] + (b[6] if len(b) > 6 else []), b[3]) for b in row.get("bx", [])]
        at += [(e[0], [bird(n) for n in (e[6] if len(e) > 6 else e[4])], e[3]) for e in (si[11] if si else 0) or [] if e[1] == 0]
        at += [(b[0] + 0.5, b[2], b[3]) for b in row.get("tb", [])]     # a walk back after the trade
        for h in row.get("em", []) + row.get("ch", []):
            kept = h[9][2] if h[9] and h[9][2] != -1 else None          # whose seat the helper has
            if kept is not None and h[9][3]: at.append((h[9][0], [kept], []))
            if h[6] and h[6][0] >= 0:
                at.append((h[6][0], [h[1]], [h[6][2]] if h[6][2] != -1 else [[kept, kept]] if kept is not None else []))
        grew = [(_pool[d[0]], _pool[d[1]]) for d in row["de"]]
        for k, outs, ins in sorted(at, key=lambda x: x[0]):
            for n in (_pool[x[0]] for x in ins):
                if not (put := box.pop(root(n), None)): continue        # caught into the PC
                seen += 1
                names = set(put[1])
                for _ in put[2] + grew: names |= {b for a, b in put[2] + grew if a in names}
                # a row made an `n` before this one went in, so this one is another of the line and
                # that `n` was caught into the PC, where no line put it: the Nidoran♂ of Route 3
                # was a Nidoking by section 8, and the Nidorino boxed in 13 came in a trade
                # and one the route itself has caught as an `n` by then is in the PC as that
                if n not in names and n not in put[3] and _route_got.get(n, (999,))[0] >= int(s): bad.append((s, k, n, "went in as", sorted(put[1]), put[0]))
            for n in (_pool[x] for x in outs):
                # two of a line in the PC: which of them comes out is another check's
                had = box.get(root(n), [None, set(), [], frozenset()])
                box[root(n)] = [(s, k), had[1] | {n}, had[2] + grew, had[3] if had[1] else frozenset(made)]
        for put in box.values(): put[2].extend(grew)
        made |= {b for _, b in grew}
    return bad, seen
_pc_names, _followed = [], 0
for run, rows in _packed.items():
    _b, _n = _renamed_in_pc(rows)
    _pc_names += [(run, *x) for x in _b]; _followed += _n
_pi = {n: _pool.index(n) for n in ("Geodude", "Graveler", "Golem")}
_pc_row = lambda outs=(), ins=(), de=(): {"de": [[_pi[a], _pi[b]] for a, b in de],
                                          "bx": [[1, 0, [_pi[n] for n in outs], [[_pi[n]] * 2 for n in ins], []]]}
check("a Pokémon comes out of the PC under the name it went in by, or one a Pokédex row since gives it",
      _followed > 0 and not _pc_names
      and [len(_renamed_in_pc({"19": _pc_row(a), "20": _pc_row((), b, de)})[0]) for a, b, de in (
          (["Graveler"], ["Golem"], ()), (["Golem"], ["Golem"], ()), (["Geodude"], ["Graveler"], [("Geodude", "Graveler")]))] == [1, 0, 0]
      # two of a line: one a row had made before the other went in, and not after
      and [len(_renamed_in_pc({"18": _pc_row(de=a), "19": _pc_row(["Geodude"], de=b), "20": _pc_row((), ["Golem"])})[0])
           for a, b in (([("Graveler", "Golem")], ()), ((), [("Graveler", "Golem")]))] == [0, 1],
      f"{_followed} followed, {len(_pc_names)}: {_pc_names[:4]}")
# The trade itself, on a made-up section: one in the party is the traded form as the section
# that fields it starts, and one still a level short, one the section hands over, and one a
# stand-in bird keeps in the PC all through are not. The played reader trades at a PC, and only
# who is along: a Graveler in its PC stays one, or this fault would not have shown.
_gol, _grav, _geo = "SPECIES_GOLEM", "SPECIES_GRAVELER", "SPECIES_GEODUDE"
_tr = lambda form, since=9, **sec: _STRIP._traded({"team": [{"species": _gol}], **sec}, {_geo: form}, {_geo: (since, 0)}, 19, _names)
_reader = object.__new__(_PT.Player)
_reader.names, _reader.pool = _names, _pool
_reader.s, _reader.trades, _reader.ready = 19, collections.defaultdict(list), {}
_reader.party, _reader.box = [_PT.Mon("Graveler", 1)], [_PT.Mon("Graveler", 2)]
_reader.trade_up({"pp": [[_pi["Golem"], 0, [], 0, 31, -1, 0]]}, {_geo: "Golem"})
check("a trade evolution is made as the section that fields it starts, by one in the party and not one in the PC",
      _tr(_grav) == {_geo: _gol} and not _tr(_geo) and not _tr(_grav, 19)
      and not _tr(_grav, standIn={"away": ["Golem"], "events": []})
      and (_reader.party[0].name, _reader.box[0].name) == ("Golem", "Graveler"),
      f"{_tr(_grav)} {_reader.party[0].name} {_reader.box[0].name}")
# And the page says to make it. A core six's Golem just replaced its Graveler in the party strip,
# with no line telling the player to trade it. Every traded form a run fields has one line, no
# later than its first battle or field move and than any PC line that calls it by the new name,
# with the Pokémon in the party, at a PC the walk (or the section's own swap) passes; one the
# section still has to raise to the form that is traded has it on the Train stop that does.
_trade_from = {ev["to"]: sp for sp, evs in E.EVOS.items() for ev in evs if ev["method"].startswith("TRADE")}
_evolves_at = {ev["to"]: P.evolve_level(sp, ev["to"], ev["param"]) for sp, evs in E.EVOS.items()
               for ev in evs if ev["method"] == "LEVEL"}
# line root -> the names the route hands it over as: a wild Haunter below Lv 25 is one already
_handed = collections.defaultdict(set)
for _st in _routej["stages"]:
    for _x in _st["steps"]:
        for _n in _standin.received(_x, _names): _handed[C.line_root(_names[_n])].add(_n)
def _trade_faults(run, rows, solved, held):
    bad, said, need, named = [], collections.defaultdict(list), {}, {}
    for s in sorted(map(int, rows)):
        row, sec = rows[str(s)], solved[str(s)]
        at, rt = _stops_of(s, row), [x for L in row["legs"] for x in L["rt"]]
        used = _STRIP.uses(sec, _steps_of[s], _names, _SEC.R.battle_key, wild=True, field=True)
        for t in sec["team"]:
            if t["species"] in _trade_from and (u := used.get(C.line_root(t["species"]))):
                need.setdefault(t["name"], (s, at[min(u)[0]]))
        sw = row.get("sw")
        for k, xs in ([(0 if sw[0] else sw[1], sw[3] + [x[0] for x in sw[4]])] if sw else []) + [
                (b[0], b[2] + [x[0] for x in b[3]]) for b in row.get("bx", [])]:
            for x in xs: named.setdefault(_pool[x], (s, k))
        for k, town, frm, to, lv, late in row.get("tv", []):
            frm, to = _pool[frm], _pool[to]
            said[to].append((s, k))
            root = C.line_root(_names[to])
            bills = [e for e in sec.get("training") or [] if C.line_root(e["species"]) == root]
            if _trade_from.get(_names[to]) != _names[frm]: bad.append((run, s, frm, to, "no such trade"))
            step = next((i for i, j in enumerate(at) if j >= k), len(at) - 1)
            along = held[s][step][0] | set(held[s][step][1])
            if root not in along: bad.append((run, s, k, to, "not in the party"))
            if lv:
                tr = rt[k][18]
                if not (town and tr and (bill := sec["training"][tr[0]]) in bills and bill["from"] < lv <= bill["to"] and lv == _evolves_at.get(_names[frm])):
                    bad.append((run, s, k, to, "not on the Train stop that reaches the level", lv))
                continue
            # caught below the level its trade takes, it has been raised to it by now
            if any(e["from"] < _evolves_at.get(_names[frm], 0) and frm not in _handed.get(root, ()) for e in bills):
                bad.append((run, s, k, to, "still has to be raised to", frm))
            if late == 2:       # sent back: no PC passed since it joined, and a town that has one
                got = next(i for i, h in enumerate(held[s]) if root in h[0] | set(h[1]))
                if any(map(_SEC.pc_on_walk, _steps_of[s][got:step + 1])) or not _SEC.pc_on_walk({"path": [[town, 0, 0]]}):
                    bad.append((run, s, k, to, "sent back past a PC, or to a town with none", town))
                continue
            # (a line on the Train stop of that same town comes ahead of the walk past its PC)
            until = max(step, min(used.get(root, [(step, 0)]))[0]) if rt[k][18] else step
            if not (any((pc := _SEC.pc_on_walk(x)) and pc[0] == town for x in _steps_of[s][step:until + 1]) or (sw and sw[0] and sw[2] == town)
                      or any(b[0] == k and b[1] == town for b in row.get("bx", []))):
                bad.append((run, s, k, to, "no PC there", town))
    for to, when in need.items():
        if len(said[to]) != 1: bad.append((run, to, "lines", said[to])); continue
        if said[to][0] > min(when, named.get(to, when)): bad.append((run, to, said[to][0], "needed by", when, named.get(to)))
    return bad + [(run, to, "never fielded") for to in said if said[to] and to not in need]
_trade_bad = [x for run in _packed for x in _trade_faults(run, _packed[run], secs[run], _held_by[run])]
_trade_n = {m: sum(len(row.get("tv", [])) for run, rows in _packed.items() if f"/{m}/" in f"/{run}" for row in rows.values()) for m in ("no", "yes")}
check("every trade evolution a run fields has one line, at a PC in time, or on the Train stop that readies it",
      not _trade_bad and not _trade_n["no"] and _trade_n["yes"] > 0, f"{_trade_n}, {len(_trade_bad)}: {_trade_bad[:4]}")
check("the played runs raise no other kind of fault", not set(_played) - set(_PT.CHECKS), str(sorted(_played)))
# Level grinding is a step of the walk (train_stops.py). The guide billed the grind in a card at
# the top of the section and nowhere else, and a LeafGreen Squirtle run walked into the Route 22
# rival at L9 where the core six's plan had L11. Every row a section bills has one Train stop,
# named for it, before the first trainer the solve sends that Pokemon into (for a core grind made
# partway through, core.FightLevels' `before`, the trainer it names). It names only wild areas
# open by that section (encounters.json's stage), and they cover the row's levels end to end.
# And its Pokemon is in the party there, by the page's own party lines as the player above
# follows them: the first cut only kept the stop after the catch, so a Safari Zone Kangaskhan
# caught with six along was trained thirteen stops before it came out of the PC, and a section
# that opens with a swap at Fuchsia's PC trained the Dodrio that swap fetches before it. Where
# the Pokemon only comes out at a PC on the walk to the fight that needs it, the stop names
# that PC's town. Read from the payload and the solved log, not from train_stops' own placement.
_wild_open = {(n.get("location") or n.get("name"), n.get("method")): n.get("stage", 99)
              for n in json.load(open(f"{OUT}/encounters.json")) if n.get("kind") == "wild"}
_train_bad = []
for run, per_stage in secs.items():
    for stg, sec in per_stage.items():
        if not sec: continue
        row = _packed[run][str(stg)]
        _rt = [x for L in row["legs"] for x in L["rt"]]
        _tstops = [(j, x) for j, x in enumerate(_rt) if _pool[x[0]] == "train"]
        _fight_at = [j for j, x in enumerate(_rt) if _pool[x[0]] == "trainer"]
        _fights = [l for l in sec["log"] if l["kind"] not in ("wild", "scripted")]
        if (sorted(x[18][0] if x[18] else -1 for _, x in _tstops) != list(range(len(sec.get("training") or [])))
                or len(row["tr"]) != len(sec.get("training") or [])
                or any(x[18] for x in _rt if _pool[x[0]] != "train")):
            _train_bad.append((run, stg, "one stop per row")); continue
        for j, x in _tstops:
            e = sec["training"][x[18][0]]
            _root = C.line_root(e["species"])
            if _pool[x[1]] != f"Train {e['name']} to Lv {e['to']}":
                _train_bad.append((run, stg, e["name"], "name"))
            _first = next((n for n, l in enumerate(_fights)
                           if (l["id"] == e["before"] if e.get("before") else
                               any(st.get("bySpecies") and C.line_root(st["bySpecies"]) == _root for st in l["steps"]))),
                          None)
            if _first is not None and not j < _fight_at[_first]:
                _train_bad.append((run, stg, e["name"], "after", _fights[_first]["enc"]))
            _at = _stops_of(int(stg), row)
            _along, _out_of = _held_by[run][int(stg)][next((i for i, a in enumerate(_at) if a > j), len(_at))]
            if x[18][2] != (0 if _root in _along else _out_of.get(_root, -1)):
                _train_bad.append((run, stg, e["name"], "not in the party", x[18][2]))
            _areas = [(_pool[a], _pool[m], lo, hi) for a, m, lo, hi in x[18][1]]
            if any(_wild_open.get((a, m), 99) > int(stg) for a, m, _, _ in _areas):
                _train_bad.append((run, stg, e["name"], "area not open yet", _areas))
            if _areas and ([_areas[0][2], _areas[-1][3]] != [e["from"], e["to"] - e.get("candies", 0)]
                           or any(p[3] != q[2] for p, q in zip(_areas, _areas[1:]))):
                _train_bad.append((run, stg, e["name"], "levels", _areas))
check("every grind a section bills is a Train stop, with its Pokémon in the party, before the first trainer it is sent into",
      not _train_bad, f"{len(_train_bad)}: {_train_bad[:4]}")
# What the run buys on the way, Poké Balls and healing items, is one list on a stop of the
# walk (stop slot 19, kind "mart"), not a sentence on another stop: one per shop door and
# route step the plan buys at, placed between the step
# before and the step whose walk passes the shop, standing at the shop's door in a town
# that walk is on, and saying what the plan buys there. Read from the payload.
_mart_bad = []
_mart_walks = collections.defaultdict(list)     # the walks to and on from a Buy stop -> the runs that make them
for run, rows in _packed.items():
    _want = collections.defaultdict(list)
    _bp_run = _ball_plans[run]
    # (a door, not a counter: Celadon's Dept. Store sells X items three floors above its Potions)
    _visit = lambda b: (b["stage"], b["step"], _BALLS.door(b["mart"])[0])
    for _b in _bp_run["buys"] + _bp_run["heals"]: _want[_visit(_b)].append(_b)
    _seen, _rt, _before = set(), [], []      # _before: the stops of the sections before
    for stg, row in sorted(rows.items(), key=lambda q: int(q[0])):
        _before = _before + _rt
        _rt = [x for L in row["legs"] for x in L["rt"]]
        _at = _stops_of(int(stg), row)
        for j, x in enumerate(_rt):
            if _pool[x[0]] != _BALLS.MART: continue
            _i = next((i for i, k in enumerate(_at) if k > j), None)
            _hit = next((k for k in _want if k[:2] == (int(stg), _i) and _BALLS.door(_want[k][0]["mart"]) == (x[2], [x[3], x[4]])
                         and k not in _seen), None)
            if _hit is None or (_i and _at[_i - 1] > j): _mart_bad.append((run, stg, j, "no buy here")); continue
            _seen.add(_hit)
            _bs, _hs = [b for b in _want[_hit] if "ball" in b], [b for b in _want[_hit] if "item" in b]
            _cut_here = [b for b in _bp_run["broke"] if _visit(b) == _hit]
            # one row a thing, the balls first, then what the fights may need, then the League's own
            _list = [[_BALLS.NAME[b["ball"]], b["count"], b["yen"]] for b in _bs]
            _own = [b["item"] for b in _hs if not b.get("league")]
            for _it in dict.fromkeys(_own + [b["item"] for b in _hs]):
                _n_it = sum(b["count"] for b in _hs if b["item"] == _it)
                _list.append([E.ITEMS[_it]["name"], _n_it, _n_it * E.ITEMS[_it]["price"]])
            _said = [f"{n} {nm}" + ("s" if n > 1 else "") for nm, n, _ in _list]
            if (x[2] not in _BALLS._passes(_steps_of[int(stg)][_i])
                    or [_pool[x[19][0]], x[19][1]] != [_BALLS.shop_name(tuple(sorted({b["mart"] for b in _want[_hit]}))), sum(b["yen"] for b in _want[_hit])]
                    or x[19][3] != sum(b["missing"] for b in _cut_here)
                    or x[19][6] != int(any(b["pocket"] >= _BALLS.price(b["ball"]) for b in _cut_here))
                    or x[19][8] != [len(_bs), sum(b["missing"] for b in _bp_run["healCut"] if _visit(b) == _hit),
                                    len({b["item"] for b in _hs} - set(_own))]
                    or (x[19][7] and [_pool[x[19][7][0]], x[19][7][1]]) != next(
                        (["Moltres", b["count"]] for b in _bs if b["ball"] == "Ultra" and b.get("ultras")),
                        next((["Moltres", 0] for b in _bs if b["ball"] == "Poke" and b.get("sure") == "Moltres"
                              and any(c.get("mix") for c in _ball_plans[run]["catches"])), 0))
                    # whose balls it holds, how often they are enough, and if it is there again after a run
                    or (x[19][4] and [_pool[x[19][4][0]], *x[19][4][1:]]) != next(
                        ([b["sure"], round(100 * _BALLS.sure_of(b["sure"])), int(b["sure"] in _BALLS.BIRDS)] for b in _bs if b.get("sure")), 0)
                    or [[_pool[b], n, y] for b, n, y in x[19][2]] != _list
                    or _pool[x[1]] != "Buy " + (", ".join(_said[:-1]) + " and " if _said[1:] else "") + _said[-1]):
                _mart_bad.append((run, stg, j, _pool[x[1]]))
            if j and _pool[_rt[j - 1][0]] == _BALLS.MART: continue     # one walk, two shops: taken together
            # the heal at the end of a leg that this walk sets off from, if any
            _hl = next((y for y in reversed(_rt[:j]) if not (y[18] or y[19])), None)
            _hl = _hl[2:5] if _hl and _pool[_hl[0]] == "heal" and _hl[7] and (not _i or _rt[_at[_i - 1]] is not _hl) else None
            _mart_walks[json.dumps([[[y[7], y[5], y[2:5]] for y in _rt[j:_at[_i] + 1]], int(stg), _i, _hl,
                                      next(([y[7][-1][0], *y[7][-1][1][-2:]] for y in reversed(_before + _rt[:j]) if y[7]), None)])].append(run)
    _mart_bad += [(run, *k, "not a stop") for k in _want if k not in _seen]
# A Mart stop's tick is its kind, name, door and section (the page's `stopKey`, read here
# from app_template.html so that the rule checked is the one the page ticks by): no two
# Mart stops of a whole run share one, or one tick would mark both ("Buy 8 Poké Balls" at
# Viridian's door comes in two sections). And no two stand back to back at one door: the
# first would have bought it all (the money in hand is the same).
_key_src = re.search(r"const stopKey = s => \[(.+?)\]\.join", open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_template.html")).read())[1]
def _mart_ticks(stops):
    """(the keys more than one Mart stop of a run ticks by, how many keys only the
    section tells apart) for [(kind, what, map, x, y, section)], the fields the page's
    stopKey joins for a Mart stop."""
    keys = collections.Counter(stops)
    return [k for k, n in keys.items() if n > 1], len(keys) - len({k[:5] for k in keys})
# The cases a version's own runs are known to hold: there the guard must meet them, and the
# made-up pair beside it is not enough. A version without one is held to the made-up case.
_REAL_CASES = {"lg": {"the same buy twice at a door"},
               "fr": set()}[E.VERSION]
_mart_twice, _mart_again = [], 0
for run, rows in _packed.items():
    _all_keys = []
    for stg, row in rows.items():
        _rt = [x for L in row["legs"] for x in L["rt"]]
        for x in _rt:
            if _pool[x[0]] != _BALLS.MART: continue
            if x[19][5] != int(stg): _mart_twice.append((run, stg, "says section", x[19][5]))
            _all_keys.append((_pool[x[0]], _pool[x[1]], x[2], x[3], x[4], x[19][5]))
        for _a, _b in zip(_rt, _rt[1:]):
            if _pool[_a[0]] == _pool[_b[0]] == _BALLS.MART and _a[2:5] == _b[2:5]: _mart_twice.append((run, stg, "back to back", _pool[_a[1]], _pool[_b[1]]))
    _clash, _again = _mart_ticks(_all_keys)
    _mart_twice += [(run, "one tick for two buys", k) for k in _clash]
    # (the case the section is in the key for: the same buy at the same door, sections apart)
    _mart_again += _again
# The rule on its own, on a made-up pair: the same buy at Viridian's door in two sections is
# two ticks, told apart by the section alone, and the same pair in one section is one tick
# for two buys.
_door = (_BALLS.MART, "Buy 8 Poké Balls", "ViridianCity", 36, 19)
_mart_toy = _mart_ticks([(*_door, 2), (*_door, 3)]) == ([], 1) and _mart_ticks([(*_door, 2), (*_door, 2)]) == ([(*_door, 2)], 0)
check("a run's Mart stops each have a tick of their own, the same buy at one door in two sections too, and no two stand back to back at one door",
      not _mart_twice and _mart_toy and (_mart_again > 0 or "the same buy twice at a door" not in _REAL_CASES) and _key_src.replace(" ", "") == 'str(s[0]),str(s[1]),s[2],s[3],s[4],...(s[19]?["s"+s[19][5]]:[])',
      f"{len(_mart_twice)}: {_mart_twice[:4]}; {_mart_again} repeats told apart in the runs, and the made-up pair; key: {_key_src}")
check("every Poké Ball and healing item is bought at a Mart stop of the walk, at the shop the walk passes, one list and one total a visit",
      any(_p["buys"] for _p in _ball_plans.values()) and not _mart_bad, f"{len(_mart_bad)}: {_mart_bad[:4]}")
# And the page walks there. The stops had a pin on the door and no path, and the next stop set
# off from before the shop: Pewter's led from Brock's gym straight past it. The two walks join
# at the door, begin and end where the route step's own does, take only moves the game allows
# (world.neighbours), and cross no water, cut tree, boulder, body or sight line of their own.
import mart_paths as _MP
def _steps_before(stage, i):
    return [s for st in _routej["stages"] if st["stage"] <= stage
            for s in (st["steps"] if st["stage"] < stage else st["steps"][:i])]
def _ground(stage, i):
    """What a walk to the section's route step `i` may cross beside its own tiles (mart_paths.settled)."""
    return _MP.settled(_steps_before(stage, i))
def _beaten_ground(stage, i):
    """...and the tiles the trainers beaten by then stood on, free where they walked up to the
    player (the guard on those, below, fails a walk through one who did not)."""
    return _ground(stage, i)[0] | {(s["map"], *s["at"]) for s in _steps_before(stage, i) if s["kind"] == "trainer"}
def _from_heal(step, stage, i, spot, towns):
    """The route step as walked from a leg-end heal at `spot` (mart_paths.resume)."""
    path, more = _MP.resume(tuple(spot), step["path"], stage, _ground(stage, i), towns)
    return {**step, "path": path, "walk": step["walk"] + more}
def _shop_walk_faults(stops, step, stage, came=None, beaten=frozenset()):
    """What is wrong with the walks of the Buy stops made on the way to `step`, and with its own.
    A trainer who walks up to the player moves where a fight ends (the guard on those, below, plays
    every step of it): the first walk may set off from `came`, where the stop before it ended, go
    round that trainer over `beaten`, the lines of those already beaten, and the last may end where
    the step's own trainer sees the player."""
    flat = lambda runs: _MP.tiles([(m, *c[i:i + 2]) for m, c in runs for i in range(0, len(c), 2)])
    *shops, last = [(flat(runs), paces, tuple(at)) for runs, paces, at in stops]
    way, path, bad = _MP.tiles(step["path"]), step["path"], []
    for w, _, door in shops:
        cut = _MP.split(path, door, stage)
        # a pin alone is right only where the walk can't reach the door
        if bool(w) != bool(cut) or (w and w[-1] != door): bad.append("not to the door")
        if cut: path = cut[2]
    walks = [w for w, _, _ in shops if w] + [last[0]]
    if not all(walks): return bad + ["no walk on"]
    if any(a[-1] != b[0] for a, b in zip(walks, walks[1:])): bad.append("doesn't set off from the door")
    if (walks[0][0] not in (way[0], came) or walks[-1][-1] != way[-1] and not (
            step["kind"] == "trainer" and any((m, *step["at"]) == (step["map"], *at) and walks[-1][-1] == (m, *t)
                                              for m, cone, at in _aggro for t in cone))): bad.append("ends elsewhere")
    own = set(way) | {door for _, _, door in shops} | beaten
    if any(_MP.off_limits(t) for w in walks for t in w if t not in own): bad.append("over water, an obstacle or a trainer's line")
    known = set(zip(way, way[1:]))
    for w in walks:
        k = 0
        while k < len(w) - 1:
            to = {t for t, _ in _MP.WD.neighbours(w[k], stage)}
            if (w[k], w[k + 1]) in known or w[k + 1] in to: k += 1
            elif w[k + 2:k + 3] and w[k + 2] in to: k += 2       # over a ledge
            else:
                bad.append(("no such move", (w[k], w[k + 1]))); break
    if (any(n != max(0, len(w) - 1) for w, n, _ in shops)
            or sum(n for _, n, _ in shops) + last[1] - step["walk"] != sum(len(w) - 1 for w in walks) - (len(way) - 1)):
        bad.append("steps miscounted")
    return bad
_walk_bad = []
for _w, _runs in _mart_walks.items():
    _rows, _sg, _i, _hl, _came = json.loads(_w)
    _step = _steps_of[_sg][_i]
    if _hl: _step = _from_heal(_step, _sg, _i, _hl, sorted({y[2][0] for y in _rows[:-1]}))
    _walk_bad += [(_runs[0], _sg, _rows[0][2][0], x) for x in _shop_walk_faults(_rows, _step, _sg, _came and tuple(_came), _beaten_ground(_sg, _i))]
check("the walk to every Poké Ball buy ends at the shop's door, and the next stop's sets off from there",
      _mart_walks and not _walk_bad, f"{len(_mart_walks)} walks, {len(_walk_bad)}: {_walk_bad[:4]}")
# The page draws one line: every stop's walk sets off where the last one ended. After eight heals
# in every run the next walk began back at the fight before (Route 3's Jigglypuff grass, with the
# player at the Route 4 Center), and a heal at the end of a flight came before the flight. A
# flight, Teleport or Dig breaks the line, and so does what the route itself does (Mr. Fuji takes
# you from the Tower to his house, PokemonTower_7F scripts.inc).
_own_jumps, _end = set(), None
for _st in _routej["stages"]:
    for _s in _st["steps"]:
        if not _s.get("path"): continue
        if _end and tuple(_s["path"][0]) != _end: _own_jumps.add((_end, tuple(_s["path"][0])))
        _end = tuple(_s["path"][-1])
_line_bad, _heal_steps = set(), {}
for run, rows in _packed.items():
    _end = None
    for stg in sorted(rows, key=int):
        for L in rows[stg]["legs"]:
            for j, x in enumerate(L["rt"]):
                _kind, _what = _pool[x[0]], _pool[x[1]]
                if _kind == _BALLS.MART and not x[7]: continue           # a pin alone: checked above
                if _kind == "heal" and not x[7]:
                    _on = next((y for y in L["rt"][j + 1:] if not (y[18] or y[19])), None)
                    if not _on or _on[6] != x[2]: _line_bad.add((int(stg), _what, "no walk and no flight there"))
                    continue
                if not x[7]: continue
                a, b = (x[7][0][0], *x[7][0][1][:2]), (x[7][-1][0], *x[7][-1][1][-2:])
                # a shop's walk may open with the hop of the stop it is made on the way to
                _lead = next((y for y in L["rt"][j:] if not (y[18] or y[19])), x) if _kind == _BALLS.MART else x
                if _end and a != _end and (_end, a) not in _own_jumps and not (_lead[6] or _lead[14] or _lead[15]):
                    _line_bad.add((int(stg), _what, _end, a))
                if _kind == "heal" and _what.startswith("Heal up"): _heal_steps[(int(stg), _what, b)] = x
                _end = b
check("every walk the page draws sets off where the last one ended, but for a flight, Teleport, Dig or the route's own jump",
      _heal_steps and not _line_bad, f"{len(_line_bad)}: {sorted(_line_bad, key=str)[:6]}")
# Two heals at one Center with no fight or hunt between them are one heal too many
_twice = set()
for run, rows in _packed.items():
    for stg, row in rows.items():
        _last = None
        for x in (x for L in row["legs"] for x in L["rt"]):
            if _pool[x[0]] == "heal":
                if _last == x[2]: _twice.add((int(stg), _pool[x[1]]))
                _last = x[2]
            elif _pool[x[0]] in ("trainer", "catch", "train", "scripted") or _BALLS.scripted_battle(
                    {"kind": _pool[x[0]], "what": _pool[x[1]], "map": x[2], "species": ["?"]}): _last = None
check("no walk heals twice at one Pokémon Center with nothing fought between", not _twice, str(sorted(_twice)[:5]))
# The trainers who walk up. One who sees the player comes to the tile next to them
# (TrainerSeeFunc_TrainerApproach, src/trainer_see.c) and is a wall there until the map is loaded
# again (OverrideTemplateCoordsForObjectEvent; LoadObjEventTemplatesFromHeader, src/overworld.c).
# The route draws the walk to a fight up to the trainer's own tile and the next one from there, so
# in both versions 66 walks went through somebody who had just been beaten, and after Black Belt
# Takashi in Viridian's Gym the way drawn was shut. Here every run's walks are played a tile at a
# time on the maps' own data, with none of spotted.py: who sees the player where, where they end
# up, and what the player then walks into.
_WALKERS = collections.defaultdict(list)       # map -> [(trainer, x, y, sight, ways they look, a body in the way)]
_label_of = {}
for _f in _glob.glob(f"{_PF}/data/maps/*/scripts.inc") + _glob.glob(f"{_PF}/data/scripts/*.inc"):
    for _l, _body in re.findall(r"^(\w+)::[^\n]*\n(.*?)(?=^\w+::|\Z)", open(_f, encoding="utf-8", errors="replace").read(), re.S | re.M):
        _hit = re.search(r"trainerbattle\w*\s+(TRAINER_\w+)", _body)
        if _hit: _label_of.setdefault(_l, _hit[1])
_WAYS = {"UP": (0, -1), "DOWN": (0, 1), "LEFT": (-1, 0), "RIGHT": (1, 0)}
for _m, _mj in RO.maps().items():
    for _o in _mj.get("object_events", []):
        if _o.get("trainer_type", "TRAINER_TYPE_NONE") != "TRAINER_TYPE_NONE":
            _mt, _who = _o["movement_type"].split("_"), _label_of.get(_o["script"]) or _t2c.get((_m, _o["x"], _o["y"]))
            if not _who: continue       # a boulder on Victory Road's 3F has a flag's name for its trainer_type
            _WALKERS[_m].append((_who, _o["x"], _o["y"],
                                 int(_o["trainer_sight_or_berry_tree_id"]),
                                 tuple(d for w, d in _WAYS.items() if w in _mt) or tuple(_WAYS.values()),
                                 not {"WANDER", "WALK", "RUN"} & set(_mt)))
@functools.lru_cache(maxsize=None)
def _seen_from(m, w):
    """{tile: how far off} where trainer `w` starts a battle: CheckPathBetweenTrainerAndPlayer."""
    g, out = WORLD.grid(m), {}
    for dx, dy in w[4]:
        up = g.elev[w[2] * g.w + w[1]]
        for n in range(1, w[3] + 1):
            x, y = w[1] + dx * n, w[2] + dy * n
            if (not g.inb(x, y) or g.c(x, y) or up and g.elev[y * g.w + x] not in (0, 15, up)
                    or not WORLD._edge_ok(g.b(x - dx, y - dy), g.b(x, y), dx, dy)): break
            out.setdefault((x, y), (n, (dx, dy)))
            if (x, y) in g.blockers: break
    return out
def _paces(path):
    """[(map, x, y, 1 if the game loads the map there)] along a corner-point path."""
    out = []
    for m, x, y in path:
        if out and out[-1][0] == m:
            _, a, b, _ = out[-1]
            pad = any((w[0], w[1]) == (a, b) and WORLD._const_to_folder().get(w[2]) == m
                      and WORLD.grid(m).warps[int(w[3])][:2] == (x, y) for w in WORLD.grid(m).warps if w[3].isdigit()
                      and int(w[3]) < len(WORLD.grid(m).warps))
            n = max(abs(x - a), abs(y - b))
            if pad or (x != a and y != b): out.append((m, x, y, 1))
            else: out += [(m, a + (x - a) * k // n, b + (y - b) * k // n, 0) for k in range(1, n + 1)]
        else: out.append((m, x, y, 1))
    return out
@functools.lru_cache(maxsize=None)
def _bad_move(a, b, stage, slide):
    """(what is wrong with a -> b, which way the player slides after it). `slide`: the way they
    slide now, over arrow tiles (WORLD._spin_slide has the ROM's rule)."""
    g, (m, x, y), d = WORLD.grid(a[0]), b, (b[1] - a[1], b[2] - a[2])
    if slide and d != slide: return "leaves the arrows", None
    jump = lambda t: WORLD.MB_JUMP.get(g.b(t[1], t[2]))
    ok = slide or jump(a) == d or jump(b) == d or g.b(x, y) in WORLD.MB_SPIN or any(t == b for t, _ in WORLD.neighbours(a, stage))
    on = WORLD.MB_SPIN.get(g.b(x, y), slide)
    if on:
        nx, ny = x + on[0], y + on[1]
        if g.b(x, y) == WORLD.MB_STOP_SPINNING or not (g.inb(nx, ny) and WORLD._tile_open(g, nx, ny, stage, True)): on = None
    return (None if ok else "no such move"), on
@functools.lru_cache(maxsize=None)
def _folk(m, n):
    """(tiles where somebody stands still on the way to route step `n`, tiles whose people are not there then)."""
    pace = {(o["x"], o["y"]) for o in RO.maps()[m].get("object_events", []) if {"WANDER", "WALK", "RUN"} & set(o.get("movement_type", "").split("_"))}
    rows = _people.get(m, [])
    there = {tuple(r[3:5]) for r in rows if _npc_there(r, n)}
    return there - pace, {tuple(r[3:5]) for r in rows} - there
def _walk_faults(stops):
    """Play one run's stops, [(kind, map, path, trainer or None, the route's own path, hop, waits,
    stage, where the route's step ends)] -> ([(stop, fault)], {stop: (x, y, last stop the trainer is still there at)})."""
    bad, ups = [], {}
    pos, was, beaten, stand, since = None, None, set(), {}, {}
    def load(j):
        for w, at in since.items():
            if at in ups and len(ups[at]) == 2: ups[at] += (j,)
        stand.clear(); since.clear()
    due, last = 0, -1       # the route step walked to, the stop of the one before
    for j, (kind, mp, path, foe, own, hop, waits, stage, ends) in enumerate(stops):
        if not path: continue
        # who has left for good since the last step is in nobody's way
        for w in [w for w, at in stand.items() if w[1:3] in _folk(at[0], due)[1]]:
            if (at := since.pop(w, None)) in ups and len(ups[at]) == 2: ups[at] += (last,)
            del stand[w]
        way = _paces(path)
        here = way[0][:3]
        if hop or pos is None or own and tuple(own[0]) != was: load(j - 1)
        elif here != pos and (was, here) not in _own_jumps: bad.append((j, "doesn't set off from where the player is", pos, here))
        # the route's walk may cross what a way round must not: water, a tree, a warp pad
        drawn = {p[:3] for p in _paces(own)} if own else set()
        swims = any(_MP.on_water(t) for t in drawn)
        slide, met = None, None
        for n, (m, x, y, loads) in enumerate(way):
            at = (m, x, y)
            if loads and n: load(j); slide = None
            g, crowd = WORLD.grid(m), _WALKERS.get(m, [])
            if n:
                if at in stand.values(): bad.append((j, "through a trainer who walked up", at))
                elif any(w[1:3] == (x, y) and w[5] and w not in stand and w[1:3] not in _folk(m, due)[1] for w in crowd): bad.append((j, "through a trainer in their place", at))
                elif (x, y) in _folk(m, due)[0] and n < len(way) - 1 and not any(w[1:3] == (x, y) for w in crowd):
                    bad.append((j, "through somebody standing there", at))
                if not loads:
                    fault, slide = _bad_move(way[n - 1][:3], at, stage, slide)
                    if fault and not (way[n - 1][:3] in drawn and at in drawn): bad.append((j, fault, at))
                    if own and at not in drawn and ((x, y) in g.obstacle_hm or not swims and _MP.on_water(at) or (x, y) in g.warp_tiles
                                                    or (x, y) in g.blockers and (x, y) not in _folk(m, due)[1] and not any(w[1:3] == (x, y) for w in crowd)):
                        bad.append((j, "over water, an obstacle, a door or somebody", at))
            for w in crowd:
                if w[0] in beaten or (x, y) not in _seen_from(m, w): continue
                if w[0] != foe: bad.append((j, "seen by a trainer not yet due", w[0], at))
                elif n == len(way) - 1: met = met or (w, *_seen_from(m, w)[(x, y)])
                elif not waits: bad.append((j, "walks on after being seen", w[0], at))
            for name, tiles, home in _aggro:
                if name == m and (x, y) in tiles and _t2c.get((m, *home)) not in beaten | {foe, None}:
                    bad.append((j, "in the line of a trainer not yet due", _t2c[(m, *home)], at))
        pos = way[-1][:3]
        if ends: due, last = due + 1, j
        was = ends or pos      # (after a heal or a shop on the way too, where `own` is None)
        if foe:
            beaten.add(foe)
            for w in _WALKERS.get(pos[0], []):
                if w[0] == foe: stand[w] = (pos[0], *w[1:3])
            if met:
                w, off, (dx, dy) = met
                stand[w] = (pos[0], pos[1] - dx, pos[2] - dy)
                if off > 1: ups[j] = stand[w][1:]; since[w] = j
        if kind in ("heal", _BALLS.MART) and pos[1:] in WORLD.grid(pos[0]).warp_tiles: load(j)
    load(len(stops) - 1)
    return bad, ups
def _as_walked(rows):
    """A run's stops for `_walk_faults`, its trainers' `up` rows as {stop: (x, y, last stop)},
    and what is wrong with a walk's maps or its count of steps."""
    stops, ups, odd, prev = [], {}, [], None      # prev: the stop before is a heal or a shop put into the route's walk
    for stg in sorted(rows, key=int):
        at, n = dict(zip(_stops_of(int(stg), rows[stg]), _steps_of[int(stg)])), 0
        flat = [x for L in rows[stg]["legs"] for x in L["rt"]]
        base = len(stops)
        for L in rows[stg]["legs"]:
            for i, x, y, till in L.get("up", []): ups[base + n + i] = (x, y, base + n + till, base + n + len(L["rt"]) - 1)
            if L["st"] != sum(x[5] for x in L["rt"]): odd.append((stg, "leg's steps"))
            if [[m, [c for x in L["rt"] for k, c in x[7] if k == m]] for m, _ in L["mp"]] != L["mp"]: odd.append((stg, "leg's lines"))
            n += len(L["rt"])
        for k, x in enumerate(flat):
            step = at.get(k)
            path = [(m, *c[i:i + 2]) for m, c in x[7] for i in range(0, len(c), 2)]
            lead = next((y for y in flat[k:] if not (y[18] or y[19])), x) if x[19] else x
            hop = bool(lead[6] or lead[14] or lead[15]) and not (k and flat[k - 1][19] and flat[k - 1][7])
            foe = (step.get("enc") or "").split(":")[-1] if step and step["kind"] == "trainer" else None
            # after a heal or a shop on the way the walk is only the rest of the route's
            own = step["path"] if step and not prev else None
            if not x[18]: prev = not step and bool(x[7])
            stops.append((_pool[x[0]], x[2], path, foe, own, hop, "looks around" in (_pool[x[12]] if x[12] != -1 else ""), int(stg),
                          tuple(step["path"][-1]) if step and step["path"] else None))
            if own and path:
                if ([p[0] for p in _paces(own) if p[3]] != [p[0] for p in _paces(path) if p[3]] or not foe and tuple(own[-1]) != path[-1]):
                    odd.append((stg, _pool[x[1]], "ends elsewhere"))
                # a statue pressed on the way (the Pokémon Mansion's: the route's path stands there twice)
                if {tuple(a) for a, b in zip(own, own[1:]) if a == b} - {p[:3] for p in _paces(path)}: odd.append((stg, _pool[x[1]], "misses a switch"))
                if x[5] - step["walk"] != len(_paces(path)) - len(_paces(own)): odd.append((stg, _pool[x[1]], "steps miscounted"))
    return stops, ups, odd
_up_bad, _up_seen, _up_odd = set(), 0, set()
for run, rows in _packed.items():
    _walked_run, _said, _odd = _as_walked(rows)
    _bad, _ups = _walk_faults(_walked_run)
    _up_odd |= {(*x,) for x in _odd}
    _up_bad |= {(_walked_run[j][7], _walked_run[j][1], *x) for j, *x in _bad}
    _up_seen += len(_said)
    # (a leg's rows end with the leg)
    if {j: (x, y, min(till, end)) for j, (x, y, till, end) in _said.items()} != {
            j: (x, y, min(till, _said[j][3] if j in _said else till)) for j, (x, y, till) in _ups.items()}:
        _up_odd.add((run, "who walks up", str(sorted(set(_ups) ^ set(_said))[:4])))
check("no drawn walk goes through a trainer who walked up, or on past one who sees the player, and each sets off from where the last fight left them",
      _up_seen and not _up_bad, f"{_up_seen} walk up, {len(_up_bad)}: {sorted(_up_bad, key=str)[:5]}")
check("a walk drawn round a trainer passes the same maps, ends where the route's does and counts its own steps, and the page is told where each one stands",
      not _up_odd, f"{len(_up_odd)}: {sorted(_up_odd, key=str)[:5]}")
# The rule on its own: the route's own walks, which know of nobody walking up, must fail it.
_old = [(s["kind"], s["map"], [tuple(p) for p in s["path"]], (s.get("enc") or "").split(":")[-1] if s["kind"] == "trainer" else None,
         s["path"], any(isinstance(s.get(k), str) for k in ("fly", "teleport", "dig")), False, st["stage"],
         tuple(s["path"][-1]) if s["path"] else None) for st in _routej["stages"] for s in st["steps"]]
_caught = collections.Counter(x[1] for x in _walk_faults(_old)[0])
check("the replay sees a walk that goes on past a trainer's line, and one through a trainer",
      _caught["walks on after being seen"] and any("trainer who walked up" in k or "in their place" in k for k in _caught), str(dict(_caught)))
# The page finds the stop that brings somebody in or takes them away by its name and place among
# the stops of the run it shows (`peopleOn`): one a run doesn't have would never come to pass.
_story_turns = {(m, tuple(x)) for m, rows in _pl["people"].items() for r in rows for x in r[5:7] if x}
_no_turn = {(run, x) for run, rows in _packed.items()
            for have in [{(int(stg), _pool[y[1]], *y[2:5]) for stg, d in rows.items() for L in d["legs"] for y in L["rt"]}]
            for _, x in _story_turns if x not in have}
check("the page has everybody on its maps, and every run has the stops that bring people in or take them away",
      _pl["people"] == {m: r for m, r in _people.items() if m in _pl["mapart"]} and len(_story_turns) > 25 and not _no_turn,
      f"{len(_story_turns)} turns; {len(_no_turn)}: {sorted(_no_turn, key=str)[:4]}")
# A catch line (`cb`) is the plan's catch, word for word, and names nothing the player lacks
# there. Whoever weakens it, or adds a status, is one of three: a member of the section's
# team, in the party at that stop by the page's own party lines (Player.held, as the player
# above follows them) and knowing that move in the solved section; the Fly stand-in, in the
# party by the same lines, with a move a wild one of every level it is caught at knows; or
# the one the line says to fetch from the PC (the guard after this one). A status is only
# named with a move that inflicts it (the move's effect in data/moves.json); and for each
# level band the line gives, the hits named cannot faint the weakest wild one of the band's
# lowest level on top rolls, worked out here from the engine (weaken.py adds the strongest
# possible attacker).
# inhand.py only says who is surely along, from the solved sections, because the money is
# settled before the party lines exist: this is where that rule meets the lines.
import weaken as _WEAKEN
import capture as _CAPTURE
def _wanted_between(run, stg, p, q):
    """Line roots a section wants in the party between the PC on the walk to step p and
    the one on the walk to step q, read here from the solved section and the page's own
    rows (not strip.uses, which chose the seat): whoever its log sends into a trainer on
    steps p..q-1 (a fight the route does not place counts everywhere), whoever leads the
    wild battles of a map those walks cross or carries a field move they use
    (field_moves.used), the Fly carrier or stand-in where one of them is a flight, and
    whoever a catch line there names."""
    sec, steps = secs[run][str(stg)], _steps_of[int(stg)]
    pc = lambda j: _SEC.pc_on_walk(steps[j])[1] if j < len(steps) and _SEC.pc_on_walk(steps[j]) else None
    first, last = (p, pc(p) if pc(p) is not None else -1), (q, pc(q) if pc(q) is not None else float("inf"))
    between = lambda j, c: first <= (j, c) < last
    # the rival's and the Dojo's fights are one stop under several trainer ids (battle_key)
    key = lambda enc: _SEC.R.battle_key(enc.split(":")[-1])
    at = {key(s["enc"]): i for i, s in enumerate(steps) if s.get("enc")}
    want = set()
    for e in sec.get("log", []):
        if key(e["id"]) not in at or p <= at[key(e["id"])] < q:
            want |= {C.line_root(x["bySpecies"]) for x in e["steps"] if x.get("bySpecies")}
    walks = [(j, steps[j]) for j in range(p, min(q + 1, len(steps)))]
    maps = {c[0] for j, s in walks for n, c in enumerate(s["path"]) if between(j, n)}
    want |= {C.line_root(_names[w["lead"]]) for w in sec.get("wildPlan", []) if w["map"] in maps}
    flies = any(s.get("fly") and between(j, -1) for j, s in walks)
    used = {mv for j, s in walks for mv, spots in _FM.used(s).items() if any(between(j, c) for c, *_ in spots)}
    for h in sec.get("hms", []):
        if h.get("species") and (h["move"] in used or (h["move"] == "MOVE_FLY" and flies)):
            want.add(C.line_root(h["species"]))
    bird = (sec.get("standIn") or {}).get("bird")
    if bird and flies: want.add(C.line_root(bird["species"]))
    row = _packed[run][str(stg)]
    stops = _stops_of(int(stg), row)
    for l in row.get("cb", []):
        if p <= stops.index(l[0]) < q:
            want |= {C.line_root(_names[_pool[x]]) for x in (l[8], l[12], l[20][6][0] if l[20][6] else -1) if x != -1}
    return want
_move_of = {v["name"]: k for k, v in E.MOVES.items()}
_cb_bad, _cb_seen, _fetch_bad, _fetch_seen, _wild_bad, _stand_bad, _sleep_bad = [], 0, [], 0, [], [], []
_ko_gaps, _KO_NEAR = [], 0.0005            # a counted chance against the plan's, which is rounded to 0.0001
_kept_seen = _order_seen = _solo_seen = _steps_seen = _waits_seen = _starter_seen = _mend_seen = _risk_seen = 0
_grinds, _replayed = collections.defaultdict(list), 0      # (run, catcher) -> is its grind said, per line that fetches it
# What a wild Pokémon can do, by the moves themselves (src/data/battle_moves.h): end the
# battle or itself (EFFECT_TELEPORT, EFFECT_ROAR, EFFECT_EXPLOSION, EFFECT_MEMENTO,
# EFFECT_PERISH_SONG), heal (EFFECT_RESTORE_HP, EFFECT_SOFTBOILED, EFFECT_REST and the
# weather three, EFFECT_WISH), or keep its foe in (EFFECT_TRAP, EFFECT_MEAN_LOOK; Arena
# Trap, Shadow Tag, Magnet Pull). A wild one knows the last four moves of its level.
_ENDS = {"MOVE_TELEPORT", "MOVE_ROAR", "MOVE_WHIRLWIND", "MOVE_SELF_DESTRUCT", "MOVE_EXPLOSION", "MOVE_MEMENTO", "MOVE_PERISH_SONG"}
_MENDS = {"MOVE_RECOVER", "MOVE_SOFT_BOILED", "MOVE_MILK_DRINK", "MOVE_SLACK_OFF", "MOVE_REST", "MOVE_MORNING_SUN",
          "MOVE_SYNTHESIS", "MOVE_MOONLIGHT", "MOVE_WISH", "MOVE_SWALLOW"}
_HOLDS = {"MOVE_WRAP", "MOVE_BIND", "MOVE_FIRE_SPIN", "MOVE_CLAMP", "MOVE_WHIRLPOOL", "MOVE_SAND_TOMB", "MOVE_MEAN_LOOK",
          "MOVE_SPIDER_WEB", "MOVE_BLOCK"}
assert (_ENDS | _MENDS | _HOLDS) <= set(E.MOVES), sorted((_ENDS | _MENDS | _HOLDS) - set(E.MOVES))
_HOLD_ABILITIES = {"ARENA_TRAP", "SHADOW_TAG", "MAGNET_PULL"}
# a damaging move that can leave a status of its own: a sleep move after it can fail
_LEAVES_STATUS = {k for k, m in E.MOVES.items() if m["power"] > 0 and re.search(r"PARALY|BURN|FREEZE|POISON|TRI_ATTACK|SECRET_POWER|TWINEEDLE|THUNDER$|BLAZE_KICK", m["effect"])}
_NAT = E.NATURE_NAMES.index
def _outlasts(sp, level, moves, wild, level_w):
    """Hits of the wild one's own moves (the last four of its level) a member survives:
    the member at IVs 0, the wild one at IVs 31 with either attack-raising nature, top rolls."""
    me = E.make_mon(sp, level, ivs_flat=0, moves=moves)
    worst = max((max(E.damage_rolls(E.make_mon(wild, level_w, ivs_flat=31, nature=_NAT(nat), moves=[mv]), me, mv))
                 for mv in E.default_moveset(wild, level_w) if E.MOVES[mv]["power"] > 0
                 for nat in ("Adamant", "Modest")), default=0)
    return 99 if worst <= 0 else (me["stats"]["hp"] - 1) // worst
def _top_roll(sp, top, moves, move, wild, level, stage=None):
    """(the hardest one use of `move` can hit the weakest wild one of `level`, its HP),
    the strongest attacker (IVs 31, full effort values, the nature that raises the move's
    attacking stat, the badge boosts of `stage`, both without one) against the weakest specimen (IVs 0, the nature that
    lowers the defense it hits, either ability)."""
    phys = E.move_type_for(E.make_mon(sp, top, moves=moves), move) in E.PHYSICAL_TYPES
    me = E.make_mon(sp, top, ivs_flat=31, evs={"attack": 255, "spAttack": 255}, nature=_NAT("Adamant" if phys else "Modest"), moves=moves)
    worst = hp = 0
    has = {k: stage is None or _O.badges_for(stage)[k] for k in ("atk", "spatk")}
    for ab in [a for a in E.SPECIES[wild]["abilities"] if a and a != "NONE"] or [None]:
        w = E.make_mon(wild, level, ivs_flat=0, nature=_NAT("Lonely" if phys else "Naughty"), moves=[], ability=ab)
        worst, hp = max(worst, max(E.damage_rolls(me, w, move, badges=has))), w["stats"]["hp"]
    return worst, hp
# The foe's HP bar, read here from the decompilation itself (src/battle_interface.c):
# the bar's width, and the two percentages GetHPBarLevel compares the scaled HP with.
def _bar_source():
    src = open(os.path.join(os.environ.get("LGMAX_POKEFIRERED", os.path.expanduser("~/pokefirered")), "src/battle_interface.c")).read()
    px = int(re.search(r"#define B_HEALTHBAR_NUM_PIXELS (\d+)", src).group(1))
    fn = src[src.index("u8 GetHPBarLevel(s16 hp, s16 maxhp)"):]
    cuts = [int(x) for x in re.findall(r"fraction > \(B_HEALTHBAR_NUM_PIXELS \* (\d+) / 100\)", fn[:fn.index("return result")])]
    return px, cuts
_BAR_PX, _BAR_CUTS = _bar_source()
def _bar_colour(hp, maxhp):
    """3 green (or full), 2 yellow, 1 red: GetHPBarLevel on GetScaledHPFraction."""
    if hp == maxhp: return 3
    px = hp * _BAR_PX // maxhp
    if px == 0 and hp > 0: px = 1
    return 3 if px > _BAR_PX * _BAR_CUTS[0] // 100 else 2 if px > _BAR_PX * _BAR_CUTS[1] // 100 else 1
def _step_done(until, hp, maxhp):
    """Is a step over at this HP? 1: the bar is no longer green; 2: it is red; 3: 1 HP."""
    return hp <= 1 if until == 3 else _bar_colour(hp, maxhp) < 3 if until == 1 else _bar_colour(hp, maxhp) < 2 if until == 2 else False
# The type pairs with no effect, read here from the game's own table (gTypeEffectiveness,
# src/battle_main.c) and not from the engine: engine.damage_rolls once handed Night Shade,
# Seismic Toss, Sonic Boom and Dragon Rage their set amount without looking at a type,
# and a check through it would agree with the planner whatever either did.
_NO_EFFECT = {(a, b) for a, b in re.findall(r"TYPE_(\w+), TYPE_(\w+), TYPE_MUL_NO_EFFECT", open(os.path.join(
    os.environ.get("LGMAX_POKEFIRERED", os.path.expanduser("~/pokefirered")), "src/battle_main.c")).read())}
def _step_safe(sp, top, moves, move, wild, level, until, stage=None):
    """Can `move`, used `until`, never faint a wild one of `level`? Its hardest hit on the
    weakest specimen (_top_roll) is under every HP the step is used at: any HP from full
    for one use, any HP whose bar is green until yellow, any whose bar is not red until
    red, read off the bar by trying every HP. False Swipe leaves 1 HP whatever it rolls."""
    if E.MOVES[move]["effect"] == "FALSE_SWIPE": return until == 3
    if until == 3: return False
    worst, hp = _top_roll(sp, top, moves, move, wild, level, stage)
    used_at = [h for h in range(1, hp + 1) if (until == 0 and h == hp) or (until in (1, 2) and not _step_done(until, h, hp))]
    return worst > 0 and all(h - worst >= 1 for h in used_at)
def _speed_of(rng, sp, level, _seen={}):
    """A Speed rolled for one Pokémon: any IV, any of the 25 natures (CreateBoxMon)."""
    iv, nature = rng.randrange(32), rng.randrange(25)
    if (sp, level, iv, nature) not in _seen:
        _seen[sp, level, iv, nature] = E.make_mon(sp, level, ivs_flat=iv, nature=nature, moves=[])["stats"]["speed"]
    return _seen[sp, level, iv, nature]
_POLICIES = {}
def _stuns(mv, me):
    """Does the wild one's move paralyse `me` when it lands: a status move with
    EFFECT_PARALYZE (Thunder Wave, Stun Spore, Glare), unless a type of `me` is immune to
    the move's (BattleScript_EffectParalyze runs `typecalc`) or its ability to paralysis."""
    return E.MOVES[mv]["effect"] == "PARALYZE" and E.MOVES[mv]["power"] == 0 \
        and E.type_mult(E.MOVES[mv]["type"], me["types"]) != 0 and me["ability"] != "LIMBER"
def _play_policy(steps, wild, wlevel, stage, trials=4000, slowed=False, ball=None):
    """A weakening played turn by turn, seeded: `steps` [(species, level, moves, move,
    until, name)] in order. Each trial rolls the wild one's IVs (HP, Defense, Sp. Def:
    CreateBoxMon rolls each 0-31), and each turn the wild
    Pokémon picks a move slot at random. Who acts first goes by Speed, each side's IV and
    nature rolled for the battle (GetWhoStrikesFirst: a quarter of it while paralysed, a
    tie at random); a Protect or Detect goes before either (priority 3) and wastes the use. The
    member uses its move if it still stands, with
    its accuracy and a damage roll against that specimen under the badge boosts
    of `stage`, until the bar says to stop (_step_done), it faints, or the PP is out (two a
    use against Pressure). A step with nothing to do is passed over; a member coming
    in for one that still stands takes the wild Pokémon's action first. A paralysing
    move of the wild one's (_stuns) leaves the member paralysed: one turn in four its
    use is lost (CANCELLER_PARALYSED: Random() % 4 == 0). `slowed`: the wild one is
    paralysed itself, and one turn in four does nothing; the Pokémon that paralysed it
    stands in front as this begins. A turn whose action is a switch: the switch is made
    before any move (SetActionsAndBattlersTurnOrder puts B_ACTION_SWITCH first,
    src/battle_main.c), then the wild one's move goes at whoever came in. Only a fainted one is
    replaced between turns, with no move of the wild one's (HandleFaintedMonActions).
    `ball`: then the last that hit stays in front, and it is thrown until it catches; after
    each that misses the wild one moves (a ball is an action before any move too). ->
    ({(HP, max HP, last member that hit, the hits it took part in standing, it fell, it
     is paralysed): share}, [mean uses per step], mean turns, the chance somebody fell, with
    `ball` before the catch)."""
    key = (tuple((sp, lvl, tuple(mvs), mv, until, name) for sp, lvl, mvs, mv, until, name in steps), wild, wlevel, stage, slowed, ball, trials)
    if key in _POLICIES: return _POLICIES[key]
    rng = _random.Random(1980)
    has = _O.badges_for(stage)
    known = E.default_moveset(wild, wlevel)
    ability = next((a for a in E.SPECIES[wild]["abilities"] if a and a != "NONE"), None)
    typical = E.make_mon(wild, wlevel, moves=[], ability=ability)
    foe = E.make_mon(wild, wlevel, moves=known, ability=ability)
    cost = 2 if "PRESSURE" in E.SPECIES[wild]["abilities"] else 1
    made = []
    for sp, lvl, mvs, mv, until, name in steps:
        me = E.make_mon(sp, lvl, moves=list(mvs))
        made.append((name, until, me, [E.damage_rolls(me, E.make_mon(wild, wlevel, ivs_flat=iv, moves=[], ability=ability), mv,
                                                      badges={"atk": has["atk"], "spatk": has["spatk"]}) for iv in range(32)],
                     E.move_type_for(me, mv) in E.PHYSICAL_TYPES,
                     (E.MOVES[mv]["accuracy"] or 100) / 100, E.MOVES[mv]["pp"],
                     {m: (E.move_profile(foe, me, m) if E.MOVES[m]["power"] > 0 else None) for m in known}))
    ends, uses, turns, fell_any = collections.Counter(), [0.0] * len(steps), 0.0, 0.0
    hps = {}
    for _ in range(trials):
        top = E.make_mon(wild, wlevel, ivs_flat=rng.randrange(32), moves=[])["stats"]["hp"]
        hp, prev, stood, fell, ever, mine, numb = top, None, 0, False, False, {}, set()
        front = "the one that paralysed it" if slowed else None      # who stands in front
        def_iv, spdef_iv = rng.randrange(32), rng.randrange(32)
        wild_speed = _speed_of(rng, wild, wlevel)
        for n, (name, until, me, by_iv, physical, acc, pp, prof) in enumerate(made):
            if _step_done(until, hp, top) or (prev == name and fell): continue
            rolls = by_iv[def_iv if physical else spdef_iv]
            def struck(mv=None):
                if slowed and rng.random() < 0.25: return True
                mv = mv or rng.choice(known)
                p = prof[mv]
                if E.MOVES[mv]["effect"] == "PROTECT": return None
                if _stuns(mv, me) and rng.random() < (E.MOVES[mv]["accuracy"] or 100) / 100: numb.add(name)
                if p and rng.random() < p["accuracy"] / 100:
                    mine[name] -= rng.choices(list(p["dist"]), list(p["dist"].values()))[0]
                return True
            if prev != name:
                mine.setdefault(name, me["stats"]["hp"])
                switched, front = front is not None, name
                stood, fell = 0, False
                if switched:                          # the turn goes on the switch, and the wild one moves
                    turns += 1 / trials
                    if struck(): stood += 1
                    if mine[name] <= 0: prev, front, fell, ever = name, None, True, True; continue
            prev, used = name, 0
            my_speed = _speed_of(rng, me["species"], me["level"])
            while not _step_done(until, hp, top) and pp >= cost and used < 60:
                turns += 1 / trials
                ours, theirs = my_speed // (4 if name in numb else 1), wild_speed // (4 if slowed else 1)
                ahead = ours > theirs or (ours == theirs and rng.random() < 0.5)
                picks = rng.choice(known)
                if E.MOVES[picks]["effect"] == "PROTECT": ahead = False
                acted = True if ahead else struck(picks)
                if mine[name] <= 0: front, fell, ever = None, True, True; break
                pp -= cost
                if acted is not None:
                    used += 1; uses[n] += 1 / trials
                    if not (name in numb and rng.random() < 0.25) and rng.random() < acc: hp = max(1, hp - rng.choice(rolls))
                if ahead: acted = struck(picks)
                stood += acted is not None
                if mine[name] <= 0: front, fell, ever = None, True, True; break
                if until == 0 and used: break
        ends[hp, top, prev, stood, fell, prev in numb] += 1 / trials
        if ball and front and not ever:
            at = [hp, top, "paralysis"] if slowed else [hp, top]
            chance, prof = _CAPTURE.chance_at(E.SPECIES[wild]["catchRate"], ball, *at), next(m[-1] for m in made if m[0] == front)
            while not ever and rng.random() >= chance:
                if slowed and rng.random() < 0.25: continue
                p = prof[rng.choice(known)]
                if p and rng.random() < p["accuracy"] / 100: mine[front] -= rng.choices(list(p["dist"]), list(p["dist"].values()))[0]
                ever = mine[front] <= 0
        fell_any += ever / trials
    _POLICIES[key] = (dict(ends), uses, turns, fell_any)
    return _POLICIES[key]
import random as _random
_REPLAYS = {}
def _replay(sp, level, moves, smove, wild, wlevel, faced, odds, trials=3000, stood=False, numb=False):
    """(expected throws, turns that are no throw, chance the user faints) of a status
    user's part of a catch, by playing the battle turn by turn instead of solving it
    (weaken._chain does that). The game's rules, read from the decompilation and written
    again here: the wild Pokémon picks a move slot at random (OpponentHandleChooseMove);
    Protect and Detect make the status move fail; a sleep's counter is (Random() & 3) + 2,
    one is counted off each time the sleeper would move, and it moves on the turn it
    reaches zero (CANCELLER_ASLEEP); Yawn's sleep starts at the end of the next turn
    (STATUS3_YAWN_TURN(2)); paralysis lasts. The user comes in having faced `faced` wild
    actions, uses its move whenever the wild Pokémon is awake, and balls are thrown while
    it sleeps or is drowsy; once the user has fainted they are thrown awake. `odds`:
    [(a throw's chance awake, with the status, share)]. A throw is not rolled: the
    chance the battle is still on is carried as a weight, so only the sleep, the hits
    and the move choice are random. `stood`: the `faced` actions are ones that were no
    Protect and that the user is known to have stood (it made a hit after each), so they
    are drawn again until it does. A paralysing move of the wild one's (_stuns) leaves
    the user paralysed: its move comes off three times in four, and it moves second
    (its Speed is quartered, GetWhoStrikesFirst). `numb`: it is paralysed already (while
    it hit); the actions it stood are then any that are no Protect, else ones that did
    not paralyse it."""
    key = (sp, level, tuple(moves), smove, wild, wlevel, faced, tuple(odds), stood, numb, trials)
    if key in _REPLAYS: return _REPLAYS[key]
    rng = _random.Random(198)
    me = E.make_mon(sp, level, moves=list(moves))
    known = E.default_moveset(wild, wlevel)
    blows = [m for m in known if E.MOVES[m]["effect"] != "PROTECT"]
    foe = E.make_mon(wild, wlevel, moves=known, ability=next((a for a in E.SPECIES[wild]["abilities"] if a and a != "NONE"), None))
    prof = {mv: (E.move_profile(foe, me, mv) if E.MOVES[mv]["power"] > 0 else None) for mv in known}
    first = E.make_mon(sp, level, ivs_flat=0, moves=list(moves))["stats"]["speed"] \
        > E.make_mon(wild, wlevel, ivs_flat=31, nature=_NAT("Timid"), moves=[])["stats"]["speed"]
    eff, acc = E.MOVES[smove]["effect"], (E.MOVES[smove]["accuracy"] or 100) / 100
    out = [0.0, 0.0, 0.0]
    for pa, px, share in odds:
        for _ in range(trials):
            hp, w, sleep, yawn, held, par = me["stats"]["hp"], 1.0, 0, 0, False, numb
            def strike(mv):
                nonlocal par
                if _stuns(mv, me) and rng.random() < (E.MOVES[mv]["accuracy"] or 100) / 100: par = True
                p = prof[mv]
                if not p or rng.random() >= p["accuracy"] / 100: return 0
                return rng.choices(list(p["dist"]), list(p["dist"].values()))[0]
            for _again in range(300 if stood else 1):
                hp, par = me["stats"]["hp"], numb
                for _f in range(faced):
                    mv = rng.choice(blows if stood else known)
                    if E.MOVES[mv]["effect"] != "PROTECT": hp -= strike(mv)
                if hp > 0 and (not stood or par == numb): break
            if hp <= 0: out[2] += share / trials
            for _turn in range(5000):
                if w < 1e-5: break
                if held: out[0] += share / trials * w / px; break
                if hp <= 0 and not sleep and not yawn: out[0] += share / trials * w / pa; break
                mv, slept_now = rng.choice(known), False
                guard = E.MOVES[mv]["effect"] == "PROTECT"
                if sleep or yawn:
                    # a ball: before anything the wild Pokémon does this turn
                    out[0] += share / trials * w
                    w *= 1 - (px if sleep else pa)
                    if sleep:
                        sleep -= 1
                        if sleep: mv = None            # still asleep: no move
                    if mv and not guard and hp > 0:
                        hp -= strike(mv)
                        if hp <= 0: out[2] += share / trials * w
                else:
                    out[1] += share / trials * w
                    def use():
                        nonlocal sleep, yawn, held, slept_now
                        if guard or (par and rng.random() < 0.25) or rng.random() >= acc: return
                        if eff == "PARALYZE": held = True
                        elif eff == "SLEEP": sleep, slept_now = rng.randint(2, 5), True
                        else: yawn = 2
                    def foe_moves():
                        nonlocal hp, sleep
                        if sleep:
                            sleep -= 1          # put to sleep before it moved: one counted off
                            return
                        if not guard:
                            hp -= strike(mv)
                            if hp <= 0: out[2] += share / trials * w
                    if first and not par:
                        use()
                        if not held: foe_moves()      # its job is done once paralysis is on
                    else:
                        foe_moves()
                        if hp > 0: use()
                if yawn:
                    yawn -= 1
                    if not yawn: sleep = rng.randint(2, 5)
    _REPLAYS[key] = tuple(out)
    return _REPLAYS[key]
def _knows(run, stg, member, level, step):
    """Move consts a section's member is sure to know at `level`, at a route step: what it
    starts with or learns by then, what its line was shown with the section before, and
    the section's TMs and HMs once it has met a trainer there: its tile shows them for
    the first fight. A TM the section picks up (moveJoins: the trainers met before it)
    is taught by the first fight after that, and one that joins in the section by its own."""
    root, sec = C.line_root(member["species"]), secs[run][str(stg)]
    joined = _BALLS._handed(_routej).get(root, (-1, 0))
    since = joined[1] if joined[0] == int(stg) else 0
    met = [j for j, s in enumerate(_steps_of[int(stg)][:step]) if s["kind"] == "trainer"]
    taught = {m["name"] for m in member["moves"] if (m.get("src") or "")[:2] in ("TM", "HM")
              and any(j >= since for j in met) and len(met) > (sec.get("moveJoins") or {}).get(m["name"], 0)}
    before = [int(x) for x, sec in secs[run].items() if sec and int(x) < int(stg)]
    prev = {m["name"] for t in (secs[run][str(max(before))]["team"] if before else [])
            if C.line_root(t["species"]) == C.line_root(member["species"]) for m in t["moves"]}
    return [_move_of[m["name"]] for m in member["moves"]
            if m["name"] in prev or m["name"] in taught or m.get("src") == "start"
            or ((lv := re.match(r"Lv (\d+)", m.get("src") or "")) and int(lv[1]) <= level)]
_TRIALS = 4000
# How near the played-out throws must be to the line's. The replay is a seeded Monte
# Carlo: over _TRIALS battles its throws come out within about 1% of the true mean (the
# spread of a sleep's length and of the hits' rolls, measured on the toys below against
# 20,000-trial runs), so 3% is three such errors; the floor is the 0.05 a line's throws
# are rounded to on the page (one decimal).
_NEAR, _FLOOR = 0.03, 0.05
_gaps, _levels_seen = [], 0
def _played_out(hit_by, stat, solo, wild, wlevel, stage, ball, trials, walled=True):
    """(throws, turns that are no throw, the chance the status user faints, the chance a
    member that hits does, [uses per step]) of one catch line against a wild one of one
    level, played out: `hit_by` as _play_policy takes it, `stat` (species, level, moves,
    move, status, it makes the hits itself, the hits come first) or None.
    `walled`: the line names somebody else to stand in front while the balls are thrown; else
    the last that hit does, and the chance that it faints runs to the catch (its own
    battles: a second replay, for that figure alone).
    A paralysis put on before the hits (`stat` leads) is played first: where it lands
    the hits and the throws are made on a wild one that is paralysed (it loses a turn
    in four), and where its user faints first, on one that is not."""
    rate = E.SPECIES[wild]["catchRate"]
    def odds_of(hp, top_hp, status=None):
        # nobody hits: the wild one's own HP IV decides nothing at full HP
        if hp is None: top_hp = hp = E.make_mon(wild, wlevel, moves=[])["stats"]["hp"]
        return _CAPTURE.chance_at(rate, ball, hp, top_hp, status) if status else _CAPTURE.chance_at(rate, ball, hp, top_hp)
    if stat and hit_by and not solo and not stat[6]:
        _t, u, f = _replay(*stat[:4], wild, wlevel, 0, [(1.0, 1.0, 1.0)], trials=max(750, trials * 3 // 4))
        slow, plain = (_play_policy(hit_by, wild, wlevel, stage, trials, slowed=x) for x in (True, False))
        down = [res[3] if walled else _play_policy(hit_by, wild, wlevel, stage, trials, x, ball)[3] for x, res in ((True, slow), (False, plain))]
        th = (1 - f) * sum(sh / odds_of(hp, top, stat[4]) for (hp, top, *_), sh in slow[0].items()) \
            + f * sum(sh / odds_of(hp, top) for (hp, top, *_), sh in plain[0].items())
        return (th, u + (1 - f) * slow[2] + f * plain[2], f, (1 - f) * down[0] + f * down[1],
                [(1 - f) * a + f * b for a, b in zip(slow[1], plain[1])])
    ends, uses, tu, fell = _play_policy(hit_by, wild, wlevel, stage, trials) if hit_by \
        else ({(None, None, None, 0, False, False): 1.0}, [], 0.0, 0.0)
    if hit_by and not stat and not walled: fell = _play_policy(hit_by, wild, wlevel, stage, trials, ball=ball)[3]
    th = fa = 0.0
    groups = collections.defaultdict(collections.Counter)      # (how the status user starts) -> odds
    for (hp, top_hp, prev, stood, down, numb), share in ends.items():
        pa = odds_of(hp, top_hp)
        if not stat: th += share / pa
        elif solo and down: th += share / pa; fa += share
        else:
            px = odds_of(hp, top_hp, stat[4])
            faced = stood if solo else 0 if not stat[6] or prev is None or down else 1
            groups[faced, bool(solo and numb)][pa, px] += share
    for (faced, numb), odds in groups.items():
        t, u, fx = _replay(*stat[:4], wild, wlevel, faced, sorted((pa, px, sh) for (pa, px), sh in odds.items()),
                           trials=max(750, trials * 3 // 4), stood=solo, numb=numb)
        th += t; tu += u; fa += fx
    # the status user comes in by a switch, a turn, where the last that hit still stands
    if stat and hit_by and not solo: tu += sum(share for (*_x, down, _numb), share in ends.items() if not down)
    return th, tu, fa, (0.0 if solo or not hit_by else fell), uses
def _throws_spread(hit_by, stat, solo, wild, wlevel, stage, trials):
    """[(share of the battles, {ball: a throw's chance})]: how a catch stands once its hits
    and its paralysis are over, from the battles played out. One battle's throws all have
    the one chance; the shares are what an average hides. (A sleep comes and goes: there it
    is one in the throws that way of standing takes.) `stat` as _played_out has it."""
    rate, out = E.SPECIES[wild]["catchRate"], collections.Counter()
    def put(share, hp, top, status):
        if hp is None: top = hp = E.make_mon(wild, wlevel, moves=[])["stats"]["hp"]
        out[tuple(_CAPTURE.chance_at(rate, b, hp, top, *([status] if status else [])) for b in ("Poke", "Ultra"))] += share
    if stat and hit_by and not solo and not stat[6]:
        _t, _u, f = _replay(*stat[:4], wild, wlevel, 0, [(1.0, 1.0, 1.0)], trials=max(750, trials * 3 // 4))
        for part, slow in ((1 - f, True), (f, False)):
            for (hp, top, *_), share in _play_policy(hit_by, wild, wlevel, stage, trials, slowed=slow)[0].items():
                put(part * share, hp, top, stat[4] if slow else None)
    else:
        ends = _play_policy(hit_by, wild, wlevel, stage, trials)[0] if hit_by else {(None, None, None, 0, False, False): 1.0}
        faints = {}
        for (hp, top, prev, stood, down, numb), share in ends.items():
            if not stat or solo and down: put(share, hp, top, None); continue
            how = (stood if solo else 0 if not stat[6] or prev is None or down else 1, bool(solo and numb))
            if stat[4] == "sleep":
                if hp is None: top = hp = E.make_mon(wild, wlevel, moves=[])["stats"]["hp"]
                odds = [(_CAPTURE.chance_at(rate, b, hp, top), _CAPTURE.chance_at(rate, b, hp, top, "sleep"), 1.0) for b in ("Poke", "Ultra")]
                out[tuple(1 / _replay(*stat[:4], wild, wlevel, how[0], [o], trials=max(750, trials * 3 // 4), stood=solo, numb=how[1])[0] for o in odds)] += share
                continue
            if how not in faints:
                faints[how] = _replay(*stat[:4], wild, wlevel, how[0], [(1.0, 1.0, 1.0)], trials=max(750, trials * 3 // 4), stood=solo, numb=how[1])[2]
            put(share * (1 - faints[how]), hp, top, stat[4]); put(share * faints[how], hp, top, None)
    return [(share, dict(zip(("Poke", "Ultra"), ps))) for ps, share in out.items()]
def _all_miss(spread, **thrown):
    """The chance none of the balls `thrown` (Poke=, Ultra=) catches it, over a _throws_spread."""
    return sum(share * math.prod((1 - p[b]) ** n for b, n in thrown.items()) for share, p in spread)
def _ball_by_ball(spread, ultras, pokes):
    """(Ultra Balls, Poké Balls) thrown on average by somebody who throws all the first and
    then all the second until it is caught, over a _throws_spread."""
    on, gone = [[share, p] for share, p in spread], {"Ultra": 0.0, "Poke": 0.0}
    for ball in ["Ultra"] * ultras + ["Poke"] * pokes:
        gone[ball] += sum(share for share, _ in on)
        for way in on: way[0] *= 1 - way[1][ball]
    return gone["Ultra"], gone["Poke"]
# How far the chance of running out may be from the one a reserve is bought for: the
# replay's own error over _TRIALS battles (the lead's chance of fainting, over 3,000, is
# known to 0.009, and moves this by about a third of that; the hits by less).
_MISS_NEAR = 0.01
_miss_bad, _reserve_seen, _mix_seen = [], 0, 0
def _evolved_on(name, de, order, stg):
    """Has the page evolved the form `name` on by section `stg`, or does it in that
    section (before the catch or after it: not sure)? `de`: {section: [(from, to, how)]},
    the page's Pokédex rows."""
    return any(fr == name for x in order if x <= stg for fr, *_ in de.get(x, []))
def _pc_moves(src, name, levels, de, order, stg):
    """(moves, level) of the one caught as `src` at `levels`, in the PC as `name` when
    section `stg` starts: what a wild one of every level it is caught at knows, then each
    move its own form's list teaches on the way up the page's rows of the sections
    before (a pre-evolution's first, then the evolved form's for the level it evolved
    at). Never an evolved form's wild set."""
    cur, at_lv = src, levels[-1]
    own = [m for m in E.default_moveset(_names[src], levels[0])
           if all(m in E.default_moveset(_names[src], l) for l in levels)]
    fwd = {fr: (to, how) for x in order if x < stg for fr, to, how in de.get(x, [])}
    while cur != name and cur in fwd:
        to = re.search(r"level it to (\d+)", fwd[cur][1] or "")
        if to and int(to[1]) > at_lv:
            own += [mv for l, mv in E.LEVELUP.get(_names[cur], []) if at_lv < l <= int(to[1])]
            at_lv = int(to[1])
        cur = fwd[cur][0]
        if to: own += [mv for l, mv in E.LEVELUP.get(_names[cur], []) if l == at_lv]
    return own, at_lv
def _says_keep(move, notes):
    """Does one of the evolution rows' notes tell the player to keep `move`?"""
    return any(f"Keep {move} " in (x or "") for x in notes)
# every catch stop that lists a name, in route order: what a run owns "as caught"
_caught_at = collections.defaultdict(list)
for (_stg, _i), _x in sorted(_stops.items()):
    if _x["kind"] == "catch" or _BALLS._catches(_x):
        for _n in _x.get("species", []): _caught_at[re.sub(r" \(\d+%\)$", "", _n)].append((_stg, _i))
def _meet_again(step, wild):
    """The turns it takes to meet another of a stop's catch: its odds in the encounter
    table, each battle found at the terrain's rate or with the stop's rod, and the ones
    of something else run from in a turn (the grind's times: training.py)."""
    import training as T
    way = re.search(r"\(([^()]*)\)$", step["what"])[1]
    odds = rate = 0
    for enc in E.WILD["encounters"]:
        if enc["version"] == E.EXCLUDE_VERSION or _BALLS._folder(enc["map"]) != step["map"]: continue
        for kind, tbl in enc["tables"].items():
            rod = kind == "fishing_mons" and E.WILD["fishingGroups"].get(way.replace(" ", "_"))
            if not (rod or kind == {"grass/cave": "land_mons", "surfing": "water_mons"}.get(way)): continue
            here = sum(s["rate"] for s in tbl["slots"] if s["species"] == wild and (not rod or s["slot"] in rod))
            if here: odds, rate = odds + here, tbl["encounterRate"]
    find = T._fish_seconds(way) if "rod" in way else T._steps_per_encounter(rate) * T.SEC_PER_STEP
    return 100 / odds * (find + 15) / 5
_RISKED = {}
_RISK_TRIALS = 20000
def _play_risked(step, wild, stage, ball, levels, again, trials=_RISK_TRIALS):
    """(throws, turns that are no throw, the chance the hitter falls, the chance the hit
    knocks it out, the HP fraction thrown at) of one use of a move and then balls, each
    battle played: levels, IVs, the hitter's Speed roll, damage, a critical hit at 1 in
    16 (1 in 8 for the high-critical moves, Cmd_critcalc), and one more wild one looked
    for after a knock-out (`again` turns)."""
    key = (step[0], step[1], tuple(step[2]), step[3], wild, stage, ball, tuple(levels), again, trials)
    if key in _RISKED: return _RISKED[key]
    rng, has = _random.Random(198), {k: _O.badges_for(stage)[k] for k in ("atk", "spatk")}
    sp, lvl, moves, mv = step
    me, rate, acc = E.make_mon(sp, lvl, moves=list(moves)), E.SPECIES[wild]["catchRate"], (E.MOVES[mv]["accuracy"] or 100) / 100
    ability = next((a for a in E.SPECIES[wild]["abilities"] if a and a != "NONE"), None)
    crit = 0 if ability in ("BATTLE_ARMOR", "SHELL_ARMOR") or E.MOVES[mv]["effect"] in _SET_AMOUNT else 1 / 8 if (
        mv in E.HIGH_CRIT_MOVES or E.MOVES[mv]["effect"] in E.HIGH_CRIT_EFFECTS) else 1 / 16
    def rolled(l, iv, c, _seen={}):
        k = (key[:6], l, iv, c)
        if k not in _seen:
            _seen[k] = E.damage_rolls(me, E.make_mon(wild, l, ivs_flat=iv, moves=[], ability=ability), mv, crit=c, badges=has)
        return _seen[k]
    known = {l: E.default_moveset(wild, l) for l, _ in levels}
    acts = {l: [(m, E.move_profile(E.make_mon(wild, l, moves=known[l], ability=ability), me, m) if E.MOVES[m]["power"] > 0 else None)
                for m in known[l]] for l, _ in levels}
    throws = turns = fell = kos = fights = hps = 0
    for _ in range(trials):
        down = False
        while True:
            fights += 1
            l = rng.choices([l for l, _ in levels], [s for _, s in levels])[0]
            top = E.make_mon(wild, l, ivs_flat=rng.randrange(32), moves=[])["stats"]["hp"]
            hp, iv, mine, numb = top, rng.randrange(32), me["stats"]["hp"], False
            ours, theirs = _speed_of(rng, sp, lvl), _speed_of(rng, wild, l)
            quick = ours > theirs or ours == theirs and rng.random() < 0.5
            def strikes(pick):
                nonlocal mine, numb
                m, prof = pick
                if E.MOVES[m]["effect"] == "PROTECT": return False
                if prof:
                    if rng.random() < prof["accuracy"] / 100: mine -= rng.choices(list(prof["dist"]), list(prof["dist"].values()))[0]
                elif rng.random() < (E.MOVES[m]["accuracy"] or 100) / 100 and _stuns(m, me): numb = True
                return True
            used = False
            while not used and mine > 0:
                turns += 1
                pick = rng.choice(acts[l])
                used = E.MOVES[pick[0]]["effect"] != "PROTECT" if quick else strikes(pick)
            if mine > 0 and not (numb and rng.random() < 0.25) and rng.random() < acc: hp -= rng.choice(rolled(l, iv, rng.random() < crit))
            if hp > 0 and quick: strikes(pick)
            if hp > 0:
                # it stays in front: a move of the wild one's after every ball that misses
                chance = _CAPTURE.chance_at(rate, ball, hp, top)
                while mine > 0 and rng.random() >= chance: strikes(rng.choice(acts[l]))
            down = down or mine <= 0
            if hp > 0: break
            kos += 1; turns += again
        fell += down; hps += hp / top
        throws += 1 / _CAPTURE.chance_at(rate, ball, hp, top)
    _RISKED[key] = (throws / trials, turns / trials, fell / trials, kos / fights, hps / trials)
    return _RISKED[key]
def _ko_chance(step, wild, stage, levels):
    """The chance one use of a move knocks a wild one out, counted out over everything that
    is rolled: the level, its HP and defense IVs, both Speeds (_speed_of's rolls), a move of
    its own where it goes first (the hitter falls, or is paralysed and loses the turn), the
    move's accuracy, a critical hit and the damage roll. _play_risked's battle, not sampled:
    0.4 points on a knock-out chance is what a critical hit rolled against a middling
    Defense IV alone was out by, and is within the noise of 20,000 battles."""
    sp, lvl, moves, mv = step
    has = {k: _O.badges_for(stage)[k] for k in ("atk", "spatk")}
    me, acc = E.make_mon(sp, lvl, moves=list(moves)), (E.MOVES[mv]["accuracy"] or 100) / 100
    ability = next((a for a in E.SPECIES[wild]["abilities"] if a and a != "NONE"), None)
    crit = 0 if ability in ("BATTLE_ARMOR", "SHELL_ARMOR") or E.MOVES[mv]["effect"] in _SET_AMOUNT else 1 / 8 if (
        mv in E.HIGH_CRIT_MOVES or E.MOVES[mv]["effect"] in E.HIGH_CRIT_EFFECTS) else 1 / 16
    speeds = lambda who, l: collections.Counter(E.make_mon(who, l, ivs_flat=iv, nature=n, moves=[])["stats"]["speed"]
                                                for iv in range(32) for n in range(25))
    ours, total = speeds(sp, lvl), 0.0
    for l, share in levels:
        theirs = speeds(wild, l)
        first = sum(a * b * (1 if x > y else 0.5 if x == y else 0) for x, a in ours.items() for y, b in theirs.items()) / 800 ** 2
        # its move before ours, a Protect aside (that turn is played again)
        able = []
        for m in E.default_moveset(wild, l):
            if E.MOVES[m]["effect"] == "PROTECT": continue
            hits = (E.MOVES[m]["accuracy"] or 100) / 100
            if E.MOVES[m]["power"] > 0:
                p = E.move_profile(E.make_mon(wild, l, moves=E.default_moveset(wild, l), ability=ability), me, m)
                able.append(1 - p["accuracy"] / 100 * sum(q for d, q in p["dist"].items() if d >= me["stats"]["hp"]) if p else 1.0)
            else: able.append(1 - 0.25 * hits if _stuns(m, me) else 1.0)
        tops = [E.make_mon(wild, l, ivs_flat=iv, moves=[])["stats"]["hp"] for iv in range(32)]
        out = 0.0
        for iv in range(32):
            foe = E.make_mon(wild, l, ivs_flat=iv, moves=[], ability=ability)
            for c, p in ((True, crit), (False, 1 - crit)):
                if not p: continue
                rolls = E.damage_rolls(me, foe, mv, crit=c, badges=has)
                out += p * sum(r >= t for r in rolls for t in tops) / (len(rolls) * 32 * 32)
        total += share * out * acc * (first + (1 - first) * sum(able) / len(able))
    return total
_SET_AMOUNT = {"DRAGON_RAGE", "SONICBOOM", "LEVEL_DAMAGE", "PSYWAVE", "SUPER_FANG", "FALSE_SWIPE"}
_MENDED = {}
def _play_mending(steps, wild, wlevel, stage, ball, trials):
    """(throws, turns that are no throw, the chance a hitter fell) of a catch of a wild one
    that heals itself, each battle played to its catch, balls rolled and all (weaken._mending
    carries a weight instead). The rules, read again: Rest (Cmd_trysetrest) fills its HP,
    fails at full HP, and has it lose two turns and move on the third
    (STATUS1_SLEEP_TURN(3)), unless the Chesto Berry it holds wakes it at once; asleep only
    Snore works and awake Snore fails; Recover and its like fill half. Yawn (asleep at the
    end of the next turn), a sleep or a paralysis cost the member turns. The member hits
    while the bar is above the step's colour, else a ball is thrown."""
    key = (tuple((s[0], s[1], tuple(s[2]), *s[3:]) for s in steps), wild, wlevel, stage, ball, trials)
    if key in _MENDED: return _MENDED[key]
    rng, has = _random.Random(202), _O.badges_for(stage)
    known, rate = E.default_moveset(wild, wlevel), E.SPECIES[wild]["catchRate"]
    ability = next((a for a in E.SPECIES[wild]["abilities"] if a and a != "NONE"), None)
    foe = E.make_mon(wild, wlevel, moves=known, ability=ability)
    info = open(f"{_PF}/src/data/pokemon/species_info.h").read().split(f"[{wild}] =", 1)[1].split("[SPECIES_", 1)[0]
    items = re.findall(r"\.item(?:Common|Rare) = (\w+)", info)
    team = []
    for sp, lvl, mvs, mv, until, _name in steps:
        me = E.make_mon(sp, lvl, moves=list(mvs))
        team.append((me, mv, until, [E.damage_rolls(me, E.make_mon(wild, wlevel, ivs_flat=iv, moves=[], ability=ability), mv,
                                                     badges={"atk": has["atk"], "spatk": has["spatk"]}) for iv in range(32)],
                     {m: E.move_profile(foe, me, m) if E.MOVES[m]["power"] > 0 else None for m in known}))
    balls = turns = fell = 0
    for _ in range(trials):
        top = E.make_mon(wild, wlevel, ivs_flat=rng.randrange(32), moves=[])["stats"]["hp"]
        hp, rest, iv, speed = top, 0, rng.randrange(32), _speed_of(rng, wild, wlevel)
        pick = rng.random()
        item = items[0] if items and items[0] == items[-1] else (None if pick < .45 else items[0] if pick < .95 else items[-1]) if items else None
        queue, lost = list(team), False
        me = None
        for _turn in range(3000):
            if me is None and queue:
                me, mv, until, by_iv, prof = queue.pop(0)
                mine, state, count = me["stats"]["hp"], None, 0        # state: None, "yawn", "sleep", "par"
                uses_left, quick = E.MOVES[mv]["pp"], _speed_of(rng, me["species"], me["level"])
            def theirs():
                nonlocal hp, rest, item, mine, state, count
                if rest: rest -= 1
                m = rng.choice(known); eff = E.MOVES[m]["effect"]
                if rest and eff != "SNORE" or not rest and eff == "SNORE": return
                if eff == "REST":
                    if hp < top:
                        hp, rest = top, 3
                        if item == "ITEM_CHESTO_BERRY": rest, item = 0, None
                elif eff in ("RESTORE_HP", "SOFTBOILED", "MORNING_SUN", "SYNTHESIS", "MOONLIGHT", "WISH"): hp = min(top, hp + top // 2)
                elif me is not None:
                    hits = rng.random() < (prof[m]["accuracy"] if prof[m] else E.MOVES[m]["accuracy"] or 100) / 100
                    if not hits: return
                    if prof[m]: mine -= rng.choices(list(prof[m]["dist"]), list(prof[m]["dist"].values()))[0]
                    elif state is None and eff == "YAWN" and me["ability"] not in ("INSOMNIA", "VITAL_SPIRIT"): state, count = "yawn", 2
                    elif state in (None, "yawn") and eff == "SLEEP" and me["ability"] not in ("INSOMNIA", "VITAL_SPIRIT"): state, count = "sleep", rng.randint(2, 5)
                    elif state in (None, "yawn") and _stuns(m, me): state = "par"
            def ours():
                nonlocal hp, state, count, uses_left
                # asleep or fully paralysed it makes no move: `attackcanceler` ends the
                # script before its `ppreduce` (BattleScript_HitFromAtkCanceler)
                if state == "sleep":
                    count -= 1
                    if count: return
                    state = None
                if state == "par" and rng.random() < 0.25: return
                uses_left -= 1
                if rng.random() < (E.MOVES[mv]["accuracy"] or 100) / 100: hp = max(1, hp - rng.choice(by_iv[iv]))
            if me is not None and uses_left > 0 and not _step_done(until, hp, top):
                turns += 1
                if (quick > speed or quick == speed and rng.random() < 0.5) and state != "par": ours(); theirs()
                else:
                    theirs()
                    if mine > 0: ours()
            else:
                balls += 1
                p = _CAPTURE.chance_at(rate, ball, hp, top, "sleep") if rest else _CAPTURE.chance_at(rate, ball, hp, top)
                if rng.random() < p: break
                theirs()
            if me is not None and state == "yawn":
                count -= 1
                if not count: state, count = "sleep", rng.randint(2, 5)
            if me is not None and mine <= 0: me, lost = None, True
        fell += lost
    _MENDED[key] = (balls / trials, turns / trials, fell / trials)
    return _MENDED[key]
# A section's fights are solved with a party as its last heal left it. A catch likely to
# cost it a member (a faint chance of a quarter, or 20 throws with one in front) says to
# heal before the next trainer, at the Center the walk passes or the last town's.
_heal_said = collections.Counter()
def _needs_heal(c, sec, stg):
    """[who, the next trainer, the town to heal in] the line of catch `c` must name, or 0."""
    names, then = {t["name"] for t in sec["team"]}, c["then"] or {}
    who = next((n for n, p in ((c["by"], c["byFaint"]), (then.get("by"), c["byFaint"]), (c["statusBy"], c["faint"]))
                if n in names and p >= 0.25), None)
    # (-1: it cannot be hurt there, so the balls cost it nothing)
    if not who and c["wall"] in names and c["throws"] >= 20 and c["wallStands"] != -1: who = c["wall"]
    steps = _steps_of[stg]
    after = [j for j in range(c["step"] + 1, len(steps)) if steps[j]["kind"] == "trainer"]
    if not who or not after: return 0
    town = [_SEC.pc_on_walk(steps[j]) for j in range(c["step"] + 1, after[0] + 1)]
    town = next((t[0] for t in town if t), None)
    _heal_said[town is not None] += 1
    if town: return [who, steps[after[0]]["what"], town]
    # the last place with a PC the route was in, a route's own Center aside
    for st, j in sorted((k for k in _stops if k <= (stg, c["step"])), reverse=True):
        for p in reversed(_stops[st, j]["path"]):
            pc = not p[0].startswith("Route") and _SEC.pc_on_walk({**_stops[st, j], "fly": None, "path": [p]})
            if pc: return [who, steps[after[0]]["what"], pc[0]]
    return 0
def _replays_shared_out(runs):
    """`runs`, once the battles the loop over them will ask for have been played side by
    side. Every replay is seeded and kept by all it depends on (the four memos), so where it
    is played changes nothing. Forked helpers go through the loop first, each over its share
    of the runs, for their memos alone: what they find is thrown away with them. Then the
    loop runs here over every run, and makes every comparison itself; a battle a helper did
    not bring back (it died, say) is played here."""
    import pickle, tempfile
    memos = (_POLICIES, _REPLAYS, _RISKED, _MENDED)
    runs, was = list(runs), [set(m) for m in memos]
    helpers = min(int(os.environ.get("LGMAX_WORKERS", os.cpu_count() or 1)) or 1, len(runs))
    if helpers > 1:
        sys.stdout.flush(); sys.stderr.flush()        # or a helper would print it again
        with tempfile.TemporaryDirectory() as d:
            pids = []
            for n in range(helpers):
                pid = os.fork()
                if pid: pids.append(pid); continue
                try:
                    yield from runs[n::helpers]
                    with open(f"{d}/{n}", "wb") as f:
                        pickle.dump([{k: v for k, v in m.items() if k not in w} for m, w in zip(memos, was)], f)
                finally: os._exit(0)
            for n, pid in enumerate(pids):
                os.waitpid(pid, 0)
                try:
                    with open(f"{d}/{n}", "rb") as f:
                        for m, got in zip(memos, pickle.load(f)): m.update(got)
                except (OSError, EOFError, pickle.UnpicklingError): pass
    yield from runs
for run, rows in _replays_shared_out(_packed.items()):
    _mine = collections.defaultdict(list)
    for _c in _ball_plans[run]["catches"]: _mine[_c["stage"]].append(_c)
    _raised = {C.line_root(t["species"]) for sec in secs[run].values() if sec for t in sec["team"]}
    _order_s = sorted(int(x) for x, sec in secs[run].items() if sec)
    # The Pokédex evolutions as the page shows them (its `de` rows: from, to, how), not as
    # the solve listed them: a stone evolution waits for its stone (stones.dex_rows), and
    # until then the PC holds the form before it.
    _de = {int(x): [(_pool[r[0]], _pool[r[1]], _pool[r[2]]) for r in rw.get("de", [])] for x, rw in rows.items()}
    for stg, row in rows.items():
        _at = _stops_of(int(stg), row)
        _cb = row.get("cb", [])
        if len(_cb) != len(_mine[int(stg)]): _cb_bad.append((run, stg, "lines != catches")); continue
        _sec = secs[run][stg]
        _team = {t["name"]: t for t in _sec["team"]}
        _bird = (_sec.get("standIn") or {}).get("bird") or {}
        for _l, _c in zip(_cb, _mine[int(stg)]):
            _cb_seen += 1
            _i, _held = _c["step"], _held_by[run][int(stg)]
            _in_hand = lambda r: all(r in h[0] or r in h[1] for h in _held[_i:_i + 2])
            _f = _c.get("fetch")
            _lf = _l[18] and [_pool[_l[18][0]], *_l[18][1:5], _pool[_l[18][5]] if _l[18][5] != -1 else None, *_l[18][6:10],
                              _pool[_l[18][10]] if _l[18][10] != -1 else None, _pool[_l[18][11]] if _l[18][11] != -1 else None, _l[18][12]]
            _pf = [_f["name"], _f["level"], _f["top"], int(_f["kept"]), _f["town"], _f["leave"],
                   [_f["grind"][0], _f["grind"][1], round(_f["grind"][2] / 60)] if _f["grind"] else 0,
                   int(_f["role"] and not _f["kept"]), int(_f["level"] > _f["was"]), int(bool(_f.get("keep"))), _f.get("learns"),
                   _f.get("caughtAs"), [_f["bench"]["back"], _f["bench"]["level"]] if _f.get("bench") else 0] if _f else 0
            if [_l[0], _pool[_l[1]], _pool[_l[2]], _l[6], _l[7], _l[10], _l[15]] != \
                    [_at[_i], _c["species"], _BALLS.NAME[_c["ball"]], *_c["level"], _c["hits"], _c.get("trade", 0)] \
                    or abs(_l[4] - _c["throws"]) > 0.06 or _l[5] != round(_c["left"]) \
                    or _lf != _pf \
                    or [*_l[20][:6], _l[20][6] and [_pool[_l[20][6][0]], _pool[_l[20][6][1]], _l[20][6][2]]] != [
                        round(_c["faint"] * 100), int(_c["first"]), round(_c["turns"], 1), int(_c["now"]), int(_c["hitsFirst"]),
                        _c.get("once", 0), [_c["then"]["by"], _c["then"]["move"], _c["then"]["hits"]] if _c["then"] else 0] \
                    or _l[20][10] != [[x["until"], x["uses"]] for x in _c["steps"]] \
                    or (_l[20][11] and [[_pool[b], n] for b, n in _l[20][11]]) != (
                        [[_BALLS.NAME[b], round(n, 1)] for b, n in _c["used"].items()] if len(_c["used"]) > 1 else 0) \
                    or bool(_l[20][12]) != (_c["ball"] != "Poke" and not any(
                        b["ball"] == _c["ball"] and (b["stage"], b["step"]) <= (_c["stage"], _c["step"]) for b in _ball_plans[run]["buys"])) \
                    or (_l[20][13] and [_pool[_l[20][13][0]], _pool[_l[20][13][1]], _pool[_l[20][13][2]]]) != _needs_heal(_c, _sec, int(stg)) \
                    or {_pool[b]: n for b, n in _l[20][16] or []} != {_BALLS.NAME[b]: n for b, n in (_c.get("spare") or {}).items()} \
                    or _l[20][17] != ([_c["mix"]["ultras"], _c["mix"]["backup"], round(1 / _c["mix"]["each"]["Ultra"], 4),
                                       round(1 / _c["mix"]["each"]["Poke"], 4), round(_c["mix"]["left"]), round(100 * _BALLS.sure_of(_c["species"]))] if _c.get("mix") else 0) \
                    or _c.get("once") == 2 and bool(_l[20][18]) != any(     # (Moltres's Fire Spin: the line says you can't run)
                        E.MOVES[m]["effect"] in ("TRAP", "MEAN_LOOK") for lo in _c["level"]
                        for m in E.default_moveset(next(k for k, x in E.SPECIES.items() if x["name"] == _c["species"]), lo)) \
                    or bool(_l[20][14]) != bool(_c["mends"]) or bool(_l[20][15]) != bool(_c["risk"]) \
                    or [_l[20][8], _l[20][9] and [_pool[_l[20][9][0]], _l[20][9][1]]] != [
                        round(_c["byFaint"] * 100), [_c["wall"], _c["wallStands"]] if _c["wall"] else 0] \
                    or (_c["wall"] and (_c["wall"] not in _team or not _in_hand(C.line_root(_team[_c["wall"]]["species"])))) \
                    or (_c["wall"] and any(_c["wall"] == _o["fetch"]["leave"] for _o in _mine[int(stg)] if _o.get("fetch")
                                           and _o["fetch"]["step"] <= _i < _o["fetch"]["until"])) \
                    or (_pool[_l[20][7]] if _l[20][7] != -1 else None) != _c.get("noSeat") \
                    or (_c.get("noSeat") and (_c.get("fetch") or _c["noSeat"] in (_c["by"], _c["statusBy"]))) \
                    or (_l[19] or [[_l[6], _l[10], _l[11]]]) != [[lo, n, round(hp * 100)] for lo, n, hp in _c["bands"]]:
                _cb_bad.append((run, stg, _c["species"], "not the plan's")); continue
            if "Master" in _pool[_l[2]] and _c["species"] != _BALLS.RESERVED:
                _cb_bad.append((run, stg, _c["species"], "throws the Master Ball"))
            # ---- the Pokémon fetched from the PC: owned by then, knowing its moves at the
            # level given, with a PC to fetch it at and a seat that costs the section nothing
            _got = None            # its species, strongest level and moves, worked out here
            if _f:
                _fetch_seen += 1
                _p, _n = _f["step"], _f["name"]
                _q = next((j for j in range(_i + 1, len(_steps_of[int(stg)])) if _SEC.pc_on_walk(_steps_of[int(stg)][j])),
                          len(_steps_of[int(stg)]))
                _pc = _SEC.pc_on_walk(_steps_of[int(stg)][_p])
                if not (_p <= _i and _pc and _pc[0] == _f["town"]) or any(
                        _SEC.pc_on_walk(_steps_of[int(stg)][j]) for j in range(_p + 1, _i + 1)):
                    _fetch_bad.append((run, stg, _c["species"], _n, "not at the last PC before the catch"))
                _root = C.line_root(_names[_n])
                if _f["kept"]:
                    # one the run raises: as the last section before this one fielded it
                    _was = next((t for x in reversed(_order_s) if x < int(stg)
                                 for t in secs[run][str(x)]["team"] if C.line_root(t["species"]) == _root), None)
                    if not _was or _was["name"] != _n or _was["level"] != _f["level"] or _root in {C.line_root(t["species"]) for t in _sec["team"]}:
                        _fetch_bad.append((run, stg, _c["species"], _n, "not as its last section left it"))
                    else: _got = (_was["species"], _f["top"], [_move_of[m["name"]] for m in _was["moves"]])
                else:
                    # as caught: the route has caught one by the PC (a second one, of a line
                    # the run raises), and a wild one of any level it is caught at knows the moves
                    _nth = 1 if _root in _raised or _root in {C.line_root(p["species"]) for sec in secs[run].values() if sec
                                                               for p in sec.get("partyPlan") or []} else 0
                    # the name it was caught under: its own, or the one the Pokédex evolutions
                    # of the sections before this one (`dexEvos`) brought up to it
                    _src, _lvl_evo = _n, 0
                    _back = {to: (fr, how) for x in _order_s if x < int(stg) for fr, to, how in _de.get(x, [])}
                    while not _caught_at.get(_src) and _src in _back:
                        _to = re.search(r"level it to (\d+)", _back[_src][1] or "")
                        _lvl_evo, _src = max(_lvl_evo, int(_to[1]) if _to else 0), _back[_src][0]
                    _stopsn = _caught_at.get(_src, [])
                    _traded = {E.SPECIES[want]["name"] for _sp, want, *_ in P.INGAME_TRADES}
                    if len(_stopsn) <= _nth or _stopsn[_nth] >= (int(stg), _p):
                        _fetch_bad.append((run, stg, _c["species"], _n, "not caught by then"))
                    elif _n in _traded or _src in _traded:
                        _fetch_bad.append((run, stg, _c["species"], _n, "an in-game trade may have taken it"))
                    elif _src == _n and _n in {fr for rs in _de.values() for fr, *_ in rs}:
                        _fetch_bad.append((run, stg, _c["species"], _n, "evolved for the Pokédex: not in the PC under that name"))
                    elif _evolved_on(_n, _de, _order_s, int(stg)):
                        # (a row of this very section may be done before the catch or after it)
                        _fetch_bad.append((run, stg, _c["species"], _n, "the page evolves it on by then: not in the PC in that form"))
                    else:
                        _lv = [l for l, _ in _WEAKEN.wild_levels(_stops[_stopsn[_nth]], _src)]
                        _lo, _hi = (max(_lv[0], _lvl_evo),) * 2 if _src != _n else (_lv[0], _lv[-1])
                        _sp_n = _names[_n]
                        # Its moves, from the catch on: what a wild one of every level it is
                        # caught at knows, then each move its own form's list teaches on the way
                        # up (a pre-evolution's first, then the evolved form's for the level it
                        # evolved at), and the levels a raise adds. Never an evolved form's wild set.
                        _own, _at_lv = _pc_moves(_src, _n, _lv, _de, _order_s, int(stg))
                        # the solve lists a stone evolution where the form before it is first
                        # had; the page makes it where the stone is, and the PC holds what the
                        # page says
                        _waits_seen += any(r["from"] == _n for x in _order_s if x < int(stg)
                                           for r in secs[run][str(x)].get("dexEvos") or [])
                        _own += [mv for l, mv in E.LEVELUP.get(_sp_n, []) if max(_at_lv, _f["was"]) < l <= _f["level"]]
                        _own = list(dict.fromkeys(_own))
                        # it holds four: with more learnt, the line (and its evolution's row)
                        # must say which to keep
                        if _src != _n or _f["level"] > _f["was"]:
                            if bool(_f.get("keep")) != (len(_own) > 4): _fetch_bad.append((run, stg, _c["species"], _n, "keep", len(_own)))
                            _then_c = _c["then"] or {}
                            for _who, _mv in ((_c["statusBy"], _c["statusMove"]), (_c["by"], _c["move"]), (_then_c.get("by"), _then_c.get("move"))):
                                if _f.get("keep") and _src != _n and _who == _n and not _says_keep(_mv, [
                                        _pool[r[3]] for x, rw in rows.items() if int(x) <= int(stg)
                                        for r in rw.get("de", []) if r[3] is not None and r[3] != -1]):
                                    _fetch_bad.append((run, stg, _c["species"], _n, "no evolution row says to keep", _mv))
                            _kept_seen += bool(_f.get("keep"))
                        if bool(_f["role"]) != (_src != _n): _fetch_bad.append((run, stg, _c["species"], _n, "its part in the run"))
                        if _f["was"] != _lo: _fetch_bad.append((run, stg, _c["species"], _n, "not the level it is in the PC at"))
                        if _f["level"] > _f["was"]:
                            # raised: to a level its own list teaches the status move at, short of
                            # evolving, for the time the grind simulator gives; said on one line a run
                            _learns = [mv for l, mv in E.LEVELUP.get(_sp_n, []) if l == _f["level"]]
                            _evo = min((P.evolve_level(_sp_n, ev["to"], ev["param"]) for ev in E.EVOS.get(_sp_n, [])
                                        if ev["method"] == "LEVEL"), default=101)
                            # (the move it is raised for: a status move, or False Swipe)
                            _for = _move_of.get(_f.get("learns"))
                            if _f["level"] >= _evo or _for not in _learns or not (
                                    E.MOVES[_for]["effect"] in _WEAKEN.STATUS or E.MOVES[_for]["effect"] == "FALSE_SWIPE"):
                                _fetch_bad.append((run, stg, _c["species"], _n, "raised to no level it learns its move at"))
                            if _f["grind"] and abs(_f["grind"][2] - TC.grind_seconds(_sp_n, _f["was"], _f["level"])) > 1:
                                _fetch_bad.append((run, stg, _c["species"], _n, "not the grind's time"))
                            _grinds[run, _n].append(bool(_f["grind"]))
                            _got = (_sp_n, _f["level"], _own)
                        elif (_lo, _hi) != (_f["level"], _f["top"]):
                            _fetch_bad.append((run, stg, _c["species"], _n, "not the levels it is caught at"))
                        else:
                            _got = (_sp_n, _f["top"], _own)
                # the seat: at most five lines are needed between the two PCs, the one to leave
                # behind is none of them and is in the party, and a core run meets no trainer
                _need = _wanted_between(run, stg, _p, _q) - {C.line_root(_names[_n])}
                if len(_need) >= 6: _fetch_bad.append((run, stg, _c["species"], _n, "no seat: six are needed"))
                if _f["leave"]:
                    _lr = C.line_root(_names[_f["leave"]])
                    # (or a trade's visit earlier in the section put it away, and it stays there)
                    _lent = {_line_of(n) for b in row.get("bx", []) if b[0] < _at[_p] for n in (b[6:] and b[6])}
                    if _lr in _need or not (_lr in _held[_p][0] or _lr in _held[_p][1] or _lr in _lent):
                        _fetch_bad.append((run, stg, _c["species"], _n, "leaves behind", _f["leave"]))
                # a core run's levels count each trainer's XP for its six: with a trainer between
                # the PCs, the six it has and whoever else is needed leave a seat, and none is named to
                # leave -- but for a legendary bird, whose bench has a guard of its own below
                if bool(_f.get("bench")) and _c["species"] not in ("Articuno", "Zapdos", "Moltres"):
                    _fetch_bad.append((run, stg, _c["species"], _n, "a seat given up for no bird"))
                if not _f.get("bench") and run.startswith("core") and any(_steps_of[int(stg)][j]["kind"] == "trainer" for j in range(_p, _q)):
                    _six = {C.line_root(t["species"]) for t in _sec["team"]
                            if _BALLS._handed(_routej).get(C.line_root(t["species"]), (-1, 0)) < (int(stg), _q)}
                    if len(_need | _six) >= 6 or _f["leave"]:
                        _fetch_bad.append((run, stg, _c["species"], _n, "a core run's trainer fights without its six"))
                if _n not in (_c["by"], _c["statusBy"], (_c["then"] or {}).get("by")): _fetch_bad.append((run, stg, _c["species"], _n, "fetched for nothing"))
            # ---- what the wild one does: the moves of every level it turns up at
            _wlv = [l for l, _ in _WEAKEN.wild_levels(_steps_of[int(stg)][_i], _c["species"])]
            _wsp = _names[_c["species"]]
            _wset = {m for l in _wlv for m in E.default_moveset(_wsp, l)}
            _holds = bool(_wset & _HOLDS) or bool(set(E.SPECIES[_wsp]["abilities"]) & _HOLD_ABILITIES)
            if bool(_wset & _ENDS) != bool(_l[20][3]) or (_l[20][3] and (_l[8] != -1 or _l[12] != -1 or _f)):
                _wild_bad.append((run, stg, _c["species"], "can end the battle: thrown at once, and only then"))
            # weakened though it heals: only as a line that says to do it again, with no status
            # beside it (Rest takes a paralysis away)
            if bool(_l[20][14]) != bool(_wset & _MENDS and _l[8] != -1) or (_l[20][14] and _l[12] != -1):
                _wild_bad.append((run, stg, _c["species"], "weakened though it heals"))
            # the weakening is at most two steps (slot 20's last field: [until, uses] each), the
            # second one's member and move in slot 20's seventh
            _then, _hit_by, _stat = _l[20][6], [], None
            _untils = [u for u, _ in _l[20][10]]
            if len(_untils) != (_l[8] != -1) + bool(_then): _cb_bad.append((run, stg, _c["species"], "steps and the members named for them differ"))
            for _who, _mv, _status in ((_l[8], _l[9], None), (_l[12], _l[13], _l[14]), *([(_then[0], _then[1], None)] if _then else [])):
                _second = bool(_then) and _status is None and len(_hit_by) == 1
                if _who == -1:
                    if _mv != -1 or _status not in (None, -1): _cb_bad.append((run, stg, _c["species"], "a move or status with nobody to use it"))
                    continue
                _move = _move_of[_pool[_mv]]
                if _f and _pool[_who] == _f["name"]:
                    if not _got: continue
                    _sp, _top, _moves = _got
                elif _pool[_who] in _team:
                    _m = _team[_pool[_who]]
                    # the level the line was planned at: one the member has in this section (a
                    # core run's levels rise fight by fight, and each log row says what they were)
                    _lvl_at = _c["then"]["level"] if _second else _c["byLevel"] if _status is None else _c["statusLevel"]
                    _reached = max([_m["level"]] + [e["levels"][_m["name"]] for e in _sec["log"]
                                                    if _m["name"] in (e.get("levels") or {})])
                    if not 1 <= _lvl_at <= _reached:
                        _cb_bad.append((run, stg, _c["species"], _pool[_who], _lvl_at, "is no level it has here")); continue
                    _sp, _top, _moves = _m["species"], _lvl_at, _knows(run, stg, _m, _lvl_at, _i)
                    if not _in_hand(C.line_root(_sp)):
                        _cb_bad.append((run, stg, _c["species"], _pool[_who], "not in the party")); continue
                elif _pool[_who] == _bird.get("name"):
                    # the Fly stand-in, as caught: in the party by the page's own lines
                    _sp = _bird["species"]
                    _lv = [l for l, _ in _WEAKEN.wild_levels(_stops[_caught_at[_bird["name"]][0]], _bird["name"])] \
                        if _caught_at.get(_bird["name"]) else [0]
                    _top, _moves = _lv[-1], [m for m in E.default_moveset(_sp, _lv[0])
                                             if all(m in E.default_moveset(_sp, l) for l in range(_lv[0], _lv[-1] + 1))]
                    if not _in_hand(C.line_root(_sp)):
                        _cb_bad.append((run, stg, _c["species"], _pool[_who], "not in the party")); continue
                elif _names[_pool[_who]] == f"SPECIES_{run.split('/')[-1].upper()}":
                    # the starter before a section fields it: along until the party first fills
                    # up, by the page's own lines, with the moves it was given with at Lv 5
                    _sp, _top, _moves = _names[_pool[_who]], max(6, _sec["level"]), E.default_moveset(_names[_pool[_who]], 5)
                    if any(C.line_root(t["species"]) == C.line_root(_sp) for x, sec in secs[run].items() if 0 < int(x) <= int(stg) for t in sec["team"]):
                        _cb_bad.append((run, stg, _c["species"], _pool[_who], "has fought since: its moves are another matter")); continue
                    _starter_seen += 1
                    if not _in_hand(C.line_root(_sp)):
                        _cb_bad.append((run, stg, _c["species"], _pool[_who], "not in the party")); continue
                else:
                    _cb_bad.append((run, stg, _c["species"], _pool[_who], "is nobody the run has there")); continue
                if _move not in _moves:
                    _cb_bad.append((run, stg, _c["species"], _pool[_who], _pool[_mv], "not a move it has")); continue
                _eff = E.MOVES[_move]["effect"]
                if _status is not None and _WEAKEN.STATUS.get(_eff) != _pool[_status]:
                    _cb_bad.append((run, stg, _c["species"], _pool[_mv], "does not inflict", _pool[_status]))
                if _status is None:
                    _until = _untils[len(_hit_by)] if len(_hit_by) < len(_untils) else -1
                    # (the level its typical rolls are made at: a fetched one's lowest, and the Fly stand-in's)
                    _hit_by.append((_sp, _f["level"] if _f and _pool[_who] == _f["name"] else _top if _pool[_who] in _team else _lv[0] if _pool[_who] == _bird.get("name") else 6, _moves, _move, _until, _pool[_who]))
                    # nor is it a move the wild one's type shrugs off, a set-amount one
                    # included (their scripts run `typecalc` like any other)
                    if any((E.MOVES[_move]["type"], t) in _NO_EFFECT for t in E.SPECIES[_names[_c["species"]]]["types"]):
                        _cb_bad.append((run, stg, _c["species"], _pool[_who], _pool[_mv], "has no effect on it"))
                    # the step cannot faint the weakest one of any level it turns up at
                    if _l[20][15]:
                        # ... or it probably does not, where another one can be met: one use, on
                        # its own, of a move with no safe step to it, by a level the section has
                        _odds_ko = _play_risked((_sp, _top, _moves, _move), _names[_c["species"]], int(stg), "Poke",
                                                _WEAKEN.wild_levels(_steps_of[int(stg)][_i], _c["species"]), 0)[3]
                        if _until != 0 or _then or _l[12] != -1 or _stops[(int(stg), _i)]["kind"] == "event" or _odds_ko > _WEAKEN.RISK_MAX + 0.03:
                            _cb_bad.append((run, stg, _c["species"], _pool[_who], _pool[_mv], round(_odds_ko, 2), "is no risk to take"))
                    for _lw in _wlv if not _l[20][15] else ():
                        _steps_seen += 1
                        if not _step_safe(_sp, _top, _moves, _move, _names[_c["species"]], _lw, _until, int(stg)):
                            _cb_bad.append((run, stg, _c["species"], _pool[_who], _pool[_mv], _lw, _until, "can faint it"))
                if _status is not None:
                    _lvl = _top if _pool[_who] in _team else (_f or {}).get("level", _top)
                    _same, _hits_first = _l[8] == _l[12], bool(_l[20][4])
                    _order_seen += 1
                    # a sleep is spent while another hits, so only paralysis is put on first; and
                    # no status move follows a hit that can leave a status of its own
                    if _l[8] != -1 and not _same and not _hits_first and _pool[_status] != "paralysis":
                        _stand_bad.append((run, stg, _c["species"], _pool[_mv], "a sleep put on before another's hits"))
                    if (_hits_first or _same) and _l[9] != -1 and _move_of[_pool[_l[9]]] in _LEAVES_STATUS:
                        _stand_bad.append((run, stg, _c["species"], _pool[_l[9]], "can leave a status that blocks", _pool[_mv]))
                    # the line says it moves first only where it surely does
                    _quick = E.make_mon(_sp, _lvl, ivs_flat=0, moves=_moves)["stats"]["speed"] > max(
                        E.make_mon(_names[_c["species"]], l, ivs_flat=31, nature=_NAT("Timid"), moves=[])["stats"]["speed"] for l in _wlv)
                    if bool(_l[20][1]) != _quick: _stand_bad.append((run, stg, _c["species"], _pool[_who], "moves first, or not"))
                    _stat = (_sp, _lvl, _moves, _move, _pool[_status], _same, _hits_first)
            # ---- the battle played out gives the line's throws, turns and faint chances,
            # at every level the wild one turns up at, weighed by the encounter table's odds
            # of each. The weakening is played by the bar (_play_policy) and the status
            # user's part turn by turn (_replay): a status user that makes the hits itself
            # uses its move with the actions its hits cost it taken; any other has faced
            # one coming in after a hitter that still stands.
            _solo = bool(_stat and _stat[5])
            if (_stat or _hit_by) and len(_hit_by) == len(_untils) and not _l[20][3] \
                    and not (_stat and not _solo and _stat[0:2] in [h[:2] for h in _hit_by]):
                _ball = next(b for b, n in _BALLS.NAME.items() if n == _pool[_l[2]])
                _shares = _WEAKEN.wild_levels(_steps_of[int(stg)][_i], _c["species"])
                if _l[20][15]:
                    _risk_seen += 1
                    _hs = _hit_by[0]
                    _th, _tu, _fl, _ko, _hpf = _play_risked(_hs[:4], _wsp, int(stg), _ball, _shares,
                                                                 _again := _meet_again(_steps_of[int(stg)][_i], _wsp))
                    # The knock-outs are counted out, not sampled (_ko_chance). Finding the
                    # next one can take hundreds of turns, so a stray knock-out would swamp
                    # the turns: they are compared with each side's own search taken off, and
                    # the search is the knock-outs' to answer for.
                    _ko_is = _ko_chance(_hs[:4], _wsp, int(stg), _shares)
                    _ko_gaps.append(abs(_ko_is - _c["risk"]))
                    _mine_t, _their_t = (t - k / (1 - k) * _again for t, k in ((_tu, _ko), (_c["turns"], _c["risk"])))
                    if abs(_th - _c["throws"]) > 0.04 * _c["throws"] + _FLOOR or abs(_mine_t - _their_t) > 0.08 * abs(_their_t) + 0.3 \
                            or abs(_fl - _c["byFaint"]) > 0.03 or _ko_gaps[-1] > _KO_NEAR \
                            or abs(_ko - _ko_is) > 0.002 + 3.5 * math.sqrt(_ko * (1 - _ko) / _RISK_TRIALS) or abs(100 * _ko_is - _l[20][15]) > 1.01:
                        _sleep_bad.append((run, stg, _c["species"], f"a risked hit: line {_c['throws']:.2f} throws {_c['turns']:.1f} turns "
                                           f"{_c['byFaint']:.2f} faints {_c['risk']:.3f} knock-outs; played out {_th:.2f} {_tu:.1f} {_fl:.2f} {_ko:.3f}, counted out {_ko_is:.4f}"))
                    continue
                if _l[20][14]:
                    _mend_seen += 1
                    _got_m = [(sh, _play_mending(_hit_by, _wsp, l, int(stg), _ball, max(800, round(5000 * sh)))) for l, sh in _shares]
                    _th, _tu, _fl = (sum(sh * g[x] for sh, g in _got_m) for x in range(3))
                    if abs(_th - _c["throws"]) > 0.05 * _c["throws"] + _FLOOR or abs(_tu - _c["turns"]) > 0.08 * _c["turns"] + 0.4 \
                            or abs(_fl - _c["byFaint"]) > 0.05:
                        _sleep_bad.append((run, stg, _c["species"], f"healing: line {_c['throws']:.2f} throws {_c['turns']:.1f} turns "
                                           f"{_c['byFaint']:.2f} faints; played out {_th:.2f} {_tu:.1f} {_fl:.2f}"))
                    continue
                # one thrown at with two balls is played out with each alone: what the two give
                # together is worked out from those (the guard on Moltres's balls)
                _want_th = _c["mix"]["each"]["Ultra"] if _c.get("mix") else _c["throws"]
                if _c.get("mix"):
                    _alone = sum(sh * _played_out(_hit_by, _stat, _solo, _names[_c["species"]], lw, int(stg), "Poke", _TRIALS)[0] for lw, sh in _shares)
                    if abs(_alone - _c["mix"]["each"]["Poke"]) > _NEAR * _alone + _FLOOR:
                        _sleep_bad.append((run, stg, _c["species"], f"Poké Balls alone: {_c['mix']['each']['Poke']:.1f}, played out {_alone:.1f}"))
                _th = _tu = _fa = _by_faint = 0.0
                _uses = [0.0] * len(_hit_by)
                for _lw, _share_l in _shares:
                    # (a table's levels share the trials: the noise of the sum stays that of one level)
                    _one = _played_out(_hit_by, _stat, _solo, _names[_c["species"]], _lw, int(stg), _ball,
                                       _TRIALS if len(_shares) == 1 else max(_TRIALS // 4, round(_TRIALS * _share_l)), bool(_l[20][9]))
                    _th += _share_l * _one[0]; _tu += _share_l * _one[1]; _fa += _share_l * _one[2]
                    _by_faint += _share_l * _one[3]
                    _uses = [u + _share_l * x for u, x in zip(_uses, _one[4])]
                # the balls in the bag as a long one-chance catch begins, over the same battles
                _res = _reserves.get((run, int(stg), _i, _c["species"])) if not _c.get("mix") else None
                if _res is not None or _c.get("mix"):
                    _ways = _throws_spread(_hit_by, _stat, _solo, _wsp, _shares[0][0], int(stg), _TRIALS)
                    _may = 1 - _BALLS.sure_of(_c["species"])
                if _res is not None:
                    _reserve_seen += 1
                    if _all_miss(_ways, Poke=_res) > _may + _MISS_NEAR:
                        _miss_bad.append((run, stg, _c["species"], f"{_res:.0f} balls miss {_all_miss(_ways, Poke=_res):.3f}"))
                if _c.get("mix"):
                    _mix_seen += 1
                    _nu, _np, _paid = _mixes[run]
                    # counted ball by ball: each is thrown in the battles still on when its turn
                    # comes, and one that outlasts the last Poké Ball is run from
                    _gone_u, _gone_p = _ball_by_ball(_ways, _nu, _np)
                    if _all_miss(_ways, Ultra=_nu, Poke=_np) > _may + _MISS_NEAR:
                        _miss_bad.append((run, stg, f"{_nu} Ultra and {_np} Poké Balls miss {_all_miss(_ways, Ultra=_nu, Poke=_np):.3f}"))
                    if abs(_gone_u - _c["used"].get("Ultra", 0)) + abs(_gone_p - _c["used"].get("Poke", 0)) > 2 * _NEAR * _c["throws"]:
                        _miss_bad.append((run, stg, "throws", _c["used"], round(_gone_u, 1), round(_gone_p, 1)))
                    # The Poké Balls the birds before it left in the bag count: no Ultra Ball is bought
                    # that the rest would have done without (two, for the replay's error and the round one)
                    if _paid > 2 and _all_miss(_ways, Ultra=_nu - 2, Poke=_np) < _may - _MISS_NEAR:
                        _miss_bad.append((run, stg, f"buys {_paid} Ultra Balls: {_nu - 2} and the {_np} Poké Balls in the bag would do"))
                _replayed += 1; _solo_seen += _solo; _levels_seen += len(_shares) > 1
                _gaps.append((abs(_th - _want_th) / _want_th, abs(_th - _want_th), run, stg, _c["species"]))
                if abs(_th - _want_th) > _NEAR * _want_th + _FLOOR or abs(_tu - _c["turns"]) > 0.06 * _c["turns"] + 0.4 \
                        or abs(_fa - _c["faint"]) > 0.04 or abs(_by_faint - _c["byFaint"]) > 0.04 \
                        or any(abs(u - x[1]) > 0.06 * u + 0.25 for u, x in zip(_uses, _l[20][10])):
                    _sleep_bad.append((run, stg, _c["species"], f"line {_c['throws']:.2f} throws {_c['turns']:.1f} turns "
                                       f"{_c['faint']:.2f} faint {_c['byFaint']:.2f} hitter faints, uses {[x[1] for x in _l[20][10]]}; played out "
                                       f"{_th:.2f} {_tu:.1f} {_fa:.2f} {_by_faint:.2f} {[round(u, 1) for u in _uses]}"))
            # a move has the PP for the uses expected of it: two a use against Pressure
            for _h, (_u, _n_uses) in zip(_hit_by, _l[20][10]):
                if _n_uses > E.MOVES[_h[3]]["pp"] // (2 if "PRESSURE" in E.SPECIES[_wsp]["abilities"] else 1):
                    _cb_bad.append((run, stg, _c["species"], E.MOVES[_h[3]]["name"], _n_uses, "more uses than the move has PP for"))
            if _l[8] == -1 and (_l[10] or _l[11] != 100): _cb_bad.append((run, stg, _c["species"], "weakened by nobody"))
check("every catch line is the plan's, and names only moves of Pokémon the run has in hand there that cannot faint the catch at any level it turns up at",
      _cb_seen > 0 and _steps_seen > 0 and _mend_seen > 0 and _risk_seen > 0 and not _cb_bad, f"{_cb_seen} lines, {_steps_seen} steps at a level, {_starter_seen} by a starter nobody fields yet, {_mend_seen} on one that heals, {_risk_seen} one hit that is only probably safe, {len(_cb_bad)}: {_cb_bad[:4]}")
check("a long one-chance catch begins with the balls that catch it as often as its reserve is for, over the battles played out; Moltres's are its Ultra Balls and the Poké Balls the bag has for it, and no more are bought",
      _reserve_seen == len(_reserves) and _mix_seen == len(_mixes) > 0 and not _miss_bad,
      f"{_reserve_seen} of {len(_reserves)} reserves and {_mix_seen} of {len(_mixes)} mixes played out, {len(_miss_bad)}: {_miss_bad[:4]}")
check("a catch likely to cost the section a fighter says to heal before the next trainer, and where",
      sum(_heal_said.values()) > 0 and not any(b[-1] == "not the plan's" for b in _cb_bad), f"{_heal_said[True]} on the way, {_heal_said[False]} back to the last town")
check("a Pokémon fetched from the PC for a catch is one the route has handed over by that PC, knows its move at the level given, and has a seat the section does not need",
      _fetch_seen > 0 and (_waits_seen > 0 or "a stone still waited for" not in _REAL_CASES) and not _fetch_bad, f"{_fetch_seen} fetched, {_kept_seen} told which move to keep, {_waits_seen} in the form a stone evolution still waits in, {len(_fetch_bad)}: {_fetch_bad[:4]}")
# The catch planner on its own, with made-up parties: a sleep is worth a few throws, not
# the catch; the status user may faint, and the chance is priced; one the wild Pokémon
# cannot hurt never does; a Pokémon that can Teleport is thrown at at once.
_mk = lambda sp, lv, mv, **k: {"species": sp, "name": E.SPECIES[sp]["name"], "level": lv, "moves": mv, **k}
# The hits and the ball are chosen together. The ROM's odds are integers (capture.chance_at):
# at catch rate 3 a Poké Ball's are 1 above half HP and 2 at or below it, down to 1 HP, so
# a Poké Ball plan gains nothing below yellow, and a Great Ball's keep rising. On a made-up
# party: no plan for a ball is dearer with that ball than another ball's plan is (a second
# step counts a turn, as weaken ranks them), every step is safe on its own by the bar, and
# a second step goes lower than the first or stands in for it.
_duo = [_mk("SPECIES_RAICHU", 45, ["MOVE_THUNDERBOLT", "MOVE_QUICK_ATTACK", "MOVE_THUNDER_SHOCK"]),
        _mk("SPECIES_STARMIE", 44, ["MOVE_SURF", "MOVE_TACKLE", "MOVE_SWIFT"])]
_duo_bad, _duo_then = [], 0
_mv_const = {v["name"]: k for k, v in E.MOVES.items()}
for _wild in ("SPECIES_ARTICUNO", "SPECIES_ZAPDOS", "SPECIES_MOLTRES"):
    _by_ball = {b: _WEAKEN.advise(_wild, ((50, 1.0),), _duo, b) for b in _BALLS.BALLS}
    _yen = lambda plan, b: plan["throws"][b] * (_BALLS.price(b) + _BALLS.TURN_YEN) + plan["turnsBy"][b] * _BALLS.TURN_YEN \
        + _BALLS.TURN_YEN * max(0, len(plan["steps"]) - 1)
    for b, _plan in _by_ball.items():
        _mine = _yen(_plan, b)
        for b2, _other in _by_ball.items():
            if _mine > _yen(_other, b) + 1e-6:
                _duo_bad.append((_wild, b, "dearer than the plan made for", b2))
        _who = {m["name"]: m for m in _duo}
        for _x in _plan["steps"]:
            _m = _who[_x["by"]]
            if not _step_safe(_m["species"], _m["level"], _m["moves"], _mv_const[_x["move"]], _wild, 50, _x["until"], 0):
                _duo_bad.append((_wild, b, _x["move"], _x["until"], "can faint it"))
        if len(_plan["steps"]) > 1:
            _duo_then += 1
            _one, _two = _plan["steps"]
            if _two["until"] < _one["until"] or (_two["until"] == _one["until"] and _two["by"] == _one["by"]):
                _duo_bad.append((_wild, b, "the second step neither goes lower nor stands in"))
    # the integer cliff itself: at catch rate 3 a Poké Ball's odds are the same at half HP and at 1 HP
    _hp = E.make_mon(_wild, 50, moves=[])["stats"]["hp"]
    if _CAPTURE.chance_at(3, "Poke", _hp // 2, _hp) != _CAPTURE.chance_at(3, "Poke", 1, _hp) \
            or not _CAPTURE.chance_at(3, "Great", 1, _hp) > _CAPTURE.chance_at(3, "Great", _hp // 2, _hp):
        _duo_bad.append((_wild, "the odds below half HP"))
check("the catch planner picks the weakening with the ball: no ball's plan is dearer than another's thrown at with it, every step is safe by the bar, a second step goes lower or stands in",
      _duo_then > 0 and not _duo_bad, f"{_duo_then} two-step plans, {_duo_bad[:4]}")
# The bar: weaken's colours are GetHPBarLevel's at every HP of every max HP a wild one
# can have, read here from the decompilation's own numbers (48 pixels, 50 and 20 per
# cent), and the least HP of each colour is where the colour really starts.
_bar_bad = [(h, m) for m in range(1, 400) for h in range(1, m + 1) if _WEAKEN.bar(h, m) != _bar_colour(h, m)]
_floor_bad = [(c, m) for m in range(2, 400) for c in (_WEAKEN.GREEN, _WEAKEN.YELLOW)
              if _bar_colour(_WEAKEN.bar_floor(c, m), m) < c
              or (_WEAKEN.bar_floor(c, m) > 1 and _bar_colour(_WEAKEN.bar_floor(c, m) - 1, m) >= c)]
check("the HP bar the catch plans go by is the game's: 48 pixels, green above 50%, yellow above 20%, and each colour starts where the planner says",
      (_BAR_PX, _BAR_CUTS) == (48, [50, 20]) and not _bar_bad and not _floor_bad, f"{_BAR_PX} {_BAR_CUTS} {_bar_bad[:3]} {_floor_bad[:3]}")
# A step's safety: what weaken offers is what the bar allows, on a made-up hitter for each
# way. Thunderbolt from a Lv 45 Raichu can take more than a green bar is sure to hold of
# an Articuno, so it is not used "until yellow"; Thunder Shock can; Quick Attack can go
# on to red; False Swipe only ever to 1 HP.
_ray = _mk("SPECIES_RAICHU", 45, ["MOVE_THUNDERBOLT", "MOVE_QUICK_ATTACK", "MOVE_THUNDER_SHOCK"])
_scy = _mk("SPECIES_SCYTHER", 25, ["MOVE_PURSUIT", "MOVE_FALSE_SWIPE", "MOVE_AGILITY", "MOVE_FOCUS_ENERGY"])
_safe_bad = []
for _m in (_ray, _scy):
    for _mvx in _m["moves"]:
        if E.MOVES[_mvx]["power"] <= 0: continue
        for _wildx, _wlx in (("SPECIES_ARTICUNO", 50), ("SPECIES_PIDGEY", 3), ("SPECIES_SNORLAX", 30)):
            _offered = set(_WEAKEN.safe_untils(_m["species"], _m["level"], _m["moves"], _mvx, _wildx, (_wlx,)))
            _allowed = {u for u in range(4) if _step_safe(_m["species"], _m["level"], _m["moves"], _mvx, _wildx, _wlx, u)}
            if _offered != _allowed: _safe_bad.append((_m["name"], _mvx, _wildx, sorted(_offered), sorted(_allowed)))
_tb = set(_WEAKEN.safe_untils(_ray["species"], 45, _ray["moves"], "MOVE_THUNDERBOLT", "SPECIES_ARTICUNO", (50,)))
_ts = set(_WEAKEN.safe_untils(_ray["species"], 45, _ray["moves"], "MOVE_THUNDER_SHOCK", "SPECIES_ARTICUNO", (50,)))
_immune_toy = [(mv, w) for mv, w, none in (
    ("MOVE_SEISMIC_TOSS", "SPECIES_HAUNTER", True), ("MOVE_SONIC_BOOM", "SPECIES_GASTLY", True), ("MOVE_NIGHT_SHADE", "SPECIES_DITTO", True),
    ("MOVE_NIGHT_SHADE", "SPECIES_DODUO", True), ("MOVE_FALSE_SWIPE", "SPECIES_GASTLY", True), ("MOVE_DRAGON_RAGE", "SPECIES_GASTLY", False),
    ("MOVE_NIGHT_SHADE", "SPECIES_HAUNTER", False), ("MOVE_SEISMIC_TOSS", "SPECIES_SNORLAX", False), ("MOVE_FALSE_SWIPE", "SPECIES_ARTICUNO", False))
    if bool(_WEAKEN.safe_untils("SPECIES_MEW", 30, [mv], mv, w, (20,))) == none
    or none != any((E.MOVES[mv]["type"], t) in _NO_EFFECT for t in E.SPECIES[w]["types"])]
check("a set-amount move (Seismic Toss, Night Shade, Sonic Boom, Dragon Rage) or False Swipe is no weakening move against a type the game's table gives it no effect on",
      ("NORMAL", "GHOST") in _NO_EFFECT and ("GHOST", "NORMAL") in _NO_EFFECT and ("FIGHTING", "GHOST") in _NO_EFFECT and not _immune_toy,
      f"{len(_NO_EFFECT)} pairs with no effect; {_immune_toy}")
check("a weakening step is offered only where its top roll is under every HP the bar lets it be used at, and False Swipe only to 1 HP",
      not _safe_bad and _WEAKEN.TO_YELLOW not in _tb and _WEAKEN.TO_YELLOW in _ts
      and set(_WEAKEN.safe_untils(_scy["species"], 25, _scy["moves"], "MOVE_FALSE_SWIPE", "SPECIES_ARTICUNO", (50,))) == {_WEAKEN.TO_ONE_HP},
      f"{_safe_bad[:3]} Thunderbolt {sorted(_tb)} Thunder Shock {sorted(_ts)}")
# The same for the engine, which every fight goes through: `typecalc` comes first in each of
# these scripts (data/battle_scripts_1.s), so an immune type takes nothing, and nothing else
# about the types changes the amount.
_SET_MOVES = {m for m, r in E.MOVES.items() if r["effect"] in _SET_AMOUNT - {"FALSE_SWIPE"}}
_set_bad, _set_none = [], 0
for _sp in sorted(E.SPECIES):
    if not E.SPECIES[_sp].get("types"): continue
    _tgt = E.make_mon(_sp, 30, moves=[])
    if _tgt["ability"] == "WONDER_GUARD": continue     # its own rule, in abilities.py
    _usr = E.make_mon("SPECIES_MEW", 30, moves=[])
    for _mvx in sorted(_SET_MOVES):
        _none = any((E.MOVES[_mvx]["type"], t) in _NO_EFFECT for t in E.SPECIES[_sp]["types"])
        _set_none += _none
        _pr = E.move_profile(_usr, _tgt, _mvx)
        _amount = {"DRAGON_RAGE": 40, "SONICBOOM": 20, "SUPER_FANG": max(1, _tgt["stats"]["hp"] // 2)}.get(E.MOVES[_mvx]["effect"], 30)
        if (set(E.damage_rolls(_usr, _tgt, _mvx)) != {0 if _none else _amount} or _pr["immune"] != _none
                or (_O.scalar_damage(_usr, _tgt, _mvx, {}) > 0) == _none):
            _set_bad.append((_mvx, _sp))
check("a set-damage move (Seismic Toss, Night Shade, Sonic Boom, Dragon Rage, Psywave, Super Fang) does nothing to a type immune to it and its full amount to any other",
      len(_SET_MOVES) >= 6 and _set_none > 0 and not _set_bad, f"{_set_none} immune pairs; wrong: {_set_bad[:4]}")
# The planner's weakening against the battle played out (_play_policy, seeded): the HP
# it ends on, how often it ends at or under half, the uses and turns it takes and how
# often a hitter faints, for one step, two steps, a stand-in and False Swipe.
_pol_bad = []
# (Zapdos knows Thunder Wave: whoever hits it may be paralysed. The last two are made on
# a wild one that is paralysed itself, after a lead's Thunder Wave or Stun Spore.)
for _wildx, _plan_x, _slow_x in (
        ("SPECIES_ARTICUNO", [(_ray, "MOVE_THUNDER_SHOCK", 1)], False),
        ("SPECIES_ZAPDOS", [(_duo[1], "MOVE_SWIFT", 1), (_duo[1], "MOVE_TACKLE", 2)], False),
        ("SPECIES_MOLTRES", [(_duo[1], "MOVE_SWIFT", 1), (_ray, "MOVE_QUICK_ATTACK", 1)], False),
        ("SPECIES_MOLTRES", [(_ray, "MOVE_THUNDER_SHOCK", 1), (_scy, "MOVE_FALSE_SWIPE", 3)], False),
        ("SPECIES_ARTICUNO", [(_scy, "MOVE_FALSE_SWIPE", 3)], False),
        ("SPECIES_ZAPDOS", [(_duo[1], "MOVE_SWIFT", 1), (_ray, "MOVE_QUICK_ATTACK", 2)], True),
        ("SPECIES_MOLTRES", [(_duo[1], "MOVE_SWIFT", 1), (_duo[1], "MOVE_TACKLE", 2)], True)):
    _ends_w, _uses_w, _turns_w, _frac_w = _WEAKEN._policy(_wildx, 50, tuple(
        (m["species"], m["name"], m["level"], tuple(m["moves"]), mv, u) for m, mv, u in _plan_x), (True, False), _slow_x)
    _ends_p, _uses_p, _turns_p, _fell_p = _play_policy([(m["species"], m["level"], m["moves"], mv, u, m["name"]) for m, mv, u in _plan_x],
                                                        _wildx, 50, 25, trials=8000, slowed=_slow_x)
    _rate_x = E.SPECIES[_wildx]["catchRate"]
    # (the odds of a Great Ball tell the HP bands apart: 1 above 3/8, 2 down to 0, 3 at 1 HP for rate 3)
    _thr_w = [sum(p / k[i][0] for (k, *_), p in _ends_w) for i in range(3)]
    _thr_p = [sum(p / _CAPTURE.chance_at(_rate_x, b, hp, top) for (hp, top, *_), p in _ends_p.items()) for b in _BALLS.BALLS]
    _frac_p = sum(p * hp / top for (hp, top, *_), p in _ends_p.items())
    _fell_w = sum(p for (*_, ever, _par), p in _ends_w if ever)
    if any(abs(a - b) > 0.03 * b + 0.2 for a, b in zip(_thr_w, _thr_p)) or abs(_frac_w - _frac_p) > 0.015 \
            or any(abs(a - b) > 0.05 * b + 0.15 for a, b in zip(_uses_w, _uses_p)) or abs(_turns_w - _turns_p) > 0.05 * _turns_p + 0.2 \
            or abs(_fell_w - _fell_p) > 0.03:
        _pol_bad.append((_wildx, _slow_x, [E.MOVES[mv]["name"] for _, mv, _ in _plan_x], [round(x, 1) for x in _thr_w], [round(x, 1) for x in _thr_p],
                         round(_frac_w, 3), round(_frac_p, 3), [round(x, 2) for x in _uses_w], [round(x, 2) for x in _uses_p],
                         round(_turns_w, 2), round(_turns_p, 2), round(_fell_w, 2), round(_fell_p, 2)))
check("a weakening by the HP bar ends where the battle played out ends, over the wild one's IVs, its Thunder Wave on whoever hits and a paralysed one's lost turns: the throws of each ball from the HP reached, the uses, the turns and the hitters that faint",
      not _pol_bad, str(_pol_bad[:3]))
_lax = _WEAKEN.advise("SPECIES_SNORLAX", ((30, 1.0),), [_mk("SPECIES_BUTTERFREE", 31, ["MOVE_SLEEP_POWDER"])])
_lax_p = [_CAPTURE.catch_chance(E.SPECIES["SPECIES_SNORLAX"]["catchRate"], "Poke", 1.0, s) for s in ("sleep", "none")]
check("the catch planner prices a sleep as the few turns it lasts, between always asleep and never",
      _lax["status"] == "sleep" and 1 / _lax_p[0] + 2 < _lax["throws"]["Poke"] < 1 / _lax_p[1] and _lax["turns"] > 1,
      f"{_lax['throws']['Poke']:.1f} throws, asleep {1 / _lax_p[0]:.1f}, awake {1 / _lax_p[1]:.1f}")
# wild Snorlax hits with Headbutt and Snore (Normal): a Ghost stands there for good
_ghost, _frail = (_WEAKEN.advise("SPECIES_SNORLAX", ((30, 1.0),), [_mk(sp, lv, ["MOVE_HYPNOSIS"])])
                  for sp, lv in (("SPECIES_GASTLY", 20), ("SPECIES_DROWZEE", 12)))
check("the catch planner prices the chance its status user faints: none for one the wild Pokémon cannot hurt, and a frail one is worth less",
      _ghost["statusBy"] == "Gastly" and _ghost["faint"] == 0 and _frail["statusBy"] == "Drowzee" and 0.2 < _frail["faint"] < 1
      and _ghost["throws"]["Poke"] < _frail["throws"]["Poke"] < 1 / _lax_p[1],
      f"{_ghost['faint']:.2f} {_ghost['throws']['Poke']:.1f}, {_frail['faint']:.2f} {_frail['throws']['Poke']:.1f}")
# The chain against the battle played out, on catches no run may make: a sleep move by a
# user that moves first and by one that moves second, Yawn, paralysis, and a wild Pokémon
# with Detect (Zapdos). The user leads and nobody else hits, so the HP is full.
_chain_bad, _stun_seen = [], 0
for _wild, _wl, _sp, _lv, _mv in (("SPECIES_SNORLAX", 30, "SPECIES_BUTTERFREE", 31, "MOVE_SLEEP_POWDER"),
                                  ("SPECIES_SNORLAX", 30, "SPECIES_SNORLAX", 30, "MOVE_YAWN"),
                                  ("SPECIES_ZAPDOS", 50, "SPECIES_HYPNO", 45, "MOVE_HYPNOSIS"),
                                  ("SPECIES_ZAPDOS", 50, "SPECIES_SNORLAX", 50, "MOVE_YAWN"),
                                  ("SPECIES_ARTICUNO", 50, "SPECIES_PARASECT", 24, "MOVE_STUN_SPORE"),
                                  ("SPECIES_MOLTRES", 50, "SPECIES_GOLEM", 45, "MOVE_HYPNOSIS"),
                                  # past the actions the chain follows: a user that cannot be hurt
                                  # (a Ghost before Snorlax) goes on putting it to sleep, and a
                                  # sturdy one goes on falling at the rate it fell
                                  ("SPECIES_SNORLAX", 30, "SPECIES_GASTLY", 30, "MOVE_HYPNOSIS"),
                                  ("SPECIES_SNORLAX", 30, "SPECIES_HYPNO", 40, "MOVE_HYPNOSIS")):
    _st = _WEAKEN.STATUS[E.MOVES[_mv]["effect"]]
    _hp = E.make_mon(_wild, _wl, moves=[])["stats"]["hp"]
    _rate = E.SPECIES[_wild]["catchRate"]
    _blocked, _alive, _quick, _stun, _calm = _WEAKEN._foe(_sp, _lv, (_mv,), _wild, _wl)
    _stun_seen += _stun > 0
    _got = _WEAKEN._price((((_WEAKEN._odds_key(_rate, _hp, _hp), None, 0, False, False, False), 1.0),), set(), 0,
                          (E.MOVES[_mv]["effect"], (E.MOVES[_mv]["accuracy"] or 100) / 100,
                           _quick, _blocked, _alive, E.SPECIES[_sp]["name"], True, _stun, _calm))
    _play = _replay(_sp, _lv, [_mv], _mv, _wild, _wl, 0,
                    [(_CAPTURE.chance_at(_rate, "Poke", _hp, _hp), _CAPTURE.chance_at(_rate, "Poke", _hp, _hp, _st), 1.0)], trials=6000)
    if abs(_got[0] - _play[0]) > 0.03 * _play[0] or abs(_got[1] - _play[1]) > 0.05 * _play[1] + 0.2 or abs(_got[2] - _play[2]) > 0.03:
        _chain_bad.append((E.SPECIES[_wild]["name"], E.MOVES[_mv]["name"], [round(x, 2) for x in _got], [round(x, 2) for x in _play]))
check("the catch planner's turn chain gives what the battle played turn by turn gives: sleep first and second, Yawn, paralysis, Detect, a wild Thunder Wave on the user, and a user that outlasts the actions it follows",
      not _chain_bad and _stun_seen >= 2, f"{_chain_bad}; {_stun_seen} against a wild one that paralyses")
# an unhurt sleeper never goes over to awake throws: it is cheaper than the same catch awake by a wide margin
_unhurt = _WEAKEN._foe("SPECIES_GASTLY", 30, ("MOVE_HYPNOSIS",), "SPECIES_SNORLAX", 30)
_lax_hp = E.make_mon("SPECIES_SNORLAX", 30, moves=[])["stats"]["hp"]
_cap_toy = _WEAKEN._chain("SLEEP", 0.6, False, 0.0, _unhurt[1], 0.01, 0.02)[0]
check("the turn chain at its last state: a status user nothing can hurt keeps the sleep going for the whole catch",
      _unhurt[1][-1] == 1.0 and _cap_toy[2] == 0 and 50 - 1e-6 <= _cap_toy[0] < 70, str(_cap_toy))
# What a status move can be used on (weaken._status_moves): a sleep move has no type check
# (BattleScript_EffectSleep), a paralysis move has (`typecalc`, BattleScript_EffectParalyze);
# abilities that take the status away or its worth.
def _can(user_move, wild):
    return bool(_WEAKEN._status_moves([_mk("SPECIES_MEW", 30, [user_move])], wild, 30))
_rule_bad = [(mv, w, want) for mv, w, want in (
    ("MOVE_HYPNOSIS", "SPECIES_GEODUDE", True), ("MOVE_SLEEP_POWDER", "SPECIES_ODDISH", True), ("MOVE_SPORE", "SPECIES_GASTLY", True),
    ("MOVE_THUNDER_WAVE", "SPECIES_DIGLETT", False), ("MOVE_THUNDER_WAVE", "SPECIES_PIDGEY", True),
    ("MOVE_GLARE", "SPECIES_GASTLY", False), ("MOVE_STUN_SPORE", "SPECIES_GASTLY", True),
    ("MOVE_SING", "SPECIES_VOLTORB", False), ("MOVE_HYPNOSIS", "SPECIES_VOLTORB", True),
    ("MOVE_HYPNOSIS", "SPECIES_MANKEY", False), ("MOVE_STUN_SPORE", "SPECIES_MANKEY", True),
    ("MOVE_HYPNOSIS", "SPECIES_DODUO", False), ("MOVE_THUNDER_WAVE", "SPECIES_DODUO", True),
    ("MOVE_STUN_SPORE", "SPECIES_EKANS", False), ("MOVE_HYPNOSIS", "SPECIES_EKANS", False)) if _can(mv, w) != want]
check("a status move is planned only where it can work: no type check for sleep, one for paralysis, and never against Soundproof, Vital Spirit, Early Bird or Shed Skin",
      not _rule_bad, str(_rule_bad))
# PP: Aerial Ace has 20 and a use costs 2 against a bird's Pressure, so 10 uses are all it
# has, a Detect turn's among them; against a Pidgey all 20. With a quarter of Zapdos's
# turns Detect, the tenth use that hits is seldom reached.
check("a weakening move has the PP for its uses at two a use against Pressure, and a use a Detect wastes is spent",
      [_WEAKEN.pp_uses("MOVE_AERIAL_ACE", w) for w in ("SPECIES_ZAPDOS", "SPECIES_ARTICUNO", "SPECIES_PIDGEY")] == [10, 10, 20]
      and _WEAKEN._pp_lasts(10, 0.0, 10) == 1 and _WEAKEN._pp_lasts(10, 0.0, 11) == 0
      and 0 < _WEAKEN._pp_lasts(10, 0.25, 10) < 0.1 and _WEAKEN._pp_lasts(10, 0.25, 5) > 0.97,
      str([_WEAKEN.pp_uses("MOVE_AERIAL_ACE", w) for w in ("SPECIES_ZAPDOS", "SPECIES_ARTICUNO", "SPECIES_PIDGEY")]))
# Badge boosts: the damage a catch counts on is made with the boosts the stage has (the
# Sp. Atk one is Blaine's), so a special hit before Blaine leaves more HP than after; the
# bound on what cannot faint it keeps both boosts either way.
_shock = [_mk("SPECIES_ALAKAZAM", 40, ["MOVE_SHOCK_WAVE"])]
_pre, _post = (_WEAKEN.advise("SPECIES_ARTICUNO", ((50, 1.0),), _shock, "Poke", b) for b in ((True, False), (True, True)))
check("a catch's damage is made with the badge boosts the stage has, and the cannot-faint bound with both",
      _pre["steps"] and _post["steps"] and _pre["steps"][0]["move"] == _post["steps"][0]["move"] == "Shock Wave"
      and _pre["steps"][0]["uses"] > _post["steps"][0]["uses"]
      and not _O.badges_for(25)["spatk"] and [_O.badges_for(P.BADGE_STAGE[7] + d)["spatk"] for d in (-1, 0)] == [False, True],
      f"{_pre['hits']} {_pre['hp']} {_post['hits']} {_post['hp']}")
_abra = _WEAKEN.advise("SPECIES_ABRA", ((10, 1.0),), [_mk("SPECIES_BUTTERFREE", 31, ["MOVE_SLEEP_POWDER", "MOVE_CONFUSION"])])
check("the catch planner throws at once at a Pokémon that can Teleport",
      _abra["now"] and not _abra["hits"] and _abra["statusBy"] is None, str(_abra))
# The ROM's odds are integers (`odds = (catchRate * ballMult / 10) * (maxHP * 3 - hp * 2) /
# (3 * maxHP)`, Cmd_handleballthrow, src/battle_script_commands.c): at catch rate 3 they are
# 2 at half HP or less and 1 above it, so a bird a hair over half is no easier than at full.
_half = [_CAPTURE.chance_at(3, "Poke", hp, 200) for hp in (200, 101, 100, 1)]
check("the catch odds are the ROM's integers: at catch rate 3 they double only at half HP or less",
      _half[0] == _half[1] < _half[2] == _half[3] and abs(1 / _half[0] - 2 / _half[2]) < 1
      and abs(_half[0] - _CAPTURE.catch_chance(3, "Poke", 1.0)) < 1e-9, str(_half))
# A PC on the walk is a Pokémon Center's: every map sections.pc_on_walk takes one on has a
# door into a Center in the decompilation (a warp to a *_POKEMON_CENTER_1F in its map.json;
# Lorelei's room is reached through Indigo Plateau's). Pallet Town has none: the PC in the player's bedroom is the
# item one (`special BedroomPC`, PalletTown_PlayersHouse_2F/scripts.inc), and a flight there
# was once taken for a stop at one.
_pc_towns = {(_SEC.pc_on_walk(s) or [None])[0] for xs in _steps_of.values() for s in xs} - {None}
_no_center = sorted(t for t in _pc_towns if not _has_center(t))
check("every town the walk is given a PC in has a Pokémon Center in the decompilation",
      len(_pc_towns) >= 8 and not _no_center and _has_center("ViridianCity") and not _has_center("PalletTown")
      and not _SEC.pc_on_walk({"fly": "PalletTown", "path": [["PalletTown", 0, 0]], "map": "PalletTown"}),
      f"{_no_center} of {sorted(_pc_towns)}")
# The seat rule on every stretch between two PCs of every run, whether or not a catch
# there fetches anyone (at honest odds few do): the one inhand.Hand.seat would leave in
# the PC is nobody the stretch wants, and in a core run nobody at all where a trainer is met.
_seat_bad, _seat_seen = [], 0
for run, rows in _packed.items():
    _inhand = _BALLS.hand(_routej, secs[run])
    for stg, row in rows.items():
        _pcs = [j for j, s in enumerate(_steps_of[int(stg)]) if _SEC.pc_on_walk(s)]
        _stops_here = _stops_of(int(stg), row)
        for _p, _q in zip(_pcs, _pcs[1:] + [len(_steps_of[int(stg)])]):
            _named = {_pool[x] for l in row.get("cb", []) if _p <= _stops_here.index(l[0]) < _q
                      for x in (l[8], l[12], l[20][6][0] if l[20][6] else -1) if x != -1}
            _left = _inhand.seat(int(stg), _p, _q, _named)
            if not _left: continue
            _seat_seen += 1
            if (C.line_root(_names[_left]) in _wanted_between(run, stg, _p, _q)
                    or (run.startswith("core") and any(s["kind"] == "trainer" for s in _steps_of[int(stg)][_p:_q]))):
                _seat_bad.append((run, stg, _p, _q, _left))
# One of a core six that sits out for a bird's catcher (`bw`, inhand.Hand.bench). Worked out from
# the page's rows and the published run: it goes in the PC and comes out at PCs the walk passes,
# by lines of the page (`bx`) that the played run above follows; nothing between wants it; the
# fights it is missing from are exactly the ones between; and the experience it misses is replayed
# to the League: nobody is shown at a level that would not be reached, and nobody is sent into a
# fight below the level the fight was simulated at.
_bench_bad, _bench_seen, _bench_swaps = [], 0, []
for run, rows in _packed.items():
    if not any(row.get("bw") for row in rows.values()): continue
    if not run.startswith("core"): _bench_bad.append((run, "not a core run")); continue
    _short = {}                                    # line root -> experience it is behind the run's own
    _begun = False
    for stg in sorted(rows, key=int):
        row, _sec, _bw = rows[stg], secs[run][stg], rows[stg].get("bw", [])
        if not (_bw or _begun): continue
        _begun = True
        _steps, _at = _steps_of[int(stg)], _stops_of(int(stg), row)
        _gone = []                                 # (line root, name, first step without it, step it is back at)
        for _o, _b, _w, _c in _bw:
            _bench_seen += 1
            _p, _q, _n = _at.index(_o), _at.index(_b), _pool[_w]
            _r = C.line_root(_names[_n])
            _bench_swaps.append((run, stg, _n))
            for _k, _x, _y in ((_p, _w, _c), (_q, _c, _w)):
                _pc = _SEC.pc_on_walk(_steps[_k])
                # (one a trade's visit put away before it is in the PC already, and stays there)
                _there = _k == _p and _r not in _held_by[run][int(stg)][_p][0]
                if not _pc or not any(b[0] == _at[_k] and b[1] == _pc[0] and (_there or _x in b[2]) and _y in [i[0] for i in b[3]]
                                      for b in row.get("bx", [])):
                    _bench_bad.append((run, stg, _n, "no line at the PC of step", _k))
            _h = _held_by[run][int(stg)]
            if any(_r in _h[j][0] for j in range(_p + 1, _q + 1)) or _r not in _h[_q + 1][0]:
                _bench_bad.append((run, stg, _n, "not away just between the two"))
            if _r in _wanted_between(run, stg, _p, _q): _bench_bad.append((run, stg, _n, "wanted between"))
            _gone.append((_r, _n, _p, _q))
        _ap = _sec["approach"]
        _own, _less = _K.CoreLedger(list(_ap["exp"])), _K.CoreLedger(list(_ap["exp"]))
        # (the order of the six breaks a tie for the next level, as in core.CoreLedger)
        _own.targets = _less.targets = [C.line_root(t) for t in CORE_TEAMS[run]]
        _own.exp, _own.pool, _less.pool = dict(_ap["exp"]), _ap["pool"], _ap["pool"] - _short.get("pool", 0.0)
        _less.exp = {r: x - _short.get(r, 0.0) for r, x in _ap["exp"].items()}
        _here = {t["name"]: C.line_root(t["species"]) for t in _sec["team"] if C.line_root(t["species"]) in _own.targets}
        _shown = {l[1]: {_pool[n]: lv for n, lv in l[8]} for L in row["legs"] for l in L["log"] if l[8]}
        _where = {_SEC.R.battle_key(s["enc"].split(":")[-1]): i for i, s in enumerate(_steps) if s.get("enc")}
        for l in _sec["log"]:
            if "levels" not in l: continue
            _i, _lv = _where.get(_SEC.R.battle_key(l["id"].split(":")[-1])), _shown[l["id"]]
            _away = {n for _r, n, _p, _q in _gone if _i is None or _p <= _i < _q}
            if set(_lv) != set(l["levels"]) - _away: _bench_bad.append((run, stg, l["enc"], "who is there"))
            for b in _sec.get("training", []):
                if b.get("before") == l["id"]:
                    if b["name"] in _away: _bench_bad.append((run, stg, l["enc"], b["name"], "ground up while in the PC"))
                    # (a helper outside the six has no place in their ledger)
                    for _led in (_own, _less) if b["name"] in _here else (): _led.raise_to(_here[b["name"]], b["to"])
            for n, lv in _lv.items():
                if _less.level(_here[n]) < lv: _bench_bad.append((run, stg, l["enc"], n, "shown above the level it reaches", lv))
                if lv < l["levels"][n] and n in {x.get("by") for x in l["steps"]}:
                    _bench_bad.append((run, stg, l["enc"], n, "fights below the level simulated", lv, l["levels"][n]))
            for _sp, _xp in _K.fight_xp(l, {t["species"] for t in _sec["team"] if t["name"] in _here}, av).items():
                _own.earn(C.line_root(_sp), _xp)
                # (in the PC it earns nothing, even with the Exp. Share on it)
                if E.SPECIES[_sp]["name"] in _lv: _less.earn(C.line_root(_sp), _xp)
        _short = {r: x - _less.exp[r] for r, x in _own.exp.items()}
        _short["pool"] = _own.pool - _less.pool
check("one of a core six that sits out for a bird goes in the PC and comes back at the ones the page names, nothing between needs it, and no fight is lower for the experience it missed",
      not _bench_bad and (_bench_seen > 0 or not _core_built), f"{_bench_seen} seen, {len(_bench_bad)}: {_bench_bad[:4]}")
check("the Pokémon a fetch would leave in the PC is one no fight, wild lead, field move or catch line wants before the next PC",
      _seat_seen > 0 and not _seat_bad, f"{len(_seat_bad)}: {_seat_bad[:4]}")
check("a wild Pokémon that can end the battle is thrown at at once, and one that heals is weakened only by a line that says to do it again, with no status beside it",
      _cb_seen > 0 and not _wild_bad, f"{len(_wild_bad)}: {_wild_bad[:4]}")
check("a status move is used in an order that can work: no sleep before another's hits, none after a hit that leaves a status, and its user moves first only where the line says so",
      _order_seen > 0 and not _stand_bad, f"{_order_seen} seen, {len(_stand_bad)}: {_stand_bad[:4]}")
# Whether a run's status user also makes the hits hangs on who it has along (no FireRed run
# does), so one made-up party of one is always played out as well, the same way.
_solo_toy = 0
for _wild in ("SPECIES_ARTICUNO", "SPECIES_MOLTRES"):
    _one = _mk("SPECIES_RAICHU", 60, ["MOVE_THUNDER_WAVE", "MOVE_QUICK_ATTACK", "MOVE_SLAM"])
    _plan = _WEAKEN.advise(_wild, ((50, 1.0),), [_one], "Poke")
    if not (_plan["by"] and _plan["by"] == _plan["statusBy"]): continue
    _solo_toy += 1
    _as = lambda move: (_one["species"], _one["level"], _one["moves"], move)
    _th, _tu, _fa, _, _uses = _played_out([(*_as(_mv_const[x["move"]]), x["until"], _one["name"]) for x in _plan["steps"]],
                                          (*_as("MOVE_THUNDER_WAVE"), "paralysis", True, _plan["hitsFirst"]), True, _wild, 50, 0, "Poke", 4 * _TRIALS)
    if abs(_th - _plan["throws"]["Poke"]) > _NEAR * _plan["throws"]["Poke"] + _FLOOR or abs(_tu - _plan["turns"]) > 0.06 * _plan["turns"] + 0.4 \
            or abs(_fa - _plan["faint"]) > 0.04:
        _sleep_bad.append(("made up", _wild, f"line {_plan['throws']['Poke']:.2f} throws {_plan['turns']:.1f} turns {_plan['faint']:.2f} faint; "
                           f"played out {_th:.2f} {_tu:.1f} {_fa:.2f}"))
check("a catch line's throws, turns and the chances its status user and whoever hits faint are what the battle played out gives, at every level it turns up at",
      _replayed > 0 and _levels_seen > 0 and _solo_toy > 0 and (_solo_seen > 0 or "a status user that hits" not in _REAL_CASES) and not _sleep_bad,
      f"{_replayed} replayed ({_levels_seen} over several levels, {_solo_seen} with the status user hitting, and {_solo_toy} made up), {len(_sleep_bad)}: {_sleep_bad[:4]}; "
      f"largest gap {max(_gaps)[0]:.1%} of the throws ({max(_gaps)[2:]}), {max(_ko_gaps, default=0):.5f} on a knock-out" if _gaps else "none replayed")
# On the solved runs this one passes with nothing to check: no run raises a catcher (the
# grind seldom pays; the message says how many do). The toy after it is what holds the
# rule: one candidate per level, the grind's time, said once.
check("a catcher that is raised for a catch has its grind said on the first line that fetches it, and only there",
      all(said[0] and not any(said[1:]) for said in _grinds.values()),
      f"{len(_grinds)} raised; {[k for k, said in _grinds.items() if not said[0] or any(said[1:])][:4]}")
# The rule on its own. A Butterfree caught at Lv 10 knows no status move; raised it learns
# Poison Powder (13), Stun Spore (14) and Sleep Powder (15): one candidate per status
# move's level, with every move it had and learnt on the way (more than it holds: `keep`)
# and the grind simulator's time. And of two lines that fetch one raised catcher, only
# the first says its grind (balls._seats).
import inhand as _INH
# A catcher evolved for the Pokédex, on a made-up run. A version's real runs may fetch
# none that waits for a stone or holds more than four moves: FireRed has no Bellsprout,
# and its catcher is Arbok (Ekans's Glare at 20, evolved at 22: four moves, no stone),
# with a Parasect or a Vileplume whose stone the page had a section earlier. A
# Bellsprout caught at Lv 12-14, levelled to 21 into Weepinbell in section 13, with the
# Leaf Stone in hand in section 22 (the solve lists that evolution in 15; the page moves
# it, stones.dex_rows). In sections 14-21 the PC holds a Weepinbell Lv 21, in 22 nobody
# can say, from 23 a Victreebel; by then it has learnt six moves, so the line must say
# which to keep, and the row's note must name the move.
_toy_hand = object.__new__(_INH.Hand)
_toy_hand.caught = {"Bellsprout": [(5, 0, 12, 14)]}
_toy_hand.order = [5, 13, 15, 18, 22, 23]
_toy_hand.dex = {13: [{"from": "Bellsprout", "to": "Weepinbell", "how": "level it to 21"}],
                 22: [{"from": "Weepinbell", "to": "Victreebel", "how": "use the Leaf Stone found at Safari Zone East"}]}
_toy_de = {st: [(r["from"], r["to"], r["how"]) for r in rs] for st, rs in _toy_hand.dex.items()}
_toy_raw = {13: _toy_de[13], 15: _toy_de[22]}          # where the solve lists them
_at18, _at13, _at22, _at23 = (_toy_hand._dex_form("Bellsprout", st) for st in (18, 13, 22, 23))
_toy_own, _toy_lv = _pc_moves("Bellsprout", "Weepinbell", [12, 13, 14], _toy_de, _toy_hand.order, 18)
check("a catcher evolved for the Pokédex is in the form the page's rows give it: Weepinbell until the section after the stone's, nobody in the section that evolves it, and not what the solve's own rows would say",
      _at18 and _at18[:3] == ("SPECIES_WEEPINBELL", 21, True) and _at13 is None and _at22 is None
      and _at23 and _at23[0] == "SPECIES_VICTREEBEL" and _at23[1] == 21
      and not _evolved_on("Weepinbell", _toy_de, _toy_hand.order, 18) and _evolved_on("Weepinbell", _toy_de, _toy_hand.order, 22)
      and _evolved_on("Weepinbell", _toy_raw, _toy_hand.order, 18),
      f"18: {_at18 and _at18[:3]}, 13: {_at13}, 22: {_at22}, 23: {_at23 and _at23[:3]}")
check("a catcher that learnt more moves than it holds on the way is told which to keep: its moves are the wild set and its own forms' lists, and the row's note names the move",
      _at18 and list(dict.fromkeys(_toy_own)) == _at18[3] and _toy_lv == 21 and len(_at18[3]) > _INH.MOVE_SLOTS
      and {"MOVE_STUN_SPORE", "MOVE_SLEEP_POWDER"} <= set(_at18[3])
      and _says_keep("Stun Spore", [None, "Keep Stun Spore when it asks which move to forget: the guide catches Snorlax with it."])
      and not _says_keep("Sleep Powder", [None, "Keep Stun Spore when it asks which move to forget: the guide catches Snorlax with it."]),
      f"{_at18 and [E.MOVES[m]['name'] for m in _at18[3]]} | {[E.MOVES[m]['name'] for m in dict.fromkeys(_toy_own)]} at Lv {_toy_lv}")
_bf = {"species": "SPECIES_BUTTERFREE", "name": "Butterfree", "level": 10, "top": 10,
       "moves": list(E.default_moveset("SPECIES_BUTTERFREE", 10))}
_up_to = _INH.Hand._raise_to(None, _bf)
_want_up = [(l, mv) for l, mv in E.LEVELUP["SPECIES_BUTTERFREE"] if l > 10 and E.MOVES[mv]["effect"] in _WEAKEN.STATUS]
class _AnySeat:
    def seat(self, *a): return None
_two_lines = [[("Articuno", {"by": None, "statusBy": "Butterfree", "then": None,
                             "fetch": {"name": "Butterfree", "step": 0, "until": 9, "grind": [10, 14, 800.0]}})] for _ in range(2)]
_said_once = _BALLS._seats([(25, 1, {}), (25, 2, {})], _two_lines, {}, _AnySeat())
check("the catcher's raise on its own: one candidate per level a status move is learnt at, knowing what it had and learnt, with the grind's time, said once",
      len(_want_up) >= 2 and [(m["level"], m["grind"][:2]) for m in _up_to] == [(l, (10, l)) for l, _ in _want_up]
      and all(mv in m["moves"] and set(_bf["moves"]) <= set(m["moves"]) and m["keep"] == (len(m["moves"]) > 4)
              and abs(m["grind"][2] - TC.grind_seconds("SPECIES_BUTTERFREE", 10, l)) < 1e-6 for m, (l, mv) in zip(_up_to, _want_up))
      and [bool(row[0][1]["fetch"]["grind"]) for row in _said_once] == [True, False],
      str([(m["level"], m["moves"], m["keep"]) for m in _up_to]))
# The one more a run catches for an in-game trade (`tc`, spares.py) is thrown at like any
# other catch: each `tc` line has a catch of its own in that run's plan, with balls in the
# bag for it. Only a run that keeps the line the trade asks for catches one more, so the
# plan throws for it in those runs and no others, at the last stop that has it.
_tc_seen, _tc_bad, _tc_extra = 0, [], []
_gives = [(st, i, _SP.GIVE.search(x["what"])[1]) for st, xs in _steps_of.items() for i, x in enumerate(xs)
          if _SP.GIVE.search(x["what"])]
_srcs = collections.Counter(a for st, i, n in _gives if (a := _SP.trade_source(_steps_of, _names, st, i, n))
                            and not _steps_of[a[0]][a[1]]["map"].startswith("SafariZone"))
for run, rows in _packed.items():
    _trade_balls = collections.Counter((c["stage"], c["step"], c["species"]) for c in _ball_plans[run]["catches"] if c.get("trade"))
    # the trade's own catch: the Pokédex's one of the same species at the stop may wait for a ball
    _short_at = {(c["stage"], c["step"], c["species"]) for c in _ball_plans[run]["catches"] if c.get("trade") and c["missing"]}
    _mine = collections.Counter()
    for stg, row in rows.items():
        for _stop, _name, *_ in row.get("tc", []):
            _i = _stops_of(int(stg), row).index(_stop)
            _tc_seen += 1
            if _steps_of[int(stg)][_i]["map"].startswith("SafariZone"): continue    # Safari Balls
            _key = (int(stg), _i, _pool[_name])
            _mine[_key] += 1
            if _mine[_key] > _trade_balls[_key] or _key in _short_at: _tc_bad.append((run, *_key))
    if _trade_balls - _srcs or _mine != _trade_balls: _tc_extra.append((run, dict(_trade_balls - _srcs), dict(_trade_balls - _mine)))
check("every catch made for an in-game trade has its Poké Balls in the plan",
      _tc_seen > 0 and not _tc_bad, f"{len(_tc_bad)}: {_tc_bad[:4]}")
check("the ball plan throws once more for an in-game trade only in the runs that catch one more, at the last stop that has what it asks for",
      _gives and not _tc_extra and all(a[:2] < (st, i) for st, i, n in _gives
                                       if (a := _SP.trade_source(_steps_of, _names, st, i, n))),
      str(_tc_extra[:4]))
# An in-game trade takes the species it names (src/data/ingame_trades.h), and some name an
# evolved form. The page once said only "evolve it into Nidorina": the second Nidoran's
# levels were in no bill, nor was the second Thunder Stone of a run that keeps its own
# Raichu (issue #180). Each one handed over in another form than it is caught or stored in
# has its way there billed by the trade's section: the Pokédex's own one by its evolution
# row, a spare caught for the trade by a `te` row (trade_evos.py) with the levels to the
# game's own evolution level, their grind, and a stone no other evolution has: one the
# route found in an earlier section and the parties left over, or one more it buys.
_PRE_EVO = {ev["to"]: (frm, ev) for frm, evs in E.EVOS.items() for ev in evs}
def _evo_path(caught, asked):
    out = []
    while asked != caught and asked in _PRE_EVO:
        asked, ev = _PRE_EVO[asked]
        out.insert(0, ev)
    return out if asked == caught else []
_te_bad = []
for _k, _run in _packed.items():
    _tcs = {tuple(t[4:6]): (int(s), t) for s, row in _run.items() for t in row.get("tc", [])}
    _tes = {(int(s), t[0]): t for s, row in _run.items() for t in row.get("te", [])}
    _asked = {tuple(t[3:5]): (_pool[t[0]], _pool[t[1]]) for row in _run.values()
              for b in row.get("bx", []) for t in (b[5] if len(b) > 5 else [])}
    _asked.update({trade: (_pool[t[1]], _pool[t[2]]) for trade, (_, t) in _tcs.items()})
    # the found stones the parties leave over, counted as the stone guard above does
    _first, _over = {}, {i: list(got) for i, got in _stone_at.items()}
    for _st in sorted((int(s) for s, sec in secs[_k].items() if sec), reverse=True):
        _first.update({t["species"]: _st for t in secs[_k][str(_st)]["team"] if t["species"] in _needs})
    for _sp, _st in sorted(_first.items(), key=lambda x: (x[1], x[0])):
        _ready = [g for g in _over[_needs[_sp][1]] if g[0] < _st]
        if _ready: _over[_needs[_sp][1]].remove(_ready[0])
    _bought = [(b["stage"], b["what"], *b["teaches"]) for b in _trade_stonebuys.get(_k, [])]
    for _trade, (_have, _give) in sorted(_asked.items()):
        _te = _tes.pop(_trade, None)
        if _have == _give or _trade not in _tcs:
            _dex = any(_pool[r[1]] == _give and int(s) <= _trade[0] for s, row in _run.items() for r in row["de"])
            if _te or not (_have == _give or _dex): _te_bad.append((_k, _trade, _have, _give, "no evolution row"))
            continue
        _path = _evo_path(_names[_have], _names[_give])
        _lv = [ev["param"] for ev in _path if ev["method"] == "LEVEL"]
        _item = [ev["param"] for ev in _path if ev["method"] == "ITEM"]
        if not _te or not _path or len(_lv) + len(_item) != len(_path) or len(_item) > 1 \
                or (_pool[_te[1]], _pool[_te[2]]) != (_have, _give) or (_tcs[_trade][0], _tcs[_trade][1][0]) >= _trade:
            _te_bad.append((_k, _trade, _have, _give, "no bill")); continue
        _, _, _, _from, _to, _turns, _sec, _areas, _stone, _found = _te
        if (_to < max(_lv) or _to <= _from or _turns <= 0 or _sec <= 0 or not _areas) if _lv else _to:
            _te_bad.append((_k, _trade, _have, _give, "levels", _te[3:8]))
        if [E.ITEMS[i]["name"] for i in _item] != ([_pool[_stone]] if _stone else []):
            _te_bad.append((_k, _trade, _have, _give, "stone"))
        elif _item and _found:
            _mine = next((g for g in _over[_item[0]] if g[0] < _trade[0] and _BG.pretty_location(g[1]) == _pool[_found]), None)
            if _mine: _over[_item[0]].remove(_mine)
            else: _te_bad.append((_k, _trade, _have, _give, "that stone is spoken for, or not found yet"))
        elif _item:
            if (_trade[0], _pool[_stone], _give) in _bought: _bought.remove((_trade[0], _pool[_stone], _give))
            else: _te_bad.append((_k, _trade, _have, _give, "stone not bought"))
    if _tes or _bought: _te_bad.append((_k, "a bill for no trade", sorted(_tes), _bought))
check("each evolved trade spare has a billed path to its form before the trade stop",
      not _te_bad, f"{len(_te_bad)}: {_te_bad[:4]}")
# the rule on its own: caught at or past the level it evolves a level later, at the game's
# level and not the timing plan's, and a stone evolution asks for the stone and no levels
import trade_evos as _TE
_te_rule = [(b["from"], b["to"], b["turns"] > 0, b["stones"]) for b in (
    _TE.bill("SPECIES_NIDORAN_F", "SPECIES_NIDORINA", 7), _TE.bill("SPECIES_SLOWPOKE", "SPECIES_SLOWBRO", 40),
    _TE.bill("SPECIES_PIKACHU", "SPECIES_RAICHU", 5), _TE.bill("SPECIES_RAICHU", "SPECIES_RAICHU", 5))]
check("a trade spare's bill is the levels to its evolution, or its stone",
      _te_rule == [(7, 16, True, []), (40, 41, True, []), (5, 0, False, ["ITEM_THUNDER_STONE"]), (5, 0, False, [])],
      str(_te_rule))
# Nothing is bought to fill a slot: a section that teaches a shop TM throws the move. At
# the League a backup that the real-roll replays throw counts, since they set its level.
_idle_buys = []
for run, per in secs.items():
    _bought, _had = _bill_of(per), {}
    for st in sorted(int(k) for k, sec in per.items() if sec):
        # a move the battle log has the Pokemon pick is one the guide shows it throwing, even
        # where it faints before it acts and spends no PP (sections.logged_moves): a Fearow
        # sent in against Giovanni's Kangaskhan picked Hyper Beam and went down first
        _picks = {(s.get("bySpecies"), s.get("move")) for e in per[str(st)]["log"] for s in e["steps"]}
        for t in per[str(st)]["team"]:
            root = C.line_root(t["species"])
            _idle_buys += [(run, st, t["name"], mv["name"]) for mv in t["moves"]
                           if mv["name"] not in _had.get(root, ()) and mv["src"].startswith("TM")
                           and _bought[(st, mv["name"])] and not mv["used"]
                           and (t["species"], mv["name"]) not in _picks
                           and not (st == _SEC.TAC.LEAGUE_STAGE
                                    and mv.get("replayUse"))]
            _had[root] = {mv["name"] for mv in t["moves"]}
check("no shop TM is bought for a Pokemon that never uses it in that section",
      not _idle_buys, f"{len(_idle_buys)}: {_idle_buys[:4]}")
# The money reaches every copy (budget.py): what place_purchases skips, or lists as
# optional, is a move the plan shows and the player can't have.
_unpaid = [(run, b["what"], b["teaches"], b["stage"])
           for keys in (("tmBuys", "coreBuys"), ("stoneBuys", "coreStoneBuys"))
           for run, rows in _per_run(*keys).items() for b in rows if any(x[-1] != EC.BUY for x in b["at"])]
check("every shop TM and stone a run uses is paid for by what it has earned by then",
      not _unpaid, f"{len(_unpaid)}: {_unpaid[:4]}")
# A fight the money costs a run (budget.py marks the section budgetLost) is one no copy
# could have won back: each shop copy its unbudgeted solve fought that section with,
# priced after everything the run does buy, is one the money doesn't reach.
_eco_sup = EC._tm_supply(json.load(open(f"{OUT}/tmSupply.json")))
def _bought_back(run, starter, six=()):
    """The copies marked budgetLost that `run`'s leftover money does reach."""
    out = []
    for st, sec in run.items():
        for c in (sec or {}).get("budgetLost", []):
            row = {"what": E.MOVES[c["move"]]["name"], "stage": int(st),
                   "rank": [(EC.UNUSED - 1, 1)], "yen": c["yen"]}
            EC.place_purchases(EC.stone_ledger(run, _routej), EC.tm_ledger(run, _eco_sup, six)[0] + [row],
                               _routej, EC.earned(graph, _routej, starter, run), run)
            at = row["at"][0]
            if at[-1] == EC.BUY:
                out.append((int(st), f"{E.SPECIES[c['line']]['name']} {row['what']}",
                            f"¥{at[4]:,} left after it at {tuple(at[:2])}"))
    return out
_lost_buyable = []
for _k, _run in secs.items():
    _m = _k.split("/")
    _six = _core_raw[_m[1]][_m[2]][int(_m[0][4:])]["team"] if _k.startswith("core") else ()
    _lost_buyable += [(_k, *x) for x in _bought_back(_run, _m[-1], _six)]
check("every fight the money costs a run is one no copy it skipped could have won back",
      not _lost_buyable, f"{len(_lost_buyable)}: {_lost_buyable[:4]}")
# No real run loses a fight to money, so the guard and budget.py's rescue are tried on
# made-up runs, priced on the real route. `_toy_run` is a solver that knows one thing: a
# line throws its TM wherever optimize.STORE has a copy for it by then, and the fight that
# needs one is lost without it.
import budget as _BUD, contextlib, io, tms as _TM
def _toy_run(plan, needs):
    """{section: solved}: `plan` is {section: [(species, TM move, uses)]}, and `needs`
    the (section, species) whose fight only that TM wins."""
    run = {}
    for st, sent in plan.items():
        sec = run[st] = {"level": 40, "unanswered": 0, "turns": 1.0, "log": [], "hms": [], "team": []}
        for sp, mv, used in sent:
            line = C.line_root(sp)
            has = _O.STORE is None or any(s <= st for s in _O.STORE.get((line, mv), ()))
            sec["unanswered"] += not has and (st, sp) == needs
            sec["team"].append({"species": sp, "name": E.SPECIES[sp]["name"], "level": 40, "moves": [
                {"name": E.MOVES[mv if has else "MOVE_TACKLE"]["name"], "src": "TM" if has else "start", "used": used}]})
    return run
def _settled(plan, needs):
    """(the run budget.settle ends with, what it printed)."""
    with contextlib.redirect_stdout(io.StringIO()) as said:
        run = _BUD.settle(lambda: _toy_run(plan, needs), "toy", "Squirtle")
    return run, said.getvalue()
def _unbought(plan, needs):
    """The same run with no shop TM in it, its lost fight marked as settle marks one."""
    _O.set_store({})
    lost = _toy_run(plan, needs)
    _O.set_store(None)
    won = _toy_run(plan, needs)
    for st in _BUD.newly_lost(won, lost):
        lost[st]["budgetLost"] = [dict(zip(("line", "move", "yen"), c)) for c in _BUD.cut_used(won, lost, st)]
    return lost
def _keyed(run): return {str(st): sec for st, sec in run.items()}      # as sections.json has it
_SEC.set_repeatable(_TM.extract())
_BUD.bind(_SEC, graph, _routej, av, _TM.extract())
# The toys run on the route's real money with no Poké Ball bill: a made-up run has no
# party to weaken a catch with, so its balls would be priced at full HP and take the money
# the toys are about. What the balls hold back from a real run is guarded above
# (economy.held is the plan's own buys).
_real_held, EC.held = EC.held, lambda *a: []
# two lines that evolve without a stone: the money in these toys is the TMs' alone
_LAX, _MAGN = "SPECIES_SNORLAX", "SPECIES_MAGNETON"
# by section 16 the route has earned one ¥80,000 Game Corner TM (about ¥100,000), not two
_one = {16: [(_LAX, "MOVE_ICE_BEAM", 1)]}
_lost_one = _unbought(_one, (16, _LAX))
check("budget.py marks a fight lost to money with the copy that won it unbudgeted",
      _lost_one[16].get("budgetLost")
      == [{"line": C.line_root(_LAX), "move": "MOVE_ICE_BEAM", "yen": _eco_sup["Ice Beam"]["yen"]}],
      str(_lost_one[16].get("budgetLost")))
_spent = _keyed(_lost_one)
_spent["16"] = {**_spent["16"], "team": _spent["16"]["team"] + _toy_run({16: [(_MAGN, "MOVE_THUNDERBOLT", 9)]}, None)[16]["team"]}
check("the money-cost guard fails a run that could have bought the copy back, and no other",
      [x[:2] for x in _bought_back(_keyed(_lost_one), "Squirtle")] == [(16, "Snorlax Ice Beam")]
      and not _bought_back(_spent, "Squirtle"), str(_bought_back(_spent, "Squirtle")))
# Magneton's Thunderbolt is thrown more, so the ranking pays for it first and Snorlax loses
# its fight. The rescue pays for Ice Beam first and lets Thunderbolt wait for the money.
_two = {16: [(_LAX, "MOVE_ICE_BEAM", 1), (_MAGN, "MOVE_THUNDERBOLT", 9)], 26: [(_MAGN, "MOVE_THUNDERBOLT", 9)]}
_won, _said = _settled(_two, (16, _LAX))
check("the budget rescue wins back a fight by paying for its copy first",
      " 1 rescue(s), 0 section(s) lost to money" in _said and not _won[16]["unanswered"]
      and [m["moves"][0]["name"] for st in _two for m in _won[st]["team"]] == ["Ice Beam", "Tackle", "Thunderbolt"],
      _said.strip())
# A stone comes before the rescue's copy too. Section 16 has the money for Ice Beam but not
# with Jolteon's Thunderstone (¥2,100) bought first, so paying for Ice Beam first can't win
# the fight back: the try is dropped with the stone bought, where it once took the stone's
# money and stopped the build. That takes money in hand within a stone of the TM's price, so
# the toy's bag holds back what the route has earned past it (the route's income moves:
# #243 put the Copycat's Nugget after section 16). The check below says it came out so.
_JOLT, _stone_yen = "SPECIES_JOLTEON", E.ITEMS["ITEM_THUNDER_STONE"]["price"]
_stone = {16: [(_LAX, "MOVE_ICE_BEAM", 1), (_JOLT, "MOVE_THUNDERBOLT", 9)], 26: [(_JOLT, "MOVE_THUNDERBOLT", 9)]}
_in_hand16 = lambda: _CEL.buying_point(_routej, 16, EC.earned(graph, _routej, "Squirtle", {}))[1]
_past = _in_hand16() - _eco_sup["Ice Beam"]["yen"] - _stone_yen // 2
EC.held = lambda *a: [(16, 0, _past)]
_at16 = _in_hand16()
check("the stone toy's premise: section 16 can pay for Ice Beam, and not after a Thunderstone",
      _past >= 0 and _at16 - _stone_yen < _eco_sup["Ice Beam"]["yen"] <= _at16, f"¥{_at16:,} in hand")
try:
    _won, _said = _settled(_stone, (16, _LAX))
except SystemExit as _e:
    _won, _said = None, str(_e)
_stone_rows = EC.bills(graph, _routej, _eco_sup, "Squirtle", _keyed(_won))[0] if _won else []
check("a budget rescue never takes the money of an evolution stone",
      " rescue(s), 1 section(s) lost to money" in _said and _won[16]["unanswered"] == 1
      and [(r["what"], [a[-1] for a in r["at"]]) for r in _stone_rows] == [("Thunderstone", [EC.BUY])]
      and not _bought_back(_keyed(_won), "Squirtle"),
      f"{_said.strip()} {[(r['what'], r['at']) for r in _stone_rows]}")
EC.held = lambda *a: []
# Shadow Ball costs ¥90,000 and section 15 comes before that is earned: no rescue can help
_won, _said = _settled({15: [(_LAX, "MOVE_SHADOW_BALL", 1)]}, (15, _LAX))
check("a fight no money could win back stays marked, and passes the money-cost guard",
      " 1 rescue(s), 1 section(s) lost to money" in _said and _won[15]["unanswered"] == 1
      and [c["move"] for c in _won[15].get("budgetLost", [])] == ["MOVE_SHADOW_BALL"]
      and not _bought_back(_keyed(_won), "Squirtle"), _said.strip())
_SEC.set_repeatable({})        # the guards below read the modules as a fresh import leaves them
EC.held = _real_held
# The rules on their own: evolving keeps a move, dropping it costs a copy to get it
# back, and Dig is free once (Cerulean) and bought after that.
def _toy(*rows):
    per = {}
    for st, sp, *mvs in rows:
        per.setdefault(str(st), {"team": []})["team"].append(
            {"species": "SPECIES_" + sp, "moves": [{"name": n, "src": "TM"} for n in mvs]})
    return [(b["stage"], b["what"], b["count"])
            for b in EC.tm_ledger(per, EC._tm_supply(_TM.extract()))[0]]
check("a TM move is billed once through evolution and again when re-taught",
      _toy((16, "CHARMELEON", "Iron Tail"), (17, "CHARIZARD", "Iron Tail")) == [(16, "Iron Tail", 1)]
      and _toy((16, "SNORLAX", "Ice Beam"), (17, "SNORLAX", "Shadow Ball"), (18, "SNORLAX", "Ice Beam"))
      == [(16, "Ice Beam", 1), (17, "Shadow Ball", 1), (18, "Ice Beam", 1)]
      and _toy((16, "DUGTRIO", "Dig"), (17, "NIDOKING", "Dig")) == [(17, "Dig", 1)])
# A row the money covers in part is split in the order of `teaches`: one of the chosen
# six before a helper, then whoever uses the move most, and last whoever never does.
_six_first = {str(st): {"team": [{"species": "SPECIES_" + sp, "moves": [{"name": "Iron Tail", "src": "TM", "used": u}]}
                                 for sp, u in sent]}
              for st, sent in ((16, (("RATICATE", 1), ("WARTORTLE", 1), ("PIKACHU", 0))), (17, (("RATICATE", 1), ("WARTORTLE", 0))))}
check("a TM bought for several goes to the chosen six first, then to who uses it most",
      [EC.tm_ledger(_six_first, EC._tm_supply(_TM.extract()), six)[0][0]["teaches"]
       for six in (("SPECIES_BLASTOISE",), ("SPECIES_RATICATE",), ("SPECIES_RAICHU",))]
      == [["Wartortle", "Raticate", "Pikachu"]] + [["Raticate", "Wartortle", "Pikachu"]] * 2)
# Anything in this version's wild tables is caught, not bought: no prize Pokémon on
# the shopping list, and none whose only source is the prize desk, may be wild.
_wild_now = P.wild_availability()
_bought_wild = sorted(sp for sp in {*EC.GC_MON_COINS, *(s for s, r in av.items() if r["kind"] == "prize")}
                      if sp in _wild_now)
check("no Pokemon the run could catch is treated as a must-buy prize",
      not _bought_wild, str(_bought_wild))
# Porygon waits until after the League: listed on its own, in no bill, and suggested
# by no bench, encounter or one-pick list before then (and by no party).
_late = {E.SPECIES[sp]["name"] for sp in EC.ENDGAME_ONLY}
_late_seen = [("bench", k, st) for k, per in
              [*_pl["sections"].items(), *(("core", {f"{s}{i}": o["s"] for s, os_ in by.items()
                                                     for i, o in enumerate(os_)})
                                           for by in _pl.get("coreOptions", {}).values())]
              for run in per.values() for st, sec in run.items()
              for b in sec["bench"] if _pool[b[0]] in _late and int(st) <= 32]
_late_seen += [("encounter", e["id"]) for e in _pl["encounters"] if e["st"] <= 32
               and any(_pool[r[0]] in _late for r in
                       e.get("team", []) + [b for c in e.get("cnt", []) for b in c[5]])]
_late_seen += [("choice", c["id"]) for cs in _pl["choices"].values() for c in cs
               if c["best"] in _late or any(r["name"] in _late for r in c["rows"])]
_late_seen += [("party", k, st) for k, per in secs.items() for st, sec in per.items()
               if sec and int(st) <= 32 and any(t["name"] in _late for t in sec["team"])]
check("Porygon is an endgame purchase, suggested nowhere before the League",
      _late == {"Porygon"} == {p["what"] for p in _econ["endgame"]}
      and all(p["stage"] > 32 for p in _econ["endgame"]) and not _late_seen, str(_late_seen[:4]))

# ------------------------------------------------------------------ danger radar
# Every fight step carries a risk reading (worst single hit as % of the mon's HP,
# whether that hit can one-shot it, whether it faints). These drive the app's
# danger badges, so each reading must be internally consistent, and each leg's
# tier must match the per-step signals it claims to summarize — a silent
# packer/aggregator drift here would mislead the player about what's dangerous.
def _all_legs(pl):
    for _mode in pl.get("sections", {}).values():
        for _per_starter in _mode.values():
            for _sec in _per_starter.values():
                for _leg in _sec.get("legs", []):
                    yield _leg
# step_row indices (compact.py): hpLeft=8, worstTaken=14, ohkoRisk=15, faint=16.
_steps = [(s[14], s[15], s[16]) for leg in _all_legs(_pl)
          for lg in leg.get("log", []) for s in lg[4]]
# "Worst hit taken" is the foe's top roll against the member as fielded (sections.threat).
# Its cache once left the foe's stats out of the key, so a Koffing 26 took whichever
# trainer's Koffing was worked out first in that worker. Outside the League nothing is
# boosted, so each logged value must match a fresh calculation against that trainer's
# own Pokemon (one of them, where a party repeats a name and level).
_wt_memo, _wt_bad, _wt_n = {}, [], 0
for _wt_run, _wt_per in secs.items():
    for _wt_st, _wt_sec in _wt_per.items():
        if not _wt_sec or int(_wt_st) >= _SEC.TAC.LEAGUE_STAGE: continue
        _wt_lvs = {t["species"]: t["level"] for t in _wt_sec["team"]}
        for _wt_f in _wt_sec.get("log", []):
            if not _wt_f["id"].startswith("trainer:"): continue
            _wt_tc = _wt_f["id"][len("trainer:"):]
            for _wt_x in _wt_f["steps"]:
                _wt_sp, _wt_pl = _wt_x.get("bySpecies"), _wt_lvs.get(_wt_x.get("bySpecies"))
                if _wt_pl is None or "worstTaken" not in _wt_x: continue
                # a core member is fielded at the level it goes into THIS fight at
                _wt_pl = (_wt_f.get("levels") or {}).get(_wt_x["by"], _wt_pl)
                _wt_k = (_wt_tc, _wt_x["opp"], _wt_x["lvl"], _wt_sp, _wt_pl, int(_wt_st))
                if _wt_k not in _wt_memo:
                    _wt_pm, _wt_b, _wt_got = E.make_mon(_wt_sp, _wt_pl), _O.badges_for(int(_wt_st)), set()
                    for _wt_i in range(len(E.TRAINERS[_wt_tc]["party"])):
                        _wt_o = E.realize_trainer_mon(_wt_tc, _wt_i)
                        if (_wt_o["name"], _wt_o["level"]) != (_wt_x["opp"], _wt_x["lvl"]): continue
                        _wt_o2, _wt_p2 = E.with_entry_boosts(_wt_o, _wt_pm)
                        _wt_t = E.best_move(_wt_o2, _wt_p2, badges={"def": _wt_b["def"], "spdef": _wt_b["spdef"]},
                                         moves=_wt_o["moves"])
                        _wt_got.add(round(_wt_t["max"] / _wt_pm["stats"]["hp"] * 100) if _wt_t else 0)
                    _wt_memo[_wt_k] = _wt_got
                _wt_n += 1
                if _wt_x["worstTaken"] not in _wt_memo[_wt_k]:
                    _wt_bad.append((_wt_run, _wt_st, _wt_f["enc"], _wt_x["opp"], _wt_x["by"], _wt_x["worstTaken"], sorted(_wt_memo[_wt_k])))
check("every logged worst hit is the foe's own, as a fresh calculation gives it",
      _wt_n > 0 and not _wt_bad, f"{len(_wt_bad)} of {_wt_n}: {_wt_bad[:3]}")
# ... and the cache itself can't mix them up, in whichever order they come
_wt_twins = {}
for _wt_tc in E.TRAINERS:
    for _wt_i in range(len(E.TRAINERS[_wt_tc]["party"])):
        _wt_o = E.realize_trainer_mon(_wt_tc, _wt_i)
        _wt_twins.setdefault((_wt_o["species"], _wt_o["level"], tuple(_wt_o["moves"])), []).append(_wt_o)
_wt_twins = [g for g in _wt_twins.values() if len({tuple(sorted(o["stats"].items())) for o in g}) > 1]
_wt_pm, _wt_b, _wt_mixed = E.make_mon("SPECIES_SQUIRTLE", 30), _O.badges_for(15), 0
for _wt_g in _wt_twins:
    for _wt_order in (_wt_g, _wt_g[::-1]):
        _SEC._threat_cache.clear()
        for _wt_o in _wt_order:
            _wt_o2, _wt_p2 = E.with_entry_boosts(_wt_o, _wt_pm)
            _wt_t = E.best_move(_wt_o2, _wt_p2, badges={"def": _wt_b["def"], "spdef": _wt_b["spdef"]}, moves=_wt_o["moves"])
            _wt_mixed += (_wt_t["max"] if _wt_t else 0) != _SEC.threat(_wt_o, _wt_pm, _wt_b)["max"]
_SEC._threat_cache.clear()
check("the threat cache keeps trainer Pokemon with different stats apart",
      bool(_wt_twins) and not _wt_mixed, f"{_wt_mixed} wrong over {len(_wt_twins)} groups")
check("every fight step carries a consistent danger reading",
      all(o in (0, 1) and f in (0, 1) and w >= 0 and (o == 0 or w >= 100)
          for w, o, f in _steps),
      f"{sum(1 for w, o, f in _steps if o and w < 100)} OHKO flags under 100% of HP")

import compact as _CP      # the thin-margin rule the packer counts with
def _danger_tier(u, f, ok, cf, tm):
    return 3 if (u or f) else 2 if ok else 1 if (cf or tm) else 0
_bad_legs = []
for leg in _all_legs(_pl):
    ohko = sum(1 for lg in leg.get("log", []) for s in lg[4] if s[15])
    thin = sum(1 for lg in leg.get("log", []) for s in lg[4] if _CP.thin_margin(s))
    if (leg.get("dg", 0) != _danger_tier(leg.get("u", 0), leg.get("f", 0),
                                         leg.get("ok", 0), leg.get("cf", 0),
                                         leg.get("tm", 0))
            or ohko != leg.get("ok", 0) or thin != leg.get("tm", 0)):
        _bad_legs.append(leg.get("ti"))
check("each leg's danger tier matches its OHKO / faint / thin-margin / close counts",
      not _bad_legs, f"{len(_bad_legs)} legs mismatch")

# A plan is drawn on typical damage rolls (sections.run_section), so a member that a
# fight leaves standing with no more HP than the foe's top roll -- or under
# compact.THIN_HP_PCT -- is one critical hit or one missed turn from fainting. The
# page warns on exactly those steps (its stepRisk reads the packed hpLeft/worstTaken),
# so every such step the solve logged against a trainer has to reach the payload with
# the numbers that trip the warning; this recounts them from sections.json itself.
def _thin_logged(x):
    return (x.get("by") is not None and not x.get("faint") and not x.get("ohkoRisk")
            and (x.get("hpLeft", 0) > 0 or x.get("worstTaken", 0) > 0)
            and (x.get("hpLeft", 0) <= _CP.THIN_HP_PCT
                 or x.get("hpLeft", 0) <= x.get("worstTaken", 0)))
_tm_bad, _tm_n = [], 0
for _tm_mode, _tm_by in _pl.get("sections", {}).items():
    for _tm_starter, _tm_per in _tm_by.items():
        for _tm_st, _tm_sec in _tm_per.items():
            _tm_raw = (_raw_secs.get(_tm_mode, {}).get(_tm_starter, {}) or {}).get(_tm_st)
            if not _tm_sec or not _tm_raw: continue
            _tm_want = sum(1 for l in _tm_raw["log"] if l["kind"] != "wild"
                           for x in l["steps"] if _thin_logged(x))
            _tm_got = sum(1 for leg in _tm_sec.get("legs", []) for lg in leg.get("log", [])
                          if _pool[lg[2]] != "wild" for s in lg[4] if _CP.thin_margin(s))
            _tm_n += _tm_want
            if _tm_want != _tm_got:
                _tm_bad.append((_tm_mode, _tm_starter, _tm_st, _tm_want, _tm_got))
check("every thin-margin step the solve logged is flagged in the payload",
      _tm_n > 0 and not _tm_bad, f"{len(_tm_bad)} sections differ: {_tm_bad[:3]}")

# The fight card words a mid-fight handover from the packed steps (who starts, the
# HP the foe is left on, who finishes, and the free hit a switch gives the foe). That
# wording holds only if a handover step (handover=13) follows a step against the same
# foe by a different Pokemon that left it standing (foeHpLeft=18 > 0), and comes in
# either on a switch turn (switched=7) or for a member that fainted (faint=16).
_ho_bad, _ho_n = [], 0
for leg in _all_legs(_pl):
    for lg in leg.get("log", []):
        if _pool[lg[2]] == "wild": continue
        for _ho_i, s in enumerate(lg[4]):
            if not s[13] or s[2] == -1: continue
            _ho_n += 1
            _ho_p = lg[4][_ho_i - 1] if _ho_i else None
            if (_ho_p is None or _ho_p[0] != s[0] or _ho_p[1] != s[1] or _ho_p[18] <= 0
                    or not (s[7] or _ho_p[16])
                    or (_ho_p[2] == s[2] and not _ho_p[16])):
                _ho_bad.append((_pool[lg[0]], _pool[s[0]], _pool[s[2]]))
check("every mid-fight handover follows a lead that left the foe standing",
      _ho_n > 0 and not _ho_bad, f"{len(_ho_bad)} of {_ho_n}: {_ho_bad[:3]}")

# ------------------------------------------------------------------ level targets
# The app frames each gym (and the League) as a no-grind level target; because
# the run never grinds, a stage's level IS that target, so the payload's
# levelTargets must match progression exactly and cover every one of them.
_lt = _pl.get("levelTargets", [])
_lt_stages = {t[2] for t in _lt}
_want_stages = {s["id"] for s in P.STAGES if s.get("gym") or s["id"] == 32}
check("level targets cover every gym and the League",
      _lt_stages == _want_stages, f"have {sorted(_lt_stages)} want {sorted(_want_stages)}")
check("every level target matches its stage's progression level",
      all(t[1] == P.STAGE_BY_ID[t[2]]["level"] for t in _lt),
      str([t for t in _lt if t[1] != P.STAGE_BY_ID[t[2]]["level"]][:4]))
check("level targets rise monotonically toward the League",
      all(b[1] >= a[1] for a, b in zip(_lt, _lt[1:])))

# The recommended level is the LOWEST at which the run still clears a stage without
# a full party wipe -- faints are fine, an "unanswered" opponent (one no living
# member could beat) is not. Every starter, in both trade modes, must clear every
# stage at its recommended level. This is the invariant the survivable-level curve
# is built on; if a data change makes a stage wipe, its level must rise.
_wipes = [(sk, int(st), sec["unanswered"])
          for sk, per in raw["sections"].items()
          for st, sec in per.items()
          if sec and sec.get("unanswered", 0) > 0]
# The party is chosen by the score each build step gives it, so that score must be the
# fight the section really gets. Where the finished party is exactly the one the build
# chose, and every field move was already known, nothing may change between the two: a
# Nidoking scored with Dig and sent out with the Cut it can't be rid of (stuck_hms) took
# a clearing party to a 17-foe wipe.
_est_gap = [(sk, int(st), (_last["failed"], _last["faints"]), (sec["unanswered"], sec["faints"]))
            for sk, per in raw["sections"].items() for st, sec in per.items()
            if sec and sec.get("buildOrder")
            and all("added" in b for b in sec["buildOrder"])
            and {b["added"] for b in sec["buildOrder"]} == {t["name"] for t in sec["team"]}
            and all(h.get("how") == "known" for h in sec.get("hms", []))
            for _last in [sec["buildOrder"][-1]]
            if (_last["failed"], _last["faints"]) != (sec["unanswered"], sec["faints"])]
check("a party fights its section as the build scored it, held HM moves included",
      not _est_gap, f"{len(_est_gap)}: {_est_gap[:4]}")
check("every stage clears without a full party wipe at its recommended level",
      not _wipes, str(sorted(_wipes, key=lambda x: -x[2])[:6]))

# A member that faints before finishing its share deals only what it landed; the
# foe stays in and the next member picks it up (sections.run_section). The sim
# once credited a fainted mon with the KO -- Golem "beating" a Blastoise whose
# Surf one-shots it before it moves -- which made "no full wipe" nearly unfailable.
# Lock in: (1) a member that faints never also lands its share, except by its own
# Self-Destruct/Explosion; (2) a foe left standing by a fainted member is always
# picked up by the next step against it, or the fight is a recorded wipe.
_ghost_ko, _dropped = [], []
for sk, per in raw["sections"].items():
    for st, sec in per.items():
        for e in (sec or {}).get("log", []):
            pending = None
            for x in e.get("steps", []):
                if pending and x.get("opp") != pending:
                    _dropped.append((sk, st, e.get("enc"), pending))
                pending = None
                if x.get("faint") and x.get("landed") and not x.get("selfKO"):
                    _ghost_ko.append((sk, st, e.get("enc"), x.get("opp"), x.get("by")))
                if x.get("by") and x.get("landed") is False:
                    pending = x.get("opp")
            if pending:
                _dropped.append((sk, st, e.get("enc"), pending))
# A Self-Destruct that takes the last foe down with the last member is a draw, which the
# game handles as a loss (sEndTurnFuncsTable: B_OUTCOME_DREW is HandleEndTurn_BattleLost,
# src/battle_main.c). Every foe was answered, so the count above calls it a clear: a core six
# once left Victory Road that way.
# Only who is along counts: a member the route hands over later, or one a full party sent to
# the PC, is no help. One down since an earlier fight is not up either, until a heal.
_all_down = []
for sk, per in secs.items():
    _carried = set()
    for st in sorted(per, key=int):
        sec = per[st]
        if not sec or not sec["team"]: continue
        _joins, _crowd = _SEC.line_joins(av).get(int(st), {}), _SEC.crowds(av).get(int(st)) or {}
        _mine, _fell, t = {C.line_root(m["species"]) for m in sec["team"]}, set(), 0
        for e in sec["log"]:
            _down = {x["by"] for x in e.get("steps", []) if x.get("faint")}
            _fell |= _down
            _along = {m["name"] for m in sec["team"] for r in [C.line_root(m["species"])] if _joins.get(r, 0) <= t
                      and not ((c := _crowd.get(r)) and t < c[1] and _SEC.finds_full(c, r, _mine, _carried))}
            if _down and _fell >= _along: _all_down.append((sk, st, e.get("enc")))
            if e.get("healedAfter") or e.get("patchedAfter"): _fell = set()
            t += e["kind"] not in ("wild", "scripted")
        _carried = _SEC.party_out(int(st), _mine, _carried, av)
check("no fight a section counts as cleared leaves the whole party fainted", not _all_down,
      f"{len(_all_down)}: {_all_down[:4]}")
# The same in a core six's League replays, whose wins set its level: a Weezing whose Explosion
# takes the last foe down with it has lost where it is the last one, and won where another stands.
def _explodes_with(*others, leave=False):
    foe = {"name": "the last foe", "id": "the last foe", "kind": "elite4", "location": "", "items": [],
           "_mons": [E.make_mon("SPECIES_RATTATA", 5)]}
    team = [_SEC.Member(E.make_mon(sp, 60), [mv]) for sp, mv in (("SPECIES_WEEZING", "MOVE_EXPLOSION"), *others)]
    z = {"team": team, "battles": [foe], "badges": _SEC.O.badges_for(_K.TAC.LEAGUE_STAGE), "heal_idx": [], "carry": None,
         "stage": _K.TAC.LEAGUE_STAGE}
    if leave: _SEC.LAST_SOLVE.update(z); return None
    return _SEC.replays(z)(0)
_alone, _helped = _explodes_with(), _explodes_with(("SPECIES_MAGIKARP", "MOVE_SPLASH"))
check("a core six's League replay that ends with the last of both sides down is a loss",
      _alone["faints"] == 1 and not _alone["won"] and _helped["won"], f"{_alone} {_helped}")
# And in the League tab's own replays (league_sets.clear_rate), whose share won is a row's rate.
import league_sets as _LSR
def _tab_rate(*others):
    was_solve, was_clears = dict(_SEC.LAST_SOLVE), _LSR._clears
    def solved(*_a):
        _SEC.LAST_SOLVE.clear(); _explodes_with(*others, leave=True)
        return True, {}
    _LSR._clears = solved
    try: return _LSR.clear_rate((), "Squirtle", 60, {}, n=5)["rate"]
    finally:
        _LSR._clears = was_clears
        _SEC.LAST_SOLVE.clear(); _SEC.LAST_SOLVE.update(was_solve)
_tab_alone, _tab_helped = _tab_rate(), _tab_rate(("SPECIES_MAGIKARP", "MOVE_SPLASH"))
check("a League-tab replay that ends with the last of both sides down is a loss",
      _tab_alone == 0 and _tab_helped == 1, f"{_tab_alone} {_tab_helped}")
# No fight, on the route or in the League tab, is won or worn down with a move its foe is
# immune to (_NO_EFFECT, the game's own table). Hidden Power's type is the user's own.
_mv_named, _sp_named = {m["name"]: m for m in E.MOVES.values()}, {m["name"]: m for m in E.SPECIES.values()}
def _no_effect_on(move, opp):
    m, o = _mv_named.get(move), _sp_named.get(opp)
    return bool(m and o) and m["effect"] != "HIDDEN_POWER" and any((m["type"], t) in _NO_EFFECT for t in o["types"])
_useless = [(sk, int(st), x["by"], x["move"], x["opp"]) for sk, per in secs.items() for st, sec in per.items()
            for e in (sec or {}).get("log", []) for x in e.get("steps", [])
            if x.get("by") and x.get("turns", 0) > 0 and _no_effect_on(x["move"], x["opp"])]
if os.path.exists(_lsp):
    _useless += [("League tab", _st, _m["name"], _b[2], _b[0]) for _st, _r in _ls_rows for _m in _r.get("team", [])
                 for _b in _m["beats"] if _b[3] >= 0 and _no_effect_on(_b[2], _b[0])]
check("no fight is planned with a move that has no effect on the foe", not _useless, f"{len(_useless)}: {_useless[:4]}")
check("no fainted member is credited with a KO it never landed", not _ghost_ko,
      str(_ghost_ko[:4]))
check("a foe a fainted member leaves standing is always picked up or a wipe",
      not _dropped, str(_dropped[:4]))

# League tactics (tactics.py): the player's X items, bought heals and setup moves
# are for the Elite Four / Champion only, everything bought must be on sale at a
# mart (the decomp's `pokemart` lists) in a town the run has reached by then, and
# a setup move used must be in that member's moveset. Reachability here comes
# from the trainer graph (towns with a trainer at or before the League stage),
# independently of the route-step walk tactics.buyable_by uses, so a slip in
# either shows up as a disagreement instead of agreeing with itself.
import tactics as TAC
_league_kinds = {"elite4", "champion"}
_tac_outside, _tac_unsold, _tac_unknown = [], set(), []
_trainer_maps = {e.get("locationRaw") or "" for e in json.load(open(f"{OUT}/encounters.json"))
                 if e.get("kind") != "wild" and (e.get("stage") or 99) <= TAC.LEAGUE_STAGE}
_towns = {mp.split("_")[0] for mp in _trainer_maps}
# a town with no trainers (Two Island) is reached when the route stops there
_towns |= {(x.get("map") or "").split("_")[0]
           for st in json.load(open(f"{OUT}/route.json"))["stages"]
           if st["stage"] <= TAC.LEAGUE_STAGE for x in st["steps"]}
def _mart_reached(mp):
    """In a town with a trainer by the League, or warping straight into a map
    that has one (the Indigo Plateau Center's door into Lorelei's room)."""
    if mp.split("_")[0] in _towns: return True
    mj = os.path.join(E.REPO, "data/maps", mp, "map.json")
    if not os.path.exists(mj): return False
    dests = {w["dest_map"] for w in json.load(open(mj)).get("warp_events", [])}
    return any(("MAP_" + re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", t).upper()) in dests
               for t in _trainer_maps)
_sold = {TAC.name(i) for mp, items in TAC.MARTS.items() if _mart_reached(mp)
         for i in items}
_setup_names = {E.MOVES[m]["name"] for m in E.MOVES if TAC.is_setup(m)}
for sk, per in raw["sections"].items():
    for st, sec in per.items():
        if not sec: continue
        moves_of = {t["name"]: {mv["name"] for mv in t.get("moves", [])} for t in sec.get("team", [])}
        for nm in ((sec.get("leagueKit") or {}).get("items") or {}):
            if nm not in _sold: _tac_unsold.add(nm)
        for e in sec.get("log", []):
            for x in e.get("steps", []):
                if not x.get("tactics"): continue
                if e.get("kind") not in _league_kinds:
                    _tac_outside.append((sk, st, e.get("enc")))
                for part in x["tactics"].split(", "):
                    nm = part.rsplit(" ×", 1)[0]
                    if nm in _setup_names and nm not in moves_of.get(x.get("by"), set()):
                        _tac_unknown.append((sk, st, x.get("by"), nm))
check("the bag and setup moves are only used in League fights", not _tac_outside,
      str(_tac_outside[:4]))
check("every League item bought is sold at a mart the route reaches", not _tac_unsold,
      str(sorted(_tac_unsold)))
check("every setup move used is in that member's moveset", not _tac_unknown,
      str(_tac_unknown[:4]))

# ------------------------------------------------------------------ training bill
# The least-training objective (sections.Objective) picks parties that need as
# little grinding as possible, and each section lists who must be ground up.
# The rule, checked here with its own bookkeeping (not the solver's Roster):
#  (1) the objective in force is the least-training one (the shipped default);
#  (2) a member that is sent into no fight is billed nothing: LeafGreen's Lt. Surge once had
#      a Raticate ground from Lv 3 to 29, 54 minutes, to Cut the tree in front of the gym.
#      It is shown at the level it really has, and a later bill starts from there;
#  (3) nobody who fought in the last section with a fight is billed -- they kept pace by
#      fighting (the bug this guard was written for billed every member the level gap,
#      every section);
#  (4) everyone else who is behind IS billed: a newcomer from its obtain level, a
#      returner from the level it last had, or from the level its line's Pokedex grind took
#      it to where a core run has made that by now, priced by training_cost; and nobody
#      is billed twice or for a member not in the party.
import training_cost as TC
def _sent_in(sec):
    """The line roots a section sends into a fight, by its log. In the League also whoever
    its real-roll replays do (a move's `replayUse`): the shown run is one game."""
    return ({C.line_root(x.get("bySpecies") or NAME_TO_SPECIES[x["by"]])
             for l in sec["log"] for x in l["steps"] if x.get("by")}
            | {C.line_root(t["species"]) for t in sec["team"] if any(mv.get("replayUse") for mv in t["moves"])})
def _line_climb(sp):
    """The level-up evolutions behind a form the run can't have caught as it: its lowest
    possible level, 0 where it was handed over like that."""
    return TC.first_level_as(sp, av)
_tr_objective, _tr_kept_billed, _tr_wrong, _tr_idle, _tr_shown = [], [], [], [], []
# evolved form -> (section, the top level the wild tables have it at) where the route catches it
# though a Pokemon it had before could be raised to it
import weaken as _WKN
_later_lv = {}
for _st in _routej["stages"]:
    for _x in _st["steps"]:
        for _n in (str(n).split(" (")[0] for n in _x.get("species") or []) if _x["kind"] == "catch" else ():
            if (av.get(NAME_TO_SPECIES.get(_n)) or {}).get("kind") == "evolution":
                _later_lv.setdefault(_n, (_st["stage"], _WKN.wild_levels(_x, _n)[-1][0]))
for sk, per_stage in secs.items():
    # The core approach (core.py) bills its six against the XP ledger, not the
    # roster: a core member owes the levels between where its own experience had
    # it (approach.ledger; a line joining here: its obtain level) and the section
    # level -- fighting last section doesn't make it free. Specialists follow
    # the roster rule below, kept pace and all.
    croots = {C.line_root(t) for t in CORE_TEAMS.get(sk, [])}
    has_level, kept_pace, dex_ground = {}, set(), {}
    for st in sorted(per_stage, key=int):
        sec = per_stage[st]
        if not sec: continue
        if croots:
            for p in _packed[sk][st].get("gp", []):
                if p[10]:
                    r = C.line_root(NAME_TO_SPECIES[_pool[p[0]]])
                    dex_ground[r] = max(p[3], dex_ground.get(r, 0))
        if not sec.get("team"): continue
        if sec.get("objective") != "training":
            _tr_objective.append((sk, st, sec.get("objective")))
        fights = _sent_in(sec)
        _tr_idle += [(sk, st, b["name"], b["from"], b["to"]) for b in sec.get("training", [])
                     if C.line_root(b["species"]) not in fights]
        # a core grind made on the way, at the fight that needs it, is held to the
        # level reached there by the fight-level guard ("a grind on the way ...")
        up_front = [b for b in sec.get("training", []) if not b.get("before")]
        billed = {b["name"]: b for b in up_front}
        if len(up_front) != len(sec.get("training", [])) and sk not in CORE_TEAMS:
            _tr_wrong.append((sk, st, "a grind on the way outside a core run"))
        want = {}
        ledger = (sec.get("approach") or {}).get("ledger", {})
        for t in sec["team"]:
            root = C.line_root(t["species"])
            if root in croots:
                back = root in ledger
                frm = ledger[root] if back else TC.obtained_level(t["species"], av)
                cost = TC.join_cost(t["species"], t["level"], frm, av)
                if cost > 0:
                    # (the levels its Rare Candies give are neither turns nor time)
                    top = t["level"] - billed.get(t["name"], {}).get("candies", 0)
                    want[t["name"]] = (frm, t["level"], round(TC.join_cost(t["species"], top, frm, av), 1), back)
                    if t["name"] in billed and billed[t["name"]]["sec"] != round(TC.grind_seconds(t["species"], frm, top, av)):
                        _tr_wrong.append((sk, st, t["name"], "seconds"))
                continue
            back = root in has_level
            frm = max(has_level[root] if back else TC.obtained_level(t["species"], av),
                      dex_ground.get(root, 0))
            if root not in fights:
                # one the route has caught in that form needed no levels to be it
                _wild = _later_lv.get(t["name"], (999, 0))
                real = min(sec["level"], max(frm, _wild[1] if _wild[0] < int(st) else _line_climb(t["species"])))
                if t["level"] != real: _tr_shown.append((sk, st, t["name"], t["level"], real))
                has_level[root] = real
                continue
            if t["level"] != sec["level"]: _tr_shown.append((sk, st, t["name"], t["level"], sec["level"]))
            has_level[root] = sec["level"]
            if root in kept_pace:
                if t["name"] in billed:
                    _tr_kept_billed.append((sk, st, t["name"]))
                continue
            cost = TC.join_cost(t["species"], sec["level"], frm, av)
            if cost > 0:
                want[t["name"]] = (frm, sec["level"], round(cost, 1), back)
        got = {n: (b["from"], b["to"], b["turns"], b["returning"]) for n, b in billed.items()
               if C.line_root(NAME_TO_SPECIES.get(n, n)) not in kept_pace - croots}
        if got != want or len(billed) != len(up_front):
            _tr_wrong.append((sk, st, sorted(set(got.items()) ^ set(want.items()))[:3]))
        if fights: kept_pace = fights - croots
check("nobody is ground up for a section it is sent into no fight in",
      not _tr_idle, f"{len(_tr_idle)}: {_tr_idle[:4]}")
check("a member that fights nobody is shown at the level it really has, and a fighter at the section's",
      not _tr_shown, f"{len(_tr_shown)}: {_tr_shown[:4]}")
# An evolved form that is only taken along was not levelled into by any fight, so a Pokedex
# row up to that section has to be the grind that made it, and be billed for it.
_unmade = []
for sk, per_stage in secs.items():
    croots, seen = {C.line_root(t) for t in CORE_TEAMS.get(sk, [])}, set()
    ground = set()
    for st in sorted(per_stage, key=int):
        sec = per_stage[st]
        if not sec: continue
        ground |= {_pool[r[1]] for r in _packed[sk][st]["de"] if r[4]}
        for t in sec["team"]:
            root = C.line_root(t["species"])
            if root in croots or root in seen: continue
            if root in _sent_in(sec): seen.add(root); continue
            need = t["species"]         # the last level-up step into this form
            while need and not any(e["to"] == need and e["method"] == "LEVEL" for evs in E.EVOS.values() for e in evs):
                need = TC._pre_evo(need)
            if _route_got.get(t["name"], (999,))[0] < int(st): continue      # caught as it is
            if need and _line_climb(t["species"]) and E.SPECIES[need]["name"] not in ground:
                _unmade.append((sk, st, t["name"], t["level"]))
check("an evolved form only taken along is one a Pokédex row before it was billed the grind for",
      not _unmade, f"{len(_unmade)}: {_unmade[:4]}")
check("parties are chosen for least training (the default objective)", not _tr_objective,
      str(_tr_objective[:4]))
check("no member who fought in the last section with a fight is billed training",
      not _tr_kept_billed, str(_tr_kept_billed[:4]))
check("each section's training bill is exactly its newcomers and returners",
      not _tr_wrong, str(_tr_wrong[:3]))

# ------------------------------------------------------------------ trainer items
# Trainers spend their bag (src/data/trainers.h .items) per the AI's ShouldUseItem
# (src/battle_ai_switch_items.c), and the simulators charge for it via
# trainer_items. Lorelei's two Full Restores once went entirely unmodeled in the
# section sim, so the League level assumed the Elite Four never heal. Lock in:
#  (1) every item any trainer carries is one trainer_items prices (an HP item) or
#      a status-only cure the 1v1 model deliberately leaves out -- a new item kind
#      can't be silently ignored;
#  (2) the graph carries each trainer's bag through intact;
#  (3) the Elite Four stage actually spends Full Restores in every starter/mode: in the
#      typical run, where the guide shows a replay.
import trainer_items as TI
_tr_items = json.load(open(f"{OUT}/trainers.json"))
_STATUS_ONLY = {"Full Heal"}
_unpriced = sorted({E.ITEMS.get(i, {}).get("name", i) for t in _tr_items.values()
                    for i in t["items"] if i != "ITEM_NONE"}
                   - {n for n in TI.EFFECTS if TI.is_hp_item(n)} - _STATUS_ONLY)
check("every trainer item is priced by the trainer-AI item model", not _unpriced,
      str(_unpriced))
_bag_drift = [e["id"] for e in json.load(open(f"{OUT}/encounters.json"))
              if e.get("trainerConst") in _tr_items
              and len(e.get("items", [])) != sum(
                  1 for i in _tr_items[e["trainerConst"]]["items"] if i != "ITEM_NONE")]
check("trainer bags survive the graph round-trip", not _bag_drift, str(_bag_drift[:6]))
_e4_stage = str(max(int(st) for per in raw["sections"].values() for st in per))
_e4_noitems = [sk for sk, per in raw["sections"].items()
               if per.get(_e4_stage) and per[_e4_stage].get(
                   "expectedFoeItemUses", per[_e4_stage].get("foeItemUses", 0)) <= 0]
check("the Elite Four spend their Full Restores in the section sim", not _e4_noitems,
      str(_e4_noitems))

# ------------------------------------------------------------------ in-game trades
# Each in-game-trade stop carries a checkbox for the species you must obtain to
# hand over. That give-away species must be the ROM's requestedSpecies, not the
# one you receive -- LeafGreen reverses the Nidoran/Nidorina pair vs FireRed, and
# a past route bug had it backwards (progression.INGAME_TRADES is the ROM truth).
_rt_trades = [s for st in json.load(open(f"{OUT}/route.json"))["stages"]
              for s in st["steps"] if str(s.get("what", "")).startswith("Trade for ")]
_give_want = {E.SPECIES[g]["name"] for _r, g, *_ in P.INGAME_TRADES}
def _trade_give(s):
    m = re.match(r"Trade for .+? \(give (.+?)\)$", s.get("what", ""))
    return m.group(1) if m else None
_bad_trades = [s.get("what") for s in _rt_trades
               if (s.get("species") or []) != [_trade_give(s)]
               or _trade_give(s) not in _give_want]
check("every in-game trade names the ROM's give-away species to catch",
      bool(_rt_trades) and not _bad_trades, str(_bad_trades[:4]))
# A traded Pokemon is gone, held item included, so each step has to ask for a spare.
_no_spare = [s["what"] for s in _rt_trades if "spare" not in (s.get("note") or "")]
check("every in-game trade asks for a spare, not the team's own", not _no_spare, str(_no_spare[:4]))
# Where the spare comes from is the run's to say: spares.py names the real catch, the
# evolution and the PC visit, stop by stop. A place or a third Pokemon in the stop's own
# note is a second, unchecked plan ("catch a spare Spearow back on Route 22", which the
# run never did). So the note is tour.trade_note's and nothing else leads it, and what
# it adds names neither a Pokemon outside the trade nor a place the route catches at.
_trade_fact = {f"Trade for {got} (give {give})": (got, give, fact)
               for got, give, _s3, _m3, fact in TOUR.INGAME_TRADE_STOPS}
_species_names = {sp["name"] for sp in E.SPECIES.values()}
_catch_places = {_BG.pretty_location(s["map"]) for st in _routej["stages"] for s in st["steps"]
                 if s.get("kind") == "catch"}
def _names_in(text, words):
    return sorted(w for w in words if re.search(rf"(?<![\w]){re.escape(w)}(?![\w])", text))
_stale_note = [(s["what"], s.get("note")) for s in _rt_trades
               if s["what"] not in _trade_fact
               or not (s.get("note") or "").startswith(TOUR.trade_note(*_trade_fact[s["what"]]))]
_plans = [(w, _names_in(fact, _species_names - {got, give}) + _names_in(fact, _catch_places))
          for w, (got, give, fact) in _trade_fact.items()]
check("no in-game trade's note says where its spare comes from (the run does)",
      len(_rt_trades) == len(_trade_fact) and bool(_catch_places) and not _stale_note
      and not any(found for _w, found in _plans),
      str(_stale_note[:2] or [p for p in _plans if p[1]][:4]))

# ------------------------------------------------------------------ catch odds
# Catch odds are the ROM's capture math (capture.py). The shipped table must be
# well-formed: every chance in [0,1], the 1-HP+asleep setup never worse than a
# full-HP throw, better catch rates never catch worse, and every legendary
# playbook resolving to a real catch rate. A final anchor pins the formula.
_cbr = _pl.get("catchByRate", {})
_cbr_ok = True
for _t in _cbr.values():
    for _b in ("Poke", "Great", "Ultra"):
        if not (0.0 <= _t["full"][_b] <= 1.0 and 0.0 <= _t["opt"][_b] <= 1.0
                and _t["opt"][_b] >= _t["full"][_b] - 1e-9):
            _cbr_ok = False
check("catch odds stay within [0,1] and the setup never hurts", bool(_cbr) and _cbr_ok)
_rates = sorted(int(k) for k in _cbr)
check("catch odds rise with catch rate",
      all(_cbr[str(a)]["full"]["Ultra"] <= _cbr[str(b)]["full"]["Ultra"] + 1e-9
          for a, b in zip(_rates, _rates[1:])))
_pb = _pl.get("playbooks", [])
check("every legendary playbook resolves a catch rate in the odds table",
      bool(_pb) and all(str(p["cr"]) in _cbr and p.get("level", 0) > 0 and p.get("where")
                        for p in _pb),
      str([p.get("name") for p in _pb if str(p.get("cr")) not in _cbr][:4]))
import capture as CAP
check("the capture formula matches the ROM at its anchors",
      CAP.catch_chance(255, "Ultra", 0.01, "sleep") == 1.0
      and 0.0 < CAP.catch_chance(3, "Poke", 1.0) < 0.02
      and CAP.catch_chance(3, "Master", 1.0) == 1.0,
      f"cr3poke={CAP.catch_chance(3, 'Poke', 1.0):.4f}")

# ------------------------------------------------------------------ grind calc
# The training itineraries (training.py): per species TWO modes (journey, postgame),
# each with one segment list per TM policy. Every segment [from,to,area,method,move,
# tplLo,tplHi,battles] is well-formed and the per-(species,mode,policy) segments run
# in strict ascending, non-overlapping level order; every obtainable species has both
# modes and all three TM policies; and because a broader TM pool can only add
# clearable areas, the "any" itinerary covers every level "no TMs" does, per mode.
_itin = _pl.get("itineraries", {})
_MODES = {"journey", "postgame"}
# segment = [from,to,area,method,move,tplLo,tplHi,battles,sustainLo,sustainHi,mons,roundTrip,center]
def _seg_ok(s):
    return (s[0] <= s[1] and s[2] != -1 and s[5] > 0 and s[6] >= s[5] - 1e-9
            and s[7] >= 1 and 0 <= s[8] <= s[9] <= 99 and s[11] >= 0
            and all(len(m) == 4 and m[0] != -1 for m in s[10]))
_bad_seg = []
for _nm, _modes in _itin.items():
    for _mode, _tgs in _modes.items():
        for _tg, _segs in _tgs.items():
            _prev = -1
            for _s in _segs:
                if not _seg_ok(_s) or _s[0] <= _prev:
                    _bad_seg.append((_nm, _mode, _tg))
                    break
                _prev = _s[1]
check("every grind itinerary segment is well-formed and in order",
      bool(_itin) and not _bad_seg, str(_bad_seg[:4]))
_KO_NAMES = {m["name"] for m in E.MOVES.values() if m["effect"] == "EXPLOSION"}
_ko_grind = [(_nm, _mode, _tg, _s["from"])
             for _nm, _modes in json.load(open(f"{OUT}/training_{E.VERSION}.json"))["itineraries"].items()
             for _mode, _tgs in _modes.items() for _tg, _segs in _tgs.items() for _s in _segs
             if _KO_NAMES & {_s["move"], *(_m[3] for _m in _s["mons"])}]
check("no grind plan farms with a move that faints its user",
      not _ko_grind, f"{len(_ko_grind)}: {_ko_grind[:4]}")
# A grind uses only moves the Pokemon has at that level (optimize.levelup_known, as
# training.build_pool offers them: no Move Maniac), an HM, or a TM where its policy
# allows one. The grind runs before the evolution plan and the route exist, so it is checked
# without them: its Dewgong is a wild one, not the Seel the route hands over grown up. Those
# rows must still hold from the level the run's own one is had at, the only ones it is sent to.
import optimize as _O
_held = dict(P.EVO_DELAYS); P.use_evo_timing({})
_raised = set(P.RAISED); _waits0 = dict(P.TRADE_WAITS); P.RAISED.clear(); P.TRADE_WAITS.clear()
_av0 = P.full_availability()
_first0 = dict(TC._FIRST)
_spn = {E.SPECIES[k]["name"]: k for k in E.SPECIES}
import build_graph as _BG
_MV_BY_NAME = {m["name"]: k for k, m in E.MOVES.items()}
def _grind_ok(sp, lv, mv, tg):
    if mv in _O.levelup_known(sp, lv, _av0): return True
    for tag in E.TMHM.get(sp, []):
        if _BG.TMHM_MOVE.get("ITEM_" + tag.split("_")[0]) == mv:
            return tag.startswith("HM") or tg != "none"
    return False
def _grind_bad(floor):
    """The rows with a move the Pokemon can't have at one of their levels from `floor` on."""
    return sorted({(_nm, _mode, _tg, _s["from"], _s["to"], _x)
                   for _nm, _modes in json.load(open(f"{OUT}/training_{E.VERSION}.json"))["itineraries"].items()
                   if _spn.get(_nm) in _av0
                   for _mode, _tgs in _modes.items() for _tg, _segs in _tgs.items() for _s in _segs
                   # the segment's move at every level of it; its breakdown (`mons`) is
                   # the fights at the top level (training._segments)
                   for _x, _lvs in [(_s["move"], range(_s["from"], _s["to"] + 1)),
                                    *((_m[3], [_s["to"]]) for _m in _s["mons"])]
                   if _x and not all(_grind_ok(_spn[_nm], _lv, _MV_BY_NAME[_x], _tg) for _lv in _lvs if _lv >= floor(_spn[_nm]))})
_no_move = _grind_bad(lambda sp: TC.obtained_level(sp, _av0))
TC._FIRST.clear()
try: _no_move += _grind_bad(lambda sp: 0)
finally: TC._FIRST.update(_first0)
P.RAISED.update(_raised); P.TRADE_WAITS.update(_waits0); P.use_evo_timing(_held)
# A form the route raises instead of catching (progression.RAISED) has rows from levels it is
# still the earlier form at: its bill there is that form's, a Dratini's and not a wild Dragonair's.
_early_bill = [(sp, lv) for sp in _raised for frm, evs in E.EVOS.items() for ev in evs if ev["to"] == sp
               for lv in range(TC.obtained_level(frm, av), P.evolve_level(frm, sp, ev["param"]))
               if abs(TC.grind_turns(sp, lv, lv + 1) - TC.grind_turns(frm, lv, lv + 1)) > 1e-9]
check("a form the route raises is billed as the one it is raised from until it evolves",
      _raised and not _early_bill, f"{len(_raised)} forms, {len(_early_bill)}: {_early_bill[:4]}")
check("every grind uses a move the Pokemon has at that level",
      not _no_move, f"{len(_no_move)}: {_no_move[:4]}")
_it_missing = [E.SPECIES[_sp]["name"] for _sp in av
               if _sp in E.SPECIES
               and (E.SPECIES[_sp]["name"] not in _itin
                    or set(_itin[E.SPECIES[_sp]["name"]]) != _MODES
                    or any(set(_m) != {"none", "renew", "any"}
                           for _m in _itin[E.SPECIES[_sp]["name"]].values()))]
check("every obtainable species has both grind modes and each TM policy",
      not _it_missing, str(_it_missing[:5]))
def _levels_covered(nm, mode, tg):
    out = set()
    for s in _itin.get(nm, {}).get(mode, {}).get(tg, []):
        out |= set(range(s[0], s[1] + 1))
    return out
_bad_cov = [(nm, mode) for nm in _itin for mode in _itin[nm]
            if not _levels_covered(nm, mode, "none") <= _levels_covered(nm, mode, "any")]
check("the 'any TM' itinerary covers every level 'no TMs' does",
      not _bad_cov, str(_bad_cov[:4]))

# The grind search (training.area_grind) may swap the max-damage move for a
# higher-PP one, but ONLY when that lowers the effective grind time (fewer
# Pokémon Center trips). The whole point is that it can never pick a slower set,
# so recompute a deterministic sample and assert the PP-aware choice's effective
# time is never worse than the pure max-damage baseline's. The heal round-trip is
# seeded to a fixed value for both sides, so this tests the move choice, not the
# expensive world-graph walk.
import training as _TR
import optimize as _O
_enc = json.load(open(f"{OUT}/encounters.json"))
_areas = [n for n in _enc if n.get("kind") == "wild" and (n.get("wildMons") or [])]
_probe_sp = [s for s in ("SPECIES_PIDGEY", "SPECIES_RATTATA", "SPECIES_NIDORAN_M",
                         "SPECIES_MACHOP", "SPECIES_GEODUDE", "SPECIES_ABRA",
                         "SPECIES_BULBASAUR", "SPECIES_CHARMANDER", "SPECIES_SQUIRTLE")
             if s in E.SPECIES]
_grind_slower = []
for _node in _areas[:20]:
    _TR._HEAL_CACHE[_TR._folder_of(_node)] = (400, "PROBE")   # skip the world BFS
    for _lv in (14, 28, 42):
        _stg = _TR.stage_for_level(_lv)
        _bd = _O.badges_for(_stg)
        for _sp in _probe_sp:
            _pool = _TR.build_pool(_sp, _lv, _stg, "any", _O.levelup_known(_sp, _lv, av))
            if not _pool:
                continue
            _fast = _TR.area_grind(_sp, _lv, _stg, _pool, _node, _bd, pp_aware=True)
            _base = _TR.area_grind(_sp, _lv, _stg, _pool, _node, _bd, pp_aware=False)
            if _fast and _base and _fast["eff_sec"] > _base["eff_sec"] + 1e-6:
                _grind_slower.append((_sp, _lv, _node.get("id")))
check("PP-aware grind never picks a move set slower than max-damage",
      not _grind_slower, str(_grind_slower[:4]))

# ------------------------------------------------------------------ double battles
# FRLG marks a trainer battle double with `.doubleBattle = TRUE` on struct Trainer
# (include/battle.h); the flag rides extract -> trainers.json -> the encounter graph
# -> optimize.double_plan. A double always fields TWO of your Pokemon against the
# trainer's TWO at once, so these guards pin that the flag round-trips and that
# every double is answered by a real two-mon pair (never a lone sweeper).
_dbg = json.load(open(f"{OUT}/encounters.json"))
_dbl_encs = [e for e in _dbg if e.get("doubleBattle")]
_trainers = json.load(open(f"{OUT}/trainers.json"))
# detection didn't silently collapse to nothing (26 used FRLG doubles: Twins,
# Young Couple, Cool Couple, Crush Kin, Sis and Bro, plus their VS Seeker rematches)
check("double-battle trainers are detected from the decomp", len(_dbl_encs) > 0,
      f"{len(_dbl_encs)} found")
# a real double is exactly two foes on the field, and its flag must trace back to
# a `.doubleBattle = TRUE` trainer entry (never invented by the pipeline)
_bad_flag = [e["name"] for e in _dbl_encs
             if len(e.get("party", [])) != 2
             or not _trainers.get(e.get("trainerConst", ""), {}).get("doubleBattle")]
check("every double battle is two foes from a doubleBattle=TRUE trainer",
      not _bad_flag, str(_bad_flag[:5]))
# the flag propagates the other way too: any 2-mon doubleBattle trainer that made
# it into the graph is flagged on its node, so none are silently modelled as 1v1
_dbl_consts = {c for c, t in _trainers.items()
               if t.get("doubleBattle") and len(t.get("party", [])) == 2}
_unflagged = [e["name"] for e in _dbg
              if e.get("trainerConst") in _dbl_consts and not e.get("doubleBattle")]
check("no double-battle trainer is modelled as a single battle",
      not _unflagged, str(_unflagged[:5]))
# every double is answered by a genuine PAIR: two distinct, obtainable species
# from two different evolution lines
_no_pair, _bad_pair = [], []
for e in _dbl_encs:
    d = recs.get(e["id"], {}).get("double")
    if not d or len(d.get("members", [])) != 2:
        _no_pair.append(e["name"]); continue
    sp = [m["species"] for m in d["members"]]
    if (sp[0] == sp[1] or C.line_root(sp[0]) == C.line_root(sp[1])
            or any(s not in av for s in sp)):
        _bad_pair.append(e["name"])
check("every double battle is answered by a two-Pokémon pair", not _no_pair,
      str(_no_pair[:5]))
check("a double battle's recommended pair is two distinct obtainable lines",
      not _bad_pair, str(_bad_pair[:5]))

# Each playthrough owns its saved fields; one literal "lgmax-done" in the app would
# quietly share that field between all of them (runGet/runSet in app_template.html).
_tpl = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_template.html")).read()
_shared = re.findall(r"""["'`]lgmax-(?:ui|done|play|dex|ts|sync-key)["'`]""", _tpl)
check("the app reads and writes per-playthrough fields only through runGet/runSet",
      not _shared, str(_shared))

# The walk back to a PC (pc_walk.py) is priced by the grind simulator's own clock, and a
# section's recorded walk is the route's: the last town before it, retraced. Victory Road
# is the case the rule exists for -- Route 23 leads into it and no PC comes before the
# Indigo Plateau (data/maps/VictoryRoad_*/map.json has no Pokemon Center warp).
import pc_walk as _PW
check("a step of the walk back to a PC is priced by the grind simulator's clock",
      (_PW.SEC_PER_STEP, _PW.SEC_PER_TURN) == (_TR.SEC_PER_STEP, _TR.SEC_PER_TURN))
_vr = next((st["stage"] for st in _SEC._route_stages()
            if st["steps"] and st["steps"][0]["map"].startswith("VictoryRoad")), None)
_vr_walk = _SEC.pc_detour(_vr) if _vr is not None else None
check("a party change before Victory Road's fights costs the walk from Viridian City",
      bool(_vr_walk) and _vr_walk.town == "ViridianCity" and _vr_walk.fights and _vr_walk.turns > 0,
      str(_vr_walk))
_bad_walk = []
for run, per in secs.items():
    for stg, sec in per.items():
        w = (sec or {}).get("pcWalk")
        if not w: continue
        d = _SEC.pc_detour(int(stg))
        if (run.startswith("core") or sec.get("objective") != "training" or not d
                or (w["turns"], w["steps"], w["town"]) != (d.turns, d.steps, d.town)):
            _bad_walk.append((run, stg, w))
check("a section billed a walk back to a PC is billed the route's own walk, maximalist only",
      not _bad_walk, str(_bad_walk[:5]))
# The page words that walk where it sends the player back (payload `pw` beside a `sw`
# that goes back to the same town), so every billed walk is shown and no shown detour is
# one the solver didn't bill. The core approach is never billed one.
_shown_walk = {f"{m}/{st}/{stg}": (row["pw"], (row.get("sw") or [None] * 3)[:3])
               for m, by in _pl["sections"].items() for st, per in by.items()
               for stg, row in per.items() if "pw" in row}
_billed_walk = {f"{run}/{stg}": [w["turns"], w["steps"], w["town"]]
                for run, per in secs.items() if not run.startswith("core")
                for stg, sec in per.items() for w in [(sec or {}).get("pcWalk")] if w}
_core_walk = [(m, st, i, stg) for m, by in _pl["coreOptions"].items() for st, opts in by.items()
              for i, o in enumerate(opts) for stg, row in o["s"].items() if "pw" in row]
check("the guide shows each billed walk back to a PC, and only those, where it sends the player back",
      {k: v[0] for k, v in _shown_walk.items()} == _billed_walk and not _core_walk
      and all(sw[0] == 1 and sw[2] == pw[2] for pw, sw in _shown_walk.values()),
      f"shown {_shown_walk} billed {_billed_walk} core {_core_walk[:3]}")
# The stop that hands the Bicycle over (`additem ITEM_BICYCLE`, the Bike Shop clerk's
# voucher exchange) tells the player to ride from there: the walk model rolls every later
# walk on a map that allows cycling at the Bicycle's rate (sections._stage_walk_encounters),
# so the wild-battle counts are wrong for a player on foot. The places it says to walk
# are the map header's (`allow_cycling` false: data/maps/PokemonTower_1F/map.json).
_ride, _bike_stops = "Ride the Bicycle from here on", 0
_ride_wrong, _ride_pool = [], _pl["pool"]
for _run in [r for per in _pl["sections"].values() for r in per.values()] + [
        o["s"] for per in _pl["coreOptions"].values() for opts in per.values() for o in opts]:
    for _s in [s for k in _run if str(k).isdigit() for L in _run[k]["legs"] for s in L["rt"]]:
        _note = _ride_pool[_s[12]] if _s[12] != -1 else ""
        _is_shop = _ride_pool[_s[0]] == "event" and _WK.hands_over_bicycle(_s[2])
        _bike_stops += _is_shop
        if _is_shop != (_ride in _note): _ride_wrong.append((_ride_pool[_s[1]], _s[2], _note[:60]))
check("the Bike Shop stop, and no other, says to ride the Bicycle from there on",
      not _ride_wrong and _bike_stops == _runs_shown
      and not _WK.allows_cycling("PokemonTower_1F") and _WK.allows_cycling("Route9"),
      f"{_bike_stops} of {_runs_shown} runs; {_ride_wrong[:3]}")

print()
if fails:
    print(f"{len(fails)} check(s) FAILED")
    sys.exit(1)
print("all checks passed")
