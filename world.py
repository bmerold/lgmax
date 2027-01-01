#!/usr/bin/env python3
"""The game as one walkable graph: every tile of every map, joined the way the
player actually moves.

Nodes are (map, x, y) tiles. Edges are the four walking directions (1 step),
one-way ledge hops (MB_JUMP_*), spin-tile slides (the Rocket Hideout arrow
floors, resolved to wherever the slide deposits you), warps (a directed edge
from the warp tile to its destination warp's tile), and outdoor map
connections with their offsets. Everything is read from the decomp: collision
bits from map.bin, behaviors from metatile_attributes.bin (attr & 0x1FF, per
src/fieldmap.c), warps and object events from map.json.

The graph is stage-gated the same way the rest of the model is:

  * a map opens at its progression stage (progression.MAP_STAGE);
  * surfable water opens once Surf is usable (progression.HM_STAGE);
  * a cut tree, smashable rock or Strength boulder blocks its tile until
    max(map stage, that HM's stage) — the same rule hms.py applies;
  * elevator warps (MAP_DYNAMIC) are skipped: every elevator building also
    has stairs, and the elevator's return warp is set at runtime.

Approximations, all small and all deliberate: object events (NPCs, item
balls, trainers) are treated as walkable rather than modelling that you talk
to them from an adjacent tile; the Seafoam current puzzle and the Strength
boulder puzzles are not state-modelled (currents count as surfable water once
Surf is live); collapsing floors and other script tricks are ignored.
"""
import json, os, struct, functools, collections, glob
import route_order as R
import walking as W
import progression as P
import hms as HM

REPO = R.REPO
NUM_METATILES_IN_PRIMARY = 640

# metatile behaviors (include/constants/metatile_behaviors.h)
MB_JUMP = {0x38: (1, 0), 0x39: (-1, 0), 0x3A: (0, -1), 0x3B: (0, 1)}  # E W N S
MB_SPIN = {0x54: (1, 0), 0x55: (-1, 0), 0x56: (0, -1), 0x57: (0, 1)}
MB_STOP_SPINNING = 0x58
MB_WATERFALL = 0x13
# A fall-warp hole (the Pokemon Mansion's floor holes) drops you to the floor
# below -- it is ONE-WAY. The engine only fires a warp from a trigger behavior
# (IsWarpMetatileBehavior: doors/ladders/stairs/arrows/pads/fall), never from the
# plain MB_CAVE/MB_NORMAL tile a fall deposits you on, so you can't climb back up
# through the hole. Nothing may warp you ONTO a fall tile either (you'd just fall
# again), so any warp edge landing on one is dropped -- which makes the hole one-way.
MB_FALL_WARP = 0x66
# water currents (Seafoam) ride like surf once Surf is live -- the boulder
# puzzle that stills them is not state-modelled
MB_CURRENT = {0x50, 0x51, 0x52, 0x53}
SURFABLE = set(HM.SURFABLE_MB) | MB_CURRENT | {MB_WATERFALL}
# Directional walls: MB_IMPASSABLE_* tiles have collision 0 but block
# movement across one edge -- Mt. Moon's ridge strips are exactly these.
# Moving in a direction is blocked if the SOURCE tile walls that edge or the
# DESTINATION tile walls the opposite edge (IsMetatileDirectionallyImpassable).
_BLOCK_N = {0x32, 0x34, 0x35}
_BLOCK_S = {0x33, 0x36, 0x37}
_BLOCK_E = {0x30, 0x34, 0x36}
_BLOCK_W = {0x31, 0x35, 0x37}

# Cycling Road (0xD0/0xD1) pulls you south when coasting, but bike.c has a
# real BIKE_TRANS_UPHILL for it -- pedalling up is allowed, so those tiles
# are ordinary ground to the router.

DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))

# ------------------------------------------------------------------ per-map grids
@functools.lru_cache(maxsize=1)
def _layouts():
    data = json.load(open(f"{REPO}/data/layouts/layouts.json"))["layouts"]
    return {l["id"]: l for l in data if l and "id" in l}

# Four maps swap to a different layout as the story advances
# (setmaplayoutindex), and in all four the final state is the open one:
# Seafoam's currents stop once the boulders drop, the Dunsparce tunnel gets
# dug out post-National-Dex, the Seven Island back room unlocks. Route with
# the final layout.
ALT_LAYOUT = {
    "SeafoamIslands_B3F": "LAYOUT_SEAFOAM_ISLANDS_B3F_CURRENT_STOPPED",
    "SeafoamIslands_B4F": "LAYOUT_SEAFOAM_ISLANDS_B4F_CURRENT_STOPPED",
    "ThreeIsland_DunsparceTunnel": "LAYOUT_THREE_ISLAND_DUNSPARCE_TUNNEL_DUG_OUT",
    "SevenIsland_House_Room1": "LAYOUT_SEVEN_ISLAND_HOUSE_ROOM1_DOOR_OPEN",
}

# Thin ice (MB_THIN_ICE) cracks underfoot and drops you to the floor below
# (warphole, landing on the same x/y). Icefall Cave is the one place the
# route needs it -- it is the intended way down.
HOLE_DROP = {"FourIsland_IcefallCave_1F": "FourIsland_IcefallCave_B1F"}
MB_THIN_ICE = 0x26

class Grid:
    """One map's tiles: walkability, behavior, and the events standing on it."""
    __slots__ = ("name", "w", "h", "beh", "coll", "enc", "elev", "warps",
                 "warp_tiles", "obstacles", "obstacle_hm", "scripted_open", "blockers",
                 "barrier_gates", "bodies", "card_doors", "rock_smash")
    def __init__(self, name):
        mj = R.maps()[name]
        lay = _layouts()[ALT_LAYOUT.get(name) or mj["layout"]]
        self.name = name
        self.w, self.h = lay["width"], lay["height"]
        raw = open(f"{REPO}/{lay['blockdata_filepath']}", "rb").read()
        cells = struct.unpack(f"<{self.w * self.h}H", raw[:self.w * self.h * 2])
        prim, sec = lay.get("primary_tileset", ""), lay.get("secondary_tileset", "")
        pa, sa = W.tileset_attrs(prim), W.tileset_attrs(sec)
        beh = bytearray(self.w * self.h)
        coll = bytearray(self.w * self.h)
        enc = bytearray(self.w * self.h)
        elev = bytearray(self.w * self.h)
        for i, cell in enumerate(cells):
            coll[i] = (cell >> 10) & 3
            elev[i] = (cell >> 12) & 0xF
            mt = cell & 0x3FF
            attrs, idx = (pa, mt) if mt < NUM_METATILES_IN_PRIMARY else \
                         (sa, mt - NUM_METATILES_IN_PRIMARY)
            if idx < len(attrs):
                beh[i] = attrs[idx] & 0xFF  # behaviors fit a byte
                enc[i] = (attrs[idx] & 0x07000000) >> 24
        self.beh, self.coll, self.enc, self.elev = beh, coll, enc, elev
        self.warps = [(w.get("x", 0), w.get("y", 0), w.get("dest_map", ""),
                       w.get("dest_warp_id", "0"))
                      for w in mj.get("warp_events", [])]
        # doors carry collision 1 and the game special-cases stepping into
        # them, so a warp's own tile is always enterable
        self.warp_tiles = {(w[0], w[1]) for w in self.warps}
        # HM obstacles standing on tiles, with the stage each melts away
        self.obstacles = {}
        self.obstacle_hm = {}        # ... and the HM that clears it
        # Rock Smash rocks specifically are also GATED within their stage: HM06 is
        # picked up partway through the Sevii 1-3 trip (the Ember Spa), so its rocks
        # stay solid until that stop is reached, not from the stage's first step.
        self.rock_smash = set()
        # A trainer or NPC is a body you never stand on: you talk to it from the
        # tile beside it, or trip its sight line -- it never steps aside. `bodies`
        # is every such tile (trainer/NPC, mover or not); the drawn walk stops one
        # tile short of it. `blockers` is the narrower set that also walls through-
        # traffic (standing bodies only -- a pacer only holds its spawn tile, so it
        # can be slipped past). Item balls vanish on pickup, so they're neither.
        self.blockers = set()
        self.bodies = set()
        for o in mj.get("object_events", []):
            hm = HM.OBSTACLE_SCRIPT.get(o.get("script"))
            if hm:
                st = max(_map_stage(name) or 0, P.HM_STAGE[hm])
                xy = (o.get("x", 0), o.get("y", 0))
                self.obstacles[xy] = st
                self.obstacle_hm[xy] = hm
                if hm == "ROCK_SMASH":
                    self.rock_smash.add(xy)
                continue
            gfx = o.get("graphics_id", "")
            if "ITEM_BALL" in gfx: continue
            xy = (o.get("x", 0), o.get("y", 0))
            self.bodies.add(xy)
            mt = o.get("movement_type", "") or ""
            moves = ("WANDER" in mt or "RUN" in mt
                     or ("WALK" in mt and "IN_PLACE" not in mt))
            if not moves:
                self.blockers.add(xy)

        # tiles a script ever swaps to a passable metatile: switch-opened
        # barriers (Mansion switches, the Rocket Hideout door, the Elite Four
        # chambers). The story opens them at the right moment; the map's own
        # stage gate is the approximation of when.
        self.scripted_open = _scripted_open(name)
        # trainer-gated barrier tiles: passable only once their fight is won.
        # RemoveBarrier lists them as `setmetatile _, 0` too, so they'd otherwise
        # land in scripted_open (always-open) -- keep them out of it and gate them.
        self.barrier_gates = {}
        for tiles, gates in gated_barriers().get(name, ()):
            for t in tiles:
                self.barrier_gates[t] = gates
        # Victory Road's floor-switch barriers: the FloorSwitch script lays their open
        # Floor_Ledge with setmetatile _, 0, so they'd land in scripted_open (always open)
        # and let a drawn leg stroll through a barrier the boulder hasn't opened yet. Gate
        # them on the floor's switch token instead (tour grants it at the push stop).
        for t in _vr_barrier_tiles(name):
            self.barrier_gates[t] = frozenset({vr_switch_gate(name)})
        if self.barrier_gates:
            self.scripted_open = frozenset(self.scripted_open) - self.barrier_gates.keys()
        # Silph Co's locked doors: impassable until the Card Key is in hand.
        self.card_doors = _silph_card_doors().get(name, frozenset())
        if name.startswith("PokemonLeague_"):
            # entering a chamber, the game force-walks you up through the
            # sealed entry door (Common_Movement_WalkUp5) -- scripted moves
            # ignore collision, so the strip above each warp is passable
            extra = set(self.scripted_open)
            for wx, wy, _, _ in self.warps:
                extra.update((wx, wy - dy) for dy in range(1, 5) if wy - dy >= 0)
            self.scripted_open = frozenset(extra)

    def inb(self, x, y): return 0 <= x < self.w and 0 <= y < self.h
    def b(self, x, y): return self.beh[y * self.w + x]
    def c(self, x, y): return self.coll[y * self.w + x]

