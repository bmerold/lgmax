"""What each seat of Play's party strip holds at every stop.

sections.build_party_plans seats six per section and calls each by the form the section
uses. The route may hand one over only halfway (section 19's Krabby is caught at stop 55 of
60), and that one fights, and so evolves, only later still. `held` says from which stop each
seat is filled and what the player calls it until it is the section's form; `swap` words the
party change from one section to the next. Like field_moves.py this only annotates a solved
run: no level, party or battle changes.
"""
import collections
import constraints as C
import engine as E
import field_moves as FM
import route_order as R
import standin

STARTER_STOP = "Choose your starter"    # the route's own stop in Oak's lab
FLY = standin.FLY


def handed_over(route, avail, names, starter):
    """standin.handed_over, plus the stop where this run picks its starter."""
    got = standin.handed_over(route, avail, names)
    for st in route["stages"]:
        for i, step in enumerate(st["steps"]):
            if step["what"].startswith(STARTER_STOP): got[C.line_root(names[starter])] = (st["stage"], i)
    return got


def _caught_as(root, at, steps, names, picks=None, name=None):
    """The species a stop hands a line over as, where the section calls it `name`. A fossil's
    stop names none: the lab revives the first form
    (data/maps/CinnabarIsland_PokemonLab_ExperimentRoom/scripts.inc)."""
    n = FM.handed_as(steps[at[0]][at[1]], root, names, picks, name)
    return names[n] if n else root


def _older(a, b):
    """Is `a` an earlier form of `b`?"""
    return a != b and any(ev["to"] == b or _older(ev["to"], b) for ev in E.EVOS.get(a, []))


def _traded(sec, form, got, stage, names):
    """{line root: species} of the section's members the player has one trade short of the
    form it fields. A link trade takes no battle, only a PC with the Pokémon in the party
    (the Cable Club upstairs: CableClub_EventScript_*, data/scripts/cable_club.inc), so it
    is made as the section starts, the way its Pokédex evolutions are. A core's Golem had no
    fight in the section that first seated it: a line there put a "Graveler" in the PC for an
    in-game trade, and the next section took a "Golem" out. Not one handed over here, which
    its seat names as caught, nor one a stand-in bird keeps in the PC to the section's end."""
    fly, line = sec.get("standIn") or {}, lambda n: C.line_root(names[n])
    kept = {line(n) for n in fly.get("away") or []} \
        - {line(x["as"]) for e in fly.get("events") or [] for x in e["in"]}
    return {r: m["species"] for m in sec["team"] if (r := C.line_root(m["species"])) not in kept
            and got.get(r, (-1, 0))[0] < stage
            and any(ev["to"] == m["species"] and ev["method"].startswith("TRADE")
                    for ev in E.EVOS.get(form.get(r), []))}


def uses(sec, steps, names, battle_key, wild=False, field=False):
    """line root -> every (step, corner) of the section it fights a trainer at and, as asked,
    leads the wild battles at (anyone else can) or carries a field move at. A fight comes after
    the whole walk to it, a flight before."""
    out = collections.defaultdict(list)
    sent = standin.fighters(sec, steps, battle_key)
    leads = {w["map"]: C.line_root(names[w["lead"]]) for w in sec.get("wildPlan", []) if wild}
    carries = {h["move"]: C.line_root(h["species"]) for h in sec.get("hms", []) if h.get("species")}
    for i, step in enumerate(steps):
        for r in sent.get(i, ()): out[r].append((i, standin.NEVER))
        for c, p in enumerate(step["path"]):
            if p[0] in leads: out[leads[p[0]]].append((i, c))
        if not field: continue
        for mv, at in FM.used(step).items():
            # every one of them: a walk from Route 12's water to Route 6's pond passes
            # Lavender's PC between the two, and its surfer was put away there for a trade
            if mv in carries: out[carries[mv]].extend((i, c) for c in sorted({c for c, *_ in at}))
        if step.get("fly") and FLY in carries: out[carries[FLY]].append((i, -1))
    return out


def _sat_out(sec, names):
    """Line roots of the section's members that are in the PC all through it, a stand-in bird
    having their seat: standin.plan's `away`, less whoever one of its events takes out."""
    fly = sec.get("standIn") or {}
    line = lambda n: C.line_root(names[n])
    return {line(n) for n in fly.get("away") or []} \
        - {line(x["as"]) for e in fly.get("events") or [] for x in e["in"]}


