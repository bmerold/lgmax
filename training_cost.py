"""What it costs to bring a Pokemon up to a section's level -- the price of the
"least training" objective.

The section simulator assumes every party member is already at the section's
level. For a Pokemon that has been fighting all along that is (roughly) true:
trainer battles paid its way. A NEWCOMER, or one coming back off the bench, has to
be ground up from where it actually is. This module prices that grind in the same
currency the simulator uses for battles -- turns -- so a newcomer earns its slot
only when it saves more battle turns than its training costs.

Sources (every fact from the decomp or from the grind simulator built on it):
  * The level you obtain a Pokemon at:
      - wild: the highest level its earliest encounter slot offers (progression
        records min/max from src/data/wild_encounters.json);
      - gifts, prizes, fossils, the starter: `givemon <species>, <level>` in the
        map scripts (data/maps/*/scripts.inc), including the variable form used by
        the Game Corner prize counter (`switch` / `case SPECIES_X, Label` ->
        `givemon VAR_TEMP_1, N`, with .ifdef FIRERED/LEAFGREEN) and the Dojo/Oak's
        Lab (`setvar VAR, SPECIES_X` ... `givemon VAR, N`);
      - static encounters: `setwildbattle <species>, <level>`;
      - in-game trades: the level of the Pokemon you hand over
        (CreateInGameTradePokemonInternal, src/trade_scene.c, reads
        gPlayerParty[playerSlot]'s MON_DATA_LEVEL);
      - evolutions: the level the line's base was obtained at (you train the base).
  * Turns to gain each level: the grind simulator's itineraries
    (data/training_<v>.json, journey mode, renewable TMs) -- the best wild area
    reachable at that point, the moves it would use, turns per level. Built by
    training.py (opt-in); the regular build reuses the cached file.
  * An in-game trade Pokemon earns 1.5x experience (the "traded mon" boost in
    Cmd_getexp, src/battle_script_commands.c), so its grind takes 2/3 the turns.
"""
import json, os, re
import engine as E
import progression as P
import constraints as C

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
TRADED_EXP = 1.5
GRIND_MODE, GRIND_TM = "journey", "renew"   # the app's default grind view

# ------------------------------------------------------------------ obtain levels
def _version_lines(text):
    """Drop the lines inside the other version's .ifdef block."""
    keep, out, stack = True, [], []
    mine = "FIRERED" if E.VERSION == "fr" else "LEAFGREEN"
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"\.ifdef\s+(\w+)", s)
        if m:
            stack.append(keep); keep = keep and m.group(1) == mine; continue
        if s == ".else":
            parent = stack[-1] if stack else True
            keep = parent and not keep; continue
        if s == ".endif":
            keep = stack.pop() if stack else True; continue
        if keep: out.append(line)
    return out

def _script_levels():
    """species -> level from givemon / setwildbattle across every map script."""
    base = os.path.join(E.REPO, "data/maps")
    out = {}
    for mp in sorted(os.listdir(base)):
        path = os.path.join(base, mp, "scripts.inc")
        if not os.path.exists(path): continue
        lines = _version_lines(open(path).read())
        alias = {m.group(1): m.group(2) for m in
                 (re.match(r"\.equ\s+(\w+),\s*(\w+)", l.strip()) for l in lines) if m}
        def var(v): return alias.get(v, v)
        # label -> the givemon level inside it
        label, give_in = None, {}
        setvars, gives = {}, []
        cases = []
        for l in lines:
            s = l.strip()
            m = re.match(r"^(\w+)::?$", s)
            if m: label = m.group(1); continue
            m = re.match(r"(?:givemon|setwildbattle)\s+(\w+)\s*,\s*(\d+)", s)
            if m:
                who, lv = m.group(1), int(m.group(2))
                if who.startswith("SPECIES_"):
                    out.setdefault(who, lv)
                else:
                    gives.append((var(who), lv))
                    if label: give_in[label] = lv
                continue
            m = re.match(r"setvar\s+(\w+)\s*,\s*(SPECIES_\w+)", s)
            if m: setvars.setdefault(var(m.group(1)), set()).add(m.group(2)); continue
            m = re.match(r"case\s+(SPECIES_\w+)\s*,\s*(\w+)", s)
            if m: cases.append((m.group(1), m.group(2)))
        # a `case SPECIES_X, Label` dispatch names the exact block per species
        for sp, lab in cases:
            if lab in give_in: out.setdefault(sp, give_in[lab])
        # otherwise every species set into the given variable gets its level
        for v, lv in gives:
            for sp in setvars.get(v, ()):
                out.setdefault(sp, lv)
    return out

