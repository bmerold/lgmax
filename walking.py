#!/usr/bin/env python3
"""How many wild battles a section actually costs you.

Fully clearing an area means walking it: every item ball, every hidden item,
every trainer. That walking is where wild encounters come from, and those
battles spend PP that the section's trainer fights then don't have.

Nothing here is guessed at where the ROM can answer it:

* **Encounter chance per step** is the game's own formula
  (`src/wild_encounter.c`). `DoWildEncounterRateTest` multiplies the map's
  encounter rate by 16 and rolls against `MAX_ENCOUNTER_RATE` (1600), so the
  base chance is simply `rate / 100` per step. Failed checks add the rate to a
  pity buff worth `buff * 16 / 200`. Two brakes come first: a cooldown after
  every map change and battle (`HandleWildEncounterCooldown`), and a 60% gate
  on stepping onto a different kind of tile (`DoGlobalWildEncounterDiceRoll`).
  On the Bicycle the rate itself is cut to 80/100. All of it is modelled
  exactly below.
* **Which tiles can trigger** comes from the real map: each map's `map.bin`
  gives a metatile id per tile, and the tileset's `metatile_attributes.bin`
  gives that metatile's `METATILE_ATTRIBUTE_ENCOUNTER_TYPE` (bits 24-26).
  So the share of walkable ground that is grass or cave floor is counted, not
  assumed.
* **How far you walk** is a nearest-neighbour tour over the real x/y of every
  item, trainer and exit on the map, taken from `map.json`.

The one genuine estimate is that the walk is spread over the map evenly, so the
share of steps landing on encounter tiles equals that tile share.
"""
import json, os, re, struct, functools
import engine as E

REPO = E.REPO
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
NUM_METATILES_IN_PRIMARY = 640
MAX_ENCOUNTER_RATE = 1600
TILE_ENCOUNTER_LAND = 1

# ------------------------------------------------------------------ tilesets
def _tileset_dir(name):
    stem = name.replace("gTileset_", "")
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", stem).lower()
    snake = re.sub(r"_(\d)", r"\1", snake)          # generic_building_1 -> generic_building1
    for sub in ("primary", "secondary"):
        p = f"{REPO}/data/tilesets/{sub}/{snake}/metatile_attributes.bin"
        if os.path.exists(p): return p
    return None