import re as _re
_SETMETA = _re.compile(r"setmetatile\s+(\d+),\s*(\d+),\s*\S+,\s*0\b")

# ---- Pokémon Mansion secret switch: one global flag toggles barriers<->floor
# across all four floors, flipped at any of five statues. It is NOT monotonic
# (press again to flip back) and neither state alone reaches every room, so it
# can't be a gate token nor the old "union both states" fudge -- it needs real
# two-state geometry. We model the pressed config as a parallel set of map nodes
# ("<floor>~pressed"): same art/warps/bodies as the base floor, but the pressed
# collision, linked to the base floor by a press edge (neighbours) at each statue.
# The pathfinder then routes over both states and presses where it must; tour's
# build_steps strips the ~pressed tag back to the base map (with a press note) so
# aggro, bodies, the battle sim, drawing and the payload are all unchanged.
PRESS_COST = 4
_PRESSED = "~pressed"
MANSION_FLOORS = ("PokemonMansion_1F", "PokemonMansion_2F",
                  "PokemonMansion_3F", "PokemonMansion_B1F")
def base_map(name):
    return name[:-len(_PRESSED)] if name.endswith(_PRESSED) else name
def is_pressed(name):
    return name.endswith(_PRESSED)
def pressed_map(name):
    return name + _PRESSED

@functools.lru_cache(maxsize=1)
def _mansion_switch():
    """Parse pokemon_mansion.inc into (pressed deltas, statue-adjacent tiles):
    per floor the PressSwitch metatile collisions {(x,y): coll} that define the
    PRESSED config relative to the baked RESET map.json, and the open tiles you
    stand on to press a statue (a statue's orthogonal neighbours)."""
    path = f"{REPO}/data/scripts/pokemon_mansion.inc"
    txt = open(path).read()
    deltas = collections.defaultdict(dict)       # floor -> {(x,y): collision}
    adj = collections.defaultdict(set)           # floor -> {(x,y) you press from}
    for fk, floor in {"1F": MANSION_FLOORS[0], "2F": MANSION_FLOORS[1],
                      "3F": MANSION_FLOORS[2], "B1F": MANSION_FLOORS[3]}.items():
        m = _re.search(rf"PressSwitch_{fk}::(.*?)\treturn", txt, _re.S)
        if not m:
            continue
        for mm in _re.finditer(
                r"setmetatile\s+(\d+),\s*(\d+),\s*(\S+),\s*(\d)", m.group(1)):
            x, y, tile, col = int(mm.group(1)), int(mm.group(2)), mm.group(3), int(mm.group(4))
            deltas[floor][(x, y)] = col
            if "Statue" in tile:                 # you press from a tile beside it
                for dx, dy in DIRS:
                    adj[floor].add((x + dx, y + dy))
    return {k: dict(v) for k, v in deltas.items()}, {k: frozenset(v) for k, v in adj.items()}

def _mansion_pressed_deltas(floor):
    return _mansion_switch()[0].get(floor, {})

def mansion_statue_adjacent(floor, x, y):
    return (x, y) in _mansion_switch()[1].get(floor, frozenset())

@functools.lru_cache(maxsize=1)
def _league_open():
    """Every Elite Four chamber opens its exit door the same way, from one
    shared script -- the same tiles in every room."""
    out = set()
    for m in _SETMETA.finditer(
            open(f"{REPO}/data/scripts/pokemon_league.inc").read()):
        out.add((int(m.group(1)), int(m.group(2))))
    return frozenset(out)

@functools.lru_cache(maxsize=None)
def _scripted_open(name):
    """Tiles this map's scripts ever set passable: `setmetatile x, y, _, 0`.
    The Pokémon Mansion is deliberately NOT here any more -- its switch barriers
    are real two-state geometry (see _mansion_switch / the ~pressed variants),
    not always-open, so its base floors keep the baked RESET collision."""
    out = set()
    if name.startswith("PokemonLeague_"):
        out |= _league_open()
    path = f"{REPO}/data/maps/{name}/scripts.inc"
    if os.path.exists(path):
        for m in _SETMETA.finditer(open(path).read()):
            out.add((int(m.group(1)), int(m.group(2))))
    return frozenset(out)

# A barrier wall the game drops until a specific fight is won, then unlocks
# (playse SE_UNLOCK). The Rocket Hideout's two doors are the only ones gated on
# beating a trainer: B1F opens when Grunt 12 falls, B4F when both "door grunts"
# (16 and 17) do -- data/maps/RocketHideout_B{1,4}F/scripts.inc, the SetBarrier
# / call_if[_not]_defeated pair. Modelled as tiles that stay impassable until
# their gate trainers are in the fought set, so the walk can't clip the closed
# door before earning it. (Victory Road's and Cinnabar's barriers are boulder-
# and quiz-gated, a different mechanism, so they carry no call_if_defeated and
# are not caught here.)
_BARRIER_TILE = _re.compile(
    r"setmetatile\s+(\d+),\s*(\d+),\s*METATILE_\w*Barrier\w*,\s*1")
_BARRIER_GATE = _re.compile(r"call_if(?:_not)?_defeated\s+(TRAINER_\w+)")

