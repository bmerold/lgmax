"""The walk to a Poké Mart's door or a leg-end heal and on from it (compact.py).

balls.plan_run buys at a shop in a town a route step's walk goes through, but the route never
went to its door: the stop had a pin and no path, and the next stop's walk set off from
wherever the player was before the shop. This cuts that step's walk in two at the door. The
route itself keeps its own path (route.json): nothing that reads it, no party and no level
moves. The detour stays in the town and its buildings (from behind Cerulean's burgled house the
shops are only reached back through it), on open ground: no water, no cut tree, rock or boulder,
nobody's body and no trainer's sight line, except where the step's own walk already goes.

A leg-end heal is such a detour too, but the solver put it after a fight, so the walk goes
there from that fight (`to_heal`) and the next stop's comes back from it (`resume`). Those
may leave the town, over ground the route has walked and past trainers it has beaten
(`settled`).
"""
import collections
import heapq
import tour as T
import world as WD


def pad(a, b):
    """Is a -> b a warp inside one map (Saffron's Gym, Silph Co)?"""
    g, here = WD.grid(a[0]), WD._const_to_folder()
    return any((x, y) == a[1:] and here.get(to) == a[0] and w.isdigit() and int(w) < len(g.warps)
               and g.warps[int(w)][:2] == b[1:] for x, y, to, w in g.warps)


def tiles(path):
    """Every tile of a corner-point path, in order; a ledge hop's includes the ledge, since the
    hop is two steps long (world.neighbours). A warp pad has no tiles between it and where it
    lands: the walk from Saffron's shop was once drawn straight across the Gym's walls."""
    out = []
    for p in map(tuple, path):
        if out and out[-1][0] == p[0] and not pad(out[-1], p):
            m, x, y = out[-1]
            n = max(abs(p[1] - x), abs(p[2] - y))
            out += [(m, x + (p[1] - x) * t // n, y + (p[2] - y) * t // n) for t in range(1, n)]
        if not out or out[-1] != p: out.append(p)
    return out


_SEEN = collections.defaultdict(set)
def _watched(town):
    """The town's tiles in a trainer's sight, or under one."""
    if not _SEEN:
        for m, cone, _ in T.aggro_cones(): _SEEN[m] |= cone
        _SEEN[None] = {0}
    return _SEEN.get(town, set())


def on_water(tile):
    return WD.grid(tile[0]).b(*tile[1:]) in WD.SURFABLE


def off_limits(tile, swim=False):
    """What a detour must not add to a walk (`swim`: it sets off from the water, so the
    player is surfing already)."""
    g, xy = WD.grid(tile[0]), tile[1:]
    return (xy in g.obstacle_hm or xy in g.blockers or xy in _watched(tile[0])
            or (not swim and on_water(tile)))


def _reach(a, stage, own, town=None, goal=None, way=None, swim=False):
    """({tile: steps}, {tile: the one before it}) from `a`, inside the town and its buildings,
    or anywhere where `town` is None: then as far as `goal`, or until no tile of `way` still
    to be reached could be a better place to join it."""
    at_way = {t: k for k, t in enumerate(way or [])}
    best = 1 << 30
    dist, parent, todo = {a: 0}, {a: None}, [(0, a)]
    while todo:
        d, at = heapq.heappop(todo)
        if at == goal: break
        if d > dist[at]: continue
        if way:
            best = min(best, d - at_way.get(at, -(1 << 30)))
            if d - len(way) >= best: break
        for to, cost in WD.neighbours(at, stage):
            if (town and not in_town(to[0], town)) or (to not in own and to != goal and off_limits(to, swim)): continue
            if d + cost < dist.get(to, 1 << 30):
                dist[to], parent[to] = d + cost, at
                heapq.heappush(todo, (d + cost, to))
    return dist, parent


def in_town(name, town):
    return name == town or name.startswith(town + "_")


def enters(path, town):
    """How far along the walk it first reaches the town, for a walk that passes two shops."""
    return next((i for i, t in enumerate(tiles(path)) if t[0] == town), 1 << 30)


def split(path, door, stage):
    """(corners of the walk to the door, its steps, corners of the walk on from it, how many
    steps the two are longer than `path`) for the walk's first visit to the door's town, or
    None where the door can't be reached that way (a walk that starts out on the water): the
    stop then keeps its pin alone. The walk on picks the old one up wherever that is shortest."""
    way, town = tiles(path), door[0]
    a = enters(path, town)
    if a >= len(way): return None
    b = a
    while b + 1 < len(way) and in_town(way[b + 1][0], town): b += 1
    own = set(way[a:b + 1])
    _, back = _reach(way[a], stage, own, town, door)
    dist, on = _reach(door, stage, own, town)
    joins = [(dist[way[j]] - j, -j) for j in range(a, b + 1) if way[j] in dist]
    if door not in back or not joins: return None
    j = -min(joins)[1]
    there = way[:a] + tiles(WD.walk_back(back, door))
    on = tiles(WD.walk_back(on, way[j])) + way[j + 1:]
    return T.corners(there), len(there) - 1, T.corners(on), len(there) + len(on) - 1 - len(way)


def settled(steps):
    """(tiles, gates) a detour may use after these route steps, the walk's first ones: every
    tile they walked and the sight lines of the trainers they beat (a beaten one lets you
    pass: CheckTrainer, src/trainer_see.c), but none that another trainer still watches or
    somebody stands on; and the doors, lifts and rocks open by then (tour.gates_before)."""
    walked = {t for s in steps for t in tiles(s.get("path") or [])}
    won = {(s["map"], *s["at"]) for s in steps if s["kind"] == "trainer"}
    beaten, watched = set(), set()
    for m, cone, at in T.aggro_cones():
        (beaten if (m, *at) in won else watched).update((m, *t) for t in cone)
    open_ = {t for t in beaten - watched if t[1:] not in WD.grid(t[0]).blockers}
    return walked | open_, T.gates_before(steps, len(steps), ())


def _gated(gates, *a, **k):
    WD._OPEN_GATES = gates
    try: return _reach(*a, **k)
    finally: WD._OPEN_GATES = None


def to_heal(here, spot, stage, ground):
    """(corners, steps) of the walk from `here` to the heal at `spot`, or None. `ground`: settled's."""
    own, gates = ground
    _, back = _gated(gates, here, stage, own, goal=spot, swim=on_water(here))
    if spot not in back: return None
    walk = tiles(WD.walk_back(back, spot))
    return T.corners(walk), len(walk) - 1


def resume(spot, path, stage, ground, towns=()):
    """(corners, how many steps longer than `path`) of the walk from a heal that picks a
    route step's walk up wherever that is shortest, or None. It does so before the walk
    reaches any of `towns`, whose shops it is to pass."""
    way, (own, gates) = tiles(path), ground
    upto = way[:min([len(way) - 1] + [enters(path, t) for t in towns]) + 1]
    dist, on = _gated(gates, spot, stage, own | set(way), way=upto, swim=on_water(way[0]))
    joins = [(dist[t] - j, -j) for j, t in enumerate(upto) if t in dist]
    if not joins: return None
    j = -min(joins)[1]
    walk = tiles(WD.walk_back(on, way[j])) + way[j + 1:]
    return T.corners(walk), len(walk) - len(way)
