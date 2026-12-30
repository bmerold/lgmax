"""Where the route's other catches go, so that the seats Play's strip promises are free.

The route catches every species for the Pokédex, not only the ones a plan seats, and the game
puts each catch in the first open slot (GiveMonToPlayer, src/pokemon.c). Six along already
means the next one goes to the PC, so a spare Zubat can take the seat the strip keeps for
Geodude. `settle` walks one packed run with those spares counted, and says what to do only
where it matters: which spares to put away at the last PC before a seat is needed, or, where
the spare is caught after that PC, when the planned Pokémon really joins. A spare the plan
wants later is the same Pokémon; a second one of its line is not.

An in-game trade takes a Pokémon out of the party (EventScript_ChooseMonForInGameTrade calls
ChoosePartyMon, data/event_scripts.s), so the one it asks for has to be along, not in the PC.
The walk hands over a spare of that name. Where there is none it has the player catch one
more at the last stop that has it (`tc`); where it is in the PC it comes out at the last PC
before the trade (the sixth field of a `bx` line), and with six along one of them waits in
the PC until the next one after it.

Like strip.py this only annotates a solved run: no level, party or battle changes.
"""
import collections, re
import constraints as C
import engine as E
import field_moves as FM
import standin
import strip

PARTY_SIZE = standin.PARTY_SIZE
GIVE = re.compile(r"\(give (.+?)\)")
TRADE = re.compile(r"Trade for (.+?) \(give (.+?)\)")


def surplus(party, spare, lent):
    """How many spares go in the PC for those coming back out of it to fit. None, where the
    party has shrunk since: a negative count would slice all but the last few off the list."""
    return max(0, party + spare + lent - PARTY_SIZE)


class Spare:
    """A catch no seat holds. `first`: it is the one of its line that a plan can seat later.
    `trade`: the (section, step) of the in-game trade it was caught to be handed over at.
    `id` tells it from the others of its name, `since` counts the PC visits before it went in."""
    def __init__(self, root, name, first, id=None, trade=None):
        self.root, self.name, self.first, self.id, self.trade, self.since = root, name, first, id, trade, 0


def receipts(step, names, picks):
    """Names of the Pokémon a route stop puts in the party or the PC, one each. `picks`: the
    run's one-time choices by display name (its fossil, its Dojo Pokémon)."""
    if step["kind"] == "catch": return [n for n, _ in standin.species_of(step)]
    # the lab revives the Old Amber and the Mt. Moon fossil; its stop names neither. The other
    # stops in that building are in-game trades (CinnabarIsland_PokemonLab_*)
    if step["map"] == standin.FOSSIL_LAB and not GIVE.search(step["what"]): return ["Aerodactyl", picks["fossil"]]
    got = sorted(standin.received(step, names))
    return [n for n in got if n == picks["dojo"]] if "pick one" in step["what"] else got


def trade_source(steps, names, s, i, name):
    """(section, step, name) of the last catch before a trade stop that has the Pokémon it
    asks for or, where no grass or water has it, the form of it nearest to that. `steps`: the
    route's steps by section. It is the route's alone, so balls.py plans its Poké Balls."""
    forms = [names[name]]
    while before := next((a for a, evs in E.EVOS.items() if any(ev["to"] == forms[-1] for ev in evs)), None):
        forms.append(before)
    stops = [(t, j, x) for t in sorted(steps) if t <= s for j, x in enumerate(steps[t])
             if (t, j) < (s, i) and x["kind"] == "catch"]
    for form in forms:
        n = E.SPECIES[form]["name"]
        if at := next(((t, j, n) for t, j, x in reversed(stops) if n in [m for m, _ in standin.species_of(x)]), None):
            return at