@functools.lru_cache(maxsize=1)
def gated_barriers():
    """map -> [(frozenset of barrier tiles, frozenset of gate trainer consts)].
    A tile is passable only once every gate trainer of its barrier is beaten."""
    out = {}
    for f in glob.glob(f"{REPO}/data/maps/*/scripts.inc"):
        txt = open(f).read()
        tiles = {(int(a), int(b)) for a, b in _BARRIER_TILE.findall(txt)}
        gates = frozenset(_BARRIER_GATE.findall(txt))
        if tiles and gates:
            out[os.path.basename(os.path.dirname(f))] = [(frozenset(tiles), gates)]
    return out

# Tokens for the gates opened so far -- trainer consts for the barrier doors,
# plus LIFT_GATE once the Rocket Hideout Lift Key is in hand. None means "every
# gate open" -- the default, so reachability, the distance matrix and every
# non-tour caller behave exactly as before. tour.py sets it to the tokens earned
# so far while it draws a leg, so a pre-gate segment routes around a still-closed
# door (or takes the stairs) and a post-gate one walks through (or rides the lift).
LIFT_GATE = "ROCKET_LIFT"
# The Ghost Marowak stands on Pokémon Tower 6F's up-stairs (its coord battle
# forces you up only on defeat): 7F is sealed off until it's beaten.
MAROWAK_GATE = "TOWER_MAROWAK"
_MAROWAK_STAIRS = ("PokemonTower_6F", 11, 16)   # 6F -> 7F warp tile
# Your rival intercepts you on Pokémon Tower 2F (coord battle by the stairs) and
# won't let you climb until beaten -- so 3F and up are sealed behind that fight.
RIVAL_TOWER_GATE = "TOWER_RIVAL"
_RIVAL_STAIRS = ("PokemonTower_2F", 4, 10)      # 2F -> 3F warp tile
# Silph Co's floors each start with their doors CLOSED: the on-load script calls
# Close<n>FDoor<m> while the door's flag is unset, overlaying impassable barrier
# metatiles. The Card Key (SilphCo_5F) is what opens them, so until the walk picks
# it up every Silph door is a wall. The base layout has those tiles as open floor,
# so without this gate the route strolls through a locked door pre-key (the same
# gap the Rocket Hideout lift had).
CARD_KEY_GATE = "SILPH_CARD_KEY"
# HM06 Rock Smash is handed over mid-trip at One Island's Ember Spa (stage 28), so
# its rocks stay solid until the walk reaches that stop -- even though the stage is
# already right. Earned there, the token carries to every later stage (you keep the
# HM), so Rock Smash rocks are open from stage 29 on.
ROCK_SMASH_GATE = "HM06_ROCK_SMASH"
# Victory Road's three floors each wall a rock barrier shut until a Strength boulder is
# pushed onto that floor's MB_STRENGTH_BUTTON (HandleBoulderActivateVictoryRoadSwitch,
# src/field_control_avatar.c -- a PLAYER step never opens it). World can't track push
# state, so each floor's barrier is gated on a per-floor token that tour.py grants at the
# floor's boulder-push stop; reachability (untracked gates) treats them open, so the route
# and the matrix are unchanged -- only a pre-push drawn leg routes around the shut barrier.
_VR_FLOORS = ("VictoryRoad_1F", "VictoryRoad_2F", "VictoryRoad_3F")
# One token for all three floors: you push every switch over a single Victory Road visit,
# and a drawn leg to any floor's content threads the lower floors' barriers, so they open
# together (tour grants it for the whole Victory Road stage). base_map so ~pressed-style
# variants, if any, share it.
VR_SWITCH_GATE = "VR_SWITCH"
def vr_switch_gate(name):
    return VR_SWITCH_GATE
_OPEN_GATES = None

@functools.lru_cache(maxsize=None)
def _vr_barrier_tiles(name):
    """The RockBarrier tiles Victory Road's OnLoad draws shut (setmetatile _, 1), parsed
    from this floor's scripts.inc. Empty for any other map. These are kept OUT of
    scripted_open and gated on the floor's switch token instead of read as always-open."""
    if name not in _VR_FLOORS:
        return frozenset()
    path = f"{REPO}/data/maps/{name}/scripts.inc"
    if not os.path.exists(path):
        return frozenset()
    return frozenset((int(a), int(b)) for a, b in _BARRIER_TILE.findall(open(path).read()))

@functools.lru_cache(maxsize=1)
def _vr_draw_walls():
    """{(map, x, y)} of Victory Road Strength boulders a drawn path must not walk through
    (boulders.victory_wall_boulders -- every present boulder bar the item-forking ones).
    Lazily imported to avoid a world<->boulders import cycle; boulders reads world, so by
    the time a draw asks for this the grids it needs are already built and cached."""
    import boulders as _B
    out = set()
    for fl, tiles in _B.victory_wall_boulders().items():
        for (x, y) in tiles:
            out.add((fl, x, y))
    return frozenset(out)

@functools.lru_cache(maxsize=1)
def _silph_card_doors():
    """{SilphCo_<n>F: frozenset((x,y),...)} of the collision-1 barrier tiles each
    floor's Close<n>FDoor<m> script lays down (data/scripts/silphco_doors.inc:
    `setmetatile x, y, METATILE_..._Barrier_*, 1`). The trailing 1 is the closed
    door's collision; the `, 0` floor tile in each script is skipped."""
    out = collections.defaultdict(set)
    path = f"{REPO}/data/scripts/silphco_doors.inc"
    if not os.path.exists(path):
        return {}
    cur = None
    for line in open(path):
        m = _re.match(r"\s*EventScript_Close(\d+)FDoor\d*::", line)
        if m:
            cur = f"SilphCo_{m.group(1)}F"; continue
        if cur is None:
            continue
        if line.strip() == "return":
            cur = None; continue
        sm = _re.match(r"\s*setmetatile\s+(\d+),\s*(\d+),\s*\S+,\s*1\s*$", line)
        if sm:
            out[cur].add((int(sm.group(1)), int(sm.group(2))))
    return {k: frozenset(v) for k, v in out.items()}

@functools.lru_cache(maxsize=1)
def _gate_tokens():
    """The only tokens that actually change a drawn path: barrier-door trainer
    consts, the Rocket lift, and the two tower gates. tour's _OPEN_GATES is the
    whole set of trainers fought so far, but pathing checks only these -- so the
    draw cache keys on _OPEN_GATES ∩ this, not the full set. That turns the
    aggro-reorder loop (which only churns non-gate consts) from misses to hits."""
    toks = {LIFT_GATE, MAROWAK_GATE, RIVAL_TOWER_GATE, CARD_KEY_GATE, ROCK_SMASH_GATE}
    toks |= {vr_switch_gate(fl) for fl in _VR_FLOORS}
    for entries in gated_barriers().values():
        for _tiles, gates in entries:
            toks |= set(gates)
    return frozenset(toks)

@functools.lru_cache(maxsize=None)
def grid(name):
    if is_pressed(name):
        # the pressed switch config: the base floor with the PressSwitch collision
        # deltas overlaid. Shares behaviors, warps, bodies, elevation (same art and
        # objects); only walkability differs, and g.name stays the base so anything
        # reading it sees the real map.
        import copy
        base = grid(base_map(name))
        g = copy.copy(base)
        g.coll = bytearray(base.coll)
        for (x, y), c in _mansion_pressed_deltas(base_map(name)).items():
            g.coll[y * g.w + x] = c
        return g
    return Grid(name)

# Which stage each map opens at. The progression tables cover the maps that
# matter to battles; the connective tissue between them -- gate houses,
# entrance floors, underground paths, harbors -- carries no stage of its own
# and used to default to "post-game", walling off everything behind it. Here
# a map with no explicit stage inherits the earliest stage of anything it
# touches (warps or connections), to a fixpoint. Event-only islands stay
# closed: no boat in this model sails to Navel Rock or Birth Island.
_CLOSED_PREFIXES = ("NavelRock", "BirthIsland", "TrainerTower_",
                    "BattleColosseum", "TradeCenter", "RecordCorner",
                    "UnionRoom")

