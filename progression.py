#!/usr/bin/env python3
"""Progression model for Pokemon LeafGreen.

Defines the ordered stages of a normal playthrough, assigns every map to the
earliest stage at which it can be reached, gates encounter methods behind the
HMs and rods that enable them, and computes the pool of Pokemon a player could
actually have in hand at each point.

Gate facts (badge requirements, HM locations, the post-Blaine Sevii trigger)
were verified against the pokefirered decompilation.
"""
import json, os, functools as _functools
from collections import defaultdict
import engine as E

# ------------------------------------------------------------------ stages
# badges: number held ON ARRIVAL at the stage.
STAGES = [
    dict(id=0,  name="Pallet Town",              chapter="Getting started", badges=0, level=5),
    dict(id=1,  name="Route 1 & Viridian City",  chapter="Getting started", badges=0, level=6),
    dict(id=2,  name="Route 22 (early)",         chapter="Getting started", badges=0, level=8),
    dict(id=3,  name="Route 2 & Viridian Forest",chapter="Getting started", badges=0, level=13),
    dict(id=4,  name="Pewter City — Brock",      chapter="Boulder Badge",   badges=0, level=13, gym="Brock"),
    dict(id=5,  name="Route 3 & Mt. Moon",       chapter="Boulder Badge",   badges=1, level=13),
    dict(id=6,  name="Route 4 & Cerulean City",  chapter="Boulder Badge",   badges=1, level=13),
    dict(id=7,  name="Nugget Bridge & Routes 24-25", chapter="Boulder Badge", badges=1, level=18),
    dict(id=8,  name="Cerulean Gym — Misty",     chapter="Cascade Badge",   badges=1, level=20, gym="Misty"),
    dict(id=9,  name="Routes 5-6 & Vermilion City", chapter="Cascade Badge",badges=2, level=20),
    dict(id=10, name="S.S. Anne",                chapter="Cascade Badge",   badges=2, level=20),
    dict(id=11, name="Vermilion Gym — Lt. Surge",chapter="Thunder Badge",   badges=2, level=20, gym="Lt. Surge"),
    dict(id=12, name="Route 11 & Diglett's Cave",chapter="Thunder Badge",   badges=3, level=20),
    dict(id=13, name="Routes 9-10 & Rock Tunnel",chapter="Thunder Badge",   badges=3, level=21),
    dict(id=14, name="Lavender Town & Routes 7-8", chapter="Thunder Badge", badges=3, level=21),
    dict(id=15, name="Celadon City",             chapter="Thunder Badge",   badges=3, level=21),
    dict(id=16, name="Celadon Gym — Erika",      chapter="Rainbow Badge",   badges=3, level=21, gym="Erika"),
    dict(id=17, name="Rocket Hideout",           chapter="Rainbow Badge",   badges=4, level=23),
    dict(id=18, name="Pokémon Tower",            chapter="Rainbow Badge",   badges=4, level=23),
    dict(id=19, name="Routes 12-15 (Snorlax)",   chapter="Rainbow Badge",   badges=4, level=31),
    dict(id=20, name="Routes 16-18 (Cycling Road)", chapter="Rainbow Badge",badges=4, level=31),
    dict(id=21, name="Fuchsia City & Safari Zone", chapter="Rainbow Badge", badges=4, level=31),
    dict(id=22, name="Fuchsia Gym — Koga",       chapter="Soul Badge",      badges=4, level=32, gym="Koga"),
    dict(id=23, name="Saffron City & Silph Co.", chapter="Soul Badge",      badges=5, level=38),
    dict(id=24, name="Saffron Gym — Sabrina",    chapter="Marsh Badge",     badges=5, level=38, gym="Sabrina"),
    dict(id=25, name="Sea routes 19-21 & Seafoam Islands", chapter="Marsh Badge", badges=6, level=38),
    dict(id=26, name="Cinnabar Island & Pokemon Mansion",  chapter="Marsh Badge", badges=6, level=38),
    dict(id=27, name="Cinnabar Gym — Blaine",    chapter="Volcano Badge",   badges=6, level=38, gym="Blaine"),
    dict(id=28, name="Sevii Islands 1-3",        chapter="Volcano Badge",   badges=7, level=38),
    dict(id=29, name="Viridian Gym — Giovanni",  chapter="Earth Badge",     badges=7, level=38, gym="Giovanni"),
    dict(id=30, name="Route 22 (late) & Route 23", chapter="Victory Road",  badges=8, level=38),
    dict(id=31, name="Victory Road",             chapter="Victory Road",    badges=8, level=45),
    # The League: Lorelei -> Bruno -> Agatha -> Lance -> Champion back to back. You
    # heal and revive from the bag between members (each is fought at full HP) but
    # PP carries across all five; the trainers' own Full Restores (two each,
    # src/data/trainers.h) are charged by trainer_items. The bar is the run-wide one:
    # no full wipe (faints are fine, >=1 Pokemon standing at the end of each fight),
    # with League tactics (X items, bought heals, setup moves; tactics.py) and the
    # team builder's swap pass. The full pass-2 solve clears every starter, trade
    # mode and version at 55 once the trainers' Full Restores are charged on a foe a
    # fainted member left damaged (it heals on its next action, per ShouldUseItem).
    # Stages 0-31 keep the curve verified after the faint fix, raised only where a
    # stage wiped: the per-foe battle planner is myopic, so lowering them reshuffles
    # which section wipes rather than settling.
    dict(id=32, name="Elite Four & Champion",    chapter="Pokémon League",  badges=8, level=55),
    dict(id=33, name="Post-game: Sevii Islands 4-7", chapter="Post-game",   badges=8, level=62),
    dict(id=34, name="Post-game: Cerulean Cave", chapter="Post-game",       badges=8, level=68),
]
STAGE_BY_ID = {s["id"]: s for s in STAGES}

