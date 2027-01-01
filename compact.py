#!/usr/bin/env python3
"""Compact the analysis into an array-based payload small enough for a page to
fetch. Same information, far fewer bytes: repeated object
keys become positional arrays, and shared strings become indices into pools.
"""
import base64, collections, functools, json, os, re, sys
import aides, ball_pool, balls, candies, engine, evo_grind, playthrough, progression, capture, spares, stones, strip, trade_evos, training_cost
import trade_lines
import mart_paths
import spotted
import train_stops
import economy as _E
import constraints as C
import walking as W
import hms as HM
from economy import COIN_MAP, ENDGAME_ONLY, suggestible
from build_graph import pretty_location
import script_json
progression.use_evo_timing()     # the evolution-timing plan sections.py solved under

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

# Danger radar: a fight that ends below a third of the mon's HP is "close". The
# leg's OHKO/close counts are derived here, from the SAME packed steps the app
# renders (wild battles are collapsed into one row per map by merge_walks), so
# the leg badge and the per-step markers can never disagree. See sections.py for
# the per-step worstTaken/ohkoRisk/faint the run simulator records.
CLOSE_HP_PCT = 34
# A thin margin: the plan is drawn on typical rolls (sections.run_section's median
# outcome), so a member that ends a foe with no more HP than that foe's top roll
# (worstTaken) is one extra hit from fainting -- a critical hit (double damage,
# src/battle_script_commands.c Cmd_critcalc/Cmd_damagecalc) or one missed turn is
# enough. Under THIN_HP_PCT it is flagged whatever the foe hits for. The page's
# stepRisk and verify.py apply the same rule to the same packed steps.
THIN_HP_PCT = 10


def thin_margin(step):
    """Whether a packed step (step_row) leaves its Pokemon standing on a thin margin.
    An OHKO risk (ohkoRisk=15) is the stronger warning and is counted on its own."""
    by, hp_left, worst, ohko, faint = step[2], step[8], step[14], step[15], step[16]
    # a step the solve logged no HP for (a merged wild walk: no hpLeft, no worstTaken)
    # packs as 0 and 0; that is "not measured", not "left on nothing"
    return (by != -1 and not faint and not ohko and (hp_left > 0 or worst > 0)
            and (hp_left <= THIN_HP_PCT or hp_left <= worst))
PARTY_SIZE = 6      # include/constants/global.h


def _seat(sec, x):
    """(place in the section's six-slot plan, the fill-in it keeps in the PC or None) for a
    field-move helper (field_moves.py), or None where the plan already has its line fighting
    or carrying. It takes its own line's fill-in seat (shown for its field move while along),
    else the seat of the member a full party sent to the PC for it, else a seat of its own
    (-1) while the plan has one free, else the plan's last fill-in (the one needed latest)."""
    plan = sec.get("partyPlan", [])
    lines = [C.line_root(p["species"]) for p in plan]
    root = C.line_root(x["species"])
    if root in lines and plan[lines.index(root)]["role"] != "next": return None
    names = [p["name"] for p in plan]
    fill = [k for k, p in enumerate(plan) if p["role"] == "next" and len(plan) >= PARTY_SIZE]
    if root in lines: return lines.index(root), None
    if x["boxed"] and x["boxed"][1] in names: return names.index(x["boxed"][1]), None
    return (fill[-1], plan[fill[-1]]) if fill else (-1, None)


def _helpers(sec):
    """The section's field-move helpers from outside its party (field_moves.py), those an
    earlier section left in it included; none where the stand-in's own party changes say it."""
    if (sec.get("standIn") or {}).get("start") is not None: return []
    return [x for k in ("earlyMoves", "walkMoves") for x in (sec.get(k) or {}).values()
            if x["how"] in ("kept", "caught")] + sec.get("carriedHelpers", [])


def coming_in(prev, stage):
    """Line roots in the party as the next section starts: the previous section's own and its
    six-slot plan's, less a fill-in one of its helpers kept in the PC to the end. `prev` is
    the section before, `stage` its number."""
    if not prev: return set()
    out = {C.line_root(m["species"]) for m in [*prev["team"], *prev.get("partyPlan", [])]}
    for x in _helpers(prev):
        seat = _seat(prev, x)
        if seat and seat[1] and not (x["back"] and x["back"][2] == stage):
            out.discard(C.line_root(seat[1]["species"]))
    return out


def helper_seat(sec, x, at, S, here):
    """[stop, place in the section's six-slot plan, fill-in it keeps in the PC or -1, 1 that
    fill-in is in the party coming in (`here`, so the guide says to put it in the PC) or 0
    (it is there already, so the guide says to leave it)] a helper holds while it is along,
    or 0 where the plan already has its line (_seat). The guide tells the player to take the
    fill-in out when the helper goes back."""
    seat = _seat(sec, x)
    if not seat: return 0
    place, left = seat
    return [at[x["joins"]] if x["joins"] else 0, place, S(left["name"]) if left else -1,
            1 if left and C.line_root(left["species"]) in here else 0]

def with_picked(listed, picks):
    """The League listing plus the hand-picked sixes (league_picked.py). One already
    listed keeps its row and only gains the mark: the tab must not show it twice."""
    by_six = {frozenset(p["species"]): p for p in picks}
    out = []
    for r in listed:
        p = by_six.pop(frozenset(r["species"]), None)
        out.append({**r, "pickedCombos": p["pickedCombos"],
                    "pickedModes": p["pickedModes"]} if p else r)
    return out + list(by_six.values())



def _bike_notes(route):
    """{id(step): text} for the stop that hands the Bicycle over: ride from here. The walk
    model takes every later walk on a map that allows cycling as ridden
    (sections._stage_walk_encounters), so the section's wild-battle counts are the
    Bicycle's: DoWildEncounterRateTest cuts the rate to 80/100 on it
    (src/wild_encounter.c). The places named are the ones the rest of the route walks
    that have wild Pokemon and whose map header bars cycling (walking.allows_cycling)."""
    import build_graph as _G
    wild = {m["map"] for maps in W.section_wild_load().values() for m in maps}
    steps = [x for st in route["stages"] for x in st["steps"]]
    shop = next((i for i, x in enumerate(steps)
                 if x["kind"] == "event" and W.hands_over_bicycle(x["map"])), None)
    if shop is None: return {}
    # one name per building, not one per floor
    barred = list(dict.fromkeys(
        re.sub(r" B?\d+F$", "", _G.pretty_location(p[0]))
        for x in steps[shop + 1:] for p in x.get("path") or []
        if p[0] in wild and not W.allows_cycling(p[0])))
    text = (f"Ride the Bicycle from here on, wherever the game lets you: it is faster, the game "
            f"cuts the wild encounter rate to {W.BIKE_RATE_NUM * 100 // W.BIKE_RATE_DEN}% on it, "
            f"and this guide's wild battle counts assume it.")
    if barred:
        text += (f" Of the places this route meets wild Pokémon, only "
                 f"{', '.join(barred[:-1]) + ' and ' + barred[-1] if len(barred) > 1 else barred[0]} "
                 f"make you walk.")
    return {id(steps[shop]): text}

