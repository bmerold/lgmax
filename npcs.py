"""Who stands on each map, and from when to when: every person and Pokémon the game places
(map.json object_events), not only those the route stops at (render_maps.py draws them).

An object with a hide flag is on its map while the flag is unset. A new game sets most of the
"not here yet" ones (EventScript_ResetAllMapFlags, data/event_scripts.s); the scripts change
them as the story goes: setflag, clearflag, and removeobject, which sets the flag of the object
it takes away (RemoveObjectEventByLocalIdAndMap, src/event_object_movement.c). Each change is
put at the route stop whose script makes it.
"""
import collections
import functools
import glob
import json
import re
import render_maps as M
import route_order as R

# Not people: an item ball, and what an HM clears (drawn where the route needs them)
THINGS = ("ITEM_BALL", "CUT_TREE", "ROCK_SMASH", "PUSHABLE", "BOULDER")


@functools.lru_cache(maxsize=1)
def scripts():
    """{label: [line, ...]} of every map's and shared script; a label runs on into the next
    unless its last line ends it."""
    out, files = {}, sorted(glob.glob(f"{R.REPO}/data/maps/*/scripts.inc") + glob.glob(f"{R.REPO}/data/scripts/*.inc"))
    for f in files + [f"{R.REPO}/data/event_scripts.s"]:
        label = None
        for line in open(f, encoding="utf-8", errors="replace"):
            line = line.split("@")[0].strip()
            if m := re.match(r"(\w+)::?$", line):
                if label and not (out[label] and re.match(r"(end|return|goto|step_end|\.2byte 0)\b", out[label][-1])): out[label].append(f"goto {m[1]}")
                label = m[1]; out[label] = []
            elif label and line: out[label].append(line)
    return out


@functools.lru_cache(maxsize=1)
def start_flags():
    """The flags a new game begins with."""
    return frozenset(re.findall(r"setflag (\w+)", "\n".join(scripts()["EventScript_ResetAllMapFlags"])))


@functools.lru_cache(maxsize=1)
def _named():
    """{label: the labels its lines name}."""
    all_ = scripts()
    return {l: {w for line in lines for w in re.findall(r"\w+", line) if w in all_} for l, lines in all_.items()}


@functools.lru_cache(maxsize=None)
def reached(entry):
    """Every label a script can get to."""
    seen, todo = set(), [entry]
    while todo:
        l = todo.pop()
        if l in seen: continue
        seen.add(l); todo += _named()[l]
    return seen


@functools.lru_cache(maxsize=None)
def _placed(mp):
    """A map's objects as map.json has them: route_order.maps() seats a few where their stop
    finds them (SCRIPT_SEATS), and Daisy leaves the table once the Town Map is handed over."""
    return json.load(open(f"{R.REPO}/data/maps/{mp}/map.json"))["object_events"]


def _local_id(i, o): return str(o.get("local_id") or i + 1)


@functools.lru_cache(maxsize=1)
def _entries():
    """{label: {(map, tile or None)}}: whose scripts get to it, the tile of an object, trigger or
    sign, None for the map's own scripts."""
    out = collections.defaultdict(set)
    for m, mj in R.maps().items():
        starts = [(e.get("script"), (e["x"], e["y"])) for k in ("object_events", "coord_events", "bg_events") for e in mj.get(k) or []]
        for s, xy in starts + [(f"{m}_MapScripts", None)]:
            for label in reached(s) if s in scripts() else (): out[label].add((m, xy))
    return out


@functools.lru_cache(maxsize=1)
def changes():
    """{flag: [(set?, map, tile or None)]}: every script that hides (sets) or shows an object. A
    script that does both to one flag leaves things as they were (Pewter's guides walk the player
    off and are back in their place), so it is left out."""
    out = collections.defaultdict(list)
    for label, lines in scripts().items():
        if label == "EventScript_ResetAllMapFlags": continue
        here = collections.defaultdict(set)      # flag -> {(set?, map, tile)}
        for line in lines:
            if m := re.match(r"(setflag|clearflag) (FLAG_\w+)", line):
                here[m[2]] |= {(m[1] == "setflag", *e) for e in _entries()[label]}
            elif m := re.match(r"removeobject (\w+)", line):
                for mp, xy in _entries()[label]:
                    for i, o in enumerate(R.maps()[mp].get("object_events", [])):
                        it = (o.get("x"), o.get("y")) == xy if m[1] == "VAR_LAST_TALKED" else _local_id(i, o) == m[1]
                        if it and o.get("flag", "0") != "0": here[o["flag"]].add((True, mp, xy))
        for flag, how in here.items():
            if len({h for h, *_ in how}) == 1: out[flag] += sorted(how, key=str)
    return out