# Maps whose battles come later but whose GROUND is crossed earlier: the
# stage-5 walk into Mt. Moon passes the west stub of Route 4 (that's where
# the cave mouth and the Center are), even though Route 4's own trainers are
# stage 6. Same reading sections.py takes via center_between().
#   Cinnabar Island is the same case for the sea routes: its Mansion/Lab/Gym
# content is stage 26, but the island's GROUND is open water away once you have
# Surf -- you reach it from Route 21 (south of Pallet) or across Route 20, with
# no gate in between. Opening it at 25 lets the sea-route leg actually set foot
# on Cinnabar (so Fly-to-Cinnabar is registered for the stage-26 content instead
# of a 327-tile surf back through Seafoam on the first approach).
_OPEN_EARLY = {"Route4": 5, "CinnabarIsland": 25}

def _build_stage_table(open_early):
    explicit, adj = {}, collections.defaultdict(set)
    names = [n for n in R.maps()
             if not n.startswith(_CLOSED_PREFIXES)]
    folder = _const_to_folder()
    for name in names:
        mj = R.maps()[name]
        cid = (mj.get("id") or "").replace("MAP_", "")
        st = P.MAP_STAGE.get(cid)
        if st is None: st = P.LOCATION_STAGE.get(name)
        if st is None:
            if cid.startswith(("FOUR_ISLAND", "FIVE_ISLAND", "SIX_ISLAND",
                               "SEVEN_ISLAND")):
                st = 33
            elif cid.startswith(("ONE_ISLAND", "TWO_ISLAND", "THREE_ISLAND",
                                 "MT_EMBER")):
                st = 28
        if name in open_early:
            st = open_early[name] if st is None else min(st, open_early[name])
        if st is not None: explicit[name] = st
        for w in mj.get("warp_events", []):
            nb = folder.get(w.get("dest_map", ""))
            if nb and not nb.startswith(_CLOSED_PREFIXES):
                adj[name].add(nb); adj[nb].add(name)
        for c in (mj.get("connections") or []):
            nb = R._const_name(c["map"])
            if nb and not nb.startswith(_CLOSED_PREFIXES):
                adj[name].add(nb); adj[nb].add(name)
    table = dict(explicit)
    changed = True
    while changed:
        changed = False
        for name in names:
            if name in explicit: continue
            best = min((table[nb] for nb in adj[name] if nb in table),
                       default=None)
            if best is not None and table.get(name) != best:
                if name not in table or best < table[name]:
                    table[name] = best; changed = True
    return table

@functools.lru_cache(maxsize=1)
def stage_table():
    """When a map's GROUND is first crossable. _OPEN_EARLY opens a few maps
    before their own battles (Route 4's Mt. Moon stub, Cinnabar's island)."""
    return _build_stage_table(_OPEN_EARLY)

@functools.lru_cache(maxsize=1)
def _content_stage_table():
    """When a map's own CONTENT (and thus its heal Center, as a Fly landing)
    unlocks -- the same reading WITHOUT the _OPEN_EARLY ground shortcut. You can
    walk onto Cinnabar's shore at stage 25, but you have NOT visited its Center
    until the stage-26 content, so Fly can't land there before then; gating Fly
    on this table (not the ground one) keeps the first approach a real surf-visit
    rather than an illegal Fly to a town you've never set foot in. (Harmless for
    Route 4: Fly/Teleport don't exist until stage 7, long after its stage-5/6
    ground.)"""
    return _build_stage_table({})

@functools.lru_cache(maxsize=None)
def _map_stage(name):
    return stage_table().get(base_map(name))

def content_stage(name):
    """The stage a map's own content unlocks (ignoring _OPEN_EARLY ground), or None."""
    return _content_stage_table().get(name)

# The Sevii Islands sit on their own map; Fly only ever lists Kanto towns, so you
# never Fly to Sevii -- you ride the Seagallop ferry (world._FERRIES), which also
# makes the islands unlock in ferry order (One, then Two, then Three). Their heal
# spots are still Centers you can WALK to and heal at (center_nodes keeps them),
# they're just not Fly/Teleport landing pads.
_SEVII_PREFIXES = ("OneIsland", "TwoIsland", "ThreeIsland", "FourIsland",
                   "FiveIsland", "SixIsland", "SevenIsland", "MtEmber", "NavelRock",
                   "BirthIsland")
def is_sevii(name):
    return base_map(name).startswith(_SEVII_PREFIXES)

def fly_center_open(name, stage):
    """Is this map's heal Center a legal Fly/Teleport landing yet? Gated on the
    map's CONTENT stage, so an _OPEN_EARLY town whose ground you can reach early
    still isn't fly-landable until you've actually been through its content. The
    Sevii Islands are never Fly landings (ferry-only), so they are excluded."""
    if is_sevii(name):
        return False
    st = _content_stage_table().get(name)
    return st is not None and st <= stage

@functools.lru_cache(maxsize=1)
def _const_to_folder():
    out = {}
    for name, mj in R.maps().items():
        cid = mj.get("id", "")
        if cid: out[cid] = name
    return out

# ------------------------------------------------------------------ ferries
# The Seagallop is a scripted boat, not a warp: without these edges the Sevii
# Islands are unreachable. Anchored on the pier tiles; a trip costs a nominal
# fare of steps. The chain mirrors the in-game ferry stops.
FERRY_COST = 40
_FERRIES = [
    ("VermilionCity", (23, 34), "OneIsland_Harbor", None, 28),
    ("OneIsland_Harbor", None, "TwoIsland_Harbor", None, 28),
    ("TwoIsland_Harbor", None, "ThreeIsland_Harbor", None, 28),
    ("OneIsland_Harbor", None, "FourIsland_Harbor", None, 33),
    ("FourIsland_Harbor", None, "FiveIsland_Harbor", None, 33),
    ("FiveIsland_Harbor", None, "SixIsland_Harbor", None, 33),
    ("SixIsland_Harbor", None, "SevenIsland_Harbor", None, 33),
]

# Elevators are MAP_DYNAMIC warps -- the car itself has no static return
# edge, but the set of floors an elevator serves is static: every warp that
# points into the same elevator map is one stop. Link the stops directly.
# Rocket Hideout genuinely needs this: B4F's right wing has no stairs.
ELEVATOR_COST = 8

@functools.lru_cache(maxsize=1)
def _elevator_edges():
    folder = _const_to_folder()
    stops = collections.defaultdict(list)
    for name, mj in R.maps().items():
        for w in mj.get("warp_events", []):
            dname = folder.get(w.get("dest_map", ""))
            if dname and dname.endswith("_Elevator"):
                stops[dname].append((name, w.get("x", 0), w.get("y", 0)))
    out = collections.defaultdict(list)
    for group in stops.values():
        for a in group:
            for b in group:
                if a != b: out[a].append(b)
    return dict(out)

@functools.lru_cache(maxsize=1)
def _ferry_edges():
    def anchor(name, xy):
        if xy is None:
            w = grid(name).warps[0]
            xy = (w[0], w[1])
        return (name, xy[0], xy[1])
    out = collections.defaultdict(list)
    for a, axy, b, bxy, st in _FERRIES:
        na, nb = anchor(a, axy), anchor(b, bxy)
        out[na].append((nb, st))
        out[nb].append((na, st))
    return dict(out)

def is_ferry_hop(a, b):
    """True if stepping a -> b rides the Seagallop ferry (a scripted boat, not a
    walkable edge). The guide calls it out so you know to board, not swim."""
    return any(nb == tuple(b) for nb, _ in _ferry_edges().get(tuple(a), ()))