MAX_STAGE = max(s["id"] for s in STAGES)
# How far routing + team building run. The post-game (stage 33 Sevii 4-7, stage 34
# Cerulean Cave) is DROPPED for now while the mid-game teams are stabilised -- the
# post-game islands were doing goofy things. Set LGMAX_MAX_STAGE=34 (or edit the
# default) to restore the full completion run. Everything after this stage is left
# out of the harvest, so nothing post-game is routed, solved, or flagged uncollected.
ROUTE_MAX_STAGE = int(os.environ.get("LGMAX_MAX_STAGE", "32"))

# Badge -> stage at which it is HELD (the gym stage is where you fight, so the
# badge is held from the next stage onward).
BADGE_STAGE = {1: 5, 2: 9, 3: 12, 4: 17, 5: 23, 6: 25, 7: 28, 8: 30}

# HM field-move usability: stage at which you have BOTH the HM and its badge.
# (HM location and badge requirement both verified in the decomp.)
HM_STAGE = {
    "CUT": 11,        # HM01 on the S.S. Anne; needs Cascade Badge (held from 9)
    # HM02 is picked up mid-stage-20 at the Route 16 house. Fly answers no
    # obstacle (unlike the other HMs, which the route uses on a puzzle later in
    # the same stage they're obtained), so nothing pins its pickup before its
    # use -- showing the party carrying Fly for all of stage 20 (on Route 16,
    # before the house) is premature. It's reliably in hand from stage 21.
    "FLY": 21,        # HM02 Route 16 house (stage 20); needs Thunder Badge
    "SURF": 23,       # HM03 Safari Zone Secret House; needs Soul Badge (held from 23)
    "STRENGTH": 21,   # HM04 from the Warden for the Gold Teeth; needs Rainbow Badge
    "FLASH": 13,      # HM05 Route 2 East Building; needs Boulder Badge
    "ROCK_SMASH": 28, # HM06 Kindle Road, One Island — post-Blaine only
    "WATERFALL": 33,  # HM07 Icefall Cave, Four Island — post-game only
}

ROD_STAGE = {"old_rod": 9, "good_rod": 21, "super_rod": 19}

