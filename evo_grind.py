"""A grind plan for each level-up Pokedex evolution the guide asks for: which form to
raise, where, how (alone, or lead with it and switch to a partner), where to heal and
how long it takes with the walk there and back.

For the maximalist parties it is an annotation made after the solve (compact.py calls
`plans` per run): it reads the solved sections, never changes a party, a level or a bill,
and the solver's own training prices (training_cost.py over data/training_<v>.json) stay
as they are. A core six's levels are counted from the experience it earns, and the partner
earns half of every fight here, so its run makes each plan as the walk comes to it
(core.dex_grinds, through the same `Raiser`), credits the partner and keeps the plan in the
section (`evoGrinds`), which `plans` then shows as it is.

The grind simulator (training.py) prices one Pokemon fighting alone at the point in the
story its level suggests. A Pokedex evolution is raised at a known point with a known
party, and two facts of the game change the answer there:

  * A wild Pokemon knows the last four level-up moves at or below its level
    (GiveBoxMonInitialMoveset, src/pokemon.c). Kakuna's and Metapod's learnsets are
    Harden alone (src/data/pokemon/level_up_learnsets.h), so one caught wild can't win a
    fight; one raised from Weedle or Caterpie keeps Poison Sting or Tackle.
  * Experience is split evenly between the Pokemon sent out against the one that
    fainted, fainted ones left out (Cmd_getexp, src/battle_script_commands.c:
    `*exp = SAFE_DIV(calculatedExp, viaSentIn)`, at least 1). So a Pokemon that leads
    and is switched out at once earns half of every fight its partner wins, and takes
    no hit doing it: a switch is made before any move (the action order in
    src/battle_main.c), except against Pursuit and the trapping abilities below.

Each level is priced per wild area with both methods, in the simulator's own seconds
(training.find_seconds, SEC_PER_TURN, SEC_PER_FIGHT, HEAL_SEC), and the cheapest chain
of areas is kept, each area costing the walk from the section's start and back.
"""
import functools, json, math, os, re
import engine as E
import progression as P
import constraints as C
import optimize as O
import training as T
import training_cost as TC
import world as WD
import build_graph as G

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SOLO, SWITCH = 0, 1
# The foe abilities that refuse a switch (the same three tests as running, src/battle_main.c
# and src/battle_script_commands.c Cmd_jumpifcantswitch): Shadow Tag always, Arena Trap
# unless the Pokemon is a Flying type or has Levitate, Magnet Pull for a Steel type.
TRAPS = ("SHADOW_TAG", "ARENA_TRAP", "MAGNET_PULL")
# Pursuit hits the Pokemon being withdrawn, at double power (Cmd_jumpifnopursuitswitchdmg,
# src/battle_script_commands.c): the one move that can faint a switched-out lead, and a
# fainted Pokemon earns nothing.
PURSUIT = "MOVE_PURSUIT"
# the anchor tile of an area by how its Pokemon are met (world.encounter_anchor)
ANCHOR_MODE = {"surfing": "water", "old rod": "shore", "good rod": "shore", "super rod": "shore"}


# ------------------------------------------------------------------ the Pokemon raised
def _level_evo(form):
    """(evolved form, level) of this form's level-up evolution under the timing plan, or None."""
    for ev in E.EVOS.get(form, []):
        if ev.get("method") == "LEVEL" and isinstance(ev.get("param"), int):
            return ev["to"], P.evolve_level(form, ev["to"], ev["param"])
    return None


@functools.lru_cache(maxsize=None)
def grown(base, got_level, level):
    """(form, level-up moves known) of a Pokemon held as `base` at `got_level` once it is
    `level`: the wild moveset (engine.default_moveset), then each level's move learnt in
    battle (MonTryLearningNewMove) before the evolution that level brings, whose form
    learns its own move for the level after it (src/evolution_scene.c). A LEVEL evolution
    is tried only on gaining a level, so one caught past it evolves at the next. Every
    move is kept: which four stay is the player's call, and the plan only needs the
    attacks."""
    form, moves = base, list(E.default_moveset(base, got_level))
    for lv in range(got_level + 1, level + 1):
        moves += [mv for l, mv in E.LEVELUP.get(form, []) if l == lv]
        evo = _level_evo(form)
        if evo and evo[1] <= lv and evo[0] in E.SPECIES:
            form = evo[0]
            moves += [mv for l, mv in E.LEVELUP.get(form, []) if l == lv]
    return form, tuple(dict.fromkeys(moves))