# ------------------------------------------------------------------ movement rules
# Reachability (what is collectable, and the TSP distances) ignores bodies --
# the game is always completable, and some rooms sit behind an NPC you talk past
# or one that paces out of the way. Only path DRAWING honors bodies, and it does
# so as a heavy COST rather than a hard wall: stepping onto a standing trainer/NPC
# is allowed but priced far above any detour, so the drawn line routes AROUND them
# everywhere it can and steps on one only where there is genuinely no other way
# (a trainer planted in a one-wide corridor -- in game it walks up and battles you
# there). A hard wall instead made a stop behind such a choke unreachable, which
# dropped the whole segment back to a blind straight line that plowed through
# EVERY trainer on it; the soft cost confines any crossing to the choke itself.
_DRAW_PENALTY = 0
BODY_COST = 1 << 16      # dwarfs any real detour, so bodies are a last resort
# A section's own maps say which field moves its party must carry (hms.here). Where the walk
# only passes back through an older map, a tree or boulder there would cost a party seat for
# a use or two, so the drawn line goes around it if that takes no more than this many steps.
UNLISTED_HM_DETOUR = 40
OBSTACLE_COST = 1 << 12  # dwarfs any real detour too, but never worth walking over a body for
_OBSTACLE_PRICE = 0      # what stepping onto one of those costs while drawing a way around
DETOUR_WILD_BATTLES = 0.5    # ... and if it adds fewer wild battles than this on any map
# A drawn leg is a pure function of its endpoints, the stage, and which gates are
# open (barrier doors, the Rocket lift, the tower stairs) -- body avoidance is
# always on inside draw_path, so it isn't part of the key. tour's aggro-reorder
# loop redraws the same legs up to a dozen times per stage; memoizing collapses
# that to one BFS. Keyed geometry only, so it's starter-independent and
# reproducible. tour.reset_draw_cache()s between stages to bound memory.
_DRAW_CACHE = {}
_DRAW_MISS = object()
def reset_draw_cache():
    _DRAW_CACHE.clear()
def _unlisted(node, stage):
    """Is this tile a tree, rock or boulder whose move the section's own maps don't ask for?"""
    hm = grid(node[0]).obstacle_hm.get((node[1], node[2]))
    return hm is not None and hm not in HM.here(stage)
def _wild_battles(path):
    """map -> wild battles to expect on a walk, as sections.route_wild_load counts them."""
    out = {}
    for m, x, y in path[1:]:
        m, rate = base_map(m), _steps_per_encounter().get(base_map(m))
        if rate and (x, y) in W.encounter_tiles(m): out[m] = out.get(m, 0) + 1 / rate
    return out
@functools.lru_cache(maxsize=1)
def _steps_per_encounter():
    return {m["map"]: m.get("stepsPerEncounter") for ms in W.section_wild_load().values() for m in ms}
def _way_around(a, b, stage, direct):
    """The walk a -> b past the unlisted obstacles `direct` crosses, if it is worth it."""
    global _DRAW_PENALTY, _OBSTACLE_PRICE
    _DRAW_PENALTY, _OBSTACLE_PRICE = BODY_COST, OBSTACLE_COST
    try: p = expand_spins(path_between(a, b, stage), stage)
    finally: _DRAW_PENALTY = _OBSTACLE_PRICE = 0
    if not p or any(_unlisted(n, stage) for n in p) or len(p) - len(direct) > UNLISTED_HM_DETOUR:
        return direct
    was, now = _wild_battles(direct), _wild_battles(p)
    if any(now[m] - was.get(m, 0) >= DETOUR_WILD_BATTLES for m in now): return direct
    return p
def draw_path(a, b, stage, direct=False):
    """The walk a -> b as drawn; `direct` keeps to the shortest even across a tree or
    boulder the section has no move for."""
    # key on only the gates that can change a path, not every trainer fought so
    # far -- so a reorder that changes non-gate fought consts still hits the cache
    gsig = None if _OPEN_GATES is None else (_OPEN_GATES & _gate_tokens())
    key = (a, b, stage, gsig, direct)
    hit = _DRAW_CACHE.get(key, _DRAW_MISS)
    if hit is not _DRAW_MISS:
        return list(hit) if hit is not None else None
    global _DRAW_PENALTY
    if direct:
        _DRAW_PENALTY = BODY_COST
        try:
            p = path_between(a, b, stage)
        finally:
            _DRAW_PENALTY = 0
        result = expand_spins(p, stage) if p else p
    else:
        result = draw_path(a, b, stage, direct=True)
        if result and any(_unlisted(n, stage) for n in result):
            result = _way_around(a, b, stage, result)
    _DRAW_CACHE[key] = result
    return list(result) if result is not None else None

def _tile_open(g, x, y, stage, surf_ok):
    """Can the player occupy (x, y) at this stage?"""
    if not g.inb(x, y): return False
    st = g.obstacles.get((x, y))
    if st is not None and stage < st: return False
    # a Rock Smash rock needs HM06, picked up partway through stage 28 (the Ember
    # Spa). Even at/after its stage it stays solid until that stop is reached
    # (ROCK_SMASH_GATE); the token carries forward, so it's open from stage 29 on.
    # Untracked gates (_OPEN_GATES None -> reachability/matrix) treat it as open.
    if (x, y) in g.rock_smash and _OPEN_GATES is not None \
            and ROCK_SMASH_GATE not in _OPEN_GATES:
        return False
    gates = g.barrier_gates.get((x, y))
    if gates is not None:
        # the barrier's floor is drawn by the unlock script, not baked into the
        # layout, so decide it here outright: open once every gate trainer is
        # beaten (or when gates aren't being tracked), a wall until then.
        return _OPEN_GATES is None or gates <= _OPEN_GATES
    if (x, y) in g.card_doors:
        # a Silph Co locked door: a wall until the Card Key is picked up (tour.py
        # opens CARD_KEY_GATE at the 5F ball). Untracked gates mean open.
        return _OPEN_GATES is None or CARD_KEY_GATE in _OPEN_GATES
    if (x, y) in g.warp_tiles: return True
    if (x, y) in g.scripted_open: return True
    beh = g.b(x, y)
    if beh == MB_WATERFALL:
        # a waterfall is CLIMBED with HM07 Waterfall (from the post-game Icefall Cave),
        # not merely surfed -- so it's a wall until that stage. The Two Island Cape
        # Brink's upper shelf (move tutor, PP Max, Rare Candy) sits above one, so it's
        # post-game, not reachable on the stage-28 Sevii trip.
        return stage >= P.HM_STAGE["WATERFALL"] and g.c(x, y) == 0
    if beh in SURFABLE:
        # Surfable water, but a rock (or tree stump) sitting on it keeps collision 1
        # while its behavior still reads as water -- e.g. the rocks dotting Route 20
        # at y=15. That tile is a wall you surf AROUND, not through, so it needs clear
        # collision as well as Surf; without this the path cut straight through them.
        return surf_ok and g.c(x, y) == 0
    return g.c(x, y) == 0

def _edge_ok(src_beh, dst_beh, dx, dy):
    if dy > 0:  return src_beh not in _BLOCK_S and dst_beh not in _BLOCK_N
    if dy < 0:  return src_beh not in _BLOCK_N and dst_beh not in _BLOCK_S
    if dx > 0:  return src_beh not in _BLOCK_E and dst_beh not in _BLOCK_W
    if dx < 0:  return src_beh not in _BLOCK_W and dst_beh not in _BLOCK_E
    return True

def _elev_ok(g, x, y, gn, nx, ny):
    """The game blocks walking between mismatched elevations even where
    collision is clear -- a raised platform's cliff edge (the Mt. Moon fossil
    ridge) is a wall unless one side is a transition (0) or bridge (15)
    tile. Ledge hops, warps and surf mounts have their own rules."""
    a = g.elev[y * g.w + x]
    b = gn.elev[ny * gn.w + nx]
    return a == b or a in (0, 15) or b in (0, 15)

def _surf_ok(g, stage):
    """Surf works here once you own HM03 + badge and the map is at/past it."""
    return stage >= P.HM_STAGE["SURF"]