# Seen only while a scene plays, or not on the route: the pin of a scene's own stop shows them.
SCENES = {
    "FLAG_HIDE_OAK_IN_PALLET_TOWN": "walks up as the player leaves town (PalletTown_EventScript_OakTrigger)",
    "FLAG_HIDE_CERULEAN_RIVAL": "walks in for his battle (CeruleanCity_EventScript_Rival)",
    "FLAG_HIDE_ROUTE_22_RIVAL": "walks in for his battles (Route22_EventScript_EarlyRival, LateRival)",
    "FLAG_HIDE_SS_ANNE_RIVAL": "walks in for his battle (SSAnne_2F_Corridor_EventScript_RivalTrigger)",
    "FLAG_HIDE_CINNABAR_BILL": "meets the player outside the Gym and sails with them (CinnabarIsland_EventScript_SailToOneIsland)",
    "FLAG_HIDE_CINNABAR_SEAGALLOP": "the ferry of that scene",
    "FLAG_HIDE_ONE_ISLAND_BILL": "leads the way from the harbor (OneIsland_EventScript_EnterOneIslandFirstTime)",
    "FLAG_HIDE_THREE_ISLAND_LONE_BIKER": "stands in for the gang in its scene (ThreeIsland_EventScript_BattleBikersScene)",
    "FLAG_HIDE_OAK_IN_CHAMP_ROOM": "comes in once the Champion is beaten",
    "FLAG_HIDE_CREDITS_OAK": "the credits", "FLAG_HIDE_CREDITS_RIVAL": "the credits",
    "FLAG_HIDE_POSTGAME_GOSSIPERS": "after the League (EventScript_SetDefeatedEliteFourFlagsVars)",
    "FLAG_HIDE_RESORT_GORGEOUS_SELPHY": "after the League, once found in Lost Cave",
    "FLAG_HIDE_TWO_ISLAND_WOMAN": "comes to the shop only if its clerk was spoken to before Lostelle is found "
                                  "(TwoIsland_EventScript_SetShopStateAfterLostelleRescue), which no stop does",
    "FLAG_HIDE_TWO_ISLAND_BEAUTY": "after the League (TwoIsland_EventScript_SetShopStateAfterChampion)",
    "FLAG_HIDE_TWO_ISLAND_POKE_MANIAC": "after the League (TwoIsland_EventScript_SetShopStateAfterHoennLink)",
}

# The changes no stop's own script makes: flag -> {shown or hidden: the stop that brings it}.
# A stop is (map, start of its name), the last such one, or ("reaches", map, after stop): the
# first stop after another whose walk is on that map, or ("start",): before the first. None: no stop of the route, though one is
# where the script that does it starts.
BY_STORY = {
    # he lets the player by once Celio has the Sapphire, after the League, not at the errand
    # before it (OneIsland_PokemonCenter_1F_EventScript_GiveCelioSapphire)
    "FLAG_HIDE_CERULEAN_CAVE_GUARD": {"hidden": None},
    # he leads the player in from the edge of town, before the first stop (PalletTown_EventScript_OakTrigger)
    "FLAG_HIDE_OAK_IN_HIS_LAB": {"shown": ("start",)},
    "FLAG_HIDE_BILL_HUMAN_SEA_COTTAGE": {"shown": ("Route25_SeaCottage", "")},
    # the aide runs after the player on the way out to Route 3 and goes
    "FLAG_HIDE_PEWTER_CITY_RUNNING_SHOES_GUY": {"hidden": ("reaches", "Route3", ("PewterCity_Gym", "Leader Brock"))},
    # the ship sails as the player leaves it with HM01 (SSAnne_Exterior_ExitSSAnne)
    "FLAG_HIDE_SS_ANNE": {"hidden": ("reaches", "VermilionCity", ("SSAnne_CaptainsOffice", "HM01"))},
    # beaten Giovanni leaves with everyone (SilphCo_11F_EventScript_BattleGiovanni)
    "FLAG_HIDE_SAFFRON_ROCKETS": {"hidden": ("SilphCo_11F", "Boss Giovanni")},
    "FLAG_HIDE_SILPH_ROCKETS": {"hidden": ("SilphCo_11F", "Boss Giovanni")},
    "FLAG_HIDE_SAFFRON_CIVILIANS": {"shown": ("SilphCo_11F", "Boss Giovanni")},
    # he goes home with Celio's errand given (OneIsland_PokemonCenter_1F_EventScript_LeaveOneIslandScene)
    "FLAG_HIDE_ONE_ISLAND_POKECENTER_BILL": {"hidden": ("OneIsland_PokemonCenter_1F", "Help Celio")},
    # both leave once the second is beaten (MtEmber_Exterior_EventScript_DefeatedBothGrunts)
    "FLAG_HIDE_MT_EMBER_EXTERIOR_ROCKETS": {"hidden": ("MtEmber_Exterior", "Team Rocket Grunt")},
    "FLAG_HIDE_THREE_ISLAND_BIKERS": {"hidden": ("ThreeIsland", "Cue Ball Paxton")},
    # gone the next time the town loads after Lostelle is found (ThreeIsland_OnTransition)
    "FLAG_HIDE_THREE_ISLAND_ANTIBIKERS": {"hidden": ("ThreeIsland_BerryForest", "Rescue Lostelle")},
}

