"""A player who does only what the page says: verify.py's check on Play's party lines.

It reads the packed payload and the route, never the modules that wrote those lines (strip.py,
spares.py), so a mistake there shows up here as something the player can't do. It carries real
Pokémon: every catch, gift and trade of the route goes to the first open slot or, with six
along, to the PC (GiveMonToPlayer, src/pokemon.c), whether the plan wants it or not.
"""
import collections, re
import constraints as C
import engine as E
import field_moves
import standin

SIX = standin.PARTY_SIZE
BEFORE, END = -2, 10 ** 6       # corners of a walk before its flight, and after its last

CHECKS = {          # what `play` files a fault under: what holds where there is none
    "seven": "the party never needs a seventh place",
    "boxed": "nobody is put in the PC who isn't in the party under that name",
    "taken": "nobody is taken out of the PC who isn't there under that name",
    "which": "a line says which of two to take out of the PC, and only where it holds two and one has been fielded",
    "branch": "whoever is taken out of the PC is, or evolves into, what the section calls it",
    "no PC": "every party change on the way is at a PC the walk passes",
    "absent": "every fighter and field-move user is in the party when needed",
    "lead": "nobody is named to lead wild battles while in the PC",
    "taken seat": "every seat a catch or gift is promised is open when it joins",
    "room after all": "whoever is said to go to the PC finds the party full",
    "detour": "nothing sends the player back to a PC but a fight, a field move or a full party",
    "trade": "the Pokémon an in-game trade asks for is in the party at its stop",
}


class Mon:
    """`n`: the order they came in. `due`: the form a Pokédex evolution of this section gives
    one that is in the PC, which can't train before it comes out. `trade`: the (section, stop)
    of the in-game trade the page had it caught for, and `as_`: the name that trade asks for,
    which the page says to evolve it into. `own`: the page gave it a seat, or sent it to the
    PC to wait for one, when it was handed over: of two of a line it is the one the plan raises."""
    def __init__(self, name, n, trade=None, as_=None, own=False):
        self.name, self.n, self.due, self.trade, self.as_, self.own = name, n, None, trade, as_, own
        self.caught = name


def traded_from(name, names):
    """The species a link trade turns into the one of that name, or None."""
    return next((sp for sp, evs in E.EVOS.items() for ev in evs
                 if ev["to"] == names[name] and ev["method"].startswith("TRADE")), None)


