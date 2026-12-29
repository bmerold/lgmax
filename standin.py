"""The stand-in flyer: who carries Fly in a core run until one of the six can.

The route flies from section 21 on (tour.py), but a core six often has no member
that can learn Fly until much later (Aerodactyl is revived at Cinnabar), and a few
never do. Fly needs only a body that can learn HM02, so the run borrows one: a bird
the route has already caught, kept in the party for the flights alone. It fights
nothing and takes no XP, so this runs AFTER the core solve and only annotates it --
no level, party or battle changes.

The bird needs a party slot, so `_seat` walks the party through the route seat by seat.
It can only change at a PC; between two PCs it has to hold everyone who fights, leads
the wild battles or carries a field move there, with room for a gift that fights
before the next one. Where that leaves the bird no seat, the flight is walked.
"""
import functools, re
import build_graph as G
import constraints as C
import hms as HM
import progression as P

FLY = "MOVE_FLY"
PARTY_SIZE = 6      # include/constants/global.h
# Fossils are handed over here (data/maps/CinnabarIsland_PokemonLab_ExperimentRoom/
# scripts.inc, givemon), not at a catch stop that names the species.
FOSSIL_LAB = "CinnabarIsland_PokemonLab_ExperimentRoom"
BIRD = "bird"       # the stand-in, where a party holds line roots
NEVER = float("inf")

def species_of(step):
    """[(display name, share of encounters or None)] a catch stop lists, e.g. "Doduo (35%)"."""
    out = []
    for s in step.get("species") or []:
        m = re.fullmatch(r"(.+?)(?: \((\d+)%\))?", str(s))
        out.append((m.group(1), int(m.group(2)) if m.group(2) else None))
    return out

@functools.lru_cache(maxsize=4)
def _any_of(names):
    """A pattern for any of these names, the longest first (Mew is in Mewtwo)."""
    return re.compile("|".join(sorted(map(re.escape, names), key=len, reverse=True)))

def received(step, names):
    """Display names of the species a route step puts in the player's hands."""
    if step["kind"] == "catch": got = [n for n, _ in species_of(step)]
    elif step["kind"] == "event":
        # gifts and one-off catches name the species in the stop's title; a trade's
        # "(give X)" is the one handed over, not received
        title = step["what"].split(" (give ")[0]
        got = _any_of(tuple(names)).findall(title)
    else: got = []                # a rival stop names a starter
    return {n for n in got if n in names}

def _given(step, names):
    return {C.line_root(names[n]) for n in received(step, names)}

def gives(step, root, names, avail):
    """Does this route step put the line in the player's hands?"""
    fossil = (avail.get(root) or {}).get("kind") == "fossil"
    return root in _given(step, names) or (fossil and step["map"] == FOSSIL_LAB)

def caught_as(step, root, names, name=None):
    """The name a stop hands a line over under, where the section calls it `name`: the one
    rule for a stop that lists two forms of a line, which the bill (training_cost.
    use_route_handover) and the page (field_moves.handed_as, spares.py) all follow. The
    Safari Zone's Super Rod stop lists Dratini and Dragonair: a section that fields
    Dragonair at the level the water gives it means that catch, and the Dratini is the
    Pokédex's. A section that names neither is raising the most evolved one the stop gives,
    the nearest to what it fields, unless an in-game trade asks for that form: the Poliwhirl
    caught beside Poliwag goes to Cerulean's Jynx (src/data/ingame_trades.h). Forms that
    are alternatives (the Dojo's two) go by spelling."""
    got = sorted(n for n in received(step, names) if C.line_root(names[n]) == root)
    if name in got or not got: return name if got else None
    owed = {want for _sp, want, *_ in P.INGAME_TRADES}
    kept = [n for n in got if names[n] not in owed] or got
    return max(kept, key=lambda n: sum(C.evolves_into(names[o], names[n]) for o in kept))

def handed_over(route, avail, names):
    """line root -> (stage, step index) of the first route stop that hands it over. A
    line with no such stop (the starter, a prize) isn't listed."""
    waiting, out = {C.line_root(sp) for sp in avail}, {}
    for st in route["stages"]:
        for i, step in enumerate(st["steps"]):
            for r in [r for r in waiting if gives(step, r, names, avail)]:
                waiting.discard(r); out[r] = (st["stage"], i)
    return out

