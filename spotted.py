"""Trainers who walk up to battle, in the drawn walks (compact.py).

A trainer who sees the player walks to the tile next to them (TrainerSeeFunc_TrainerApproach,
src/trainer_see.c) and stands there from then on: OverrideTemplateCoordsForObjectEvent makes that
tile their place until the map is loaded again (LoadObjEventTemplatesFromHeader, src/overworld.c,
on every warp and every step over a map's edge). The route (tour.py) knows sight lines only as
something to stay out of. It ends the walk to a fight beside the trainer's first tile and draws
the next one as if nobody had moved.

This goes over one run's packed stops in order and corrects their walks: a walk to a fight ends
where the trainer sees the player, the next sets off from there, and none goes through a trainer
as they now stand. The tile a trainer has left is free. Nothing else moves: not the order of the
stops, a party, a level or a battle, nor the wild battles a section counts, which are the solver's.

A correction stays on one map and ends where the route's own walk leaves that map, so the towns,
Centers and doors a walk passes are the same.
"""
import collections
import functools
import glob
import heapq
import re
import mart_paths
import npcs
import route_order as R
import tour as T
import world as WD

SOUTH, NORTH, WEST, EAST = (0, 1), (0, -1), (-1, 0), (1, 0)
# Going round the tile a beaten trainer walked to on an earlier visit. The code puts them back,
# but one near a map's edge is not reloaded while still on the screen (only
# RemoveObjectEventIfOutsideView takes an object off), and players report trainers who stay.
# So it is worth a few steps, not a long way round.
GHOST_DETOUR = 6
NO_WAY = 1 << 30

Trainer = collections.namedtuple("Trainer", "const map x y sight looks turns wall")


@functools.lru_cache(maxsize=1)
def _named():
    """{script label: the trainer its battle names}, from the maps' and the shared scripts."""
    out = {}
    for f in glob.glob(f"{R.REPO}/data/maps/*/scripts.inc") + glob.glob(f"{R.REPO}/data/scripts/*.inc"):
        label = None
        for line in open(f, encoding="utf-8", errors="replace"):
            if m := re.match(r"(\w+)::", line): label = m[1]
            elif label and (m := re.match(r"\s*trainerbattle\w*\s+(TRAINER_\w+)", line)): out.setdefault(label, m[1])
    return out


@functools.lru_cache(maxsize=1)
def trainers():
    """{map: [Trainer]}, everyone the map places as a trainer. `const` is shared by the two
    halves of a double battle (trainerbattle_double: each has a script of their own that names
    the same trainer), so beating either beats both."""
    of, tile = _named(), {v: k for k, v in R.trainer_tiles().items()}
    out = collections.defaultdict(list)
    for name, mj in R.maps().items():
        if WD._map_stage(name) is None: continue
        g = WD.grid(name)
        for o in mj.get("object_events", []):
            if o.get("trainer_type", "TRAINER_TYPE_NONE") == "TRAINER_TYPE_NONE": continue
            kind, xy = o.get("movement_type", ""), (o["x"], o["y"])
            const = of.get(o.get("script")) or tile.get((name, *xy))
            if not const: continue       # a boulder on Victory Road's 3F has a flag's name for its trainer_type
            one = T._AGGRO_FACE.get(kind)
            out[name].append(Trainer(const, name, *xy,
                                     int(o.get("trainer_sight_or_berry_tree_id", "0") or 0),
                                     tuple(one or _looks(kind)), not one, xy in g.blockers))
    return dict(out)


def _looks(kind):
    """The ways a trainer who turns or paces may face: those its movement type names
    (MOVEMENT_TYPE_FACE_DOWN_AND_LEFT), or all four."""
    named = [d for word, d in (("DOWN", SOUTH), ("UP", NORTH), ("LEFT", WEST), ("RIGHT", EAST)) if word in kind.split("_")]
    return named or [SOUTH, NORTH, WEST, EAST]