# ------------------------------------------------------------------ map -> stage
MAP_STAGE = {
    "PALLET_TOWN": 0, "ROUTE1": 1, "VIRIDIAN_CITY": 1, "ROUTE22": 2,
    "ROUTE2": 3, "VIRIDIAN_FOREST": 3, "PEWTER_CITY": 4,
    "ROUTE3": 5, "MT_MOON_1F": 5, "MT_MOON_B1F": 5, "MT_MOON_B2F": 5,
    "ROUTE4": 6, "CERULEAN_CITY": 6, "ROUTE24": 7, "ROUTE25": 7,
    "ROUTE5": 9, "ROUTE6": 9, "VERMILION_CITY": 9,
    "SSANNE_EXTERIOR": 10, "SSANNE_1F_ROOM2": 10, "SSANNE_1F_ROOM5": 10,
    "SSANNE_1F_ROOM7": 10, "SSANNE_2F_CORRIDOR": 10, "SSANNE_2F_ROOM2": 10,
    "SSANNE_2F_ROOM4": 10, "SSANNE_B1F_ROOM1": 10, "SSANNE_B1F_ROOM2": 10,
    "SSANNE_B1F_ROOM3": 10, "SSANNE_B1F_ROOM4": 10, "SSANNE_DECK": 10,
    "ROUTE11": 12, "DIGLETTS_CAVE_B1F": 12,
    "ROUTE9": 13, "ROUTE10": 13, "ROCK_TUNNEL_1F": 13, "ROCK_TUNNEL_B1F": 13,
    "LAVENDER_TOWN": 14, "ROUTE8": 14, "ROUTE7": 14,
    "CELADON_CITY": 15,
    "ROCKET_HIDEOUT_B1F": 17, "ROCKET_HIDEOUT_B2F": 17,
    "ROCKET_HIDEOUT_B3F": 17, "ROCKET_HIDEOUT_B4F": 17,
    "POKEMON_TOWER_3F": 18, "POKEMON_TOWER_4F": 18, "POKEMON_TOWER_5F": 18,
    "POKEMON_TOWER_6F": 18, "POKEMON_TOWER_7F": 18,
    "ROUTE12": 19, "ROUTE13": 19, "ROUTE14": 19, "ROUTE15": 19,
    "ROUTE16": 20, "ROUTE17": 20, "ROUTE18": 20,
    "FUCHSIA_CITY": 21, "SAFARI_ZONE_CENTER": 21, "SAFARI_ZONE_EAST": 21,
    "SAFARI_ZONE_NORTH": 21, "SAFARI_ZONE_WEST": 21,
    # Saffron opens for TRANSIT once you hand a gate guard the Tea from the
    # Celadon Condominiums (stage 15; the gate scripts check FLAG_GOT_TEA), not
    # at the Silph/Sabrina story (23). Opening it here lets the walk cut straight
    # through Saffron instead of the long Rock Tunnel backtrack -- Silph Co., the
    # gym and the Dojo stay gated by LOCATION_STAGE (23/24), so only the outdoor
    # city opens early.
    "SAFFRON_CITY": 16,
    "ROUTE19": 25, "ROUTE20": 25, "ROUTE21_NORTH": 25, "ROUTE21_SOUTH": 25,
    "SEAFOAM_ISLANDS_1F": 25, "SEAFOAM_ISLANDS_B1F": 25, "SEAFOAM_ISLANDS_B2F": 25,
    "SEAFOAM_ISLANDS_B3F": 25, "SEAFOAM_ISLANDS_B4F": 25,
    "POWER_PLANT": 25,
    "CINNABAR_ISLAND": 26, "POKEMON_MANSION_1F": 26, "POKEMON_MANSION_2F": 26,
    "POKEMON_MANSION_3F": 26, "POKEMON_MANSION_B1F": 26,
    # Sevii 1-3 open only after Blaine
    "ONE_ISLAND": 28, "ONE_ISLAND_KINDLE_ROAD": 28, "ONE_ISLAND_TREASURE_BEACH": 28,
    "MT_EMBER_EXTERIOR": 28, "MT_EMBER_SUMMIT_PATH_1F": 28,
    "MT_EMBER_SUMMIT_PATH_2F": 28, "MT_EMBER_SUMMIT_PATH_3F": 28,
    "THREE_ISLAND": 28, "THREE_ISLAND_PORT": 28,
    "THREE_ISLAND_BOND_BRIDGE": 28, "THREE_ISLAND_BERRY_FOREST": 28,
    # Cape Brink's shelf (move tutor, PP Max, Rare Candy) is reached by HM07
    # Waterfall, and the Dunsparce Tunnel is only dug out once the National Dex is
    # enabled -- both post-game, not the stage-28 Sevii 1-3 trip.
    "TWO_ISLAND_CAPE_BRINK": 33, "THREE_ISLAND_DUNSPARCE_TUNNEL": 33,
    "ROUTE23": 30,
    "VICTORY_ROAD_1F": 31, "VICTORY_ROAD_2F": 31, "VICTORY_ROAD_3F": 31,
    "INDIGO_PLATEAU_EXTERIOR": 32,
    # Ruby Path is post-game (needs National Dex quest)
    "MT_EMBER_RUBY_PATH_1F": 33, "MT_EMBER_RUBY_PATH_B1F": 33,
    "MT_EMBER_RUBY_PATH_B1F_STAIRS": 33, "MT_EMBER_RUBY_PATH_B2F": 33,
    "MT_EMBER_RUBY_PATH_B2F_STAIRS": 33, "MT_EMBER_RUBY_PATH_B3F": 33,
    "CERULEAN_CAVE_1F": 34, "CERULEAN_CAVE_2F": 34, "CERULEAN_CAVE_B1F": 34,
}

def map_stage(map_const):
    """Earliest stage at which a map is reachable."""
    m = map_const.replace("MAP_", "")
    if m in MAP_STAGE: return MAP_STAGE[m]
    # Sevii 4-7 and everything else post-game
    for pref in ("FOUR_ISLAND", "FIVE_ISLAND", "SIX_ISLAND", "SEVEN_ISLAND"):
        if m.startswith(pref): return 33
    if m.startswith("ONE_ISLAND") or m.startswith("TWO_ISLAND") or m.startswith("THREE_ISLAND") \
       or m.startswith("MT_EMBER"):
        return 28
    return 33   # unknown -> treat as post-game rather than claiming early access

METHOD_GATE = {
    "land_mons": 0,
    "water_mons": HM_STAGE["SURF"],
    "rock_smash_mons": HM_STAGE["ROCK_SMASH"],
}