def neighbours(node, stage):
    """All moves out of (map, x, y): walking, ledges, spins, warps, edges."""
    name, x, y = node
    g = grid(name)
    surf = _surf_ok(g, stage)
    out = []

    for dest, st in _ferry_edges().get(node, ()):
        if stage >= st and _open_map(dest[0], stage):
            out.append((dest, FERRY_COST))

    for dest in _elevator_edges().get(node, ()):
        if not _open_map(dest[0], stage): continue
        # the Rocket Hideout lift only runs once you hold the Lift Key, so the
        # walk can't ride it to B4F's stair-less right wing before grabbing it
        # (tour.py opens the LIFT_GATE when the key node is reached). Untracked
        # gates (_OPEN_GATES None) mean "open", as for reachability and the matrix.
        if node[0].startswith("RocketHideout") and _OPEN_GATES is not None \
                and LIFT_GATE not in _OPEN_GATES:
            continue
        out.append((dest, ELEVATOR_COST))

    # standing on thin ice: it cracks, you land on the floor below
    below = HOLE_DROP.get(name)
    if below and g.b(x, y) == MB_THIN_ICE and _open_map(below, stage):
        bg = grid(below)
        if bg.inb(x, y) and _tile_open(bg, x, y, stage, _surf_ok(bg, stage)):
            out.append(((below, x, y), 1))

    # warps fire from the tile itself
    for wx, wy, dmap, dwid in g.warps:
        if (wx, wy) != (x, y) or dmap == "MAP_DYNAMIC": continue
        dname = _const_to_folder().get(dmap)
        if not dname or not _open_map(dname, stage): continue
        # 6F's up-stairs stay sealed until the Ghost Marowak is beaten; tour.py
        # opens MAROWAK_GATE when the walk reaches that fight. (Untracked gates,
        # _OPEN_GATES None, are open -- reachability and the matrix see 7F.)
        if node == _MAROWAK_STAIRS and dname.startswith("PokemonTower_7F") \
                and _OPEN_GATES is not None and MAROWAK_GATE not in _OPEN_GATES:
            continue
        # the rival seals the climb above 2F until you beat him
        if node == _RIVAL_STAIRS and dname.startswith("PokemonTower_3F") \
                and _OPEN_GATES is not None and RIVAL_TOWER_GATE not in _OPEN_GATES:
            continue
        # the secret-switch flag is global, so a warp between Mansion floors keeps
        # the pressed/reset state you're in; carry the ~pressed tag across it.
        if is_pressed(name) and dname in MANSION_FLOORS:
            dname = pressed_map(dname)
        dg = grid(dname)
        try: dw = dg.warps[int(dwid)]
        except (ValueError, IndexError): continue
        # never warp ONTO a fall-warp hole: the engine would drop you straight
        # through it, so such a pairing is only the hole's own one-way exit, not a
        # way up into it. Dropping this edge makes the Mansion holes one-way (you
        # fall down, you don't climb up the landing tile).
        if dg.b(dw[0], dw[1]) == MB_FALL_WARP: continue
        out.append(((dname, dw[0], dw[1]), 1))

    # press a Mansion statue: flip the global switch (reset <-> pressed) in place.
    # Standing beside a statue, you press it; the barriers on every floor swap, so
    # you step into the other state's geometry at the same tile.
    if base_map(name) in MANSION_FLOORS and mansion_statue_adjacent(base_map(name), x, y):
        flipped = base_map(name) if is_pressed(name) else pressed_map(name)
        out.append(((flipped, x, y), PRESS_COST))

    for dx, dy in DIRS:
        nx, ny = x + dx, y + dy
        if not g.inb(nx, ny):
            hop = _cross_connection(g, nx, ny, stage)
            if hop: out.append((hop, 1))
            continue
        beh = g.b(nx, ny)
        jump = MB_JUMP.get(beh)
        if jump:
            # a ledge is hopped only in its own direction, landing beyond it
            if (dx, dy) == jump:
                lx, ly = nx + dx, ny + dy
                if g.inb(lx, ly) and _tile_open(g, lx, ly, stage, surf):
                    out.append(((name, lx, ly), 2))
            continue
        if beh in MB_SPIN:
            slide = _spin_slide(g, nx, ny, stage, surf)
            if slide: out.append((slide[0], 1 + slide[1]))
            continue
        if _tile_open(g, nx, ny, stage, surf):
            if not _edge_ok(g.b(x, y), beh, dx, dy):
                continue
            if (_elev_ok(g, x, y, g, nx, ny)
                    or g.b(x, y) in SURFABLE or beh in SURFABLE
                    or (nx, ny) in g.warp_tiles or (x, y) in g.warp_tiles):
                # You can't walk THROUGH a Strength boulder: in Victory Road the drawn
                # line must route around them, not plow across one at body-cost (that's
                # how the 2F Guard Spec leg walked the player up a dead-end column and
                # told them to push a boulder that only jams). Hard wall while drawing
                # (_DRAW_PENALTY set); free for reachability/the matrix, so the route and
                # teams are unchanged. The item-forking boulders stay crossable (not in
                # the set) so their fork items still draw.
                if _DRAW_PENALTY and (name, nx, ny) in _vr_draw_walls():
                    continue
                # drawing prices a step onto a standing body far above any detour,
                # so the line skirts trainers and NPCs except at a real choke
                cost = 1 + (_DRAW_PENALTY if (nx, ny) in g.blockers else 0)
                if _OBSTACLE_PRICE and _unlisted((name, nx, ny), stage): cost += _OBSTACLE_PRICE
                out.append(((name, nx, ny), cost))
    return out

def _spin_slide(g, x, y, stage, surf, want_path=False):
    """Ride from the arrow at (x, y). Per the ROM's TryUpdatePlayerSpinDirection,
    once spinning you keep moving in the current arrow's direction -- redirected by
    each new arrow you pass and CARRIED ACROSS PLAIN FLOOR -- and you only stop on
    a landing pad (MB_STOP_SPINNING) or where a wall blocks the way. (The old model
    stopped at the first floor tile, cutting the belt short.) With want_path, also
    returns every square ridden, so the drawn line follows the whole slide."""
    d = MB_SPIN.get(g.b(x, y))
    if d is None: return None
    ridden = []
    while True:
        beh = g.b(x, y)
        if beh == MB_STOP_SPINNING:                 # a landing pad ends the slide
            stop = (g.name, x, y)
            return (stop, len(ridden), ridden) if want_path else (stop, len(ridden))
        nd = MB_SPIN.get(beh)
        if nd is not None: d = nd                   # a new arrow redirects; floor keeps d
        nx, ny = x + d[0], y + d[1]
        if not (g.inb(nx, ny) and _tile_open(g, nx, ny, stage, surf)):
            stop = (g.name, x, y)                   # blocked ahead: stop here
            return (stop, len(ridden), ridden) if want_path else (stop, len(ridden))
        ridden.append((g.name, x, y))
        x, y = nx, ny
        if len(ridden) > 300: return None

def _spin_route(a, b, stage):
    """The orthogonal tile-by-tile route of a spin-slide edge a -> b (step onto an
    arrow beside `a`, ride to `b`), or None if `a`->`b` isn't one. Used to draw the
    slide honestly rather than as a diagonal jump between its endpoints."""
    if a[0] != b[0]: return None
    g = grid(a[0]); surf = _surf_ok(g, stage)
    for dx, dy in DIRS:
        nx, ny = a[1] + dx, a[2] + dy
        if not g.inb(nx, ny) or g.b(nx, ny) not in MB_SPIN: continue
        r = _spin_slide(g, nx, ny, stage, surf, want_path=True)
        if r and r[0] == b:
            return [a] + r[2] + [b]
    return None

def expand_spins(path, stage):
    """Rewrite a drawn path so every spin-slide edge (a diagonal/gap jump between
    an arrow's entry and its stop) becomes the orthogonal squares actually ridden.
    Purely cosmetic -- costs and reachability are untouched."""
    if not path: return path
    out = [path[0]]
    for a, b in zip(path, path[1:]):
        step = (abs(a[1] - b[1]) + abs(a[2] - b[2])) if a[0] == b[0] else 1
        if a[0] == b[0] and step != 1:          # same map, not a single orthogonal step
            r = _spin_route(a, b, stage)
            if r:
                out.extend(r[1:]); continue
        out.append(b)
    return out

@functools.lru_cache(maxsize=None)
def _connection_list(name):
    mj = R.maps()[name]
    out = []
    for c in (mj.get("connections") or []):
        nb = R._const_name(c["map"])
        if nb: out.append((c["direction"], int(c.get("offset", 0)), nb))
    return out

