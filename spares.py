"""Where the route's other catches go, so that the seats Play's strip promises are free.

The route catches every species for the Pokédex, not only the ones a plan seats, and the game
puts each catch in the first open slot (GiveMonToPlayer, src/pokemon.c). Six along already
means the next one goes to the PC, so a spare Zubat can take the seat the strip keeps for
Geodude. `settle` walks one packed run with those spares counted, and says what to do only
where it matters: which spares to put away at the last PC before a seat is needed, or, where
the spare is caught after that PC, when the planned Pokémon really joins. A spare the plan
wants later is the same Pokémon; a second one of its line is not.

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


class Spare:
    """A catch no seat holds. `first`: it is the one of its line that a plan can seat later."""
    def __init__(self, root, name, first): self.root, self.name, self.first = root, name, first


def receipts(step, names, picks):
    """Names of the Pokémon a route stop puts in the party or the PC, one each. `picks`: the
    run's one-time choices by display name (its fossil, its Dojo Pokémon)."""
    if step["kind"] == "catch": return [n for n, _ in standin.species_of(step)]
    # the lab revives the Old Amber and the Mt. Moon fossil; its stop names neither. The other
    # stops in that building are in-game trades (CinnabarIsland_PokemonLab_*)
    if step["map"] == standin.FOSSIL_LAB and not GIVE.search(step["what"]): return ["Aerodactyl", picks["fossil"]]
    got = sorted(standin.received(step, names))
    return [n for n in got if n == picks["dojo"]] if "pick one" in step["what"] else got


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
        for s in self.order:
            row, at = self.rows[s], self.at[s]
            for frm, to, *_ in row["de"]:
                # the plan's own Pokémon of the line makes this evolution, or else a spare does
                frm, to = self.pool[frm], self.pool[to]
                if self.now(C.line_root(self.names[to]), s, None) != to \
                        and (x := next((x for x in away + spare if x.name == frm), None)): x.name = to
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
                if (s, i) in self.box and spare:
                    self.boxed[s, i] = [self.S(self.called(x, s)) for x in spare]
                    away.extend(x for x in spare if not x.first)
                    spare.clear()
            def seat(roots, i, got):
                nonlocal party
                party &= roots
                new = sorted(roots - party, key=lambda r: rank.get(r, (3, 0)))
                mine = {}
                for r in new:
                    if r in got: mine[r] = got.pop(r)
                for r in new:
                    if r not in mine and (x := next((x for x in spare if x.root == r and x.first), None)):
                        spare.remove(x)       # along already, so it needs no more room
                    elif r not in mine:
                        self.twins[s, at[max(i, 0)], r] = {x.name for x in away if x.root == r}
                    if len(party) + len(spare) >= PARTY_SIZE: return s, i, r, last
                    party.add(r)
                if mine and got and len(party) + len(spare) + len(got) > PARTY_SIZE:
                    self.first[s, i] = [self.S(n) for n in mine.values()]
            if how or any(e[9] and not e[9][0] and e[5] for e in row.get("em", [])): visit(-1)
            if bad := seat(want(0, False, False), -1, {}): return bad
            leads = {w[0]: self.line(w[1]) for w in row["wp"]}
            for i, step in enumerate(self.steps[s]):
                k, pc = at[i], self.pcs[s][i]
                before = set(party)
                if pc:
                    visit(i)
                    if bad := seat(want(k, False, True), i, {}): return bad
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
                    mine = said.get(r) or FM.handed_as(step, r, self.names, self.picks, named.get(r)) or n
                    main = self.got.get(r) == (s, i) and r not in got and mine == n
                    got[r if main else n] = Spare(r, n, main)
                if give := GIVE.search(step["what"]):
                    # a spare the trade hands over leaves its slot to the one that comes back;
                    # for one the plan still wants, the player catches another
                    if mine := next((x for x in reversed(spare) if self.called(x, s) == give[1] and not (x.first and x.root in self.ahead(s))), None):
                        spare.remove(mine)
                    elif mine := next((x for x in reversed(away) if x.name == give[1]), None):
                        away.remove(mine)
                names = {r: x.name for r, x in got.items()}
                if bad := seat(want(k, True, True), i, names): return bad
                more = [got[r] for r in names][:max(0, PARTY_SIZE - len(party) - len(spare))]
                spare += more
                away += [x for x in got.values() if not x.first and x not in more]
                caught = caught or bool(more)
        return None

    def late(self, s, i, r):
        """Seat a Pokémon at the first PC after the stop that hands it over, because a spare has
        its slot there. False where a fight or a field move needs it sooner."""
        row, at = self.rows[s], self.at[s]
        q = next((j for j in range(i + 1, len(at)) if self.pcs[s][j]), None)
        need = min((u for u in self.needs[s].get(r, ()) if u[0] > i), default=(standin.NEVER, 0))
        if need < ((q, self.pcs[s][q][1]) if q is not None else (standin.NEVER, 0)): return False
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

    def settle(self):
        """Settle every seat. Returns None, or (section, line root) of a fill-in that has to
        stay in the PC that section, for the caller to pack the run again without it."""
        while True:
            self.swaps()
            bad = self.walk()
            if not bad: self.rename(); self.write(); return self.which()
            s, i, r, visits = bad
            if visits and not self.box & set(visits):
                # the last of them, since a slot freed sooner takes another spare (three times as
                # many lines), or a party change made earlier in the section in that same town
                town = lambda v: self.pcs[v[0]][v[1]][0] if v[1] >= 0 else None
                last = next((v for v in visits if v[0] == visits[-1][0] and town(v) == town(visits[-1])
                             and self.changes(*v)), visits[-1])
                self.box.add(last)
                self.why[last] = (s, i)
            elif self.late(s, i, r):
                # nobody else may need the room that visit was to make
                self.box -= {v for v in visits if self.why.get(v) == (s, i)}
            else:
                idle = [p for p in self.rows[s]["pp"] if p[1] == 2 and self.line(p[0]) != r]
                return s, self.line(idle[-1][0])

    def changes(self, s, i):
        """Is the party change into section `s` made at this visit?"""
        sw = self.rows[s].get("sw")
        return bool(sw) and (i < 0) == bool(sw[0]) and sw[1] == self.at[s][max(i, 0)]

    def write(self):
        """Put the lines on the rows: into the party change made at the same PC visit, or
        `bx` = [[stop, town, names to put in the PC, [name, section's name] to take out, names
        the seats are for]]; and `fc` = [[stop, names to catch first]]."""
        for (s, i), outs in self.boxed.items():
            row, (ws, wi) = self.rows[s], self.why[s, i]
            stop = self.at[s][max(i, 0)]
            sw = row.get("sw")
            if self.changes(s, i): sw[3] += outs; continue
            town = (sw[2] if sw and sw[0] else next(e[5] for e in row["em"] if e[9] and not e[9][0] and e[5])) if i < 0 \
                else self.pcs[s][i][0]
            row.setdefault("bx", []).append([stop, town, outs, [], self.joiners(ws, wi)])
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