# ------------------------------------------------------------------ non-wild sources
STATIC_SOURCES = [
    # (species, stage, kind, note)
    ("SPECIES_BULBASAUR",  0, "starter",  "Starter choice, Oak's Lab"),
    ("SPECIES_CHARMANDER", 0, "starter",  "Starter choice, Oak's Lab"),
    ("SPECIES_SQUIRTLE",   0, "starter",  "Starter choice, Oak's Lab"),
    ("SPECIES_MAGIKARP",   5, "purchase", "Route 4 salesman, 500"),
    # Abra and Clefairy are also Game Corner prizes, but they're wild earlier
    # (Route 24 / Mt. Moon) so the wild source wins. Dratini and the version's bug,
    # Pinsir in LeafGreen and Scyther in FireRed, are wild too — Safari Zone
    # super-rod / grass (sSafariZoneCenter_*, src/data/wild_encounters.json) — just
    # later than the prize, so they are deliberately NOT listed here: a completionist
    # catches them free rather than paying 8,300 coins for the pair in FireRed or 7,100
    # in LeafGreen (CeladonCity_GameCorner_PrizeRoom/scripts.inc). Porygon is the only
    # genuinely Game-Corner-exclusive one.
    ("SPECIES_ABRA",      15, "prize",    "Celadon Game Corner prize"),
    ("SPECIES_CLEFAIRY",  15, "prize",    "Celadon Game Corner prize"),
    ("SPECIES_PORYGON",   15, "prize",    "Celadon Game Corner prize"),
    ("SPECIES_EEVEE",     15, "gift",     "Celadon Condominiums roof, L25"),
    ("SPECIES_HYPNO",     28, "static",   "Berry Forest, Three Island (Lostelle), L30"),
    # The Ghost Marowak on Pokemon Tower 6F can't be caught (a scripted fight, kept as
    # a tour event), so it is NOT how you obtain Marowak -- you evolve a Cubone at L28.
    # Listing it here as a static masked that evolution, leaving the Dex/guide with no
    # "evolve at L28" note; drop it so Marowak flows from the Cubone -> Marowak evo.
    ("SPECIES_SNORLAX",   19, "static",   "Route 12 / Route 16, L30"),
    ("SPECIES_HITMONLEE", 23, "gift",     "Saffron Fighting Dojo (choose one)"),
    ("SPECIES_HITMONCHAN",23, "gift",     "Saffron Fighting Dojo (choose one)"),
    ("SPECIES_LAPRAS",    23, "gift",     "Silph Co. 7F, L25"),
    ("SPECIES_ELECTRODE", 25, "static",   "Power Plant, L34"),
    ("SPECIES_ZAPDOS",    25, "static",   "Power Plant, L50"),
    ("SPECIES_ARTICUNO",  25, "static",   "Seafoam Islands, L50"),
    ("SPECIES_OMANYTE",   26, "fossil",   "Helix Fossil (Mt. Moon) revived at Cinnabar Lab"),
    ("SPECIES_KABUTO",    26, "fossil",   "Dome Fossil (Mt. Moon) revived at Cinnabar Lab"),
    ("SPECIES_AERODACTYL",26, "fossil",   "Old Amber (Pewter Museum) revived at Cinnabar Lab"),
    ("SPECIES_MOLTRES",   28, "static",   "Mt. Ember, L50"),
    ("SPECIES_MEWTWO",    34, "static",   "Cerulean Cave, L70"),
    ("SPECIES_TOGEPI",    33, "gift",     "Water Labyrinth egg, Five Island"),
]

# In-game trades (src/data/ingame_trades.h). Three differ by version (received,
# given): the Nidoran gender trade and the Nidorino/Nidorina trade reverse between
# games, and the Lickitung trade asks for a Golduck in FireRed but a Slowbro in
# LeafGreen (INGAME_TRADE_NIDORAN / _NIDORINOA / _LICKITUNG `#ifdef` blocks).
_FR = E.VERSION == "fr"
INGAME_TRADES = [
    ("SPECIES_MR_MIME",   "SPECIES_ABRA",       14, "Route 2 house"),
    ("SPECIES_JYNX",      "SPECIES_POLIWHIRL",  14, "Cerulean City house"),
    (("SPECIES_NIDORAN_F", "SPECIES_NIDORAN_M", 20, "Route 11 gate") if _FR
     else ("SPECIES_NIDORAN_M", "SPECIES_NIDORAN_F", 20, "Route 11 gate")),
    ("SPECIES_FARFETCHD", "SPECIES_SPEAROW",    19, "Route 18 gate"),
    (("SPECIES_NIDORINA", "SPECIES_NIDORINO",   23, "Route 5 gate") if _FR
     else ("SPECIES_NIDORINO", "SPECIES_NIDORINA", 23, "Route 5 gate")),
    ("SPECIES_LICKITUNG", "SPECIES_GOLDUCK" if _FR else "SPECIES_SLOWBRO",
                          23, "Route 18 gate"),
    ("SPECIES_ELECTRODE", "SPECIES_RAICHU",     28, "Cinnabar Island house"),
    ("SPECIES_TANGELA",   "SPECIES_VENONAT",    28, "Cinnabar Island house"),
    ("SPECIES_SEEL",      "SPECIES_PONYTA",     28, "Cinnabar Island house"),
]

STONE_STAGE = {
    "ITEM_MOON_STONE":    5,   # Mt. Moon item ball
    "ITEM_FIRE_STONE":   15,   # Celadon Dept. Store 4F
    "ITEM_THUNDER_STONE":15,
    "ITEM_WATER_STONE":  15,
    "ITEM_LEAF_STONE":   15,
    "ITEM_SUN_STONE":    33,
}