def _cross_connection(g, x, y, stage):
    """Step off a map edge onto the connected map, honouring the offset."""
    for direction, off, nb in _connection_list(g.name):
        if not _open_map(nb, stage): continue
        ng = grid(nb)
        if direction == "down" and y >= g.h:
            tx, ty = x - off, 0
        elif direction == "up" and y < 0:
            tx, ty = x - off, ng.h - 1
        elif direction == "right" and x >= g.w:
            tx, ty = 0, y - off
        elif direction == "left" and x < 0:
            tx, ty = ng.w - 1, y - off
        else:
            continue
        if ng.inb(tx, ty) and _tile_open(ng, tx, ty, stage, _surf_ok(ng, stage)):
            sx = min(max(x, 0), g.w - 1); sy = min(max(y, 0), g.h - 1)
            if (_elev_ok(g, sx, sy, ng, tx, ty)
                    or g.b(sx, sy) in SURFABLE or ng.b(tx, ty) in SURFABLE):
                return (nb, tx, ty)
    return None

@functools.lru_cache(maxsize=None)
def _open_map(name, stage):
    st = _map_stage(name)
    return st is not None and st <= stage

# Fly and Teleport only work in the open air (IsMapTypeOutdoors, src/overworld.c:
# ROUTE/TOWN/CITY/OCEAN_ROUTE/UNDERWATER). You can't fly or teleport out of a
# building or a cave -- there you Dig or Escape Rope (allow_escaping) instead.
_OUTDOOR_TYPES = {"MAP_TYPE_ROUTE", "MAP_TYPE_TOWN", "MAP_TYPE_CITY",
                  "MAP_TYPE_OCEAN_ROUTE", "MAP_TYPE_UNDERWATER"}
@functools.lru_cache(maxsize=None)
def is_outdoors(name):
    mj = R.maps().get(base_map(name))
    return bool(mj) and mj.get("map_type") in _OUTDOOR_TYPES

def _fly_launchable(name):
    """A map you can't be Flown/Teleported out of OUTRIGHT, but whose warps still
    only lead toward open air -- a pass-through building (a gatehouse, a Center's
    upper floor, a department store, the Pokemon League rooms): not itself outdoors
    and not an escapable dungeon. Its own warps either reach outdoors or lead to
    another such pass-through, so you walk to a door and step outside."""
    if is_outdoors(name):
        return False
    mj = R.maps().get(name) or {}
    # allow_escaping marks a cave you Dig / Escape-Rope out of (Power Plant, the Sevii
    # caves) rather than walk to a door and fly from -- except the Saffron Gym, whose
    # flag is for its teleporter maze yet whose doors still open onto Saffron City.
    if mj.get("allow_escaping") and not name.endswith("_Gym"):
        return False
    return True

@functools.lru_cache(maxsize=1)
def _fly_origin_set():
    """Fixpoint over the launchable maps: one is a Fly origin if EVERY leaving warp
    lands outdoors or on another Fly-origin building. A gatehouse's 2F opens only
    onto its 1F, which opens onto the route -- so you step down and out and fly; a
    deep tower's floors lead to more floors that never clear to open air on their
    own warps (SilphCo, the Mansion, Victory Road), so it never settles True."""
    folder = _const_to_folder()
    cand = [n for n in R.maps() if _fly_launchable(n)]
    def leaving(name):
        mj = R.maps().get(name) or {}
        out = set()
        for w in mj.get("warp_events", []):
            dm = w.get("dest_map", "")
            if dm in ("", "MAP_DYNAMIC"): continue
            d = folder.get(dm)
            # self-warps (the Saffron Gym's 30 teleporter pads) and elevator cars
            # aren't exits; neither are event-only closed islands
            if not d or d == name or d.endswith("_Elevator") \
               or d.startswith(_CLOSED_PREFIXES):
                continue
            out.add(d)
        return out
    leaves = {n: leaving(n) for n in cand}
    ok = {n for n in cand if leaves[n]}          # a sealed room (no exits) can't fly out
    changed = True
    while changed:                               # peel off any that still points at a non-origin
        changed = False
        for n in list(ok):
            if not all(is_outdoors(d) or d in ok for d in leaves[n]):
                ok.discard(n); changed = True
    return frozenset(ok)

def fly_origin(name):
    """Can you launch Fly from this map? Fly needs open air
    (Overworld_MapTypeAllowsTeleportAndFly: ROUTE/TOWN/CITY/OCEAN_ROUTE). An outdoor
    map always qualifies; an indoor one qualifies when you can walk out to open air
    through nothing but pass-through building floors (_fly_origin_set) -- a gatehouse,
    a Center's 2F, the department store, the Pokemon League rooms. A multi-floor
    dungeon whose stairs lead to more cave/tower (SilphCo, the Mansion, Victory Road)
    or an escapable cave (Power Plant, the Sevii caves) does NOT: there you Dig or
    Escape-Rope out, which the Dig model owns, not step to a door and fly.

    Fly is also unavailable ON the Sevii Islands: the Town Map doesn't cover them,
    so you can't launch Fly there at all -- you ride the Seagallop ferry back to
    Kanto first. Excluding them keeps the route from flying out of Sevii mid-trip
    (then having to ferry all the way back to finish an island)."""
    if is_sevii(name):
        return False
    return is_outdoors(name) or name in _fly_origin_set()

@functools.lru_cache(maxsize=None)
def fly_launch_cost(node, stage):
    """Steps from `node` out to the open air Fly needs (0 when already outside).
    From inside a fly_origin building it's the walk to the door plus the step onto
    the route; INF when no outdoor tile is reachable. Only meaningful for a
    fly_origin map -- a deep interior would wander far before finding open air."""
    if is_outdoors(node[0]):
        return 0
    import heapq
    dist = {node: 0}
    pq = [(0, node)]
    while pq:
        d, nd = heapq.heappop(pq)
        if d > dist.get(nd, 1 << 30):
            continue
        if is_outdoors(nd[0]):
            return d
        for nxt, cost in neighbours(nd, stage):
            v = d + cost
            if v < dist.get(nxt, 1 << 30):
                dist[nxt] = v
                heapq.heappush(pq, (v, nxt))
    return 1 << 30

# Dig / Escape Rope (CanUseEscapeRopeOnCurrMap: gMapHeader.allowEscaping) warp
# you to the mouth you entered by. That mouth is only unambiguous when the
# escapable region has exactly ONE way out -- Power Plant, the Mansion, Cerulean
# Cave, the Rocket Hideout. In a through-cave (Rock Tunnel, Mt. Moon, Diglett's,
# Victory Road) Escape Rope drops you back at whichever end you came in, so it
# never shortens a crossing; those regions get no mouth here.
@functools.lru_cache(maxsize=1)
def _dungeon_regions():
    """(region_of, mouths): each allow_escaping map's region (linked caves share
    one), and that region's set of drop tiles (where its warps out of the region
    land you)."""
    maps = R.maps()
    esc = [n for n in maps if maps[n].get("allow_escaping")]
    escset = set(esc)
    folder = _const_to_folder()
    parent = {n: n for n in esc}                 # union-find over linked caves
    def find(a):
        while parent[a] != a: parent[a] = parent[parent[a]]; a = parent[a]
        return a
    for n in esc:
        for w in maps[n].get("warp_events", []):
            d = folder.get(w.get("dest_map", ""))
            if d in escset: parent[find(n)] = find(d)
    mouths = collections.defaultdict(set)        # region -> drop tiles
    for n in esc:
        r = find(n)
        for w in maps[n].get("warp_events", []):
            dm = w.get("dest_map", "")
            d = folder.get(dm)
            if dm == "MAP_DYNAMIC" or d in escset or d is None: continue
            # an elevator car (its own return warp is MAP_DYNAMIC) is internal
            # transport between the complex's floors, not a way out of it
            if d.startswith(_CLOSED_PREFIXES) or d.endswith("_Elevator"): continue
            try: wt = grid(d).warps[int(w.get("dest_warp_id", "0"))]
            except (ValueError, IndexError): continue
            # Dig comes out at the last door from the open air (UpdateEscapeWarp,
            # src/overworld.c), so past a building in between: from the Rocket Hideout to
            # Celadon's street, not to the Game Corner's floor
            outs = [(d, wt[0], wt[1])] if is_outdoors(d) else _street_doors(d)
            mouths[r].update(outs or [(d, wt[0], wt[1])])
    return {n: find(n) for n in esc}, dict(mouths)

