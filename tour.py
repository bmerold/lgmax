#!/usr/bin/env python3
"""One path through the whole game: every item ball, every hidden item, every
trainer, in the order that costs the fewest steps.

The game is a gated travelling-salesman problem. The stages of the
progression model gate it: a node (something to pick up or fight) becomes
collectable once its map is open AND the world graph can physically reach it
-- an item behind a cut tree on a stage-2 route is not reachable until Cut is
live, and the scheduler simply holds it until the first stage where a path
exists. Within each stage the tour starts wherever the previous stage ended,
visits everything newly collectable, and is pinned to end at the stage's
final story battle (the gym leader, the boss), so the route always advances
the game.

Distances are exact: Dijkstra over world.py's tile graph, ledge hops and
spin-tile slides included. The ordering is nearest-neighbour polished by
2-opt and Or-opt -- near-optimal in practice and deterministic.

Output: data/route.json -- per stage, the ordered actions with their real
tile paths (corner points only), plus step totals.
"""
import json, os, re, collections
import world as WD
import route_order as R
import progression as P
import sections as S
import build_graph as G
import engine as E
import walking as WK
import aides
import dex_source as DS

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
REPO = R.REPO

ITEM_GFX = "OBJ_EVENT_GFX_ITEM_BALL"
FLY_COST = 30      # menu, animation, landing -- a nominal fare, not a walk
# Teleport returns you to the last Pokémon Center you healed at, so within a
# stage it drops you at that town's Center for a nominal cost -- the same
# Center-return shortcut Fly gives, but usable much earlier (a party Teleport
# user, i.e. the Abra line, is catchable at Route 24). It's carried like an HM:
# the party holds a Teleport user for the legs where it saves the walk back
# (sections.py adds an Abra-line carrier for a stage that uses it).
TELEPORT_COST = 25
TELEPORT_STAGE = 7   # Abra (the LeafGreen Teleport user) is catchable at Route 24

# The overworld's fixed Pokémon, found by their own sprites. Each is a catchable
# one-off, so the stop carries the species as a catch sub-task -- the app renders
# a per-species checkbox (the two Snorlax on Route 12 and Route 16 each get their
# own). Snorlax you wake with the Poké Flute, then catch; the birds and Mewtwo
# you catch outright.
STATIC_MON_GFX = {
    "OBJ_EVENT_GFX_SNORLAX": ("Wake & catch Snorlax (Poké Flute)", "Snorlax"),
    "OBJ_EVENT_GFX_ARTICUNO": ("Catch Articuno", "Articuno"),
    "OBJ_EVENT_GFX_ZAPDOS": ("Catch Zapdos", "Zapdos"),
    "OBJ_EVENT_GFX_MOLTRES": ("Catch Moltres", "Moltres"),
    "OBJ_EVENT_GFX_MEWTWO": ("Catch Mewtwo", "Mewtwo"),
}

# One-time events with no sprite of their own to find: gift Pokémon, key
# hand-outs, the choices. The 4th field, when present, is a substring of the
# giver's object-event `script` label (the same anchoring INGAME_TRADE_NPC uses):
# the stop pins on the NPC who hands the thing over -- so render_maps draws that
# NPC's own overworld sprite on their tile and the walk routes to them -- instead
# of falling back to the map's door. Choices spread across several prop balls
# (the starter, the Fighting Dojo) and pure map puzzles (Surge's trash cans) name
# no single giver and stay door-anchored. Stage is when the story hands them out.
EVENTS = [
    ("Choose your starter", "PalletTown_ProfessorOaksLab", 0),
    # the Mart clerk stands behind the counter -- no tile beside them to talk
    # from -- so this stays door-anchored (no NPC sprite), like every over-the-
    # counter clerk (the Bike Shop, the Game Corner prize desk)
    ("Oak's Parcel from the Mart clerk", "ViridianCity_Mart", 1),
    ("Deliver the Parcel — Pokédex from Oak", "PalletTown_ProfessorOaksLab", 1, "ProfOak"),
    ("Town Map from Daisy", "PalletTown_RivalsHouse", 1, "Daisy"),
    # the Poké Mart clerk standing on Route 1 gives one free Potion
    # (Route1_EventScript_MartClerk, FLAG_GOT_POTION_ON_ROUTE_1), on the walk north
    ("Free Potion from the Route 1 Mart clerk", "Route1", 1, "MartClerk"),
    ("Old Amber from the scientist", "PewterCity_Museum_1F", 4, "OldAmberScientist"),
    ("Helix or Dome Fossil (pick one)", "MtMoon_B2F", 5, "Fossil"),
    # the salesman shares the Route 4 Center the walk heals at BEFORE Mt.
    # Moon -- buy on the way in, not on some later loop back
    ("Buy the Magikarp (500)", "Route4_PokemonCenter_1F", 5, "MagikarpSalesman"),
    ("S.S. Ticket from Bill", "Route25_SeaCottage", 7, "Bill"),
    ("Bike Voucher from the Fan Club", "VermilionCity_PokemonFanClub", 9, "Chairman"),
    # the shop only hands the Bicycle over FOR the Vermilion voucher, so the
    # pickup waits for the next natural pass through Cerulean -- stage 13
    # leaves for Routes 9-10 from Cerulean's east side
    ("Bicycle from the Bike Shop", "CeruleanCity_BikeShop", 13),  # over-the-counter clerk: door-anchored
    ("Powder Jar from the Berry lady", "CeruleanCity_House5", 6, "BerryPowderMan"),
    ("Old Rod", "VermilionCity_House1", 9, "FishingGuru"),
    ("HM01 Cut from the Captain", "SSAnne_CaptainsOffice", 10, "Captain"),
    ("Trash-can switches (open Surge's door)", "VermilionCity_Gym", 11),
    ("Itemfinder from Oak's aide", "Route11_EastEntrance_2F", 12, "Aide"),
    ("HM05 Flash from Oak's aide (10 owned)", "Route2_EastBuilding", 12, "Aide"),
    ("Tea from the old lady (opens Saffron's gates)", "CeladonCity_Condominiums_1F", 15, "TeaWoman"),
    ("Everstone from Oak's aide (20 owned)", "Route10_PokemonCenter_1F", 13, "Aide"),
    ("Coin Case from the gambler", "CeladonCity_Restaurant", 15, "CoinCaseMan"),
    # the three prize clerks stand behind the counter (no tile beside them), so
    # this stays door-anchored like the other over-the-counter clerks
    ("Game Corner prize (one pick)", "CeladonCity_GameCorner_PrizeRoom", 15),
    # the Eevee is a gift Poké Ball on the roof (..._EventScript_EeveeBall), so it
    # shows the item-ball sprite, not an NPC
    ("Eevee on the Condominiums roof", "CeladonCity_Condominiums_RoofRoom", 15, "EeveeBall"),
    # the Ghost Marowak on Pokémon Tower 6F blocks the climb: a scripted
    # setwildbattle (SPECIES_MAROWAK, 30) you must defeat, and only the Silph
    # Scope (from Giovanni in the Rocket Hideout, stage 17) lets you fight it.
    # It's a coord_event with no TRAINER_ const, so neither the trainer nor the
    # wild harvest sees it -- pin it here, at stage 18 among the tower's own
    # Channelers (the same climb), as a one-off "scripted" fight. sections.py
    # injects the matching battle into the stage-18 damage cards.
    ("Ghost Marowak (Lv. 30) — needs the Silph Scope", "PokemonTower_6F", 18, "MarowakGhost", "scripted"),
    # You meet Mr. Fuji at the TOP of Pokémon Tower (7F, behind the Rocket
    # grunts): talking to him (PokemonTower_7F_EventScript_MrFuji) runs
    # `warp MAP_LAVENDER_TOWN_VOLUNTEER_POKEMON_HOUSE, 4, 7` -- he teleports you
    # to his house, where he hands over the Poké Flute. So the stop is the tower
    # top (stage 18, the climb's climax), and the walk resumes from his house.
    ("Poké Flute from Mr. Fuji", "PokemonTower_7F", 18, "MrFuji", "event",
     ("LavenderTown_VolunteerPokemonHouse", 4, 7)),
    ("Super Rod", "Route12_FishingHouse", 19, "FishingGuruBrother"),
    ("TM27 Return from the gate girl", "Route12_NorthEntrance_2F", 19, "Lass"),
    ("Exp. Share from Oak's aide (50 owned)", "Route15_WestEntrance_2F", 19, "Aide"),
    ("HM02 Fly from the trapped girl", "Route16_House", 20, "Woman"),
    ("Amulet Coin from Oak's aide (40 owned)", "Route16_NorthEntrance_2F", 20, "Aide"),
    ("Good Rod", "FuchsiaCity_House2", 21, "FishingGurusBrother"),
    ("HM03 Surf in the Secret House", "SafariZone_SecretHouse", 21, "Attendant"),
    ("HM04 Strength for the Gold Teeth", "FuchsiaCity_WardensHouse", 21, "Warden"),
    ("Lapras from the Silph employee", "SilphCo_7F", 23, "LaprasGuy"),
    ("Master Ball from the President", "SilphCo_11F", 23, "President"),
    ("TM29 Psychic from Mr. Psychic", "SaffronCity_MrPsychicsHouse", 23, "MrPsychic"),
    ("Hitmonlee or Hitmonchan (pick one)", "SaffronCity_Dojo", 23),
    # Seafoam Islands is impassable until its currents are stilled: a four-floor
    # Strength cascade whose B2F pair plugs B3F's two current slots (SeafoamIslands_B3F
    # stills its current at NUM_BOULDERS_PRESENT == 2 -> FLAG_STOPPED_SEAFOAM_B3F_CURRENT,
    # scripts.inc); until then the current rides you back and Articuno (B4F) is out of
    # reach. world.ALT_LAYOUT routes the stilled layout, so the walk is drawable -- these
    # stops carry the instruction. The puzzle is done one floor at a time on the way
    # down, so it rides along as a per-floor stop slotted among that floor's items, not
    # one lumped block; each floor's pushes drop its boulders to the floor below and
    # reveal the next pair. Strength (HM04, stage 21) is in hand well before this.
    ("Push 1F's boulders into the holes (Strength)", "SeafoamIslands_1F", 25),
    ("Push B1F's boulders into the holes (Strength)", "SeafoamIslands_B1F", 25),
    ("Push B2F's boulders into the holes — stills the current (Strength)",
     "SeafoamIslands_B2F", 25),
    # Victory Road's barriers open only when a Strength boulder is pushed onto each floor
    # switch (MB_STRENGTH_BUTTON -> HandleBoulderActivateVictoryRoadSwitch; a player step
    # never fires it -- the coord event's trigger value, 99, is one nothing sets). Its
    # stops are NOT listed here: one per floor SWITCH is generated in harvest() (see
    # _VICTORY_SWITCH_NODES), anchored on the switch tile itself so the climb stops at
    # each boulder push instead of walking past it -- a warp anchor would just drop the
    # player at the floor entrance. No NPC giver, so (like the Seafoam boulder stops) they
    # stay out of verify's interacted-NPC sprite check; the pushes draw from boulderPaths.
    ("Revive your fossils", "CinnabarIsland_PokemonLab_ExperimentRoom", 26, "FossilScientist"),
    ("Help Celio at the Network Center", "OneIsland_PokemonCenter_1F", 28, "Celio"),
    ("HM06 Rock Smash in the Ember Spa", "OneIsland_KindleRoad_EmberSpa", 28, "RockSmashMan"),
    # Mt Ember's climb and its Fire Stone are walled off by Strength boulders (solved
    # from the map in boulders.py); the note below spells out which to shove where.
    ("Shove Mt Ember's Strength boulders aside (Strength)", "MtEmber_Exterior", 28),
    ("Rescue Lostelle in the Berry Forest", "ThreeIsland_BerryForest", 28, "Lostelle"),
    # once Paxton's gang is gone (VAR_MAP_SCENE_THREE_ISLAND 4) the defender at the
    # harbour gives one Full Restore (ThreeIsland_EventScript_GiveFullRestore); he is
    # hidden after Lostelle is home (ThreeIsland_EventScript_HideAntiBikers)
    ("Full Restore from the Three Island defender", "ThreeIsland", 28, "AntiBiker1"),
    # the Dunsparce Tunnel is only dug out once the National Dex is enabled (post-game)
    ("The prospector's Nugget", "ThreeIsland_DunsparceTunnel", 33, "Prospector"),
    ("Togepi egg from the caretaker", "FiveIsland_WaterLabyrinth", 33, "EggGentleman"),
    ("TM42 Facade for a Lemonade", "FiveIsland_MemorialPillar", 33, "MemorialMan"),
    ("Take the Ruby", "MtEmber_RubyPath_B3F", 33),
    ("The Sapphire from Gideon", "FiveIsland_RocketWarehouse", 33, "Gideon"),
    ("Ruby and Sapphire to Celio — trading unlocked", "OneIsland_PokemonCenter_1F", 33, "Celio"),
    # The Lift Key operates the Rocket Hideout elevator. It's a giveitem ball
    # (skipped by the finditem harvest), and it's the gate: B4F's right wing --
    # Giovanni, the Silph Scope -- has no stairs, so it's reachable only by the
    # elevator, which needs this key. The key sits in the stair-reachable left
    # wing, so the route must grab it before riding to Giovanni.
    ("Lift Key from the ball", "RocketHideout_B4F", 17, "LiftKey"),
]

# In-game trades (src/data/ingame_trades.h), each at the building it lives in.
# (received, given, stage, map, what is worth knowing about the trade, or ""). The stage
# is the first at which the building is open AND you can hold the requested Pokémon.
# The last field says nothing of where the Pokémon to hand over comes from: spares.py
# walks each run and names the real catch, the evolution and the PC visit, so a place
# or a pre-evolution written here would only contradict it (`trade_note`).
# each trade's NPC (a substring of the trader's object script label), so the stop
# pins on the trader, not the door. Keyed by the species you RECEIVE, because the
# Cinnabar Pokémon Lab holds three traders across two rooms (Clifton and Norma
# share the Lounge) and a map key alone can't tell them apart.
INGAME_TRADE_NPC = {
    "Mr. Mime": "Reyley", "Jynx": "Dontae", "Farfetch'd": "Elyssa",
    "Nidorino": "Turner", "Lickitung": "Haden", "Nidoran♂": "Saige",
    "Electrode": "Clifton", "Tangela": "Norma", "Seel": "Garett",
    # FireRed hands back the other half of the Nidoran pair from the same NPCs.
    "Nidoran♀": "Saige", "Nidorina": "Turner",
}
_FR = E.VERSION == "fr"
INGAME_TRADE_STOPS = [
    # no wild table, gift or other trade has Mr. Mime, Farfetch'd or Lickitung
    # (src/data/wild_encounters.json, data/maps/*/scripts.inc)
    ("Mr. Mime", "Abra",       13, "Route2_House",
     f"the only Mr. Mime in {'FireRed' if _FR else 'LeafGreen'}"),
    ("Farfetch'd", "Spearow",  10, "VermilionCity_House2", "the only one in the game"),
    # These three reverse/differ by version (ingame_trades.h INGAME_TRADE_NIDORAN /
    # _NIDORINOA / _LICKITUNG `#ifdef` blocks): FireRed gives the male Nidoran line
    # and asks for a Golduck, LeafGreen gives the female line and asks for a Slowbro.
    (("Nidoran♀", "Nidoran♂", 9, "UndergroundPath_NorthEntrance", "") if _FR else
     ("Nidoran♂", "Nidoran♀", 9, "UndergroundPath_NorthEntrance", "")),
    (("Nidorina", "Nidorino",   12, "Route11_EastEntrance_2F", "") if _FR else
     ("Nidorino", "Nidorina",   12, "Route11_EastEntrance_2F", "")),
    ("Jynx", "Poliwhirl",      19, "CeruleanCity_House3", ""),
    (("Lickitung", "Golduck",   21, "Route18_EastEntrance_2F", "the only Lickitung in the game") if _FR else
     ("Lickitung", "Slowbro",   21, "Route18_EastEntrance_2F", "the only Lickitung in the game")),
    ("Electrode", "Raichu",    26, "CinnabarIsland_PokemonLab_Lounge", ""),
    # Clifton and Norma share the Lounge (CinnabarIsland_PokemonLab_Lounge/scripts.inc)
    ("Tangela", "Venonat",     26, "CinnabarIsland_PokemonLab_Lounge",
     "the second trader in this lounge"),
    ("Seel", "Ponyta",         28, "CinnabarIsland_PokemonLab_ExperimentRoom", ""),
]
def trade_note(got, give, fact):
    """The trade stop's note. It always asks for a spare: a traded Pokémon leaves with
    its held item (TradeMons, src/trade_scene.c), so handing over the team's could lose
    the Amulet Coin too. Which spare, and where it was caught, is the run's to say
    (spares.py), not this note's."""
    return (f"Trade a spare {give} for {got}{' — ' + fact if fact else ''}. "
            "Hand over the spare, never one of your team: it leaves with whatever it holds.")