_LEVELS = None
_FIRST = {}   # species -> the earlier form of its line the route hands over first

def use_route_handover(route, avail):
    """Bill a line from the form the walk first hands over (standin.handed_over). The
    route may also catch a later form for the Pokedex -- LeafGreen's section 19 fishes a
    4% Kingler a few stops after its Krabby -- but the party member is the first one,
    trained up and evolved (the guide's party lines follow that one: strip.held), so a
    fielded Kingler owes the Krabby's grind, not a wild Kingler's. Where that one stop
    lists two forms, standin.caught_as says which the later ones grew from (the rule the
    page's party lines go by too), and each form the stop gives is its own catch:
    Diglett's Cave gives a Dugtrio beside the Diglett. Opt-in like
    progression.use_evo_timing: the grind simulator runs before the route exists."""
    import standin, field_moves as FM
    names = {v["name"]: k for k, v in E.SPECIES.items()}
    stages = {st["stage"]: st["steps"] for st in route["stages"]}
    _FIRST.clear()
    for root, (stage, at) in standin.handed_over(route, avail, names).items():
        n = FM.handed_as(stages[stage][at], root, names)
        first = names[n] if n else root
        _FIRST.update({sp: first for sp in C.line_members(root) if C.evolves_into(first, sp)})
    return dict(_FIRST)

def first_form(species):
    """The form this species' bill starts from (use_route_handover): itself, where the
    route hands over no earlier one first."""
    return _FIRST.get(species, species)

def obtained_level(species, avail, _seen=None):
    """The level the run first holds this species at (see the module doc)."""
    global _LEVELS
    if _LEVELS is None: _LEVELS = _script_levels()
    rec = avail.get(species) or {}
    # a version's availability built in its own process (training._VERSION_CODE)
    # carries the level from that version's scripts
    if "obtainedLevel" in rec: return rec["obtainedLevel"]
    if species in _FIRST and _FIRST[species] not in (_seen or ()):
        return obtained_level(_FIRST[species], avail, (_seen or set()) | {species})
    kind = rec.get("kind")
    if kind == "wild":
        return rec.get("maxLevel") or rec.get("minLevel") or 5
    if kind == "evolution":
        seen = (_seen or set()) | {species}
        frm = rec.get("from")
        return obtained_level(frm, avail, seen) if frm and frm not in seen else 5
    if kind == "ingame_trade":
        given = next((g for r, g, _st, _n in P.INGAME_TRADES if r == species), None)
        return obtained_level(given, avail, (_seen or set()) | {species}) if given else 5
    if species in _LEVELS:
        return _LEVELS[species]
    return 5

def _caught_form(species, avail):
    """The form of `species`'s line the run catches or is given: the one the route hands
    over first (use_route_handover), else the base its evolution record leads back to."""
    if species in _FIRST: return _FIRST[species]
    seen = {species}
    while (avail.get(species) or {}).get("kind") == "evolution":
        species = avail[species].get("from")
        if species is None or species in seen: break
        seen.add(species)
    return species

def first_level_as(species, avail):
    """The lowest level the run's own Pokemon can be `species` at, or 0 where no level-up
    evolution lies between the form it is caught in and this one.

    A LEVEL evolution is only tried on gaining a level (GetEvolutionTargetSpecies,
    EVO_MODE_NORMAL, src/pokemon.c, called from the level-up paths alone), one form at a
    time. So a Koffing caught at 40, past its 35, is a Koffing until 41, and a Dratini
    caught at 55 is a Dragonair at 56 and a Dragonite at 57. The catch level is
    obtained_level's, the top of a wild range: the guide names no level to catch at, so a
    form it shows has to be one the highest catch can have become."""
    base = _caught_form(species, avail)
    if not base or base == species or base not in E.SPECIES: return 0
    forms = [species]
    while forms[0] != base:
        pre = _pre_evo(forms[0])
        if pre is None: return 0          # not below it in the line: caught as it is
        forms.insert(0, pre)
    reached, levelled = obtained_level(base, avail), False
    for frm, to in zip(forms, forms[1:]):
        ev = next(e for e in E.EVOS[frm] if e["to"] == to)
        if ev.get("method") == "LEVEL" and isinstance(ev.get("param"), int):
            reached = max(P.evolve_level(frm, to, ev["param"]), reached + 1)
            levelled = True
    return reached if levelled else 0