_TICKET, _PARCEL = ("Route25_SeaCottage", ""), ("PalletTown_ProfessorOaksLab", "Deliver the Parcel")
_CATCHING = ("reaches", "Route2", _PARCEL)
_FUJI, _STARTER = ("PokemonTower_7F", "Pok\u00e9 Flute"), ("PalletTown_ProfessorOaksLab", "Choose your starter")
# Whom a map's own script stands elsewhere as it loads (setobjectxyperm):
# (map, local id) -> [(x, y, the way they face or None, the stop it ends with)], in order; after
# the last they are where map.json has them.
MOVED = {
    ("CeruleanCity", "LOCALID_CERULEAN_POLICEMAN"): [(30, 12, None, _TICKET)],     # until the S.S. Ticket
    ("CeruleanCity", "LOCALID_CERULEAN_SLOWBRO"): [(26, 31, None, _TICKET)],
    ("CeruleanCity", "LOCALID_CERULEAN_LASS"): [(27, 31, None, _TICKET)],
    ("SaffronCity", "LOCALID_SAFFRON_DOOR_GUARD_GRUNT"): [(33, 31, None, _FUJI)],  # at Silph Co.'s door until Mr. Fuji is free
    ("PalletTown_RivalsHouse", "LOCALID_DAISY"): [(5, 4, "right", ("PalletTown_RivalsHouse", "Town Map"))],
    # in front of the sign until the player has a Pokémon, then in the way out to Route 1 to show
    # them the sign (PalletTown_EventScript_MoveSignLadyToRouteEntrance), and done with it after
    ("PalletTown", "LOCALID_PALLET_SIGN_LADY"): [(5, 15, "up", _STARTER), (12, 2, "down", ("reaches", "Route1", _STARTER))],
    # lying in the road until the Parcel is delivered, then beside it, teaching whoever passes
    # to catch (ViridianCity_EventScript_TutorialTriggerLeft)
    ("ViridianCity", "LOCALID_TUTORIAL_MAN"): [(21, 11, "down", _PARCEL), (21, 8, "down", _CATCHING)],
    ("OneIsland_PokemonCenter_1F", "LOCALID_CELIO"): [(15, 6, "up", ("OneIsland_PokemonCenter_1F", "Help Celio"))],
    ("OneIsland_PokemonCenter_1F", "LOCALID_ONE_ISLAND_POKEMON_CENTER_BILL"): [(9, 8, "up", ("OneIsland_PokemonCenter_1F", "Help Celio"))],
}
# Drawn by a variable (OBJ_EVENT_GFX_VAR_*), as the map's script sets it. The old man is
# lying down for the first of his places.
GFX = {("ViridianCity", "LOCALID_TUTORIAL_MAN"): ["OBJ_EVENT_GFX_OLD_MAN_LYING_DOWN", "OBJ_EVENT_GFX_OLD_MAN_1"]}