def early_flyers(result, route, avail, names):
    """stage -> (species name, hops): who makes the section's first flights, where they
    leave before the route hands its own Fly carrier over, and how many they are. The
    Aerodactyl of section 26 is revived where that section's first flight lands. Another
    of the party that knows Fly makes them."""
    got, out = handed_over(route, avail, names), {}
    def held(sp, at): return got.get(C.line_root(sp), (-1, 0)) < at
    for st in route["stages"]:
        sec = result.get(st["stage"])
        hm = next((h for h in (sec or {}).get("hms", []) if h["move"] == FLY and h.get("species")), None)
        if not hm: continue
        hops = [at for i, s in enumerate(st["steps"]) if s.get("fly")
                and not held(hm["species"], at := (st["stage"], i))]
        bird = next((t["name"] for t in sec["team"] if hops and held(t["species"], hops[0])
                     and any(mv["name"] == "Fly" for mv in t["moves"])), None)
        if bird: out[st["stage"]] = (bird, len(hops))
    return out

def fighters(sec, steps, battle_key):
    """step index -> line roots the section's log sends into that trainer's fight.
    Fights the route doesn't place are returned under None: they could be anywhere."""
    at = {battle_key(s["enc"].split(":")[-1]): i for i, s in enumerate(steps) if s.get("enc")}
    out = {}
    for e in sec.get("log", []):
        who = {C.line_root(st["bySpecies"]) for st in e["steps"] if st.get("bySpecies")}
        if who: out.setdefault(at.get(battle_key(e["id"].split(":")[-1])), set()).update(who)
    return out

class Run:
    """One solved core run laid along the route from HM02's section on. A "stretch" is
    the walk between two PCs, the only places the party can change."""
    def __init__(self, result, route, avail, names, battle_key, pc_on_walk):
        self.result = {int(s): sec for s, sec in result.items() if sec}
        self.route, self.names, self.avail = route, names, avail
        self.team = {s: {C.line_root(m["species"]): m["name"] for m in sec["team"]}
                     for s, sec in self.result.items()}
        self.first = G.ITEM_STAGE["ITEM_HM02"][0]
        self.walk = [(st["stage"], i, step) for st in route["stages"]
                     if st["stage"] >= self.first and st["stage"] in self.result
                     for i, step in enumerate(st["steps"])]
        self.pc = [pc_on_walk(step) for _, _, step in self.walk]
        # field_moves.py's carriers until a section's own is handed over
        # and whoever does a move the section has no carrier for
        self.early = {s: [x for k in ("earlyMoves", "walkMoves") for x in (sec.get(k) or {}).values()]
                      for s, sec in self.result.items()}
        self.lent = {C.line_root(x["species"]): x["by"] for xs in self.early.values() for x in xs}
        self.got = {**dict.fromkeys(self.lent, -1),         # caught before it is asked to help
                    **{r: self._arrives(r) for team in self.team.values() for r in team}}
        self.stretch, self.need, self.stages = [], [set()], [set()]
        fought = {st["stage"]: fighters(self.result[st["stage"]], st["steps"], battle_key)
                  for st in route["stages"] if st["stage"] in self.result}
        for t, (stage, i, step) in enumerate(self.walk):
            maps = [p[0] for p in step["path"]]
            leads = {w["map"]: w["lead"] for w in self.result[stage].get("wildPlan", [])}
            def wild(ms): return {C.line_root(names[leads[m]]) for m in ms if m in leads}
            if self.pc[t]:
                # the walk as far as the PC is still the old party's
                if not step.get("fly"):
                    self._needs(t - 1, wild(maps[:self.pc[t][1]]) | self.helpers(stage, i, 0, self.pc[t][1]))
                self.need.append(set()); self.stages.append(set())
                maps = maps[self.pc[t][1]:]
            self.stretch.append(len(self.need) - 1)
            self.stages[-1].add(stage)
            # a catch isn't in hand on the walk to it
            self._needs(t - 1, wild(maps) | self.helpers(stage, i, self.pc[t][1] + 1 if self.pc[t] else 0, NEVER))
            self._needs(t, fought[stage].get(i, set()) | self.carriers(stage))

    def _needs(self, t, roots):
        """Count these as needed in the current stretch, if in hand by step `t`: a plan
        can use a member before the route hands it over."""
        self.need[-1] |= {r for r in roots if self.got.get(r, -1) <= t}

    def _arrives(self, root):
        """Where on the walk this line is first in hand, -1 for before it starts."""
        since = min(s for s, team in self.team.items() if root in team)
        for t, (stage, _, step) in enumerate(self.walk):
            if stage == since and gives(step, root, self.names, self.avail): return t
        return -1

    def flyer(self, stage):
        """(root, name) of the member this section's own plan has carrying Fly."""
        hm = next((h for h in self.result[stage].get("hms", [])
                   if h["move"] == FLY and h.get("species")), None)
        return (C.line_root(hm["species"]), hm["by"]) if hm else None

    def carriers(self, stage):
        return {C.line_root(h["species"]) for h in self.result[stage].get("hms", [])
                if h.get("species")}

    def helpers(self, stage, i, lo, hi):
        """Who uses a field move between these corners of a step's walk while the section's
        own carrier isn't in hand yet."""
        return {C.line_root(x["species"]) for x in self.early[stage]
                for step, first, last in x["at"] if step == i and first <= hi and last >= lo}

    def name(self, root, stage):
        """What this line is called in a section, or when it was last fielded."""
        if not any(root in team for team in self.team.values()): return self.lent[root]
        at = [s for s in self.team if root in self.team[s]]
        return self.team[max((s for s in at if s <= stage), default=min(at))][root]