@functools.lru_cache(maxsize=None)
def tileset_attrs(name):
    path = _tileset_dir(name)
    if not path: return ()
    raw = open(path, "rb").read()
    return struct.unpack(f"<{len(raw)//4}I", raw[:len(raw)//4*4])

def _attr(metatile_id, primary, secondary):
    """A metatile's attribute word, from whichever tileset holds it."""
    if metatile_id < NUM_METATILES_IN_PRIMARY:
        attrs = tileset_attrs(primary); idx = metatile_id
    else:
        attrs = tileset_attrs(secondary); idx = metatile_id - NUM_METATILES_IN_PRIMARY
    return attrs[idx] if idx < len(attrs) else 0

def encounter_type(metatile_id, primary, secondary):
    return (_attr(metatile_id, primary, secondary) & 0x07000000) >> 24

# ------------------------------------------------------------------ layouts
@functools.lru_cache(maxsize=1)
def layouts():
    data = json.load(open(f"{REPO}/data/layouts/layouts.json"))["layouts"]
    return {l["id"]: l for l in data if l and "id" in l}

@functools.lru_cache(maxsize=None)
def encounter_tiles(map_name):
    """The (x,y) tiles on a map that can start a land encounter -- grass, cave
    floor. Lets a route path be checked tile by tile, instead of assuming the
    map-wide grass share applies to every step you take on it."""
    mp = f"{REPO}/data/maps/{map_name}/map.json"
    if not os.path.exists(mp): return frozenset()
    lay = layouts().get(json.load(open(mp)).get("layout", ""))
    if not lay or "blockdata_filepath" not in lay: return frozenset()
    path = os.path.join(REPO, lay["blockdata_filepath"])
    if not os.path.exists(path): return frozenset()
    raw = open(path, "rb").read()
    grid = struct.unpack(f"<{len(raw)//2}H", raw[:len(raw)//2*2])
    w = lay.get("width", 0) or 1
    primary, secondary = lay.get("primary_tileset", ""), lay.get("secondary_tileset", "")
    out = set()
    for i, cell in enumerate(grid):
        if (cell & 0x0C00) >> 10: continue      # collision bits set -> not walkable
        if encounter_type(cell & 0x03FF, primary, secondary) == TILE_ENCOUNTER_LAND:
            out.add((i % w, i // w))
    return frozenset(out)

@functools.lru_cache(maxsize=None)
def tile_behaviours(map_name):
    """(x,y) -> the metatile's METATILE_ATTRIBUTE_BEHAVIOR (bits 0-8, src/fieldmap.c),
    which StandardWildEncounter compares step to step."""
    mp = f"{REPO}/data/maps/{map_name}/map.json"
    if not os.path.exists(mp): return {}
    lay = layouts().get(json.load(open(mp)).get("layout", ""))
    if not lay or "blockdata_filepath" not in lay: return {}
    path = os.path.join(REPO, lay["blockdata_filepath"])
    if not os.path.exists(path): return {}
    raw = open(path, "rb").read()
    grid = struct.unpack(f"<{len(raw)//2}H", raw[:len(raw)//2*2])
    w = lay.get("width", 0) or 1
    primary, secondary = lay.get("primary_tileset", ""), lay.get("secondary_tileset", "")
    return {(i % w, i // w): _attr(cell & 0x03FF, primary, secondary) & 0x1FF
            for i, cell in enumerate(grid)}

def tile_profile(layout_id):
    """(walkable tiles, tiles that can start a land encounter) for a layout."""
    lay = layouts().get(layout_id)
    if not lay or "blockdata_filepath" not in lay: return (0, 0)
    path = os.path.join(REPO, lay["blockdata_filepath"])
    if not os.path.exists(path): return (0, 0)
    raw = open(path, "rb").read()
    grid = struct.unpack(f"<{len(raw)//2}H", raw[:len(raw)//2*2])
    primary = lay.get("primary_tileset", ""); secondary = lay.get("secondary_tileset", "")
    walkable = land = 0
    for cell in grid:
        if (cell & 0x0C00) >> 10:      # collision bits set -> not walkable
            continue
        walkable += 1
        if encounter_type(cell & 0x03FF, primary, secondary) == TILE_ENCOUNTER_LAND:
            land += 1
    return (walkable, land)

# ------------------------------------------------------------------ objectives
ITEM_GFX = "OBJ_EVENT_GFX_ITEM_BALL"

def objectives(mapjson):
    """Everywhere you must stand to clear the map: items, hidden items,
    trainers, and the ways in and out."""
    pts, items, trainers, hidden = [], 0, 0, 0
    for o in mapjson.get("object_events", []):
        p = (o.get("x", 0), o.get("y", 0))
        if o.get("graphics_id") == ITEM_GFX:
            pts.append(p); items += 1
        elif o.get("trainer_type", "TRAINER_TYPE_NONE") != "TRAINER_TYPE_NONE":
            pts.append(p); trainers += 1
    for b in mapjson.get("bg_events", []):
        if b.get("type", "").startswith("hidden_item"):
            pts.append((b.get("x", 0), b.get("y", 0))); hidden += 1
    warps = [(w.get("x", 0), w.get("y", 0)) for w in mapjson.get("warp_events", [])]
    return pts, warps, {"items": items, "trainers": trainers, "hidden": hidden}

def tour_length(start, pts, end=None):
    """Nearest-neighbour walk over every objective, in tiles (Manhattan)."""
    if not pts:
        return abs(start[0] - end[0]) + abs(start[1] - end[1]) if end else 0
    remaining, cur, total = list(pts), start, 0
    while remaining:
        nxt = min(remaining, key=lambda p: abs(p[0] - cur[0]) + abs(p[1] - cur[1]))
        total += abs(nxt[0] - cur[0]) + abs(nxt[1] - cur[1])
        remaining.remove(nxt); cur = nxt
    if end: total += abs(end[0] - cur[0]) + abs(end[1] - cur[1])
    return total

# ------------------------------------------------------------------ encounter odds
# HandleWildEncounterCooldown: until a run of encounter steps reaches the map's
# cooldown, each step goes on to the rate roll only 5% of the time (encRate 5).
# The run and the buff restart on every map load and battle
# (RestartWildEncounterImmunitySteps, src/overworld.c and src/battle_setup.c).
COOLDOWN_PASS = 0.05
# StandardWildEncounter: a step onto encounter ground whose behaviour differs from
# the last tile's goes on only if `Random() % 100 < 60` (DoGlobalWildEncounterDiceRoll).
TILE_CHANGE_PASS = 0.60
# Dry rolls tracked. The game's buff has no cap of its own (a u16 the roll clamps at
# MAX_ENCOUNTER_RATE), and at a low rate the roll is still far from certain here; this
# only truncates the state space, and the walks that get this far dry are a negligible tail.
BUFF_CAP = 400
# DoWildEncounterRateTest (src/wild_encounter.c lines 312-313): on the Bicycle (either
# bike flag; FRLG's one bike sets PLAYER_AVATAR_FLAG_MACH_BIKE) the rate, already
# times 16, is cut to 80/100 before the buff is added -- the buff itself is not cut.
BIKE_RATE_NUM, BIKE_RATE_DEN = 80, 100

def cooldown_steps(rate):
    """GetMapBaseEncounterCooldown for land/water: encounter steps after a reset
    before every step reaches the rate roll."""
    if rate >= 80: return 0
    if rate < 10: return 8
    return 8 - rate // 10

def _roll(rate, fails, riding=False):
    """DoWildEncounterRateTest's chance after `fails` dry rolls: the buff grows by
    `rate` per dry roll (AddToWildEncounterRateBuff) and adds buff*16/200. `riding`
    is the Bicycle's cut to the base rate."""
    base = rate * 16
    if riding: base = base * BIKE_RATE_NUM // BIKE_RATE_DEN
    return min(MAX_ENCOUNTER_RATE, base + (fails * rate) * 16 // 200) / MAX_ENCOUNTER_RATE

def _encounter_step(dist, rate, changed, riding=False):
    """One step onto encounter ground. `dist` maps (cooldown run, dry rolls) to its
    probability; returns the next distribution and the chance a battle starts.
    The cooldown and the tile-change gate are the same on the Bicycle; only the
    rate roll is cut."""
    mins, out, hit = cooldown_steps(rate), {}, 0.0
    def add(k, p):
        if p: out[k] = out.get(k, 0.0) + p
    for (run, fails), p in dist.items():
        go = 1.0 if run >= mins else COOLDOWN_PASS
        run2 = run if run >= mins else run + 1
        add((run2, fails), p * (1 - go))
        q = p * go
        if changed:
            add((run2, fails), q * (1 - TILE_CHANGE_PASS)); q *= TILE_CHANGE_PASS
        r = _roll(rate, fails, riding)
        hit += q * r
        add((0, 0), q * r)                          # a battle restarts both
        add((run2, min(fails + 1, BUFF_CAP)), q * (1 - r))
    return out, hit

FRESH = {(0, 0): 1.0}

def walk_encounters(tiles, rate, dist=None, prev=None, riding=False):
    """Expected wild battles over a walk on one map, from `dist` (FRESH after a map
    load or battle). `tiles` is [(behaviour, can_encounter)] in the order entered;
    `prev` is the behaviour stood on before the first; `riding` is a walk made on
    the Bicycle. Returns (battles, dist, prev) so a walk that goes on afterwards on
    the same map keeps its state."""
    dist, battles = dict(dist or FRESH), 0.0
    for beh, enc in tiles:
        if enc:
            dist, hit = _encounter_step(dist, rate, beh != prev, riding)
            battles += hit
        prev = beh
    return battles, dist, prev

@functools.lru_cache(maxsize=None)
def steps_per_encounter(rate):
    """Expected steps on encounter ground from one battle to the next, pacing the
    same kind of tile (grinding, or hunting a catch): the cooldown, then the rate
    roll with its buff."""
    if rate <= 0: return None
    dist, total, alive = dict(FRESH), 0.0, 1.0
    for k in range(1, 4000):
        dist, hit = _encounter_step(dist, rate, False)
        dist.pop((0, 0), None)      # only a battle lands there: that walk is over
        total += k * hit; alive -= hit
        if alive < 1e-9: break
    return total if total > 0 else None

# ------------------------------------------------------------------ the route's stops
@functools.lru_cache(maxsize=None)
def _map_json(map_name):
    mp = f"{REPO}/data/maps/{map_name}/map.json"
    return json.load(open(mp)) if os.path.exists(mp) else {}

@functools.lru_cache(maxsize=None)
def _map_scripts(map_name):
    sp = f"{REPO}/data/maps/{map_name}/scripts.inc"
    return open(sp).read() if os.path.exists(sp) else ""

@functools.lru_cache(maxsize=None)
def allows_cycling(map_name):
    """Overworld_IsBikingAllowed (src/overworld.c) is the map header's bikingAllowed,
    map.json's `allow_cycling`: the routes and most caves, not Pokemon Tower, the
    Mansion or the Power Plant. Tall grass never stops the Bicycle in FireRed
    (MetatileBehavior_IsLongGrass returns FALSE, src/metatile_behavior.c)."""
    return bool(_map_json(map_name).get("allow_cycling"))

@functools.lru_cache(maxsize=None)
def hands_over_bicycle(map_name):
    """Does a script on this map put the Bicycle in the Bag (`additem ITEM_BICYCLE`,
    the Bike Shop clerk's voucher exchange)?"""
    return bool(re.search(r"\badditem\s+ITEM_BICYCLE\b", _map_scripts(map_name)))

# setwildbattle + dowildbattle (Snorlax, the birds, Lostelle's Hypno) or a battle
# special (StartMarowakBattle, StartLegendaryBattle): data/maps/*/scripts.inc.
_BATTLE_CMD = re.compile(r"^\s*(?:dowildbattle\b|special\s+Start\w*Battle\b)", re.M)

@functools.lru_cache(maxsize=None)
def script_battle_at(map_name, x, y):
    """Does the object or step-on trigger on this tile start a battle when its script
    runs? Every battle restarts the encounter cooldown and buff, whatever started
    it: they all begin through Task_BattleStart (src/battle_setup.c), which calls
    RestartWildEncounterImmunitySteps."""
    mj, txt = _map_json(map_name), _map_scripts(map_name)
    for kind in ("object_events", "coord_events"):
        for o in mj.get(kind, []):
            label = o.get("script") or ""
            if (o.get("x"), o.get("y")) != (x, y) or f"\n{label}::" not in txt: continue
            if _BATTLE_CMD.search(txt.split(f"\n{label}::", 1)[1].split("\n\n", 1)[0]):
                return True
    return False

# ------------------------------------------------------------------ per map
def estimate_map(map_name, land_rate):
    """Expected wild battles from clearing this map once."""
    mp = f"{REPO}/data/maps/{map_name}/map.json"
    if not os.path.exists(mp) or not land_rate: return None
    mj = json.load(open(mp))
    walkable, land = tile_profile(mj.get("layout", ""))
    if not walkable: return None
    pts, warps, counts = objectives(mj)
    start = warps[0] if warps else (pts[0] if pts else (0, 0))
    end = warps[-1] if len(warps) > 1 else None
    steps = tour_length(start, pts, end)
    if steps == 0 and not pts:
        # a corridor you only pass through: crossing it still costs steps
        lay = layouts().get(mj.get("layout", ""), {})
        steps = (lay.get("width", 0) + lay.get("height", 0)) // 2
    share = land / walkable if walkable else 0.0
    enc_steps = steps * share
    spe = steps_per_encounter(land_rate)
    battles = enc_steps / spe if spe else 0.0
    return {
        "map": map_name, "steps": int(steps), "encounterShare": round(share, 3),
        "encounterSteps": round(enc_steps, 1), "rate": land_rate,
        "stepsPerEncounter": round(spe, 2) if spe else None,
        "battles": round(battles, 1), "requiresFlash": bool(mj.get("requires_flash")),
        **counts,
    }

# ------------------------------------------------------------------ per section
def section_wild_load():
    """Expected wild battles per section, and which maps they come from."""
    import progression as P
    import engine as E
    by_stage = {}
    land_rate, slots = {}, {}
    for enc in E.WILD["encounters"]:
        if enc["version"] == E.EXCLUDE_VERSION: continue
        tbl = enc["tables"].get("land_mons")
        if not tbl or not tbl["slots"]: continue
        raw = enc["map"].replace("MAP_", "")
        land_rate[raw] = tbl["encounterRate"]
        slots[raw] = tbl["slots"]

    # map constant -> the map folder name used by data/maps/
    folder = {}
    for path in os.listdir(f"{REPO}/data/maps"):
        mp = f"{REPO}/data/maps/{path}/map.json"
        if os.path.exists(mp):
            try: folder[json.load(open(mp))["id"].replace("MAP_", "")] = path
            except Exception: pass

    for raw, rate in land_rate.items():
        name = folder.get(raw)
        if not name: continue
        est = estimate_map(name, rate)
        if not est: continue
        stage = P.map_stage("MAP_" + raw)
        est["stage"] = stage
        est["species"] = _slot_summary(slots[raw])
        by_stage.setdefault(stage, []).append(est)
    return by_stage

def _slot_summary(slots):
    agg = {}
    total = sum(s["rate"] for s in slots) or 1
    for s in slots:
        a = agg.setdefault(s["species"], {"rate": 0, "min": 99, "max": 0})
        a["rate"] += s["rate"]; a["min"] = min(a["min"], s["minLevel"])
        a["max"] = max(a["max"], s["maxLevel"])
    return [{"species": k, "share": v["rate"] / total,
             "level": round((v["min"] + v["max"]) / 2)}
            for k, v in sorted(agg.items(), key=lambda kv: -kv[1]["rate"])]

if __name__ == "__main__":
    import engine as E, progression as P
    loads = section_wild_load()
    with open(f"{OUT}/wildLoad.json", "w") as f:
        json.dump({str(k): v for k, v in loads.items()}, f)
    print(f"{sum(len(v) for v in loads.values())} maps with land encounters\n")
    tot = 0
    for stage in sorted(loads):
        maps = loads[stage]
        n = sum(m["battles"] for m in maps)
        tot += n
        st = P.STAGE_BY_ID.get(stage, {})
        print(f"  [{stage:2}] {st.get('name','?')[:34]:36} {n:6.1f} wild battles "
              f"over {len(maps)} map(s)")
    print(f"\n  whole game: {tot:.0f} wild battles to clear every area")
    print("\n  worked example — Mt. Moon 1F:")
    for stage, maps in loads.items():
        for m in maps:
            if m["map"] == "MtMoon_1F":
                print(f"    walk {m['steps']} tiles; {m['encounterShare']*100:.0f}% of the floor "
                      f"triggers encounters ({m['encounterSteps']} steps)")
                print(f"    rate {m['rate']} -> one battle per {m['stepsPerEncounter']} steps "
                      f"=> {m['battles']} battles")