# A trade can't happen before you could actually have a spare of the give species.
# progression.full_availability already gives each species the earliest stage it
# could be IN HAND: for an evolution (Slowbro from a L37 Slowpoke) that stage comes
# from _stage_reaching_level, which walks the natural level curve to the evolution
# level -- so the leveling time is already counted. Don't add a buffer stage on top,
# or you double-count it: that pushed the Lickitung trade from stage 21 (where the
# route is standing at Route 18) to 22 (deep in the Safari Zone), forcing a ~370-step
# backtrack out of the Safari just to reach Route 18. The "evolve a Slowpoke first"
# prompt is surfaced by the section's Dex-evolution call-out, not by delaying the
# trade a geographic stage.
_AVAIL_BY_NAME = {E.SPECIES[c]["name"]: rec
                  for c, rec in P.full_availability().items() if c in E.SPECIES}
def _trade_stage(give, location_stage):
    rec = _AVAIL_BY_NAME.get(give)
    if not rec:
        return location_stage
    return max(location_stage, rec["stage"])

for _got, _give, _st, _map, _fact in INGAME_TRADE_STOPS:
    # The give-away species rides along as the stop's catch sub-task: you must
    # obtain a spare to hand over (you keep your own team). It becomes a per-
    # species checkbox on the trade stop, alongside the trade action itself.
    _st = _trade_stage(_give, _st)
    EVENTS.append((f"Trade for {_got} (give {_give})", _map, _st,
                   INGAME_TRADE_NPC.get(_got), "event", None, [_give]))

# Story precedence inside a stage: the fetch has to happen before the stop
# that spends it, even when the TSP would rather swing by the other way.
EVENT_BEFORE = [
    # Paxton's gang stops you leaving Three Island (its coord_events on
    # VAR_MAP_SCENE_THREE_ISLAND) until he's beaten, and the defender who thanks you
    # with a Full Restore goes home with Lostelle -- STRAIGHT_AFTER puts him right
    # behind Paxton, so he is passed on the way
    ("Cue Ball Paxton", "Full Restore from the Three Island defender"),
    ("Cue Ball Paxton", "Rescue Lostelle in the Berry Forest"),
    ("Bike Voucher from the Fan Club", "Bicycle from the Bike Shop"),
    ("Trash-can switches (open Surge's door)", "Leader Lt. Surge"),
    ("Super Nerd Miguel", "Helix or Dome Fossil (pick one)"),
    # The Fighting Dojo's master (Black Belt Koichi, LOCALID_KARATE_MASTER) blocks
    # the Hitmonlee/Hitmonchan balls at the back of the dojo and only steps aside
    # once beaten (SaffronCity_Dojo scripts.inc), so the gift comes after his fight.
    ("Black Belt Koichi", "Hitmonlee or Hitmonchan (pick one)"),
    ("Oak's Parcel from the Mart clerk", "Deliver the Parcel — Pokédex from Oak"),
    ("Deliver the Parcel — Pokédex from Oak", "Town Map from Daisy"),
    ("Poké Flute from Mr. Fuji", "Wake & catch Snorlax (Poké Flute)"),
    # The Leftovers hidden item sits on the EXACT tile the Snorlax blocks (Route 12
    # (14,70) and Route 16 (31,13) in the decomp, both underfoot). You can only
    # stand there to dig it up once the Snorlax is woken and beaten, so it must be
    # collected after that fight, never before.
    ("Wake & catch Snorlax (Poké Flute)", "Leftovers"),
    ("Take the Ruby", "Ruby and Sapphire to Celio — trading unlocked"),
    ("The Sapphire from Gideon", "Ruby and Sapphire to Celio — trading unlocked"),
    # The Warden hands over HM04 Strength only once you return his Gold Teeth
    # (found in the Safari Zone). No teeth, no Strength -- so the pickup comes first.
    ("Gold Teeth", "HM04 Strength for the Gold Teeth"),
    # A Strength boulder (FuchsiaCity_WardensHouse, pushable rock at 11,6) walls off
    # the Rare Candy at 11,5 -- its only neighbour -- so you can't grab it until the
    # Warden in that same room has handed you Strength. Stage 21's only Rare Candy is
    # this one, so the plain label is safe here.
    ("HM04 Strength for the Gold Teeth", "Rare Candy"),
]

# A stop the scene before it makes the very next thing to do: the defender stands two
# tiles from where Paxton's gang is beaten and thanks you there (ThreeIsland scripts.inc).
# EVENT_BEFORE alone lets the TSP leave it for a lap of the island later.
STRAIGHT_AFTER = {"Full Restore from the Three Island defender": "Cue Ball Paxton"}

# Oak's five for the Parcel are the first Poké Balls in the game
# (PalletTown_ProfessorOaksLab scripts.inc), and the Viridian clerk sells none until it is
# delivered (ViridianCity_Mart, SayHiToOak). So no catch in that stage comes before it, nor
# before the Town Map next door: the grass is on the way back north from both.
BEFORE_ANY_CATCH = ("Deliver the Parcel — Pokédex from Oak", "Town Map from Daisy")

def oak_exit():
    """The tiles of Pallet Town's north exit where Oak stops a player with no Pokémon
    and leads them to his lab (data/maps/PalletTown/map.json). He isn't in the lab before."""
    return [("PalletTown", c["x"], c["y"]) for c in R.maps()["PalletTown"]["coord_events"]
            if "OakTrigger" in (c.get("script") or "")]

# The Exp. Share's gate opens with Route 15 (stage 19), but the route has caught only
# 40 species there and its aide wants 50. Section 21, back in Fuchsia City beside his gate,
# brings it past that. The stop is still searched with the stage it opens in and dropped
# afterwards: leaving it out of the search reorders that stage's fights, and walks further.
HELD_BACK = {"Exp. Share from Oak's aide (50 owned)": 21}

# Stages with no boss battle can still have a story finish line: stage 1 is
# over when the Parcel is delivered and the Pokédex is in hand.
EVENT_ANCHORS = {"Deliver the Parcel — Pokédex from Oak",
                 # Fuji warps you off the tower the moment you reach him, so
                 # nothing on Pokémon Tower can be walked after this stop
                 "Poké Flute from Mr. Fuji"}

# ------------------------------------------------------------------ nodes
def _item_ball_scripts():
    """Script label -> item constant, from the one flat file that defines
    every real item ball. Prop balls (starters, Eevee...) aren't in it."""
    txt = open(f"{REPO}/data/scripts/item_ball_scripts.inc").read()
    out = {}
    for m in re.finditer(r"(\w+)::\s*\n\s*finditem (ITEM_\w+)", txt):
        out[m.group(1)] = m.group(2)
    return out

def renewable_items():
    """Flag -> rarity tier for the game's renewable hidden items (mushrooms,
    beach gems...). These START ABSENT: at any moment only one rolled tier
    per map exists, re-rolled every ~1500 steps you walk on that map
    (src/renewable_hidden_items.c). The guide must not promise them."""
    out, tier = {}, None
    for line in open(f"{REPO}/src/renewable_hidden_items.c"):
        m = re.search(r"\.(rare|uncommon|common)\s*=", line)
        if m: tier = m.group(1)
        f = re.search(r"HIDDEN_ID\((FLAG_HIDDEN_ITEM_\w+)\)", line)
        if f and tier: out[f.group(1)] = tier
    return out

def ambient_renewables():
    """map -> [[x, y, item, tier]] for the renewable hidden items. These are
    ABSENT by default: a new game sets every renewable flag, and only a map
    entry with 1500+ steps on the counter re-rolls ONE rarity tier into
    existence (60/30/10). They are shown as ambient spawn markers, never as
    route stops -- a single pass usually finds nothing."""
    renew = renewable_items()
    out = collections.defaultdict(list)
    for name, mj in R.maps().items():
        if WD._map_stage(name) is None: continue
        for b in mj.get("bg_events", []):
            if b.get("type") != "hidden_item": continue
            tier = renew.get(b.get("flag", ""))
            if tier:
                out[name].append([b.get("x", 0), b.get("y", 0),
                                  pretty_item(b.get("item", "?")), tier])
    return dict(out)

def pretty_item(const):
    return const.replace("ITEM_", "").replace("_", " ").title().replace("Tm", "TM").replace("Hm", "HM")

def _catch_tile(name, label):
    """The tile that stands for a catch on this map, met this way."""
    mode = "water" if label == "surfing" else "shore" if "rod" in label else "land"
    return WD.encounter_anchor(name, mode) or WD.encounter_anchor(name, "land")

_STAND = {}
def _can_stand(gate, name, label):
    """Can the player get to a catch's tile once `gate` opens? Kindle Road's water nearest
    the door is cut off from the shore, so its Tentacruel is not a stop."""
    if gate not in _STAND: _STAND[gate] = WD.bfs(WD.spawn(), gate)
    xy = _catch_tile(name, label)
    return bool(xy) and WD.reach_tile((name, *xy), gate) in _STAND[gate]