def flights(run):
    """Every Fly hop no party member can make, in route order. One its own flyer makes
    needs that member along from the PC before it. The Aerodactyl that flies from
    section 26 is revived only after the flight there."""
    hops = []
    for t, (stage, _, step) in enumerate(run.walk):
        if not step.get("fly"): continue
        own = run.flyer(stage)
        if own and run.got[own[0]] < t:
            if t: run.need[_flown_in(run, t)].add(own[0])
        else: hops.append({"stage": stage, "t": t, "to": step["fly"]})
    return hops

def _flown_in(run, t):
    """The stretch between two PCs that the flight at step `t` is made in: the one its
    landing ends, or, landing where there is no PC (Pallet Town: sections.pc_on_walk),
    the one that goes on past it, so whoever flies keeps its seat as far as the next PC."""
    return run.stretch[t] - 1 if run.pc[t] else run.stretch[t]

def pick_bird(run, hop, last):
    """The bird to borrow: a wild catch the route makes before the first flight that
    can learn Fly, of a line the party never fields meanwhile (a Dodrio brought in to
    fight has no slot for Fly). One met in the section HM02 is handed over in comes
    first (it goes straight into the party), then the commonest."""
    busy = {r for s, team in run.team.items() if run.first <= s <= last for r in team}
    stop = run.walk[hop["t"]][:2]
    best = None
    for st in run.route["stages"]:
        for i, step in enumerate(st["steps"]):
            if (st["stage"], i) >= stop: break
            if step["kind"] != "catch": continue
            for name, share in species_of(step):
                sp = run.names.get(name)
                if not sp or share is None or not HM.can_learn(sp, FLY): continue
                if C.line_root(sp) in busy: continue
                key = (st["stage"] != run.first, -share, st["stage"], i)
                if best is None or key < best[0]:
                    how = re.search(r"\(([^()]+)\)$", step["what"])
                    best = (key, {"species": sp, "name": name, "map": step["map"],
                                  "how": how.group(1) if how else "wild",
                                  "share": share, "caught": st["stage"]}, (st["stage"], i))
    if best is None: return None
    run.got[BIRD] = next((t for t, w in enumerate(run.walk) if w[:2] == best[2]), -1)
    return best[1]

def _seat(run, hops):
    """Give the bird a seat on each hop it can have one (`ok`), then walk the party along
    the route. Returns (start, events): the party each section starts with, and every
    change after that as (t, how, in, out). `how` is "pc" for a swap at a PC, "joins" for
    a catch or gift that finds a seat free and "boxed" for one sent to the PC because the
    party is full (GiveMonToPlayer, src/pokemon.c)."""
    for h in hops:
        need = run.need[_flown_in(run, h["t"])]
        h["ok"] = run.got.get(BIRD, NEVER) < h["t"] and len(need - {BIRD}) < PARTY_SIZE
        if h["ok"]: need.add(BIRD)
    def soonest(roots, k):
        nxt = {r: next((j for j in range(k, len(run.need)) if r in run.need[j]), NEVER) for r in roots}
        return sorted(roots, key=lambda r: (nxt[r], r)), nxt
    home = max((h["t"] for h in hops if h["ok"]), default=-1)      # the last landing
    party, start, events, done = set(), {}, [], None
    for t, (stage, _, _) in enumerate(run.walk):
        if done not in (None, stage): break
        k, team = run.stretch[t], set(run.team[stage])
        owned = {r for r, at in run.got.items() if at < t}
        due = {r for r in run.need[k] if run.got[r] >= t}      # handed over before the next PC
        if t: start.setdefault(stage, set(party))
        if t == 0 or run.pc[t]:
            # whoever is needed soonest stays, and a seat left over goes back to the six
            new = run.need[k] & owned
            stay, nxt = soonest(party - new, k)
            back, _ = soonest((owned & team) - party - new, k)
            for r in [r for r in stay if r in team or nxt[r] < NEVER] + back:
                if len(new) + len(due) < PARTY_SIZE: new.add(r)
            if t and new != party: events.append((t, "pc", new - party, party - new))
            party = new
        start.setdefault(stage, set(party))
        for r in soonest([r for r, at in run.got.items() if at == t], k)[0]:
            joins = len(party) + len(due - party - {r}) < PARTY_SIZE
            if joins: party.add(r)
            events.append((t, "joins" if joins else "boxed", {r}, set()))
        # with the last flight made and everybody back, the party is the section's own again
        if t >= home and not (owned & team) - party: done = stage
    return start, events

