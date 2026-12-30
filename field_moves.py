"""Where the route uses Cut, Surf, Strength, Rock Smash and Flash, and who can do it there.

A section names one carrier for each field move its own maps need (sections.assign_hms),
but the route may hand that Pokémon over only after the first tree or stretch of water:
Silph Co.'s Lapras is a gift at the end of a section that surfs through the Safari Zone
first. It may also walk back through an older map whose trees nobody was asked to cut
(world.py goes around those where the way is short). `plan` names who does both, and when a
helper from outside the party is taken out and put back. It runs after the solve and only annotates it, so no level,
party or battle changes. Fly has its own version in standin.py.
"""
import collections, functools, glob, json, os
import constraints as C
import engine as E
import hms as HM
import standin
import stones
import world as WD

PARTY_SIZE = standin.PARTY_SIZE


@functools.lru_cache(maxsize=1)
def _obstacles():
    """({(map, x, y): HM} for every tree, rock and boulder, the maps Flash lights up)."""
    at, dark = {}, set()
    for f in glob.glob(f"{E.REPO}/data/maps/*/map.json"):
        mj, name = json.load(open(f)), os.path.basename(os.path.dirname(f))
        if mj.get("requires_flash"): dark.add(name)
        for o in mj.get("object_events", []):
            hm = HM.OBSTACLE_SCRIPT.get(o.get("script"))
            if hm: at[name, o["x"], o["y"]] = hm
    return at, dark


def _spell(mv): return E.MOVES[mv]["name"]


def _tiles(path):
    """(index of the corner it leads to, map, x, y) of every tile a walk covers: the route
    keeps only the corners."""
    for c, (a, b) in enumerate(zip(path[:1] + path, path)):
        if a[0] != b[0]: yield (c, *b); continue
        n = max(abs(b[1] - a[1]), abs(b[2] - a[2]), 1)
        for k in range(1, n + 1):
            yield c, a[0], a[1] + (b[1] - a[1]) * k // n, a[2] + (b[2] - a[2]) * k // n


def used(step):
    """{HM move: [(corner of the step's path, map)] it is used at}: what the walk crosses,
    and a boulder to push or a rock to smash at the stop itself."""
    at, dark = _obstacles()
    path = step.get("path") or []
    out = collections.defaultdict(list)
    for c, m, x, y in _tiles(path):
        g = WD.grid(m)
        if m in dark: out["FLASH"].append((c, m))
        if (m, x, y) in at: out[at[m, x, y]].append((c, m))
        if g.inb(x, y) and g.b(x, y) in WD.SURFABLE:
            out["WATERFALL" if g.b(x, y) == HM.MB_WATERFALL else "SURF"].append((c, m))
    if step.get("boulderPaths") or "(Strength)" in step["what"]: out["STRENGTH"].append((len(path), step["map"]))
    if "(Rock Smash)" in step["what"]: out["ROCK_SMASH"].append((len(path), step["map"]))
    return {HM.HM_MOVE[h]: cs for h, cs in out.items()}


def _pcs(route, pc_on_walk):
    """[(stage, step, corner, town)] of every walk that reaches a PC, in route order."""
    return [(st["stage"], i, pc[1], pc[0]) for st in route["stages"]
            for i, step in enumerate(st["steps"]) if (pc := pc_on_walk(step))]


def handed_as(step, root, names, picks=None, name=None):
    """The name a stop hands a line over under. The Fighting Dojo's stop names both
    Hitmonlee and Hitmonchan, but its prize is one of them (SaffronCity_Dojo scripts.inc,
    givemon VAR_TEMP_1), so it is the run's Dojo pick; else standin.caught_as says."""
    got = standin.caught_as(step, root, names, name)
    want = (picks or {}).get("dojo")
    return want if got and want in standin.received(step, names) and C.line_root(names[want]) == root else got


def held_as(got, steps, names, picks=None):
    """name_at(root, stage, name): what the player calls a line in a section, where the
    section calls it `name`. One the route hands over in that same section is still the form
    that stop names: the Krabby caught at stop 55 is not the Kingler the section trains it
    into until it has fought (standin.plan words its party changes the same way)."""
    def name_at(root, stage, name):
        at = got.get(root)
        if not at or at[0] != stage: return name
        return handed_as(steps[stage][at[1]], root, names, picks, name) or name
    return name_at


def grown_as(evos, name, since, stage):
    """What one that went by `name` in section `since` is called as `stage` starts: the
    Pokédex rows of the sections after (`evos`: {stage: rows}, as the page places them:
    stones.dex_rows) evolve it wherever it is, in the PC too, and a section makes its own as
    it starts. A Krabby caught for its Surf in one section was still a "Krabby" to be put in
    the PC two after a row had made it a Kingler."""
    for s in sorted(s for s in evos if since < s <= stage):
        rows = list(evos[s])
        while row := next((r for r in rows if r["from"] == name), None):
            rows.remove(row); name = row["to"]
    return name


