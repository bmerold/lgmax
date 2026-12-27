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
    * the Fly stand-in (standin.py) once it has joined, unless it is put back;
    * the starter from the start, fielded or not, until the party fills up.
  in the PC, to fetch (`Hand.fetch`)
    * kept: every other Pokémon the run raises or uses: a member of another section's
      party, a field-move helper, the stand-in. A member is as its last section left it;
    * caught: anything else a catch stop of the route has handed over (of a line the
      run raises, only a second one caught), as it was caught:
      any level its table gives, knowing what a wild one of every such level knows
      (GiveBoxMonInitialMoveset, src/pokemon.c), so it needs no training. One an
      in-game trade asks for is left out: the PC may not hold it any more. One the
      guide evolves for the Pokédex is in the PC in the form and at the level that
      left it (`_dex_form`): a Pokémon the run raised anyway. That is by the rows the
      page shows (stones.dex_rows): a stone evolution waits for its stone, so a
      Weepinbell is no Victreebel until the Leaf Stone is in hand;
    * raised: any of the caught ones, levelled up to where it learns a sleep or
      paralysis move by itself (`_raise_to`): the catcher. The levels are a grind the
      catch line states and the plan pays for (training_cost.grind_seconds, the time
      the Train stops are billed from).
    A Pokémon is fetched at the last PC the walk passes before the catch and stays
    until the next one. In that stretch the party needs a free seat (`Hand.seat`): at
    most five lines may be wanted there, to fight, lead the wild battles, use a field
    move (strip.uses) or be named by a catch line, and the one left in the PC is none
    of them. What the fetched one can stand in the battle is weaken.py's business: it
    may faint, and the plan is priced over the chance.