def _street_doors(building):
    """The outdoor tiles a building's own doors open on."""
    folder, out = _const_to_folder(), []
    for w in R.maps()[building].get("warp_events", []):
        d = folder.get(w.get("dest_map", ""))
        if d and is_outdoors(d):
            try: out.append((d, *grid(d).warps[int(w.get("dest_warp_id", "0"))][:2]))
            except (ValueError, IndexError): continue
    return out

@functools.lru_cache(maxsize=1)
def _dungeon_mouths():
    region_of, mouths = _dungeon_regions()
    return {n: (next(iter(mouths[r])) if len(mouths[r]) == 1 else None)
            for n, r in region_of.items()}

def dungeon_mouth(tile):
    """The single tile Dig/Escape Rope drops you at from inside `tile`'s cave,
    or None when `tile` isn't in a cave or the cave is a multi-mouth through-cave
    (where Dig only sends you back the way you came)."""
    return _dungeon_mouths().get(tile[0])

def escapable_to_air(tile):
    """True when Escape Rope from inside `tile`'s cave lands you in OPEN AIR -- any
    one of the region's doors opens outdoors. Looser than dungeon_mouth on purpose:
    a Dig-then-Fly doesn't care WHICH of several doors you pop out of (the Power
    Plant has five, all onto Route 10), because you Fly off whichever it is; only
    plain Dig, which then walks on, needs the single unambiguous mouth."""
    region_of, mouths = _dungeon_regions()
    r = region_of.get(tile[0])
    return r is not None and any(is_outdoors(m[0]) for m in mouths.get(r, ()))

def encounter_anchor(name, mode="land"):
    """A tile that stands for this map's encounter ground: the land-encounter
    (or surfable, or shoreline for fishing) tile nearest the way in — the
    middle of a cave can be a pocket the corridors never touch."""
    g = grid(name)
    if g.warps:
        cx, cy = float(g.warps[0][0]), float(g.warps[0][1])
    else:
        cx, cy = g.w / 2.0, g.h / 2.0
    best, bestd = None, 1e18
    for y in range(g.h):
        for x in range(g.w):
            if mode == "water":
                ok = g.b(x, y) in SURFABLE
            elif mode == "shore":
                ok = (g.c(x, y) == 0 and g.b(x, y) not in SURFABLE
                      and any(g.inb(x + dx, y + dy)
                              and g.b(x + dx, y + dy) in SURFABLE
                              for dx, dy in DIRS))
            else:
                ok = g.c(x, y) == 0 and g.enc[y * g.w + x] == 1
            if ok:
                d = (x - cx) ** 2 + (y - cy) ** 2
                if d < bestd: best, bestd = (x, y), d
    return best

def first_open_tile(name):
    """Any plainly walkable tile, nearest the middle — a last-resort anchor
    for a scripted battle on a map with no warps and no known tile."""
    g = grid(name)
    cx, cy = g.w / 2.0, g.h / 2.0
    best, bestd = None, 1e18
    for y in range(g.h):
        for x in range(g.w):
            if g.c(x, y) == 0 and g.b(x, y) == 0:
                d = (x - cx) ** 2 + (y - cy) ** 2
                if d < bestd: best, bestd = (x, y), d
    return best

@functools.lru_cache(maxsize=1)
def center_nodes():
    """Every heal spot in the game -- where Fly puts you down."""
    hl = json.load(open(f"{REPO}/src/data/heal_locations.json"))["heal_locations"]
    out = []
    for h in hl:
        name = _const_to_folder().get(h["map"])
        if name and _map_stage(name) is not None:
            out.append((name, h["x"], h["y"]))
    return out

# ------------------------------------------------------------------ search
@functools.lru_cache(maxsize=None)
def center_on_foot(node):
    """Can the player walk from this tile to its town's Pokémon Center door without
    leaving the map or clearing a cut tree, rock or boulder? Celadon's Gym stands behind
    a cut tree (CeladonCity's object_events, EventScript_CutTree), so the walk out of it
    is in Celadon City, and has Cut still to use, before it can reach the PC."""
    g, seen, todo = grid(node[0]), {node}, [node]
    while todo:
        at = todo.pop()
        for nxt, _ in neighbours(at, P.ROUTE_MAX_STAGE):
            if "PokemonCenter" in nxt[0]: return True
            if nxt[0] != node[0] or nxt in seen or nxt[1:] in g.obstacle_hm: continue
            seen.add(nxt); todo.append(nxt)
    return False

def bfs(start, stage, targets=None, want_paths=False):
    """Dijkstra (ledges cost 2, slides more) from one tile over the whole
    stage-gated world. Returns {node: dist}; with want_paths, also parents."""
    import heapq
    dist, parent = {start: 0}, {start: None}
    pq = [(0, start)]
    remaining = set(targets) if targets is not None else None
    if remaining is not None: remaining.discard(start)
    while pq:
        d, node = heapq.heappop(pq)
        if d > dist.get(node, 1 << 30): continue
        if remaining is not None:
            remaining.discard(node)
            if not remaining: break
        for nxt, cost in neighbours(node, stage):
            nd = d + cost
            if nd < dist.get(nxt, 1 << 30):
                dist[nxt] = nd
                parent[nxt] = node
                heapq.heappush(pq, (nd, nxt))
    return (dist, parent) if want_paths else dist

def bfs_multi(starts, stage):
    """Dijkstra from many seeds at once: distance to the NEAREST seed, with
    parents for path reconstruction. This is what Fly costs: land at the best
    Pokémon Center and walk from there."""
    import heapq
    dist, parent = {}, {}
    pq = []
    for s in starts:
        dist[s] = 0; parent[s] = None
        heapq.heappush(pq, (0, s))
    while pq:
        d, node = heapq.heappop(pq)
        if d > dist.get(node, 1 << 30): continue
        for nxt, cost in neighbours(node, stage):
            nd = d + cost
            if nd < dist.get(nxt, 1 << 30):
                dist[nxt] = nd
                parent[nxt] = node
                heapq.heappush(pq, (nd, nxt))
    return dist, parent

def walk_back(parent, node):
    path, cur = [], node
    while cur is not None:
        path.append(cur); cur = parent.get(cur)
    return path[::-1]

def path_between(a, b, stage):
    """Actual tile path a -> b at this stage, or None."""
    dist, parent = bfs(a, stage, targets=[b], want_paths=True)
    if b not in dist: return None
    return walk_back(parent, b)

def reach_tile(node, stage):
    """Interactables sit ON solid tiles; you stand next to them. The node we
    route to is the object's own tile if enterable, else any open neighbour.
    (Standing-next-to a trainer/NPC is handled when the path is DRAWN -- the last
    tile is trimmed so the walk stops beside the body, not on it; here we only
    need a tile reachability can key on, which the object's own tile gives even on
    the spin-floor puzzles where a fixed adjacent tile would not be reachable.)"""
    name, x, y = node
    # A Mansion stop may only be stand-able in one switch state (the Secret Key's
    # room is walled until you flip the switch): try the reset floor first, then
    # its ~pressed variant, so the routed target is a node the pathfinder can
    # actually reach (it presses a statue to get there).
    cands = (name, pressed_map(name)) if name in MANSION_FLOORS else (name,)
    for cand in cands:
        g = grid(cand)
        surf = _surf_ok(g, stage)
        if _tile_open(g, x, y, stage, surf): return (cand, x, y)
        for dx, dy in DIRS:
            nx, ny = x + dx, y + dy
            if g.inb(nx, ny) and _tile_open(g, nx, ny, stage, surf):
                return (cand, nx, ny)
    return node

# ------------------------------------------------------------------ start point
def spawn():
    """Your bedroom door, effectively: the Pallet Town heal spot."""
    hl = json.load(open(f"{REPO}/src/data/heal_locations.json"))["heal_locations"]
    for h in hl:
        if "PALLET" in h["map"]:
            name = _const_to_folder().get(h["map"])
            if name: return (name, h["x"], h["y"])
    return ("PalletTown", 6, 8)

if __name__ == "__main__":
    s = spawn()
    print("spawn:", s)
    for stage in (0, 5, 11, 20):
        d = bfs(s, stage)
        maps = {n[0] for n in d}
        print(f"stage {stage:2}: {len(d):7} tiles reachable across {len(maps):3} maps")