@functools.lru_cache(maxsize=None)
def sees(t):
    """{tile: the way the trainer faces} for each tile they start a battle from
    (GetTrainerApproachDistance, CheckPathBetweenTrainerAndPlayer): nothing solid between, no
    wall on an edge, all at the trainer's own height, so a Swimmer doesn't see the shore.

    One who looks around is taken to see the player on the first tile of any line they may
    face. While the player runs they turn to them as soon as they are in range
    (ObjectEventIsTrainerAndCloseToPlayer, TryGetTrainerEncounterDirection,
    src/event_object_movement.c), so that is the likeliest case. One who paces is taken from the
    tile they start on."""
    g, out = WD.grid(t.map), {}
    high = g.elev[t.y * g.w + t.x]
    for dx, dy in t.looks:
        x, y = t.x, t.y
        for _ in range(t.sight):
            was, (x, y) = (x, y), (x + dx, y + dy)
            if not g.inb(x, y) or g.c(x, y) or not WD._edge_ok(g.b(*was), g.b(x, y), dx, dy): break
            if high and g.elev[y * g.w + x] not in (0, 15, high): break
            out.setdefault((t.map, x, y), (dx, dy))
            if (x, y) in g.blockers: break
    return out


def cut(path):
    """A corner-point path as visits: [[tile, ...], ...], a new one wherever the game loads a map,
    which is at every change of map and every warp pad (Saffron's Gym, Silph Co)."""
    out = []
    for p in map(tuple, path):
        if not out or out[-1][-1][0] != p[0] or _pad(out[-1][-1], p): out.append([p]); continue
        m, x, y = out[-1][-1]
        n = max(abs(p[1] - x), abs(p[2] - y))
        if min(abs(p[1] - x), abs(p[2] - y)): out.append([p]); continue       # no walk is a diagonal
        out[-1] += [(m, x + (p[1] - x) * k // n, y + (p[2] - y) * k // n) for k in range(1, n + 1)]
    return out


def _pad(a, b):
    """Is a -> b a warp inside one map?"""
    g, here = WD.grid(a[0]), WD._const_to_folder()
    return any((x, y) == a[1:] and here.get(to) == a[0] and w.isdigit() and int(w) < len(g.warps)
               and g.warps[int(w)][:2] == b[1:] for x, y, to, w in g.warps)


def moves(at, stage):
    """The moves from a tile that stay on its map, as [(cost, [every tile gone over])]: a step,
    a hop over a ledge, a slide over arrow tiles. A player left on an arrow by a battle slides on."""
    m, x, y = at
    g, out = WD.grid(m), []
    if g.b(x, y) in WD.MB_SPIN:
        slide = WD._spin_slide(g, x, y, stage, WD._surf_ok(g, stage), want_path=True)
        return [(len(slide[2]), slide[2][1:] + [slide[0]])] if slide and slide[0] != at else []
    for to, cost in WD.neighbours(at, stage):
        if to[0] != m: continue
        far = abs(to[1] - x) + abs(to[2] - y)
        if far == 1: out.append((cost, [to]))
        elif far == 2 and cost == 2 and (to[1] == x or to[2] == y) and not _pad(at, to):
            over = (m, (x + to[1]) // 2, (y + to[2]) // 2)
            if g.b(*over[1:]) in WD.MB_JUMP: out.append((cost, [over, to]))
            else: out.append((cost, WD._spin_route(at, to, stage)[1:]))
        elif not _pad(at, to) and (ride := WD._spin_route(at, to, stage)): out.append((cost, ride[1:]))
    return out


@functools.lru_cache(maxsize=None)
def _scenes(name):
    """Tiles that start a script or a warp when stepped on."""
    mj = R.maps()[name]
    return ({(e["x"], e["y"]) for e in mj.get("coord_events") or [] if e.get("type") != "weather"}
            | WD.grid(name).warp_tiles)


def _shut(tile, own, swim, scenes=False):
    """What a way round must not add to the route's own walk: mart_paths.off_limits but for the
    trainers, who are `walk`'s own business, and anything that starts a scene. In the Pokémon
    Mansion the statues' barriers may stand either way, so only floor open in both will do.
    `scenes`: a tile that starts a scene will do as well."""
    m, *xy = tile
    g, xy = WD.grid(m), tuple(xy)
    if tile in own: return False
    return (xy in g.obstacle_hm or xy in g.blockers or xy in (g.warp_tiles if scenes else _scenes(m)) or g.b(*xy) == WD.MB_THIN_ICE
            or (not swim and mart_paths.on_water(tile))
            or (m in WD.MANSION_FLOORS and any(WD.grid(f).c(*xy) for f in (m, WD.pressed_map(m)))))


def walk(start, stage, own, ends, body, watched, free=(), dear=(), swim=False, scenes=False):
    """[(steps, tiles)] of the shortest walk from `start` to each of `ends`, on its map. It
    crosses no `body` and no `watched` tile; the `free` ones, which trainers have left, are open.
    A tile in `ends` ends the walk wherever it is first stepped on. `dear`: tiles worth
    GHOST_DETOUR steps to stay off."""
    if start in ends: return [(0, [start])]
    ends, found = set(ends), []
    # (cost, tiles off the route's own walk, tile): the shortest, and of those the likest
    best, back, todo = {start: (0, 0)}, {start: None}, [(0, 0, start)]
    steps = {start: 0}
    while todo and ends:
        d, off, at = heapq.heappop(todo)
        if (d, off) > best[at]: continue
        if at in ends:
            ends.discard(at)
            tiles, k = [], at
            while back[k]: tiles, k = back[k][1] + tiles, back[k][0]
            found.append((steps[at], [start] + tiles))
            continue
        for cost, over in moves(at, stage):
            hit = next((n for n, t in enumerate(over) if t in ends), None)
            if hit is not None: cost, over = cost - (len(over) - 1 - hit), over[:hit + 1]
            if any(t in body or t in watched for t in over): continue
            # a ledge and the arrows are no floor of their own: only where the player stops counts
            if over[-1] not in free and over[-1] not in ends and _shut(over[-1], own, swim, scenes): continue
            price = d + cost + GHOST_DETOUR * sum(t in dear for t in over)
            far = off + sum(t not in own for t in over)
            if (price, far) < best.get(over[-1], (1 << 30, 0)):
                best[over[-1]], back[over[-1]] = (price, far), (at, over)
                steps[over[-1]] = steps[at] + cost
                heapq.heappush(todo, (price, far, over[-1]))
    return found


class Walks:
    """The corrected walks of every run: most of a run's stops are every other run's too, so
    each question is answered once."""

    def __init__(self, route):
        self.steps = [(st["stage"], s) for st in route["stages"] for s in st["steps"]]
        self.index = {id(s): k for k, (_, s) in enumerate(self.steps)}
        self.won, won = [], set()
        for _, s in self.steps:
            self.won.append(frozenset(won))
            if s["kind"] == "trainer": won.add((s.get("enc") or "").split(":")[-1])
        # who a script stands elsewhere, and who is gone for good after a stop (a Rocket Grunt
        # leaves Pokémon Tower once beaten): the grid has everyone where map.json does
        self.put, self.left = npcs.in_the_way(route, {p[0] for _, s in self.steps for p in s["path"]})
        self.gates, self.memo = {}, {}
        self.stuck = set()       # walks with no way round: (stage, stop, map), for compact.py to print

    def _open(self, k):
        if k not in self.gates:
            self.gates[k] = T.gates_before([s for _, s in self.steps], k, ())
        return self.gates[k]

    def correct(self, stops):
        """`stops`: one run's, in order, each (route step or None, kind, map, path, whether a
        flight, Teleport or Dig comes before its walk). Returns for each [path, steps longer than
        it was, (the tile its trainer walks to, the last stop they still stand there at) or None,
        1 where the player has to wait until the trainer looks the other way]."""
        out, pos, was, k = [], None, None, -1
        moved, ghosts = {}, collections.defaultdict(set)   # this visit's (who -> tile), the earlier ones'
        said = {}                                          # who -> index of the stop they were fought at
        made_at = {}                                       # route step -> index of its stop
        def leave(j):
            """The map is loaded again: everyone is back in their place."""
            for t, tile in moved.items():
                if tile[1:] != (t.x, t.y): ghosts[t.map].add((tile, self.left.get((t.map, t.x, t.y), len(self.steps))))
                if t in said and out[said[t]][2]:
                    out[said[t]][2] = (out[said[t]][2][0], min(j, made_at.get(self.left.get((t.map, t.x, t.y)), j)))
            moved.clear()
        for j, (step, kind, mp, path, hop) in enumerate(stops):
            if step is not None: k = self.index[id(step)]; made_at[k] = j
            if not path: out.append([path, 0, None, 0]); continue
            visits, more = cut(path), 0
            if pos is None or hop or visits[0][0] != was: leave(j - 1); pos = visits[0][0]
            foe = (step.get("enc") or "").split(":")[-1] if step is not None and step["kind"] == "trainer" else None
            # a stop that comes before route step `k + 1` is walked with what is won by then
            due = k if step is not None else k + 1
            stage = self.steps[min(due, len(self.steps) - 1)][0]
            ahead = self._ahead(stops, j)
            made, up, wait = [], None, 0
            for n, seg in enumerate(visits):
                if n: leave(j); pos = seg[0]
                last = n == len(visits) - 1
                seg = tuple(seg)
                key = (due, foe if last else None, pos, seg, frozenset(moved.items()),
                       frozenset(tile for tile, gone in ghosts[seg[0][0]] if gone >= due), ahead if last else None, step is None)
                if key not in self.memo: self.memo[key] = self._visit(stage, *key)
                tiles, steps, who, to, wait = self.memo[key]
                more += steps - (len(seg) - 1)
                made += tiles
                pos = tiles[-1]
                if last and foe:
                    for t in trainers().get(seg[0][0], []):
                        if t.const == foe: moved.setdefault(t, (t.map, t.x, t.y))
                    if who: moved[who] = to; said[who] = j; up = (to, j) if to[1:] != (who.x, who.y) else None
            was = visits[-1][-1]
            out.append([[list(t) for t in T.corners(made)], more, up, wait])
            # through the Center's or the shop's door and out again
            if kind in ("heal", "mart") and pos[1:] in WD.grid(pos[0]).warp_tiles: leave(j)
        leave(len(stops) - 1)
        return out

    def _ahead(self, stops, j):
        """What the walk after stop `j` is for, if it goes on from there on foot: (its trainer or
        None, its tiles on this map)."""
        for step, _, _, path, hop in stops[j + 1:]:
            if not path: continue
            first = cut(path)[0]
            if hop or first[0] != tuple(stops[j][3][-1]): return None
            foe = step is not None and step["kind"] == "trainer" and len(cut(path)) == 1
            return (step["enc"].split(":")[-1] if foe else None), tuple(first)
        return None

    def _visit(self, stage, due, foe, start, seg, moved, ghosts, ahead, extra):
        """(tiles, steps, the trainer who sees the player, the tile they walk to) of one map's
        part of a walk: the route's `seg`, set off on from `start`."""
        won = self.won[min(due, len(self.won) - 1)]
        left = lambda t: self.left.get((t.map, t.x, t.y), due) < due
        everyone = trainers().get(start[0], [])
        here, empty = [t for t in everyone if not left(t)], {(t.map, t.x, t.y) for t in everyone if left(t)}
        empty |= {at for at, k in self.left.items() if at[0] == start[0] and k < due}
        moved = {t: at for t, at in moved if not left(t)}
        put = {at for at, since, until in self.put.get(start[0], ()) if (since is None or since < due) and (until is None or until >= due)}
        if due >= len(self.won): won = won | {t.const for t in here}
        WD._OPEN_GATES = self._open(due)
        try:
            own, dear = set(seg), set(ghosts)
            swim = any(map(mart_paths.on_water, (*seg, start)))
            foes = [t for t in here if foe and t.const == foe]
            line = {}
            for t in foes:
                for tile, d in sees(t).items(): line.setdefault(tile, (t, d))
            def world(moved, won):
                """(bodies in the way, tiles somebody not yet beaten watches, tiles left free)"""
                body = {moved.get(t, (t.map, t.x, t.y)) for t in here if t.wall or t in moved} | put
                free = ({(t.map, t.x, t.y) for t in moved} | empty) - body
                watched = {(start[0], *xy) for m, cone, at in T.aggro_cones() if m == start[0]
                           for t in here if (t.x, t.y) == at and t.const not in won and t.const != foe for xy in cone}
                return body, watched, free
            body, watched, free = world(moved, won)
            def go(start, own, goals, state, **k):
                return walk(start, stage, own, goals, *state, dear, **k)
            goal = seg[-1]
            # the route's own walk stands wherever nobody is in it
            tiles = steps = None
            end = next((n for n, t in enumerate(seg) if t in line), len(seg) - 1)
            if start == seg[0] and not set(seg[1:end + 1]) & (body | dear | watched):
                tiles, steps = list(seg[:end + 1]), end
            else:
                found = go(start, own, {goal} | set(line), (body, watched, free), swim=swim)
                # past somebody whose scene plays on the only tile beside them (the lady with
                # the sign in Pallet Town's way out, PalletTown_EventScript_SignLadyTrigger)
                if not found: found = go(start, own, {goal} | set(line), (body, watched, free), swim=swim, scenes=True)
                near = min(found, key=lambda w: w[0], default=None)
                if not near:
                    self.stuck.add((stage, self.steps[min(due, len(self.steps) - 1)][1]["what"], start[0], start[1:], goal[1:]))
                    near = len(seg) - 1, list(seg)
                steps, tiles = near
            if not foes: return tiles, steps, None, None, 0
            wait = 0
            def after(end):
                """(who sees the player there, where they walk to)"""
                if end not in line: return None, None
                t, (dx, dy) = line[end]
                return t, (t.map, end[1] - dx, end[2] - dy)
            who, to = after(tiles[-1])
            # Would the player be better off seen from another tile? Counting the walk there and
            # the next one, up to where it leaves the map or meets its own trainer.
            if who and not extra and ahead and tuple(self.steps[due][1]["at"]) == (who.x, who.y):
                then, on = ahead
                goals = {on[-1]} | {t for x in here if then and x.const == then for t in sees(x)}
                def onward(end):
                    t, up = after(end)
                    stay = {x: at for x, at in ({x: (x.map, x.x, x.y) for x in foes} | ({t: up} if t else {})).items()
                            if self.left.get((x.map, x.x, x.y)) != due}
                    state = world({**moved, **stay}, won | {foe, then})
                    if on[-1] in state[0]: return NO_WAY
                    return min((n for n, _ in go(end, set(on), goals, state, swim=any(map(mart_paths.on_water, on)))), default=NO_WAY)
                rest = onward(tiles[-1])
                if not who.turns:
                    for n, way in go(start, own, set(line), (body, watched, free), swim=swim):
                        if n < steps + rest and n + (more := onward(way[-1])) < steps + rest:
                            rest, steps, tiles = more, n, way
                elif rest == NO_WAY:
                    # Who looks around is not sure to see the player there: step past while they
                    # look the other way, up to the tile beside them.
                    beside = {t for t, (x, (dx, dy)) in line.items() if t[1:] == (x.x + dx, x.y + dy)}
                    for n, way in go(start, own | set(line), beside, (body, watched, free), swim=swim):
                        if (more := onward(way[-1])) < rest: rest, steps, tiles, wait = more, n, way, 1
                who, to = after(tiles[-1])
            return tiles, steps, who, to, wait
        finally: WD._OPEN_GATES = None


WAIT = ("{} looks around. Wait until they face another way, then step right up to them: "
        "if they see you from further off, they come to meet you and stand in the way of the next stop.")


def redraw(rows, order, places, steps_of, walks, pool, S, path_runs):
    """Correct one run's packed walks in place: each stop's path and steps (slots 7 and 5), its
    leg's step count and path pieces ("st", "mp"), and a leg row "up" = [[stop, x, y, last stop
    of the leg the trainer still stands there at]] for each trainer who walks up to the player.
    `places`: section -> the stop of each of its route steps, `steps_of`: section -> those steps;
    `pool`, `S`: compact.py's strings; `path_runs`: path -> [[map, [x, y, ...]]]."""
    flat, at = [], []
    for s in order:
        step_at = dict(zip(places[s], steps_of[s]))
        n = 0
        for leg in rows[str(s)]["legs"]:
            for i, x in enumerate(leg["rt"]):
                flat.append((step_at.get(n), x)); at.append((leg, i)); n += 1
    stops = []
    for j, (step, x) in enumerate(flat):
        # the flight, Teleport or Dig a shop's walk opens with is in the slots of the stop it is
        # made on the way to (compact.py's pack_stop), and is behind the player after the shop
        lead = x if not x[19] else next((y for _, y in flat[j:] if not (y[18] or y[19])), x)
        gone = j and flat[j - 1][1][19] and flat[j - 1][1][7]
        stops.append((step, pool[x[0]], x[2], [(m, *c[i:i + 2]) for m, c in x[7] for i in range(0, len(c), 2)],
                      bool(lead[6] or lead[14] or lead[15]) and not gone))
    first = {}
    for j, (leg, i) in enumerate(at): first.setdefault(id(leg), j)
    for j, ((path, more, up, wait), (leg, i)) in enumerate(zip(walks.correct(stops), at)):
        x = leg["rt"][i]
        x[7], x[5] = path_runs(path), x[5] + more
        leg["st"] += more
        if wait: x[12] = S(" ".join(([pool[x[12]]] if x[12] != -1 else []) + [WAIT.format(pool[x[1]])]))
        if up:
            to, until = up
            leg.setdefault("up", []).append([i, *to[1:], min(until - first[id(leg)], len(leg["rt"]) - 1)])
    for leg in {id(leg): leg for leg, _ in at}.values():
        for piece in leg["mp"]: piece[1] = [c for x in leg["rt"] for m, c in x[7] if m == piece[0]]