def attacks(moves):
    """The moves a Pokemon can win a wild fight with: damaging, and not one that faints it
    (a fainted Pokemon earns nothing, Cmd_getexp)."""
    return [mv for mv in moves if E.MOVES[mv]["power"] > 0 and E.MOVES[mv]["effect"] != "EXPLOSION"]


# ------------------------------------------------------------------ one fighter, one area
def _stint(sweep, opps, free_hit):
    """(fights before a heal, the move used most) for the Pokemon that does the fighting,
    from its sweep of the area (optimize._weighted_sweep), or None where it can't stay.
    The same reckoning as training._score_sweep: it heals once its HP would not cover the
    worst fight, or a move runs out of PP. `free_hit`: the foe attacks once more per
    fight, the turn the partner comes in."""
    per = sweep["perOpponent"]
    taken = [p["takenHere"] + (p["threatAvg"] if free_hit else 0) for p in per]
    avg = sum(w * t for (_m, w), t in zip(opps, taken))
    if avg >= sweep["hp"]:
        return None
    by_hp = (sweep["hp"] - max(taken)) / avg if avg > 0 else float("inf")
    usage = {}
    for (_m, w), p in zip(opps, per):
        usage[p["moveConst"]] = usage.get(p["moveConst"], 0.0) + w * p["turns"]
    by_pp = min(E.MOVES[mv]["pp"] / u for mv, u in usage.items() if u > 0)
    fights = min(T.SUSTAIN_CAP, int(min(by_hp, by_pp)))
    if fights < 1:
        return None
    return fights, max(zip(opps, per), key=lambda x: x[0][1])[1]["move"]


_FIGHT = {}
def _fight(species, level, moves, node, stage, free_hit):
    """(seconds per fight, fights before a heal, move) for this Pokemon winning every
    fight of the area, or None. Cached: the same Pokemon and area recur across the runs."""
    key = (species, level, moves, id(node), stage, free_hit)
    if key not in _FIGHT:
        opps, _xp = T._area_opponents(node)
        pool, got = attacks(moves), None
        if pool and opps:
            sweep = O._weighted_sweep(E.make_mon(species, level, moves=pool), opps, pool,
                                      O.badges_for(stage))
            stint = sweep and _stint(sweep, opps, free_hit)
            if stint:
                turns = sweep["turns"] + (1 if free_hit else 0)      # the switch is a turn
                got = (T.find_seconds(node) + turns * T.SEC_PER_TURN + T.SEC_PER_FIGHT, *stint)
        _FIGHT[key] = got
    return _FIGHT[key]