def plan(result, route, avail, names, pc_on_walk):
    """({stage: {move: {by, now, ours, species, how, at, maps, caught, joins, take, back,
    keep, boxed, listed}}}, carried): who does
    each field move the route uses before it hands the section's carrier over (`listed`), or
    that the section names no carrier for.

      at      [step, first, last corner of its path] of each use; maps: where they are
      how     "known" (a member this section's moves give it to), "holds" (a member that
              carried it before and loses it here), "kept" (the last to carry it, from
              outside the party) or "caught" (a wild catch the run has never fielded)
      caught  the section it was caught in, for that last one, else None
      now     what the player calls `by` at its first use, where that isn't `by` (held_as)
      ours    what the player calls the section's own carrier when it joins, where that
              isn't the section's name for it; listed moves only
      joins   the step a helper caught in this section is caught at, else 0
      take    the town whose PC a helper comes out of, None if it is already in the party
      back    [step, town, section] of the first PC after the last use: a later section's
              when this one has none left, None if the route has none
      keep    the next section wants the helper along (to fight, carry or fill a seat for
              later), so it isn't put back at all
      boxed   [as the player has it, as the section calls it] of the member a full party
              sent to the PC meanwhile, to take out then, or None
      untilPc set where the helper walks in with the last section's party and this one has
              six of its own: it has the seat of `boxed`, a member still in the PC, until
              `back`, the PC on the section's first walk

    `carried` is {stage: [{by, species, move, from, back, boxed, joins}]}: a helper whose
    `back` falls in a later section, which that section (and any between) starts with in the
    party.

    First choice is a member that knows the move; then whoever last carried it, who keeps
    it a little longer; then the commonest wild catch so far that can learn it."""
    got = standin.handed_over(route, avail, names)
    run = {int(s): sec for s, sec in result.items() if sec}
    by_str = {str(s): sec for s, sec in run.items()}
    evos = stones.dex_rows(by_str, *stones.plan(by_str, route), route)
    pcs = _pcs(route, pc_on_walk)
    name_at = held_as(got, {st["stage"]: st["steps"] for st in route["stages"]}, names)
    def held(sp, at): return got.get(C.line_root(sp), (-1, 0)) < at
    out, shown = {}, {}             # shown: line root -> how the run last fielded it
    seen_in = {}                    # line root -> the section that did
    came_with = set()               # line roots the section before fielded or kept a seat for
    for st in route["stages"]:
        stage, sec = st["stage"], run.get(st["stage"])
        if not sec: continue
        pc0 = pc_on_walk(st["steps"][0]) if st["steps"] and came_with else None
        steps = collections.defaultdict(list)
        for i, step in enumerate(st["steps"]):
            for mv, uses in used(step).items(): steps[mv].append((i, uses))
        own = {h["move"]: h.get("species") for h in sec.get("hms", [])}
        own_by = {h["move"]: h.get("by") for h in sec.get("hms", [])}
        for mv, uses in steps.items():
            at = [(i, us) for i, us in uses if not (own.get(mv) and held(own[mv], (stage, i)))]
            if not at or (mv in own and not own[mv]): continue
            first = (stage, at[0][0])
            def knows(m): return any(x["name"] == _spell(mv) for x in m["moves"])
            team = {C.line_root(m["species"]): m for m in sec["team"]}
            seated = {r for r, m in team.items() if held(m["species"], first)}
            able = [m for m in [*sec["team"], *reversed(shown.values())]
                    if knows(m) and held(m["species"], first)
                    and len(seated | {C.line_root(m["species"])}) <= PARTY_SIZE]
            # The party changes at the section's first PC (strip.swap_at's ON_THE_WAY), so a
            # move the first walk uses before it is done by the party that walks in: FireRed's
            # section 17 opens inside Erika's Gym, behind her trees, and its own six are in
            # the Celadon PC until that walk reaches it.
            before_pc = bool(pc0) and all(i == 0 and us[-1][0] < pc0[1] for i, us in at)
            along = [m for m in [*sec["team"], *reversed(shown.values())]
                     if before_pc and knows(m) and C.line_root(m["species"]) in came_with]
            swap = None
            if along and (not able or C.line_root(able[0]["species"]) not in came_with):
                able, root = along[:1], C.line_root(along[0]["species"])
                if len(seated | {root}) > PARTY_SIZE:
                    # six of its own: until that PC it has the seat of one who comes out there
                    new = [m for m in sec["team"] if C.line_root(m["species"]) not in came_with
                           and m["species"] not in own.values()]
                    if not new: continue
                    swap = {"back": [0, pc0[0], stage], "boxed": [new[-1]["name"]] * 2, "untilPc": True}
            if able:
                # a member is called what this section calls it
                root = C.line_root(able[0]["species"])
                who = team.get(root, able[0])
                name = who["name"] if root in team else grown_as(evos, who["name"], seen_in[root], stage)
                rec = {"by": name, "species": names[name], "caught": None, "joins": 0,
                       "how": "kept" if root not in team else "known" if knows(who) else "holds"}
            else:
                wild = [(-share, s2["stage"], i, n) for s2 in route["stages"] for i, step in enumerate(s2["steps"])
                        if step["kind"] == "catch" and (s2["stage"], i) < first
                        for n, share in standin.species_of(step)
                        if share and HM.can_learn(names[n], mv)]
                if not wild or len(seated) >= PARTY_SIZE: continue
                _, caught, i, n = min(wild)
                n = grown_as(evos, n, caught, stage)
                rec = {"by": n, "species": names[n], "caught": caught, "how": "caught",
                       "joins": i if caught == stage else 0}
            out.setdefault(stage, {})[mv] = {
                **rec, "now": None, "at": [[i, us[0][0], us[-1][0]] for i, us in at], "take": None, "back": None, "keep": False, "boxed": None,
                "maps": list(dict.fromkeys(m for _, us in at for _, m in us)), "listed": mv in own}
            if swap: out[stage][mv].update(swap)
            now = name_at(C.line_root(rec["species"]), stage, rec["by"])
            if now != rec["by"]: out[stage][mv]["now"] = now
            if own.get(mv):
                ours = name_at(C.line_root(own[mv]), stage, own_by[mv])
                out[stage][mv]["ours"] = ours if ours != own_by[mv] else None
        for m in sec["team"]:
            shown.pop(C.line_root(m["species"]), None)      # the latest goes last
            shown[C.line_root(m["species"])] = m
            seen_in[C.line_root(m["species"])] = stage
        came_with = {C.line_root(m["species"]) for m in [*sec["team"], *sec.get("partyPlan", [])]}
    def along(stage):
        """Line roots in the player's party as the section starts, helpers included, and the
        fill-ins its six-slot plan (sections.build_party_plans) keeps there for later."""
        sec = run.get(stage) or {"team": []}
        return ({C.line_root(m["species"]) for m in sec["team"] if held(m["species"], (stage, 0))}
                | {C.line_root(p["species"]) for p in sec.get("partyPlan", []) if held(p["species"], (stage, 0))}
                | {C.line_root(x["species"]) for x in out.get(stage, {}).values()})
    def boxed(stage, step):
        """[as the player has it, as the section calls it] of the member that a catch or gift
        found six along and sent to the PC (GiveMonToPlayer, src/pokemon.c), by this step of
        the section, or None. It went in the form the route hands it over in."""
        here = sorted((got.get(C.line_root(m["species"]), (-1, 0)), m["name"], C.line_root(m["species"]))
                      for m in run[stage]["team"] if held(m["species"], (stage, step)))
        if len(here) == PARTY_SIZE and here[-1][0][0] == stage:
            return [name_at(here[-1][2], stage, here[-1][1]), here[-1][1]]
        return None
    order, carried = sorted(run), {}
    mv_of = {id(x): mv for moves in out.values() for mv, x in moves.items()}
    for k, stage in enumerate(order):
        for x in out.get(stage, {}).values():
            if x["how"] in ("known", "holds") or x.get("untilPc"): continue
            root = C.line_root(x["species"])
            (i, corner, _), (j, _, last) = x["at"][0], x["at"][-1]
            if not k or root not in along(order[k - 1]) | {C.line_root(m["species"]) for m in run[order[k - 1]]["team"]}:
                x["take"] = next((p[3] for p in reversed(pcs) if p[:3] <= (stage, i, corner)), None)
            x["keep"] = k + 1 < len(order) and root in along(order[k + 1])
            if not x["keep"]:
                # past the section's last PC it rides on to the next one the route reaches
                x["back"] = next(([p[1], p[3], p[0]] for p in pcs if p[:3] > (stage, j, last)), None)
            if not x["back"] or x["back"][2] not in run: continue
            then = x["back"][2]
            x["boxed"] = boxed(then, x["back"][0])
            # it is still in the party when each later section up to that one starts, so
            # each says so (one with no PC on the way carries it through)
            for s in (s for s in order if stage < s <= then):
                name = grown_as(evos, x["now"] or x["by"], stage, s)
                carried.setdefault(s, []).append({
                    "by": name, "species": names[name], "move": mv_of[id(x)],
                    "from": stage, "back": x["back"], "boxed": x["boxed"] if s == then else None,
                    "joins": 0})
    return out, carried


def note(result, route, avail, names, pc_on_walk):
    """Write each section's plan onto it: `earlyMoves` until a carrier it names joins,
    `walkMoves` for the moves it names nobody for, and `carriedHelpers` for a helper an
    earlier section leaves in the party until this one's PC."""
    moves_by, carried = plan(result, route, avail, names, pc_on_walk)
    for stage, xs in carried.items(): result[stage]["carriedHelpers"] = xs
    for stage, moves in moves_by.items():
        for key, listed in (("earlyMoves", True), ("walkMoves", False)):
            part = {mv: {k: v for k, v in x.items() if k != "listed"}
                    for mv, x in moves.items() if x["listed"] == listed}
            if part: result[stage][key] = part