def plan(result, route, avail, names, battle_key, pc_on_walk):
    """stage -> the stand-in's part in that section, from the one HM02 is handed over
    in until the last flight is made and the party is whole again; {} when the party
    always has its own flyer.

      bird    {species, name, map, how, share, caught}, or None (every hop walks)
      hops    [{to, ok}] the flights here no party member can make: ok False means walk it
      first, last   the sections the bird serves from and to (None: it never flies)
      then    [section, name] of the member that takes Fly over, or None
      start   who is in the party when the section starts, the bird included
      away    the section's members left in the PC at that point
      events  [{i, how, at, in, out, teach}] every change on the way, at the route step `i`:
              how "pc" (swap on the walk there, at the Center in `at`), "joins" or
              "boxed" (see _seat). `in` is [{name, as}]: a Pokémon put away before the
              plan has it evolve comes out in its old form, `as` the section's name.
              `teach`: the bird joins the party for the first time, so it learns Fly

    `pc_on_walk(step)` is where a step's walk first reaches a PC, as (map, index into
    the step's path), or None.
    """
    run = Run(result, route, avail, names, battle_key, pc_on_walk)
    hops = flights(run)
    if not hops: return {}
    bird = pick_bird(run, hops[0], hops[-1]["stage"])
    start, events = _seat(run, hops)
    flown = [h["stage"] for h in hops if h["ok"]]
    last = max(flown, default=None)
    then = next(([s, run.flyer(s)[1]] for s in sorted(run.team)
                 if s >= hops[-1]["stage"] and run.flyer(s)), None)
    met = next((e for e in events if BIRD in e[2] and e[1] != "boxed"), None)
    form = {}                # what each member was called when it went in the PC
    def name(r, stage): return bird["name"] if r == BIRD else run.name(r, stage)
    def listed(roots, stage): return [name(r, stage) for r in sorted(roots)]
    out = {}
    for s in range(run.first, max([hops[-1]["stage"], *(start if flown else ())]) + 1):
        if s not in run.team: continue
        rec = out[s] = {"bird": bird if flown else None, "first": run.first, "last": last, "then": then,
                        "hops": [{"to": h["to"], "ok": h["ok"]} for h in hops if h["stage"] == s],
                        "start": None, "away": [], "events": []}
        if not flown or s not in start: continue
        t0 = next(t for t, w in enumerate(run.walk) if w[0] == s)
        rec["start"] = listed(start[s], s)
        rec["away"] = [form.get(r, name(r, s)) for r in sorted(
            r for r in run.team[s] if run.got[r] < t0 and r not in start[s])]
        for e in events:
            t, how, ins, outs = e
            if run.walk[t][0] != s: continue
            for r in outs: form[r] = name(r, s)
            # a catch is still what the route names there, not what the section trains it into
            if how != "pc": form.update({r: n for r in ins if (n := caught_as(run.walk[t][2], r, names, name(r, s)))})
            rec["events"].append({
                "i": run.walk[t][1], "how": how, "at": run.pc[t][0] if how == "pc" else None,
                "in": [{"name": form.get(r, name(r, s)), "as": name(r, s)} for r in sorted(ins)],
                "out": listed(outs, s), "teach": e is met})
            if how == "boxed": form = {**{r: name(r, s) for r in ins}, **form}
            else:
                for r in ins: form.pop(r, None)
    return out