def _xp(node, share):
    """Chance-weighted experience one fight in the area pays one of `share` Pokemon sent
    out (training._area_opponents' slots and levels; Cmd_getexp's integer split)."""
    total = 0.0
    for s in node.get("wildMons") or []:
        w = (s.get("chance") or 0) / 100.0
        if w <= 0 or s["species"] not in E.SPECIES:
            continue
        lvl = round((s["minLevel"] + s["maxLevel"]) / 2)
        total += w * max(1, T.exp_on_ko(E.SPECIES[s["species"]].get("expYield", 0), lvl) // share)
    return total


_KNOWS = functools.lru_cache(maxsize=None)(lambda species, level: frozenset(E.default_moveset(species, level)))

def can_switch_out(form, node):
    """Whether `form` can always be withdrawn on the first turn here: no wild Pokemon of
    the area may trap it or know Pursuit at its level (TRAPS, PURSUIT)."""
    sp = E.SPECIES[form]
    for s in node.get("wildMons") or []:
        foe = E.SPECIES.get(s["species"])
        if not foe or not s.get("chance"):
            continue
        for ab in foe["abilities"]:
            if ab == "SHADOW_TAG": return False
            if ab == "ARENA_TRAP" and "FLYING" not in sp["types"] and "LEVITATE" not in sp["abilities"]:
                return False
            if ab == "MAGNET_PULL" and "STEEL" in sp["types"]: return False
        if any(PURSUIT in _KNOWS(s["species"], lv)
               for lv in range(s["minLevel"], s["maxLevel"] + 1)):
            return False
    return True


# ------------------------------------------------------------------ the ground
_ENC = None
def _areas(stage):
    global _ENC
    if _ENC is None:
        _ENC = json.load(open(f"{OUT}/encounters.json"))
    return T._wild_areas(_ENC, stage)


@functools.lru_cache(maxsize=None)
def _anchor(folder, mode):
    return WD.encounter_anchor(folder, mode) or (WD.first_open_tile(folder) if mode == "land" else None)


def _heal_spots(stage):
    """Where a heal leaves you standing, for every heal spot open by `stage`: the tile
    outside each Pokemon Center, and your own front door in Pallet Town
    (src/data/heal_locations.json)."""
    return [n for n in WD.center_nodes() if WD._open_map(n[0], stage)]


@functools.lru_cache(maxsize=None)
def ground(start, stage):
    """The areas that can be reached from `start` as the world stands at `stage`:
    [(node, steps from start, steps to the nearest open Pokemon Center, that Center's
    map)]. Two searches of the world (world.bfs from the start, world.bfs_multi from the
    heal spots), so the walk and the heal trip are the ones of this point in the story,
    not training.heal_roundtrip's settled world."""
    dist = WD.bfs(WD.reach_tile(start, stage), stage)
    heal, parent = WD.bfs_multi(_heal_spots(stage), stage)
    out = []
    for node in _areas(stage):
        folder = T._folder_of(node)
        xy = folder and _anchor(folder, ANCHOR_MODE.get((node.get("method") or "").lower(), "land"))
        tile = xy and WD.reach_tile((folder, xy[0], xy[1]), stage)
        if not tile or tile not in dist or tile not in heal:
            continue
        out.append((node, dist[tile], heal[tile], WD.walk_back(parent, tile)[0][0]))
    return out


# ------------------------------------------------------------------ one level, one area
def _level_cost(need, xp, fight, heal_steps):
    """Seconds to earn `need` experience at `xp` a fight, healing every `fights` fights."""
    sec_per_fight, fights, _move = fight
    n = need / xp
    return n * sec_per_fight + n / fights * (2 * heal_steps * T.SEC_PER_STEP + T.HEAL_SEC), n


def _options(base, got_level, level, area, stage, party, boost):
    """What gaining this level costs in one area, by method: {SOLO or SWITCH: (seconds,
    fights, partner name or None, move, fights before a heal)}."""
    node, _walk, heal_steps, _center = area
    form, moves = grown(base, got_level, level)
    need = T.exp_to_next(E.SPECIES[form].get("growthRate", "MEDIUM_FAST"), level)
    out = {}
    alone = _fight(form, level, moves, node, stage, False)
    if alone:
        sec, n = _level_cost(need, _xp(node, 1) * boost, alone, heal_steps)
        out[SOLO] = (sec, n, None, alone[2], alone[1])
    if can_switch_out(form, node):
        for name, species, lv, pmoves in party:
            f = _fight(species, lv, pmoves, node, stage, True)
            if not f: continue
            sec, n = _level_cost(need, _xp(node, 2) * boost, f, heal_steps)
            if SWITCH not in out or sec < out[SWITCH][0]:
                out[SWITCH] = (sec, n, (name, lv), f[2], f[1])
    return out


def _chain(costs, enter):
    """The cheapest way up the levels: costs[i][a] is level i's (seconds, ...) in area a or
    None, enter[a] the seconds of walking to area a and back. Changing area is charged as
    a fresh walk from the section's start, which is never less than the real one saves.
    Returns (seconds, [area per level]) or None where some level can't be gained."""
    best, back = {}, []
    for i, row in enumerate(costs):
        prev, best, hop = best, {}, {}
        cheapest = min(prev, key=lambda a: (prev[a], a)) if prev else None
        for a, c in enumerate(row):
            if c is None: continue
            if i == 0:
                best[a], hop[a] = enter[a] + c[0], None
                continue
            stay = prev.get(a)
            move = prev[cheapest] + enter[a] if cheapest is not None else None
            if stay is None and move is None: continue
            if move is None or (stay is not None and stay <= move):
                best[a], hop[a] = stay + c[0], a
            else:
                best[a], hop[a] = move + c[0], cheapest
        if not best: return None
        back.append(hop)
    a = min(best, key=lambda k: (best[k], k))
    total, path = best[a], []
    for hop in reversed(back):
        path.append(a); a = hop[a]
    return total, path[::-1]


def climb(base, got_level, start, target, here, stage, party, methods=(SOLO, SWITCH)):
    """The fastest plan to raise the Pokemon from `start` to `target`, or None:
    {"sec", "walk" (steps), "stretches": [...]}, one stretch per run of levels that share
    an area, a method, a partner and a move."""
    areas = ground(here, stage)
    boost = TC.exp_factor(base, P.full_availability())
    costs = []
    for level in range(start, target):
        row = []
        for area in areas:
            opts = _options(base, got_level, level, area, stage, party, boost)
            pick = min((m for m in methods if m in opts), key=lambda m: (opts[m][0], m), default=None)
            row.append(None if pick is None else (*opts[pick], pick))
        costs.append(row)
    enter = [2 * walk * T.SEC_PER_STEP for _n, walk, _h, _c in areas]
    got = _chain(costs, enter)
    if not got: return None
    total, path = got
    stretches, walk = [], 0
    for k, a in enumerate(path):
        sec, n, partner, move, fights, how = costs[k][a]
        node, steps, heal_steps, center = areas[a]
        key = (a, how, partner, move)
        if stretches and stretches[-1]["_k"] == key:
            s = stretches[-1]
            s["to"] += 1; s["sec"] += sec; s["fights"] += n
            s["sustain"] = min(s["sustain"], fights)
            continue
        if not stretches or stretches[-1]["_k"][0] != a:
            walk += 2 * steps
        stretches.append({"_k": key, "from": start + k, "to": start + k + 1,
                          "area": node.get("location") or node.get("name"), "method": node.get("method"),
                          "how": how, "partner": partner and partner[0],
                          "partnerLevel": partner[1] if partner else 0, "move": move,
                          "center": G.pretty_location(center), "healSteps": 2 * heal_steps,
                          "sec": sec, "fights": n, "sustain": fights, "_node": node})
    for s in stretches:
        del s["_k"]
        s["sec"], s["fights"] = round(s["sec"]), max(1, round(s["fights"]))
        # what the partner earns of it: the other half of each fight (Cmd_getexp)
        node = s.pop("_node")
        s["partnerXp"] = s["fights"] * _xp(node, 2) if s["how"] == SWITCH else 0
    return {"sec": round(total), "walk": walk, "stretches": stretches}


# ------------------------------------------------------------------ the rows of a run
def target_level(to, avail):
    """The level the row's evolution happens at, as sections.price_dex_evos reckons it: a
    held one waits for its move, a late catch evolves a level past its catch. None for an
    evolution no level brings."""
    rec = avail.get(to) or {}
    if rec.get("holdTo"):
        return rec["holdTo"]
    lv = rec.get("evoParam")
    if str(rec.get("evoMethod", "")).startswith("LEVEL") and isinstance(lv, int):
        return max(lv, TC.first_level_as(to, avail))
    return None


def row_level(r, to, avail):
    """target_level for one run's row: one raised on from a later catch says its own level
    (sections.run_dex_rows)."""
    return r.get("lv") or target_level(to, avail)


def caught_later(r):
    """(form, level) of the catch a run's row raises on from, where that isn't the first of
    the line, or None."""
    by_name = {v["name"]: k for k, v in E.SPECIES.items()}
    return (by_name[r["from"]], r["caughtAt"]) if r.get("caughtAt") else None


def _got_level(form, avail):
    """The level a catch of this form comes at: the top of its wild range, as the rest of
    the guide reckons (training_cost.obtained_level), read for the form itself -- a wild
    Kakuna is its own catch, not the Weedle's."""
    rec = avail.get(form) or {}
    if rec.get("kind") == "wild":
        return rec.get("maxLevel") or rec.get("minLevel") or 5
    return TC.obtained_level(form, avail)


def _line_below(to):
    """The forms under `to` in its line, base first."""
    out, sp = [], TC._pre_evo(to)
    while sp:
        out.insert(0, sp); sp = TC._pre_evo(sp)
    return out


def _caught_by(route):
    """species name -> the first stage whose walk catches it (the catch stops' own lists)."""
    out = {}
    for st in route["stages"]:
        for s in st["steps"]:
            if s.get("kind") != "catch": continue
            for sp in s.get("species") or []:
                out.setdefault(str(sp).split(" (")[0], st["stage"])
    return out


def _last_entry(result, before, root):
    """The team entry of the last section before `before` that fielded this line, or None."""
    got = None
    for st in sorted(int(s) for s, sec in result.items() if sec and int(s) < before):
        for t in result[str(st) if str(st) in result else st]["team"]:
            if C.line_root(t["species"]) == root: got = t
    return got


def _arrives(t, sec, result, stage, avail):
    """(name, species, level, moves) of a member of this section's party as it stands when
    the section starts, which is when the evolution grind is done. The section's team
    entry is the member as the section fields it: after the training the section asks for
    first (its `training` rows; one made partway, `before` a fight, leaves the entry's
    level alone), knowing the moves it learns or is taught during the section. So a
    member still to be trained comes at the level its row starts from, as the form and
    with the level-up moves it has there; any other keeps its level-up moves of that
    level or below, and a taught move only if the line already had it when last fielded."""
    names = {m["name"]: k for k, m in E.MOVES.items()}
    root = C.line_root(t["species"])
    was = _last_entry(result, stage, root)
    row = next((b for b in sec.get("training") or [] if not b.get("before")
                and C.line_root(b["species"]) == root and b["to"] > b["from"]), None)
    if row:
        base = TC._caught_form(t["species"], avail) or t["species"]
        level = row["from"]
        form, moves = grown(base, min(_got_level(base, avail), level), level)
        return E.SPECIES[form]["name"], form, level, moves
    had = {m["name"] for m in was["moves"]} if was else set()
    moves = []
    for m in t["moves"]:
        learnt = re.match(r"Lv (\d+)", m.get("src") or "")
        if (int(learnt[1]) <= t["level"] if learnt else m.get("src") == "start" or m["name"] in had):
            moves.append(names[m["name"]])
    return t["name"], t["species"], t["level"], tuple(moves)


def _party(result, stage, root, avail, trained=False):
    """The party the guide has at the section's start, as partners: (name, species, level,
    moves), each as it arrives (_arrives). Left out: the line being raised, and a member
    the section's own walk hands over (the section's `joins`, sections.line_joins: it
    isn't there yet). A section that leaves nobody borrows the last party before it, as
    that section fielded it. `trained`: the section's party as its own training leaves it
    instead, for a grind nothing in hand at the start can make: the plan then says to do
    that training first."""
    names = {m["name"]: k for k, m in E.MOVES.items()}
    for st in sorted((int(s) for s, sec in result.items() if sec and int(s) <= stage), reverse=True):
        sec, out = result[str(st) if str(st) in result else st], []
        for t in sec["team"]:
            if C.line_root(t["species"]) == root or (st == stage and t["name"] in (sec.get("joins") or {})):
                continue
            if st == stage and not trained:
                out.append(_arrives(t, sec, result, stage, avail))
            else:
                out.append((t["name"], t["species"], t["level"],
                            tuple(names[m["name"]] for m in t["moves"] if m["name"] in names)))
        if out: return tuple(out)
    return ()


def _fielded(result, stage, forms):
    """(form, level) the run last fielded one of `forms` at before this section, or None:
    its own one, already raised that far by the fights."""
    got = None
    for st in sorted(int(s) for s, sec in result.items() if sec and int(s) < stage):
        for t in result[str(st) if str(st) in result else st]["team"]:
            if t["species"] in forms: got = (t["species"], t["level"])
    return got


def _no_grind(r, lv):
    """The plan of a level-up row that bills nothing: the run's parties field that form
    (sections.price_dex_evos), so its own one gets there by fighting."""
    return {"to": r["to"], "raise": r["from"], "from": 0, "target": lv, "own": True,
            "base": r["from"], "gotLevel": 0, "after": False, "not": [], "sec": 0, "walk": 0,
            "soloSec": 0, "switchSec": 0, "stretches": []}


def pack(plan, S):
    """One plan as the payload carries it (compact.py's "gp" rows; `S` pools a string):
    [to, raise, fromLevel, targetLevel, own 0/1, [forms not to raise], seconds, walk
     steps, seconds alone all the way or 0, seconds switching all the way or 0,
     [[fromLevel, toLevel, area, how it is met, 0 alone / 1 lead and switch, partner or
       -1, move, heal spot, heal round-trip steps, seconds, fights, fights per heal,
       the partner's level as the section starts or 0]],
     base, level the base was got at,
     1 where the partners are as the section's own training leaves them (do it first),
     [other caught forms that do as well: it never attacks, switching all the way]]"""
    return [S(plan["to"]), S(plan["raise"]), plan["from"], plan["target"], 1 if plan["own"] else 0,
            [S(n) for n in plan["not"]], plan["sec"], plan["walk"], plan["soloSec"], plan["switchSec"],
            [[x["from"], x["to"], S(x["area"]), S(x["method"]), x["how"], S(x["partner"]),
              S(x["move"]), S(x["center"]), x["healSteps"], x["sec"], x["fights"], x["sustain"],
              x["partnerLevel"]]
             for x in plan["stretches"]],
            S(plan["base"]), plan["gotLevel"], 1 if plan["after"] else 0,
            [S(n) for n in plan.get("either", [])]]


def partner_xp(plan, avail):
    """{partner's name: the experience its fights of this plan pay it}, a traded one's half
    as much again (the BOOSTED_EXP branch of Cmd_getexp, src/battle_script_commands.c)."""
    by_name, out = {v["name"]: k for k, v in E.SPECIES.items()}, {}
    for s in plan["stretches"]:
        if s["how"] == SWITCH:
            out[s["partner"]] = (out.get(s["partner"], 0.0)
                                 + s["partnerXp"] * TC.exp_factor(by_name[s["partner"]], avail))
    return out


class Raiser:
    """The grind plans of one run, asked for in the order the walk makes them. One Pokemon
    is raised up its line, so a later row of the line carries on from where the earlier one
    stopped."""
    def __init__(self, route, avail):
        self.avail, self.caught = avail, _caught_by(route)
        self.starts = {st["stage"]: tuple(st["startsAt"]) for st in route["stages"] if st.get("startsAt")}
        self.raised = {}             # line root -> (base, level got at, level reached)

    def made(self, plan, to):
        """Record a plan of this run made elsewhere (the core solve's)."""
        by_name = {v["name"]: k for k, v in E.SPECIES.items()}
        self.raised[C.line_root(to)] = (by_name[plan["base"]], plan["gotLevel"], plan["target"])

    def plan(self, stage, to, name, lv, own, party, trained=(), later=None):
        """The plan of the row into `to` (`name`) at `lv`, or None. `party`: the partners in
        hand as the section starts (_party). `own`: the run's own one of the line, as
        (form, level), or None. `trained`: the party to plan with where `party` can't
        make it. `later`: the catch the row raises on from (caught_later)."""
        root, avail = C.line_root(to), self.avail
        # the world as the section finds it: what this section opens isn't open yet
        gate, start_at = max(0, stage - 1), self.starts[stage]
        below = _line_below(to)
        if later:
            cands = [(*later, later[1], False)]
        elif root in self.raised:
            cands = [(*self.raised[root], False)]
        elif own:
            cands = [(own[0], own[1], own[1], True)]
        else:
            cands = [(f, _got_level(f, avail), _got_level(f, avail), False) for f in below
                     if (avail.get(f) or {}).get("kind") != "evolution"
                     and self.caught.get(E.SPECIES[f]["name"], (avail.get(f) or {}).get("stage", 99)) < stage]
            cands = cands or [(below[-1], _got_level(below[-1], avail), _got_level(below[-1], avail), False)]
        def fastest(party):
            best = None
            for base, got_level, start, mine in cands:
                plan = start < lv and climb(base, got_level, start, lv, start_at, gate, party)
                if not plan: continue
                # The fastest climb wins. An attack breaks a tie: a form that knows one can
                # do all the other can (lead and switch) and fight too. Where every stretch
                # is lead-and-switch the raised Pokemon never attacks, so a wild Kakuna
                # (Harden alone) does as well as the Weedle and starts higher.
                armed = bool(attacks(grown(base, got_level, start)[1]))
                key = (plan["sec"], not armed, below.index(base) if base in below else 0)
                if best is None or key < best[0]:
                    best = (key, base, got_level, start, mine, plan)
            return best
        best, after = fastest(party), False
        if not best and trained:
            # nothing in hand at the start can make it: plan with the party as the
            # section's own training leaves it, and say to do that first
            party, after = trained, True
            best = fastest(party)
        if not best: return None
        _key, base, got_level, start, mine, plan = best
        self.raised[root] = (base, got_level, lv)
        fights_alone = any(x["how"] == SOLO for x in plan["stretches"])
        alone = climb(base, got_level, start, lv, start_at, gate, party, (SOLO,))
        swapped = climb(base, got_level, start, lv, start_at, gate, party, (SWITCH,))
        return {
            **plan, "to": name, "raise": E.SPECIES[grown(base, got_level, start)[0]]["name"],
            "from": start, "target": lv, "own": mine, "after": after,
            "base": E.SPECIES[base]["name"], "gotLevel": got_level,
            # the other forms of the line the route has caught that know no attack at
            # their catch: the ones not to raise, where the plan has it fight alone
            "not": [E.SPECIES[f]["name"] for f, gl, _s, _m in cands
                    if fights_alone and f != base and not attacks(grown(f, gl, gl)[1])],
            # switching all the way, it never attacks: any other caught form does as well
            "either": [E.SPECIES[f]["name"] for f, _gl, _s, _m in cands if not fights_alone and f != base],
            "soloSec": alone["sec"] if alone else 0, "switchSec": swapped["sec"] if swapped else 0}


def plans(result, evos, route, avail):
    """{stage: [plan]} for one solved run. `evos`: {stage: its Pokedex evolution rows} as
    the page shows them (stones.dex_rows). Every level-up row gets one: a climb where it
    bills a grind (sections.price_dex_evos' `sec`), else a note that the party's own
    fights reach it. The ones a core solve made on the way (`evoGrinds`) are shown as made:
    the levels in its log count on them."""
    by_name = {v["name"]: k for k, v in E.SPECIES.items()}
    raiser, rows, out = Raiser(route, avail), [], {}
    for stage, rs in evos.items():
        for r in rs:
            to = by_name.get(r["to"])
            lv = to and row_level(r, to, avail)
            if not lv: continue
            if r.get("sec") and int(stage) in raiser.starts:
                rows.append((C.line_root(to), lv, int(stage), to, r))
            elif not r.get("sec"):
                out.setdefault(int(stage), []).append(_no_grind(r, lv))
    for root, lv, stage, to, r in sorted(rows, key=lambda x: x[:3]):
        sec = result.get(str(stage)) or result.get(stage) or {}
        got = next((p for p in sec.get("evoGrinds", []) if p["to"] == r["to"]), None)
        if got:
            raiser.made(got, to)
        else:
            got = raiser.plan(stage, to, r["to"], lv, _fielded(result, stage, set(_line_below(to))),
                              _party(result, stage, root, avail),
                              _party(result, stage, root, avail, trained=True), caught_later(r))
        if got: out.setdefault(stage, []).append(got)
    return {st: sorted(ps, key=lambda p: p["to"]) for st, ps in out.items()}