def evolved_by(species, level, avail):
    """Whether the run's own Pokemon can be `species` at `level` (see first_level_as)."""
    return level >= first_level_as(species, avail)

def _levels_into_held(species, level, avail):
    """Whether a LEVEL evolution of `species` is a form the run's own one can be at `level`."""
    return any(e.get("method") == "LEVEL" and evolved_by(e["to"], level, avail)
               for e in E.EVOS.get(species, []))

def outgrown(species, stage, level, avail):
    """constraints.outgrown for a party at `level`: the evolved form being reachable by
    this section doesn't make the run's own one it. A Koffing caught at 40 is still the
    form held in a section fought at 40."""
    return C.outgrown(species, stage, avail) and _levels_into_held(species, level, avail)

def level_evolved(species, level, avail):
    """progression.level_evolved for the run's own Pokemon: past the evolution level,
    and a level above its catch."""
    return P.level_evolved(species, level, avail) and _levels_into_held(species, level, avail)

def exp_factor(species, avail):
    return TRADED_EXP if (avail.get(species) or {}).get("kind") == "ingame_trade" else 1.0

# ------------------------------------------------------------------ grind turns
_PER_LEVEL = {}
def _per_level(lo_key, hi_key):
    """species name -> {level: midpoint of seg[lo_key]/seg[hi_key]} from the
    itineraries -- turns per level (tplLo/tplHi) or seconds per level
    (secLo/secHi)."""
    if (lo_key, hi_key) in _PER_LEVEL: return _PER_LEVEL[(lo_key, hi_key)]
    out = {}
    path = os.path.join(OUT, f"training_{E.VERSION}.json")
    if not os.path.exists(path):
        path = os.path.join(OUT, "training.json")
    data = json.load(open(path)) if os.path.exists(path) else {"itineraries": {}}
    for name, modes in data["itineraries"].items():
        per = {}
        for seg in (modes.get(GRIND_MODE) or {}).get(GRIND_TM) or []:
            if lo_key not in seg: continue
            for lv in range(seg["from"], seg["to"] + 1):
                per[lv] = (seg[lo_key] + seg[hi_key]) / 2.0
        out[name] = per
    _PER_LEVEL[(lo_key, hi_key)] = out
    return out

def _turns_per_level():
    """species name -> {level: turns to gain that level}, from the itineraries."""
    return _per_level("tplLo", "tplHi")

_PRE = None
def _pre_evo(species):
    global _PRE
    if _PRE is None:
        _PRE = {ev["to"]: frm for frm, evs in E.EVOS.items() for ev in evs}
    return _PRE.get(species)

def _form_from(species):
    """The lowest level `species` can be raised at as itself. A level evolution sets it, and a
    trade or a stone after one keeps it (Kadabra at 16, so Alakazam too). A form the route
    catches wild is raised from its catch level, so only one it raises (P.RAISED) or that no
    grass holds is held to this."""
    pre = _pre_evo(species)
    if not pre: return 0
    here = min((P.evolve_level(pre, species, ev["param"]) for ev in E.EVOS[pre]
                if ev["to"] == species and ev["method"].startswith("LEVEL")), default=0)
    if here and species not in P.RAISED: return 0
    return max(here, _raised_from(pre))

def _raised_from(species):
    pre = _pre_evo(species)
    if not pre: return 0
    return max(min((P.evolve_level(pre, species, ev["param"]) for ev in E.EVOS[pre]
                    if ev["to"] == species and ev["method"].startswith("LEVEL")), default=0), _raised_from(pre))