class Player:
    """`rows`: one packed run {section: row}; `solved`: the same run in sections.json, for who
    fights where; `steps`: the route's by section; `places`: section, row -> packed stop of each
    step; `pc_on_walk`: step -> (town, corner) of the PC it passes; `names`: name -> species."""
    def __init__(self, rows, solved, steps, places, pc_on_walk, names, pool, battle_key):
        self.rows, self.solved, self.steps, self.places = rows, solved, steps, places
        self.pc_on_walk, self.names, self.pool, self.battle_key = pc_on_walk, names, pool, battle_key
        self.party, self.box, self.bad, self.met = [], [], collections.defaultdict(list), 0
        # section -> one (line roots along as the walk to a step sets off, {root: town} of
        # those taken out of a PC before that step) per step, and a last one for the party
        # at the section's end. train_stops.py places a grind by it, and verify.py checks it.
        self.held = {}
        # section -> [(step whose walk it is made on, town of that PC, 1 once that walk's PC
        # visit has taken it out / 2 with no PC since it was in hand, name it was caught by, name before, name after)] for each
        # trade evolution the section's names need: compact.py words them.
        self.trades = collections.defaultdict(list)

    def line(self, name): return C.line_root(self.names[name])
    def roots(self): return frozenset(self.line(m.name) for m in self.party)
    def say(self, kind, *what): self.bad[kind].append((self.run, self.s, *what))
    def along(self, root):
        """The party's Pokémon of a line that the page's names are for. Pokémon Tower hands
        over a Gastly and a Haunter at one stop and a core seated the Haunter for its Gengar:
        the Gastly, met first, went by "Gengar" and the line that boxed "Gastly" found none."""
        return min((m for m in self.party if self.line(m.name) == root), key=lambda m: (not m.own, m.n), default=None)

    def own(self, root, name):
        """`along`, for the section's `name` of the line: nobody, where that very one is in the
        PC and only another of its line is along. The Nidorino traded for on Route 11 rode in a
        party whose Nidoking was still in Vermilion's PC, and counted as the Nidoking that leads
        Diglett's Cave (no level or trade makes it one), so the line that boxed "Nidorino"
        found none. The one the plan raises comes first in `along`'s order: a wild Kingler in the
        PC is no reason to pass over the Krabby in the party."""
        m, order = self.along(root), lambda x: (not x.own, x.n)
        if m and name not in (None, m.name) and any(
                name in (x.name, x.due) and order(x) < order(m) for x in self.box): return None
        return m

    def pick(self, where, name, extra=False):
        """The Pokémon a line names. Of two of one name the first is the one the plan raises; an
        `extra` one is the last."""
        return min((m for m in where if m.name == name), key=lambda m: -m.n if extra else m.n, default=None)

    def visit(self, outs, ins, why, told=()):
        """One PC visit: put `outs` in, then take `ins` out. `told`: whom of them the page calls
        the raised one, which it does where the PC holds another of that name and an earlier
        section has fielded the line."""
        for n in outs:
            m = self.pick(self.party, n, extra=True)
            if m: self.party.remove(m); self.box.append(m)
            else: self.say("boxed", why, n, [x.name for x in self.party])
        for n in ins:
            m = self.pick(self.box, n)
            if not m: self.say("taken", why, n, "in the party" if self.pick(self.party, n) else "not owned under that name")
            else:
                if len(self.party) >= SIX: self.say("seven", why, n, [x.name for x in self.party])
                if (sum(x.name == n for x in self.box) > 1 and self.line(n) in self.raised) != (n in told):
                    self.say("which", why, n, "told" if n in told else "not told")
                self.box.remove(m); self.party.append(m)
                m.name, m.due = m.due or m.name, None

    def bring(self, lines, why):
        """Take out of the PC what a line says to bring to an in-game trade: the one caught for
        that trade, else the last caught of the name."""
        for name, _, _, sec, stop in lines:
            name = self.pool[name]
            m = next((m for m in self.box if m.trade == (sec, stop)), None) or self.pick(self.box, name, extra=True)
            if not m: self.say("taken", why, name, "for a trade"); continue
            if len(self.party) >= SIX: self.say("seven", why, name, [x.name for x in self.party])
            self.box.remove(m); self.party.append(m)
            m.name, m.due = m.due or m.name, None

    def leads(self, a, b):
        """Is the Pokémon named `a` the one named `b`, or does it evolve into it? Any, for no `b`."""
        return b is None or a == b or any(self.leads(E.SPECIES[ev["to"]]["name"], b) for ev in E.EVOS.get(self.names[a], []))

    def next_form(self, root):
        """What the first section from this one on that fields a line fields it as, or None."""
        return next((t["name"] for s in sorted(map(int, self.rows)) if s >= self.s
                     for t in self.solved[str(s)]["team"] if self.line(t["name"]) == root), None)

    def play(self, run, starter, picks):
        self.run, self.picks = run, picks       # picks: the run's fossil and Dojo Pokémon
        self.raised = set()                     # the lines an earlier section has fielded
        for s in sorted(map(int, self.rows)):
            self.s = s
            self.section(self.rows[str(s)], self.solved[str(s)], self.steps[s], starter)
            self.raised |= {self.line(t["name"]) for t in self.solved[str(s)]["team"]}
        return self.bad

    def users(self, row, steps, i, k, flight):
        """[(corner, line root, move)] for each field move on the walk to a step, by the page's
        own tables."""
        n, out = lambda x: self.pool[x], []
        need = [(c[0], mv) for mv, at in field_moves.used(steps[i]).items() for c in at if mv != "MOVE_FLY"]
        if steps[i].get("fly"): need.append((-1, "MOVE_FLY"))
        pc = self.pc_on_walk(steps[i])
        # a helper put back in the PC on this walk has done its last by then: the tree past
        # that PC is the section's own carrier's, which may have come out there
        gone = lambda e, c: bool(e[6]) and e[6][0] == k and pc is not None and c >= pc[1]
        for c, mv in need:
            move, who = E.MOVES[mv]["name"], None
            helper = next((e for e in row.get("em", []) if n(e[0]) == move), None)
            own = next((h for h in row["hm"] if n(h[0]) == move), None)
            if mv == "MOVE_FLY" and row.get("si") and flight < len(row["si"][8]):
                if not row["si"][8][flight][1]: continue        # the page says to walk
                who = row["si"][0]
            elif mv == "MOVE_FLY" and row.get("ef") and flight < row["ef"][1]: who = row["ef"][0]
            elif mv == "MOVE_FLY" and flight == 0 and (row.get("sw") or [0])[0] == 2: continue
            elif helper and k <= helper[4] and not (own and gone(helper, c)): who = helper[1]
            elif own: who = own[2]
            if who in (None, -1): self.say("absent", k, move, "nobody named"); continue
            out.append((c, self.line(n(who)), move))
        return out

    def section(self, row, sec, steps, starter):
        n = lambda x: self.pool[x]
        at = self.places(self.s, row)
        pcs = [self.pc_on_walk(x) for x in steps]
        sent = standin.fighters(sec, steps, self.battle_key)
        fields = {self.line(t["name"]): t["name"] for t in sec["team"]}
        leads = {n(w[0]): w for w in row["wp"]}
        helpers = row.get("em", []) + row.get("ch", [])
        si = row.get("si") or [-1] + [0] * 8 + [0, [], []]
        bird = n(si[12] if len(si) > 12 else si[0])
        sw, bx = row.get("sw"), row.get("bx", [])
        flights = [i for i, x in enumerate(steps) if x.get("fly")]
        walk_needs = [self.users(row, steps, i, at[i], flights.index(i) if i in flights else -1) for i in range(len(steps))]
        joins = {i: self.joiners(row, at[i]) for i in range(len(steps))}
        if sw and sw[0]: self.detour(sw, pcs, sent, walk_needs, joins)

        for m in self.box: m.name, m.due = m.due or m.name, None
        late = self.evolve(row["de"])
        outs, ins, first, told = [], [], [], set()
        def named(xs):
            told.update(n(x[0]) for x in xs if len(x) > 2)
            for x in xs:        # the stand-in goes by the name it was caught under
                if x[1] != si[0] and not self.leads(n(x[0]), n(x[1])): self.say("branch", n(x[0]), n(x[1]))
            return [n(x[0]) for x in xs]
        for e in helpers:
            if not e[9] or e[9][0]: continue
            who = n(e[1] if e[8] == -1 else e[8])
            if e[9][2] != -1 and e[9][3]: outs.append(n(e[9][2]))
            if e[5] and pcs[0] and pcs[0][0] == e[5]: first.append(who)      # the first walk passes that PC
            elif e[5]: ins.append(who)
            elif not self.pick(self.party, who) and not any(who == n(x[0]) for x in (sw or [0] * 5)[4] or []):
                self.say("absent", 0, n(e[0]), who)
        if sw and sw[0]: outs += map(n, sw[3]); ins += named(sw[4])
        home = [b for b in bx if b[0] == at[0] and (not pcs[0] or pcs[0][0] != b[1])]
        for b in home: outs += map(n, b[2] + (b[6:] and b[6])); ins += named(b[3])
        had = self.roots()
        self.grown(row, sec)
        self.ready = {}
        off = sw[2] if sw and sw[0] else home[0][1] if home else next((e[5] for e in helpers if e[5]), 0)
        if outs or ins: self.trade_up(row, fields, 0, off, 0)      # that visit is at a PC off the walk
        self.visit(outs, ins, "as it starts", told)
        if ins: self.trade_up(row, fields, 0, off, 1)
        for x in row.get("al", []):         # said to be along since it was handed over
            if not self.along(self.line(n(x))): self.say("taken", "as it starts", n(x), "said to be in the party")
        self.bring([t for b in home for t in b[5:] and b[5]], "as it starts")
        # a change made as the section starts is made at a PC off the walk, or (sw 2) in the
        # town its first flight would land in: nobody it brings out is along before that
        held = self.held[self.s] = []
        out_of = {r: off for r in self.roots() - had}

        seen = None
        for i, step in enumerate(steps):
            k, pc, needs = at[i], pcs[i], walk_needs[i]
            sets_off = self.roots() - set(out_of)
            if pc:
                seen = pc[0]                # the town of the last PC the walk passed
                self.trade_up(row, fields, i, seen, 0)
            turn = pc[1] if pc else END
            def present(lo, hi):
                for c, root, move in needs:
                    if not lo <= c < hi: continue
                    # the page names the user by the section's form, as it does a fighter: a
                    # Graveler seated as Golem only to push Victory Road's boulders fought
                    # nobody, and the next section put a "Golem" in the PC
                    if m := self.own(root, fields.get(root)): self.fielded(m, fields.get(root), i)
                    else: self.say("absent", k, move, root)
                for c, p in enumerate(step["path"]):
                    if not lo <= c < hi or p[0] not in leads: continue
                    w = leads[p[0]]
                    root = self.line(n(w[1]))
                    if m := self.own(root, fields.get(root)): self.fielded(m, fields.get(root), i)
                    elif len(w) < 5 or k > w[4]: self.say("lead", k, p[0], n(w[1]))
            present(BEFORE, turn)
            outs, ins = [], first if i == 0 else []; told.clear()
            if sw and not sw[0] and sw[1] == k: outs += map(n, sw[3]); ins += named(sw[4]); town = [sw[2]]
            else: town = []
            for stop, how, where, came, left, _, *now in si[11] or []:
                if stop == k and how == 0: outs += [bird if x == si[0] else n(x) for x in (now[0] if now else left)]; ins += named(came); town.append(where)
            for e in helpers:
                if not e[6] or e[6][0] != k: continue
                outs.append(n(e[1])); town.append(e[6][1])
                if e[6][2] != -1: ins += named([e[6][2]])
                elif e[9] and e[9][2] != -1: ins += named([[e[9][2]] * 2 + e[9][4:]])
            here = [b for b in bx if b[0] == k and b not in home]
            for b in here: outs += map(n, b[2] + (b[6:] and b[6])); ins += named(b[3]); town.append(b[1])
            if any(not pc or t != pc[0] for t in town): self.say("no PC", k, town, pc)
            self.visit(outs, ins, k, told)
            if pc and ins: self.trade_up(row, fields, i, seen, 1)
            self.bring([t for b in here for t in b[5:] and b[5]], k)
            held.append((sets_off, {**out_of, **{r: (town or [pc and pc[0]])[0] for r in self.roots() - sets_off - set(out_of)}}))
            out_of = {}
            present(turn, END + 1)
            for root in sent.get(i, ()):
                if m := self.own(root, fields.get(root)): self.fielded(m, fields.get(root), i)
                else: self.say("absent", k, "fights", root, step["what"])
            self.receive(row, step, k, joins[i], starter)
            # a walk back to the last PC after an in-game trade, for whoever made room for it
            for _, where, left, came in [t for t in row.get("tb", []) if t[0] == k]:
                told.clear()
                back = named(came)
                if where != seen: self.say("no PC", k, [where], seen)
                self.visit([n(x) for x in left], back, k, told)
        # an evolution listed for a Pokémon this section hands over (the Celadon Eevee and its
        # stone) is done once it is in hand: a six seated its Vaporeon for six sections before
        # its first fight, and was told to box a "Vaporeon" this player still had as Eevee
        self.evolve(late)
        self.grown(row, sec)
        held.append((self.roots(), {}))

    def grown(self, row, sec):
        """One the section takes along and never uses (a team row's `idle`) goes by the form its
        level gives it all the same: it evolved in the battle that brought it there
        (TryEvolvePokemon after the fight, src/battle_main.c), with no use of it here to say so.
        A core's Rhyhorn reached Lv 43 in section 23, rode along through 24 and was still a
        "Rhyhorn" where 25 put a Rhydon in the PC. Not one this section hands over, which keeps
        its caught name until it is used."""
        joining = {self.line(self.pool[p[0]]) for p in row["pp"] if p[6]}
        for t in sec["team"]:
            root = self.line(t["name"])
            m = self.own(root, t["name"]) if t.get("idle") and root not in joining else None
            if m and not m.trade and self.levels_into(m.name, t["name"]): m.name = t["name"]

    def levels_into(self, a, b):
        """Does the Pokémon named `a` become the one named `b` by levelling alone?"""
        return any(ev["method"] == "LEVEL" and (to := E.SPECIES[ev["to"]]["name"]) and (to == b or self.levels_into(to, b))
                   for ev in E.EVOS.get(self.names[a], []))

    def fielded(self, m, name, step):
        """The section's name for one that is needed now. One the section handed over was
        traded at the first PC since where it was already the form a trade takes (`ready`);
        else no PC was passed with it along that could trade it."""
        if name in (None, m.name): return
        if frm := traded_from(name, self.names):
            at = self.ready.get(self.line(name)) or (step, None, 2)
            self.trades[self.s].append((*at, m.caught, E.SPECIES[frm]["name"], name))
        m.name = name

    def trade_up(self, row, fields, step=0, town=0, out=0):
        """At a PC: link-trade each one along that the section shows in the form a trade gives.
        It takes no battle, only a Pokémon Center and the Pokémon in the party, so one still
        in the PC stays as it is. One this section hands over goes by its caught name until
        its first fight (its seat says from when), so that is not its trade's place."""
        joining = {self.line(self.pool[p[0]]) for p in row["pp"] if p[6] and p[6][1] != -1}
        for m in self.party:
            to = fields.get(root := self.line(m.name))
            # of two of a line, the plan's own; a spare kept for an in-game trade stays as it is
            if m is not self.along(root) or m.trade: continue
            if any(ev["method"].startswith("TRADE") and E.SPECIES[ev["to"]]["name"] == to
                                           for ev in E.EVOS.get(self.names[m.name], [])):
                if root in joining: self.ready.setdefault(root, (step, town, out)); continue
                self.trades[self.s].append((step, town, out, m.caught, m.name, to))
                m.name = to

    def evolve(self, rows):
        """Do a section's Pokédex evolutions; -> the rows whose Pokémon isn't owned yet. Of
        rows that branch, the player does the one that leads to the form fielded next."""
        n, late = lambda x: self.pool[x], []
        for d in sorted(rows, key=lambda d: not self.leads(n(d[1]), self.next_form(self.line(n(d[1]))))):
            m = min((m for m in self.party + self.box if (m.due or m.name) == n(d[0]) and not m.trade), key=lambda m: m.n, default=None)
            if m in self.party: m.name = n(d[1])
            elif m: m.due = n(d[1])
            else: late.append(d)
        return late

    def joiners(self, row, k):
        """(names that take a seat at a stop, names that go to the PC there), by the page."""
        n = lambda x: self.pool[x]
        si, seated, boxed = row.get("si"), [], []
        # whose seat a field-move helper has when they are caught: the page says it goes to the PC
        kept = {x for e in row.get("em", []) if e[9] and e[9][0] < k and (not e[6] or e[6][0] >= k)
                for x in (e[9][2], e[6][2][1] if e[6] and e[6][2] != -1 else -1)}
        for p in row["pp"]:
            if not p[6] or (si and si[9]): continue
            if p[0] in kept and p[6][0] == k: boxed.append(n(p[0] if p[6][1] == -1 else p[6][1])); continue
            name = n(p[0] if p[6][1] == -1 else p[6][1])
            if len(p[6]) > 3: boxed += [name] if p[6][3] == k else []
            elif p[6][0] == k: seated.append(name)
        for stop, how, _, came, *_ in (si[11] if si else 0) or []:
            if stop == k and how: (seated if how == 1 else boxed).extend(n(x[0]) for x in came)
        seated += [n(e[1] if e[8] == -1 else e[8]) for e in row.get("em", []) if e[9] and e[9][0] == k > 0]
        return seated, boxed

    def receive(self, row, step, k, joins, starter):
        """The catches, gifts and trades of one stop, in the worst order the page allows: whom it
        says to catch first, whom it says goes to the PC, the spares, then the seats it promises."""
        n, (seated, boxed) = lambda x: self.pool[x], joins
        if "Choose your starter" in step["what"]: got = [starter]
        elif step["kind"] == "catch": got = [x for x, _ in standin.species_of(step)]
        else: got = sorted(standin.received(step, self.names))
        if "pick one" in step["what"]: got = [x for x in got if x == self.picks["dojo"]]
        if step["map"] == standin.FOSSIL_LAB and "(give " not in step["what"]: got = ["Aerodactyl", self.picks["fossil"]]
        first = [n(x) for f in row.get("fc", []) if f[0] == k for x in f[1]]
        rank = lambda x: 0 if x in first else 1 if x in boxed else 3 if x in seated else 2
        if give := re.search(r"\(give (.+?)\)", step["what"]):
            # the one that comes back takes the place of the one handed over: the one the page
            # had caught for this trade, else the last caught of the name that it has no use for
            root = self.line(give[1])
            wanted = any(self.line(n(x)) == root for s in self.rows if int(s) >= self.s for x in
                         [p[0] for p in self.rows[s]["pp"]] + [e[1] for e in self.rows[s].get("em", []) + self.rows[s].get("ch", [])])
            own = min((m for m in self.party + self.box if self.line(m.name) == root), key=lambda m: m.n, default=None)
            # the trade takes it from the party (EventScript_ChooseMonForInGameTrade,
            # data/event_scripts.s): one left in the PC means walking back for it
            for where in (self.party, self.box):
                m = next((m for m in where if m.trade == (self.s, k) and give[1] in (m.name, m.as_)), None) \
                    or max((m for m in where if m.name == give[1] and not m.trade and not (wanted and m is own)),
                           key=lambda m: m.n, default=None)
                if m: where.remove(m); break
            if where is self.box: self.say("trade", k, give[1], "in the PC" if m else "not owned")
        for e in row.get("em", []):
            if e[9] and e[9][0] == k > 0 and e[9][2] != -1 and e[9][3]: self.visit([n(e[9][2])], [], k)
        claimed = set()
        for x in sorted(got, key=rank):
            room = len(self.party) < SIX
            self.met += 1
            # one seat a name: a second of it handed over at the same stop is a spare
            mine = (x in seated or x in boxed) and x not in claimed
            claimed.add(x)
            (self.party if room else self.box).append(Mon(x, self.met, own=mine))
            if x in seated and not room: self.say("taken seat", k, x, [m.name for m in self.party])
            if x in boxed and room: self.say("room after all", k, x)
        # one more of a name, where the page says to catch it for an in-game trade
        for stop, name, give, _, sec, at in row.get("tc", []):
            if stop != k: continue
            if n(name) not in got: self.say("trade", k, n(name), "not caught here")
            self.met += 1
            (self.party if len(self.party) < SIX else self.box).append(Mon(n(name), self.met, (sec, at), n(give)))

    def detour(self, sw, pcs, sent, walk_needs, joins):
        """Is the trip back to a PC needed by a trainer fight, a field move, or a seat that has to
        be free before the first PC on the way?"""
        came = {self.line(self.pool[x[0]]) for x in sw[4]}
        for i, pc in enumerate(pcs):
            if any(r in came and (not pc or c < pc[1]) for c, r, _ in walk_needs[i]): return
            if pc: break
            if came & set(sent.get(i, ())) or (sw[3] and joins[i][0]): return
        if sw[0] == 1: self.say("detour", sw[2], [self.pool[x[0]] for x in sw[4]])