def main():
    graph = json.load(open(f"{OUT}/encounters.json"))
    recs = json.load(open(f"{OUT}/recommendations.json"))
    secs = json.load(open(f"{OUT}/sections.json"))
    mapart = json.load(open(f"{OUT}/mapart/index.json"))
    route = json.load(open(f"{OUT}/route.json"))

    # ---- string pools (species, move and type names repeat thousands of times)
    pool, pool_idx = [], {}
    def S(x):
        if x is None: return -1
        if isinstance(x, str):
            for _a, _b in (("Pokemon", "Pokémon"), ("Mr Psychics", "Mr. Psychic's"),
                           ("Mr Fujis", "Mr. Fuji's"), ("Berry Forest", "Berry Forest")):
                if _a in x: x = x.replace(_a, _b)
        if x not in pool_idx:
            pool_idx[x] = len(pool); pool.append(x)
        return pool_idx[x]

    def r1(v): return round(float(v), 1)
    def r2(v): return round(float(v), 2)

    def detail_row(d):
        # [move, moveType, eff, dmgMin, dmgMax, critMax, turns, ohko,
        #  faster, threat, threatType, threatPct, threatMax, pctPerHit]
        return [S(d["move"]), S(d["moveType"]), d["eff"], d["dmgMin"], d["dmgMax"],
                d["critMax"], r2(d["turns"]), r2(d["ohko"]), 1 if d["faster"] else 0,
                S(d["threat"]), S(d.get("threatType")), r1(d["threatPct"]),
                d["threatMax"], r1(d["pctPerHit"]), S(d.get("tm"))]

    def team_row(t):
        # [name, types, turns, takenPct, kos, survives, hp, stats,
        #  obtainedAt, obtainedVia, requiresTrade, detail[]]
        st = t["stats"]
        return [S(t["name"]), [S(x) for x in t["types"]], r2(t["turns"]),
                r1(t["takenPct"]), t["kos"], 1 if t["survives"] else 0, t["hp"],
                [st["hp"], st["attack"], st["defense"], st["spAttack"],
                 st["spDefense"], st["speed"]],
                t["obtainedAt"], S(t["obtainedVia"]), 1 if t["requiresTrade"] else 0,
                [detail_row(d) for d in t["detail"]],
                S(t.get("starterLine")), [S(a) for a in t.get("alts", [])]]

    def counter_row(b):
        # [name, types, move, moveType, eff, min, max, critMax, turns, ohko,
        #  faster, threat, threatPct, pctPerHit, starterLine, alts, tm,
        #  requiresTrade, survives]
        # survives (index 18): does this pick WIN the 1v1 (KO the foe before being
        # KO'd), or is it ranked here only on paper offense while getting one-shot?
        # The rows are already ordered survivors-first (optimize.counter_survives);
        # the flag lets the app flag the losing picks so a reader never leads with one.
        return [S(b["name"]), [S(x) for x in b["types"]], S(b["move"]),
                S(b["moveType"]), b["eff"], b["dmgMin"], b["dmgMax"], b["critMax"],
                r2(b["turns"]), r2(b["ohko"]), 1 if b["faster"] else 0,
                S(b["threat"]), r1(b["threatPct"]), r1(b["pctPerHit"]),
                S(b.get("starterLine")), [S(a) for a in b.get("alts", [])],
                S(b.get("tm")), 1 if b.get("requiresTrade") else 0,
                1 if b.get("survives") else 0]

    out_encs = []
    for e in graph:
        rec = recs.get(e["id"])
        node = {
            "id": e["id"], "k": e["kind"], "st": e["stage"],
            "n": e["name"], "l": e["location"], "mx": e["maxLevel"],
        }
        if e.get("pic"): node["pic"] = e["pic"]
        if e["kind"] == "wild":
            node["m"] = e["method"]
            node["er"] = e.get("encounterRate", 0)
            node["w"] = [[S(w["name"]), [S(x) for x in dict.fromkeys(w["types"])],
                          w["minLevel"], w["maxLevel"], w["chance"]]
                         for w in e["wildMons"]]
        else:
            node["p"] = [[S(m["name"]), [S(x) for x in dict.fromkeys(m["types"])],
                          m["level"], m["stats"]["hp"],
                          [S(mv["name"]) for mv in m["moves"]],
                          S(m["nature"]), S(m["ability"]),
                          [m["stats"]["hp"], m["stats"]["attack"], m["stats"]["defense"],
                           m["stats"]["spAttack"], m["stats"]["spDefense"], m["stats"]["speed"]]]
                         for m in e["party"]]
            if e.get("starterVariant"): node["sv"] = e["starterVariant"]
            if e.get("items"): node["it"] = e["items"]
            if e.get("doubleBattle"): node["db"] = 1
        if rec:
            node["pl"] = rec["playerLevel"]
            node["bg"] = rec["badges"]
            node["team"] = [team_row(t) for t in rec["team"]
                            if suggestible(t["species"], e["stage"])]
            node["cnt"] = [[S(c["opponent"]), c["level"],
                            [S(x) for x in c["types"]], c["hp"],
                            c["chance"] if c["chance"] is not None else -1,
                            [counter_row(b) for b in c["best"]
                             if suggestible(b["species"], e["stage"])]]
                           for c in rec["counters"]]
            # a double battle's two-vs-two recommendation (optimize.double_plan):
            # node["dbl"] = [rounds, takenPct, survives(0/1), faints, members],
            #   member = [name, types, targetName, move, moveType, eff]
            if rec.get("double"):
                d = rec["double"]
                node["dbl"] = [r2(d["rounds"]), r1(d["takenPct"]),
                               1 if d["survives"] else 0, d["faints"],
                               [[S(m["name"]), [S(x) for x in m["types"]],
                                 S(m["target"]), S(m["move"]), S(m["moveType"]),
                                 m["eff"]] for m in d["members"]]]
        out_encs.append(node)

    stages = [{"id": s["id"], "name": s["name"], "chapter": s["chapter"],
               "badges": s["badges"], "level": s["level"], "gym": s.get("gym")}
              for s in __import__("progression").STAGES]

    # ---- per-section party recommendations, one set per starter
    def move_row(m):
        # [name, type, power, poolPP, used, left, basePP, refills, tmItem, src]
        return [S(m["name"]), S(m["type"]), m["power"], m["pp"], m["used"], m["left"],
                m.get("basePP", m["pp"]), m.get("refills", 0), S(m.get("tm")),
                S(m.get("src"))]

    def member_row(t):
        # [name, types, level, hp, lowestHpPct, fainted, obtainedAt, via, newHere, moves]
        return [S(t["name"]), [S(x) for x in t["types"]], t["level"], t["hp"],
                t["hpLeft"], t.get("fainted", 0), t["obtainedAt"], S(t["obtainedVia"]),
                1 if t["newHere"] else 0, [move_row(m) for m in t["moves"]]]

    def step_row(x):
        # [opp, lvl, by, move, moveType, eff, turns, switched, hpLeft, min, max,
        #  selfKO, n, handover, worstTaken, ohkoRisk, faint, tactics, foeHpLeft, leadFor]
        # tactics: League-only bag/setup use on this foe ("X Special ×2"), or -1
        # foeHpLeft: the foe's HP when this Pokemon's share ends, so the page can
        # say where a mid-fight handover happens (0: this step lands the KO)
        # leadFor (core approach): who is sent out first against this foe and switched
        # for `by` at once, for its share of the experience, or -1
        return [S(x["opp"]), x["lvl"], S(x.get("by")), S(x.get("move")),
                S(x.get("moveType")), x.get("eff", 1), x.get("turns", 0),
                1 if x.get("switched") else 0, x.get("hpLeft", 0),
                x.get("dmgMin", 0), x.get("dmgMax", 0), 1 if x.get("selfKO") else 0,
                x.get("n", 0), 1 if x.get("handover") else 0,
                x.get("worstTaken", 0), 1 if x.get("ohkoRisk") else 0,
                1 if x.get("faint") else 0, S(x.get("tactics")),
                x.get("foeHpLeft", 0), S(x.get("leadFor"))]

    def log_row(l):
        # [encName, id, kind, location, steps, healedAfter, wildCount, patchedAfter,
        #  levels, bag, expShare, ppUse]
        # patchedAfter: HP healed/revived from the bag after this fight, PP NOT
        # restored (between Elite Four members; sections.Member.patch_up)
        # levels (core approach, route fights only): [[name, level], ...] the six go
        # into this fight at, from the experience the fights before it paid
        # (core.FightLevels); 0 where a section has one level throughout
        # bag (core approach): [[item, who, 0 before the battle / 1 in it, move an Ether is
        # for or -1], ...] the plan uses here (field_bag.py), or 0
        # expShare: who holds the Exp. Share in this fight, or -1
        # ppUse: [[item, who, move or -1], ...] used once a League member is beaten, or 0
        return [S(l["enc"]), l["id"], S(l["kind"]), S(l["location"]),
                [step_row(x) for x in l["steps"]],
                S(l["healedAfter"]) if isinstance(l.get("healedAfter"), str)
                    else (1 if l.get("healedAfter") else 0),
                l.get("count", 0), 1 if l.get("patchedAfter") else 0,
                [[S(n), lv] for n, lv in l["levels"].items()] if l.get("levels") else 0,
                [[S(u["what"]), S(u["on"]), u["when"], S(u.get("move"))] for u in l["bagUse"]] if l.get("bagUse") else 0,
                S(engine.SPECIES[l["expShare"]]["name"]) if l.get("expShare") else -1,
                [[S(u["what"]), S(u["on"]), S(u["move"])] for u in l["ppUse"]] if l.get("ppUse") else 0]

    def merge_walks(log):
        """Interleaving scatters a map's wild battles between the trainers, which
        renders as forty one-line rows. Merge them back into one row per map,
        held at the position the walking starts."""
        import build_graph as _G
        out, idx = [], {}
        for l in log:
            if l["kind"] != "wild":
                out.append(l); continue
            g = l.get("group") or l.get("location") or "the area"
            if g in idx:
                tgt = out[idx[g]]
                tgt["count"] = tgt.get("count", 1) + l.get("count", 1)
                tgt["turns"] = round(tgt.get("turns", 0) + l.get("turns", 0), 1)
                if l.get("healedAfter") and not tgt.get("healedAfter"):
                    tgt["healedAfter"] = l["healedAfter"]
                for st in l["steps"]:
                    same = next((x for x in tgt["steps"]
                                 if x["opp"] == st["opp"] and x.get("by") == st.get("by")), None)
                    if same: same["n"] = same.get("n", 1) + st.get("n", 1)
                    else: tgt["steps"].append(dict(st))
            else:
                e = dict(l); e["steps"] = [dict(x) for x in l["steps"]]
                e["enc"] = "Walking " + _G.pretty_location(g)
                idx[g] = len(out); out.append(e)
        for e in out:
            if e["kind"] == "wild":
                e["steps"].sort(key=lambda x: -x.get("n", 1))
        return out

    def bench_row(b):
        return [S(b["name"]), [S(x) for x in b["types"]], b["soloTurns"],
                b["soloFailed"], S(b["via"])]

    used_maps = set()

    # ---- the completionist route, sliced per section leg. The section
    # battles are simulated in route order (sections.py reads route.json),
    # so a leg's fights and the route's trainer stops line up one to one:
    # a leg's slice runs through its last trainer stop, and the pickups,
    # catches and events in between land exactly where they happen.
    import collections as _c
    route_steps_by_stage = {st["stage"]: st["steps"] for st in route["stages"]}
    bike_notes = _bike_notes(route)

    def path_runs(path):
        out = []
        for m, x, y in path:
            if not out or out[-1][0] != m: out.append([m, []])
            out[-1][1].extend((x, y))
        return out

    def clusters_of(seq):
        """Stitch a leg's adjacent outdoor maps back together: maps joined by
        a connection are placed at their true relative offsets, so the ground
        reads continuously across the boundary instead of being cut into
        separate pictures. Interiors stay singletons. Tile coordinates."""
        conns = mapart.get("connections", {})
        dims = mapart["maps"]
        seqset, seen, out = set(seq), set(), []
        for m in seq:
            if m in seen: continue
            comp, queue = {m: (0, 0)}, [m]
            while queue:
                a = queue.pop()
                ax, ay = comp[a]
                aw, ah = dims[a]["w"] // 16, dims[a]["h"] // 16
                for d, off, nb in conns.get(a, []):
                    if nb not in seqset or nb in comp: continue
                    bw = dims[nb]["w"] // 16; bh = dims[nb]["h"] // 16
                    if d == "down":    bx, by = ax + off, ay + ah
                    elif d == "up":    bx, by = ax + off, ay - bh
                    elif d == "right": bx, by = ax + aw, ay + off
                    elif d == "left":  bx, by = ax - bw, ay + off
                    else: continue
                    comp[nb] = (bx, by); queue.append(nb)
            minx = min(x for x, _ in comp.values())
            miny = min(y for _, y in comp.values())
            out.append([[n, x - minx, y - miny]
                        for n, (x, y) in sorted(comp.items(),
                                                key=lambda kv: seq.index(kv[0]))])
            seen |= set(comp)
        return out

    # ---- heal stops: the leg-ending heals as explicit, tickable nodes,
    # pinned at the Center door (or the spa / Purified Zone tile) the walk
    # actually passes. Synthesized here; the route itself is untouched.
    import route_order as _R
    import world as _W
    import build_graph as _BG
    center_door = {}
    for _nm, _mj in _R.maps().items():
        for _w in _mj.get("warp_events", []):
            _dm = _w.get("dest_map") or ""
            if "_POKEMON_CENTER" in _dm and _dm.endswith("_1F"):
                center_door.setdefault(_nm, (_w.get("x", 0), _w.get("y", 0)))
    pretty2map = {_BG.pretty_location(m): m for m in center_door}
    special_spot = {}
    for _nm, _key in (("PokemonTower_5F", "Purified"),
                      ("OneIsland_KindleRoad_EmberSpa", "")):
        _mj = _R.maps().get(_nm) or {}
        _pick = None
        for _ce in _mj.get("coord_events") or []:
            if _key in (_ce.get("script") or ""):
                _pick = (_ce.get("x", 0), _ce.get("y", 0)); break
        if not _pick and (_mj.get("warp_events") or []):
            _w0 = _mj["warp_events"][0]
            _pick = (_w0.get("x", 0), _w0.get("y", 0))
        special_spot[_nm] = _pick or (0, 0)

    def heal_site(hz):
        if "Purified" in hz:
            return ("PokemonTower_5F",) + special_spot["PokemonTower_5F"]
        if "Ember Spa" in hz:
            return ("OneIsland_KindleRoad_EmberSpa",) + special_spot["OneIsland_KindleRoad_EmberSpa"]
        core = hz.split("you land at the ", 1)[-1]
        core = core.replace(" Pokémon Center", "").strip()
        mp = pretty2map.get(core)
        return ((mp,) + center_door[mp]) if mp else None

    _settled, _healed = {}, {}
    def _before(step):
        """What a detour made just before this route step may use (mart_paths.settled)."""
        if not _settled:
            done = []
            for st in route["stages"]:
                for s in st["steps"]:
                    _settled[id(s)] = len(done); done.append(s)
            _settled["steps"] = done
        return mart_paths.settled(_settled["steps"][:_settled[id(step)]])

    def heal_stop_for(leg, last, after, stage, towns):
        """The heal a leg ends at, as a stop on the walk between the route steps `last` and
        `after`, and `after`'s own walk from there, (path, steps), or None where it starts
        with a flight. `towns`: where the run shops on that walk."""
        hz = leg.get("endsAt")
        site = heal_site(hz) if hz else None
        if not site: return None, None
        key = (hz, id(last), id(after), towns)
        if key not in _healed:
            there = on = None
            if "flying" not in hz and last:
                ground = _before(after or last)
                here = last["path"][-1] if last["path"] else [last["map"], *last["at"]]
                there = mart_paths.to_heal(tuple(here), tuple(site), stage, ground)
                if after and after["path"] and not any(isinstance(after.get(k), str) for k in ("fly", "teleport", "dig")):
                    more = mart_paths.resume(tuple(site), after["path"], stage, ground, towns)
                    on = more and (more[0], after["walk"] + more[1])
            _healed[key] = there or ([], 0), on
        (path, walk), on = _healed[key]
        return {"kind": "heal", "what": f"Heal up — {hz}", "map": site[0], "at": list(site[1:]),
                "walk": walk, "path": path}, on

    def heal_at(hz, steps, end):
        """Where in the section's steps a leg-end heal after steps[:end] belongs: (the step
        it goes before, True where the route heals there itself). A heal reached by flying
        is made where the walk flies, which may be a stop later (the President's Master
        Ball). Where the route goes back to that same Center before the next fight
        (tour.py's heal before a boss), one heal is enough, unless a wild hunt lies between."""
        site = heal_site(hz)
        for k in range(end, len(steps)):
            s = steps[k]
            if site and "flying" in hz and s.get("fly") == site[0]: return k, False
            if site and s["kind"] == "heal" and s["map"] == site[0]: return k + 1, True
            if s["kind"] in ("trainer", "catch", "scripted") or balls.scripted_battle(s): break
        return end, False

    def late_note(s):
        """The prize desk is a Celadon stop, but Porygon waits: say so on the spot."""
        late = " and ".join(engine.SPECIES[sp]["name"] for sp in ENDGAME_ONLY)
        return (f"Leave {late} until after the League."
                if s["map"] == "CeladonCity_GameCorner_PrizeRoom" and late else None)

    def oak_note(s):
        """The lab has no Oak in it at first: he only comes when you step on Pallet Town's
        north exit (data/maps/PalletTown/map.json, PalletTown_EventScript_OakTriggerLeft and
        ...Right), and his script walks you back to the lab."""
        return ("Oak isn't in the lab yet. First walk out of Pallet Town's north exit, towards "
                "Route 1: he stops you there and takes you to the lab."
                if s["what"] == strip.STARTER_STOP else None)

    _to_sell = _E.finds_to_sell(graph, route)
    _sale_of = {nm: yen for _st, _i, nm, yen in _to_sell}
    def keep_note(s):
        """What a find that is not used on the spot is for: money, or the levels before the League."""
        if s["kind"] not in ("item", "hidden"): return None
        if s["what"] in _sale_of:
            return f"Its only use is the money: sell it at a Poké Mart for ¥{_sale_of[s['what']]:,}. The plan counts on that."
        if s["what"] == candies.WHAT:
            return "Keep it for the last levels before the League, where a level takes longest to train."
        return None

    _species = {v["name"]: k for k, v in engine.SPECIES.items()}
    _avail = progression.full_availability()
    _runs = [(st, r) for by in secs["sections"].values() for st, r in by.items()] + [
        (st, o["result"]) for by in ((secs.get("core") or {}).get("options") or {}).values()
        for st, opts in by.items() for o in opts]
    def aide_note(s):
        """What an Oak's aide asks for, and what his coin does. Who holds the coin differs
        by run, so the app says that from the section's "ac" row."""
        if not aides.is_aide(s): return None
        need, got = aides.species_needed(s["map"]), aides.species_caught(route, _species, s["map"])
        note = (f"Oak's aide gives it once you have caught {need} species. "
                f"This route's catches, gifts and trades come to {got} by here")
        if got < need:
            least = min(aides.caught_in_run(r, st, route, _species, _avail, s["map"]) for st, r in _runs)
            note += f", and your party's evolutions bring it to {least} or more"
            if least < need: note += f": check your Pokédex, and catch up to {need - least} more first"
        return note + "." + (" It doubles prize money, but only in a battle where its holder "
                             "is sent out." if s["map"] == COIN_MAP else "")

    def pack_stop(s, path=None, walk=None):
        # [kind, what, map, x, y, walk, flyLanding, pathRuns, species, buried,
        #  renewable, hunt, note, huntHi, teleportLanding, digLanding, boulderPaths,
        #  presses, train, mart]
        # mart (slot 19): 0, or on a Mart stop (balls.py) [shop name, yen, [[item name,
        # count, yen], ...], balls more the catches ahead want than the money buys,
        # [the one-chance catch whose balls the buy holds, how often in 100 they are
        # enough, 1 if it is there again after a run (a bird)] or 0, the
        # section it is in, 1 where the healing items' money is why the balls were cut, [the
        # bird thrown at with Ultra Balls first, how many of them are bought here (0: the
        # Poké Balls that follow them)] or 0, [how many of the rows are balls (they come first:
        # the rest is healing.py's), healing items the money did not reach, rows for the
        # League alone], [[find with no other use, count, yen], ...] sold here
        # (economy.sales)] -- one run's shopping list, made where the walk to the next
        # stop passes the shop's town; the stop stands at the shop's door, its walk is that
        # one as far as the door, and the next stop's sets off from there. A flight, Teleport
        # or Dig that walk opens with stays in the next stop's slots: the page shows it first
        # (playNodes). The section
        # is part of its tick (the page's stopKey): the same buy at the same door comes
        # again in a later section.
        # train (slot 18): 0, or on a Train stop (train_stops.py) [index of its row in
        # the section's "tr", [[area, method, fromLevel, toLevel], ...], town] -- where
        # to make the grind, in order; the list is empty where the itinerary names no
        # area the player has reached. town: 0, or the map of the PC the Pokemon comes
        # out of on the walk to the next stop, where it is not along before that: the
        # grind is made after that PC.
        # boulderPaths (slot 16): flat [x0,y0,...] polylines for a Strength-boulder
        # push, drawn on this stop's own map; empty for every other stop.
        # presses (slot 17): [[x,y],...] secret-switch statue tiles this leg flips
        # (the Pokémon Mansion), drawn as a switch marker on this stop's map so the
        # door past it reads as "press first"; empty everywhere else.
        # flyLanding (Fly, 20+), teleportLanding (Teleport, 7+) and digLanding
        # (Dig/Escape Rope out of a single-entrance cave, 9+) each mean "this leg
        # is a jump, landing at this map", kept in separate slots so the app can
        # label the hop correctly. A stop carries at most one of the three.
        return [S(s["kind"]), S(s["what"]), s["map"], s["at"][0], s["at"][1],
                s["walk"] if walk is None else walk, s["fly"] if isinstance(s.get("fly"), str) else 0,
                path_runs(s["path"] if path is None else path),
                [S(x) for x in s.get("species", [])],
                1 if s.get("underfoot") else 0,
                S(s.get("renewable")), s.get("hunt", 0),
                S(" ".join(filter(None, [s.get("note") or oak_note(s) or late_note(s) or aide_note(s) or keep_note(s),
                                         bike_notes.get(id(s)),
                                         # the plan throws it at nothing (balls.RESERVED)
                                         s["what"] == balls.MASTER_STOP and
                                         f"Keep it in the bag: the guide saves the Master Ball for {balls.RESERVED} and throws it at nothing on the way."])) or None),
                s.get("huntHi", 0),
                s["teleport"] if isinstance(s.get("teleport"), str) else 0,
                s["dig"] if isinstance(s.get("dig"), str) else 0,
                s.get("boulderPaths") or [],
                s.get("presses") or [],
                [s["train"][0], [[S(a), S(m), lo, hi] for a, m, lo, hi in s["train"][1]],
                 s["train"][2] or 0]
                if s.get("train") else 0,
                [S(s["mart"][0]), s["mart"][1], [[S(b), n, yen] for b, n, yen in s["mart"][2]], s["mart"][3],
                 # the long catch this buy holds the balls of, how often they are enough (balls.sure_of), and if it can be had again
                 [S(s["mart"][4]), round(balls.sure_of(s["mart"][4]) * 100), 1 if s["mart"][4] in balls.BIRDS else 0] if s["mart"][4] else 0, s["mart"][5], s["mart"][6],
                 [S(s["mart"][7][0]), s["mart"][7][1]] if s["mart"][7] else 0, s["mart"][8],
                 [[S(nm), n, yen] for nm, n, yen in s["mart"][9]]]
                if s.get("mart") else 0]

    def mart_stops(legs, steps, buys, broke, heals, heal_cut, stage, walks, sold):
        """Put one run's shopping of a section, its Poké Balls and healing items (`heals`),
        into `legs` (in place), each shop door as one list and a stop of its own just before
        the route step whose walk passes it (balls.plan_run
        buys there). Like a Train stop it is no route step: route.json's walk stays, and
        the page's is cut in two at the shop's door (mart_paths.py): the first part is this
        stop's, the rest goes in `walks` {id(route step): (path, steps)}. `steps`: the section's
        route steps, the objects the legs hold.
        `broke`, `heal_cut`: the plan's passes the money cut short. `sold`: economy.sales."""
        sold = dict(sold)
        # one visit for all the floors of Celadon's Dept. Store: a door, not a counter
        doors = _c.defaultdict(set)
        for b in buys + heals: doors[(b["step"], balls.door(b["mart"])[0])].add(b["mart"])
        by_step = {(i, tuple(sorted(ms))): [b for b in buys if b["step"] == i and b["mart"] in ms]
                   for (i, _), ms in doors.items()}
        # two shops on one walk are visited in the order it reaches their towns
        reached = lambda b: (b[0][0], mart_paths.enters(steps[b[0][0]]["path"], balls.door(b[0][1][0])[0]), b[0][1])
        for (i, marts), bs in sorted(by_step.items(), key=reached):
            mp, at = balls.door(marts[0])
            hs = [h for h in heals if h["step"] == i and h["mart"] in marts]
            # what the money cut, on any floor: one where nothing was bought is in no `marts`
            here = lambda x: x["step"] == i and balls.door(x["mart"])[0] == mp
            rows, short = balls.basket(bs, hs), [x for x in broke if here(x)]
            path, n = walks.get(id(steps[i]), (steps[i]["path"], steps[i]["walk"]))
            to_door, paces, on, more = mart_paths.split(path, (mp, *at), stage) or ([], 0, path, 0)
            walks[id(steps[i])] = on, n + more - paces
            stop = {"kind": balls.MART, "what": balls.what(rows), "map": mp, "at": at, "walk": paces, "path": to_door,
                    "mart": [balls.shop_name(marts), sum(yen for *_, yen in rows), rows,
                             sum(x["missing"] for x in short),
                             next((b["sure"] for b in bs if b.get("sure")), None), stage,
                             # 1 where a cut pass left a ball's price for the healing items; 0 where it took everything
                             int(any(x["pocket"] >= balls.price(x["ball"]) for x in short)),
                             # the better balls for the last bird, or Poké Balls to follow them (balls.with_ultras)
                             next(([b["ultras"], b["count"]] for b in bs if b.get("ultras")),
                                  next(([b["sure"], 0] for b in bs if b.get("backup")), 0)),
                             # how many of the rows are balls, how many healing items the money cut,
                             # how many rows are for the League alone
                             [len({b["ball"] for b in bs}),
                              sum(x["missing"] for x in heal_cut if here(x)),
                              len({h["item"] for h in hs if h.get("league")} - {h["item"] for h in hs if not h.get("league")})],
                             # what is sold here, at the first shop of a walk that passes two
                             sold.pop((stage, i), [])]}
            li, si = next((li, si) for li, stops in enumerate(legs) for si, s in enumerate(stops) if s is steps[i])
            legs[li].insert(si, stop)

    # ---- Train stops (train_stops.py): the grind a section bills, as a step of the walk
    _itin = (json.load(open(f"{OUT}/training.json"))["itineraries"]
             if os.path.exists(f"{OUT}/training.json") else {})
    # (area, method) as training.py names a grind spot -> (the stage that opens it, its map)
    _folder_of = _W._const_to_folder()
    _wild_area = {(n.get("location") or n.get("name"), n.get("method")):
                  (n.get("stage", 99), _folder_of.get((n.get("id") or "").split(":")[1]))
                  for n in graph if n.get("kind") == "wild" and (n.get("id") or "").count(":") >= 1}

    def train_stop(stage, walks, i, entry, before, after, town):
        """The Train stop for a section's i-th training row. It stands where the player
        already is (where the walk to the next stop sets off, else the stop before it): the
        walk is not re-routed to the grind, the stop only names it.

        An area is named if an earlier section opened it (encounters.json's stage, the
        gate the grind simulator uses), or this section did and the walk has been on
        its map by now. Route 22's grass opens in the Route 22 section, but a stop
        made in Viridian before the walk gets there does not send the player to it."""
        # the walk to the next stop counts too, unless that stop is a fight: a
        # trainer's sight line may stand between the player and the grass
        ahead = [after] if after and after["kind"] not in ("trainer", "scripted") else []
        walked = {m for s in before + ahead for m in [s["map"]] + [p[0] for p in s["path"]]}
        def behind(area, method):
            opened, folder = _wild_area.get((area, method), (99, None))
            return opened < stage or (opened == stage and folder in walked)
        # where the walk to the next stop sets off from, which is on this leg's maps;
        # a Fly, Teleport or Dig there starts at its landing, so then the stop before
        hop = after and any(isinstance(after.get(k), str) for k in ("fly", "teleport", "dig"))
        path = after and walks.get(id(after), (after["path"],))[0]
        if path and not hop: mp, at = path[0][0], path[0][1:3]
        elif before: mp, at = before[-1]["map"], before[-1]["at"]
        else: mp, at = (after["map"], after["at"]) if after else (None, [0, 0])
        return {"kind": train_stops.KIND, "what": train_stops.what(entry), "map": mp,
                "at": list(at), "walk": 0, "path": [],
                "train": [i, train_stops.areas(entry, _itin, behind), town]}

    def leg_rows(sec, stage, held, plan):
        """A section split at its full heals. Each leg carries its own roster
        ledger and log slice, so no PP bar shown ever spans a heal. `held`: who is in
        the party at each step of the section (playthrough.Player.held), or None on
        the pass that finds it out. `plan`: the run's Poké Ball plan (balls.plan_run)."""
        legs = sec.get("legs") or [{
            # a section with no battles at all still renders as one (empty) leg
            "title": None, "endsAt": None, "rows": len(sec["log"]),
            "battles": sec["battles"], "opposingMons": sec["opposingMons"],
            "wildBattles": sec.get("wildBattles", 0), "turns": sec["turns"],
            "wildTurns": sec.get("wildTurns", 0), "faints": sec["faints"],
            "unanswered": sec["unanswered"], "team": sec["team"]}]
        steps = route_steps_by_stage.get(stage, [])
        out, i0, cursor = [], 0, 0
        cut = []
        # the walks a heal or a shop on the way changes: {id(route step): (path, steps)}
        walks = {}
        landed = []       # a heal where the next leg's first walk lands: listed there, after the flight
        for li, leg in enumerate(legs):
            chunk = sec["log"][i0:i0 + leg["rows"]]; i0 += leg["rows"]
            merged = merge_walks(chunk)
            fights = sum(1 for l in merged if l["kind"] != "wild")
            end, seen = cursor, 0
            while end < len(steps) and seen < fights:
                if steps[end]["kind"] == "trainer": seen += 1
                end += 1
            if li == len(legs) - 1: end = len(steps)
            by_route = False
            if leg.get("endsAt"): end, by_route = heal_at(leg["endsAt"], steps, end)
            stops = landed + steps[cursor:end]; cursor = end; landed = []
            after = steps[end] if end < len(steps) else None
            hs, on = heal_stop_for(leg, steps[end - 1] if end else None, after, stage,
                                   tuple(sorted({balls.door(b["mart"])[0] for b in plan["buys"] + plan["heals"]
                                                 if b["stage"] == stage and b["step"] == end})))
            # don't synthesize a leg-end heal the route already walks to: the
            # deliberate heals (insert_heal) put a real heal stop at the same
            # Center, and two would draw two pins and double every callout
            if hs and not by_route and not any(str(x.get("kind")) == "heal"
                                               and x.get("map") == hs.get("map") for x in stops):
                if after and after.get("fly") == hs["map"]: landed = [hs]
                else: stops = stops + [hs]
                if on: walks[id(after)] = on
            cut.append((leg, merged, list(stops)))
        train_stops.insert([stops for _, _, stops in cut], sec,
                           lambda *a: train_stop(stage, walks, *a), steps, held)
        walk_of = lambda s: walks.get(id(s), (s["path"], s["walk"]))
        mart_stops([stops for _, _, stops in cut], steps, *([x for x in plan[k] if x["stage"] == stage]
                                                             for k in ("buys", "broke", "heals", "healCut")), stage, walks,
                   _E.sales(_to_sell, [(b["stage"], b["step"]) for b in plan["buys"] + plan["heals"]]))
        for leg, merged, stops in cut:
            # this leg's maps in the order the walk meets them, with the
            # walk itself as polyline runs per map
            seq, segs = [], _c.defaultdict(list)
            for s in stops:
                for name, coords in path_runs(walk_of(s)[0]):
                    if name not in mapart["maps"]: continue
                    if name not in seq: seq.append(name)
                    segs[name].append(coords)
                mp = s["map"]
                if mp in mapart["maps"] and mp not in seq: seq.append(mp)
            used_maps.update(seq)
            ambient = route.get("renewables", {})
            amb = [[mp, a[0], a[1], S(a[2]), S(a[3])]
                   for mp in seq for a in ambient.get(mp, [])]
            packed_log = [log_row(l) for l in merged]
            # Danger radar, derived from the packed steps the app renders (step_row
            # slots: hpLeft=8, ohkoRisk=15, faint=16): count opponents that can
            # one-shot a mon, steps that end on a thin margin (thin_margin) and
            # fights that finish on fumes, then a leg tier of 3 (lose a mon / no
            # answer) > 2 (OHKO risk) > 1 (thin margin or close) > 0 (safe).
            # A thin step is not also counted as close.
            ohko = sum(1 for lg in packed_log for s in lg[4] if s[15])
            thin = sum(1 for lg in packed_log for s in lg[4] if thin_margin(s))
            close = sum(1 for lg in packed_log for s in lg[4]
                        if not s[16] and not s[15] and 0 < s[8] < CLOSE_HP_PCT
                        and not thin_margin(s))
            u, f = leg["unanswered"], leg["faints"]
            dg = 3 if (u or f) else 2 if ohko else 1 if (close or thin) else 0
            # The sim names a leg after its battles, so a leg that also threads a
            # multi-floor dungeon with no trainers (Seafoam Islands) gets titled after
            # the routes its trainers sit on, hiding the dungeon. Append the dungeon
            # name so the subsection is findable. (A fully separate dungeon leg needs
            # the route de-fragmentation; this at least labels where Seafoam lives.)
            import build_graph as _BGt
            _floors = _c.defaultdict(set)
            for _m in seq:
                _b = re.sub(r"_(B?\d+F)$", "", _m)
                if _b != _m:
                    _floors[_b].add(_m)
            _ti = str(leg["title"] or "")
            for _b, _fs in _floors.items():
                if len(_fs) >= 3:
                    _dn = _BGt.pretty_location(_b)
                    if _dn and _dn not in _ti:
                        _ti = (_ti + " · " + _dn) if _ti else _dn
            out.append({
                "ti": S(_ti), "hz": S(leg.get("endsAt")),
                "cold": 1 if leg.get("cold") else 0,
                "b": leg["battles"], "om": leg["opposingMons"],
                "wb": leg["wildBattles"], "t": leg["turns"],
                "wt": leg["wildTurns"], "f": f, "u": u,
                # Danger radar: tier 0-3 + the OHKO-risk / close-fight counts.
                "dg": dg, "ok": ohko, "cf": close, "tm": thin,
                "st": sum(walk_of(s)[1] for s in stops),
                "team": [member_row(t) for t in leg["team"]],
                "log": packed_log,
                "rt": [pack_stop(s, *walk_of(s)) for s in stops],
                "amb": amb,
                # (spotted.redraw corrects the walks in "rt", "st" and "mp" at the end, and adds
                # "up": the trainers who walk up to the player, and where they then stand)
                "mp": [[mp, segs.get(mp, [])] for mp in seq],
                "cl": clusters_of(seq),
            })
        return out

    def stop_places(row, stage):
        """Route step -> its stop, counted through the section's legs, which add heal stops."""
        rt = [x for leg in row["legs"] for x in leg["rt"]]
        at, j = [], 0
        for x in route_steps_by_stage[stage]:
            while rt[j][:5] != pack_stop(x)[:5]: j += 1
            at.append(j); j += 1
        return at

    # ---- the party strip: who sits where at each stop (strip.py)
    from sections import pc_on_walk
    def line(i): return C.line_root(_species[pool[i]])

    STONE_WARN = re.compile(r" — teach .+ BEFORE using the stone")
    _walks = spotted.Walks(route)
    _grind = {}      # id(a run's solved sections) -> (them, its evolution grind plans)
    def pack_run(per_stage, purchases, starter, picks, idle=(), held=None, six=()):
        """`picks`: the run's one-time choices by display name. `idle`: (section, line root) of each fill-in that stays in the PC (spares.py).
        `held`: section -> who is in the party at each of its steps, from the pass before
        (below); the Train stops are placed by it."""
        solved, rows = per_stage, {}
        ball_plan = _E.ball_plan(graph, route, starter, solved, six)
        # a stone evolution waits until its stone is bought or found (stones.py)
        evos = stones.dex_rows(per_stage, *stones.plan(per_stage, route), route)
        # once per run: a re-pack (`idle`) changes no party, level or evolution row
        if id(solved) not in _grind:
            _grind[id(solved)] = (solved, evo_grind.plans(solved, evos, route, _avail))
        grind = _grind[id(solved)][1]
        # A Pokédex evolution the ball plan later takes out of the PC as its catcher holds
        # more moves than four by then: its evolution row says which one to keep.
        keep_note, catcher = {}, {}
        for c in ball_plan["catches"]:
            f = c.get("fetch")
            if f and f.get("caughtAs"):
                for mv in balls.used_by(c, f["name"]):
                    catcher.setdefault(C.line_root(_species[f["caughtAs"]]), {}).setdefault(mv, f["level"])
            if f and f.get("keep") and f.get("caughtAs"):
                # one row per move it is fetched to use: a line that sleeps one catch and
                # paralyses or weakens the next keeps each
                for mv in balls.used_by(c, f["name"]):
                    keep_note.setdefault(C.line_root(_species[f["caughtAs"]]), {}).setdefault(mv, (c["species"], c["stage"]))
        def noted(r, stage):
            root = C.line_root(_species[r["to"]]) if r["to"] in _species else None
            ks, note = keep_note.get(root, {}), r.get("note")
            # sections.dex_evolutions tells a stone evolution that learns nothing more to
            # be taught its attacks first. One the ball plan fetches is used for the moves
            # it has at that level, and is never sent to fight: the row says that instead.
            if note and STONE_WARN.search(note) and catcher.get(root):
                mvs, lv = sorted(catcher[root]), min(catcher[root].values())
                note = STONE_WARN.sub(f": the guide only uses this one to catch others, at Lv {lv} with "
                                      + ", ".join(mvs[:-1]) + (" and " if mvs[1:] else "") + mvs[-1]
                                      + ", so it needs no other move first", note)
            return " ".join(x for x in [note] + [
                f"Keep {mv} when it asks which move to forget: the guide catches {wild} with it."
                for mv, (wild, at) in ks.items() if stage <= at] if x) or None
        got = strip.handed_over(route, _avail, _species, starter)
        plans, forms, in_pc = strip.held(
            per_stage, route, got, _species, _R.battle_key,
            {st: [(_species[r["from"]], _species[r["to"]]) for r in rs] for st, rs in evos.items()},
            # not the stone of a spare a trade asks for: that one is never seated
            {_species[n]: tuple(p["at"][0][:2]) for p in purchases if p.get("item") in stones.STORE_STONES
             and not p.get("trade") for n in p["teaches"]}, picks)
        per_stage = {k: {**sec, "partyPlan": [p for p in plans[int(k)]
                                              if (int(k), C.line_root(p["species"])) not in idle]} if sec else sec for k, sec in per_stage.items()}
        order = sorted(int(k) for k, v in per_stage.items() if v)
        def in_the_pc(x, stage):
            """A helper's `boxed` pair. One who walks in with the last party (field_moves'
            `untilPc`) holds the seat of a member still in the PC, which is there in the form
            the player last had it in, not the one this section trains it to."""
            was = in_pc[stage].get(C.line_root(_species[x["boxed"][1]])) if x.get("untilPc") else None
            return [engine.SPECIES[was]["name"] if was else x["boxed"][0], x["boxed"][1]]
        def before(stage):
            """The section the player comes into this one from, and its number."""
            k = order.index(int(stage))
            if not k: return None, None
            return per_stage.get(order[k - 1], per_stage.get(str(order[k - 1]))), order[k - 1]
        for stage, sec in per_stage.items():
            if not sec: continue
            here = coming_in(*before(stage))
            rows[str(stage)] = {
                "lv": sec["level"], "bg": sec["badges"], "b": sec["battles"],
                "wb": sec.get("wildBattles", 0), "wt": sec.get("wildTurns", 0),
                # Pokedex evolutions: [from, to, how, note, grindSeconds] -- the
                # last is 0 when the run's parties already reach it
                # (sections.price_dex_evos)
                "de": [[S(r["from"]), S(r["to"]), S(r["how"]), S(noted(r, int(stage))),
                        r.get("sec", 0)]
                       for r in evos[int(stage)]],
                # the grind plan of each level-up row of "de", by its `to` (evo_grind.pack
                # has the field map): what to raise, where, alone or switching, the time
                "gp": [evo_grind.pack(p, S) for p in grind.get(int(stage), [])],
                # evolutions not to grind for, a later catch being quicker (sections.
                # run_dex_rows): [from, to, the section of the catch, where]
                "dw": [[S(w["from"]), S(w["to"]), w["stage"], S(pretty_location(w["map"]))]
                       for w in sec.get("dexWaits", [])],
                "wp": [[S(w["map"]), S(w["lead"]), w["battles"],
                        [[S(r["name"]), r["level"], r["share"], S(r["by"]),
                          r["turns"], r["dmg"], r["hp"],
                          1 if r["faster"] else 0, 1 if r["walled"] else 0,
                          # to run from it: the first try's chance, the share that hold the lead there
                          r["run"], r["held"]]
                         for r in w["rows"]]]
                       for w in sec.get("wildPlan", [])],
                "om": sec["opposingMons"], "t": sec["turns"], "f": sec["faints"],
                "u": sec["unanswered"], "nb": 1 if sec.get("noBattles") else 0,
                "hm": [[S(h["name"]), S(h["hm"]), S(h["by"]), S(h["how"]),
                        S(h["gave"]), S(h["badge"]), S(h.get("why", "")),
                        S(h.get("gaveBack")), 1 if h.get("permanent") else 0]
                       for h in sec.get("hms", [])],
                "kit": [[S(k["name"]), S(k["hm"]), k["from"]]
                        for k in sec.get("hmKit", [])],
                # Teleport carrier for the legs the route teleports on (or 0):
                # [moveName, carrier, how]. It's a field move like the HMs but not
                # an HM item, so it rides in its own slot, not the "hm" list.
                "tp": ([S(sec["teleport"]["name"]), S(sec["teleport"]["by"]),
                        S(sec["teleport"]["how"])] if sec.get("teleport") else 0),
                "keep": [[S(k["name"]), k["next"], S(k["nextName"]), k["nextLevel"],
                          k["gap"], k["times"], S(k["why"]), S(k.get("becomes"))]
                         for k in sec.get("keep", [])],
                # full six-slot party: [name, role 0 fight/1 hm/2 next,
                #                       hmMoves, nextStage, level, becomes,
                #  [stop that hands it over or -1, what you call it until the next stop or
                #   -1, the stop it is `name` from or -1 for not in this section], or 0
                #  where it is `name` and in hand all along] (strip.py). A fourth number is the
                #  stop that really hands it over: a spare catch has its slot there, so the
                #  first is the stop whose walk passes the PC it comes out at, or past the
                #  section's last for the next section (spares.py)
                "pp": [[S(p["name"]), {"fight": 0, "hm": 1, "next": 2}[p["role"]],
                        [S(h) for h in p["hms"]], p.get("nextStage", 0), p["level"],
                        S(p.get("becomes")), 0]
                       for p in sec.get("partyPlan", [])],
                "bench": [bench_row(b) for b in sec["bench"]
                          if suggestible(b["species"], stage)],
                "legs": leg_rows(sec, int(stage), held and held.get(int(stage)), ball_plan),
                # least-training objective: who has to be ground up to field this
                # party -- [name, fromLevel, toLevel, grindTurns, returning 0/1,
                #           grindSeconds, beforeFight, beforeFightName, candies]
                # beforeFight: the battle id (a log row's slot 1) this grind is made
                # just before, partway through the section (core.FightLevels), or 0
                # for one made before the section starts
                # candies: the levels at the end that Rare Candies give (candies.py), not
                # in the turns or the time
                "tr": [[S(b["name"]), b["from"], b["to"], b["turns"],
                        1 if b["returning"] else 0, b.get("sec", 0),
                        b.get("before", 0), S(b.get("beforeName")), b.get("candies", 0)]
                       for b in sec.get("training", [])],
            }
            if any(p["joins"] is not None or p["was"] for p in sec["partyPlan"]):
                at = stop_places(rows[str(stage)], int(stage))
                for row, p in zip(rows[str(stage)]["pp"], sec["partyPlan"]):
                    if p["joins"] is not None or p["was"]:
                        row[6] = [-1 if p["joins"] is None else at[p["joins"]], S(p["was"]),
                                  -1 if p["until"] is None else at[p["until"]]]
            ap = sec.get("approach")
            if ap:
                # core approach only: [levelTheLedgerReached, levelAfterThisSection,
                #                      [specialist names], [[name, its level without the
                #                      evolution grinds, its level here]] where the section
                #                      can't be cleared without them: the same level where
                #                      they only level up too late on the way] (core.solve_core_run)
                short = ap.get("needsGrinds") or {}
                rows[str(stage)]["ap"] = [ap["ledgerLevel"], ap["levelAfter"],
                                          [S(engine.SPECIES[sp]["name"]) for sp in ap["specialists"]],
                                          [[S(t["name"]), short[r], t["level"]] for t in sec["team"]
                                           if (r := C.line_root(t["species"])) in short]]
            coin = sec.get("amulet")
            if coin:
                # who holds the Amulet Coin (amulet.py), from its pickup on, in both
                # approaches: [holder at the section's start or -1, moves, fights that pay
                # the normal prize, the pickup's stop or -1]. A move is [stop (-1: as the
                # section starts), to, from, 1 the old holder goes in the PC there]; to or
                # from is -1 for the bag. Stops and fights count through the section's legs.
                stops = route_steps_by_stage[int(stage)]
                at = stop_places(rows[str(stage)], int(stage))
                rows[str(stage)]["ac"] = [
                    S(coin["holds"]),
                    [[-1 if x["i"] < 0 else at[x["i"]], S(x["to"]), S(x["from"]),
                      1 if x["leaves"] else 0] for x in coin["moves"]],
                    [at[i] for i, x in enumerate(stops) if x.get("enc") in coin["plain"]],
                    next((at[i] for i, x in enumerate(stops) if x["map"] == COIN_MAP), -1)]
            if sec.get("earlyFly"):
                # maximalist approach only: [who makes the section's first flights, how many],
                # before the route hands the section's own Fly carrier over
                rows[str(stage)]["ef"] = [S(sec["earlyFly"]["by"]), sec["earlyFly"]["hops"]]
            helpers = {**(sec.get("earlyMoves") or {}), **(sec.get("walkMoves") or {})}
            if helpers:
                # who does a field move until the route hands the section's carrier over
                # (field_moves.py), or one it has no carrier for: [move, who, section it was
                # caught in or 0 if already used, 0 a member / 1 only along to do it / 2 a
                # member whose moves here leave it out, stop of its last use, town whose PC it
                # comes out of or 0, [stop or -1 for a later section's, town, [member to take
                # out as you have it, as the section calls it] or -1, section] it goes back in
                # or 0, 1 the next section wants it too, what you call it at its first use or
                # -1 for `who`, [stop it joins at, place in pp it takes or -1 for a seat of its
                # own, fill-in it keeps in the PC or -1, 1 that fill-in comes in with the
                # party so it is put in the PC, 0 it is there already(, 1 the PC holds
                # another of the fill-in's name, spares.py)] or 0 where pp already
                # has its line,
                # what you call the section's own carrier when it joins or -1 where that is
                # its name]. take, back, keep and the seat stay 0 where the stand-in's own
                # party changes (si) already say so.
                at = stop_places(rows[str(stage)], int(stage))
                told = (sec.get("standIn") or {}).get("start") is not None
                rows[str(stage)]["em"] = [
                    [S(engine.MOVES[mv]["name"]), S(x["by"]), x["caught"] or 0, {"known": 0, "holds": 2}.get(x["how"], 1),
                     at[x["at"][-1][0]], 0 if told else x["take"] or 0,
                     [at[x["back"][0]] if x["back"][2] == int(stage) else -1, x["back"][1],
                      [S(n) for n in in_the_pc(x, int(stage))] if x["boxed"] else -1, x["back"][2]] if x["back"] and not told else 0,
                     1 if x["keep"] and not told else 0, S(x["now"]),
                     0 if told or x["how"] in ("known", "holds") else helper_seat(sec, x, at, S, here),
                     S(x.get("ours"))]
                    for mv, x in helpers.items()]
                # a move with no carrier gets its own row in the field-move table
                rows[str(stage)]["hm"] += [
                    [S(engine.MOVES[mv]["name"]), S(HM.HM_ITEM[HM._hm_of(mv)].replace("ITEM_", "")), S(x["by"]),
                     S("along" if x["how"] in ("kept", "caught") else "known"), -1, S(HM.HM_BADGE[HM._hm_of(mv)]),
                     S("on the way through " + ", ".join(dict.fromkeys(map(_BG.pretty_location, x["maps"])))), -1, 0]
                    for mv, x in (sec.get("walkMoves") or {}).items()]
            if sec.get("carriedHelpers"):
                # a helper an earlier section left in the party until a PC in this one, or
                # in a later one when this has none: em's layout, so the app seats it and
                # says where it goes back the same way, plus [11] the section it helped in
                at = stop_places(rows[str(stage)], int(stage))
                rows[str(stage)]["ch"] = [
                    [S(engine.MOVES[x["move"]]["name"]), S(x["by"]), 0, 1, -1, 0,
                     [at[x["back"][0]] if x["back"][2] == int(stage) else -1, x["back"][1],
                      [S(n) for n in x["boxed"]] if x["boxed"] else -1, x["back"][2]], 0, -1, helper_seat(sec, x, at, S, here), -1, x["from"]]
                    for x in sec["carriedHelpers"]]
            fly = sec.get("standIn")
            if fly:
                # core approach only: who flies while none of the six can (standin.py).
                # [bird or -1, caughtAt, how, encounterShare, caughtStage, firstStage,
                #  lastStage or 0, takeover 0 | [stage, name], hops, party at the start
                #  or 0, left in the PC at the start, events, what the bird is called since a
                #  Pokedex evolution, where that differs (spares.py)]
                # hop = [landingMap, 1 fly / 0 walk]: one per ✈ stop of the section, in
                # route order, up to the one a member of the six makes.
                # event = [stop, 0 swap at a PC / 1 joins / 2 sent to the PC, map or 0,
                #  [[name, the section's name for it(, 1: see sw)]] in, out, 1 the bird
                #  learns Fly, what you call those out where that differs
                #  (spares.py)]: a party change on the way
                # to a stop, counted through the section's legs.
                at = stop_places(rows[str(stage)], int(stage))
                bird = fly["bird"] or {}
                rows[str(stage)]["si"] = [
                    S(bird.get("name")), S(_BG.pretty_location(bird["map"])) if bird else -1,
                    S(bird.get("how")), bird.get("share", 0), bird.get("caught", 0),
                    fly["first"], fly["last"] or 0,
                    [fly["then"][0], S(fly["then"][1])] if fly["then"] else 0,
                    [[h["to"], 1 if h["ok"] else 0] for h in fly["hops"]],
                    0 if fly["start"] is None else [S(n) for n in fly["start"]],
                    [S(n) for n in fly["away"]],
                    [[at[e["i"]], ("pc", "joins", "boxed").index(e["how"]), e["at"] or 0,
                      [[S(x["name"]), S(x["as"])] for x in e["in"]], [S(n) for n in e["out"]],
                      1 if e["teach"] else 0]
                     for e in fly["events"]]]
        # the spare catches, and the party changes between sections (spares.py, strip.py):
        # sw = [0 at a PC on the way / 1 in the last town, so go back to it / 2 in the next
        # one, so walk there instead of flying, stop the PC is on the way to, town, names to
        # put in the PC, [name, the section's name for it(, 1 the PC holds another of that name and
        # this one has been fielded, so say which)] to take out]; bx = other PC visits,
        # [[stop, town, names to put in, [name, section's name] to take out, names the seats
        # are for(, [[name as it is in the PC, name the trade asks for, name it gives, the
        # trade's section, its stop] to take out for an in-game trade], names of the party
        # to put in the PC for those)]]; fc = [[stop, names to catch first]]; tc = [[stop,
        # name to catch one more of, name the trade asks for, name it gives, the trade's
        # section, its stop]]; tb = [[trade stop, town, names to put in the PC, [name,
        # section's name] to take out]], back at that PC after the trade; al = [names the
        # section seats that came with the party open, so are along already]
        again = spares.Run({s: rows[str(s)] for s in order}, route_steps_by_stage,
                           {s: stop_places(rows[str(s)], s) for s in order},
                           {s: strip.uses(per_stage.get(s) or per_stage[str(s)], route_steps_by_stage[s],
                                          _species, _R.battle_key, field=True) for s in order},
                           got, forms, in_pc, _species, pool, S, pc_on_walk, picks).settle()
        if again: return pack_run(solved, purchases, starter, picks, (*idle, again), six=six)
        # bw = [[stop, stop it is back at, who a core six leaves in the PC, the catcher that has
        # its seat]] (inhand.Hand.bench): the two PC visits are `bx` lines like any other,
        # and the fights between, and after until it has caught up, are entered at the
        # levels the trainers' XP gives without it (the log row's slot 8).
        for c in ball_plan["catches"]:
            f = c.get("fetch") or {}
            if not (b := f.get("bench")): continue
            row = rows[str(c["stage"])]
            at, out, came = stop_places(row, c["stage"]), S(b["name"]), S(f["name"])
            row.setdefault("bw", []).append([at[b["from"]], at[b["until"]], out, came])
            for stop, town, puts, takes in ((at[b["from"]], f["town"], out, came), (at[b["until"]], b["back"], came, out)):
                # one that comes back from a trade's visit at this very PC stays in it
                same = next((x for x in row.get("bx", []) if x[:2] == [stop, town] and any(t[0] == puts for t in x[3])), None)
                if same: same[3] = [t for t in same[3] if t[0] != puts] + [[takes, takes]]
                else: row.setdefault("bx", []).append([stop, town, [puts], [[takes, takes]], []])
            row["bx"].sort(key=lambda x: x[0])
            for leg in row["legs"]:
                for l in leg["log"]:
                    if l[1] in b["levels"]: l[8] = [[S(n), lv] for n, lv in b["levels"][l[1]].items()]
        # A Train stop has to stand where its Pokemon is in the party, and who is in the
        # party when is only known from the lines just written (the PC visits, the spare
        # catches, the swap as a section starts). So a player who follows those lines
        # (playthrough.py) says who is along at each step, and the run is packed again
        # with the stops placed by that. The stops are no route steps, so they move no
        # party line: the second pass must find the same party at every step.
        player = playthrough.Player(rows, per_stage, route_steps_by_stage,
                                    lambda s, row: stop_places(row, s), pc_on_walk, _species, pool,
                                    _R.battle_key)
        # The PC may hold another of the name of one that sat out (a wild Electrode beside the
        # raised one): the line that takes it out again then says which.
        for _run, s, k, name, how in player.play("", starter, picks).get("which", []):
            for b in rows[str(s)].get("bx", []):
                if how == "not told" and rows[str(s)].get("bw") and b[0] == k and any(k == w[1] and pool[w[2]] == name for w in rows[str(s)]["bw"]):
                    b[3] = [[*x, 1] if pool[x[0]] == name and len(x) == 2 else x for x in b[3]]
        if player.held != held:
            if held is not None: sys.exit("compact: the Train stops changed who is in the party")
            return pack_run(solved, purchases, starter, picks, idle, player.held, six)
        # tv = [[stop, town of the PC, name before, name after, level it evolves into the name
        # before at or 0, 1 it only comes out of the PC on that visit / 2 go back to that town,
        # as no PC was passed since the catch]]: the link trades that
        # make this section's traded forms (trade_lines.py)
        for s in order:
            tv = trade_lines.rows(player.trades.get(s, []), per_stage.get(s) or per_stage[str(s)], rows[str(s)],
                                  route_steps_by_stage, s, stop_places(rows[str(s)], s), pc_on_walk, _species)
            if tv: rows[str(s)]["tv"] = [[k, town, S(a), S(b), lv, out] for k, town, a, b, lv, out in tv]
        # pw = [turns, steps, town]: the walk back to a PC the solver billed this party
        # (sections.pc_walk_bill, maximalist approach only), where the page words it --
        # sw sends the player back to that town (strip.GO_BACK). steps are on foot: after
        # the first flight only the way out again is walked (pc_walk.walk_back).
        for s in order:
            bill, sw = (per_stage.get(s) or per_stage[str(s)]).get("pcWalk"), rows[str(s)].get("sw")
            if bill and sw and (sw[0], sw[2]) == (strip.GO_BACK, bill["town"]):
                rows[str(s)]["pw"] = [bill["turns"], bill["steps"], bill["town"]]
        # te = [[trade stop, name of the spare caught for it, form the trade asks for, level
        # caught at, level it evolves at or 0, grind turns, grind seconds, [areas to grind
        # in], stone or 0, where the route finds that stone or 0 for bought at Celadon]]:
        # what evolving that spare takes (trade_evos.py), on the trade's own section
        places = {s: stop_places(rows[str(s)], s) for s in order}
        spare_stones = stones.trade_stones(solved, route)
        for (ts, tstop), b in trade_evos.bills(
                [(s, [t[0], *(pool[x] for x in t[1:4]), *t[4:]]) for s in order for t in rows[str(s)].get("tc", [])],
                lambda s, stop: route_steps_by_stage[s][places[s].index(stop)],
                lambda sp: training_cost.obtained_level(sp, _avail), _species).items():
            found = (spare_stones.get((ts, places[ts].index(tstop))) or (0, 0))[1]
            rows[str(ts)].setdefault("te", []).append(
                [tstop, S(b["caught"]), S(b["form"]), b["from"], b["to"], round(b["turns"]), b["sec"],
                 [S(a) for a in b["areas"]], S(engine.ITEMS[b["stones"][0]]["name"]) if b["stones"] else 0,
                 S(_BG.pretty_location(found[1])) if found else 0])
        # cb = [[stop, species, ball, chance a throw, expected throws, that ball left in
        # the bag after, lowest level, highest level, who weakens it or -1, with which move
        # or -1, how many times, HP % that leaves, who adds a status or -1, with which move or
        # -1, the status or -1, 1 the one more a trade may ask for, balls the bag is short,
        # 1 short because the money did not reach at the last shop / 0 no shop before,
        # [who to take out of the PC for it first, its level, the highest level it may be
        # at, 1 one the run keeps / 0 the catcher, the PC's town map, who of the party to
        # leave there if it is full or -1 for anyone not needed, [level it is raised from,
        # to, minutes of grinding] where this line is the one that raises it or 0, 1 it is
        # in the PC as its Pokédex evolution left it, 1 it was raised above the level it
        # was caught or evolved at, 1 it has learnt more moves than it holds: the line says
        # which to keep, the move it is raised for or -1, the name it was caught under
        # where the Pokédex evolved it since or -1, [town the one left there comes out in
        # again, its level by then or 0] where a core six leaves one of its own past
        # trainers (inhand.Hand.bench) or 0] or 0 (inhand.Hand.fetch), 0
        # (the weakening by level, before the bar rules), [% of
        # battles the status user faints in, 1 it surely moves first, expected turns that
        # are no throw, 1 thrown at once because the wild one can end the battle, 1 the
        # weakening comes before the status move, 1 the battle cannot be had again however it ends / 2 it can
        # after running from it, but not once it is won (balls.BIRDS), [who
        # weakens it further after the first, with which move, how many times] or 0, the
        # catcher that had no seat between the two PCs or -1, % of battles a member that
        # weakens it faints in (before its last hit where another is named to stand in front
        # after it, else before the catch), [who to keep in front while the balls
        # are thrown, how many of its actions that one stands or -1 for all] or 0,
        # [[until: weaken.ONCE, TO_YELLOW, TO_RED or TO_ONE_HP, expected uses] per
        # step of the weakening], [[ball, throws] in the order thrown] where the bag
        # runs out of the first and goes on with a better one or 0, 1 the ball thrown is
        # one the bag holds only from pickups (no shop sold it to the run by then) / 2
        # and it is thrown because no Poké Ball is left / 0, [who is likely down or worn
        # out after it, the next trainer, the town to heal in before that one, 0 where the
        # walk passes its Center or the minutes there and back] or 0 (balls.heal_after), 1 the wild one heals itself:
        # the weakening is done again each time its bar fills up, the chance in 100 that
        # the one hit knocks it out, where no member has a safe one / 0, [[ball, how many]]
        # of the found ones nothing else throws, to throw first / 0, [Ultra Balls the bag has
        # for it, Poké Balls to follow them, the chance a throw of each, Poké Balls left, how often in 100 those catch it] where it is thrown at
        # with both (balls.with_ultras: the ball named is the Ultra Ball) or 0, 1 the wild one can trap
        # whoever is out: no running or switching while it does / 0]]:
        # one run's catches outside the Safari Zone, in the order the bag pays for them
        # (balls.plan_run). The weakening is what the party in hand can do (weaken.py); the
        # chance is one in the expected throws of the whole plan (a sleep lasts 2-5 turns),
        # the HP % the mean over the damage rolls and the levels the encounter table rolls.
        for c in ball_plan["catches"]:
            lack = round(c["missing"], 2)
            rows[str(c["stage"])].setdefault("cb", []).append(
                [places[c["stage"]][c["step"]], S(c["species"]), S(balls.NAME[c["ball"]]),
                 round(1 / c["throws"], 4),
                 round(c["throws"], 1), round(c["left"]), *c["level"],
                 S(c["by"]) if c["by"] else -1, S(c["move"]) if c["move"] else -1, c["hits"],
                 round(c["hp"] * 100), S(c["statusBy"]) if c["statusBy"] else -1,
                 S(c["statusMove"]) if c["statusMove"] else -1,
                 S(c["status"]) if c["status"] != "none" else -1, c.get("trade", 0), lack,
                 # (the ball the plan chose for it: a catch thrown with a found Great Ball
                 # for want of Poké Balls is short because the Poké Ball pass was cut)
                 1 if lack and any((x["stage"], x["step"]) <= (c["stage"], c["step"]) and x["ball"] in balls.BETTER[c["want"]]
                                   for x in ball_plan["broke"]) else 0,
                 [S(f["name"]), f["level"], f["top"], 1 if f["kept"] else 0, f["town"],
                  S(f["leave"]) if f["leave"] else -1,
                  [f["grind"][0], f["grind"][1], round(f["grind"][2] / 60)] if f["grind"] else 0,
                  1 if f["role"] and not f["kept"] else 0, 1 if f["level"] > f["was"] else 0,
                  1 if f.get("keep") else 0, S(f["learns"]) if f.get("learns") else -1,
                  S(f["caughtAs"]) if f.get("caughtAs") else -1,
                  [f["bench"]["back"], f["bench"]["level"]] if f.get("bench") else 0] if (f := c.get("fetch")) else 0,
                 [[lo, n, round(hp * 100)] for lo, n, hp in c["bands"]] if len(c["bands"]) > 1 else 0,
                 [round(c["faint"] * 100), 1 if c["first"] else 0, round(c["turns"], 1),
                  1 if c["now"] else 0, 1 if c["hitsFirst"] else 0, c.get("once", 0),
                  [S(t["by"]), S(t["move"]), t["hits"]] if (t := c["then"]) else 0,
                  S(c["noSeat"]) if c.get("noSeat") else -1, round(c["byFaint"] * 100),
                  [S(c["wall"]), c["wallStands"]] if c["wall"] else 0,
                  [[x["until"], x["uses"]] for x in c["steps"]],
                  [[S(balls.NAME[b]), round(n, 1)] for b, n in c["used"].items()] if len(c["used"]) > 1 else 0,
                  0 if any(b["ball"] == c["ball"] and (b["stage"], b["step"]) <= (c["stage"], c["step"])
                           for b in ball_plan["buys"]) or c["ball"] == "Poke"
                  else 2 if c["want"] != c["ball"] else 1,
                  [S(h["who"]), S(h["before"]), S(h["town"]), h["steps"] and max(1, round(h["steps"] * balls.pc_walk.SEC_PER_STEP / 60))]
                  if (h := balls.heal_after(route, c, {t["name"] for t in (solved.get(c["stage"]) or solved.get(str(c["stage"])))["team"]})) else 0,
                  1 if c["mends"] else 0, max(1, round(100 * c["risk"])) if c["risk"] else 0,
                  [[S(balls.NAME[b]), n] for b, n in c["spare"].items()] if c.get("spare") else 0,
                  [x["ultras"], x["backup"], *(round(1 / x["each"][b], 4) for b in ("Ultra", "Poke")), round(x["left"]),
                   round(100 * balls.sure_of(c["species"]))] if (x := c.get("mix")) else 0,
                  1 if c["traps"] else 0]])
        # the app finds a purchase by its stop, like every other line
        place = functools.lru_cache(maxsize=None)(lambda s: stop_places(rows[str(s)], s))
        for p in purchases:
            p["at"] = [[s, place(s)[i], *rest] for s, i, *rest in p["at"]]
        # last, since only the drawn walks change: the trainers who walk up to the player
        spotted.redraw(rows, order, places, route_steps_by_stage, _walks, pool, S, path_runs)
        return rows

    # The money model is small (an income curve + a shopping list), so it ships
    # as-is rather than through the string pool.
    economy = json.load(open(f"{OUT}/economy.json"))
    def purchases(stones_key, tms_key, mode, starter, i=None):
        both = [economy[k][mode][starter] for k in (stones_key, tms_key)]
        return [p for b in both for p in (b if i is None else b[i])]

    solves = ball_pool.runs_of(secs)
    ball_pool.prepare(graph, route, solves, ball_pool.sixes_of(secs), reuse=True)      # economy.py's, where it just made them
    # the evolution grind plans too are each run's own, side by side
    _grind.update((id(run), (run, plan)) for run, plan in zip(solves.values(), ball_pool.fan_out(
        lambda label: evo_grind.plans(solves[label], stones.dex_rows(solves[label], *stones.plan(solves[label], route), route),
                                      route, _avail), solves)))
    out_sections = {m: {st: pack_run(per, purchases("stoneBuys", "tmBuys", m, st), st, secs["tradeCommitments"][m]) for st, per in by.items()}
                    for m, by in secs["sections"].items()}
    # the core approach (core.py): per run, the League-viable sixes offered to the
    # player, each with its own section rows. Field map per option:
    #   coreOptions[mode][starter][i] = {"s": section rows (as "sections"),
    #     "team": [names], "tm": TM plan, "c": {group: chosen option name},
    #     "sum": [lines, trainingTurns, battleTurns, faints, unanswered, leagueLevel,
    #             sectionsNeedingAnHmHelper, leagueWinPercent, handPicked 0/1]}
    _core = (secs.get("core") or {}).get("options") or {}
    core_options = {m: {st: [{"s": pack_run(o["result"], purchases("coreStoneBuys", "coreBuys", m, st, i), st,
                                             {g: engine.SPECIES[sp]["name"] for g, sp in o["picks"].items()}, six=o["team"]),
                              "team": [S(engine.SPECIES[sp]["name"]) for sp in o["team"]],
                              "tm": o["tmPlan"],
                              "c": {g: engine.SPECIES[sp]["name"] for g, sp in o["picks"].items()},
                              "sum": [o["summary"][k] for k in ("lines", "training", "battle",
                                                                 "faints", "unanswered",
                                                                 "leagueLevel", "hmHelped")]
                                     + [round(o["summary"]["clearRate"] * 100),
                                        1 if o["picked"] else 0]}
                             for i, o in enumerate(opts)]
                        for st, opts in by.items()}
                    for m, by in _core.items()}

    # A one-pick comparison is made at the section the choice comes up in, where an
    # endgame purchase isn't an option.
    late_names = {engine.SPECIES[sp]["name"] for sp in ENDGAME_ONLY}
    choices = {}
    for _mode, _cl in secs["choices"].items():
      choices[_mode] = []
      for c in _cl:
        choices[_mode].append({
            "id": c["id"], "label": c["label"], "where": c["where"],
            "note": c.get("note", ""), "best": c["best"],
            "rows": [{
                "name": r["name"], "types": r["types"], "line": r["line"],
                "fromStage": r["fromStage"], "teamPicks": r["teamPicks"],
                "sectionsScored": r["sectionsScored"],
                "soloClears": r.get("soloClears"), "soloRatio": r.get("soloRatio"),
                "totalTurns": r.get("totalTurns"), "gymsCarried": r.get("gymsCarried"),
                "via": r["obtainedVia"],
            } for r in c["rows"] if r["name"] not in late_names]
        })

    # ---- the map images the legs reference, embedded so the page stays
    # self-contained. Indexed PNGs straight from render_maps.py, keyed by map.
    import build_graph as _G
    art = {}
    for mp in sorted(used_maps):
        meta = mapart["maps"][mp]
        b64 = base64.b64encode(
            open(f"{OUT}/mapart/{mp}.png", "rb").read()).decode()
        # pretty name kept INLINE (not pooled): map art is identical across game
        # versions, so the two-version payload shares one copy of it -- which only
        # works if it carries no index into a per-version string pool.
        art[mp] = [meta["w"], meta["h"], b64, _G.pretty_location(mp)]

    sprites = {}
    for _nm, _rel in (mapart.get("sprites") or {}).items():
        _fp = f"{OUT}/mapart/{_rel}"
        if os.path.exists(_fp):
            sprites[_nm] = base64.b64encode(open(_fp, "rb").read()).decode()
    tpics = {}
    for _nm, _rel in (mapart.get("tpics") or {}).items():
        _fp = f"{OUT}/mapart/{_rel}"
        if os.path.exists(_fp):
            tpics[_nm] = base64.b64encode(open(_fp, "rb").read()).decode()

    # overworld sprites: the game's own on-map graphic for every trainer/NPC/item
    # ball the route stops at, embedded once and keyed by graphics id; `owByMap`
    # anchors them to tiles (only the maps the legs actually draw).
    ow = {}
    for _k, _rel in (mapart.get("ow") or {}).items():
        _fp = f"{OUT}/mapart/{_rel}"
        if os.path.exists(_fp):
            ow[_k] = base64.b64encode(open(_fp, "rb").read()).decode()
    ow_by_map = {mp: a for mp, a in (mapart.get("owByMap") or {}).items()
                 if mp in used_maps}
    # everyone else on them: [sprite, height, width, x, y, from, until], from and until each 0
    # or the stop that brings the change, [stage, name, map, x, y] (render_maps.everyone). Plain
    # strings, as they are read against the stop rows, whichever pool those use.
    people = {mp: a for mp, a in (mapart.get("people") or {}).items() if mp in used_maps}

    # ---- Pokédex: every species obtainable in a LeafGreen run, for the Dex tab.
    # [natNo, name, types, firstStage, source, kind, tradeOnly, evolvesFromName,
    #  catchRate]  (catchRate feeds the catch-odds table below)
    dex = []
    _av = progression.full_availability()
    for _sp, _r in _av.items():
        _info = engine.SPECIES.get(_sp)
        if not _info: continue
        _types = [t for i, t in enumerate(_info["types"]) if i == 0 or t != _info["types"][0]]
        _frm = _r.get("from")
        dex.append([
            progression.NAT_DEX.get(_sp, 0), S(_info["name"]), [S(t) for t in _types],
            _r.get("stage"),
            S((_r.get("source") or "") + (", after the League" if _sp in ENDGAME_ONLY else "")),
            S(_r.get("kind") or ""),
            1 if _r.get("requiresTrade") else 0,
            S(engine.SPECIES[_frm]["name"]) if _frm in engine.SPECIES else -1,
            _info.get("catchRate", 0),
        ])
    dex.sort(key=lambda d: (d[0] or 999))

    # ---- Catch odds. The capture math (capture.py) depends only on catch rate,
    # ball, HP fraction and status -- never level -- so the whole app needs just
    # one table keyed by the catch rates that actually occur, computed once here.
    # For each: the per-throw chance with each buyable ball at full HP and at the
    # optimal setup (1 HP + asleep). The Master Ball is always 1.0 (not tabled), and kept
    # for Mewtwo (balls.RESERVED).
    _CATCH_BALLS = ("Poke", "Great", "Ultra")
    RED_HP = 0.2
    catch_by_rate = {}
    for _cr in sorted({d[8] for d in dex}):
        catch_by_rate[str(_cr)] = {
            "full": {b: round(capture.catch_chance(_cr, b, 1.0), 4) for b in _CATCH_BALLS},
            "opt":  {b: round(capture.catch_chance(_cr, b, 0.01, "sleep"), 4) for b in _CATCH_BALLS},
            # in the red, no status: the Catching tab's middle row. The HP bar turns red at
            # a fifth (GetHPBarLevel, src/battle_interface.c), which a player can see
            "low":  {b: round(capture.catch_chance(_cr, b, RED_HP), 4) for b in _CATCH_BALLS},
        }

    # ---- Legendary / one-off playbooks for the Catching tab. The birds, Mewtwo
    # and Snorlax are the run's ball-throw one-offs; fossils are lab revivals
    # (gifts), so they are noted in the tab, not tabled. Levels/locations from
    # progression.STATIC_SOURCES (setwildbattle in each map's scripts.inc).
    _PLAYBOOK = [
        ("SPECIES_SNORLAX", 30, "Route 12 and Route 16 — two of them, both L30",
         "Woken by the Poké Flute, so it acts on turn one. It knows Rest, which undoes "
         "any weakening and cures a status, so the two are never used together. Its "
         "stop on your route says which to use: weaken it again each time its HP bar "
         "fills up, or leave it at full HP, where Rest fails, and put it to sleep or "
         "paralyse it. Save first: it is gone if it faints, and also if you run."),
        ("SPECIES_ARTICUNO", 50, "Seafoam Islands B4F",
         "Catch rate 3: a Poké Ball's odds double at half HP or less and not before. "
         "Paralysis lasts the whole battle and has to land once; a sleep lasts two to "
         "five turns and its user has to live to renew it. Its stop on your route says "
         "who gets it to half and, where your run can bring one, who paralyses it or "
         "puts it to sleep and how often that one faints. "
         "The money for its Poké Balls is set aside before your TMs: about what it takes on "
         "average. Save first: it is gone if it faints. If the balls run out, run, buy more "
         "and come back: it is there again at full HP."),
        ("SPECIES_ZAPDOS", 50, "Power Plant",
         "Catch rate 3: a Poké Ball's odds double at half HP or less and not before. "
         "Its stop on your route says who gets it there and, where your run can bring "
         "one, who paralyses it or puts it to sleep; its Drill Peck hits hard, and a Detect turn makes a status move fail. Save first: "
         "it is gone if it faints. If the balls run out, run, buy more and come back: it is "
         "there again at full HP."),
        ("SPECIES_MOLTRES", 50, "Mt. Ember summit (Sevii Islands)",
         "Catch rate 3: a Poké Ball's odds double at half HP or less and not before, "
         "and an Ultra Ball's rise again at a quarter. Its Fire Spin can keep whoever is out from switching or running for a few turns: "
         "throw until it lets go. Its stop on your route says who weakens it and, where "
         "your run can bring one, who paralyses it or puts it to sleep. Save "
         "first: it is gone if it faints. If the balls run out, run, buy more and come "
         "back: it is there again at full HP."),
        ("SPECIES_MEWTWO", 70, "Cerulean Cave B1F",
         "Catch rate 3 at L70 — the hardest catch in the game, and past the end of "
         "this route. The guide keeps the Master Ball from Silph Co.'s President "
         "for it: no catch on the way throws it."),
    ]
    playbooks = [{
        "name": engine.SPECIES[_sp]["name"], "cr": engine.SPECIES[_sp].get("catchRate", 0),
        "level": _lvl, "where": _where, "setup": _setup,
        "master": _sp == "SPECIES_MEWTWO",
    } for _sp, _lvl, _where, _setup in _PLAYBOOK if _sp in engine.SPECIES]

    # ---- grind calculator (training.py): per species, TWO leveling ITINERARIES
    # ("journey" while playing through, "postgame" fully unlocked), each with one
    # ordered segment list per TM policy. {name: {mode: {toggle: [segment...]}}},
    # each segment packed [fromLv, toLv, area, method, move, tplLo, tplHi, battles]
    # (strings pooled). Both the section card and the Train tab read this.
    _train = (json.load(open(f"{OUT}/training.json"))
              if os.path.exists(f"{OUT}/training.json") else {})
    # segment: [from, to, area, method, move, tplLo, tplHi, battles, sustainLo,
    #  sustainHi, mons, roundTrip, center] where mons = [[wildName, wildLevel,
    #  chance%, move]...] and roundTrip/center are the nearest-Center heal walk.
    def _pack_segs(_segs):
        return [[s["from"], s["to"], S(s["area"]), S(s["method"]),
                 S(s.get("move")), s["tplLo"], s["tplHi"], s["battles"],
                 s["sustainLo"], s["sustainHi"],
                 [[S(m[0]), m[1], m[2], S(m[3])] for m in s.get("mons", [])],
                 s.get("roundTrip") or 0, S(s.get("center"))]
                for s in _segs]
    itineraries = {
        _nm: {_mode: {_tg: _pack_segs(_segs) for _tg, _segs in _tgs.items()}
              for _mode, _tgs in _modes.items()}
        for _nm, _modes in _train.get("itineraries", {}).items()}

    # Level targets: the assumed party level on arrival at each gym (and the
    # League), straight from progression.STAGES. The run never grinds, so a
    # stage's level IS the "be at least this by here" number. [leaderIdx, level,
    # stage]; the League (stage 32) has no gym key, so it's named explicitly.
    level_targets = [[S("Elite Four" if s["id"] == 32 else s["gym"]),
                      s["level"], s["id"]]
                     for s in progression.STAGES
                     if s.get("gym") or s["id"] == 32]

    # League-clearing sixes (league_sets.py), per starter's Champion:
    #   {starter: {"listed", "through", "simulated", "rows": [row...], "perCombo"}}
    #   perCombo = league_sets.SHOW_PER_COMBO as it was when the rows were picked;
    #   left out when the League file predates it (the page then says 100)
    #   row = [[six names], clearLevel (0 = never by L75), faints, battleTurns,
    #          screenLevel, [[tmName, [holder names]]...], flags]
    #   flags bits: 1 needs trades, 2 holds a legendary bird, 4 holds the starter line
    #   (appended) team = [[member, [[move, League uses]...], [[foe, level, move, outcome]...]]...]
    #   -- each member's moves and every foe it fought in the clearing run ([] if none);
    #   outcome 1 = it landed the KO, 0 = wore the foe down before going out,
    #   -1 = knocked out before it moved (buys the next member a free switch-in)
    #   (appended) clearRate = % of the League replays (league_sets.TRIALS, real
    #   rolls) the six won at its clear level; faints/battleTurns are their means
    #   [r[8]], and trials = how many replays were run there [r[9]]
    #   (appended) combos = bitmask of the filter combinations whose lowest
    #   league_sets.SHOW_PER_COMBO clears hold this six [r[10]]; bit index =
    #   4 no trades | 2 must hold the starter line | 1 no legendary bird
    #   (appended) pickedCombos = 0 for a listed row; for a hand-picked six
    #   (league_picked.py) the bitmask of every combination whose rules it meets
    #   [r[11]], same bit index. It shows there whatever its rank, so it is not in
    #   [r[10]] (the perCombo lowest) unless it also earned a place.
    #   (appended) pickedModes = the trading choices the core picker offers that six
    #   under [r[12]]: 1 solo | 2 trades OK; 0 for a listed row
    league_sets = {}
    _lp = f"{OUT}/league_sets_{engine.VERSION}.json"
    if os.path.exists(_lp):
        _pp = f"{OUT}/league_picked_{engine.VERSION}.json"
        _picks = json.load(open(_pp))["starters"] if os.path.exists(_pp) else {}
        _ls = json.load(open(_lp))
        for _st, _blk in _ls.get("starters", {}).items():
            # A file written before rows carried "combos" would pack every row as
            # 0, and the tab (which filters on r[10]) would silently show nothing.
            if any("combos" not in r for r in _blk["sixes"]):
                sys.exit(f"{_lp}: League rows lack 'combos' (stale file); rerun "
                         "league_sets.py with LGMAX_FORCE_LEAGUE=1")
            _sixes = with_picked(_blk["sixes"], _picks.get(_st, []))
            league_sets[_st] = {
                "listed": _blk["listed"], "through": _blk["listedThrough"],
                "simulated": _blk["simulated"],
                "rows": [[[S(n) for n in r["six"]], r["clearLevel"] or 0,
                          r.get("faints", 0), r.get("turns", 0), r["screenLevel"] or 0,
                          [[S(m), [S(h) for h in hs]] for m, hs in r.get("tms", {}).items()],
                          (1 if r.get("trade") else 0) | (2 if r.get("bird") else 0)
                          | (4 if r.get("starterLine") else 0),
                          [[S(m["name"]), [[S(mv), u] for mv, u in m["moves"]],
                            [[S(o), lv, S(mv), out] for o, lv, mv, out in m["beats"]]]
                           for m in r.get("team", [])],
                          r.get("clearRate", 0), r.get("trials", 0), r.get("combos", 0),
                          r.get("pickedCombos", 0), r.get("pickedModes", 0)]
                         for r in _sixes]}
            if "showPerCombo" in _ls:
                league_sets[_st]["perCombo"] = _ls["showPerCombo"]

    payload = {"pool": pool, "stages": stages, "encounters": out_encs,
               "mapart": art, "sprites": sprites, "tpics": tpics,
               "ow": ow, "owByMap": ow_by_map, "people": people, "dex": dex,
               "economy": economy, "levelTargets": level_targets,
               "catchByRate": catch_by_rate, "playbooks": playbooks,
               "itineraries": itineraries, "grindRange": _train.get("range", [5, 55]),
               "route": {"total": route["stepTotal"]},
               "sections": out_sections, "choices": choices,
               "coreOptions": core_options,
               "commitments": secs.get("tradeCommitments", {}),
               "tmPlans": secs.get("tmPlans", {}),
               "tmSupply": secs.get("tmSupply", {}),
               "wildLoad": secs.get("wildLoad", {}),
               "leagueSets": league_sets}
    path = f"{OUT}/payload.json"
    # escaped so it stays safe to inline in a <script> element (script_json.py)
    script_json.dump(payload, path)
    if _walks.stuck: print(f"walks through a trainer, for want of a way round: {sorted(_walks.stuck)}")
    print(f"pool strings: {len(pool)}")
    print(f"encounters: {len(out_encs)}")
    print(f"payload.json: {os.path.getsize(path)/1e6:.2f} MB")

if __name__ == "__main__":
    main()
