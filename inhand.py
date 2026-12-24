#!/usr/bin/env python3
"""Who a run can put in front of a wild Pokémon at a route stop: the ones surely in the
party there, and the ones it keeps in the PC and can fetch for a hard catch.

Who is along at each stop is settled for good only by the page's party lines (strip.py,
spares.py, read back by playthrough.Player), and those are written in compact.py, after
the money: the Poké Balls a run buys depend on what its party can do to each catch, and
budget.py asks for that bill inside the solve. So this module gives the answer both
sides can call, from the solved sections and the route alone, and it only says what is
sure:

  in the party (`Hand.along`)
    * the section's own team, from the stop after the one that hands a member over, or
      from the first PC after it where that is in this section (a catch that finds six
      along goes to the PC, GiveMonToPlayer, src/pokemon.c), less anyone the section's
      annotations may put in the PC (the Fly stand-in's seat, a field-move helper's);
    * the Fly stand-in (standin.py) once it has joined, unless it is put back.
  in the PC, to fetch (`Hand.fetch`)
    * kept: every other Pokémon the run raises or uses: a member of another section's
      party, a field-move helper, the stand-in. A member is as its last section left it;
    * caught: anything else a catch stop of the route has handed over (of a line the
      run raises, only a second one caught), as it was caught:
      any level its table gives, knowing what a wild one of every such level knows
      (GiveBoxMonInitialMoveset, src/pokemon.c), so it needs no training. One the
      guide then evolves for the Pokédex, or an in-game trade asks for, is left out:
      the PC may not hold it in that form any more.
    A Pokémon is fetched at the last PC the walk passes before the catch and stays
    until the next one. In that stretch the party needs a free seat: so at most five
    lines may be needed there (to fight, lead the wild battles or use a field move,
    strip.uses), and in a core run, whose levels count every trainer's XP for all six
    (core.CoreLedger), a stretch with a trainer in it must have that seat without any
    of the six leaving. It must also outlast
    the wild Pokémon's hardest hit (OUTLASTS), or it never gets its move off.

Others ride along too (an old catch nobody put away, next section's member taken out
early); the party lines know them and this rule does not, so they are never named.
verify.py checks every name this gives against the player who follows the page
(playthrough.Player.held). Like standin.py and field_moves.py this only annotates a
solved run: no party, level or battle changes.
"""
import re
import constraints as C
import engine as E
import progression as P
import route_order as R
import standin
import strip

SEATS = standin.PARTY_SIZE
# Hits of the wild Pokémon a fetched one must survive: the wild one may move first, and
# after its own move the fetched one can be switched for a sturdier member (Yawn works
# a turn later all the same, STATUS3_YAWN stays on the target)
OUTLASTS = 1
_MOVE = {v["name"]: k for k, v in E.MOVES.items()}
_NAME = {v["name"]: k for k, v in E.SPECIES.items()}


def _known(member, prev, level):
    """Move consts a section's member surely knows at a stop inside the section: what
    it knew last section, and its own level-up moves up to `level`. A TM the section
    teaches may not be taught yet, so it waits for the next section."""
    out = []
    for mv in member["moves"]:
        lv = re.fullmatch(r"Lv (\d+)", mv.get("src") or "")
        if mv["name"] in prev or mv.get("src") == "start" or (lv and int(lv[1]) <= level):
            out.append(_MOVE[mv["name"]])
    return out


def _levels_at(sec, steps, i):
    """{name: level} at a stop of a core run: the levels the next trainer fight is
    entered at (core.FightLevels writes them on each log row), which are the levels
    the fights before the stop left. {} for the maximalist party, on its section level."""
    fights = [l for l in sec["log"] if l["kind"] not in ("wild", "scripted")]
    k = sum(s["kind"] == "trainer" for s in steps[:i])
    return next((l["levels"] for l in fights[k:] if l.get("levels")), None) \
        or next((l["levels"] for l in reversed(fights[:k]) if l.get("levels")), {})


def _may_be_boxed(sec):
    """Names of the section's team that its own annotations put in the PC, or take out
    of it, for part of it: whoever the Fly stand-in's plan moves (standin.py: `away` as
    the section starts, `out` and `in` at its events) or a field-move helper's seat
    costs (field_moves.py: `boxed`). Where in the section is the page's business; here
    they sit the whole section out."""
    fly = sec.get("standIn") or {}
    out = set(fly.get("away") or []) | {n for e in fly.get("events") or [] for n in e["out"]}
    out |= {n["name"] for e in fly.get("events") or [] for n in e["in"]}
    for k in ("earlyMoves", "walkMoves"):
        out |= {n for x in (sec.get(k) or {}).values() for n in x.get("boxed") or []}
    return out | {n for x in sec.get("carriedHelpers") or [] for n in x.get("boxed") or []}


def _wild_moves(sp, lo, hi):
    """What a wild one knows whatever level lo..hi it was caught at."""
    sets = [set(E.default_moveset(sp, l)) for l in range(lo, hi + 1)]
    return [m for m in E.default_moveset(sp, lo) if all(m in s for s in sets)]