Others ride along too (an old catch nobody put away, next section's member taken out
early); the party lines know them and this rule does not, so they are never named.
verify.py checks every name this gives against the player who follows the page
(playthrough.Player.held). Like standin.py and field_moves.py this only annotates a
solved run: no party, level or battle changes.
"""
import re
import constraints as C
import engine as E
import field_moves as FM
import progression as P
import route_order as R
import standin
import stones
import strip
import training_cost as TC
import weaken

# What a catcher is raised for: a status move, or False Swipe (by level: Scyther 16,
# Cubone 33, Marowak 39, Farfetch'd 46; src/data/pokemon/level_up_learnsets.h)
RAISED_FOR = frozenset(weaken.STATUS) | {"FALSE_SWIPE"}
# The starter is given at Lv 5 (PalletTown_ProfessorOaksLab scripts.inc, givemon) and the
# lab's rival fight, a Lv 5 starter's experience, takes it to 6.
GIVEN_AT, STARTER_LEVEL = 5, 6
MOVE_SLOTS = 4          # MAX_MON_MOVES: a fifth move asks which to forget


def learnt(sp, lo, hi):
    """The moves `sp` learns by level above `lo` up to `hi`, in order (its own level-up
    list, MonTryLearningNewMove): it does not evolve on the way."""
    return [mv for l, mv in E.LEVELUP.get(sp, []) if lo < l <= hi]

SEATS = standin.PARTY_SIZE
_MOVE = {v["name"]: k for k, v in E.MOVES.items()}
_NAME = {v["name"]: k for k, v in E.SPECIES.items()}


def _known(member, prev, level, fought=0, picked_up=None):
    """Move consts a section's member surely knows at a stop inside the section: what
    it knew last section, its own level-up moves up to `level` (a pre-evolution's too:
    "Lv 15 (Magikarp)"), and the TMs and HMs the section teaches, once it has `fought`:
    the trainers met since the section began, or since it joined. The section's first
    fight is solved, and shown on its tile, with those moves, so they are taught by then;
    one whose TM the section itself picks up (`picked_up`: {move: the trainers met
    before it}, the section's moveJoins) from the first fight after that."""
    out = []
    for mv in member["moves"]:
        lv = re.match(r"Lv (\d+)", mv.get("src") or "")
        if mv["name"] in prev or mv.get("src") == "start" or (lv and int(lv[1]) <= level) \
                or (re.match(r"TM|HM", mv.get("src") or "") and fought > (picked_up or {}).get(mv["name"], 0)):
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


class Hand:
    """One run's answer. `run`: {stage: solved section}; `handed`: line root -> (stage,
    step) (standin.handed_over); `pc_on_walk`: sections.pc_on_walk."""
    def __init__(self, run, route, handed, pc_on_walk):
        self.run = {int(k): v for k, v in run.items() if v}
        self.steps = {st["stage"]: st["steps"] for st in route["stages"]}
        self.order, self.handed, self.caught = sorted(self.run), handed, caught(route)
        self.pcs = {s: [i for i, x in enumerate(self.steps[s]) if pc_on_walk(x)] for s in self.order}
        self.towns = {s: {i: pc_on_walk(self.steps[s][i])[0] for i in self.pcs[s]} for s in self.order}
        # the corner of each step's walk its PC is at: what comes before it is the stretch before
        self._field = {}                # (stage, step) -> field_moves.used
        self._loose = {}                # stage -> line roots of the fights the route does not place
        self.corner = {s: {i: pc_on_walk(self.steps[s][i])[1] for i in self.pcs[s]} for s in self.order}
        self._uses = {}
        # The Pokédex evolutions, in the sections the page makes them in: a stone one is
        # moved to where its stone is bought or found (stones.dex_rows, as compact.py)
        by_str = {str(k): v for k, v in self.run.items()}
        self.dex = stones.dex_rows(by_str, *stones.plan(by_str, route), route)
        # names the PC may not hold as caught: evolved for the Pokédex, or traded away
        self.gone = {r["from"] for rows in self.dex.values() for r in rows}
        self.gone |= {E.SPECIES[want]["name"] for _sp, want, *_ in P.INGAME_TRADES}
        self.kept = self._kept()
        self.starter = "SPECIES_" + next(iter(self.run.values()))["starter"].upper()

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
            at = self.handed.get(root, (-1, 0))
            met = lambda upto: sum(s["kind"] == "trainer" for s in self.steps[stage][:upto])
            # (one that joins mid-section is taught by its own first fight)
            fought = met(i) if at[0] != stage or met(i) > met(at[1]) else 0
            out.append({"species": t["species"], "name": t["name"], "level": level,
                        "moves": _known(t, prev.get(root, ()), level, fought, sec.get("moveJoins"))})
        if not any(C.line_root(m["species"]) == C.line_root(self.starter) for m in out):
            s = self._starter(stage, i)
            if s: out.append(s)
        bird = self._bird(stage, i)
        return out + ([bird] if bird and all(m["name"] != bird["name"] for m in out) else [])

    def _starter(self, stage, i):
        """The starter in a section that does not field it, while the party has never
        been full: at most five others handed over by then, so nobody has had to go to
        the PC (GiveMonToPlayer, src/pokemon.c). It knows what it was given with, at the
        level the first rival fight leaves it: it may be up to the section's by now.
        (One that fought past that fight has moves and levels this does not know.)"""
        root = C.line_root(self.starter)
        if any(C.line_root(t["species"]) == root for s in self.order if 0 < s <= stage for t in self.run[s]["team"]): return None
        got = {n for n, ats in self.caught.items() for at in ats if at[:2] < (stage, i)}
        others = {r for r, at in self.handed.items() if (0, 0) <= at < (stage, i)} - {root}
        if len(got | {n for n in others if n not in {C.line_root(_NAME[g]) for g in got}}) >= SEATS: return None
        return {"species": self.starter, "name": E.SPECIES[self.starter]["name"], "level": STARTER_LEVEL,
                "top": max(STARTER_LEVEL, self.run[stage]["level"]), "moves": list(E.default_moveset(self.starter, GIVEN_AT))}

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

    def _dex_form(self, name, stage):
        """(species const, level, evolved, moves) of the one caught as `name`, as `stage`
        starts: the Pokédex evolutions the page makes in the sections before it
        (`self.dex`: from, to, how) take it up its line, and a "level it to N" leaves it
        at N. None where a row of this very section evolves it: where in the section is
        the page's business, so its form at a stop is not sure.
        Its moves are its own: what a wild one of any level it is caught at knows
        (GiveBoxMonInitialMoveset, `_wild_moves`), then every move its form's level-up
        list gave it above the highest of those levels
        on the way (`learnt`; an evolved form's wild set is nothing it ever had). It holds
        four, and which four is the player's call: the guide says which one to keep."""
        (_st, _i, lo, hi), cur = self.caught[name][0], name
        sp, level, moves = _NAME[name], lo, list(_wild_moves(_NAME[name], lo, hi))
        known = hi                    # the level its moves are known from
        for st in self.order:
            rows = list(self.dex.get(st) or [])
            if st >= stage:
                if st == stage and any(r["from"] == cur for r in rows): return None
                break
            while (row := next((r for r in rows if r["from"] == cur), None)):
                rows.remove(row)
                to = re.search(r"level it to (\d+)", row.get("how") or "")
                if to and int(to[1]) > level:
                    moves += learnt(sp, max(known, level), int(to[1]))
                    level = known = int(to[1])
                cur, sp = row["to"], _NAME[row["to"]]
                # the move the evolved form has for the level it evolved at (src/evolution_scene.c)
                if to: moves += [mv for l, mv in E.LEVELUP.get(sp, []) if l == level]
        return sp, level, cur != name, list(dict.fromkeys(moves))

    def _raise_to(self, m):
        """`m` raised to each level its own level-up list gives it a sleep or paralysis
        move or False Swipe at (RAISED_FOR), short of the level it would evolve at: [member with
        `grind`: (from, to, seconds)]. It then knows what a wild one of that level
        knows: the move just learnt is among the four."""
        sp, out = m["species"], []
        evolves = min((P.evolve_level(sp, ev["to"], ev["param"]) for ev in E.EVOS.get(sp, [])
                       if ev["method"] == "LEVEL"), default=101)
        for lv, mv in E.LEVELUP.get(sp, []):
            if not m["level"] < lv < evolves or E.MOVES[mv]["effect"] not in RAISED_FOR: continue
            if mv in m["moves"] or any(c["level"] == lv for c in out): continue
            # what it had, and each move the levels bring: it holds four, so the page
            # says to learn this one (`keep`)
            moves = list(dict.fromkeys([*m["moves"], *learnt(sp, m["level"], lv)]))
            out.append({**m, "level": lv, "top": lv, "moves": moves,
                        "keep": len(moves) > MOVE_SLOTS, "learns": E.MOVES[mv]["name"],
                        "grind": (m["level"], lv, TC.grind_seconds(sp, m["level"], lv))})
        return out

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

    def is_raised(self, name):
        """Does the run raise the first one it catches of this name's line?"""
        return C.line_root(_NAME[name]) in self.kept

    def spare_gone(self, name, asked, trade):
        """Has the run no spare to hand over at an in-game trade (at `trade`: (stage,
        step)) that asks for `asked` and would catch a `name` for it? The route catches
        each species once. That one is no spare where it is the run's own of a line it
        keeps: the stop that hands the line over is the one that catches it, under that
        name (standin.caught_as). And a spare is `asked` no longer where a section up to
        the trade's evolves it on for the Pokédex (`dexEvos`; where the run keeps the
        line its own makes that evolution, spares.py)."""
        root = C.line_root(_NAME[name])
        first = next((at[:2] for at in self.caught.get(name, ())), None)
        if root in self.kept:
            return self.handed.get(root) == first and standin.caught_as(
                self.steps[first[0]][first[1]], root, _NAME) == name
        return any(e["from"] == asked for s in self.order if s <= trade[0]
                   for e in self.run[s].get("dexEvos") or [])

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
                         for r in self.dex.get(s2) or []}: return None
        if nxt and nxt["species"] != t["species"]: return None
        keeps = {m["name"] for m in nxt["moves"]} if nxt else None
        return {"species": t["species"], "name": t["name"], "level": t["level"],
                "top": max(t["level"], nxt["level"]) if nxt else t["level"],
                "moves": [_MOVE[m["name"]] for m in t["moves"] if keeps is None or m["name"] in keeps]}

    def window(self, stage, i):
        """(step of the last PC the walk passes up to step i, its town map, the step of
        the next PC after i or the section's length), or None with no PC before it in
        this section."""
        # a stage the run has no section for (verify.py's budget toys solve two): nobody along
        if stage not in self.pcs: return None
        before = [p for p in self.pcs[stage] if p <= i]
        if not before: return None
        after = next((p for p in self.pcs[stage] if p > i), len(self.steps[stage]))
        return before[-1], self.towns[stage][before[-1]], after

    def needed(self, stage, lo, hi):
        """Line roots the section needs in the party between the PC on the walk to step
        `lo` and the one on the walk to step `hi` (or the section's end): to fight, to
        lead a wild battle or to use a field move. A use is a (step, corner of its walk),
        a fight after the whole walk (strip.uses), so the walk to `hi` counts up to its
        PC and the walk to `lo` only from its own."""
        if stage not in self._uses:
            sec = self.run[stage]
            self._uses[stage] = strip.uses(sec, self.steps[stage], _NAME, R.battle_key, wild=True, field=True)
        first = (lo, self.corner[stage].get(lo, -1))
        last = (hi, self.corner[stage].get(hi, standin.NEVER))
        out = {r for r, at in self._uses[stage].items() if any(first <= (i, c) < last for i, c in at)}
        # a fight the route does not place (the Marowak ghost) could be anywhere in the section
        if stage not in self._loose:
            self._loose[stage] = standin.fighters(self.run[stage], self.steps[stage], R.battle_key).get(None, set())
        out |= self._loose[stage]
        # strip.uses gives a field move's first corner on each walk, which is all a seat
        # for the whole walk needs; here the walk is cut at its PC, so every use counts
        carries = {h["move"]: C.line_root(h["species"]) for h in self.run[stage].get("hms", []) if h.get("species")}
        for i in range(lo, min(hi + 1, len(self.steps[stage]))):
            if (stage, i) not in self._field: self._field[stage, i] = FM.used(self.steps[stage][i])
            out |= {carries[mv] for mv, spots in self._field[stage, i].items()
                    if mv in carries and any(first <= (i, c) < last for c, *_ in spots)}
        bird = (self.run[stage].get("standIn") or {}).get("bird")
        # a flight lands at its PC: the one to step lo is over before the visit, and the
        # one to step hi leaves with the party as the stretch had it
        if bird and any(self.steps[stage][i].get("fly") for i in range(lo + 1, min(hi + 1, len(self.steps[stage])))):
            out.add(C.line_root(bird["species"]))
        return out

    def fetch(self, stage, i):
        """[(member, kept?, {"step", "town", "until"})]: who can be fetched from the PC
        for a catch at step i: at the PC of step `step`, in `town`, to stay until the PC
        of step `until`. Whether there is a seat is `seat`'s to say, once the catch lines
        of the stretch are known."""
        win = self.window(stage, i)
        if not win: return []
        p, town, q = win
        if len(self.needed(stage, p, q)) >= SEATS: return []
        here = {C.line_root(t["species"]): t["name"] for t in self.run[stage]["team"]}
        how = {"step": p, "town": town, "until": q}
        out = []
        for root in sorted(self.kept - set(here)):
            if self.handed.get(root, (-1, 0)) >= (stage, p): continue
            m = self._last_fielded(root, stage)
            if m: out.append((m, True, how))
        wanted = {E.SPECIES[want]["name"] for _sp, want, *_ in P.INGAME_TRADES}
        for name, stops in sorted(self.caught.items()):
            root = C.line_root(_NAME[name])
            # of a line the run raises, the first caught is the raised one: only a second is as caught
            nth = 1 if root in self.kept or root in here else 0
            # nor one that shares its name with a member here: the line could not say which
            if len(stops) <= nth or stops[nth][:2] >= (stage, p) or name in here.values(): continue
            m = self._as_caught(name, nth)
            if not m and not nth and name not in wanted:
                # evolved for the Pokédex: the run raised it, and it is in the PC as that left it
                sp, level, evolved, moves = self._dex_form(name, stage) or (None, 0, False, ())
                form = E.SPECIES[sp]["name"] if sp else None
                if evolved and form not in wanted and form not in here.values() \
                        and not any(form == o["name"] for o, _, _ in out):
                    m = {"species": sp, "name": form, "level": level, "top": level,
                         "moves": moves, "role": True, "keep": len(moves) > MOVE_SLOTS,
                         "caughtAs": name}
            if not m or not m["moves"]: continue
            out.append((m, False, how))
            out += [(r, False, how) for r in self._raise_to(m)]
        return out

    def seat(self, stage, p, q, named):
        """Whose seat a fetched Pokémon takes between the PCs of steps p and q: the name
        of one of the section's team to leave in the PC, None where nobody need be named
        (fewer than six lines are wanted there), or False: no seat. Wanted are the lines
        the stretch needs (`needed`) and the ones its catch lines name (`named`: names).
        A core section carries its ledger's levels (`approach`, core.py; the
        maximalist's has none), which count every trainer's XP for its six: none of them
        is left behind where another seat is free, and never past a trainer."""
        sec = self.run[stage]
        want = self.needed(stage, p, q) | {C.line_root(_NAME[n]) for n in named}
        if len(want) >= SEATS: return False
        here = {C.line_root(t["species"]): t["name"] for t in sec["team"]}
        # (not one the Fly stand-in's plan or a helper's seat already has in the PC for
        # part of the section: it may not be in the party to leave)
        away = _may_be_boxed(sec)
        spare = [n for r, n in here.items() if r not in want and n not in away and self._since(stage, p, r)]
        if not sec.get("approach"): return spare[0] if spare else None
        six = {r for r in here if self.handed.get(r, (-1, 0)) < (stage, q)}
        if len(want | six) < SEATS: return None
        if any(self.steps[stage][j]["kind"] == "trainer" for j in range(p, q)): return False
        return spare[0] if spare else False

    def bench(self, stage, p, q, named, earlier=()):
        """For a legendary bird alone (balls.BIRDS): who of a core six sits out from the PC
        of step p to the one of step q, past trainers (`seat` says False there), so that a
        catcher has the seat. {"name", "from", "until", "back": the town it comes out in,
        "level": what it is by then where that is behind its log, else 0, "levels": {battle id: {name: level}} of the section's
        fights that go in at other levels than its log says}, or None.

        The one left is never one the stretch needs (`needed`: sent into a fight, leading a
        wild battle, using a field move) or a catch line names, nor whoever holds the Amulet
        Coin in this section. So every fight's log stands as it was replayed, as long as
        nobody goes into one at a lower level: the trainers' XP it misses goes to the five
        who are there, and it is behind when it comes back. `_benched` replays that to the
        League, with the benches made before this one (`earlier`), and only a bench that
        lowers no fighter, and that the levels have caught up with by the next section, is
        made. Of those, the one that changes the fewest levels; the Fly stand-in first,
        which is not one of the six and has no XP to miss."""
        sec = self.run[stage]
        if not sec.get("approach") or q >= len(self.steps[stage]): return None
        want = self.needed(stage, p, q) | {C.line_root(_NAME[n]) for n in named}
        if len(want) >= SEATS: return None
        how = {"from": p, "until": q, "back": self.towns[stage][q], "stage": stage}
        fly, away = sec.get("standIn") or {}, _may_be_boxed(sec)
        bird = fly.get("bird")
        if bird and bird["name"] in fly.get("start", ()) and not fly.get("events") \
                and C.line_root(bird["species"]) not in want \
                and (form := self._dex_form(bird["name"], stage)):
            # (by the name it has by then: its Pokédex evolution may be behind it)
            return {**how, "name": E.SPECIES[form[0]]["name"], "root": C.line_root(bird["species"]), "level": 0, "levels": {}}
        coin = sec.get("amulet") or {}
        holds = {coin.get("holds")} | {n for m in coin.get("moves") or [] for n in (m["to"], m["from"])}
        best = None
        for t in sec["team"]:
            root = C.line_root(t["species"])
            if root in want or t["name"] in away | holds or not self._since(stage, p, root): continue
            one = {**how, "name": t["name"], "root": root}
            got = self._benched([*earlier, one])
            if got and (best is None or got[0] < best[0]):
                best = (got[0], {**one, "level": got[1], "levels": got[2]})
        return best and best[1]

    def _benched(self, benches):
        """(how many levels shown change, the last bench's level as it comes back, its
        section's {battle id: {name: level}} that change), or None where somebody would go
        into a fight below the level its log was played at, or a later section would start
        at other levels. Two ledgers are played (core.CoreLedger): the run's own, and one
        where whoever is in the PC gets nothing of the XP."""
        import core
        avail, last = P.full_availability(), benches[-1]
        six = [r for r in self.run[self.order[-1]]["approach"]["levels"]]
        mine, theirs = core.CoreLedger(six), core.CoreLedger(six)
        out, came, slow = {}, None, False
        for s in [s for s in self.order if s >= min(b["stage"] for b in benches)]:
            sec = self.run[s]
            ap, behind = sec["approach"], {r: mine.exp[r] - theirs.exp[r] for r in mine.exp}
            for r, x in ap["exp"].items():
                # (a grind as the section starts is the run's; it is not made longer for this)
                mine.exp[r] = x; theirs.exp[r] = x - behind.get(r, 0.0)
            mine.pool, theirs.pool = ap.get("pool", 0.0), theirs.pool + ap.get("pool", 0.0) - mine.pool
            theirs._lv.clear()
            here = {t["name"]: C.line_root(t["species"]) for t in sec["team"] if C.line_root(t["species"]) in six}
            core_species = {t["species"] for t in sec["team"] if t["name"] in here}
            at = {R.battle_key(x["enc"].split(":")[-1]): i for i, x in enumerate(self.steps.get(s, ())) if x.get("enc")}
            for l in sec["log"]:
                if not l.get("levels"): continue
                i = at.get(R.battle_key(l["id"].split(":")[-1]))
                # a fight the route does not place could be in the stretch
                off = {b["root"] for b in benches if b["stage"] == s and (i is None or b["from"] <= i < b["until"])}
                for row in sec.get("training") or []:
                    # (a helper outside the six has no ledger: its grind moves none of theirs)
                    if row.get("before") != l["id"] or row["name"] not in here: continue
                    if here[row["name"]] in off: return None     # it is ground up for this very fight
                    mine.raise_to(here[row["name"]], row["to"]); theirs.raise_to(here[row["name"]], row["to"])
                fights = {x.get("by") for x in l["steps"]}
                now = {n: theirs.level(here[n]) for n in l["levels"] if here[n] not in off}
                if any(lv < l["levels"][n] for n, lv in now.items() if n in fights): return None
                if fights & {n for n in here if here[n] in off}: return None
                if s == last["stage"]:
                    if now != l["levels"]: out[l["id"]] = now
                    if came is None and i is not None and i >= last["until"]: came = now.get(last["name"])
                    slow |= now.get(last["name"], 99) < l["levels"].get(last["name"], 0)
                elif now != l["levels"] and not any(b["stage"] == s for b in benches): return None
                xp = core.battle_xp(l["steps"], l["kind"], core_species, avail)
                mine.credit(xp, {here[n] for n in l["levels"]})
                theirs.credit(xp, {here[n] for n in now})
        came = came if slow else 0
        logged = {l["id"]: l["levels"] for l in self.run[last["stage"]]["log"] if l.get("levels")}
        return sum(lv != logged[k][n] for k, by in out.items() for n, lv in by.items()), came, out