def harvest():
    """Every collectable with a tile: items, hidden items, trainers."""
    balls = _item_ball_scripts()
    renew = renewable_items()
    nodes = []
    for name, mj in R.maps().items():
        if WD._map_stage(name) is None: continue
        for o in mj.get("object_events", []):
            if o.get("graphics_id") != ITEM_GFX: continue
            item = balls.get(o.get("script"))
            if not item: continue          # prop ball, not an item
            nodes.append({"kind": "item", "what": pretty_item(item),
                          "map": name,
                          "x": o.get("x", 0), "y": o.get("y", 0)})
        for b in mj.get("bg_events", []):
            if b.get("type") != "hidden_item": continue
            if b.get("flag", "") in renew:
                continue     # renewable: absent by default, never a stop
            # The S.S. Anne departs for the year the moment you leave it (stage 10 --
            # data/maps/VermilionCity/scripts.inc, VermilionCity_Text_SSAnneHasDeparted-
            # ForYear). Its only exterior hidden item (the Lava Cookie at 58,28) sits
            # on a tile reachable only by Surf, off the hull in the water; boarding at
            # stage 10 reaches the whole interior but not that tile, and Surf doesn't
            # exist until stage 21+ -- long after the ship is gone. So it is genuinely
            # missable: no run can collect it. Drop it rather than route a phantom
            # return trip to a ship that has sailed.
            if name == "SSAnne_Exterior":
                continue
            nodes.append({"kind": "hidden",
                          "what": pretty_item(b.get("item", "?")),
                          "map": name, "x": b.get("x", 0), "y": b.get("y", 0),
                          "underfoot": bool(b.get("underfoot"))})

    # the overworld's fixed Pokémon, standing on their own tiles
    for name, mj in R.maps().items():
        if WD._map_stage(name) is None: continue
        for o in mj.get("object_events", []):
            got = STATIC_MON_GFX.get(o.get("graphics_id"))
            if got:
                label, species = got
                nodes.append({"kind": "event", "what": label, "map": name,
                              "x": o.get("x", 0), "y": o.get("y", 0),
                              "species": [species]})

    # gift/choice/hand-out events: anchored on the NPC who gives them when
    # one is named (the Old Amber scientist stands in the museum's cut-gated
    # east wing -- the front door would be both the wrong tile and wrongly
    # reachable before Cut), otherwise inside the door
    for ev in EVENTS:
        label, name, stage = ev[0], ev[1], ev[2]
        hint = ev[3] if len(ev) > 3 else None
        kind = ev[4] if len(ev) > 4 else "event"   # "scripted" for one-off fights
        warp_to = ev[5] if len(ev) > 5 else None   # a scripted warp off this tile
        if name not in R.maps(): continue
        xy = None
        if hint:
            for o in R.maps()[name].get("object_events", []):
                if hint in (o.get("script") or ""):
                    xy = (o.get("x", 0), o.get("y", 0)); break
            # some one-offs fire from a step-on trigger, not an NPC -- the Ghost
            # Marowak on Pokémon Tower 6F is a coord_event, not an object
            if xy is None:
                for c in R.maps()[name].get("coord_events", []):
                    if hint in (c.get("script") or ""):
                        xy = (c.get("x", 0), c.get("y", 0)); break
        if xy is None:
            g = WD.grid(name)
            xy = ((g.warps[0][0], g.warps[0][1]) if g.warps
                  else WD.encounter_anchor(name, "land") or (g.w // 2, g.h // 2))
        node = {"kind": kind, "what": label, "map": name,
                "x": xy[0], "y": xy[1], "stage": stage}
        if warp_to: node["warpTo"] = list(warp_to)
        # an event may carry a catch sub-task (the in-game-trade give-away species)
        if len(ev) > 6 and ev[6]: node["species"] = list(ev[6])
        nodes.append(node)

    # Victory Road: one stop per floor SWITCH, anchored on the switch tile itself
    # (MB_STRENGTH_BUTTON) so the climb stops at each Strength-boulder push instead of
    # walking past it. No hint/giver, so these stay out of verify's interacted-NPC sprite
    # check; each stop's push (plus the 3F cascade and 1F fork) draws from boulderPaths.
    for _vfl, _vx, _vy, _vlabel, _vstage in _VICTORY_SWITCH_NODES:
        nodes.append({"kind": "event", "what": _vlabel, "map": _vfl,
                      "x": _vx, "y": _vy, "stage": _vstage})

    # catch stops: a species is caught the first stage it exists. Among the
    # grounds that offer it then, the site is the one where the HUNT is
    # cheapest: expected steps ~ steps-per-encounter / slot share, plus a
    # penalty for ground the walk doesn't already cross (maps whose trainers
    # this stage fights are free). A 1% Clefairy on Mt. Moon 1F is ~100
    # encounters; the 6% slot on B2F is ~17 -- the stop goes to B2F.
    graph = json.load(open(f"{OUT}/encounters.json"))
    trainer_ground = {(e["stage"], e.get("locationRaw")) for e in graph
                      if e["kind"] not in ("wild", "rematch")}
    OFF_ROUTE_PENALTY = 250          # steps-worth of "not on the way"
    NON_LAND_SPE = 20                # surf/rod: nominal steps per encounter

    first_gate = {}
    cands = collections.defaultdict(dict)   # sp -> {(map,label): (share, spe)}
    offers = collections.defaultdict(dict)  # sp -> {(gate,map,label): (seconds, share, spe)}
    def offer(sp, gate, name, label, share, spe, rate=0):
        sec = DS.hunt_seconds(label, rate, share, 0 if (gate, name) in trainer_ground else OFF_ROUTE_PENALTY)
        if gate <= P.ROUTE_MAX_STAGE and sec < offers[sp].get((gate, name, label), (INF,))[0]:
            offers[sp][gate, name, label] = (sec, share, spe)
        cur = first_gate.get(sp)
        if cur is None or gate < cur:
            first_gate[sp] = gate; cands[sp] = {(name, label): (share, spe)}
        elif gate == cur:
            old = cands[sp].get((name, label))
            if old is None or share > old[0]:
                cands[sp][(name, label)] = (share, spe)
    # A map whose grass sits behind an in-map gate the map stage doesn't capture:
    # Three Island Port's only wild grass is the eastern patch reachable solely
    # through the Dunsparce Tunnel, which is dug out only once the National Dex is
    # enabled -- so its encounters (Dunsparce) are post-game, not the stage-28 Port.
    _ENCOUNTER_GATE = {"ThreeIsland_Port": 33}
    for enc in E.WILD["encounters"]:
        if enc["version"] == E.EXCLUDE_VERSION: continue
        name = WD._const_to_folder().get(enc["map"])
        if not name or WD._map_stage(name) is None: continue
        ms = max(WD._map_stage(name), _ENCOUNTER_GATE.get(name, 0))
        for method, tbl in (enc["tables"] or {}).items():
            if not tbl or not tbl.get("slots"): continue
            if method == "fishing_mons":
                for rod, idxs in E.WILD["fishingGroups"].items():
                    gate = max(ms, P.ROD_STAGE.get(rod, 0))
                    slots = [x for x in tbl["slots"] if x["slot"] in idxs]
                    tot = sum(x["rate"] for x in slots) or 1
                    # a species on several slots (Seaking, Gyarados) bites for all of them
                    agg = collections.defaultdict(float)
                    for slot in slots: agg[slot["species"]] += slot["rate"] / tot
                    for sp, share in agg.items():
                        offer(sp, gate, name, rod.replace("_", " "), share, NON_LAND_SPE)
            else:
                gate = max(ms, P.METHOD_GATE.get(method, 0))
                label = {"land_mons": "grass/cave", "water_mons": "surfing",
                         "rock_smash_mons": "Rock Smash"}.get(method, method)
                tot = sum(x["rate"] for x in tbl["slots"]) or 1
                spe = (WK.steps_per_encounter(tbl.get("encounterRate", 0))
                       if method == "land_mons" else None) or NON_LAND_SPE
                agg = collections.defaultdict(float)
                for slot in tbl["slots"]:
                    agg[slot["species"]] += slot["rate"] / tot
                for sp, share in agg.items():
                    offer(sp, gate, name, label, share, spe, tbl.get("encounterRate", 0))

    # a species the run already owns by other means needs no wild stop:
    # the Route 4 salesman's Magikarp precedes the Old Rod one by three stages
    av = P.full_availability()
    for sp in list(first_gate):
        rec = av.get(sp)
        raised = DS.raise_seconds(sp) if offers[sp] else None
        if rec and rec["stage"] < first_gate[sp]:
            # ... unless the other means is a grind longer than the hunt (dex_source.py)
            if raised and rec["kind"] == "evolution":
                # (never by Rock Smash: a map has a handful of rocks, back only once it is
                # loaded again, and no catch plan prices that)
                best = min((k for k in offers[sp] if k[2] != "Rock Smash" and _can_stand(*k)), default=None,
                           key=lambda k: (offers[sp][k][0], k))
                if best and offers[sp][best][0] < raised:
                    gate, name, label = best
                    first_gate[sp] = gate; cands[sp] = {(name, label): offers[sp][best][1:]}
                    # an in-game trade that asks for it waits with it. The Route 5 gate is
                    # out of the way of the Safari Zone's Nidorina, so not before the section
                    # that is next door (progression.INGAME_TRADES' own)
                    for got, want, near, _where in P.INGAME_TRADES:
                        if want != sp: continue
                        for n in nodes:
                            if str(n.get("what", "")).startswith(f"Trade for {E.SPECIES[got]['name']} (give"):
                                n["stage"] = max(node_stage(n), gate, near)
                    continue
            del first_gate[sp]; cands.pop(sp, None)
        # (against the hunt its stop would really be: a quicker one elsewhere is no help here)
        elif raised and min((sec for k, (sec, *_) in offers[sp].items() if k[0] == first_gate[sp]
                             and k[2] != "Rock Smash" and _can_stand(*k)), default=0) > raised:
            # the earlier form is quicker to raise than this one is to find
            pre = DS.pre_evolution(sp)[0]
            if pre in first_gate and first_gate[pre] <= first_gate[sp]:
                del first_gate[sp]; cands.pop(sp, None)

    # each species goes where its hunt is cheapest; then stops group by site
    grouped = collections.defaultdict(list)  # (gate,map,label) -> [(sp, share)]
    for sp, gate in first_gate.items():
        def cost(item):
            (name, label), (share, spe) = item
            hunt = spe / max(share, 1e-6)
            free = (gate, name) in trainer_ground
            return (hunt + (0 if free else OFF_ROUTE_PENALTY), name, label)
        (name, label), (share, _) = min(cands[sp].items(), key=cost)
        grouped[(gate, name, label)].append((sp, share))
    import math as _math
    picked_stops = []
    for (gate, name, label), pairs in grouped.items():
        pairs.sort(key=lambda x: x[1])
        rare_share = max(pairs[0][1], 1e-6)
        species = sorted(f"{E.SPECIES[sp]['name']} ({share*100:.0f}%)"
                         for sp, share in pairs)
        # Finding a specific slot is a geometric process: each fight is an
        # independent chance `rare_share`. The mean 1/p undersells the tail,
        # so we also carry the 80th-percentile count -- the number of fights
        # you need to have found it 4 runs in 5.
        mean = int(round(1 / rare_share))
        p80 = int(_math.ceil(_math.log(0.2) / _math.log(1 - rare_share))) \
              if rare_share < 1 else 1
        picked_stops.append((gate, name, label, species, mean, max(p80, mean)))
    for gate, name, label, species, hunt, huntHi in sorted(picked_stops):
        xy = _catch_tile(name, label)
        if xy is None:
            g = WD.grid(name)
            if not g.warps: continue
            xy = (g.warps[0][0], g.warps[0][1])
        names_only = ", ".join(x.split(" (")[0] for x in species)
        nodes.append({"kind": "catch", "map": name, "x": xy[0], "y": xy[1],
                      "stage": gate, "species": species, "method": label,
                      "hunt": hunt, "huntHi": huntHi,
                      "what": f"Catch {names_only} ({label})"})

    # trainers: the same set the sections fight, on the tiles they stand on
    tiles = R.trainer_tiles()
    seen = set()
    for e in graph:
        if e["kind"] in ("wild", "rematch"): continue
        if e.get("starterVariant") not in (None, "Bulbasaur"): continue
        const = e["trainerConst"]
        if const in seen: continue
        seen.add(const)
        t = SCRIPTED_TILE.get(const) or tiles.get(const)
        if t:
            mp, x, y = t
        else:
            # scripted battle with no overworld tile: anchor to its map's
            # door, or failing that any open ground (the Nugget Bridge
            # Rocket stands on a warpless outdoor route)
            mp = e.get("locationRaw") or ""
            if mp not in R.maps(): continue
            g = WD.grid(mp)
            if g.warps:
                x, y = g.warps[0][0], g.warps[0][1]
            else:
                xy = (WD.encounter_anchor(mp, "land")
                      or WD.first_open_tile(mp))
                if xy is None: continue
                x, y = xy
        nodes.append({"kind": "trainer", "what": e["name"], "map": mp,
                      "x": x, "y": y, "enc": e["id"], "stage": e["stage"]})
    # drop anything past the routing cap (post-game, while it's switched off) so it
    # is never routed, solved, or counted as left-uncollected -- one lever in
    # progression.ROUTE_MAX_STAGE.
    nodes = [n for n in nodes if node_stage(n) <= P.ROUTE_MAX_STAGE]
    return nodes

def node_stage(n):
    """The stage a node belongs to (reachability may still defer it)."""
    if "stage" in n: return n["stage"]
    st = WD._map_stage(n["map"])
    return 33 if st is None else st

# ------------------------------------------------------------------ anchors
def stage_anchor(stage, nodes):
    """The battle a stage ends on: the last fight of the section walk."""
    graph = json.load(open(f"{OUT}/encounters.json"))
    encs = [e for e in graph if e["stage"] == stage
            and e["kind"] not in ("wild", "rematch")
            and e.get("starterVariant") in (None, "Bulbasaur")]
    if not encs: return None
    ordered, _ = R.section_order(stage, encs, S.FLOOR_ORDER)
    by_enc = {n.get("enc"): n for n in nodes if n["kind"] == "trainer"}
    for e in reversed(ordered):
        n = by_enc.get(e["id"])
        if n: return n
    return None

# A section that ends on its boss (a Leader, the rival, a story fight) ends there
# whatever the walk. One that ends on an ordinary trainer just has to end somewhere,
# and route_order's guess at the last one is a straight line through the map: in
# Viridian Forest, whose doors are both gatehouses, it fell back to north-first and
# named Bug Catcher Rick, the first trainer inside the SOUTH door. The walk then
# fought Sammy by the exit first, came back to Rick last, and the next section
# opened with the whole forest again. So an ordinary last fight is the one the walk
# out passes last: the trainer nearest, in real steps, to anything the next section
# with stops of its own will visit. Only while the run is on foot: once HM02 Fly is
# held the next section opens with a flight, and steps to it mean nothing (pinning
# Route 21's last swimmer had section 25 swim that route twice).
PLAIN_FIGHT = "trainer"     # encounters.json kind: not gym/rival/boss/elite4/champion

def exit_anchor(stage, anchor, picked, tiles, later):
    """`anchor`, or the ordinary trainer of this stage nearest the next one's stops."""
    kinds = {e["id"]: e["kind"] for e in json.load(open(f"{OUT}/encounters.json"))}
    plain = lambda n: n["kind"] == "trainer" and kinds.get(n.get("enc")) == PLAIN_FIGHT
    if anchor is None or not plain(anchor) or not later: return anchor
    if stage >= P.HM_STAGE["FLY"]: return anchor
    nxt = min(n["_st"] for n in later)
    goals = {WD.reach_tile((n["map"], n["x"], n["y"]), nxt) for n in later if n["_st"] == nxt}
    def steps_out(i):
        d = WD.bfs(tiles[i], nxt, targets=goals)
        return min((d[g] for g in goals if g in d), default=INF)
    best = min((i for i, n in enumerate(picked) if plain(n)),
               key=lambda i: (steps_out(i), i != picked.index(anchor), i))
    return picked[best] if steps_out(best) < INF else anchor

# ------------------------------------------------------------------ solver
def scc_groups(mat, n, start_row=0):
    """One-way terrain (Cycling Road's downhill, the Seafoam hole drops)
    makes some node pairs reachable in only one direction. Group the nodes
    that CAN all reach each other, then order the groups so every one-way
    arc points forward — inside a group the tour is free, between groups the
    order is forced."""
    reach = [[mat[i][j] < INF for j in range(n + 1)] for i in range(n + 1)]
    groups, assigned = [], set()
    for i in range(1, n + 1):
        if i in assigned: continue
        grp = [j for j in range(1, n + 1) if j not in assigned
               and reach[i][j] and reach[j][i]]
        assigned.update(grp)
        groups.append(grp)
    # Kahn's algorithm over the group DAG, nearest-to-start first among ties
    n_g = len(groups)
    before = [[False] * n_g for _ in range(n_g)]
    for a in range(n_g):
        for b in range(n_g):
            if a == b: continue
            if any(reach[i][j] for i in groups[a] for j in groups[b]) and \
               not any(reach[j][i] for i in groups[a] for j in groups[b]):
                before[a][b] = True
    indeg = [sum(before[a][b] for a in range(n_g)) for b in range(n_g)]
    out, done = [], set()
    while len(out) < n_g:
        ready = [g for g in range(n_g) if g not in done and indeg[g] == 0]
        if not ready:
            ready = [g for g in range(n_g) if g not in done]  # cycle: give up
        g = min(ready, key=lambda g: min(mat[start_row][i] for i in groups[g]))
        out.append(groups[g]); done.add(g)
        for b in range(n_g):
            if before[g][b]: indeg[b] -= 1
    return out

def order_tour(mat, start_i, end_i, idxs):
    """Open tour from start over `idxs`, optionally pinned to end at end_i.
    Nearest-neighbour seed, then Or-opt (segments of 1..6, both orientations,
    O(1) deltas -- a four-stop pocket left for a late backtrack relocates as
    one piece) and 2-opt, all scored with the real directed matrix."""
    todo = [i for i in idxs if i != end_i]
    tour, cur = [], start_i
    while todo:
        nxt = min(todo, key=lambda j: mat[cur][j])
        tour.append(nxt); todo.remove(nxt); cur = nxt
    if end_i is not None: tour.append(end_i)

    def cost(t):
        c, prev = 0, start_i
        for j in t:
            c += mat[prev][j]; prev = j
        return c

    best = tour
    fixed_tail = 1 if end_i is not None else 0
    improved, rounds = True, 0
    while improved and rounds < 24:
        improved = False; rounds += 1
        n = len(best)
        # ---- Or-opt: relocate a run of 1..6 stops, forwards or reversed
        for L in range(1, 7):
            if improved: break
            for i in range(0, n - fixed_tail - L + 1):
                seg = best[i:i + L]
                prev = best[i - 1] if i > 0 else start_i
                nxt = best[i + L] if i + L < n else None
                gain = mat[prev][seg[0]]
                if nxt is not None:
                    gain += mat[seg[-1]][nxt] - mat[prev][nxt]
                if gain <= 1e-9: continue
                fwd = sum(mat[seg[k]][seg[k + 1]] for k in range(L - 1))
                rev = sum(mat[seg[k + 1]][seg[k]] for k in range(L - 1))
                rest = best[:i] + best[i + L:]
                m = len(rest)
                hit = None
                for j in range(0, m - fixed_tail + 1):
                    if fixed_tail and j == m: break
                    P = rest[j - 1] if j > 0 else start_i
                    Q = rest[j] if j < m else None
                    base = mat[P][Q] if Q is not None else 0
                    for flip in (0, 1):
                        s0 = seg[-1] if flip else seg[0]
                        s1 = seg[0] if flip else seg[-1]
                        add = mat[P][s0] - base + ((rev if flip else fwd) - fwd)
                        if Q is not None: add += mat[s1][Q]
                        if add < gain - 1e-9:
                            hit = (j, flip); break
                    if hit: break
                if hit:
                    j, flip = hit
                    piece = seg[::-1] if flip else seg
                    best = rest[:j] + piece + rest[j:]
                    improved = True
                    break
        if improved: continue
        # ---- 2-opt: reverse a middle segment
        base_c = cost(best)
        for i in range(0, n - fixed_tail - 1):
            for j in range(i + 2, n - fixed_tail + 1):
                cand = best[:i] + best[i:j][::-1] + best[j:]
                if cost(cand) < base_c - 1e-9:
                    best = cand; improved = True
                    break
            if improved: break
    return best, cost(best)

def corners(path):
    """A tile path compressed to its turning points."""
    if not path: return []
    out = [path[0]]
    for i in range(1, len(path) - 1):
        (m0, x0, y0), (m1, x1, y1), (m2, x2, y2) = path[i - 1], path[i], path[i + 1]
        if m0 != m1 or m1 != m2 or (x1 - x0, y1 - y0) != (x2 - x1, y2 - y1):
            out.append(path[i])
    if len(path) > 1: out.append(path[-1])
    return out

# Scripted battles that fire from a coord trigger, pinned where the player
# actually stands when they fire. The Cerulean rival ambushes you on the
# three tiles at the foot of Nugget Bridge (VAR_MAP_SCENE_CERULEAN_CITY_RIVAL
# at (22-24, 6)), not at any door.
# Every scripted rival battle fires from coord triggers (or the champion's
# approach), never from a trainer tile -- pinned where the player stands
# when each one actually starts, straight from the maps' coord_events.
_SCRIPTED_RIVAL = {
    "RIVAL_OAKS_LAB":      ("PalletTown_ProfessorOaksLab", 6, 8),
    "RIVAL_ROUTE22_EARLY": ("Route22", 33, 5),
    "RIVAL_CERULEAN":      ("CeruleanCity", 23, 6),
    "RIVAL_SS_ANNE":       ("SSAnne_2F_Corridor", 31, 6),
    "RIVAL_POKEMON_TOWER": ("PokemonTower_2F", 16, 6),
    "RIVAL_SILPH":         ("SilphCo_7F", 2, 5),
    "RIVAL_ROUTE22_LATE":  ("Route22", 33, 5),
    "CHAMPION_FIRST":      ("PokemonLeague_ChampionsRoom", 6, 9),
    "CHAMPION_REMATCH":    ("PokemonLeague_ChampionsRoom", 6, 9),
}
SCRIPTED_TILE = {f"TRAINER_{k}_{st}": v for k, v in _SCRIPTED_RIVAL.items()
                 for st in ("BULBASAUR", "CHARMANDER", "SQUIRTLE")}
# Flint must SPOT you from range so he walks off his post -- fought
# point-blank he stays on (28,4) and walls off TM43's pocket until Cut.
# The node stands at the foot of his three-tile sight line.
SCRIPTED_TILE["TRAINER_CAMPER_FLINT"] = ("Route25", 28, 7)
# Three Island's biker gang (TRAINER_BIKER_GOON{,_2,_3} + CUE_BALL_PAXTON) is a
# scripted scene with no standing overworld trainers -- the fight fires when you
# step up to the gang blocking the road north out of town (BattleBikersTrigger at
# y=26). Anchor all four at the approach tile so the stop lands on the gang, not
# defaulted to the ferry dock.
for _b in ("BIKER_GOON", "BIKER_GOON_2", "BIKER_GOON_3", "CUE_BALL_PAXTON"):
    SCRIPTED_TILE[f"TRAINER_{_b}"] = ("ThreeIsland", 9, 27)

# Play notes for stops with a mechanical catch the map can't show.
STOP_NOTES = {
    ("Camper Flint", "Route25"):
        "Stand HERE, two tiles below him, so he spots you and walks down to "
        "fight — battled point-blank he never moves, and his body walls off "
        "TM43's pocket until you have Cut.",
    ("TM43", "Route25"):
        "Through the gap Camper Flint vacated — only if he walked down to "
        "meet you. If he's still on his post, this pocket waits for Cut "
        "(the tree on the right).",
    ("Trash-can switches (open Surge's door)", "VermilionCity_Gym"):
        "The 15 cans are a 5-wide grid. The FIRST switch hides in a random "
        "can; the SECOND is always in a can directly beside the first (up, "
        "down, left or right) — a wrong second guess re-scrambles both. So "
        "sweep the cans one by one, and when the first clicks, work its "
        "neighbors. The electric fence to Surge drops when both are set.",
}

# The Seafoam and Victory Road boulder puzzles, solved from the decomp geometry
# (boulders.py) rather than spelled out by hand, so the note tracks the maps.
import boulders as _BLD


_SEAFOAM_STEPS = _BLD.seafoam_steps()   # [(floor_map, [phrases], [trajectories]), ...]
_SEAFOAM_LABELS = {
    "SeafoamIslands_1F": "Push 1F's boulders into the holes (Strength)",
    "SeafoamIslands_B1F": "Push B1F's boulders into the holes (Strength)",
    "SeafoamIslands_B2F": "Push B2F's boulders into the holes — stills the current (Strength)",
}
# The boulder-push trajectories per floor, keyed (label, map) so build_steps can hang
# them on the stop for the app to draw on that floor's map.
STOP_PATHS = {(_SEAFOAM_LABELS[fl], fl): paths
              for fl, _ph, paths in _SEAFOAM_STEPS if fl in _SEAFOAM_LABELS}


def _seafoam_floor_notes():
    """One note per cascade floor, keyed (label, map) for STOP_NOTES."""
    out = {}
    for i, (fl, ph, _paths) in enumerate(_SEAFOAM_STEPS):
        last = i == len(_SEAFOAM_STEPS) - 1
        tail = (" They land in B3F's two current slots and the water stops — now you "
                "can ride the current down to Articuno." if last else
                " Each drops to the floor below and reveals the boulder you push next.")
        note = "With Strength: " + "; ".join(ph) + "." + tail
        if fl in _SEAFOAM_LABELS:
            out[(_SEAFOAM_LABELS[fl], fl)] = note
    return out


# One push-onto-switch stop per Victory Road floor SWITCH (not per floor), anchored on the
# switch tile itself so the climb stops at each boulder push. Each note spells out the one
# boulder for that switch and its boulderPaths draw it on the floor's map. 2F's second
# switch is fed by the boulder the 3F cascade drops in, so that cascade push is drawn on
# the 3F switch stop (boulderPaths render on their own stop's map); the 1F switch stop also
# carries the one-boulder two-item fork.
_VICTORY_SWITCH_STEPS = _BLD.victory_switch_steps()  # [(fl, [(b,sw,barr,runs,traj,casc)])]
_VICTORY_FORK_STEPS = _BLD.victory_steps()           # [(fl, [switch tiles], [fork]), ...]
_VR_ORDINALS = ("first", "second", "third", "fourth")


def _victory_switch_notes_and_paths():
    """One stop per Victory Road floor switch, from the decomp geometry: the boulder you
    shove onto each MB_STRENGTH_BUTTON to open its rock barrier, the 3F->2F cascade that
    supplies 2F's second boulder (drawn on the 3F switch stop, same map), and the 1F
    one-boulder two-item fork (on the 1F switch stop). Returns (nodes [(fl,x,y,label,
    stage)], notes {(label, floor): text}, paths {(label, floor): [trajectory...]})."""
    nodes, notes, paths = [], {}, {}
    primary = {}                                         # floor -> its first switch's label
    cascade = collections.defaultdict(lambda: ([], []))  # parent floor -> (paths, sentences)
    for fl, steps in _VICTORY_SWITCH_STEPS:
        place = G.pretty_location(fl)
        multi = len(steps) > 1
        for i, (b, sw, _barr, runs, traj, casc) in enumerate(steps):
            which = f"the {_VR_ORDINALS[i]} floor switch" if multi else "the floor switch"
            label = f"{place} — push a boulder onto {which} (Strength)"
            nodes.append((fl, sw[0], sw[1], label, 31))
            primary.setdefault(fl, label)
            lead = (f"{place}'s rock barrier is shut until a Strength boulder sits on the "
                    f"switch at ({sw[0]},{sw[1]}) (a boulder, not you — stepping on it does "
                    f"nothing). Push the boulder at ({b[0]},{b[1]}) {_BLD._phrase(runs)} onto it")
            if casc:
                pfl, pb, hole, cruns, ctraj = casc
                lead += (f"; that boulder is the one the {G.pretty_location(pfl)} cascade "
                         f"drops in.")
                cpaths, cnotes = cascade[pfl]
                cpaths.append(ctraj)
                cnotes.append(
                    f"shove the boulder at ({pb[0]},{pb[1]}) {_BLD._phrase(cruns)} into the "
                    f"hole at ({hole[0]},{hole[1]}) — it drops to {place} as the boulder for "
                    f"{which}")
            else:
                lead += "."
            notes[(label, fl)] = lead
            paths[(label, fl)] = [traj]
    # fold each floor's cascade push onto that floor's own switch stop (same map)
    for pfl, (cpaths, cnotes) in cascade.items():
        label = primary[pfl]
        paths.setdefault((label, pfl), []).extend(cpaths)
        notes[(label, pfl)] = notes.get((label, pfl), "") + " Cascade: " + "; ".join(cnotes) + "."
    # the 1F one-boulder two-item fork: note + both push paths, on 1F's switch stop
    for fl, _switches, forks in _VICTORY_FORK_STEPS:
        label = primary.get(fl)
        if not forks or not label:
            continue
        for _b, picks in forks:
            opts = " or ".join(
                f"push it {_BLD._phrase(runs)} to free the {name} at ({ix},{iy})"
                for name, (ix, iy), runs, _flat in picks)
            notes[(label, fl)] += (
                f" A separate boulder here forks between two items: {opts}. You can clear "
                f"only one per visit — grab it, step out of Victory Road and back in to "
                f"respawn the boulder, then push the other way for the other.")
            paths[(label, fl)].extend(flat for *_r, flat in picks)
    return nodes, notes, paths


_VICTORY_SWITCH_NODES, _VICTORY_NOTES, _VICTORY_PATHS = _victory_switch_notes_and_paths()

STOP_NOTES.update(_seafoam_floor_notes())
STOP_NOTES.update(_VICTORY_NOTES)
STOP_PATHS.update(_VICTORY_PATHS)

# Mt Ember's shove-aside boulders (boulders.py): one stop carries the whole plan,
# with each boulder's push drawn on the exterior map. The lower pair opens the Summit
# Path stairs; the rest open the Fire Stone ledge you reach coming back out up top.
_MT_EMBER_LABEL = "Shove Mt Ember's Strength boulders aside (Strength)"
_MT_EMBER_PHRASES, _MT_EMBER_PATHS = _BLD.mt_ember_steps()
if _MT_EMBER_PATHS:
    STOP_PATHS[(_MT_EMBER_LABEL, "MtEmber_Exterior")] = _MT_EMBER_PATHS
if _MT_EMBER_PHRASES:
    STOP_NOTES[(_MT_EMBER_LABEL, "MtEmber_Exterior")] = (
        "Strength puzzle. Mt Ember's climb and its Fire Stone are walled off by plain "
        "Strength boulders you shove aside — no holes, no switches. With Strength: "
        + "; ".join(_MT_EMBER_PHRASES) + ". The first two clear the way to the Summit "
        "Path stairs (and so the whole upper mountain); the rest open the Fire Stone "
        "ledge once you come back out of Summit Path 3F.")

# ------------------------------------------------------------------ sight aggro
# A trainer with sight forces the battle the moment your walk enters their
# line -- and their BODY is a wall, so a path drawn through them really means
# stepping around them, usually into that line. Both count as aggro.
_AGGRO = None
_AGGRO_FACE = {"MOVEMENT_TYPE_FACE_RIGHT": [(1, 0)], "MOVEMENT_TYPE_FACE_LEFT": [(-1, 0)],
               "MOVEMENT_TYPE_FACE_UP": [(0, -1)], "MOVEMENT_TYPE_FACE_DOWN": [(0, 1)]}
def aggro_cones():
    """[(map, {tiles}, (x, y))] per sighted trainer: the sight ray in every
    facing the movement type allows, plus the body tile itself."""
    global _AGGRO
    if _AGGRO is not None: return _AGGRO
    _AGGRO = []
    for name, mj in R.maps().items():
        if WD._map_stage(name) is None: continue
        try: g = WD.grid(name)
        except Exception: continue
        for o in mj.get("object_events", []):
            if o.get("trainer_type", "TRAINER_TYPE_NONE") == "TRAINER_TYPE_NONE": continue
            sight = int(o.get("trainer_sight_or_berry_tree_id", "0") or 0)
            if sight <= 0: continue
            tiles = {(o["x"], o["y"])}
            for dx, dy in _AGGRO_FACE.get(o.get("movement_type"),
                                          [(1, 0), (-1, 0), (0, 1), (0, -1)]):
                x, y = o["x"], o["y"]
                for _ in range(sight):
                    x += dx; y += dy
                    if not g.inb(x, y) or g.c(x, y): break
                    tiles.add((x, y))
            _AGGRO.append((name, tiles, (o["x"], o["y"])))
    return _AGGRO

def walked_tiles(path):
    """map -> set of tiles a corner-point path actually covers."""
    out, prev = {}, None
    for m, x, y in path:
        if prev and prev[0] == m:
            n = max(abs(x - prev[1]), abs(y - prev[2]), 1)
            for t in range(n + 1):
                out.setdefault(m, set()).add(
                    (round(prev[1] + (x - prev[1]) * t / n),
                     round(prev[2] + (y - prev[2]) * t / n)))
        else:
            out.setdefault(m, set()).add((x, y))
        prev = (m, x, y)
    return out

# ------------------------------------------------------------------ dig out
# Field Dig is a reusable Escape Rope: from inside any single-entrance cave
# (world.dungeon_mouth) it warps to the one mouth you came in by. It's priced
# straight into the stage distance matrix as a hop from a cave tile to that
# mouth, so there's no post-pass here. TM28 goes unused in combat, so a rider
# carries it for free from stage 9 (the Cerulean grunt hands it over at the
# end of stage 8).
for _got, _give, _st, _map, _fact in INGAME_TRADE_STOPS:
    STOP_NOTES[(f"Trade for {_got} (give {_give})", _map)] = trade_note(_got, _give, _fact)

DIG_COST = 12
DIG_STAGE = 9
def _escaping(m):
    mj = R.maps().get(m)
    return bool(mj and mj.get("allow_escaping"))

# ------------------------------------------------------------------ deliberate heals
# The walk only records a heal when it happens to pass a Pokémon Center; it
# never *seeks* one. A player does: after a fight arc, heal in town before the
# next one. So each stage that opens with fights still owed gets one cheap
# detour — the walk to its first trainer is re-routed past the nearest open
# Center door when that costs at most HEAL_DETOUR_MAX extra steps (the full
# round trip through the Center runs 40-ish steps even for a door en route).
HEAL_DETOUR_MAX = 60

# A long dungeon with no in-dungeon Center (Silph Co, the Rocket Hideout) ends on a
# boss the party meets only after a marathon of fights -- enough that no moveset's PP
# survives to it. A no-item player can't top up inside, so before such a boss they
# duck out to the nearest Center and climb back through the now-cleared, door-open
# building (the grunts are gone, so it's a walk, not a re-fight). Model that whenever
# at least this many fights separate a "Boss " stop from the last heal; short gyms,
# where the leader is a handful of trainers in, never trip it.
HEAL_FIGHT_RUN = 10

_CENTER_DOORS = None
def center_doors():
    """Outdoor door tile of every Pokémon Center, per map."""
    global _CENTER_DOORS
    if _CENTER_DOORS is None:
        _CENTER_DOORS = {}
        for nm, mj in R.maps().items():
            for w in mj.get("warp_events", []):
                dm = w.get("dest_map") or ""
                if "_POKEMON_CENTER" in dm and dm.endswith("_1F"):
                    _CENTER_DOORS.setdefault(nm, []).append((w.get("x", 0), w.get("y", 0)))
    return _CENTER_DOORS

# B4F's Lift Key ball: reaching it opens the elevator (world.LIFT_GATE).
LIFT_KEY_TILE = ("RocketHideout_B4F", 3, 2)
# SilphCo_5F's Card Key ball: reaching it unlocks every Silph door (world.CARD_KEY_GATE).
CARD_KEY_TILE = ("SilphCo_5F", 22, 21)

def gate_token(node):
    """The gate a stop opens when the walk reaches it: a trainer opens its own
    barrier (its const), the Lift Key ball opens the Rocket Hideout elevator, the
    Card Key ball unlocks Silph Co's doors, the Ghost Marowak fight unseals
    Pokémon Tower's 6F -> 7F stairs."""
    if node["kind"] == "trainer":
        # the tower rival (2F's only trainer) unseals the climb above 2F
        if node["map"] == "PokemonTower_2F":
            return WD.RIVAL_TOWER_GATE
        return (node.get("enc") or "").split(":")[-1] or None
    if (node["map"], node["x"], node["y"]) == LIFT_KEY_TILE:
        return WD.LIFT_GATE
    if (node["map"], node["x"], node["y"]) == CARD_KEY_TILE:
        return WD.CARD_KEY_GATE
    if node["kind"] == "scripted" and node["map"].startswith("PokemonTower"):
        return WD.MAROWAK_GATE
    # the Ember Spa hands over HM06 Rock Smash -- reaching it unlocks every rock
    if str(node.get("what", "")).startswith("HM06 Rock Smash"):
        return WD.ROCK_SMASH_GATE
    # a Victory Road floor-switch stop (you push a boulder onto the button) opens that
    # floor's rock barrier; one shared token, so the whole climb's barriers open together
    if node["map"] in WD._VR_FLOORS and "floor switch" in str(node.get("what", "")).lower():
        return WD.VR_SWITCH_GATE
    return None

def stop_short(path, mp, x, y):
    """Trim a trailing trainer/NPC body tile so the walk stops on the tile beside
    it -- you talk from there or trip its sight line, never standing on the body.
    The dropped tile's predecessor is orthogonally adjacent and already on the
    drawn path, so it's a real reachable tile even on the spin-floor puzzles."""
    if len(path) >= 2 and tuple(path[-1]) == (mp, x, y) and (x, y) in WD.grid(mp).bodies:
        return path[:-1]
    return path

def corridor_stand(cur, node, stage):
    """The tile beside a trainer/NPC to stand on that keeps the walk in line with
    the approach: nearest the tile you came from, ties broken toward the tile on
    the same row or column (the through-corridor). A body's own far side is a
    detour; this is the near, aligned side."""
    m, x, y = node
    g = WD.grid(m)
    if (x, y) not in g.bodies: return node
    surf = WD._surf_ok(g, stage)
    nbrs = [(m, x + dx, y + dy) for dx, dy in WD.DIRS
            if g.inb(x + dx, y + dy) and WD._tile_open(g, x + dx, y + dy, stage, surf)
            and (x + dx, y + dy) not in g.bodies]
    if not nbrs: return node
    if not (cur and cur[0] == m): return nbrs[0]
    return min(nbrs, key=lambda t: (abs(t[1] - cur[1]) + abs(t[2] - cur[2]),
                                    0 if t[1] == cur[1] or t[2] == cur[2] else 1))

def gates_before(steps, k, opened):
    """The gates open on the walk to step `k`, as build_steps tracks them: `opened` before
    the stage, then whatever each earlier stop opens. A leg redrawn without them crosses
    Kindle Road's rocks before the Ember Spa hands over Rock Smash."""
    out = set(opened)
    if any(s["map"] in WD._VR_FLOORS for s in steps): out.add(WD.VR_SWITCH_GATE)
    for s in steps[:k]:
        tok = gate_token({**s, "x": s["at"][0], "y": s["at"][1]})
        if tok: out.add(tok)
    return frozenset(out)

def draw_gated(a, b, stage, gates):
    WD._OPEN_GATES = gates
    try: return WD.draw_path(a, b, stage)
    finally: WD._OPEN_GATES = None

def straighten(steps, stage, start_pos, fought0):
    """Post-pass over a stage's finished, aggro-clean steps: stand each trainer on
    its near, corridor-aligned side when re-routing there is strictly shorter and
    the re-drawn legs still clear every unfought sight line. The stop ORDER is left
    untouched, so the fought-state at each step is fixed -- this can't unbalance the
    aggro reorder the way choosing stands inside it did (the Nugget Bridge snake).
    Returns the steps saved. Each change is local: it rewrites only the leg into a
    trainer and the leg back out to the next stop, whose own tile is unchanged, so
    continuity past it holds."""
    t2c = {v: k for k, v in R.trainer_tiles().items()}
    cones = aggro_cones()
    def cst(step):
        return (step.get("enc") or "").split(":")[-1] if step.get("kind") == "trainer" else None
    def clears(path, fought, target):
        """No walked tile enters an unfought trainer's sight (or body), bar the
        target being fought on this leg."""
        w = walked_tiles(path)
        for name, atiles, pos0 in cones:
            if name not in w or not (atiles & w[name]): continue
            c = t2c.get((name, pos0[0], pos0[1]))
            if c and c not in fought and c != target:
                return False
        return True
    def plen(p): return len(p) - 1 if p else 0

    fought = set(fought0)
    prev = tuple(start_pos)
    saved = 0
    for i, s in enumerate(steps):
        c = cst(s)
        nxt = steps[i + 1] if i + 1 < len(steps) else None
        cur_end = tuple(s["path"][-1]) if s["path"] else prev
        body = (s["at"][0], s["at"][1])
        # only a trainer body, with a normal following leg we can redraw and a
        # normal current leg; skip fly/teleport/heal legs and the stage's last stop
        # a Dig leg pops out of a dungeon mouth -- redrawing it would throw the
        # shortcut away, so leave any leg apply_dig rewrote (and its neighbour) be
        dig = lambda st: st and "Dig" in (st.get("note") or "")
        redrawable = (s["kind"] == "trainer" and not (s.get("fly") or s.get("teleport"))
                      and not dig(s) and nxt and not (nxt.get("fly") or nxt.get("teleport"))
                      and not dig(nxt) and body in _grid_bodies(s["map"]))
        if redrawable:
            new_stand = corridor_stand(prev, (s["map"], body[0], body[1]), stage)
            nxt_end = tuple(nxt["path"][-1]) if nxt["path"] else None
            if new_stand != cur_end and nxt_end:
                before, after = gates_before(steps, i, fought0), gates_before(steps, i + 1, fought0)
                old_in = draw_gated(prev, cur_end, stage, before)
                old_out = draw_gated(cur_end, nxt_end, stage, after)
                new_in = draw_gated(prev, new_stand, stage, before)
                new_out = draw_gated(new_stand, nxt_end, stage, after)
                if new_in and new_out and old_in and old_out and \
                   plen(new_in) + plen(new_out) < plen(old_in) + plen(old_out) and \
                   clears(new_in, fought, c) and clears(new_out, fought | {c}, cst(nxt)):
                    s["path"] = [[a, b, d] for a, b, d in corners(new_in)]
                    nxt["path"] = [[a, b, d] for a, b, d in corners(new_out)]
                    saved += (plen(old_in) + plen(old_out)) - (plen(new_in) + plen(new_out))
                    s["walk"] = plen(new_in)
                    nxt["walk"] = plen(new_out)
                    cur_end = new_stand
        prev = cur_end
        if c: fought.add(c)
    return saved

def _grid_bodies(mp):
    try: return WD.grid(mp).bodies
    except Exception: return set()

# Maps whose mere visit heals the party -- the Ember Spa (special HealPlayerParty
# in OneIsland_KindleRoad_EmberSpa) sits off a dead-end you enter only for HM06.
WHOLE_MAP_HEAL = {"OneIsland_KindleRoad_EmberSpa"}

def _passes_heal(step):
    """Mirror of sections._step_heal, on this route step: a flight or teleport
    (both land you at a Center), a Center interior, or any walked tile within 4
    of a Center door."""
    if step.get("fly") or step.get("teleport"): return True
    doors = center_doors()
    prev = None
    for m, x, y in step["path"]:
        if "PokemonCenter" in m: return True
        # the Ember Spa heals on any visit (you soak fetching HM06); its spring
        # trigger is on an unreachable water tile, so match the map, not the tile
        # (mirrors sections._WHOLE_MAP_HEAL / _step_heal).
        if m in WHOLE_MAP_HEAL: return True
        if prev and prev[0] == m:
            n = max(abs(x - prev[1]), abs(y - prev[2]), 1)
            pts = [(round(prev[1] + (x - prev[1]) * t / n),
                    round(prev[2] + (y - prev[2]) * t / n)) for t in range(n + 1)]
        else:
            pts = [(x, y)]
        for px, py in pts:
            for wx, wy in doors.get(m, ()):
                if max(abs(px - wx), abs(py - wy)) <= 4: return True
        prev = (m, x, y)
    return False

def heal_detour(steps, stage, start_pos, fought_in, saved=False):
    """The cheapest Center detour this stage's walk to its first trainer could take,
    as (extra steps, hop index, door) -- or None when no heal is wanted (no trainer
    coming, or nothing fought since the last heal) or none is within HEAL_DETOUR_MAX.
    verify.py asks this of the finished route (`saved`): an answer there is a heal
    the walk dropped. A saved step's `walk` is no longer the direct one (its
    way-around is folded in and `straighten` has been over it), so there the hop is
    measured afresh, the same body-blind way as the two detour legs."""
    ft = next((k for k, s in enumerate(steps) if s["kind"] == "trainer"), None)
    if ft is None: return None
    fought = fought_in
    for s in steps[:ft]:
        if _passes_heal(s): fought = False
        if s["kind"] in ("trainer", "catch"): fought = True
    if not fought: return None

    door_tiles = [(m, x, y) for m, xys in center_doors().items()
                  if WD._open_map(m, stage) for x, y in xys]
    if not door_tiles: return None
    best = None       # (detour, k, door)
    for k in range(ft + 1):
        s = steps[k]
        # Fly/Teleport already land you at (or return you to) a Center, and a Dig
        # leg is a jump out of a cave -- none is a normal walk from the previous
        # stop that a heal detour can be spliced into (doing so would leave the
        # hop's landing field pointing at a path it no longer starts on).
        if s.get("fly") or s.get("teleport") or s.get("dig"): continue
        a = start_pos if k == 0 else (steps[k-1]["map"],
                                      steps[k-1]["at"][0], steps[k-1]["at"][1])
        a = WD.reach_tile(a, stage)
        b = WD.reach_tile((s["map"], s["at"][0], s["at"][1]), stage)
        da = WD.bfs(a, stage, targets=set(door_tiles))
        near = sorted((d, t) for t, d in ((t, da[t]) for t in door_tiles if t in da))[:3]
        for d_at, door in near:
            db = WD.bfs(door, stage, targets={b})
            if b not in db: continue
            direct = (WD.bfs(a, stage, targets={b}).get(b) if saved
                      else s["walk"] - s.get("around", 0))                # both direct walks
            if direct is None: continue
            detour = d_at + db[b] - direct
            if detour >= 0 and (best is None or detour < best[0]):
                best = (detour, k, door)
    return best if best and best[0] <= HEAL_DETOUR_MAX else None

def insert_heal(steps, stage, start_pos, fought_in, opened):
    """Re-route one hop of this stage's walk past a Center door, if the stage
    has a trainer coming, the party has fought since its last heal, and the
    detour is cheap. Returns the added step count (0 if nothing changed)."""
    best = heal_detour(steps, stage, start_pos, fought_in)
    if best is None: return 0

    detour, k, door = best
    s = steps[k]
    # start the detour where the walk actually stands after the previous step --
    # its trimmed endpoint, beside any body -- not on the previous stop's tile
    a = start_pos if k == 0 else tuple(steps[k-1]["path"][-1])
    gates = gates_before(steps, k, opened)
    p1 = draw_gated(a, door, stage, gates)
    # route to the stop the same body-aware way the main walk does, then trim any
    # trailing body tile so the post-heal leg stops beside a trainer, not on it
    # A hidden item or an item ball sits on a tile nobody can stand on, so no path
    # ends on it: draw to the tile the routed walk already stops on instead. (This
    # used to drop the heal outright -- no Center after the Route 22 rival, because
    # Viridian Forest opens on a hidden Antidote.)
    p2 = (draw_gated(door, (s["map"], s["at"][0], s["at"][1]), stage, gates)
          or (s["path"] and draw_gated(door, tuple(s["path"][-1]), stage, gates)))
    if not p1 or not p2: return 0
    p2 = stop_short(p2, s["map"], s["at"][0], s["at"][1])
    # the heal is its own stop, so the guide can say "heal here" out loud
    steps.insert(k, {
        "kind": "heal",
        "what": f"Heal up — {G.pretty_location(door[0])} Pokémon Center",
        "map": door[0], "at": [door[1], door[2]],
        "walk": len(p1) - 1,
        "path": [[m, x, y] for m, x, y in corners(p1)]})
    s["path"] = [[m, x, y] for m, x, y in corners(p2)]
    s["walk"] = len(p2) - 1
    return detour

def insert_boss_heal(steps, stage, start_pos):
    """Before a boss deep inside a Center-less dungeon, splice in a heal: walk out to
    the nearest open Center and back to the boss through the now-cleared building.
    Fires only when at least HEAL_FIGHT_RUN fights separate the boss from the last
    heal -- the Silph Co / Rocket Hideout climbs to Giovanni, never a short gym. The
    round trip is a plain walk (you can't Fly out of a multi-floor interior, and the
    grunts are already beaten so nothing re-fights), drawn with every gate open since
    the whole climb is won by now. Returns the added step count (0 if none qualify)."""
    bi = next((k for k, s in enumerate(steps)
               if str(s.get("what", "")).startswith("Boss ")), None)
    if bi is None:
        return 0
    run = 0
    for s in steps[:bi]:
        if _passes_heal(s): run = 0
        elif s["kind"] in ("trainer", "catch"): run += 1
    if run < HEAL_FIGHT_RUN:
        return 0
    boss = steps[bi]
    btile = (boss["map"], boss["at"][0], boss["at"][1])
    here = start_pos if bi == 0 else tuple(steps[bi - 1]["path"][-1])
    door_tiles = [(m, x, y) for m, xys in center_doors().items()
                  if WD._open_map(m, stage) for x, y in xys]
    if not door_tiles:
        return 0
    saved = WD._OPEN_GATES
    WD._OPEN_GATES = None                       # the climb is won: every door is open
    try:
        # nearest open Center, round-tripped: walk out from where the climb left off,
        # then back up to the boss. Pick the door with the cheapest out+back.
        a = WD.reach_tile(here, stage)
        da = WD.bfs(a, stage, targets=set(door_tiles))
        best = None                             # (out+back, door)
        for d in door_tiles:
            if d not in da: continue
            db = WD.bfs(d, stage, targets={WD.reach_tile(btile, stage)})
            t = WD.reach_tile(btile, stage)
            if t in db and (best is None or da[d] + db[t] < best[0]):
                best = (da[d] + db[t], d)
        if best is None:
            return 0
        trip, door = best
        p1 = WD.draw_path(here, door, stage)
        p2 = WD.draw_path(door, btile, stage)
        if not p1 or not p2:
            return 0
        p2 = stop_short(p2, boss["map"], boss["at"][0], boss["at"][1])
    finally:
        WD._OPEN_GATES = saved
    added = (len(p1) - 1) + (len(p2) - 1) - boss["walk"]
    steps.insert(bi, {
        "kind": "heal",
        "what": (f"Heal before the boss — head back to the {G.pretty_location(door[0])} "
                 f"Pokémon Center, then climb back up to {boss['what']}"),
        "map": door[0], "at": [door[1], door[2]],
        "walk": len(p1) - 1, "path": [[m, x, y] for m, x, y in corners(p1)]})
    boss["path"] = [[m, x, y] for m, x, y in corners(p2)]
    boss["walk"] = len(p2) - 1
    return added

# ------------------------------------------------------------------ the run
INF = 1 << 30

# ------------------------------------------------------------------ distance matrix
# Row i of the stage matrix is a BFS from pts[i] to every pts[j] -- the single
# biggest BFS cost left after draw_path is memoized. The rows are independent, so
# big stages fan them across forked workers; the workers inherit the parent's warm
# grid cache (the reachability BFS ran just before) and its _OPEN_GATES snapshot
# (None here -- the matrix is gate-free), so no map is re-parsed and the result is
# byte-identical to the serial build. Small stages stay serial: the fork/pool
# overhead would cost more than the few BFS it saves. LGMAX_WORKERS caps the pool
# (1 forces serial, for debugging / byte-diffing).
_MAT_PTS = _MAT_STAGE = _MAT_TARGETS = None
MATRIX_PARALLEL_MIN = 40

def _matrix_row(i):
    d = WD.bfs(_MAT_PTS[i], _MAT_STAGE, targets=_MAT_TARGETS)
    return [d.get(q, INF) for q in _MAT_PTS]

def distance_matrix(pts, stage):
    global _MAT_PTS, _MAT_STAGE, _MAT_TARGETS
    _MAT_PTS, _MAT_STAGE, _MAT_TARGETS = pts, stage, set(pts)
    n = len(pts)
    workers = int(os.environ.get("LGMAX_WORKERS", os.cpu_count() or 1)) or 1
    if n < MATRIX_PARALLEL_MIN or workers <= 1:
        return [_matrix_row(i) for i in range(n)]
    import concurrent.futures as cf, multiprocessing as mp
    chunk = max(1, n // (workers * 4))
    with cf.ProcessPoolExecutor(max_workers=min(workers, n),
                                mp_context=mp.get_context("fork")) as ex:
        return list(ex.map(_matrix_row, range(n), chunksize=chunk))

def _ferry_note(path):
    """If this leg rides the Seagallop ferry (a scripted boat edge, world.is_ferry_hop),
    name it so the guide tells you to board rather than wonder how to cross -- the
    Sevii Islands are only reachable this way (Bill sets up the first trip)."""
    for a, b in zip(path, path[1:]):
        if WD.is_ferry_hop(a, b):
            dest = G.pretty_location(b[0])
            return (f"Take the Seagallop ferry to {dest} (from the harbour you're on) "
                    f"— the Sevii Islands are only reachable by boat, not Fly.")
    return ""

def _mansion_presses(path):
    """Where a drawn Mansion leg flips the secret switch: a press shows in the raw
    path as two consecutive tiles at the same (x, y), one on the base floor and one
    on its ~pressed variant. Returns the ordered list of (map, x, y) press tiles (on
    the base floor), each the spot you stand on beside a statue to flip it."""
    spots = []
    for (ma, xa, ya), (mb, xb, yb) in zip(path, path[1:]):
        if (xa, ya) == (xb, yb) and WD.base_map(ma) == WD.base_map(mb) and ma != mb:
            spots.append((WD.base_map(ma), xa, ya))
    return spots

def _mansion_press_note(path):
    """A one-line instruction for the presses on this leg, or "" if none."""
    spots = _mansion_presses(path)
    if not spots:
        return ""
    where = ", ".join(f"({x},{y})" for _, x, y in spots)
    s = "it" if len(spots) == 1 else "each"
    return (f"Press the secret-switch statue beside {where} — {s} flips the barriers "
            f"on every floor, and the path continues in the new switch position.")

_SPECIES = {v["name"]: k for k, v in E.SPECIES.items()}
def aide_order(order, picked, caught):
    """Push each Oak's aide back to just after the stop that brings the caught species to
    his number; `caught` is what the earlier stages registered, the starter aside. One
    the stage never gets to stays put: the run's evolutions have to make up the rest."""
    for oi in [o for o in order if aides.is_aide(picked[o - 1])]:
        rest, seen = [o for o in order if o != oi], set(caught)
        need = aides.species_needed(picked[oi - 1]["map"])
        for k in range(len(rest) + 1):
            if 1 + len(seen) >= need:
                if order.index(oi) < k: order = rest[:k] + [oi] + rest[k:]
                break
            if k < len(rest): seen |= aides.caught_at(picked[rest[k] - 1], _SPECIES)
    return order

def solve(max_stage=None, verbose=True):
    if max_stage is None: max_stage = P.ROUTE_MAX_STAGE
    nodes = harvest()
    for n in nodes:
        n["_st"] = node_stage(n)
    pending = list(nodes)
    pos = WD.spawn()
    route, total = [], 0
    fought_since_heal = False
    ROUTED_FOUGHT = set()   # trainer consts already fought by the walk so far
    caught = set()          # species the walk so far has registered, the starter aside

    for stage in range(0, max_stage + 1):
        due = [n for n in pending if n["_st"] <= stage
               and (n["_st"] == stage or stage >= HELD_BACK.get(n.get("what"), 0))]
        if not due: continue
        # what can this stage's world actually reach?
        dist0 = WD.bfs(pos, stage)
        def _resolve(n):
            # A Mansion stop is reachable in only one switch state until a statue is
            # pressed; reach_tile returns a locally-standable tile but can't see which
            # state the stage start actually reaches. Prefer the reachable one.
            t = WD.reach_tile((n["map"], n["x"], n["y"]), stage)
            if t not in dist0 and n["map"] in WD.MANSION_FLOORS:
                alt = WD.reach_tile((WD.pressed_map(n["map"]), n["x"], n["y"]), stage)
                if alt in dist0: return alt
            return t
        reach = {n_id: _resolve(n) for n_id, n in enumerate(due)}
        todo = [i for i in range(len(due)) if reach[i] in dist0]
        if not todo:
            continue
        picked = [due[i] for i in todo]
        tiles = [reach[todo_i] for todo_i in todo]
        # a hard story finish line (Parcel delivery, Mr. Fuji warping you off the
        # tower) ends the stage where it happens -- it outranks the last trainer
        anchor = next((n for n in picked if n.get("what") in EVENT_ANCHORS), None)
        if anchor is None:
            anchor = stage_anchor(stage, picked)
            anchor = exit_anchor(stage, anchor, picked, tiles,
                                 [n for n in pending if n["_st"] > stage])
        end_i = picked.index(anchor) if anchor in picked else None

        # distance matrix: start + every node tile. A hop can instead return to a
        # Pokémon Center and walk from there -- via Teleport once a party Teleport
        # user is around (stage 7+), or Fly once HM02 is (stage 20+). Fly is the
        # more capable move, so from its stage the hop is a Fly; before then it's a
        # Teleport (a bit cheaper, no flight animation).
        # Fly (HM02, stage 20+) drops you at ANY visited town, so it lands at the
        # Center nearest your DESTINATION. Teleport (a party move, stage 7+) only
        # returns you to the Center you last healed at -- in a no-grind run that's
        # the town you're working out of, i.e. the one nearest where you're
        # STANDING, never one near the target. Both depart from the open air only.
        fly = stage >= P.HM_STAGE["FLY"]
        # Not here: Teleport lands at the Center you LAST HEALED at, which tile geometry
        # can't tell (the nearest to Route 12 is Vermilion's, not Lavender's). It is
        # added to the finished route instead, where the heals are known: teleport_back.
        teleport = False
        cdist, cparent, centers = {}, {}, []
        cdist_prior, cparent_prior = {}, {}
        if fly or teleport:
            # a Center is a legal landing only once its town's CONTENT is unlocked
            # (fly_center_open), not merely when its ground is crossable -- else the
            # route Flies to a town it has never physically visited (Cinnabar's shore
            # opens at 25 for the sea routes, but its Center isn't fly-landable until
            # the stage-26 content).
            centers = [c for c in WD.center_nodes() if WD.fly_center_open(c[0], stage)]
            cdist, cparent = WD.bfs_multi(centers, stage)
            # Dig-then-Fly may only return to a town cleared in an EARLIER stage
            # (content_stage < stage) -- one you have surely set foot in. Flying to a
            # town whose content is this very stage could be its first contact (the
            # Elite Four: you'd be mid-Victory-Road, never yet at Indigo Plateau), so
            # digfly uses this stricter landing set, not the one plain Fly leans on.
            prior = [c for c in centers
                     if (WD.content_stage(c[0]) or 0) < stage]
            cdist_prior, cparent_prior = WD.bfs_multi(prior, stage)
        pts = [pos] + tiles
        wmat = distance_matrix(pts, stage)   # BFS rows, fanned out on big stages
        mat = [row[:] for row in wmat]
        def _nearest_center(t):        # the town you'd Teleport back to from tile t
            while cparent.get(t) is not None: t = cparent[t]
            return t if t in centers else None
        # which shortcut, if any, wins each leg -- so build_steps can redraw and
        # label it (a body-blind cost BFS would otherwise cut through trainers)
        hop_kind = [[None] * len(pts) for _ in pts]
        tele_land, dig_land = {}, {}    # departure index -> Center / cave mouth it lands at
        tset = set(pts)
        if fly:
            # Fly lands at the Center nearest the destination. You can launch from
            # open air for free, or step out of a building that opens onto it first
            # (WD.fly_origin / fly_launch_cost) -- the Safari Zone's Secret House is
            # the case that matters: you step out to the outdoor West area and fly to
            # the Fuchsia Center, instead of retracing the whole Safari on foot.
            launch = [WD.fly_launch_cost(p, stage) if WD.fly_origin(p[0]) else INF
                      for p in pts]
            for j, q in enumerate(pts):
                if j == 0: continue
                f = FLY_COST + cdist.get(q, INF)
                for i in range(len(pts)):
                    if i == j or launch[i] >= INF: continue
                    fi = f + launch[i]
                    if fi < mat[i][j]:
                        mat[i][j] = fi; hop_kind[i][j] = "fly"
        elif teleport:
            land_from = {}                 # nearest Center -> departures that use it
            for i, p in enumerate(pts):
                if not WD.is_outdoors(p[0]): continue
                c = _nearest_center(p)
                if c is None: continue
                tele_land[i] = c
                land_from.setdefault(c, []).append(i)
            for c, idxs in land_from.items():          # one BFS each, not per-Center
                df = WD.bfs(c, stage, targets=tset)
                for i in idxs:
                    for j in range(1, len(pts)):
                        if i != j:
                            f = TELEPORT_COST + df.get(pts[j], INF)
                            if f < mat[i][j]: mat[i][j] = f; hop_kind[i][j] = "tele"
        # Dig / Escape Rope pops you from inside a single-entrance cave to its one
        # mouth (world.dungeon_mouth). It departs from IN the cave, so it never
        # competes with Fly/Teleport (open-air only) for the same leg. Available
        # from stage 9, when the Cerulean grunt hands over TM28.
        if stage >= DIG_STAGE:
            mouth_from = {}                # shared mouth -> departures inside that cave
            for i, p in enumerate(pts):
                M = WD.dungeon_mouth(p)
                if M is None: continue
                dig_land[i] = M
                mouth_from.setdefault(M, []).append(i)
            for M, idxs in mouth_from.items():
                df = WD.bfs(M, stage, targets=tset)
                for i in idxs:
                    for j in range(1, len(pts)):
                        if i != j:
                            f = DIG_COST + df.get(pts[j], INF)
                            if f < mat[i][j]: mat[i][j] = f; hop_kind[i][j] = "dig"
            # Dig-then-Fly: Escape-Rope out of ANY escapable cave that opens on air
            # (escapable_to_air -- looser than a single mouth, since you Fly off
            # whichever door you pop out of), then Fly to the Center nearest the
            # target. This is the Power Plant -> Route 18 trade (its five doors all
            # open onto Route 10): out and airborne beats trudging overland. Skip
            # maps you can already Fly from directly (the Saffron Gym), which don't
            # need the Escape Rope.
            if fly:
                for i, p in enumerate(pts):
                    # not from a fly-origin (plain Fly already covers it), not from a
                    # non-escapable cave, and NEVER from the Sevii Islands -- Fly is
                    # unavailable there, so escaping a Sevii cave still can't get you
                    # airborne back to Kanto; you ride the Seagallop ferry.
                    if WD.fly_origin(p[0]) or WD.is_sevii(p[0]) \
                            or not WD.escapable_to_air(p): continue
                    for j in range(1, len(pts)):
                        if i == j: continue
                        f = DIG_COST + FLY_COST + cdist_prior.get(pts[j], INF)
                        if f < mat[i][j]: mat[i][j] = f; hop_kind[i][j] = "digfly"
        groups = scc_groups(mat, len(pts) - 1)
        order, cur_idx = [], 0
        for gi, grp in enumerate(groups):
            pin = ((end_i + 1) if end_i is not None and (end_i + 1) in grp
                   and gi == len(groups) - 1 else None)
            sub, _ = order_tour(mat, cur_idx, pin, grp)
            order += sub
            cur_idx = sub[-1]
        # story precedence: a stop that depends on a fetch is pushed back to
        # just after it (never the fetch pulled forward, which would tear the
        # stop off the stage's pinned ending), repeated to a fixpoint
        by_what = {picked[i - 1].get("what"): i for i in order}
        pairs = list(EVENT_BEFORE)
        for n in picked:
            if n["kind"] == "catch" and "rod" in (n.get("method") or ""):
                pairs.append((n["method"].title(), n["what"]))
            if n["kind"] == "catch":
                pairs += [(w, n["what"]) for w in BEFORE_ANY_CATCH]
        # An in-game trade hands over a species, so the catch that provides that
        # give-away has to come first -- you can't trade a Poliwhirl for Jynx
        # before you've fished the Poliwhirl. Order the trade after the stop whose
        # catch list includes its give species (both live in the same stage).
        for t in picked:
            w = str(t.get("what", ""))
            if not w.startswith("Trade for"): continue
            give = (t.get("species") or [None])[0]
            if not give: continue
            give = str(give).split(" (")[0]
            src = next((n["what"] for n in picked if n.get("kind") == "catch"
                        and any(str(s).split(" (")[0] == give
                                for s in (n.get("species") or []))), None)
            if src: pairs.append((src, w))
        # The Sevii Islands are reachable only by the Seagallop ferry, so a lone
        # Kanto errand wedged between island stops forces a wasteful ferry out and
        # back (the Cinnabar Ponyta->Seel trade did exactly that mid-Mt.-Ember). When
        # a stage mixes Sevii and Kanto stops, do ALL of Sevii first and the Kanto
        # ones on the way back; the fetch/precedence fixpoint below still repairs any
        # real dependency (and the trade's Ponyta is a Sevii catch, so it stays after).
        if any(WD.is_sevii(picked[oi - 1]["map"]) for oi in order):
            # Group each island together in ferry order (One Island + its Mt Ember,
            # then Two, then Three), so the walk finishes an island before sailing on
            # instead of bouncing back later (it was doing Mt Ember's grunts early,
            # then returning for Moltres after Three Island). Stable within a group,
            # so each island keeps its own TSP order; Kanto errands come last.
            def _sevii_group(m):
                if not WD.is_sevii(m): return 9           # Kanto -> last
                if m.startswith(("OneIsland", "MtEmber")): return 0
                if m.startswith("TwoIsland"): return 1
                if m.startswith("ThreeIsland"): return 2
                return 3                                   # Four-Seven (post-game)
            order.sort(key=lambda oi: _sevii_group(picked[oi - 1]["map"]))
        for _ in range(8):
            changed = False
            for a_name, b_name in pairs:
                ia, ib = by_what.get(a_name), by_what.get(b_name)
                if ia is None or ib is None: continue
                if order.index(ia) > order.index(ib):
                    order.remove(ib)
                    order.insert(order.index(ia) + 1, ib)
                    changed = True
            if not changed: break

        # trainer-gated doors: a stop shut behind a barrier can't be reached until
        # the barrier's fight is won, so it is ordered after every gate trainer.
        # Each barrier's "behind" set is the tiles reachable only once it opens
        # (bfs with just that door shut). Repaired to a fixpoint like the story
        # precedence above -- the far stop is pushed to just after the last gate.
        stage_barriers = []            # (gate tokens, set of tiles behind the gate)
        gate_consts = set()
        for m in {picked[oi - 1]["map"] for oi in order}:
            for _tiles, _gates in WD.gated_barriers().get(m, ()):
                if _gates <= ROUTED_FOUGHT: continue   # opened in an earlier stage
                gate_consts |= set(_gates)
        # the Lift Key ball, when this stage collects it, gates the elevator too
        lift_here = any(gate_token(picked[oi - 1]) == WD.LIFT_GATE for oi in order)
        if lift_here:
            gate_consts.add(WD.LIFT_GATE)
        # the Ghost Marowak seals Pokémon Tower's 6F -> 7F stairs until beaten
        marowak_here = any(gate_token(picked[oi - 1]) == WD.MAROWAK_GATE for oi in order)
        if marowak_here:
            gate_consts.add(WD.MAROWAK_GATE)
        # the rival seals the tower above 2F until beaten
        rival_here = any(gate_token(picked[oi - 1]) == WD.RIVAL_TOWER_GATE for oi in order)
        if rival_here:
            gate_consts.add(WD.RIVAL_TOWER_GATE)
        # the Card Key (SilphCo_5F) unlocks every Silph Co door; stops shut behind
        # one are ordered after the key, not before it
        card_here = any(gate_token(picked[oi - 1]) == WD.CARD_KEY_GATE for oi in order)
        if card_here:
            gate_consts.add(WD.CARD_KEY_GATE)
        # the Ember Spa hands over HM06 Rock Smash; stops behind a rock are ordered
        # after it, never before (else the walk breaks a rock it hasn't got yet)
        rs_here = any(gate_token(picked[oi - 1]) == WD.ROCK_SMASH_GATE for oi in order)
        if rs_here:
            gate_consts.add(WD.ROCK_SMASH_GATE)
        if gate_consts:
            reach_open = set(dist0)
            for m in {picked[oi - 1]["map"] for oi in order}:
                for _tiles, _gates in WD.gated_barriers().get(m, ()):
                    if _gates <= ROUTED_FOUGHT: continue
                    WD._OPEN_GATES = frozenset(gate_consts - set(_gates))  # this door shut
                    behind = reach_open - set(WD.bfs(pos, stage))
                    if behind:
                        stage_barriers.append((set(_gates), behind))
            if lift_here:
                # every hideout gate shut, not just the lift: the barrier grunts
                # themselves sit in the stair-less wings and are reached only by
                # riding the lift, so opening the doors here (which the grunts do)
                # would wrongly make them look stair-reachable. All gated tiles are
                # lift-dependent, so this correctly orders them after the key.
                WD._OPEN_GATES = frozenset()
                behind = reach_open - set(WD.bfs(pos, stage))
                if behind:
                    stage_barriers.append(({WD.LIFT_GATE}, behind))
            if marowak_here:
                # everything above 6F's stairs (all of 7F) is reached only once
                # the Marowak falls -- shut just its gate and see what drops out
                WD._OPEN_GATES = frozenset(gate_consts - {WD.MAROWAK_GATE})
                behind = reach_open - set(WD.bfs(pos, stage))
                if behind:
                    stage_barriers.append(({WD.MAROWAK_GATE}, behind))
            if rival_here:
                # the whole tower above 2F sits behind the rival fight
                WD._OPEN_GATES = frozenset(gate_consts - {WD.RIVAL_TOWER_GATE})
                behind = reach_open - set(WD.bfs(pos, stage))
                if behind:
                    stage_barriers.append(({WD.RIVAL_TOWER_GATE}, behind))
            if card_here:
                # everything behind a still-locked Silph door drops out when only
                # the Card Key gate is shut -- those stops get pushed after the key
                WD._OPEN_GATES = frozenset(gate_consts - {WD.CARD_KEY_GATE})
                behind = reach_open - set(WD.bfs(pos, stage))
                if behind:
                    stage_barriers.append(({WD.CARD_KEY_GATE}, behind))
            if rs_here:
                # everything reachable only past a Rock Smash rock drops out when just
                # that gate is shut -- those stops get pushed after the Ember Spa
                WD._OPEN_GATES = frozenset(gate_consts - {WD.ROCK_SMASH_GATE})
                behind = reach_open - set(WD.bfs(pos, stage))
                if behind:
                    stage_barriers.append(({WD.ROCK_SMASH_GATE}, behind))
            WD._OPEN_GATES = None
        for _ in range(len(order) + 4):
            changed = False
            for gates, behind in stage_barriers:
                gpos = [k for k, oi in enumerate(order) if gate_token(picked[oi - 1]) in gates]
                if not gpos: continue
                last_gate = max(gpos)
                for k, oi in enumerate(order):
                    if k < last_gate and tiles[oi - 1] in behind:
                        order.pop(k)
                        gpos2 = [j for j, o in enumerate(order)
                                 if gate_token(picked[o - 1]) in gates]
                        order.insert(max(gpos2) + 1, oi)
                        changed = True
                        break
                if changed: break
            if not changed: break

        # The Card Key opens EVERY Silph Co door and reaching the key itself needs
        # none, so collect it before any other Silph stop rather than trusting the
        # per-door "behind" sets -- a room reached only via another already-open
        # gate can slip those, leaving a stop walked through a still-locked door.
        if card_here:
            key_k = next((k for k, oi in enumerate(order)
                          if gate_token(picked[oi - 1]) == WD.CARD_KEY_GATE), None)
            if key_k is not None:
                first = next((k for k, oi in enumerate(order)
                              if k != key_k and picked[oi - 1]["map"].startswith("SilphCo")),
                             None)
                if first is not None and first < key_k:
                    order.insert(first, order.pop(key_k))

        # Pokémon Tower is a strict vertical shaft -- each floor reached only
        # through the one below -- so the walk should climb it once, not zig-zag
        # up and back down for scattered pickups (the TSP, free to wander, does).
        # When a stage is entirely tower floors, force its stops into floor order:
        # the rival on 2F leads, Fuji on 7F ends, and the Marowak sinks to the
        # foot of 6F since it seals that floor's stairs. Stable within a floor, so
        # the aggro-safe intra-floor order the solver found is kept.
        def _tower_floor(oi):
            m = picked[oi - 1]["map"]
            if not m.startswith("PokemonTower_"): return None
            try: return int(m.split("_")[1].rstrip("F"))
            except (IndexError, ValueError): return None
        if order and all(_tower_floor(oi) is not None for oi in order):
            def _floor_key(oi):
                n = picked[oi - 1]
                last = 1 if (n["kind"] == "scripted"
                             or n.get("what") == "Poké Flute from Mr. Fuji") else 0
                return (_tower_floor(oi), last)
            order.sort(key=_floor_key)

        # Silph Co is a self-contained dungeon with a boss at the top: you climb to
        # 11F, beat Giovanni, and only once he flees does the freed Silph president
        # hand over the Master Ball (SilphCo_11F scripts.inc) -- so the ball cannot
        # be taken before the fight. The TSP, costing only travel, is otherwise happy
        # to clear the building, fly off to the Cerulean/Route cluster that shares
        # this stage, and ride back up for Giovanni -- a nonsensical "clear the tower,
        # fly away, come back for the boss, grab the reward you somehow already had".
        # Keep every Silph Co stop in one contiguous block, anchored where the walk
        # first enters the building, and close it with Giovanni then his Master Ball.
        # The sort is stable, so the Card-Key-first and locked-door ordering above is
        # preserved within the block.
        silph = [oi for oi in order if picked[oi - 1]["map"].startswith("SilphCo")]
        if len(silph) > 1:
            def _silph_last(oi):
                w = picked[oi - 1].get("what", "")
                return (2 if w == "Master Ball from the President"
                        else 1 if w == "Boss Giovanni" else 0)
            block = sorted(silph, key=_silph_last)
            sset = set(silph)
            anchor = min(k for k, oi in enumerate(order) if oi in sset)
            order = order[:anchor] + block + [oi for oi in order[anchor:] if oi not in sset]
            # Mr. Psychic's TM29 (Psychic) sits in a Saffron house open the moment you
            # can enter the city -- before the climb. The moveset planner is stage-
            # granular: it hands this stage's team any TM the stage collects, so a mon
            # walks into Silph Co already "carrying" Psychic. Grab the TM on the way in
            # (just before the block) so that's legal, not deep in a later leg after
            # half the climb has already leaned on it.
            tm = next((oi for oi in order
                       if picked[oi - 1].get("what") == "TM29 Psychic from Mr. Psychic"), None)
            if tm is not None and order.index(tm) > order.index(block[0]):
                order.remove(tm)
                order.insert(order.index(block[0]), tm)

        # A gym leader, on defeat, flags EVERY trainer in the gym as beaten
        # (set_gym_trainers in each leader's DefeatedX script -> settrainerflag for all
        # of them, data/scripts/set_gym_trainers.inc), so any junior skipped before the
        # leader can never be battled. We fight everyone, so the leader is ordered LAST
        # among its gym's trainers. (Silph Co's Giovanni, whose defeat only removeobjects
        # the two grunts beside him, is already last from the block above; the Rocket
        # Hideout grunts don't vanish until the Viridian Gym, long after the hideout.)
        for _ in range(len(order) + 4):
            moved = False
            for k, oi in enumerate(order):
                n = picked[oi - 1]
                if not (n["kind"] == "trainer" and n["map"].endswith("_Gym")
                        and str(n.get("what", "")).startswith(("Leader ", "Boss "))):
                    continue
                last = max((j for j, o in enumerate(order)
                            if picked[o - 1]["kind"] == "trainer"
                            and picked[o - 1]["map"] == n["map"]), default=k)
                if last > k:
                    order.insert(last, order.pop(k))
                    moved = True
                    break
            if not moved:
                break

        # A hidden/underfoot item sharing a trainer's exact tile -- the Macho Brace
        # under Viridian's Giovanni -- can only be taken once that trainer is beaten:
        # co-location means the trainer removeobjects on defeat (ViridianCity_Gym
        # scripts.inc: removeobject LOCALID_VIRIDIAN_GIOVANNI), vacating the tile;
        # were it a trainer that stays, the item would sit under a body forever. So
        # order each such item right after its trainer, and flag it to stand ON the
        # tile (the body is gone by then) instead of beside it.
        tpos = {(picked[o - 1]["map"], picked[o - 1]["x"], picked[o - 1]["y"]): o
                for o in order if picked[o - 1]["kind"] == "trainer"}
        for oi in list(order):
            n = picked[oi - 1]
            if n["kind"] not in ("item", "hidden"):
                continue
            toi = tpos.get((n["map"], n["x"], n["y"]))
            if toi is None or toi == oi:
                continue
            n["onVacatedTile"] = True
            order.remove(oi)
            order.insert(order.index(toi) + 1, oi)

        # a STRAIGHT_AFTER stop goes right behind the stop that sets it up
        for oi in list(order):
            prev = STRAIGHT_AFTER.get(picked[oi - 1].get("what"))
            at = next((o for o in order if picked[o - 1].get("what") == prev), None)
            if at is not None:
                order.remove(oi)
                order.insert(order.index(at) + 1, oi)

        # Seafoam Islands is one-directional until its currents are stilled: each
        # floor's boulder-push (slotted among that floor's items) must land before the
        # walk rides down to B3F/B4F (Articuno), or the current sweeps you back. The
        # cave descends 1F -> B1F -> B2F -> B3F, so the pushes already sit on floors
        # above B3F; this just repairs any push the TSP left after a B3F/B4F stop,
        # moving it to just before the first such stop (its floor items stay in place).
        for _ in range(3):
            deep = next((k for k, oi in enumerate(order)
                         if picked[oi - 1]["map"] in
                         ("SeafoamIslands_B3F", "SeafoamIslands_B4F")), None)
            if deep is None:
                break
            late = next((k for k in range(deep + 1, len(order))
                         if "boulders into the holes" in
                         str(picked[order[k] - 1].get("what", ""))), None)
            if late is None:
                break
            order.insert(deep, order.pop(late))

        order = [oi for oi in order if stage >= HELD_BACK.get(picked[oi - 1].get("what"), 0)]
        order = aide_order(order, picked, caught)
        for oi in order: caught |= aides.caught_at(picked[oi - 1], _SPECIES)

        def build_steps(ordr):
            stps, cur2, prev_idx, cst = [], pos, 0, 0
            # trainer-gated doors open only for fights already won, so each walked
            # segment is drawn against the doors' state at that moment -- a
            # pre-fight leg routes around a locked barrier, a post-fight one
            # through it (world.gated_barriers / _OPEN_GATES). Reset to "all open"
            # on the way out so the matrix and later stages are unaffected.
            fought = set(ROUTED_FOUGHT)
            # Victory Road's three barriers all open over one visit -- you push every
            # floor switch as you climb, and a drawn leg to any floor threads the lower
            # floors' barriers -- so grant the shared switch token for the whole stage
            # rather than per stop. Otherwise an item/trainer leg ordered before the
            # push stop would draw through a still-shut barrier and, with the boulders now
            # hard draw-walls, find no path at all (falling back to a straight line).
            if any(picked[oi - 1]["map"] in WD._VR_FLOORS for oi in ordr):
                fought.add(WD.VR_SWITCH_GATE)
            try:
                for oi in ordr:
                    n = picked[oi - 1]
                    tgt = tiles[oi - 1]
                    WD._OPEN_GATES = frozenset(fought)
                    kind = hop_kind[prev_idx][oi]
                    if kind:
                        # This leg is a shortcut, not a walk: land where the hop
                        # drops you, then draw the walk on from there body-aware
                        # (the cost BFS is body-blind and would cut through
                        # trainers). Teleport -> the Center nearest your DEPARTURE
                        # (last healed); Dig -> the cave's one mouth; Fly -> the
                        # Center nearest the target.
                        landing = (dig_land.get(prev_idx) if kind == "dig"
                                   else tele_land.get(prev_idx) if kind == "tele"
                                   else None)
                        path = WD.draw_path(landing, tgt, stage) if landing else None
                        if not path:
                            # digfly lands at the nearest EARLIER-stage Center (the
                            # restricted set its cost was priced against), so its drawn
                            # landing matches that cost -- not the all-Centers parent a
                            # plain Fly uses.
                            cpar = cparent_prior if kind == "digfly" else cparent
                            raw = WD.walk_back(cpar, tgt)
                            landing = raw[0] if raw else cur2
                            path = WD.draw_path(landing, tgt, stage) or WD.expand_spins(raw, stage)
                    else:
                        path = WD.draw_path(cur2, tgt, stage) or [cur2, tgt]
                        if n["what"] == "Choose your starter":
                            # out to the exit first; Oak walks you back to the lab
                            path = min((WD.draw_path(cur2, t, stage)
                                        + WD.draw_path(t, tgt, stage)[1:] for t in oak_exit()), key=len)
                    # A Mansion leg may thread the ~pressed switch-state variant maps.
                    # Keep the raw end (carrying the switch state) as the running
                    # position for the next leg, but strip the tag for the displayed
                    # and packed path, trim the trailing body tile on the base map, and
                    # surface where the statue gets pressed.
                    presses = _mansion_presses(path)
                    press_nt = _mansion_press_note(path)
                    ferry_nt = _ferry_note(path)
                    disp = [[WD.base_map(m), xx, yy] for m, xx, yy in path]
                    # an item on a vanished trainer's tile is picked up standing ON it
                    # (the body is gone post-fight), so don't trim that tile away
                    if not n.get("onVacatedTile"):
                        disp = stop_short(disp, n["map"], n["x"], n["y"])
                    trimmed = len(path) - len(disp)        # 0 or 1 (stop_short)
                    end = tuple(path[len(path) - 1 - trimmed]) if path else tgt
                    step = {"kind": n["kind"], "what": n["what"],
                            "map": n["map"], "at": [n["x"], n["y"]],
                            "walk": int(mat[prev_idx][oi]),
                            "path": [[m, x, y] for m, x, y in corners(disp)]}
                    if kind:
                        where = path[0][0] if path else True
                        # digfly lands like a Fly (at the Center nearest the target);
                        # it just reached open air by Escape-Roping out of the cave
                        # first, so it carries the Fly marker plus a digFly flag the
                        # legality guard reads to require a valid cave mouth, not a
                        # fly-origin departure tile.
                        marker = "fly" if kind == "digfly" else kind
                        step[{"fly": "fly", "tele": "teleport", "dig": "dig"}[marker]] = where
                        if kind == "digfly": step["digFly"] = True
                    if n.get("enc"): step["enc"] = n["enc"]
                    nt = STOP_NOTES.get((n["what"], n["map"]))
                    if kind == "dig":
                        # keep the word "Dig" in the note: straighten() reads it to
                        # leave the popped-out leg (and its neighbour) untouched
                        dn = (f"Use Dig (or an Escape Rope) — you pop straight out to "
                              f"{G.pretty_location(where)}, then walk on. Teach TM28 to "
                              f"anyone along for the ride; no fight wants it.")
                        nt = (nt + " " + dn) if nt else dn
                    elif kind == "digfly":
                        # out of the cave, then airborne: Escape-Rope pops you to the
                        # mouth (open air), from which you Fly on. (Keeps "Dig" in the
                        # note so straighten() leaves the hop's legs alone.)
                        dn = (f"Dig (or an Escape Rope) out of "
                              f"{G.pretty_location(cur2[0])}, then Fly to "
                              f"{G.pretty_location(where)} and go from there.")
                        nt = (nt + " " + dn) if nt else dn
                    if ferry_nt:
                        nt = (nt + " " + ferry_nt) if nt else ferry_nt
                    if press_nt:
                        nt = (nt + " " + press_nt) if nt else press_nt
                    if presses:
                        step["presses"] = [[x, y] for _, x, y in presses]
                    if nt: step["note"] = nt
                    bp = STOP_PATHS.get((n["what"], n["map"]))
                    if bp: step["boulderPaths"] = bp   # push trajectories to draw on the map
                    if n.get("underfoot"): step["underfoot"] = True
                    if n.get("renewable"): step["renewable"] = n["renewable"]
                    if n.get("hunt"): step["hunt"] = n["hunt"]
                    if n.get("huntHi"): step["huntHi"] = n["huntHi"]
                    if n.get("species"): step["species"] = n["species"]
                    # a scripted warp (Mr. Fuji) fires the instant you reach the
                    # stop: the walk drawn to it is real, but you continue from the
                    # warp's destination, not the tile you talked on. This stop is
                    # its stage's anchor, so it's always last -- the override only
                    # moves where the NEXT stage starts.
                    warp = n.get("warpTo")
                    if warp:
                        wt = WD.reach_tile((warp[0], warp[1], warp[2]), stage)
                        step["warpTo"] = [wt[0], wt[1], wt[2]]
                        nt2 = (f"Mr. Fuji warps you to his house in "
                               f"{G.pretty_location(warp[0])} and hands over the "
                               f"Poké Flute; the walk resumes there.")
                        step["note"] = (step.get("note") + " " + nt2) if step.get("note") else nt2
                    stps.append(step)
                    # the matrix priced the direct walk; add what a way around a tree or
                    # boulder takes (world._way_around)
                    straight = WD.draw_path(landing if kind else cur2, tgt, stage, direct=True)
                    extra = len(path) - len(straight) if straight else 0
                    if extra:
                        step["walk"] += extra
                        step["around"] = extra
                    cst += mat[prev_idx][oi] + extra
                    cur2, prev_idx = (WD.reach_tile((warp[0], warp[1], warp[2]), stage)
                                      if warp else end), oi
                    # reaching a stop opens its gate for the next leg: a trainer's
                    # barrier door on defeat, the Rocket Hideout elevator on the key
                    tok = gate_token(n)
                    if tok: fought.add(tok)
            finally:
                WD._OPEN_GATES = None
            return stps, cst, cur2

        # a hop that enters an unfought trainer's aggro forces that battle on
        # the spot: pull the trainer to just before the hop, to a fixpoint
        t2c = {v: k for k, v in R.trainer_tiles().items()}
        moved_pairs = set()
        for _ in range(12):
            steps, cost, cur = build_steps(order)
            fought_now = set(ROUTED_FOUGHT)
            move = None
            for si, (oi, step) in enumerate(zip(order, steps)):
                w = walked_tiles(step["path"])
                for name, atiles, pos0 in aggro_cones():
                    if name not in w or not (atiles & w[name]): continue
                    c = t2c.get((name, pos0[0], pos0[1]))
                    if not c or c in fought_now: continue
                    tj = next((k2 for k2 in order
                               if (picked[k2 - 1].get("enc") or "").endswith(":" + c)), None)
                    if tj is None or order.index(tj) <= si: continue
                    if (tj, si) in moved_pairs: continue
                    move = (tj, si); break
                if move: break
                n = picked[oi - 1]
                if n["kind"] == "trainer" and n.get("enc"):
                    fought_now.add(n["enc"].split(":")[-1])
            if not move: break
            moved_pairs.add(move)
            tj, si = move
            order.remove(tj); order.insert(si, tj)

        # The Route 22 rival is not a standing trainer but a coord-trigger scene
        # (addobject): a line of tiles across the Viridian mouth of Route 22 that fires
        # the battle the instant you step onto the route, before any Route 22/23 errand.
        # The aggro reorder above only sees sighted trainers, so it left the fight at
        # the TSP's cheapest slot -- last -- while the walk actually triggers it first.
        # Pull it ahead of the earliest stop whose path crosses its trigger line
        # (tiles read from the map, so it tracks both the early and late rival scenes).
        rival_oi = next((oi for oi in order
                         if "RIVAL_ROUTE22" in (picked[oi - 1].get("enc") or "")), None)
        if rival_oi is not None:
            trig = {(c.get("x"), c.get("y"))
                    for c in R.maps().get("Route22", {}).get("coord_events", [])
                    if "Rival" in (c.get("script") or "")}
            steps, _c, _cur = build_steps(order)
            cross = None
            for si, (oi, step) in enumerate(zip(order, steps)):
                if oi == rival_oi:
                    break
                if trig & walked_tiles(step["path"]).get("Route22", set()):
                    cross = si
                    break
            if cross is not None and order.index(rival_oi) > cross:
                order.insert(cross, order.pop(order.index(rival_oi)))

        steps, cost, cur = build_steps(order)
        cost += insert_heal(steps, stage, pos, fought_since_heal, ROUTED_FOUGHT)
        cost += insert_boss_heal(steps, stage, pos)
        # Dig / Escape Rope is priced into the distance matrix above (a hop from
        # inside a single-entrance cave to its mouth), so it needs no post-pass.
        # order is now final and aggro-clean; straighten stand tiles where it's
        # shorter and still clears every unfought sight line
        cost -= straighten(steps, stage, pos, ROUTED_FOUGHT)
        for s in steps:
            s.pop("around", None)
            if _passes_heal(s): fought_since_heal = False
            if s["kind"] in ("trainer", "catch"): fought_since_heal = True
        route.append({"stage": stage, "steps": steps,
                      "stepTotal": int(cost),
                      # this stage's walk is cut shorter by a Teleport hop, so the
                      # recommended party must carry a Teleport user (handled like
                      # an HM in sections.py). Fly hops don't need a carrier -- HM02
                      # is a field move any mon can hold from its own item.
                      "teleport": any(s.get("teleport") for s in steps),
                      "startsAt": [pos[0], pos[1], pos[2]],
                      "endsAt": [cur[0], cur[1], cur[2]]})
        total += cost
        pos = cur
        for n in picked:
            tok = gate_token(n)      # keep gates open in later stages (the lift too)
            if tok: ROUTED_FOUGHT.add(tok)
        done = {id(n) for n in picked if stage >= HELD_BACK.get(n.get("what"), 0)}
        pending = [n for n in pending if id(n) not in done]
        WD.reset_draw_cache()   # this stage's drawn legs won't recur (stage in key)
        if verbose:
            st = P.STAGE_BY_ID.get(stage, {})
            kinds = collections.Counter(n["kind"] for n in picked)
            print(f"  [{stage:2}] {st.get('name','?')[:34]:36} "
                  f"{int(cost):6} steps  "
                  f"{kinds.get('trainer',0):3} fights "
                  f"{kinds.get('item',0):3} items "
                  f"{kinds.get('hidden',0):3} hidden "
                  f"{kinds.get('catch',0):2} catch "
                  f"{kinds.get('event',0):2} events", flush=True)

    leftovers = [(n["kind"], n["what"], n["map"]) for n in pending]
    return {"stages": route, "stepTotal": int(total), "left": leftovers}

TELEPORT_USER = "Abra"       # knows it from Lv 1 (sAbraLevelUpLearnset), wild on Route 24 in both versions

def _clears(path, fought, cones, t2c):
    """No walked tile is in the sight (or on the body) of a trainer not yet beaten."""
    w = walked_tiles(path)
    return not any(name in w and atiles & w[name] and (c := t2c.get((name, *pos0))) and c not in fought
                   for name, atiles, pos0 in cones)

def teleport_back(route):
    """The walk back to the Center you last healed at, made by Teleport where that is
    quicker, in place: from the catch of an Abra until Fly. It lands at the last Center
    healed at and no other (SetWarpDestinationToLastHealLocation, src/overworld.c), so only
    a heal stop at the Center of the heal stop before it qualifies, with no other Center
    passed in between: the page may have the player heal at one. It leaves from the open
    air (Overworld_MapTypeAllowsTeleportAndFly). The pickups on the way back are made on
    the way out where that costs less than walking on for them. The heal then ends its own
    section, whose party has the Abra: the next one's is only taken out of the PC there.
    -> steps saved."""
    cones, t2c, saved = aggro_cones(), {v: k for k, v in R.trainer_tiles().items()}, 0
    const = lambda s: (s.get("enc") or "").split(":")[-1] if s["kind"] == "trainer" else None
    legs = lambda p: [[m, x, y] for m, x, y in corners(p)]
    for si in range(1, len(route)):
        prev, here = route[si - 1], route[si]
        stage, steps = prev["stage"], prev["steps"]
        if not (TELEPORT_STAGE <= stage and here["stage"] < P.HM_STAGE["FLY"]): continue
        heal = here["steps"][0]
        start = next((k for k, s in enumerate(steps) if s["kind"] == "heal" and s["map"] == heal["map"]), None)
        got = next((k for k, s in enumerate(steps) if TELEPORT_USER in str(s.get("what")) and s["kind"] == "catch"), None)
        if heal["kind"] != "heal" or start is None or got is None: continue
        # (every other town's Center counts, wherever the walk past it ends; a flight or a Dig too)
        away = lambda s: {**s, "path": [p for p in s["path"] if p[0] != heal["map"]]}
        if any(_passes_heal(away(s)) for s in steps[start + 1:]): continue
        last = max(k for k, s in enumerate(steps) if s["kind"] not in ("item", "hidden"))
        if last <= got: continue
        opened = {tok for st in route[:si - 1] for s in st["steps"]
                  if (tok := gate_token({**s, "x": s["at"][0], "y": s["at"][1]}))}
        before = {const(s) for st in route[:si - 1] for s in st["steps"]}
        hop = lambda s: any(s.get(k) for k in ("fly", "teleport", "dig"))
        if any(hop(s) for s in steps[last + 1:]): continue
        def fill(kept, back):
            """The stage's stops with each of `back` where it lengthens the walk least, never
            before a hop: that stop's walk is drawn from where the hop lands."""
            out = [dict(s) for s in kept]
            for s in back:
                target = (s["path"][-1][0], *s["path"][-1][1:])
                best = None
                for k in range(got + 1, len(out) + 1):
                    a, nxt = tuple(out[k - 1]["path"][-1]), out[k] if k < len(out) else None
                    if nxt and hop(nxt): continue
                    p1 = draw_gated(a, target, stage, gates_before(out, k, opened))
                    p2 = nxt and draw_gated(target, tuple(nxt["path"][-1]), stage, gates_before(out, k, opened))
                    if not p1 or nxt and not p2: continue
                    fought = before | {const(x) for x in out[:k]}
                    if not _clears(p1, fought, cones, t2c) or p2 and not _clears(p2, fought | {const(nxt)}, cones, t2c): continue
                    more = len(p1) - 1 + (len(p2) - 1 - nxt["walk"] if nxt else 0)
                    if best is None or more < best[0]: best = (more, k, p1, p2)
                if best is None: return None
                _m, k, p1, p2 = best
                if p2: out[k].update(path=legs(p2), walk=len(p2) - 1)
                out.insert(k, {**s, "path": legs(p1), "walk": len(p1) - 1})
            return out
        walk = lambda xs: sum(s["walk"] for s in xs)
        new = fill(steps[:last + 1], steps[last + 1:])
        if not new: continue
        end = new[-1]["path"][-1]
        # out of a building first: its door is the nearest open air
        out_of = 0 if WD.is_outdoors(end[0]) else WD.fly_launch_cost(tuple(end), stage)
        door = [heal["map"], *heal["at"]]
        gain = walk(steps) + heal["walk"] - walk(new) - out_of - TELEPORT_COST
        if out_of >= INF or gain <= 0: continue
        new.append({**heal, "walk": int(out_of) + TELEPORT_COST, "path": [door], "teleport": heal["map"],
                    "note": f"Step outside and use Teleport with {TELEPORT_USER}: it takes you to the Center you last healed at."
                            if out_of else f"Use Teleport with {TELEPORT_USER}: it takes you to the Center you last healed at."})
        prev.update(steps=new, stepTotal=walk(new), teleport=True, endsAt=door)
        here.update(steps=here["steps"][1:], startsAt=door)
        here["stepTotal"] -= heal["walk"]
        saved += gain
        print(f"  Teleport back to {heal['map']} at the end of section {stage}: {gain} steps saved")
    return saved

# The Berry Forest is an outdoor map, so its scripts set the way out themselves
# (setescapewarp, data/maps/ThreeIsland_BerryForest/scripts.inc)
SCRIPTED_ESCAPE = {"ThreeIsland_BerryForest": ("ThreeIsland_BondBridge", 12, 6)}
_GAME_OUTDOORS = {"MAP_TYPE_ROUTE", "MAP_TYPE_TOWN", "MAP_TYPE_CITY", "MAP_TYPE_OCEAN_ROUTE"}   # IsMapTypeOutdoors

def escape_warp(path, last):
    """Where Dig or an Escape Rope comes out after walking `path`: before the last door that
    led in from the open air, whatever caves and floors followed (UpdateEscapeWarp,
    src/overworld.c). `last` is the answer before this walk."""
    out = lambda m: R.maps()[m]["map_type"] in _GAME_OUTDOORS
    for i, (a, b) in enumerate(zip(path, path[1:])):
        if b[0] in SCRIPTED_ESCAPE and a[0] != b[0]: last = SCRIPTED_ESCAPE[b[0]]
        elif a[0] != b[0] and out(a[0]) and not out(b[0]) and a[0] != "ViridianForest":
            m, x, y = a
            south = i and path[i - 1][0] == m and path[i - 1][2] < y      # walked in facing down
            if (x, y) in WD.grid(m).warp_tiles and not south: y += 1
            last = (m, x, y)
    return last

def dig_out(route):
    """Dig or an Escape Rope for every walk out of a cave or building it shortens, in place:
    the order of the stops stays. solve() prices only a cave with one door, since where the
    others drop you hangs on the way in; on the finished route that is known. It also sets
    down each hop solve() made at the door really come in by. -> steps saved."""
    cones, t2c, saved = aggro_cones(), {v: k for k, v in R.trainer_tiles().items()}, 0
    legs = lambda p: [[m, x, y] for m, x, y in corners(p)]
    opened, fought, here, last = set(), set(), None, None
    ropes = 0
    for st in route:
        stage, steps = st["stage"], st["steps"]
        for k, s in enumerate(steps):
            path, had = s["path"], s.get("dig")
            if (stage >= DIG_STAGE and path and here and last and not (s.get("fly") or s.get("teleport") or s.get("digFly"))
                    and not s.get("boulderPaths") and R.maps()[here[0]].get("allow_escaping")):
                gates, goal = gates_before(steps, k, opened), tuple(path[-1])
                # a Mansion walk hangs on its switches, which a stored path no longer shows
                fixed = goal[0] in WD.MANSION_FLOORS or bool(s.get("presses"))
                p = draw_gated(tuple(last), goal, stage, gates)
                foot = draw_gated(here, goal, stage, gates) if had and here[0] not in WD.MANSION_FLOORS else None
                walk = len(foot) - 1 if foot and _clears(foot, fought, cones, t2c) else INF if had else s["walk"]
                if had and goal[0] in WD.MANSION_FLOORS:
                    # drawn through its switches already: it only sets off at the door's step
                    if tuple(path[0]) != tuple(last) and path[0][0] == last[0]:
                        s.update(path=[list(last)] + path, walk=s["walk"] + 1); saved -= 1
                elif p and not fixed and _clears(p, fought | {(s.get("enc") or "").split(":")[-1]}, cones, t2c) \
                        and len(p) - 1 + DIG_COST < walk:
                    saved += s["walk"] - (len(p) - 1 + DIG_COST)
                    s.update(path=legs(p), walk=len(p) - 1 + DIG_COST, dig=last[0])
                elif had and foot and walk < INF:
                    saved += s["walk"] - walk
                    s.update(path=legs(foot), walk=walk); del s["dig"]
            if s.get("dig") and tuple(s["path"][0]) != tuple(last or ()):
                raise RuntimeError(f"stage {stage}: no safe walk to {s['what']} from where Dig comes out, {last}")
            if had or s.get("dig") or s.get("digFly"):
                note = re.sub(r"\s*Use Dig \(or an Escape Rope\) — you pop straight out to .*?no fight wants it\.", "", s.get("note") or "")
                if s.get("dig"):
                    how = (f"Use an Escape Rope (you have {ropes} left from the way here; Dig does the same)" if ropes else
                           "Use Dig (TM28, from Cerulean's Rocket grunt, on anyone along), or an Escape Rope (¥550 at a Poké Mart)")
                    note = f"{how}: you come out in {G.pretty_location(s['dig'])}, then walk on. {note}".strip()
                if s.get("dig") or s.get("digFly"): ropes = max(0, ropes - 1)
                if note: s["note"] = note
                else: s.pop("note", None)
            if s["kind"] in ("item", "hidden") and s["what"] == "Escape Rope": ropes += 1
            if s["kind"] == "trainer": fought.add((s.get("enc") or "").split(":")[-1])
            last = escape_warp(s["path"], last)
            # Mr. Fuji takes the player from the top of his Tower to his house (warpTo)
            if s["path"]: here = tuple(s.get("warpTo") or s["path"][-1])
        st["stepTotal"] = sum(s["walk"] for s in steps)
        for s in steps:
            tok = gate_token({**s, "x": s["at"][0], "y": s["at"][1]})
            if tok: opened.add(tok)
    return saved

def main():
    print("routing the whole game...", flush=True)
    out = solve()
    dug = int(dig_out(out["stages"]))
    print(f"  Dig and Escape Ropes, from the door last come in by: {dug} steps saved")
    out["stepTotal"] -= dug
    out["stepTotal"] -= int(teleport_back(out["stages"]))
    out["renewables"] = ambient_renewables()
    with open(f"{OUT}/route.json", "w") as f:
        json.dump(out, f)
    print(f"\n  whole game: {out['stepTotal']} steps")
    if out["left"]:
        print(f"  unreachable ({len(out['left'])}):")
        for k, w, m in out["left"][:15]:
            print(f"    {k:8} {w:28} {m}")

if __name__ == "__main__":
    main()
