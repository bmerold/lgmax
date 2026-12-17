"""Where the route uses Cut, Surf, Strength, Rock Smash and Flash, and who can do it there.

A section names one carrier for each field move (sections.assign_hms), but the route may
hand that Pokémon over only after the first tree or stretch of water: Silph Co.'s Lapras is
a gift at the end of a section that surfs through the Safari Zone first. `plan` names who
carries the move until then. It runs after the solve and only annotates it, so no level,
party or battle changes. Fly has its own version in standin.py.
"""
import collections, functools, glob, json, os
import constraints as C
import engine as E
import hms as HM
import standin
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


def _tiles(path):
    """(index of the corner it leads to, map, x, y) of every tile a walk covers: the route
    keeps only the corners."""
    for c, (a, b) in enumerate(zip(path[:1] + path, path)):
        if a[0] != b[0]: yield (c, *b); continue
        n = max(abs(b[1] - a[1]), abs(b[2] - a[2]), 1)
        for k in range(1, n + 1):
            yield c, a[0], a[1] + (b[1] - a[1]) * k // n, a[2] + (b[2] - a[2]) * k // n


def used(step):
    """{HM move: (first, last) corner of the step's path it is used at}: what the walk
    crosses, and a boulder to push or a rock to smash at the stop itself."""
    at, dark = _obstacles()
    path = step.get("path") or []
    out = collections.defaultdict(list)
    for c, m, x, y in _tiles(path):
        g = WD.grid(m)
        if m in dark: out["FLASH"].append(c)
        if (m, x, y) in at: out[at[m, x, y]].append(c)
        if g.inb(x, y) and g.b(x, y) in WD.SURFABLE:
            out["WATERFALL" if g.b(x, y) == HM.MB_WATERFALL else "SURF"].append(c)
    if step.get("boulderPaths") or "(Strength)" in step["what"]: out["STRENGTH"].append(len(path))
    if "(Rock Smash)" in step["what"]: out["ROCK_SMASH"].append(len(path))
    return {HM.HM_MOVE[h]: (cs[0], cs[-1]) for h, cs in out.items()}


def plan(result, route, avail, names):
    """{stage: {move: {by, species, at, caught}}} for each field move the route uses before
    it hands the section's carrier over: who does it, and where, as [step, first, last corner
    of its path]. `caught` is the section it was caught in, for one the run has never
    fielded, else None.

    First choice is a member that knows the move; then whoever last carried it, who keeps
    it a little longer; then the commonest wild catch so far that can learn it."""
    got = standin.handed_over(route, avail, names)
    run = {int(s): sec for s, sec in result.items() if sec}
    def held(sp, at): return got.get(C.line_root(sp), (-1, 0)) < at
    out, shown = {}, {}             # shown: line root -> how the run last fielded it
    for st in route["stages"]:
        stage, sec = st["stage"], run.get(st["stage"])
        if not sec: continue
        steps = collections.defaultdict(list)
        for i, step in enumerate(st["steps"]):
            for mv, corners in used(step).items(): steps[mv].append([i, *corners])
        for h in sec.get("hms", []):
            at = [u for u in steps.get(h["move"], []) if h.get("species") and not held(h["species"], (stage, u[0]))]
            if not at: continue
            first = (stage, at[0][0])
            def knows(m): return any(x["name"] == E.MOVES[h["move"]]["name"] for x in m["moves"])
            seated = {C.line_root(m["species"]) for m in sec["team"] if held(m["species"], first)}
            able = [m for m in [*sec["team"], *reversed(shown.values())]
                    if knows(m) and held(m["species"], first)
                    and len(seated | {C.line_root(m["species"])}) <= PARTY_SIZE]
            if able:
                # a member is called what this section calls it
                root = C.line_root(able[0]["species"])
                who = next((m for m in sec["team"] if C.line_root(m["species"]) == root), able[0])
                rec = {"by": who["name"], "species": who["species"], "caught": None}
            else:
                wild = [(-share, s2["stage"], i, n) for s2 in route["stages"] for i, step in enumerate(s2["steps"])
                        if step["kind"] == "catch" and (s2["stage"], i) < first
                        for n, share in standin.species_of(step)
                        if share and HM.can_learn(names[n], h["move"])]
                if not wild or len(seated) >= PARTY_SIZE: continue
                _, caught, _, n = min(wild)
                rec = {"by": n, "species": names[n], "caught": caught}
            out.setdefault(stage, {})[h["move"]] = {**rec, "at": at}
        for m in sec["team"]:
            shown.pop(C.line_root(m["species"]), None)      # the latest goes last
            shown[C.line_root(m["species"])] = m
    return out


def note(result, route, avail, names):
    """Write each section's plan onto it, as `earlyMoves`."""
    for stage, moves in plan(result, route, avail, names).items():
        result[stage]["earlyMoves"] = moves
