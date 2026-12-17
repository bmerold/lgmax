"""The stand-in flyer: who carries Fly in a core run until one of the six can.

The route flies from section 21 on (tour.py), but a core six often has no member
that can learn Fly until much later (Aerodactyl is revived at Cinnabar), and a few
never do. Fly needs only a body that can learn HM02, so the run borrows one: a bird
the route has already caught, kept in the party for the flights alone. It fights
nothing and takes no XP, so this runs AFTER the core solve and only annotates it --
no level, party or battle changes.

With a full party the bird needs somebody's slot. Every flight lands at a Pokémon
Center, where the PC swaps them back, so a member can give its slot up when it has
no fight and no field move between the last Center before the flight and the launch.
Where nobody can, that flight is walked.
"""
import re
import build_graph as G
import constraints as C
import hms as HM

FLY = "MOVE_FLY"
PARTY_SIZE = 6      # include/constants/global.h
# Fossils are handed over here (data/maps/CinnabarIsland_PokemonLab_ExperimentRoom/
# scripts.inc, givemon), not at a catch stop that names the species.
FOSSIL_LAB = "CinnabarIsland_PokemonLab_ExperimentRoom"

def _roots(sec):
    """line root -> display name of the section's party."""
    return {C.line_root(m["species"]): m["name"] for m in sec["team"]}

def _species_of(step):
    """[(display name, share of encounters or None)] a catch stop lists, e.g. "Doduo (35%)"."""
    out = []
    for s in step.get("species") or []:
        m = re.fullmatch(r"(.+?)(?: \((\d+)%\))?", str(s))
        out.append((m.group(1), int(m.group(2)) if m.group(2) else None))
    return out

def _given(step, names):
    """Line roots a route step puts in the player's hands."""
    if step["kind"] == "catch": got = [n for n, _ in _species_of(step)]
    else:
        # gifts and one-off catches name the species in the stop's title; a trade's
        # "(give X)" is the one handed over, not received
        title = step["what"].split(" (give ")[0]
        got = re.findall("|".join(sorted(map(re.escape, names), key=len, reverse=True)), title)
    return {C.line_root(names[n]) for n in got if n in names}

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
    """One solved core run laid along the route: who is in the party where."""
    def __init__(self, result, route, avail, names, battle_key, reaches_pc):
        self.result = {int(s): sec for s, sec in result.items() if sec}
        self.route, self.names = route, names
        self.steps = {st["stage"]: st["steps"] for st in route["stages"]
                      if st["stage"] in self.result}
        self.party = {s: _roots(sec) for s, sec in self.result.items()}
        self.fought = {s: fighters(self.result[s], steps, battle_key)
                       for s, steps in self.steps.items()}
        self.center = {s: [bool(x.get("fly") or reaches_pc(x)) for x in steps]
                       for s, steps in self.steps.items()}
        self.since = {s: {r: self._in_hand(s, r, avail) for r in self.party[s]}
                      for s in self.steps}

    def _in_hand(self, stage, root, avail):
        """The route step that puts this member in the party, -1 if it walks in with
        it: where it is caught or given, else the Center it is fetched from the PC at
        before its first fight."""
        if root in self.party.get(stage - 1, ()): return -1
        steps = self.steps[stage]
        fossil = (avail.get(root) or {}).get("kind") == "fossil"
        for i, step in enumerate(steps):
            if root in _given(step, self.names) or (fossil and step["map"] == FOSSIL_LAB):
                return i
        first = min((i for i, who in self.fought[stage].items()
                     if i is not None and root in who), default=None)
        if first is None: return -1
        return max((i for i in range(first + 1) if self.center[stage][i]), default=-1)

    def flyer(self, stage):
        """(root, name) of the member this section's own plan has carrying Fly."""
        hm = next((h for h in self.result[stage].get("hms", [])
                   if h["move"] == FLY and h.get("species")), None)
        return (C.line_root(hm["species"]), hm["by"]) if hm else None

    def carriers(self, stage):
        return {C.line_root(h["species"]) for h in self.result[stage].get("hms", [])
                if h.get("species")}

    def fights(self, stage, root):
        return sum(1 for e in self.result[stage]["log"]
                   if any(st.get("bySpecies") and C.line_root(st["bySpecies"]) == root
                          for st in e["steps"]))

def flights(run):
    """Every Fly hop no party member can make, in route order: {stage, i, to, window}.
    `window` maps each section walked since the last Pokémon Center to the line roots
    that fought there in that stretch; the party can't change inside it. The
    Aerodactyl that flies from section 26 is revived only after the flight there."""
    hops, window = [], {}
    for stage, steps in sorted(run.steps.items()):
        own = run.flyer(stage)
        fought = run.fought[stage]
        window[stage] = set(fought.get(None, ()))
        for i, step in enumerate(steps):
            if step.get("fly") and (own is None or run.since[stage][own[0]] >= i):
                hops.append({"stage": stage, "i": i, "to": step["fly"],
                             "window": {s: set(v) for s, v in window.items()}})
            if run.center[stage][i]:
                window = {stage: set(fought.get(None, ()))}
            window[stage] |= fought.get(i, set())
    return hops