def held(run, route, got, names, battle_key, evolved, stones, picks=None):
    """({stage: its party plan as the player has it}, {stage: {line root: the species the
    player has as it starts}}, {stage: the same before the section's Pokédex evolutions and
    trades, which one in the PC can't make until it comes out}). Each seat gains
      joins   the step that hands it over in this section, or None
      was     what it is called until step `until` (None: all section), or None
    and a fill-in kept for later is called by the form the player really has.

    A fighter handed over here is still as caught until its first battle: that is what it is
    trained for. One whose stone is bought here (`stones`: {species: (stage, step)}) is the
    earlier form until the shop. Nobody trains a fill-in, so it is the form it was last
    fielded in, was caught in, or reached through the guide's Pokédex evolutions (`evolved`:
    {stage: [(from, to)]}, which are done as a section starts)."""
    steps = {st["stage"]: st["steps"] for st in route["stages"]}
    out, forms, boxed, form = {}, {}, {}, {}    # form: line root -> the species the player has
    for stage in sorted(int(s) for s, sec in run.items() if sec):
        sec = run.get(stage) or run[str(stage)]
        for r, at in got.items():
            if at[0] < stage and r not in form: form[r] = _caught_as(r, at, steps, names, picks)
        boxed[stage] = dict(form)
        # of rows that branch (Eevee's stones), the player's one takes the row to the form fielded next
        fielded = {C.line_root(m["species"]): m["species"] for s in sorted(map(int, run), reverse=True) if s >= stage
                   for m in (run.get(s) or run.get(str(s)) or {"team": []})["team"]}
        away = lambda to, want: want and to != want and not _older(to, want)
        rows = sorted(evolved.get(stage, []), key=lambda x: bool(away(x[1], fielded.get(C.line_root(x[0])))))
        while (row := next((x for x in rows if form.get(C.line_root(x[0])) == x[0]), None)):
            rows.remove(row); form[C.line_root(row[0])] = row[1]
        forms[stage] = {**form, **_traded(sec, form, got, stage, names)}
        used = uses(sec, steps[stage], names, battle_key, wild=True)
        plan = out[stage] = []
        caught = {}             # line root -> the form this section's stop hands the plan's own over as
        for p in sec.get("partyPlan", []):
            p = {**p, "joins": None, "was": None, "until": None}
            plan.append(p)
            r, here = C.line_root(p["species"]), got.get(C.line_root(p["species"]), (-1, 0))
            now = form.get(r)
            if here[0] == stage:
                p["joins"], now = here[1], _caught_as(r, here, steps, names, picks, p["name"])
                caught[r] = now
            if p["role"] == "next":
                if now and _older(now, p["species"]):
                    p.update(species=now, name=E.SPECIES[now]["name"], becomes=p.get("becomes") or p["name"])
                continue
            shop = stones.get(p["species"], (None, 0))
            if shop[0] == stage:
                # the stone is used as soon as both are in hand
                until, now = max(shop[1], here[1] + 1 if here[0] == stage else 0), next(
                    a for a, evs in E.EVOS.items() if any(ev["to"] == p["species"] for ev in evs))
                if until >= len(steps[stage]): until = None
            elif here[0] == stage:
                until = next((i for i, _ in sorted(used[r]) if i > here[1]), None)
            else: continue
            if _older(now, p["species"]) and until != 0:
                p.update(was=E.SPECIES[now]["name"], until=until)
        # one that goes straight to the PC for the rest of the section has trained for nothing yet
        idle = {C.line_root(p["species"]) for p in plan if p["joins"] is not None and p["was"] and p["until"] is None}
        # nor has one that a stand-in bird's seat kept in the PC from the section's start to its
        # end: a core's level is its share of the pooled experience (core.CoreLedger), which
        # can pass an evolution level while it is away. A Rhyhorn boxed for Doduo was listed
        # as a Rhydon a section later, and the line that took it out named a Rhydon nobody had
        idle |= _sat_out(sec, names)
        for m in sec["team"]:
            if C.line_root(m["species"]) not in idle: form[C.line_root(m["species"])] = m["species"]
        # A Pokédex evolution the section lists for a Pokémon it hands over is made once that
        # one is in hand, so the next section has it evolved, in the party or in the PC. A
        # core's Psyduck caught at the end of section 19 for its Golduck went into the PC a
        # stop later, and section 20 took a "Psyduck" out where the PC held the trade's too.
        for r, at in got.items():
            if at[0] != stage or r in form: continue
            was = caught.get(r) or _caught_as(r, at, steps, names, picks)
            while (row := next((x for x in rows if x[0] == was), None)):
                rows.remove(row); was = form[r] = row[1]
            # and of two forms a stop lists (Diglett's Cave), its own is the one its seat named
            if r in caught: form[r] = was
    return out, forms, boxed