# Trade evolutions that also need a held item. The item is what actually gates
# them, and in LeafGreen every one of the four is an item ball in the POST-GAME
# Sevii Islands -- nothing you can catch in Kanto holds any of them. Scanned
# from the ROM rather than hand-written, so it cannot drift.
@_functools.lru_cache(maxsize=1)
def evo_item_stage():
    """evolution-item -> earliest stage you can hold one."""
    import re as _re
    path = os.path.join(E.REPO, "data/scripts/item_ball_scripts.inc")
    if not os.path.exists(path): return {}
    flat = {k.replace("_", ""): v for k, v in MAP_STAGE.items()}
    out, label = {}, None
    for line in open(path, encoding="utf-8", errors="replace"):
        m = _re.match(r"^(\w+?)_EventScript_Item\w+::", line)
        if m: label = m.group(1); continue
        f = _re.search(r"finditem\s+(ITEM_[A-Z0-9_]+)", line)
        if f and label:
            item = f.group(1)
            st = flat.get(label.upper().replace("_", ""))
            if st is None: st = map_stage("MAP_" + _re.sub(r"(?<!^)(?=[A-Z])", "_", label).upper())
            if st is not None and (item not in out or st < out[item]):
                out[item] = st
    return out

# ------------------------------------------------------------------ availability
def wild_availability():
    """species -> earliest stage obtainable in the wild in LeafGreen, with source."""
    best = {}
    for enc in E.WILD["encounters"]:
        if enc["version"] == E.EXCLUDE_VERSION:
            continue
        ms = map_stage(enc["map"])
        pretty = _pretty_map(enc["map"])
        for method, tbl in enc["tables"].items():
            if method == "fishing_mons":
                groups = E.WILD["fishingGroups"]
                for rod, idxs in groups.items():
                    gate = max(ms, ROD_STAGE.get(rod, 0))
                    for slot in tbl["slots"]:
                        if slot["slot"] not in idxs: continue
                        _record(best, slot["species"], gate, f"{rod.replace('_',' ')} at {pretty}",
                                "wild", slot["minLevel"], slot["maxLevel"])
                continue
            gate = max(ms, METHOD_GATE.get(method, 0))
            label = {"land_mons": "Grass/cave", "water_mons": "Surfing",
                     "rock_smash_mons": "Rock Smash"}.get(method, method)
            for slot in tbl["slots"]:
                _record(best, slot["species"], gate, f"{label} at {pretty}",
                        "wild", slot["minLevel"], slot["maxLevel"])
    return best

def _pretty_map(map_const):
    import re as _re
    s = map_const.replace("MAP_", "").replace("_", " ").title()
    s = _re.sub(r"([A-Za-z])(\d)", r"\1 \2", s)
    return s.replace("Ssanne", "S.S. Anne").replace("Mt ", "Mt. ")

def _record(best, species, stage, source, kind, minlv=None, maxlv=None):
    cur = best.get(species)
    if cur is None or stage < cur["stage"]:
        best[species] = {"stage": stage, "source": source, "kind": kind,
                         "minLevel": minlv, "maxLevel": maxlv}

def base_availability():
    avail = wild_availability()
    for sp, stage, kind, note in STATIC_SOURCES:
        _record(avail, sp, stage, note, kind)
    return avail

def trade_availability(held):
    """What the in-game trades add to `held` (an availability without them). A trade
    waits for the Pokemon it asks for: Cerulean's house can be entered at 14, but the
    first Poliwhirl is on the Super Rod, at 19."""
    out = {sp: dict(rec) for sp, rec in held.items() if rec["kind"] != "evolution"}
    for sp, want, stage, where in INGAME_TRADES:
        if want in held:
            _record(out, sp, max(stage, held[want]["stage"], TRADE_WAITS.get(sp, 0)),
                    f"In-game trade for {E.SPECIES[want]['name']} ({where})", "ingame_trade")
    return out

# National Dex number per species, parsed from the decomp's pokedex order.
# In FRLG a Kanto Pokémon whose evolution lands OUTSIDE the Kanto dex (#152+)
# cannot evolve until Prof. Oak upgrades the Pokédex to National after the
# Elite Four -- so Crobat, Blissey and the like are post-game.
# The upgrade is scripted in Oak's lab after the Hall of Fame (data/maps/
# PalletTown_ProfessorOaksLab/scripts.inc: special EnableNationalPokedex), and
# src/evolution_scene.c cancels any evolution past SPECIES_MEW until then -- so
# the first stage with it is the one AFTER the League (32), not the League itself:
# at 32 a Golbat still fights the Elite Four as a Golbat.
NATIONAL_DEX_STAGE = 33
import re as _re
def _national_dex():
    txt = open(f"{__import__('engine').REPO}/include/constants/pokedex.h").read()
    m = _re.search(r"enum\s*\{(.*?)\}", txt, _re.S)
    out, n = {}, 0
    for line in m.group(1).splitlines():
        t = line.split("//")[0].strip().rstrip(",")
        if t.startswith("NATIONAL_DEX_"):
            out["SPECIES_" + t[len("NATIONAL_DEX_"):]] = n
            n += 1
    return out
NAT_DEX = _national_dex()