class Story:
    """The route's stops, to put a change at one."""

    def __init__(self, route):
        self.steps = [(st["stage"], s) for st in route["stages"] for s in st["steps"]]

    def at(self, spec):
        """The index of the stop a BY_STORY or MOVED entry means, -1 for the start."""
        if spec == ("start",): return -1
        if spec[0] == "reaches":
            after = self.at(spec[2])
            return next(n for n, (_, s) in enumerate(self.steps) if n > after and any(p[0] == spec[1] for p in s["path"]))
        return max(n for n, (_, s) in enumerate(self.steps) if s["map"] == spec[0] and s["what"].startswith(spec[1]))

    def made(self, flag, hidden):
        """The first stop whose own script sets (`hidden`) or clears the flag, or None. (Not the
        hidden item under somebody's feet: Mr. Fuji stands on a Soothe Bell.)"""
        by, way = BY_STORY.get(flag, {}), "hidden" if hidden else "shown"
        if way in by: return by[way] and self.at(by[way])
        tiles = {(mp, *xy) for h, mp, xy in changes().get(flag, ()) if h == hidden and xy}
        return next((n for n, (_, s) in enumerate(self.steps) if (s["map"], *s["at"]) in tiles and s["kind"] != "hidden"), None)

    def shown(self, flag):
        """(index of the stop it is there from, or None: from the start; the one it is gone
        after, or None), or False where it is never simply standing there."""
        if flag in SCENES: return False
        start = self.made(flag, False) if flag in start_flags() else None
        if flag in start_flags() and start is None: return False
        if start == -1: start = None
        end = self.made(flag, True)
        return start, end if end is None or start is None or end > start else None

    def name(self, n):
        """How the page finds stop `n` in any run: [stage, name, map, x, y], 0 for none."""
        if n is None: return 0
        stage, s = self.steps[n]
        return [stage, s["what"], s["map"], *s["at"]]


def people(route, maps):
    """{map: [(graphics id, facing, x, y, from, until)]}: each place somebody stands, there once
    the stop `from` is done and until `until` is (Story.name)."""
    story, out = Story(route), collections.defaultdict(list)
    for mp, g, face, x, y, since, until, *_ in _places(story, maps): out[mp].append((g, face, x, y, story.name(since), story.name(until)))
    return dict(out)


def in_the_way(route, maps):
    """What map.json alone gets wrong about who stands in the way, for a walk: ({map: [(tile,
    from, until)]} of the places a script puts somebody, or the story brings or takes away
    somebody who is no trainer, {(map, x, y): the stop that takes away for good whoever is
    there}); stops by their index."""
    put, left = collections.defaultdict(list), {}
    for mp, _, _, x, y, since, until, moved, wall in _places(Story(route), maps):
        if moved or wall: put[mp].append(((mp, x, y), since, until))
        if until is not None and not moved: left[(mp, x, y)] = until
    return dict(put), left


def _places(story, maps):
    """(map, graphics id, facing, x, y, index of the stop they are there from, of the one they are
    gone after, whether a script put them there, whether they are there for part of the story,
    stand still and are no trainer) of each place somebody stands."""
    for mp in maps:
        for i, o in enumerate(R.maps().get(mp, {}).get("object_events", [])):
            gfx, who = o.get("graphics_id", ""), (mp, _local_id(i, o))
            if o.get("type") == "clone" or any(t in gfx for t in THINGS) or "INVISIBLE" in o.get("movement_type", ""): continue
            there = story.shown(o["flag"]) if o.get("flag", "0") != "0" else (None, None)
            if there is False: continue
            since, until = there
            wall = (there != (None, None) and o.get("trainer_type", "TRAINER_TYPE_NONE") == "TRAINER_TYPE_NONE"
                    and not {"WANDER", "WALK", "RUN"} & set(o.get("movement_type", "").split("_")))
            if gfx.startswith("OBJ_EVENT_GFX_VAR") and who not in GFX: continue      # Fuchsia's fossil Pokémon, the one not picked
            places = [(x, y, face, story.at(end) if end else None) for x, y, face, end in MOVED.get(who, ())]
            if not places or places[-1][3] is not None:
                at = _placed(mp)[i] if places else o
                places.append((at["x"], at["y"], None, None))
            # the same place under both: nothing to tell apart
            if who not in GFX and len({(x, y, face or M.facing_of(o.get("movement_type"))) for x, y, face, _ in places}) == 1: places = places[-1:]
            for k, (x, y, face, end) in enumerate(places):
                g = GFX[who][min(k, len(GFX[who]) - 1)] if who in GFX else gfx
                last = min((n for n in (end, until) if n is not None), default=None)
                if since is None or last is None or since < last:
                    yield mp, g, face or M.facing_of(o.get("movement_type")), x, y, since, last, end is not None, wall
                since = end if since is None or (end is not None and end > since) else since
                if until is not None and since is not None and since >= until: break