_CAUGHT = {}
def caught(route):
    """{species name: [(stage, step, lowest level, highest level)]} of every catch stop
    of the route that lists it, in route order, the Safari Zone's and the scripted ones
    included (both Snorlax are caught: the second is a spare nobody raises). Once per
    route object."""
    hit = _CAUGHT.get(id(route))
    if hit is None or hit[0] is not route:
        import balls, weaken
        out = {}
        for st in route["stages"]:
            for i, s in enumerate(st["steps"]):
                if s["kind"] == "catch": got = [re.sub(r" \(\d+%\)$", "", n) for n in s.get("species", [])]
                else: got = balls._catches(s)
                for n in got:
                    if n not in _NAME: continue
                    lv = weaken.wild_levels(s, n)
                    out.setdefault(n, []).append((st["stage"], i, lv[0][0], lv[-1][0]))
        hit = _CAUGHT[id(route)] = (route, out)
    return hit[1]


def outlasts(member, species, level):
    """Does `member` survive OUTLASTS of the hardest hit a wild `species` of `level`
    can roll (its own moves at that level, IVs 31, the top roll, no critical hit)
    against the frailest it could be (IVs 0)?"""
    wild = E.make_mon(species, level, ivs_flat=31, moves=E.default_moveset(species, level))
    me = E.make_mon(member["species"], member["level"], ivs_flat=0, moves=member["moves"])
    worst = max((max(E.damage_rolls(wild, me, mv)) for mv in wild["moves"] if E.MOVES[mv]["power"] > 0),
                default=0)
    return OUTLASTS * worst < me["stats"]["hp"]