def seats(row, at, done, pc=False):
    """[pool index of the name each seat shows, None for a free one] at stop `at` of a packed
    section, as the app's seatPlan draws them: `done` at the stop itself rather than on the
    walk there, `pc` once that walk has made its PC visit (a stand-in's swap, or a field-move
    helper put back)."""
    def seat(p):
        joins, was, until, *late = p[6] if len(p) > 6 and p[6] else (-1, -1, -1)
        # one whose slot a spare had comes out of the PC on the walk to `joins` (spares.py)
        if joins >= 0 and not (at > joins or (at == joins and (done or (late and pc)))): return None
        return was if was != -1 and (until < 0 or at < until) else p[0]
    si = row.get("si")
    if si and si[9]:
        party = list(si[9])
        for stop, how, _, ins, outs, *_ in si[11]:
            if stop > at or (stop == at and not (done or (pc and how == 0))): break
            if how == 2: continue
            party = [n for n in party if n not in outs]
            party += [x[1] for x in ins if x[1] not in party]
        of = {p[0]: p for p in row["pp"]}
        return benched(row, [seat(of[n]) if n in of else n for n in party], at, done, pc)
    out = [seat(p) for p in row["pp"]]
    for e in [*row.get("em", []), *row.get("ch", [])]:
        if not e[9] or at < e[9][0] or (at == e[9][0] > 0 and not done): continue
        if e[6] and e[6][0] >= 0 and (at > e[6][0] or (at == e[6][0] and pc)): continue
        name = e[1] if e[8] == -1 else e[8]
        if e[9][1] < 0: out.append(name)
        else: out[e[9][1]] = name
    return benched(row, out, at, done, pc)


def benched(row, names, at, done, pc):
    """`names` with each one a core six leaves in the PC for a bird's catcher (`bw`,
    inhand.Hand.bench) given over to that catcher, from the one PC visit to the other."""
    here, si = done or pc, row.get("si") or []
    # (the stand-in is seated under the name it was caught as; `bw` has the one it goes by)
    names = [si[12] if len(si) > 12 and n == si[0] else n for n in names] if row.get("bw") else names
    for out, back, who, catcher in row.get("bw", []):
        if (at > out or (at == out and here)) and not (at > back or (at == back and here)):
            names = [catcher if n == who else n for n in names]
    return names


def told(row):
    """Pool indexes of the names whose coming or going as a section starts another line
    already words: a field-move helper, and the fill-in put in the PC for it."""
    return {n for k in ("em", "ch") for e in row.get(k, []) if e[9] and not e[9][0]
            for n in (e[1], e[9][2])} - {-1}


def change(prev, row, line):
    """(names that go in the PC, names that come out) between the strip at the end of one
    packed section and the start of the next, as pool indexes, less what is `told`
    elsewhere. `line` gives a name's line root: evolving is no party change."""
    last = sum(len(leg["rt"]) for leg in prev["legs"]) - 1
    was = [n for n in seats(prev, last, True, True) if n is not None]
    now = [n for n in seats(row, 0, False) if n is not None]
    skip = {line(n) for n in told(row)}
    had, has = {line(n) for n in was} | skip, {line(n) for n in now} | skip
    return [n for n in was if line(n) not in has], [n for n in now if line(n) not in had]


def _last_town(steps, pc_on_walk):
    """The last town with a PC these steps walk through."""
    for step in reversed(steps):
        for p in reversed(step["path"]):
            if not p[0].startswith("Route") and (pc := pc_on_walk({**step, "fly": None, "path": [p]})): return pc[0]


def _next_door(a, b):
    """Do these two outdoor maps join on foot? (map.json's connections)"""
    return any(c["map"] == b_id for b_id in [R.maps()[b]["id"]] for c in R.maps()[a].get("connections") or [])


ON_THE_WAY, GO_BACK, WALK_THERE = 0, 1, 2


def swap_at(stage, came, joins, used, steps, pc_on_walk):
    """(how, route step, town) of the PC visit to make that change at. It is the section's
    first (ON_THE_WAY), if nobody who comes out (`came`, line roots) is needed sooner, and nobody is handed over
    sooner (`joins`, steps): a full party would send that one to the PC. Else
    it is the last town before the section (GO_BACK), or, where only the flight to a town
    next door needs one of them, that town on foot (WALK_THERE). None: the section passes no
    PC, and nothing in it needs one. `steps` is the route's, by section."""
    first = next(((i, *pc[::-1]) for i, s in enumerate(steps[stage]) if (pc := pc_on_walk(s))), None)
    need = min([at for r in came for at in used.get(r, ())] + [(i, standin.NEVER) for i in joins],
               default=(standin.NEVER, 0))
    if first and first[:2] <= need: return ON_THE_WAY, first[0], first[2]
    if need[0] == standin.NEVER: return None
    before = [s for st in sorted(steps) if st < stage for s in steps[st]]
    back, here = _last_town(before, pc_on_walk), before[-1]["map"]
    if need == (0, -1) and not here.startswith(back) and _next_door(here, first[2]):
        return WALK_THERE, 0, first[2]
    return GO_BACK, 0, back