class Run:
    """One packed run and what is needed to walk it. `rows` are its packed sections by number,
    `at` the packed stop of each route step, `needs` strip.uses without the wild battles."""
    def __init__(self, rows, steps, at, needs, got, forms, in_pc, names, pool, S, pc_on_walk, picks):
        self.picks = picks
        self.rows, self.steps, self.at, self.needs = rows, steps, at, needs
        self.got, self.forms, self.in_pc = got, forms, in_pc
        self.names, self.pool, self.S = names, pool, S
        self.pc_on_walk, self.order = pc_on_walk, sorted(rows)
        self.pcs = {s: [pc_on_walk(x) for x in steps[s]] for s in self.order}
        self.box, self.why, self.boxed, self.first, self._ahead = set(), {}, {}, {}, {}
        # the in-game trades: extra = trade -> (section, step, name) of one more catch for it;
        # bring = PC visit -> {trade: the spare to have along from there}; room = the catches
        # that go to the party, there being no PC between them and their trade
        # (tight: their trades); stuck = the trades whose Pokémon nobody can make room for
        self.extra, self.bring, self.room, self.stuck, self.tight = {}, {}, set(), set(), {}
        self.lend = {}      # PC visit -> how many more of the party to put in for those trades

    def line(self, i): return C.line_root(self.names[self.pool[i]])

    def now(self, root, s, name):
        """What the player calls the plan's own Pokémon of a line as section `s` starts."""
        sp = self.forms[s].get(root)
        return E.SPECIES[sp]["name"] if sp else name

    def stored(self, root, s, name):
        """The same for one that is in the PC then."""
        sp = self.in_pc[s].get(root)
        return E.SPECIES[sp]["name"] if sp else name

    def ahead(self, s):
        """The lines the page still seats from section `s` on."""
        if s not in self._ahead:
            later = self.ahead(min(t for t in self.order if t > s)) if s != self.order[-1] else frozenset()
            row = self.rows[s]
            self._ahead[s] = later | {self.line(n) for n in [p[0] for p in row["pp"]]
                                      + [e[1] for k in ("em", "ch") for e in row.get(k, [])]}
        return self._ahead[s]

    def called(self, x, s):
        """What the player calls a spare in section `s`."""
        return self.now(x.root, s, x.name) if x.first and self.got[x.root][0] < s else x.name

    def swaps(self):
        """The party change into each section (`sw`), from the strips as they stand: [how, stop,
        town, names to put in the PC, [name, the section's name for it] to take out]."""
        for a, b in zip(self.order, self.order[1:]):
            row = self.rows[b]
            row.pop("sw", None)
            out, came = strip.change(self.rows[a], row, self.line)
            if not (out or came): continue
            joins = [g[1] for p in row["pp"] if out and (g := self.got.get(self.line(p[0]), (-1, 0)))[0] == b]
            held = lambda n: self.S(self.now(self.line(n), b, self.pool[n]))
            swap = strip.swap_at(b, {self.line(n) for n in came}, joins, self.needs[b],
                                 self.steps, self.pc_on_walk)
            if not swap:
                # no PC, and nobody who would come out fights or is needed on the way: the
                # party stays as it is, so the strip shows those who are really along. They take
                # the same places: a field-move helper's row gives its own by position
                level = {p[0]: p[4] for p in self.rows[a]["pp"]}
                stay = [[held(n), 2, [], 0, level.get(n, 0), -1, 0] for n in out]
                for n in came:
                    i = next(i for i, p in enumerate(row["pp"]) if p[0] == n)
                    if stay: row["pp"][i] = stay.pop(0)
                    else: del row["pp"][i]
                row["pp"] += stay
                continue
            how, step, town = swap
            stored = lambda n: self.S(self.stored(self.line(n), b, self.pool[n]))
            row["sw"] = [how, self.at[b][step], town, [held(n) for n in out], [[stored(n), n] for n in came]]

    def walk(self):
        """Walk the run with every catch counted. Returns the first seat it finds taken, as
        (section, step, line root, the last PC visits with the same spares along), or None. A
        visit is (section, step), with step -1 for one made as the section starts."""
        party, spare, away, last, caught = set(), [], [], [], True
        # away: the spares in the PC; twins: the names of those of a line as its own one comes out
        self.boxed, self.first, self.missing, self.twins = {}, {}, [], {}
        # stored: the PC's first ones of their lines that no section has seated yet
        stored, self.visits, self.brought, self.along = [], [], {}, set()
        # lent: line root -> name of each of the party put in the PC for a trade's Pokémon,
        # until the trade `due` is made; holding: the PC visit that Pokémon came out at
        # (`home`: the PC visit they come out again at, None for a walk back after the trade)
        lent, due, home, holding, self.lends, self.back, self.owed = {}, None, None, None, {}, {}, None
        lent_in = {}        # line root -> the section it was put in the PC in
        handed = set()      # the lines whose first one went to an in-game trade
        for s in self.order:
            row, at = self.rows[s], self.at[s]
            for frm, to, *_ in row["de"]:
                # the plan's own Pokémon of the line makes this evolution, or else a spare does
                frm, to = self.pool[frm], self.pool[to]
                root = C.line_root(self.names[to])
                mine = None if root in handed else self.now(root, s, None)
                grows = lambda a, b: C.evolves_into(self.names[a], self.names[b])
                was = self.now(root, max(t for t in self.order if t < s), None) if mine and s != self.order[0] else None
                # (not where its own becomes `to` in this section, or passes through it: a kept
                # Nidoran♂ is no Nidorino for the row that uses a Moon Stone on one)
                into = {self.pool[d[1]]: self.pool[d[0]] for d in row["de"]}
                source = frm
                while source != mine and source in into: source = into[source]
                own = mine and (mine == to or source == mine or was and grows(was, to) and grows(to, mine))
                if not own \
                        and (x := next((x for x in away + spare if x.name == frm and not x.trade), None)): x.name = to
            how, stop, _, outs, ins = row.get("sw") or [0, 0, 0, [], []]
            outs, ins = {self.line(n) for n in outs}, {self.line(x[1]) for x in ins}
            rank = {self.line(p[0]): (p[1], p[3]) for p in row["pp"]}
            def want(k, done, pc):
                seats = {self.line(n) for n in strip.seats(row, k, done, pc) if n is not None}
                # the strip shows a change at the section's start, the player makes it at the PC
                return seats if how or not (outs or ins) or (k, done or pc) >= (stop, True) else seats - ins | outs
            def visit(i):
                nonlocal last, caught
                last, caught = ([] if caught else last) + [(s, i)], False
                self.visits.append((s, i))
                if lent and not due and home == (s, i) and (bad := giveback(i, True)): return bad
                bring = self.bring.get((s, i), {})
                # one a trade needs before the next PC stays along
                out = [x for x in spare if x.id not in bring.values()] if (s, i) in self.box else []
                if out:
                    self.boxed[s, i] = [self.S(self.called(x, s)) for x in out]
                    for x in out:
                        x.since = len(self.visits) - 1
                        (stored if x.first else away).append(x); spare.remove(x)
            def fetch(i):
                """Take out what the trades before the next PC ask for. With six along one of
                them goes in for each, until the last of those trades. -> what can't be done."""
                nonlocal due, home, holding
                bring = self.bring.get((s, i), {})
                for trade, mine in bring.items():
                    x = next((x for x in away + stored if x.id == mine), None)
                    if not x: continue
                    self.brought.setdefault((s, i), []).append(
                        (trade, self.S(self.stored(x.root, s, x.name) if x.first else x.name)))
                    (stored if x.first else away).remove(x); spare.append(x)
                if bring: holding = s, i
                short = len(party) + len(spare) - PARTY_SIZE + (self.lend.get((s, i), 0) if bring else 0)
                if short <= 0: return
                fail = s, i, None, [(s, i)], max(bring)
                if (s, i) not in self.box and any(x.id not in bring.values() for x in spare): return fail
                # a fill-in that would come out of the PC at this visit stays there instead
                if fresh := [r for r in party - before if rank.get(r, (0, 0))[0] == 2]: return "idle", s, fresh[-1]
                shown = {self.line(n): n for n in strip.seats(row, at[max(i, 0)], i < 0, True) if n is not None}
                free = self.lendable(s, i, max(bring), [r for r in shown if r in party & before], rank, leads.values())[:short]
                if len(free) < short: return fail
                for r, _ in free: party.discard(r); lent[r] = self.in_hand(r, s, i, shown[r], leads); lent_in[r] = s
                due, self.lends[s, i] = max(bring), [lent[r] for r, _ in free]
                self.owed = due
                home = next((w for _, w in free if not w), free[0][1])
            def giveback(i, at_pc):
                """Those put in the PC for a trade come out again, and as many of the spares
                go in: at a PC on the way, or on a walk back to the last one after the trade."""
                nonlocal due
                k, staying = at[max(i, 0)], self.bring.get((s, i), {}).values() if at_pc else ()
                gone = [x for x in reversed(spare) if x.id not in staying][:surplus(len(party), len(spare), len(lent))]
                if len(gone) < surplus(len(party), len(spare), len(lent)): return s, i, None, [], self.owed
                for x in gone:
                    x.since = len(self.visits) - 1
                    (stored if x.first else away).append(x); spare.remove(x)
                shown = {self.line(n): n for n in strip.seats(row, k, not at_pc, True) if n is not None}
                for r in lent: self.twins[s, k, r] = {x.name for x in away if x.root == r}
                # one that waited into a later section is in the PC as that section has it:
                # a Pokédex evolution listed where it was caught is made by then (strip.held)
                as_stored = lambda r, n: n if lent_in[r] == s else self.S(self.stored(r, s, self.pool[n]))
                self.back[s, i, at_pc] = (self.visits[-1], [self.S(self.called(x, s)) for x in gone],
                                          [[as_stored(r, n), shown.get(r, n)] for r, n in lent.items()])
                party.update(lent); lent.clear(); due = None
            def seat(roots, i, got):
                nonlocal party
                roots = roots - set(lent)
                party &= roots
                new = sorted(roots - party, key=lambda r: rank.get(r, (3, 0)))
                mine = {}
                for r in new:
                    if r in got: mine[r] = got.pop(r)
                for r in new:
                    if r not in mine and (x := next((x for x in spare if x.root == r and x.first), None)):
                        spare.remove(x)       # along already, so it needs no more room
                        self.along.add((s, r))
                    elif r not in mine:
                        self.twins[s, at[max(i, 0)], r] = {x.name for x in away if x.root == r}
                        stored[:] = [x for x in stored if x.root != r]
                    if len(party) + len(spare) >= PARTY_SIZE:
                        return ("lend", holding) if holding else (s, i, r, last)
                    party.add(r)
                if mine and got and len(party) + len(spare) + len(got) > PARTY_SIZE:
                    self.first[s, i] = [self.S(n) for n in mine.values()]
            leads = {w[0]: self.line(w[1]) for w in row["wp"]}
            before = set(party)
            started = how or any(e[9] and not e[9][0] and e[5] for e in row.get("em", []))
            if bad := (started and visit(-1)) or seat(want(0, False, False), -1, {}) or (started and fetch(-1)): return bad
            for i, step in enumerate(self.steps[s]):
                k, pc = at[i], self.pcs[s][i]
                before = set(party)
                if pc:
                    if bad := visit(i) or seat(want(k, False, True), i, {}) or fetch(i): return bad
                for c, p in enumerate(step["path"]):
                    lead = next((r for m, r in leads.items() if self.pool[m] == p[0]), None)
                    if lead and lead not in (party if not pc or c >= pc[1] else before):
                        self.missing.append((s, i, p[0], lead))
                got = collections.OrderedDict()
                # a stop may list two forms of a line: the plan's is the one a stand-in's line names
                said = {self.line(x[1]): self.pool[x[0]] for e in (row.get("si") or [0] * 12)[11] or []
                        if e[0] == k and e[1] for x in e[3]}
                # else the one its seat names, or the one standin.caught_as says is raised
                named = {self.line(p[0]): self.pool[p[6][1] if p[6] and p[6][1] != -1 else p[0]] for p in row["pp"]}
                for n in receipts(step, self.names, self.picks):
                    r = C.line_root(self.names[n])
                    raised = said.get(r) or FM.handed_as(step, r, self.names, self.picks, named.get(r)) or n
                    main = self.got.get(r) == (s, i) and r not in got and raised == n
                    got[r if main else n] = Spare(r, n, main, (s, i, n))
                for trade, (cs, ci, n) in self.extra.items():
                    if (cs, ci) == (s, i):
                        got["trade", trade] = Spare(C.line_root(self.names[n]), n, False, (s, i, trade), trade)
                if give := GIVE.search(step["what"]):
                    # the one handed over leaves its slot to the one that comes back
                    mine = self.giver((s, i), give[1], spare, away, stored)
                    if not mine:
                        if (s, i) not in self.extra and (src := self.source(s, i, give[1])):
                            return "catch", (s, i), src
                    elif mine in spare:
                        spare.remove(mine)
                        if mine.first: handed.add(mine.root)
                        if holding and (s, i) >= max(self.bring.get(holding) or [(s, i)]): holding = None
                    elif (s, i) in self.stuck:
                        (stored if mine.first else away).remove(mine)
                        if mine.first: handed.add(mine.root)
                    else: return "bring", (s, i), mine
                names = {r: x.name for r, x in got.items()}
                if bad := seat(want(k, True, True), i, names): return bad
                # one whose trade comes before the next PC goes to the party ahead of the others
                left = sorted((got[r] for r in names), key=lambda x: x.id not in self.room)
                more = left[:max(0, PARTY_SIZE - len(party) - len(spare))]
                if tight := next((x for x in left if x.id in self.room and x not in more), None):
                    return s, i, None, last, tight.trade or next(t for t, x in self.tight.items() if x == tight.id)
                spare += more
                for x in left:
                    if x not in more: x.since = len(self.visits); (stored if x.first else away).append(x)
                caught = caught or bool(more)
                if due == (s, i):
                    due = None
                    if not home and (bad := giveback(i, False)): return bad
        return None

    def giver(self, trade, name, spare, away, stored):
        """The spare an in-game trade takes: the one caught for it, else another of that name
        which is not the first of its line, else that first one where the page has no more
        use for it. None: the player has none to give."""
        s = trade[0]
        if x := next((x for x in spare + away if x.trade == trade), None): return x
        for where in (spare, away):
            if x := next((x for x in reversed(where) if not x.first and not x.trade and x.name == name), None): return x
        # the Pokédex may still want the first one's evolution (a `de` row of a later section)
        grows = any(self.pool[d[0]] == name for t in self.order if t > s for d in self.rows[t]["de"])
        return next((x for x in spare + stored if x.first and x.root not in self.ahead(s) and not grows
                     and self.called(x, s) == name), None)

    def lendable(self, s, i, trade, along, rank, leads):
        """[(line root, PC visit)] for those of the party that can wait in the PC from the
        visit at step `i` of section `s` until after the trade: no fight or field move of
        theirs comes before the PC visit given, the next one on the way after the trade. A
        visit of None is a walk back to the same PC right after the trade, which is only
        said of a trade in that PC's town. Those first who need no walk back, then a
        fill-in, then whoever leads no wild battles."""
        ts, ti = trade
        nxt = next(((t, j) for t in self.order if t >= ts for j, pc in enumerate(self.pcs[t]) if pc and (t, j) > trade), None)
        near = ts == s and self.steps[ts][ti]["map"].startswith(self.town(s, i))
        lo = (s, i, self.pcs[s][i][1]) if i >= 0 else (s, -1, 0)
        def free(r, hi):
            return not any(lo <= (t, *u) <= hi for t in self.order if s <= t <= hi[0] for u in self.needs[t].get(r, ()))
        def stays(r, last):
            """The same six from that PC on, so no party change words this one."""
            span = [t for t in self.order if s <= t <= last]
            return all(r in {self.line(p[0]) for p in self.rows[t]["pp"]} for t in span) \
                and not any(r in {self.line(n) for n in sw[3]} | {self.line(x[1]) for x in sw[4]}
                            for t in span[1:] for sw in [self.rows[t].get("sw")] if sw)
        out = []
        for r in along:
            if nxt and stays(r, nxt[0]) and free(r, (*nxt, self.pcs[nxt[0]][nxt[1]][1])): out.append((r, nxt))
            elif near and free(r, (ts, ti, standin.NEVER)): out.append((r, None))
        return sorted(out, key=lambda x: (not x[1], rank.get(x[0], (0, 0))[0] != 2, x[0] in leads))

    def in_hand(self, r, s, i, seat, leads):
        """What the player calls the party's own Pokémon of a line at the PC visit of step `i`
        in section `s`, where its seat shows `seat`. The seat has the section's form from its
        first stop, but a level-up evolution comes with the first battle the section trains it
        for (strip.held): until it has fought a trainer, led a wild battle or used a field
        move here, which the page names it for, it is what it came in as. A core's Rhyhorn was put in the PC for a trade as the section that fields
        its Rhydon started, and the line said to put "Rhydon" in. `leads`: the section's wild
        leads, {pool index of a map: line root}."""
        # one caught here, or whose stone is bought here, changes name at a stop its seat
        # already follows (strip.held's `was` and `until`)
        if any(p[6] and p[6][1] != -1 for p in self.rows[s]["pp"] if self.line(p[0]) == r): return seat
        if i >= 0:
            pc = (i, self.pcs[s][i][1])
            mine = {self.pool[m] for m, lead in leads.items() if lead == r}
            if any(u < pc for u in self.needs[s].get(r, ())) \
                    or any(p[0] in mine and (j, c) < pc for j in range(i + 1)
                           for c, p in enumerate(self.steps[s][j]["path"])): return seat
        return self.S(self.now(r, s, self.pool[seat]))

    def source(self, s, i, name):
        """(section, step, name) of the one more catch a trade stop can ask for."""
        return trade_source({t: self.steps[t] for t in self.order}, self.names, s, i, name)

    def late(self, s, i, r):
        """Seat a Pokémon at the first PC after the stop that hands it over, because a spare has
        its slot there. False where a fight or a field move needs it sooner."""
        row, at = self.rows[s], self.at[s]
        q = next((j for j in range(i + 1, len(at)) if self.pcs[s][j]), None)
        pc = (q, self.pcs[s][q][1]) if q is not None else (standin.NEVER, 0)
        self.cover(s, r, i, pc)
        need = min((u for u in self.needs[s].get(r, ()) if u[0] > i), default=(standin.NEVER, 0))
        if need < pc: return False
        seat = next((p for p in row["pp"] if self.line(p[0]) == r and p[6]), None)
        if not seat: return False           # a field-move helper, not one of the section's six
        _, was, until = seat[6]
        end = sum(len(leg["rt"]) for leg in row["legs"])
        there = at[q] if q is not None else end
        seat[6] = [there, was, -1 if until < 0 else max(until, there), at[i]]
        if row.get("si") and row["si"][9]:
            events = row["si"][11]
            event = next(e for e in events if e[0] == at[i] and e[1] == 1 and any(self.line(x[1]) == r for x in e[3]))
            mine = next(x for x in event[3] if self.line(x[1]) == r)
            event[1] = 2
            if q is not None:
                swap = next((e for e in events if e[0] == there and e[1] == 0), None)
                if not swap:
                    swap = [there, 0, self.pcs[s][q][0], [], [], 0]
                    events.insert(next((n for n, e in enumerate(events) if e[0] >= there), len(events)), swap)
                swap[3].append([*mine])
        return True

    def cover(self, s, r, i, pc):
        """Leave a field move with the member that has done it so far, until the section's
        own carrier is out of the PC. The route hands LeafGreen's Krabby over at the end of
        section 19 with six along, and the walk to the next PC cuts a tree on Route 2: the
        Raticate that cut every tree before it (field_moves' early helper, a member that
        knows the move) cuts that one too. Its `em` row then runs to that stop, and the use
        is the helper's need, not the carrier's."""
        row, at = self.rows[s], self.at[s]
        mine = {self.pool[h[0]] for h in row["hm"] if h[2] != -1 and self.line(h[2]) == r}
        stop = at[pc[0]] if pc[0] != standin.NEVER else standin.NEVER
        for e in row.get("em", []):
            # a member that knows the move, or a helper that is along until that PC or longer
            stays = not e[3] or e[3] == 1 and (not e[6] or e[6][0] < 0 or e[6][0] >= stop)
            if self.pool[e[0]] not in mine or not stays: continue
            mv = next(m for m in FM.HM.HM_MOVE.values() if E.MOVES[m]["name"] == self.pool[e[0]])
            for j in range(i + 1, len(at)):
                early = [(j, c) for c, _ in FM.used(self.steps[s][j]).get(mv, []) if (j, c) < pc]
                if not early: continue
                self.needs[s][r] = [u for u in self.needs[s].get(r, ()) if u not in early]
                self.needs[s][self.line(e[1])] = [*self.needs[s].get(self.line(e[1]), ()), *early]
                e[4] = max(e[4], at[j])

    def settle(self):
        """Settle every seat. Returns None, or (section, line root) of a fill-in that has to
        stay in the PC that section, for the caller to pack the run again without it."""
        while True:
            self.swaps()
            bad = self.walk()
            if not bad: self.rename(); self.write(); return self.which()
            if bad[0] == "catch": self.extra[bad[1]] = bad[2]; continue
            if bad[0] == "bring":
                _, trade, x = bad
                # the last PC since it went in; with none, it has to find the party open
                if len(self.visits) > x.since: self.bring.setdefault(self.visits[-1], {})[trade] = x.id
                else: self.room.add(x.id); self.tight[trade] = x.id
                continue
            if bad[0] == "idle": return bad[1:]
            if bad[0] == "lend": self.lend[bad[1]] = self.lend.get(bad[1], 0) + 1; continue
            s, i, r, visits, *trade = bad
            if visits and not self.box & set(visits):
                # the last of them, since a slot freed sooner takes another spare (three times as
                # many lines), or a party change made earlier in the section in that same town
                town = lambda v: self.pcs[v[0]][v[1]][0] if v[1] >= 0 else None
                last = next((v for v in visits if v[0] == visits[-1][0] and town(v) == town(visits[-1])
                             and self.changes(*v)), visits[-1])
                self.box.add(last)
                self.why[last] = (s, i)
            elif r and self.late(s, i, r):
                # nobody else may need the room that visit was to make
                self.box -= {v for v in visits if self.why.get(v) == (s, i)}
            else:
                if not trade:
                    idle = [p for p in self.rows[s]["pp"] if p[1] == 2 and self.line(p[0]) != r]
                    return s, self.line(idle[-1][0])
                # six who all fight or carry a field move before the next PC: the trade's
                # Pokémon stays in the PC, and verify.py's played run says so
                self.stuck.add(trade[0])
                for v in [*self.bring]:
                    self.bring[v].pop(trade[0], None)
                    if not self.bring[v]: del self.bring[v]
                self.room.discard(self.tight.pop(trade[0], None))

    def changes(self, s, i):
        """Is the party change into section `s` made at this visit?"""
        sw = self.rows[s].get("sw")
        return bool(sw) and (i < 0) == bool(sw[0]) and sw[1] == self.at[s][max(i, 0)]

    def town(self, s, i):
        """The town of a PC visit: one made as a section starts is its party change's or its
        field-move helper's."""
        if i >= 0: return self.pcs[s][i][0]
        row, sw = self.rows[s], self.rows[s].get("sw")
        return sw[2] if sw and sw[0] else next(e[5] for e in row["em"] if e[9] and not e[9][0] and e[5])

    def line_at(self, s, i):
        """The `bx` line of a PC visit, made if it has none."""
        lines, stop, town = self.rows[s].setdefault("bx", []), self.at[s][max(i, 0)], self.town(s, i)
        line = next((b for b in lines if b[:2] == [stop, town]), None)
        if not line: line = [stop, town, [], [], []]; lines.append(line)
        return line

    def write(self):
        """Put the lines on the rows: into the party change made at the same PC visit, or
        `bx` = [[stop, town, names to put in the PC, [name, section's name] to take out, names
        the seats are for(, [[name as it is in the PC, name the trade asks for, name it gives,
        the trade's section, its stop] to take out for an in-game trade], names of the party
        to put in the PC for those)]]; `fc` = [[stop, names to catch first]];
        `tc` = [[stop, name to catch one more of, name the trade asks for, name it gives, the
        trade's section, its stop]]; `tb` = [[trade stop, town, names to put in the PC, [name,
        section's name] to take out]], a walk back to that town's PC after the trade; and
        `al` = [names the section seats that are along already], taken off its party change."""
        for (s, i), outs in self.boxed.items():
            row, (ws, wi) = self.rows[s], self.why[s, i]
            stop = self.at[s][max(i, 0)]
            sw = row.get("sw")
            if self.changes(s, i): sw[3] += outs; continue
            row.setdefault("bx", []).append([stop, self.town(s, i), outs, [], self.joiners(ws, wi)])
        deal = lambda t: [self.S(x) for x in TRADE.match(self.steps[t[0]][t[1]]["what"]).group(2, 1)] + [t[0], self.at[t[0]][t[1]]]
        for s, i in sorted({*self.brought, *self.lends}):
            self.line_at(s, i)[5:] = [[[name, *deal(t)] for t, name in self.brought.get((s, i), [])],
                                      self.lends.get((s, i), [])]
        for t, (s, i, name) in self.extra.items():
            self.rows[s].setdefault("tc", []).append([self.at[s][i], self.S(name), *deal(t)])
        for (s, i, at_pc), (visit, outs, ins) in self.back.items():
            if at_pc: line = self.line_at(s, i); line[2] += outs; line[3] += ins
            else: self.rows[s].setdefault("tb", []).append([self.at[s][i], self.town(*visit), outs, ins])
        # last, since a visit made as the section starts takes its town from `sw`, and the
        # spares put away at that visit join it
        for s in self.order:
            # one a trade handed over with the party open is along, not in the PC
            if sw := self.rows[s].get("sw"):
                here = [x[1] for x in sw[4] if (s, self.line(x[1])) in self.along]
                if here: self.rows[s]["al"] = here
                sw[4] = [x for x in sw[4] if x[1] not in here]
                if not (sw[3] or sw[4]): del self.rows[s]["sw"]
            # the same for one a stand-in's row takes out at a later PC: it has been along since
            # an earlier section, so its seat is its own from this one's start. A core's
            # Kangaskhan was caught with the party open and "taken out" two sections later
            si = self.rows[s].get("si")
            for e in [e for e in si[11] if e[1] == 0] if si and si[9] else ():
                here = [x[1] for x in e[3] if (s, r := self.line(x[1])) in self.along and self.got[r][0] < s and x[1] not in si[9]]
                if not here: continue
                e[3] = [x for x in e[3] if x[1] not in here]
                si[9] += here
                self.rows[s]["al"] = [*self.rows[s].get("al", []), *here]
                if not (e[3] or e[4]): si[11].remove(e)
        for s in self.order:
            row = self.rows[s]
            for p in row["pp"] if not (row.get("si") and row["si"][9]) else []:
                if not p[6] or len(p[6]) < 4 or p[6][0] >= sum(len(leg["rt"]) for leg in row["legs"]): continue
                i = self.at[s].index(p[6][0])
                line = next((x for x in row.get("bx", []) if x[0] == p[6][0]), None)
                if not line:
                    line = [p[6][0], self.pcs[s][i][0], [], [], []]
                    row.setdefault("bx", []).append(line)
                line[3].append([p[6][1] if p[6][1] != -1 else p[0], p[0]])
            if row.get("bx"): row["bx"].sort(key=lambda x: x[0])
            # a wild lead that is still in the PC: the last stop it is missing on the walk to
            for w in row["wp"]:
                gone = [self.at[s][i] for st, i, m, r in self.missing
                        if st == s and m == self.pool[w[0]] and r == self.line(w[1])]
                if gone: w.append(max(gone))
        for (s, i), who in self.first.items():
            self.rows[s].setdefault("fc", []).append([self.at[s][i], who])

    def which(self):
        """Mark each Pokémon taken out of a PC that holds another of the name it goes by. Until
        an earlier section has fielded it the two are alike, and either will do."""
        fielded = set()
        for s in self.order:
            row = self.rows[s]
            twins = lambda stop, n: self.twins.get((s, stop, self.line(n)), ()) if self.line(n) in fielded else ()
            lines = [(x[1], x[4]) for x in [row.get("sw")] if x] + [(b[0], b[3]) for b in row.get("bx", [])] \
                + [(e[0], e[3]) for e in (row.get("si") or [0] * 12)[11] or [] if e[1] == 0] \
                + [(t[0], t[3]) for t in row.get("tb", [])] \
                + [(e[6][0], [e[6][2]]) for k in ("em", "ch") for e in row.get(k, []) if e[6] and e[6][2] != -1]
            for stop, ins in lines:
                for x in ins:
                    if self.pool[x[0]] in twins(stop, x[1]): x.append(1)
            # the fill-in a field-move helper kept in the PC comes out as the helper goes back
            for e in [*row.get("em", []), *row.get("ch", [])]:
                if e[6] and e[6][2] == -1 and e[9] and e[9][2] != -1 \
                        and self.pool[e[9][2]] in twins(e[6][0], e[9][2]): e[9].append(1)
            fielded |= {self.line(p[0]) for p in row["pp"] if p[1] != 2}

    def rename(self):
        """A stand-in's lines name a Pokémon by the form it was caught as; the Pokédex
        evolutions may have changed it since. The bird's own new name goes in si[12]."""
        for s in self.order:
            si = self.rows[s].get("si")
            if not si: continue
            name = lambda i: self.S(self.now(self.line(i), s, None)) if self.got.get(self.line(i), (99, 0))[0] < s else i
            along = {self.line(n) for n in si[9] or []}
            for e in si[11]:
                for x in e[3]:
                    r = self.line(x[0])
                    if r in along or self.got.get(r, (99, 0))[0] >= s: x[0] = name(x[0])
                    else: x[0] = self.S(self.stored(r, s, self.pool[x[0]]))
                    along.add(r)
                # one caught in this section may go back before it has evolved
                as_is = {p[0]: p[6][1] for p in self.rows[s]["pp"]
                         if p[6] and p[6][1] != -1 and (p[6][2] < 0 or e[0] <= p[6][2])}
                if any(x in as_is for x in e[4]): e.append([as_is.get(x, x) for x in e[4]])
            if si[0] != -1 and name(si[0]) != si[0]: si.append(name(si[0]))

    def joiners(self, s, i):
        """Who takes a seat at this step, by the names they come under."""
        row, k = self.rows[s], self.at[s][max(i, 0)]
        here = [p[6][1] if p[6][1] != -1 else p[0] for p in row["pp"] if p[6] and p[6][0] == k and len(p[6]) < 4]
        return here or [e[1] if e[8] == -1 else e[8] for e in row.get("em", []) if e[9] and e[9][0] == k] \
            or [x[0] for e in (row.get("si") or [0] * 12)[11] or [] if e[0] == k and e[1] == 1 for x in e[3]]
