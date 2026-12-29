"""The walk to a Poké Mart's door and on from it, for the Buy stops (compact.py).

balls.plan_run buys at a shop in a town a route step's walk goes through, but the route never
went to its door: the stop had a pin and no path, and the next stop's walk set off from
wherever the player was before the shop. This cuts that step's walk in two at the door. The
route itself keeps its own path (route.json): nothing that reads it, no party and no level
moves. The detour stays in the town and its buildings (from behind Cerulean's burgled house the
shops are only reached back through it), on open ground: no water, no cut tree, rock or boulder,
nobody's body and no trainer's sight line, except where the step's own walk already goes.
"""
import collections
import heapq
import tour as T
import world as WD


def tiles(path):
    """Every tile of a corner-point path, in order; a ledge hop's includes the ledge, since the
    hop is two steps long (world.neighbours)."""
    out = []
    for p in map(tuple, path):
        if out and out[-1][0] == p[0]:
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


def off_limits(tile):
    """What a detour must not add to a walk."""
    g, xy = WD.grid(tile[0]), tile[1:]
    return xy in g.obstacle_hm or xy in g.blockers or g.b(*xy) in WD.SURFABLE or xy in _watched(tile[0])


def _reach(a, stage, own, town, goal=None):
    """({tile: steps}, {tile: the one before it}) from `a`, inside the town and its buildings."""
    dist, parent, todo = {a: 0}, {a: None}, [(0, a)]
    while todo:
        d, at = heapq.heappop(todo)
        if at == goal: break
        if d > dist[at]: continue
        for to, cost in WD.neighbours(at, stage):
            if not in_town(to[0], town) or (to not in own and to != goal and off_limits(to)): continue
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