class Hand:
    """One run's answer. `run`: {stage: solved section}; `handed`: line root -> (stage,
    step) (standin.handed_over); `pc_on_walk`: sections.pc_on_walk."""
    def __init__(self, run, route, handed, pc_on_walk):
        self.run = {int(k): v for k, v in run.items() if v}
        self.steps = {st["stage"]: st["steps"] for st in route["stages"]}
        self.order, self.handed, self.caught = sorted(self.run), handed, caught(route)
        self.pcs = {s: [i for i, x in enumerate(self.steps[s]) if pc_on_walk(x)] for s in self.order}
        self.towns = {s: {i: pc_on_walk(self.steps[s][i])[0] for i in self.pcs[s]} for s in self.order}
        self._uses = {}
        # names the PC may not hold as caught: evolved for the Pokédex, or traded away
        self.gone = {r["from"] for sec in self.run.values() for r in sec.get("dexEvos") or []}
        self.gone |= {E.SPECIES[want]["name"] for _sp, want, *_ in P.INGAME_TRADES}
        self.kept = self._kept()

    # ---- in the party
    def _since(self, stage, i, root):
        """Is a line the section seats surely in the party at step i?"""
        at = self.handed.get(root, (-1, 0))          # unlisted: the starter, a prize
        if at >= (stage, i): return False
        return at[0] != stage or any(at[1] < p <= i for p in self.pcs[stage])

    def along(self, stage, i):
        """[{"species", "name", "level", "moves"}]: the party members sure to be in hand
        at a stop, as `weaken.advise` wants them."""
        sec = self.run.get(stage)
        if not sec: return []
        k = self.order.index(stage)
        prev = {C.line_root(t["species"]): {m["name"] for m in t["moves"]}
                for t in (self.run[self.order[k - 1]]["team"] if k else [])}
        levels, boxed, out = _levels_at(sec, self.steps[stage], i), _may_be_boxed(sec), []
        for t in sec["team"]:
            root = C.line_root(t["species"])
            if t["name"] in boxed or not self._since(stage, i, root): continue
            level = levels.get(t["name"], t["level"])
            out.append({"species": t["species"], "name": t["name"], "level": level,
                        "moves": _known(t, prev.get(root, ()), level)})
        bird = self._bird(stage, i)
        return out + ([bird] if bird and all(m["name"] != bird["name"] for m in out) else [])

    def _bird(self, stage, i):
        """The Fly stand-in, where it is along and the section does not field it."""
        fly = self.run[stage].get("standIn") or {}
        b = fly.get("bird")
        if not b or any(t["name"] == b["name"] for t in self.run[stage]["team"]): return None
        joined = [e["i"] for e in fly["events"] if any(n["name"] == b["name"] for n in e["in"])]
        put_back = b["name"] in (fly.get("away") or []) or any(b["name"] in e["out"] for e in fly["events"])
        if put_back or not (b["name"] in fly["start"] or (joined and joined[0] < i)): return None
        return self._as_caught(b["name"])

    # ---- in the PC
    def _as_caught(self, name, nth=0):
        """The `nth` one of a name the route catches, as it was caught, or None."""
        got = self.caught.get(name, [])[nth:]
        if not got or name in self.gone: return None
        _stage, _i, lo, hi = got[0]
        return {"species": _NAME[name], "name": name, "level": lo, "top": hi,
                "moves": _wild_moves(_NAME[name], lo, hi)}

    def _kept(self):
        """Line roots the run keeps around besides whatever it is fielding: every
        section's party, the field-move helpers, the Fly stand-in."""
        out = set()
        for sec in self.run.values():
            out |= {C.line_root(p["species"]) for p in sec.get("partyPlan") or []}
            out |= {C.line_root(x["species"]) for k in ("earlyMoves", "walkMoves")
                    for x in (sec.get(k) or {}).values() if x.get("species")}
            out |= {C.line_root(x["species"]) for x in sec.get("carriedHelpers") or [] if x.get("species")}
            bird = (sec.get("standIn") or {}).get("bird")
            if bird: out.add(C.line_root(bird["species"]))
        return out

    def _last_fielded(self, root, stage):
        """A line as the last section before `stage` that fielded it left it, with the
        moves it still has when it is next fielded (one dropped in between may be gone
        already), or None."""
        was = next(((s, t) for s in reversed(self.order) if s < stage
                    for t in self.run[s]["team"] if C.line_root(t["species"]) == root), None)
        if not was: return None
        s, t = was
        nxt = next((u for s2 in self.order if s2 >= stage for u in self.run[s2]["team"]
                    if C.line_root(u["species"]) == root), None)
        # evolved since for the Pokédex, or due to evolve on the way to its next section
        if t["name"] in {r["from"] for s2 in self.order if s < s2 <= stage
                         for r in self.run[s2].get("dexEvos") or []}: return None
        if nxt and nxt["species"] != t["species"]: return None
        keeps = {m["name"] for m in nxt["moves"]} if nxt else None
        return {"species": t["species"], "name": t["name"], "level": t["level"],
                "top": max(t["level"], nxt["level"]) if nxt else t["level"],
                "moves": [_MOVE[m["name"]] for m in t["moves"] if keeps is None or m["name"] in keeps]}

    def window(self, stage, i):
        """(step of the last PC the walk passes up to step i, its town map, the step of
        the next PC after i or the section's length), or None with no PC before it in
        this section."""
        before = [p for p in self.pcs[stage] if p <= i]
        if not before: return None
        after = next((p for p in self.pcs[stage] if p > i), len(self.steps[stage]))
        return before[-1], self.towns[stage][before[-1]], after

    def needed(self, stage, lo, hi):
        """Line roots the section needs in the party somewhere on steps lo..hi-1."""
        if stage not in self._uses:
            sec = self.run[stage]
            self._uses[stage] = strip.uses(sec, self.steps[stage], _NAME, R.battle_key, wild=True, field=True)
        out = {r for r, at in self._uses[stage].items() if any(lo <= i < hi for i, _ in at)}
        bird = (self.run[stage].get("standIn") or {}).get("bird")
        # a flight lands at its PC: the one to step lo is over before the visit, and the
        # one to step hi leaves with the party as the stretch had it
        if bird and any(self.steps[stage][i].get("fly") for i in range(lo + 1, min(hi + 1, len(self.steps[stage])))):
            out.add(C.line_root(bird["species"]))
        return out

    def fetch(self, stage, i, species, level):
        """[(member, kept?, {"step", "town", "leave"})]: who can be fetched from the PC
        for the catch of a wild `species` (const) of up to `level` at step i. `leave`:
        the name of one of the section's team the stretch does not need, to put in the
        PC if the party is full, or None (then whoever isn't needed: the section fields
        fewer than six)."""
        win = self.window(stage, i)
        if not win: return []
        p, town, q = win
        sec = self.run[stage]
        need = self.needed(stage, p, q)
        if len(need) >= SEATS: return []
        here = {C.line_root(t["species"]): t["name"] for t in sec["team"]}
        leave = next((n for r, n in here.items() if r not in need and self._since(stage, p, r)), None)
        # a core section carries its ledger's levels (`approach`, core.py; the maximalist's
        # has none): with a trainer in the stretch all of its six that it has stay along,
        # so the seat must be one neither they nor anyone needed takes
        if sec.get("approach") and any(self.steps[stage][j]["kind"] == "trainer" for j in range(p, q)):
            if len(need | {r for r in here if self.handed.get(r, (-1, 0)) < (stage, q)}) >= SEATS: return []
            leave = None
        how = {"step": p, "town": town, "leave": leave}
        out = []
        for root in sorted(self.kept - set(here)):
            if self.handed.get(root, (-1, 0)) >= (stage, p): continue
            m = self._last_fielded(root, stage)
            if m: out.append((m, True, how))
        for name, stops in sorted(self.caught.items()):
            root = C.line_root(_NAME[name])
            # of a line the run raises, the first caught is the raised one: only a second is as caught
            nth = 1 if root in self.kept or root in here else 0
            # nor one that shares its name with a member here: the line could not say which
            if len(stops) <= nth or stops[nth][:2] >= (stage, p) or name in here.values(): continue
            m = self._as_caught(name, nth)
            if m and m["moves"]: out.append((m, False, how))
        return [(m, kept, how) for m, kept, how in out if outlasts(m, species, level)]
