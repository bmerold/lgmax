"""What the core run uses from the bag between two heals: Potions so that nobody fights on
under HP_FLOOR of their HP, and the Ethers and Elixirs the route picks up.

The solver draws each fight as its median outcome, so a Pokémon that ends one at 7% of its HP
is a coin flip from having lost it. Outside the League whoever fights is kept at HP_FLOOR or
over (the owner's choice), by a Potion given before the battle, which takes no turn, or in it,
which takes one and the hit that comes with it. What the route found goes first; a Potion
bought is priced in turns at balls.py's rate. The League has its own bag (tactics.py).

A bag travels with the ledger: core.solve_core_run carries it from section to section, and a
walk works on a copy (core._Walk)."""
import collections, functools
import engine as E
import healing as H
import tactics as TAC

HP_FLOOR = 0.25
MAX_POTIONS = 4        # in one battle, for one Pokémon: past that it is the wrong Pokémon
USE_TURNS = 1.0        # opening the bag and picking who gets it: about a turn's five seconds
ETHER_GAIN = 2.0       # turns an Ether must save where the foe can be beaten without it: the
                       # route finds some twenty and no shop sells one (pokemart lists)
PP_POINTS = 10         # ITEM_ETHER and ITEM_ELIXIR (gItemEffect_Ether, src/data/pokemon/item_effects.h)
ETHERS = {"ITEM_ETHER": (PP_POINTS, False), "ITEM_MAX_ETHER": (999, False),
          "ITEM_ELIXIR": (PP_POINTS, True), "ITEM_MAX_ELIXIR": (999, True)}  # (PP given, every move)
_ETHER = {E.ITEMS[i]["name"]: i for i in ETHERS}
OTHER_TURNS = 4.0      # what sending somebody else may cost before a Potion in the battle is used


def turns_of(yen):
    import balls
    return yen / balls.TURN_YEN


def faint_turns():
    """A faint, or a fight nobody could keep over HP_FLOOR, in turns: a Revive's price."""
    return turns_of(H.price("ITEM_REVIVE"))


@functools.lru_cache(maxsize=None)
def _finds():
    """{stage: [(trainers fought before it, item)]} the route picks up for this bag."""
    from core import S         # the running solver (core.bind)
    out = {}
    for st in S._route_stages():
        fought, rows = 0, []
        for s in st["steps"]:
            if s["kind"] == "trainer": fought += 1; continue
            item = H.found(s) or (_ETHER.get(s["what"]) if s["kind"] in ("item", "hidden") else None)
            if item in H.HP or item in ETHERS: rows.append((fought, item))
        out[st["stage"]] = rows
    return out


@functools.lru_cache(maxsize=None)
def _sold(stage):
    """The Potions on sale before the section starts, cheapest for what they give first."""
    from core import S
    have = TAC.buyable_by({"stages": S._route_stages()}, stage - 1)
    return tuple(sorted((i for i in have if i in H.HP), key=lambda i: (H.price(i), i)))