# ------------------------------------------------------------------ evolution timing
# A Pokemon can be held back from evolving (cancel a level-up evolution with B;
# simply don't use the stone or trade) to learn a move its pre-evolution gets
# sooner -- Gastly learns Shadow Ball at L36, Haunter only at L45. evo_timing.py
# decides, per version, which holds are worth their weaker stats and writes
# data/evo_timing_<v>.json: {"<from>><to>": {"level": L, "move": MOVE_X, ...}}.
# The plan applies only once a stage opts in with use_evo_timing(): the route and
# the grind simulator run before it exists and must not read a stale one.
EVO_DELAYS = {}

def evo_timing_path():
    import os as _os
    here = _os.path.dirname(_os.path.abspath(__file__))
    return _os.path.join(here, "data", f"evo_timing_{__import__('engine').VERSION}.json")

def use_evo_timing(plan=None):
    """Adopt the evolution-timing plan (the file evo_timing.py wrote, or `plan`)."""
    import json as _json, os as _os
    EVO_DELAYS.clear()
    if plan is None:
        path = evo_timing_path()
        plan = _json.load(open(path)) if _os.path.exists(path) else {}
        # the plan is made on the route, so whoever adopts the one takes the other's word
        # for which forms it raises instead of catching
        route = _os.path.join(_os.path.dirname(path), "route.json")
        if _os.path.exists(route): use_route_sources(_json.load(open(route)))
    EVO_DELAYS.update(plan)
    return dict(EVO_DELAYS)

# The evolved forms the route leaves in the grass because the form before them is quicker to
# raise (dex_source.py): it catches the Dratini and not the 1% Dragonair beside it. For a run
# they come from evolving, so full_availability gives them no wild source.
RAISED = set()
# received species -> the section of an in-game trade that waits for a form the route catches
# instead of raising (LeafGreen's Lickitung wants a Slowbro)
TRADE_WAITS = {}

def use_route_sources(route):
    """Adopt the route's choice of what to raise: every form with a wild source that no catch
    stop lists, where one lists the form it evolves from by level. Opt-in like the timing
    plan: the route itself is made without it."""
    RAISED.clear(); TRADE_WAITS.clear()
    names = {E.SPECIES[sp]["name"]: sp for sp in E.SPECIES}
    got = {names.get(str(n).split(" (")[0]) for st in route["stages"] for s in st["steps"]
           if s.get("kind") == "catch" for n in s.get("species") or []}
    base = base_availability()
    for frm, evos in E.EVOS.items():
        for ev in evos:
            to = ev["to"]
            if (ev["method"] == "LEVEL" and frm in got and to not in got
                    and (base.get(to) or {}).get("kind") == "wild"
                    and base[to]["stage"] <= ROUTE_MAX_STAGE):
                RAISED.add(to)
    grown = {ev["to"] for evos in E.EVOS.values() for ev in evos if ev["method"] == "LEVEL"}
    for sp, want, _stage, _where in INGAME_TRADES:
        if want in got and want in grown:
            TRADE_WAITS[sp] = next((st["stage"] for st in route["stages"] for s in st["steps"]
                                    if s["what"].startswith(f"Trade for {E.SPECIES[sp]['name']} (give")), 0)
    return set(RAISED)

def evo_delay(frm, to):
    """The level `frm` is held to before evolving into `to`, or None."""
    d = EVO_DELAYS.get(f"{frm}>{to}")
    return d["level"] if d else None

def evolve_level(frm, to, param):
    """The level a LEVEL evolution actually happens at under the timing plan."""
    d = evo_delay(frm, to)
    return max(param, d) if d and isinstance(param, int) else param

def level_evolved(species, level, avail):
    """True when `species` would already have levelled into its next form by
    `level` (a LEVEL evolution, at the level the timing plan lets it happen,
    into a form this version has): a form held at that level is not this one."""
    return any(e.get("method") == "LEVEL" and isinstance(e.get("param"), int)
               and evolve_level(species, e["to"], e["param"]) <= level and e["to"] in avail
               for e in E.EVOS.get(species, []))

def full_availability():
    """Propagate evolutions forward. Returns species -> record with the earliest
    stage the player could actually have that species in hand (under the
    evolution-timing plan, when one is in use)."""
    base = {sp: rec for sp, rec in base_availability().items() if sp not in RAISED}
    avail = _evolve_forward(trade_availability(_evolve_forward(base)))
    for rec in avail.values():
        rec.setdefault("requiresTrade", False)
    return avail