_MEDIAN = {}
def _level_value(table, species, lv):
    """The table's value for `species` (or, below its evolution level, its
    pre-evolution) gaining level lv -> lv+1, else the median species' value at
    that level -- for the rare level a species' itinerary skips."""
    sp = species
    # The itineraries are made before the route, with a wild Dragonair to fight from its catch
    # level down; one the route raises instead is still a Dratini there, and gains as one.
    # So is one that can't be this form yet: a Lv 10 Alakazam is an Abra, which knows Teleport alone.
    while _pre_evo(sp) and lv < _form_from(sp):
        sp = _pre_evo(sp)
    while sp:
        v = table.get(E.SPECIES[sp]["name"], {}).get(lv)
        if v is not None: return v
        sp = _pre_evo(sp)
    key = (id(table), lv)
    if key not in _MEDIAN:
        vals = sorted(per[lv] for per in table.values() if lv in per)
        _MEDIAN[key] = vals[len(vals) // 2] if vals else 0.0
    return _MEDIAN[key]

def grind_turns(species, frm, to):
    """Turns to grind `species` from level frm up to level to."""
    tpl = _turns_per_level()
    return sum(_level_value(tpl, species, lv) for lv in range(max(1, int(frm)), int(to)))

def turns_per_xp(species, level):
    """The grinding one point of experience saves `species` at `level`, in turns' worth of
    real time: what a share of a trainer's knockout is worth to one that is behind. The time
    and not the battle turns alone, since finding each wild Pokemon and going to heal is most
    of a grind, and a switch in a trainer battle costs neither."""
    import training as T      # here: training.py reads this module's inputs at import
    g = E.SPECIES[species]["growthRate"]
    step = T.exp_at_level(g, level + 1) - T.exp_at_level(g, level)
    return grind_seconds(species, level, level + 1) / T.SEC_PER_TURN / max(1, step)

# ------------------------------------------------------------------ grind time
# The same itineraries priced in real seconds (training.py's effective time per
# level: finding each wild battle, fighting it, and the Center round-trips), for
# the guide's playtime estimate. Turns stay the solver's currency.
def grind_seconds(species, frm, to, avail=None):
    """Real seconds to grind `species` from level frm up to level to (an in-game
    trade's 1.5x experience shortens it like the turns)."""
    spl = _per_level("secLo", "secHi")
    total = sum(_level_value(spl, species, lv) for lv in range(max(1, int(frm)), int(to)))
    return total / (exp_factor(species, avail) if avail else 1.0)

def join_cost(species, level, have_level, avail):
    """Turns of training to field `species` at `level` when it is at have_level."""
    if have_level >= level: return 0.0
    return grind_turns(species, have_level, level) / exp_factor(species, avail)

# ------------------------------------------------------------------ the roster
class Roster:
    """Who the run has trained, and to what level -- the one place that decides
    what a party member owes (the solver's objective, the guide's bill and the
    verify guard all ask it).

    Only a member that is sent into a fight owes a level: a Raticate along to Cut a tree
    needs none (Cut works at any level). A line that fought in the previous section has
    kept pace by fighting, so it owes nothing. Any other owes the levels between where it
    really is and the section: a newcomer from its obtain level, one that sat out, or was
    along without fighting, from the level it last had."""
    def __init__(self):
        self.last = {}        # line root -> the level it really has
        self.kept = set()     # roots that fought in the last section with a fight
        self.along = set()    # roots in the previous section's party, fighting or not
        self.raised = {}      # line root -> level its Pokedex evolution was ground to (core runs)

    def copy(self):
        r = Roster(); r.last = dict(self.last); r.kept = set(self.kept)
        r.along = set(self.along); r.raised = dict(self.raised)
        return r

    def _have(self, species, avail):
        root = C.line_root(species)
        have = self.last.get(root)
        return max(obtained_level(species, avail) if have is None else have,
                   self.raised.get(root, 0))

    def owed(self, species, level, avail):
        """(grind turns, from level, returning?) to send `species` into a fight at `level`."""
        root = C.line_root(species)
        if root in self.kept:
            return 0.0, level, False
        frm = self._have(species, avail)
        return join_cost(species, level, frm, avail), frm, root in self.last

    def held(self, species, avail):
        """The level the run's own one of this line really has."""
        return self._have(species, avail)

    def resting(self, species, avail):
        """The level `species` has where it fights nobody. An evolved form is at least at
        the level it evolved at: its Pokedex row makes that grind (sections.price_dex_evos),
        whether or not a party wants it."""
        return max(self._have(species, avail), first_level_as(species, avail))

    def field(self, fought, level, idle=()):
        """Record a section's party: `fought` at the section's level, and `idle`
        ({species: the level it stays at}). A section nobody fights in (the Safari Zone)
        changes who is along, but whoever kept pace so far still has."""
        if not fought and not idle: return
        self.along = {C.line_root(sp) for sp in [*fought, *idle]}
        for sp in idle: self.last[C.line_root(sp)] = idle[sp]
        if not fought: return
        self.kept = {C.line_root(sp) for sp in fought}
        for root in self.kept:
            self.last[root] = level