class Bag:
    def __init__(self, held=()):
        self.held = collections.Counter(held)

    def copy(self): return Bag(self.held)

    def key(self): return tuple(sorted(self.held.items()))

    def potion(self, stage, need, room):
        """(item, HP given, turns it is priced at) that gives `need` HP of the `room` there is,
        else the most that can be given; None where nothing helps. A found one costs what a
        Mart would give for it (half its price: Task_SellItem_Yes, src/item_menu.c), so a
        Full Restore isn't opened for a scratch. Of those that do, the cheapest for the HP it
        gives: one Super Potion over three stops at the bag for a Potion."""
        opts = [(turns_of(H.price(i) // 2), i) for i in self.held if self.held[i] > 0 and i in H.HP]
        opts += [(turns_of(H.price(i)), i) for i in _sold(stage) if not self.held[i]]
        opts = [(c + USE_TURNS, i) for c, i in opts]
        opts = [(c, i, min(H.HP[i], room)) for c, i in opts]
        opts = [o for o in opts if o[2] > 0]
        if not opts: return None
        enough = [o for o in opts if o[2] >= need]
        c, i, got = (min(enough, key=lambda o: (o[0] / o[2], o[0], o[1])) if enough
                     else max(opts, key=lambda o: (o[2], -o[0], o[1])))
        return i, got, c

    def take(self, item):
        if self.held[item] > 0: self.held[item] -= 1

    def pp_items(self):
        """The Ethers and Elixirs held, the least first: what the League can draw on."""
        return tuple(i for i in sorted(ETHERS, key=lambda i: (ETHERS[i][1], ETHERS[i][0]))
                     for _ in range(self.held[i]))

    def ether(self):
        """The least of the Ethers and Elixirs held, or None."""
        have = [i for i in ETHERS if self.held[i] > 0]
        return min(have, key=lambda i: (ETHERS[i][1], ETHERS[i][0])) if have else None


def between_rooms(team, bag, done, left):
    """After a League member, with `left` still to come: PP put back into each move that at the
    rate it has been used over the `done` rooms would run out. Between two of them the bag
    takes no turn. `bag` (a list, least first) loses what is used. -> rows for the log."""
    out = []
    while bag and left > 0:
        short = [(m.used[mv] / done * left - m.pp[mv], m, mv) for m in team for mv in m.moves
                 if m.used.get(mv, 0) >= 1 and m.pp[mv] < E.MOVES[mv]["pp"] - 1]
        short = [x for x in short if x[0] > 0]
        if not short: break
        _n, m, mv = max(short, key=lambda x: (x[0], x[1].species, x[2]))
        item = bag.pop(0); give, every = ETHERS[item]
        for x in (m.moves if every else [mv]):
            m.pp[x] = min(E.MOVES[x]["pp"], m.pp[x] + give)
        out.append({"item": item, "what": H.name(item), "on": m.name,
                    "move": None if every else E.MOVES[mv]["name"]})
    return out


class Kept:
    """What outlives a walk of its bag's use (sections.SOLVED remembers it)."""
    def __init__(self, bag, cost, low): self.bag, self.cost, self.low = bag, cost, low
    def kept(self): return self
    def __repr__(self): return repr((self.bag.key(), self.cost, self.low))


class Use:
    """The bag at work on one walk: what each member had when the battle began, since a Potion
    or an Ether given then takes no turn."""
    def __init__(self, bag, stage):
        self.bag, self.stage = bag.copy(), stage
        self.rows, self.cost, self.low = [], 0.0, 0
        self._due = list(_finds().get(stage, ()))

    def battle(self, team, fought):
        """A battle begins, `fought` trainers into the section."""
        while self._due and self._due[0][0] <= fought:
            self.bag.held[self._due.pop(0)[1]] += 1
        self.lost = {id(m): m.maxhp - m.hp if m.alive() else 0 for m in team}
        self.spent = {id(m): dict(m.pp) for m in team}
        self.before = {id(m): (m.minHpPct, m.legMinHpPct) for m in team}
        self.given = collections.Counter()
        self.now = []

    def end(self):
        """The finds after the last fight are in the bag of the next section."""
        for _n, item in self._due: self.bag.held[item] += 1
        self._due = []

    def kept(self): return Kept(self.bag, self.cost, self.low)

    @staticmethod
    def leaves(seg):
        """The HP one planned share leaves its member with, or None for a member it means
        to lose (Self-Destruct)."""
        m, thr, hits, selfko, pw = seg[0], seg[2], seg[4], seg[6], seg[13]
        if selfko: return None
        from core import S
        return m.hp - thr["avg"] * hits if pw >= S.LAND_P else 0.0

    def short(self, plan):
        """[(HP missing to the floor, member, threat)] of a plan's shares, worst first."""
        out = []
        for seg in plan or ():
            left = self.leaves(seg)
            if left is not None and left < HP_FLOOR * seg[0].maxhp - 1e-6:
                out.append((HP_FLOOR * seg[0].maxhp - left, seg[0], seg[2]))
        return sorted(out, key=lambda x: -x[0])

    def _log(self, item, m, cost, when):
        self.cost += cost; self.given[id(m)] += 1
        row = {"item": item, "what": H.name(item), "on": m.name, "when": when,
               "bought": 0 if self.bag.held[item] > 0 else 1}
        self.bag.take(item); self.rows.append(row); self.now.append(row)
        return row

    def before_it(self, m, need, entries):
        """A Potion before the battle, so that `m` has `need` HP more now. True if given."""
        room = self.lost.get(id(m), 0)
        if room <= 0 or not m.alive() or self.given[id(m)] >= MAX_POTIONS: return False
        got = self.bag.potion(self.stage, need, room)
        if not got: return False
        item, hp, cost = got
        self.lost[id(m)] -= hp; m.hp += hp
        self._log(item, m, cost, 0)
        pct = hp / m.maxhp * 100
        mine = [e for e in entries if e.get("bySpecies") == m.species]
        for e in mine: e["hpLeft"] = min(100, round(e["hpLeft"] + pct))
        # the lowest it stood at: this battle's rows are that much higher now
        low = min([e["hpLeft"] for e in mine] + [m.hp / m.maxhp * 100])
        was = self.before[id(m)]
        m.minHpPct, m.legMinHpPct = min(was[0], low), min(was[1], low)
        return True

    def within(self, m, thr, need):
        """A Potion in the battle: a turn, and the foe's hit in it. True if it helps."""
        if self.given[id(m)] >= MAX_POTIONS or not m.alive(): return False
        got = self.bag.potion(self.stage, need + thr["avg"], m.maxhp - m.hp)
        if not got or got[1] <= thr["avg"] or m.hp + got[1] - thr["avg"] <= 0: return False
        item, hp, cost = got
        m.hp += hp; m.hurt(thr["avg"])
        self._log(item, m, cost, 1)
        return True

    def ether(self, team, plan, again):
        """The plan with a move's PP put back before the battle, where that saves
        ETHER_GAIN turns or wins a foe that otherwise is not beaten."""
        item = self.bag.ether()
        if not item: return plan
        give, every = ETHERS[item]
        turns = sum(s[3] for s in plan) if plan else float("inf")
        best = None
        for m in team:
            if not m.alive(): continue
            for mv in m.moves:
                gone = E.MOVES[mv]["pp"] - self.spent[id(m)].get(mv, 0)
                # one with uses left is not what holds the plan back
                if m.pp[mv] >= 3 or gone < min(give, 5): continue
                was = dict(m.pp)
                for x in (m.moves if every else [mv]):
                    m.pp[x] += min(give, max(0, E.MOVES[x]["pp"] - self.spent[id(m)].get(x, 0)))
                alt = again()
                new, m.pp = m.pp, was
                if not alt: continue
                gain = turns - sum(s[3] for s in alt)
                if gain >= ETHER_GAIN and (best is None or gain > best[0]): best = (gain, m, mv, new, alt)
        if not best: return plan
        _g, m, mv, new, alt = best
        for x in new: self.spent[id(m)][x] = self.spent[id(m)].get(x, 0) + new[x] - m.pp[x]
        m.pp = new
        self._log(item, m, 0.0, 0)["move"] = None if every else E.MOVES[mv]["name"]
        return alt