def _evolve_forward(avail):
    """Add to `avail` every form its species evolve into, at the earliest stage."""
    changed = True
    while changed:
        changed = False
        for src, evos in E.EVOS.items():
            if src not in avail: continue
            src_rec = avail[src]
            for ev in evos:
                tgt = ev["to"]
                method, param = ev["method"], ev["param"]
                stage = None
                note = None
                requires_trade = src_rec.get("requiresTrade", False)
                if method in ("LEVEL", "LEVEL_ATK_LT_DEF", "LEVEL_ATK_GT_DEF",
                              "LEVEL_ATK_EQ_DEF", "LEVEL_SILCOON", "LEVEL_CASCOON",
                              "LEVEL_NINJASK", "LEVEL_SHEDINJA"):
                    need = evolve_level(src, tgt, param) if isinstance(param, int) else 0
                    stage = _stage_reaching_level(max(need, src_rec["stage"] and 0), need,
                                                  src_rec["stage"])
                    note = f"Evolve {E.SPECIES[src]['name']} at L{need}"
                elif method == "ITEM":
                    st = STONE_STAGE.get(param)
                    if st is None: continue
                    stage = max(src_rec["stage"], st)
                    note = f"Evolve {E.SPECIES[src]['name']} with {E.ITEMS.get(param,{}).get('name',param)}"
                elif method == "FRIENDSHIP":
                    stage = min(MAX_STAGE, src_rec["stage"] + 2)
                    note = f"Evolve {E.SPECIES[src]['name']} by friendship"
                elif method == "TRADE":
                    stage = src_rec["stage"]
                    note = f"Evolve {E.SPECIES[src]['name']} by trading"
                    requires_trade = True
                elif method == "TRADE_ITEM":
                    # The HELD ITEM is the real gate, not the trade. Porygon is a
                    # Game Corner prize from section 15, but the Up-Grade that
                    # turns it into Porygon2 sits in the Five Island Rocket
                    # Warehouse -- post-game. Treating this like a plain trade
                    # put Porygon2 in parties twenty sections early.
                    st = evo_item_stage().get(param)
                    if st is None: continue      # item not obtainable in LeafGreen
                    stage = max(src_rec["stage"], st)
                    item = E.ITEMS.get(param, {}).get("name", param)
                    note = (f"Evolve {E.SPECIES[src]['name']} by trading "
                            f"while holding the {item}")
                    requires_trade = True
                else:
                    continue
                if stage is None: continue
                # a held-back evolution waits until the pre-evolution has learned
                # the move it is held for (a stone/trade one needs the level too)
                hold = EVO_DELAYS.get(f"{src}>{tgt}")
                if hold and method != "LEVEL" and not method.startswith("LEVEL_"):
                    st2 = _stage_reaching_level(None, hold["level"], src_rec["stage"])
                    if st2 is None: continue
                    stage = max(stage, st2)
                if hold:
                    mv = E.MOVES.get(hold["move"], {}).get("name", hold["move"])
                    note = (f"Evolve {E.SPECIES[src]['name']} at L{hold['level']}, held back "
                            f"until it learns {mv}" if method == "LEVEL"
                            else f"{note} once it knows {mv} (L{hold['level']})")
                # cross-generation evolutions wait for the National Dex
                if NAT_DEX.get(tgt, 0) > 151:
                    stage = max(stage, NATIONAL_DEX_STAGE)
                    note = (note or f"Evolve {E.SPECIES[src]['name']}") + \
                           " — needs the National Dex (post-Elite Four)"
                cur = avail.get(tgt)
                # a held evolution is the line's source by plan, even where the
                # evolved form could be caught sooner: a wild Haunter never has
                # the Shadow Ball the held Gastly brings (evo_timing.py weighed it)
                forced = hold and cur is not None and cur.get("holdTo") is None
                if cur is None or stage < cur["stage"] or forced:
                    avail[tgt] = {"stage": stage, "source": note, "kind": "evolution",
                                  "from": src, "requiresTrade": requires_trade,
                                  "evoMethod": method, "evoParam": param}
                    if hold:
                        avail[tgt]["holdTo"] = hold["level"]
                        avail[tgt]["holdMove"] = hold["move"]
                    changed = True
    return avail

def _stage_reaching_level(_unused, need_level, from_stage):
    """Earliest stage at which a Pokemon obtained at `from_stage` could plausibly
    have reached `need_level`, using the stage level curve (no grinding)."""
    for s in STAGES:
        if s["id"] < from_stage: continue
        if s["level"] >= need_level:
            return s["id"]
    return None