def pick_bird(run, hop, last):
    """The bird to borrow: a wild catch the route makes before the first flight that
    can learn Fly, of a line the party never fields meanwhile (a Dodrio brought in to
    fight has no slot for Fly). One met in the section HM02 is handed over in comes
    first (it goes straight into the party), then the commonest."""
    handed = G.ITEM_STAGE["ITEM_HM02"][0]
    busy = {r for s, party in run.party.items() if handed <= s <= last for r in party}
    best = None
    for st in run.route["stages"]:
        for i, step in enumerate(st["steps"]):
            if (st["stage"], i) >= (hop["stage"], hop["i"]): break
            if step["kind"] != "catch": continue
            for name, share in _species_of(step):
                sp = run.names.get(name)
                if not sp or share is None or not HM.can_learn(sp, FLY): continue
                if C.line_root(sp) in busy: continue
                key = (st["stage"] != handed, -share, st["stage"], i)
                if best is None or key < best[0]:
                    how = re.search(r"\(([^()]+)\)$", step["what"])
                    best = (key, {"species": sp, "name": name, "map": step["map"],
                                  "how": how.group(1) if how else "wild",
                                  "share": share, "caught": st["stage"]})
    return best[1] if best else None

def _seat(run, hops):
    """Give each hop its `ok` and `bench` (line root): whose slot the bird takes."""
    for h in hops:
        choices = None
        for s in h["window"]:
            party = {r for r in run.party[s]
                     if s != h["stage"] or run.since[s][r] < h["i"]}
            if len(party) < PARTY_SIZE: continue
            free = party - run.carriers(s) - set().union(*h["window"].values())
            choices = free if choices is None else choices & free
        h["full"], h["free"] = choices is not None, choices or set()
    for h in hops:
        near = [x for x in hops if x["full"] and set(x["window"]) & set(h["window"])]
        # the same member for as many neighbouring flights as possible, so the
        # player isn't told to shuffle a different one through the PC each time
        h["bench"] = min(h["free"], default=None, key=lambda r: (
            -sum(r in x["free"] for x in near),
            sum(run.fights(s, r) for s in h["window"]), r))
        h["ok"] = not h["full"] or h["bench"] is not None

def plan(result, route, avail, names, battle_key, reaches_pc):
    """stage -> the stand-in's part in that section, from the one HM02 is handed over
    in to the last it flies in; {} when the party always has its own flyer.

      bird    {species, name, map, how, share, caught}, or None (every hop walks)
      hops    [{to, ok, bench}] the flights here no party member can make: ok False
              means walk it; bench is who gives up its slot, None when one is free
      tail    the same for the next section's flight, when the party leaves here full
              and reaches it without a Center on the way; else None
      rest    the one member whose slot covers all of the above and who has no fight
              or field move here, so it can sit the section out
      first, last   the sections the bird serves from and to
      then    [section, name] of the member that takes Fly over, or None

    `reaches_pc(step)` says whether the party can be changed at a PC on a step's walk.
    """
    run = Run(result, route, avail, names, battle_key, reaches_pc)
    hops = flights(run)
    if not hops: return {}
    _seat(run, hops)
    last = hops[-1]["stage"]
    bird = pick_bird(run, hops[0], last)
    if bird is None:
        for h in hops: h["ok"], h["bench"] = False, None
    then = next(([s, run.flyer(s)[1]] for s in sorted(run.steps)
                 if s >= last and run.flyer(s)), None)
    first = G.ITEM_STAGE["ITEM_HM02"][0]
    out = {}
    for s in range(first, last + 1):
        if s not in run.steps: continue
        party = run.party[s]
        def row(h):
            b = h["bench"]
            # a member left behind in the previous section may not be in this one's
            name = next((run.party[x][b] for x in (s, *h["window"]) if b in run.party[x]), None)
            return {"to": h["to"], "ok": h["ok"], "bench": name}
        here = [h for h in hops if h["stage"] == s]
        ahead = next((h for h in hops if h["stage"] > s and s in h["window"]), None)
        if len(party) < PARTY_SIZE: ahead = None
        uses = here + ([ahead] if ahead else [])
        sits = {h["bench"] for h in uses if h["bench"]}
        one = sits.pop() if len(sits) == 1 and all(h["ok"] for h in uses) else None
        if one and (len(party) < PARTY_SIZE or one not in party or one in run.carriers(s)
                    or run.fights(s, one)): one = None
        out[s] = {"bird": bird, "hops": [row(h) for h in here],
                  "tail": row(ahead) if ahead else None,
                  "rest": party[one] if one else None,
                  "first": first, "last": last, "then": then}
    return out