# ------------------------------------------------------------------ trainer -> stage
LOCATION_STAGE = {
    "PalletTown_ProfessorOaksLab": 0, "Route22": 2, "ViridianForest": 3,
    "PewterCity_Gym": 4, "Route3": 5, "MtMoon_1F": 5, "MtMoon_B2F": 5,
    "Route4": 6, "CeruleanCity": 6, "Route24": 7, "Route25": 7,
    "CeruleanCity_Gym": 8, "Route6": 9,
    "SSAnne_1F_Room2": 10, "SSAnne_1F_Room5": 10, "SSAnne_1F_Room7": 10,
    "SSAnne_2F_Corridor": 10, "SSAnne_2F_Room2": 10, "SSAnne_2F_Room4": 10,
    "SSAnne_B1F_Room1": 10, "SSAnne_B1F_Room2": 10, "SSAnne_B1F_Room3": 10,
    "SSAnne_B1F_Room4": 10, "SSAnne_Deck": 10,
    "VermilionCity_Gym": 11, "Route11": 12,
    "Route9": 13, "Route10": 13, "RockTunnel_1F": 13, "RockTunnel_B1F": 13,
    "Route8": 14, "CeladonCity_GameCorner": 15,
    "CeladonCity_Gym": 16,
    "RocketHideout_B1F": 17, "RocketHideout_B2F": 17, "RocketHideout_B3F": 17,
    "RocketHideout_B4F": 17,
    "PokemonTower_2F": 18, "PokemonTower_3F": 18, "PokemonTower_4F": 18,
    "PokemonTower_5F": 18, "PokemonTower_6F": 18, "PokemonTower_7F": 18,
    "Route12": 19, "Route13": 19, "Route14": 19, "Route15": 19,
    "Route16": 20, "Route17": 20, "Route18": 20,
    "FuchsiaCity_Gym": 22,
    "SaffronCity_Dojo": 23,
    "SilphCo_2F": 23, "SilphCo_3F": 23, "SilphCo_4F": 23, "SilphCo_5F": 23,
    "SilphCo_6F": 23, "SilphCo_7F": 23, "SilphCo_8F": 23, "SilphCo_9F": 23,
    "SilphCo_10F": 23, "SilphCo_11F": 23,
    "SaffronCity_Gym": 24,
    # A Rocket stands in the Copycat's doorway until Giovanni is beaten in Silph Co.
    # (data/maps/SaffronCity/map.json, FLAG_HIDE_SAFFRON_ROCKETS; SilphCo_11F scripts.inc
    # sets it), so the house opens after that stage, not when the city does.
    "SaffronCity_CopycatsHouse_1F": 24, "SaffronCity_CopycatsHouse_2F": 24,
    "Route19": 25, "Route20": 25, "Route21_North": 25, "Route21_South": 25,
    "PokemonMansion_1F": 26, "PokemonMansion_2F": 26, "PokemonMansion_3F": 26,
    "PokemonMansion_B1F": 26,
    "CinnabarIsland_Gym": 27,
    "OneIsland_KindleRoad": 28, "OneIsland_TreasureBeach": 28,
    "MtEmber_Exterior": 28, "ThreeIsland": 28, "ThreeIsland_BondBridge": 28,
    "ViridianCity_Gym": 29,
    "VictoryRoad_1F": 31, "VictoryRoad_2F": 31, "VictoryRoad_3F": 31,
    "PokemonLeague_LoreleisRoom": 32, "PokemonLeague_BrunosRoom": 32,
    "PokemonLeague_AgathasRoom": 32, "PokemonLeague_LancesRoom": 32,
    "PokemonLeague_ChampionsRoom": 32,
}

def location_stage(loc):
    if loc in LOCATION_STAGE: return LOCATION_STAGE[loc]
    for pref in ("FourIsland", "FiveIsland", "SixIsland", "SevenIsland"):
        if loc.startswith(pref): return 33
    if loc.startswith(("OneIsland", "TwoIsland", "ThreeIsland", "MtEmber")): return 28
    return None

# trainers whose location can't be inferred from a map (RS leftovers etc.)
SKIP_CLASSES = {"Rs Aroma Lady", "Rs Ruin Maniac", "Rs Cooltrainer M", "Rs Cooltrainer F"}

# Rival battles are keyed by story beat, not by map: two of them share Route 22
# (the optional early one and the pre-Victory-Road one), so the map alone is
# ambiguous and these take precedence over the location lookup.
RIVAL_ORDER = {
    "RIVAL_OAKS_LAB": 0, "RIVAL_ROUTE22_EARLY": 2, "RIVAL_CERULEAN": 6,
    "RIVAL_SS_ANNE": 10, "RIVAL_POKEMON_TOWER": 18, "RIVAL_SILPH": 23,
    "RIVAL_ROUTE22_LATE": 30, "CHAMPION": 32,
}

# Story gates the map alone can't express. The burgled house in Cerulean is
# blocked by a policeman until FLAG_GOT_SS_TICKET is set (CeruleanCity's
# OnTransition parks him on the door at (30,12) until Bill hands over the
# ticket on Route 25), so the backyard Grunt cannot be fought on the first
# visit -- only on the way back to the gym.
TRAINER_STAGE_OVERRIDE = {"TRAINER_TEAM_ROCKET_GRUNT_5": 8}

def trainer_stage(const, t):
    if const in TRAINER_STAGE_OVERRIDE: return TRAINER_STAGE_OVERRIDE[const]
    for key, st in RIVAL_ORDER.items():
        if key in const: return st
    locs = t.get("locations") or []
    for l in locs:
        s = location_stage(l)
        if s is not None: return s
    return None

if __name__ == "__main__":
    av = full_availability()
    print(f"species obtainable somewhere: {len(av)}")
    by_stage = defaultdict(list)
    for sp, rec in av.items():
        by_stage[rec["stage"]].append(sp)
    running = 0
    for s in STAGES:
        running += len(by_stage.get(s["id"], []))
        newly = sorted(E.SPECIES[x]["name"] for x in by_stage.get(s["id"], []))
        print(f"  [{s['id']:2}] L{s['level']:<3} {s['name']:<40} +{len(newly):<3} total {running}")
        if newly and s["id"] <= 12:
            print(f"        {', '.join(newly)}")
    missing = [t for t, v in E.TRAINERS.items() if v["party"] and trainer_stage(t, v) is None
               and v["class"] not in SKIP_CLASSES]
    print(f"\ntrainers without a stage: {len(missing)}")
    for m in missing[:25]: print("   ", m, E.TRAINERS[m]["class"], E.TRAINERS[m]["locations"])
