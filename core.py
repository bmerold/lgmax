"""The core approach: one fixed team of up to six lines, run from the start.

The maximalist solve (sections._solve_run) picks the best party for every
section on its own, so a one-fight specialist joins whenever it saves a turn --
26 lines in a LeafGreen/Charmander run. Trainer experience is a fixed budget
(about 680k XP over the whole route, src/battle_script_commands.c: expYield *
level / 7, x1.5 in a trainer battle; splitting it between participants or with
an Exp. Share divides the same total), and one Medium Fast line costs ~166k XP
from L5 to L55, so the route only feeds a handful of lines on its own.

This module:
  * choose_cores  -- offers a few distinct sixes that clear the League (the
                     hardest test), each with every HM the route needs learnable
                     inside it and no legendary bird; the player picks one;
  * CoreLedger    -- the core's levels come from the XP it actually earns (not
                     the maximalist curve), topped up by grinding only where a
                     section can't be cleared at the level the ledger reached;
  * dex_grinds    -- the Pokedex evolution grinds each section asks for (evo_grind.py),
                     made as the walk comes to them: whoever of the six is the partner
                     earns half of every fight there. So do the walk's wild battles pay
                     whoever leads them (wild_xp);
  * FightLevels   -- the ledger carried through a section fight by fight: each
                     trainer's XP is in before the next one, and a grind is asked
                     for at the fight that needs it, not at the section's start;
  * solve_core_run -- the per-stage driver: the core alone first, and only where
                     it can't clear a section, either specialists or a higher
                     level -- whichever costs fewer turns (battle + training).

Fly answers no obstacle (hms.ALWAYS), so it is required only once a core
member can carry it; until then a stand-in flies (standin.py).
"""
import itertools
import math
import engine as E
import progression as P
import optimize as O
import candies as CANDY
import constraints as C
import field_bag as FB
import hms as HM
import training_cost as TC
import tactics as TAC
import sections as S

def bind(sections_module):
    """Work against the RUNNING solver. sections.py runs as __main__, so a plain
    `import sections` here would load a second copy with none of the solve
    inputs (_SECTIONS_GRAPH, HM_HELD, the caches) set; its workers call this."""
    global S
    S = sections_module

CORE_SIZE = 6
# Six lines reach about L50 on trainer XP alone by the Elite Four (~620k XP
# banked before Lorelei, split six ways), and the runs then raise to clear it:
# solved cores fight the League at L51-55. The pick screens and simulates at
# that fighting level, each line as the form it holds there (core_form) -- an
# L50 screen with final forms judged Dragonites that are still Dragonairs, and
# one with real forms clears too few sixes to offer a choice.
CORE_FIGHT_LEVEL = 55
CORE_SCREEN = 24        # lines promoted from the 1v1 screen to the combination search
CORE_OPTIONS = 4        # League-viable sixes offered to the player per run
CORE_SPARES = 6         # extra sixes solved in full: an option whose whole run wipes
                        # somewhere, or carries a line the League never sends in, is
                        # dropped and a spare takes its place (the passenger rule drops
                        # up to five of six in some runs, so two spares were too few)
OPTION_SPREAD = 2       # lines each option must change from every other one
CORE_SIM_BUDGET = 150   # League simulations spent finding them
CORE_GATHER = 3         # League-clearing sixes gathered per one offered, before
                        # the HM-coverage ranking picks the offered ones
RAISE_MAX = 12          # levels the core may grind above its ledger for one section
# The League level is a chance, not one run: the typical-outcome solve called a
# six clear at levels it won 4% of real-roll replays, and not clear at levels it
# won 95%. So a core enters at the lowest level that wins LEAGUE_RATE of its
# replays and still wins LEAGUE_HOLD at the next LEAGUE_ABOVE levels (a level can
# pick a worse line than the one below it) -- the League tab's own test
# (league_sets.clear_rate, _holds), on the run's real moves and levels.
LEAGUE_RATE = 0.9
LEAGUE_HOLD = 0.8
LEAGUE_ABOVE = (1, 2)
LEAGUE_TRIALS = 200
LEAGUE_TRIMS = (2, 4)    # levels above the lowest shared one that are trimmed from too
# Sixes the player chose from the League tab, offered beside the solver's own:
# (version, trades on, starter) -> final forms, starter first. They need not learn
# every HM among themselves -- a helper carries what they can't, and a six with no
# flyer borrows one (standin.py) -- so they skip choose_cores' HM rule, but are solved and guarded
# like any other core.
PICKED_SIXES = {
    ("lg", True, "Squirtle"): [
        ["SPECIES_BLASTOISE", "SPECIES_ALAKAZAM", "SPECIES_ELECTRODE",
         "SPECIES_FLAREON", "SPECIES_LAPRAS", "SPECIES_RHYDON"]],
}
TRAINER_BONUS = 1.5     # src/battle_script_commands.c: BATTLE_TYPE_TRAINER exp x150/100

def _exp():
    import training as T      # lazily: training.py does work at import
    return T

_EXP_AT = {}
def _exp_at(growth, level):
    """training.exp_at_level, remembered: gExperienceTables never changes."""
    key = (growth, level)
    if key not in _EXP_AT: _EXP_AT[key] = _exp().exp_at_level(growth, level)
    return _EXP_AT[key]

# ------------------------------------------------------------------ forms
def chain(target):
    """The evolution chain from the line's base form to `target`, in order."""
    out = [target]
    while S._pre_evo(out[0]):
        out.insert(0, S._pre_evo(out[0]))
    return out

def _evo(frm, to):
    return next((e for e in E.EVOS.get(frm, []) if e["to"] == to), None)

def core_form(target, stage, level, avail):
    """The form of `target`'s line held at `stage` with the core at `level`, or
    None before any form can be held. A LEVEL evolution follows the ledger's
    level (the core may be ahead of the curve availability was derived from);
    stone, trade and the rest follow availability."""
    held = None
    for sp in chain(target):
        rec = avail.get(sp)
        own = bool(rec) and rec["stage"] <= stage and rec.get("kind") != "evolution"
        e = _evo(held, sp) if held else None
        if e is not None:
            if e["method"] == "LEVEL" and isinstance(e["param"], int):
                grown = P.evolve_level(held, sp, e["param"]) <= level and sp in avail
            else:
                grown = bool(rec) and rec["stage"] <= stage
                # a held stone/trade evolution also waits for the move's level
                grown = grown and (P.evo_delay(held, sp) or 0) <= level
            if rec and rec.get("requiresTrade") and not O.ALLOW_TRADE:
                grown = False
            # a LEVEL evolution follows the ledger, but none may cross into the
            # National Dex before it's granted (progression.NATIONAL_DEX_STAGE)
            if P.NAT_DEX.get(sp, 0) > 151 and stage < P.NATIONAL_DEX_STAGE:
                grown = False
            grown = grown and C.allowed(sp)
        else:
            grown = False
        # not before the one the run caught can have levelled into it: a Koffing that
        # joins at 40 is a Koffing until 41, and a Krabby's Kingler is not the wild
        # Kingler fished later (training_cost.first_level_as)
        if not TC.evolved_by(sp, level, avail):
            grown = own = False
        if (grown or own) and C.allowed(sp):
            held = sp
        elif held is not None:
            break
    return held

# ------------------------------------------------------------------ the pick
def _league():
    """The League's battles and its opposing Pokemon, built the way
    solve_section builds them."""
    encs = [e for e in S._SECTIONS_GRAPH.get(TAC.LEAGUE_STAGE, [])]
    return encs

def _field_hms():
    """Every HM move some stage of the route requires."""
    out = set()
    for st in P.STAGES:
        if st["id"] <= P.ROUTE_MAX_STAGE:
            out.update(HM.moves_here(st["id"]))
    return sorted(out)

def _line_learns(target, mv):
    return any(S.field_can_learn(sp, mv) for sp in chain(target))

def _final_candidates(starter, avail):
    stage = TAC.LEAGUE_STAGE
    cands = [sp for sp in O.candidates(stage)
             if C.starter_of(sp) in (None, starter) and C.allowed(sp)
             and sp not in S.NO_TEAM_SPECIES]
    have = set(cands)
    # the most evolved reachable form only: Kadabra and Alakazam are one line
    return [sp for sp in cands
            if not any(e["to"] in have for e in E.EVOS.get(sp, []))]

def _cost_row(sp, opponents, badges, level):
    """HP share `sp` loses beating each League foe one on one (>= 1: it loses)."""
    stage = TAC.LEAGUE_STAGE
    pm = O.player_mon(sp, level)
    pool = O.move_pool(sp, level, stage)
    mvs = S.choose_moveset(pm, pool, opponents, badges) if pool else []
    return [S.duel_cost(pm, opp, mvs, badges)[0] for opp in opponents]

def core_commitments(team, picks):
    """The run's one-time choices with this core's own made: a core holding
    Jolteon has taken the Eevee as a Jolteon whatever the maximalist run chose
    (the same for the fossil and the Dojo prize)."""
    out = dict(picks or {})
    for sp in team:
        for f in chain(sp):
            hit = C._SPECIES_COMMIT.get(f)
            if hit: out[hit[0]] = hit[1]
    return out

def league_idle(team, log):
    """Core lines the League never credits with a KO. The six is picked backwards
    from the League, so a line that is never sent in there (or only trades itself
    away with Explosion / Self-Destruct) is a passenger: it still takes a sixth of
    the pooled XP and is billed every grind, and a line that fights would earn it.
    `log` is a section's battle log (sections.simulate_team)."""
    return idle_lines(team, S.league_hitters(log))

def idle_lines(team, hit):
    """league_idle, from the line roots that do land one (sections.league_hitters)."""
    return sorted(C.line_root(sp) for sp in team if C.line_root(sp) not in hit)

def _differs(team, chosen):
    """A new option must change at least two lines from every one already kept,
    so the choice offered is a real one, not one swapped member."""
    roots = {C.line_root(sp) for sp in team}
    return all(len(roots - {C.line_root(sp) for sp in t}) >= OPTION_SPREAD for t in chosen)

def _forms_at(team, stage, level, avail):
    """The six as the forms held at `level` (core_form), for a League sim."""
    return [core_form(sp, stage, level, avail) or sp for sp in team]

def choose_cores(starter, avail, n=CORE_OPTIONS + CORE_SPARES, level=CORE_FIGHT_LEVEL):
    """Up to `n` sixes (starter line included) that clear the League at `level`,
    best first, each with every field HM learnable inside it and no legendary
    bird (sections.NO_TEAM_SPECIES). The one-time choices (Eevee, fossil, Dojo)
    are opened for the pick -- each core makes its own (core_commitments).
    Returns [final-form species lists, starter first]."""
    stage = TAC.LEAGUE_STAGE
    badges = O.badges_for(stage)
    keep = dict(C.COMMITMENTS)
    C.set_commitments({})
    try:
        encs = [e for e in _league() if S.variant_ok(e, starter)]
        opponents = [E.realize_trainer_mon(e["trainerConst"], i)
                     for e in encs for i in range(len(e["party"]))]
        cands = _final_candidates(starter, avail)
        head = next(sp for sp in cands if C.starter_of(sp) == starter)
        # each line as the form it is AT the pick level (a Dragonite line is a
        # Dragonair at L50), as solve_core_run will field it
        rows = {sp: _cost_row(core_form(sp, stage, level, avail) or sp, opponents, badges, level)
                for sp in cands}
    finally:
        C.set_commitments(keep)
    wins = lambda sp: sum(1 for x in rows[sp] if x < 1.0)
    ranked = sorted((sp for sp in cands if sp != head),
                    key=lambda sp: (-wins(sp), sum(min(x, 1.5) for x in rows[sp]),
                                    E.SPECIES[sp]["name"]))
    pool = ranked[:CORE_SCREEN]
    hms = _field_hms()
    moon_cap = S.moon_budget(stage)
    # Once all six are held the party is full, so a field move the section needs
    # has to be learnable by a form held THEN -- a Dragonite that would carry Cut
    # is still a Dragonair at Silph Co. and leaves no slot for a carrier. Forms
    # are taken at the maximalist curve's level (the ledger only runs ahead of it).
    C.set_commitments({})
    try:
        route = [st["id"] for st in P.STAGES if st["id"] <= P.ROUTE_MAX_STAGE]
        need = {st: {mv for mv in HM.moves_here(st) if mv != "MOVE_FLY"} for st in route}
        # every field move incl. Fly, for the gap count that ranks the options
        need_all = {st: set(HM.moves_here(st)) for st in route}
        held_hm = {}
        for sp in [head] + pool:
            row = {}
            for st in route:
                f = core_form(sp, st, P.STAGE_BY_ID[st]["level"], avail)
                row[st] = None if f is None else {mv for mv in need_all[st] if S.field_can_learn(f, mv)}
            held_hm[sp] = row
    finally:
        C.set_commitments(keep)

    def full_party_ok(team):
        for st in route:
            if not need[st]: continue
            rows = [held_hm[sp][st] for sp in team]
            if any(r is None for r in rows): continue      # a slot is free for a carrier
            if not need[st] <= set().union(*rows): return False
        return True

    def hm_gaps(team):
        """(stage, field move) pairs no form of the six HELD then can learn --
        each is a section that needs an outside carrier (Fly included: walking
        is the cost). A Dragonite that only exists at L55 covers nothing before."""
        n = 0
        for st in route:
            rows = [held_hm[sp][st] for sp in team if held_hm[sp][st] is not None]
            n += len(need_all[st] - set().union(*rows)) if rows else len(need_all[st])
        return n
    def legal(team):
        roots, groups = set(), set()
        for sp in team:
            if C.conflicts(sp, roots, groups): return False
            roots.add(C.line_root(sp))
            g = C.exclusive_group(sp)
            if g: groups.add(g)
        if sum(1 for sp in team if sp in S.MOON_EVOS) > moon_cap: return False
        return (all(any(_line_learns(sp, mv) for sp in team) for mv in hms)
                and full_party_ok(team))

    def cost(team):
        un = tot = 0.0
        for k in range(len(opponents)):
            b = min(rows[sp][k] for sp in team)
            un += b >= 1.0
            tot += min(b, 1.5)
        return (un, round(tot, 4))

    scored = sorted((cost((head,) + rest), (head,) + rest)
                    for rest in itertools.combinations(pool, CORE_SIZE - 1)
                    if legal((head,) + rest))
    # the 1v1 screen ignores switching, PP and the League's items: walk the
    # screen's order, re-score each distinct-enough six with the section
    # simulator itself (under that six's own one-time choices), keep the ones
    # that clear, and rank those by the simulator
    # gather League-clearing sixes (more than offered), then offer the ones that
    # lean least on outside HM carriers, best League result first among equals
    found, sims = [], 0
    for _c, team in scored:
        if len(found) >= n * CORE_GATHER or sims >= CORE_SIM_BUDGET: break
        if not _differs(team, [t for _k, t in found]): continue
        C.set_commitments(core_commitments(team, keep))
        try:
            res = S.solve_section(stage, S._SECTIONS_GRAPH.get(stage, []), starter, avail,
                                  core=_forms_at(team, stage, level, avail),
                                  specialists=False, level_override=level)
        finally:
            C.set_commitments(keep)
        sims += 1
        # must clear, and every line must land a KO (no passenger)
        if res["unanswered"] == 0 and not league_idle(team, res["log"]):
            found.append(((hm_gaps(team), res["faints"], res["turns"]), list(team)))
    found.sort(key=lambda kt: kt[0])
    kept = []
    for k, team in found:
        if len(kept) >= n: break
        if _differs(team, [t for _k, t in kept]):
            kept.append((k, team))
    if not kept:
        kept = [((0, 0.0), list(scored[0][1] if scored else [head] + pool[:CORE_SIZE - 1]))]
    kept.sort(key=lambda kt: kt[0])
    return [t for _k, t in kept]

# ------------------------------------------------------------------ the XP ledger
class CoreLedger:
    """Each core line's experience total. Trainer XP is credited to whoever was
    sent in against a foe (Gen 3 splits a KO between participants), then pooled
    across the core and spread to the lowest-levelled first -- a player who leads
    with the laggard, or hands it the Exp. Share, moves XP exactly this way, and
    the pool is conserved. Experience the guide has one of them earn by name, as the
    partner of an evolution grind or leading the wild battles of a walk, is that one's
    alone (`earn`). A line joins at its obtain level."""
    def __init__(self, targets):
        self.targets = list(targets)
        self.exp = {}            # target -> total experience
        self.pool = 0.0          # earned XP not yet absorbed by a level
        self._lv = {}            # target -> a level its experience has passed

    def __repr__(self):      # what sections.CHECK_SOLVED compares
        return f"CoreLedger({sorted(self.exp.items())}, {self.pool})"

    def growth(self, t):
        return E.SPECIES[t]["growthRate"]

    def level(self, t):
        if t not in self.exp: return None
        # experience only ever rises, so the count resumes from the last answer
        # (asked after every fight of every walk: FightLevels)
        g, lv, exp = self.growth(t), self._lv.get(t, 1), self.exp[t]
        while _exp_at(g, lv + 1) <= exp: lv += 1
        self._lv[t] = lv
        return lv

    def join(self, t, level):
        if t not in self.exp:
            self.exp[t] = float(_exp().exp_at_level(self.growth(t), level))

    def raise_to(self, t, level):
        """Grinding (billed by the roster) brings a line up to `level`."""
        need = _exp().exp_at_level(self.growth(t), level)
        if self.exp.get(t, 0) < need: self.exp[t] = float(need)

    def earn(self, t, xp):
        """Experience one line earns by itself."""
        self.exp[t] += xp

    def credit(self, xp, among=None):
        """Pool `xp` and spread it, lowest level first. `among` keeps it to those
        lines (the ones in the party at that fight); what nobody there can take
        waits in the pool."""
        self.pool += xp
        held = [t for t in self.targets if t in self.exp and (among is None or t in among)]
        while held and self.pool > 0:
            t = min(held, key=lambda x: (self.level(x), self.targets.index(x)))
            lv = self.level(t)
            step = _exp_at(self.growth(t), lv + 1) - self.exp[t]
            if step > self.pool:
                self.exp[t] += self.pool; self.pool = 0.0
            else:
                self.exp[t] += step; self.pool -= step

    def copy(self):
        c = CoreLedger(self.targets); c.exp = dict(self.exp); c.pool = self.pool
        c._lv = dict(self._lv)
        return c

_NAME_TO_SP = None
def _species_by_name(name):
    global _NAME_TO_SP
    if _NAME_TO_SP is None:
        _NAME_TO_SP = {v["name"]: k for k, v in E.SPECIES.items()}
    return _NAME_TO_SP.get(name)

def battle_shares(steps, kind, core_species, avail, holder=None):
    """{core species: the XP it gained} in one battle, from its log steps. A foe's steps
    run until its HP reaches 0; everyone sent in against it shares the KO (integer
    split, then the trainer and traded multipliers, as the battle script does:
    Cmd_getexp, src/battle_script_commands.c). One that has fainted by then gets none and is
    not counted in the split. One that was not sent in gets none either, but for the Exp. Share's `holder`, who gets half of the KO and leaves the other half to them."""
    T = _exp()
    got = {}
    bonus = TRAINER_BONUS if kind not in ("wild", "scripted") else 1.0
    by, foe_key = [], None
    for st in steps:
        # a foe left unanswered never reaches the KO below, so start each
        # new foe's participant list afresh (its fainted attackers earn
        # nothing from the next foe's KO)
        key = st.get("_oppIdx") or (st.get("opp"), st.get("lvl"))
        if key != foe_key:
            by, foe_key = [], key
        if st.get("leadSpecies"): by.append(st["leadSpecies"])   # out first, switched at once
        by.append(st.get("bySpecies"))
        if st.get("faint"): by = [b for b in by if b != st.get("bySpecies")]
        if st.get("foeHpLeft", 1) <= 0 or st.get("selfKO"):
            foe = _species_by_name(st["opp"])
            if foe:
                base = T.exp_on_ko(E.SPECIES[foe]["expYield"], st["lvl"])
                who = [b for b in dict.fromkeys(by) if b]
                if holder: got[holder] = got.get(holder, 0.0) + max(1, base // 2) * bonus * TC.exp_factor(holder, avail)
                share = (base // 2 if holder else base) // max(1, len(who))
                for b in who:
                    if b in core_species:
                        got[b] = got.get(b, 0.0) + share * bonus * TC.exp_factor(b, avail)
            by = []
    return got

_SHARE_STAGE = None
def exp_share_stage():
    """The section whose walk picks up the Exp. Share (tour.HELD_BACK); it is worn from the next on."""
    global _SHARE_STAGE
    if _SHARE_STAGE is None:
        _SHARE_STAGE = next((st["stage"] for st in S._route_stages() for s in st["steps"]
                             if "Exp. Share" in str(s.get("what"))), math.inf)
    return _SHARE_STAGE

def fight_xp(l, species, avail):
    """{species: the XP one log row pays it}, for whoever replays a run (inhand.py, verify.py)."""
    return battle_shares(l["steps"], l["kind"], species, avail, l.get("expShare"))

def battle_xp(steps, kind, core_species, avail):
    """All the XP the core members gained in one battle (battle_shares, summed)."""
    return sum(battle_shares(steps, kind, core_species, avail).values())

def wild_xp(plan, avail):
    """{lead's name: the experience the wild battles of one map pay it} from a section's
    `wildPlan` row: the battles the walk meets, over the map's own slots, less the ones the
    lead has no answer to. The guide's walk leads with it, so it is sent out alone
    (Cmd_getexp, src/battle_script_commands.c). None in the Safari Zone, where nothing is
    fought."""
    if S._catch_only_map(plan["map"]): return {}
    lead = _species_by_name(plan["lead"])
    each = sum(r["share"] * _exp().exp_on_ko(E.SPECIES[r["species"]]["expYield"], r["level"])
               for r in plan["rows"] if not r["walled"])
    return {plan["lead"]: plan["battles"] * each * TC.exp_factor(lead, avail)}

def earned_xp(res, core_species, avail):
    """Trainer XP the core members of a solved section gained (battle_xp, summed)."""
    return sum(battle_xp(log.get("steps", []), log.get("kind"), core_species, avail)
               for log in res.get("log", []))

# ------------------------------------------------------------------ fight by fight
# A plan that has a weaker member out first must hold at least this often (plan_vs's win
# chance for each share): the experience is not worth a faint.
TEACH_P = 0.95

class FightLevels:
    """How a section's walks level the core (sections.LEVELLING): from `ledger`,
    the six's experience as the section starts, each trainer's XP is credited the
    moment the fight ends, so the next one is fought at the level that reached.
    One level for the whole section asked for it all up front -- a Squirtle ground
    to the level Viridian Forest's last Bug Catcher wants before meeting the first,
    when the first four hand most of it over.

    `lines` maps each fielded core form to its ledger line. `raise_at` = (battle
    id, floor, lines or None for all) grinds whoever of them is below `floor` up to it
    just before that fight: the one the six couldn't win on experience alone. The form and the moves stay
    the section's (a level gained here is stats only), so no fight is planned
    with more than the player has."""
    def __init__(self, ledger, lines, avail, stage, raise_at=None, teaching=True, bag=None):
        self.teaching = teaching      # may a weaker member go out first for the experience?
        self.bag = bag or FB.Bag()    # what is in the bag as the section starts
        self.has_share = stage > exp_share_stage()
        self.ledger, self.lines = ledger, dict(lines)
        self.avail, self.stage, self.raise_at = avail, stage, raise_at
        self.badges = O.badges_for(stage)
        self._learns = {}

    def begin(self):
        return _Walk(self)

    def learns(self, species, line, old, new):
        """The damaging moves `species` learns by level-up going from `old` to
        `new`, in learn order. None past the level its line would have evolved at
        (core_form): the walk keeps the section's form, and the evolved one learns
        its moves at other levels (Wartortle's Bite is 19, Squirtle's 18)."""
        key = (species, old, new)
        if key not in self._learns:
            cap = old
            while cap < new and core_form(line, self.stage, cap + 1, self.avail) == species:
                cap += 1
            was = set(O.move_pool(species, old, self.stage))
            self._learns[key] = [mv for mv in O.move_pool(species, cap, self.stage)
                                 if mv not in was]
        return self._learns[key]

    def key(self):
        """What a solve under this reads, beyond the party (measure.py)."""
        return (sorted(self.ledger.exp.items()), self.ledger.pool,
                sorted(self.lines.items()), self.raise_at, self.teaching, self.bag.key())

class _Walk:
    """One walk of the section under a FightLevels: its own copy of the ledger,
    the grinds it made on the way (`bills`, training rows naming the fight) and
    the first fight it could not answer (`failed_at`, a battle id)."""
    def __init__(self, plan):
        self.plan, self.ledger, self.lines = plan, plan.ledger.copy(), plan.lines
        self.bills, self.failed_at, self._in = [], None, None
        self.learnt = {}     # species -> {move: (where from, PP used, PP left)}
        self.use = FB.Use(plan.bag, plan.stage)
        self.holder = None   # who has the Exp. Share

    def _level_up(self, m, line, lv):
        """`m` reaches `lv`: the new level's stats, and a level-up move where a
        slot is free (the game then teaches it unasked; with four moves it asks
        which to forget, and the section's moveset stands). An in-game trade that
        outgrows its badge's cap starts to disobey."""
        p = self.plan
        for mv in p.learns(m.species, line, m.level, lv):
            if len(m.moves) >= 4: break
            if mv not in m.moves: m.learn(mv, S.move_origin(m.species, lv, mv))
        m.relevel(O.player_mon(m.species, lv), S.obey_factor(m.species, lv, p.badges, p.avail))

    def close(self, team):
        """The walk is over: every member is its section-start self again, and
        what it learnt is kept here for the guide (show)."""
        self.use.end()
        for m in team:
            if m.learnt:
                self.learnt[m.species] = {mv: (src, m.used[mv], m.pp[mv])
                                          for mv, src in m.learnt.items()}
            m.rebase()

    def show(self, team):
        """Put the moves this walk learnt back on its party, as it ended."""
        for m in team:
            for mv, (src, used, pp) in self.learnt.get(m.species, {}).items():
                m.learn(mv, src); m.used[mv], m.pp[mv] = used, pp

    def _here(self, have):
        return [(m, self.plan.lines[m.species]) for m in have if m.species in self.plan.lines]

    def enter(self, enc, have, failed):
        """Before a fight: the grind it needs, if this is the one, then every
        member in the party at the level its experience has reached."""
        p, here = self.plan, self._here(have)
        if p.raise_at and p.raise_at[0] == enc["id"]:
            floor = p.raise_at[1]
            for m, t in here:
                frm = self.ledger.level(t)
                if frm >= floor or not (p.raise_at[2] is None or t in p.raise_at[2]): continue
                self.ledger.raise_to(t, floor)
                row = S.training_row(m.species, m.name, frm, floor,
                                     TC.join_cost(m.species, floor, frm, p.avail), True, p.avail)
                self.bills.append({**row, "before": enc["id"], "beforeName": enc["name"]})
        for m, t in here:
            lv = self.ledger.level(t)
            if lv > m.level: self._level_up(m, t, lv)
        self._in = ({m.name: m.level for m, _t in here}, failed)
        # The Exp. Share stays on one Pokemon for the section, the one furthest behind,
        # and moves only if that one is down: nobody with 0 HP earns (Cmd_getexp)
        up = [(self.ledger.level(t), self.ledger.exp[t], m.species) for m, t in here if m.alive()]
        if p.has_share and up and self.holder not in {sp for _lv, _x, sp in up}: self.holder = min(up)[2]

    def choose(self, have, opp, plan, entries, fresh, plan_for, active):
        """How one foe is taken: (who leads for the experience or None, the plan, turns spent
        on a Potion first). The plan is made again after each Potion, since who can fight on
        changes what is quickest. `plan_for(members, lead)` plans the foe."""
        use, waited, out = self.use, 0.0, None      # out: who took a Potion in the battle, so is on the field
        plan = use.ether(have, plan, lambda: plan_for(have, active))
        pupil = None
        if plan and fresh: pupil, plan = self.teach(have, opp, plan, lambda m: plan_for(have, m))
        lead = pupil or active
        while plan and (short := use.short(plan)):
            need, m, thr = short[0]
            if use.before_it(m, need, entries):
                plan = plan_for(have, lead); continue
            # no room for one before the battle: somebody else, or a Potion in it
            rest = plan_for([x for x in have if x is not m], out or (None if lead is m else lead))
            turns = sum(seg[3] for seg in plan)
            if lead is m and pupil is m: rest = None
            if rest and not use.short(rest) and sum(seg[3] for seg in rest) <= turns + FB.OTHER_TURNS:
                plan = rest; break
            if use.within(m, thr, need):
                # (whoever led for the experience switches first, a turn no plan has now)
                waited += 1.0 + (pupil is not None and lead is pupil and m is not pupil); plan = plan_for(have, m); lead = out = m; continue
            use.low += 1; break
        if plan and pupil is not None and plan[0][0] is pupil: pupil = None
        return pupil, plan, waited

    def teach(self, have, opp, plan, starting_with):
        """Who goes out first against `opp` for the experience: (member, the plan that then
        follows), or (None, plan) where nobody should. Everyone sent out shares the KO
        (Cmd_getexp), so a member behind the others can lead and switch, which costs the turn
        and the hit the switch brings, or win the fight itself and keep it all. It is worth it
        where the grinding that experience saves is longer than the turns it adds.
        `starting_with(m)` plans the foe with `m` on the field, the switch priced."""
        p, here = self.plan, self._here(have)
        if not p.teaching: return None, plan
        base = E.SPECIES[opp["species"]]["expYield"]
        ko = _exp().exp_on_ko(base, opp["level"]) * TRAINER_BONUS / (2 if self.holder else 1)
        fighters = {seg[0] for seg in plan}
        lead = max((m.level for m in fighters), default=0)
        cost = sum(seg[3] for seg in plan)
        fine = min(seg[13] for seg in plan)
        best = (0.0, None, plan)
        for m, _line in here:
            # one that is level with whoever fights has no levels to catch up
            if m in fighters or m.level >= lead or not m.alive(): continue
            alt = starting_with(m)
            if not alt: continue
            # never a likelier loss than the plan without it, nor a member fallen for it
            if min(seg[13] for seg in alt) < min(fine, TEACH_P): continue
            shares = len({seg[0] for seg in alt} | {m})
            saved = ko / shares * TC.exp_factor(m.species, p.avail) * TC.turns_per_xp(m.species, m.level)
            gain = saved - (sum(seg[3] for seg in alt) - cost)
            if gain > best[0] + 1e-9:
                best = (gain, None if alt[0][0] is m else m, alt)
        return best[1], best[2]

    def leave(self, enc, entries, have, failed):
        """After a fight: its XP goes to the lines that were in the party for it.
        -> the levels they went in at, for the log."""
        levels, was = self._in
        if failed > was and self.failed_at is None: self.failed_at = enc["id"]
        holder = next((m.species for m in have if m.species == self.holder and m.alive()), None)
        self.shared = holder
        for sp, xp in battle_shares(entries, enc["kind"], self.plan.lines, self.plan.avail, holder).items():
            self.ledger.earn(self.plan.lines[sp], xp)
        return levels

def catch_up(before, walk, prior):
    """The turns of grinding a walk's experience saves the members behind the strongest:
    the League asks a level of all six, so what one far behind earns now is not ground then.
    The strongest needs none. Grinds the walk billed are not counted as earned."""
    billed = {}
    for b in walk.bills:
        t = walk.lines[b["species"]]
        g = before.growth(t)
        billed[t] = billed.get(t, 0) + max(0, _exp_at(g, b["to"]) - max(before.exp[t], _exp_at(g, b["from"])))
    top = max((lv for lv in map(walk.ledger.level, walk.ledger.exp) if lv), default=0)
    out = 0.0
    for sp, t in walk.lines.items():
        lv = before.level(t)
        if lv is None or lv >= top: continue
        got = walk.ledger.exp[t] - before.exp[t] - billed.get(t, 0)
        # only up to the strongest's level: past it there is nothing to catch up
        got = min(got, _exp_at(before.growth(t), top) - before.exp[t])
        if got > 0: out += got * TC.turns_per_xp(sp, lv)
    return out

# ------------------------------------------------------------------ the evolution grinds
def dex_grinds(stage, starter, result, ledger, roster, raiser, targets, avail):
    """The section's Pokedex evolution grinds that no fight of the run has made by now
    (sections.grows_free), planned with the party as it comes in: [plan] (evo_grind.Raiser).
    Left out: the six's own lines, which get there on their own experience, and the ones
    this run has nobody of (another starter, the fossil it didn't take). The partner
    is one of the six that the last section had along, at the level its experience has
    reached, with the moves it was shown with. It is made at the start of the section, so
    its experience is in the ledger before the first fight."""
    import evo_grind as EG
    six = {C.line_root(t): t for t in targets}
    was = next((result[s] for s in sorted(result, reverse=True) if result[s].get("team")), None)
    party = []
    for m in was["team"] if was else ():
        t = six.get(C.line_root(m["species"]))
        lv = t and ledger.level(t)
        form = t and core_form(t, stage, lv, avail)
        if form: party.append((E.SPECIES[form]["name"], form, lv,
                               tuple(S._MOVE_CONST[x["name"]] for x in m["moves"])))
    rows = []
    for r in S.run_dex_rows(result, avail, set(six))[0].get(stage, []):
        to = _species_by_name(r["to"])
        lv = EG.row_level(r, to, avail)
        if (lv and C.line_root(to) not in six and C.starter_of(to) in (None, starter)
                and C.allowed(to) and not S.grows_free(to, stage, result, six)):
            rows.append((C.line_root(to), lv, to, r["to"], EG.caught_later(r)))
    out = []
    for root, lv, to, name, later in sorted(rows, key=lambda x: x[:4]):
        own = EG._fielded(result, stage, set(EG._line_below(to)))
        plan = raiser.plan(stage, to, name, lv, own, tuple(party), later=later)
        roster.raised[root] = max(lv, roster.raised.get(root, 0))
        if not plan: continue        # nobody in hand can make it: the page plans it after the training
        out.append(plan)
        for who, xp in EG.partner_xp(plan, avail).items():
            ledger.earn(six[C.line_root(_species_by_name(who))], xp)
    return out

# ------------------------------------------------------------------ the run
LEADERS_RAISED = 2   # how many of the strongest are tried for a raise of their own
PASSENGER_RAISE = 4  # levels a six that wins is raised further for its last line to land a KO
RAISE_STEP = 3   # between the laggard and the leader, raises are tried this coarsely

def over_obey_cap(form, level, stage, avail):
    """True for an in-game-trade Pokemon above the obedience cap its stage's
    badges set (engine.obedience_cap, from IsMonDisobedient)."""
    rec = avail.get(form) or {}
    if not str(rec.get("source", "")).startswith("In-game trade"): return False
    cap = E.obedience_cap(O.badges_for(stage)["count"])
    return cap is not None and level > cap

def raise_floors(own, base):
    """Floors to grind the core up to, cheapest first: through the gap between
    the laggard and the leader in RAISE_STEP strides (a revived fossil can sit 40
    levels behind), then level by level above the leader up to RAISE_MAX."""
    lo = min(own.values()) if own else base
    floors = list(range(lo + 1, base, RAISE_STEP)) + list(range(base, base + RAISE_MAX + 1))
    return [f for f in floors if f > lo]

def uncovered(res):
    """The field moves a solved section needs and nobody in it can make (assign_hms)."""
    return [h["move"] for h in res.get("hms", []) if h["how"] == "uncovered"]

def picked_sixes(starter, trading):
    """The hand-picked sixes for this run (PICKED_SIXES)."""
    return PICKED_SIXES.get((E.VERSION, trading, starter), [])

def league_replays(team, need):
    """Replay the League solve just made (sections.LAST_SOLVE) with real rolls.
    -> (share won, seed of a typical win or None). Stops early, with no seed, once
    `need` is out of reach. The typical win is the one whose faints are nearest
    the mean among those where every line lands a KO: the guide shows it where
    the median-outcome run isn't itself a win. The games are remembered
    (sections.replays), so another `need`, or another solve that brings the same party,
    only plays what nobody has asked for yet."""
    played = S.replays(S.LAST_SOLVE)
    allowed = LEAGUE_TRIALS - math.ceil(need * LEAGUE_TRIALS - 1e-9)
    won, lost = [], 0
    for seed in range(LEAGUE_TRIALS):
        r = played(seed)
        if not r["won"]:
            lost += 1
            if lost > allowed: return len(won) / (seed + 1), None
        else:
            won.append((r["faints"], seed, not idle_lines(team, r["hitters"])))
    mean = sum(f for f, _s, _b in won) / len(won)
    busy = [(abs(f - mean), seed) for f, seed, all_fight in won if all_fight]
    return len(won) / LEAGUE_TRIALS, (min(busy)[1] if busy else None)

def league_holds(need):
    """Does the League solve just made win `need` of its replays? league_replays' yes or
    no alone: it stops as soon as the games left can't change the answer."""
    played = S.replays(S.LAST_SOLVE)
    enough = math.ceil(need * LEAGUE_TRIALS - 1e-9)
    won = lost = 0
    while won < enough and lost <= LEAGUE_TRIALS - enough:
        if played(won + lost)["won"]: won += 1
        else: lost += 1
    return won >= enough

def solve_core_run(starter, targets, avail, tm_value=None):
    """Every stage with the core seated. Returns {stage: section result} like
    sections._solve_run, each result tagged with the option that cleared it.
    `tm_value`, when given, collects each single-use TM's gain for the six (the
    measuring run, every TM open)."""
    result = {}
    stages = sorted(st["id"] for st in P.STAGES if st["id"] <= P.ROUTE_MAX_STAGE)
    carry, moon, bag = None, set(), FB.Bag()
    roster, ledger = TC.Roster(), CoreLedger(targets)
    helpers = []     # line roots brought in to carry an HM, earliest first
    roots = {C.line_root(t) for t in targets}
    import evo_grind as EG
    raiser = EG.Raiser({"stages": S._route_stages()}, avail)
    # The same six without the experience of the evolution grinds, which the player may
    # leave out: the same fights, grinds and wild battles, on their own ledger. A section
    # the six clear only with that experience is marked (`approach.needsGrinds`), and the
    # page says so; from there on the player is taken to have made the difference up.
    lean = ledger

    for stage in stages:
        encs = S._SECTIONS_GRAPH.get(stage, [])
        if lean is ledger: lean = ledger.copy()
        grinds = dex_grinds(stage, starter, result, ledger, roster, raiser, targets, avail)
        # the levels the ledger had BEFORE this section's fights: a line that joins here
        # has none (it joins at its obtain level)
        prior = {t: ledger.level(t) for t in targets if ledger.level(t) is not None}
        for t in targets:
            if t in prior: continue
            # the form you catch it in: level evolutions not yet taken
            f = core_form(t, stage, 1, avail) or core_form(t, stage, 100, avail)
            if f:
                ledger.join(t, TC.obtained_level(f, avail))
                lean.join(t, TC.obtained_level(f, avail))
        # Each held line fights at the level its OWN experience reached. One
        # shared level forced a grind on someone every section: the leader's level
        # billed the other five a catch-up (the six levelled as fast as one mon
        # earning all the XP -- League at L54-69), and any shared level ground a
        # newcomer (Snorlax met at L30, an Omastar revived at L5) up to the team
        # before it could fight. A player leads with the newcomer and lets the
        # pooled XP catch it up; trainer XP split six ways is ~L45 at the League.
        def levels_in(led):
            return {t: led.level(t) for t in targets
                    if led.level(t) is not None and core_form(t, stage, led.level(t), avail)}
        own = levels_in(ledger)
        base = max(own.values()) if own else P.STAGE_BY_ID[0]["level"]
        snap_hm = {k: set(v) for k, v in S.HM_HELD.items()}

        def levels_at(floor, who=None, own=own):
            """Every held line at its own level, the ones below `floor` ground up
            to it (a raise lifts the laggards first -- the cheapest levels). `who`
            keeps the raise to those lines. `floor`: one level, or {line: level}."""
            if isinstance(floor, dict): return {t: max(lv, floor.get(t, 0)) for t, lv in own.items()}
            return {t: max(lv, floor) if who is None or t in who else lv for t, lv in own.items()}

        def attempt(floor, specialists, replay_seed=None, idle_share=S.LEAGUE_THROW_SHARE,
                    at=None, who=None, start=ledger, teaching=True):
            """One solve of the section. `at` (a battle id) makes the raise to
            `floor` just before that fight, the levels up to it the ledger's own;
            without it the raise is made before the section starts. `who`: the lines
            the raise is for, None for all. `start`: the ledger to go in with."""
            S.HM_HELD.clear(); S.HM_HELD.update({k: set(v) for k, v in snap_hm.items()})
            lv_of = levels_at(0 if at else floor, who, levels_in(start))
            forms = {t: core_form(t, stage, lv, avail) for t, lv in lv_of.items()}
            forms = {t: f for t, f in forms.items() if f}
            # an in-game-trade member over the badge obedience cap sits this
            # section out (IsMonDisobedient: it would waste half its turns)
            forms = {t: f for t, f in forms.items()
                     if not over_obey_cap(f, lv_of[t], stage, avail)}
            level = max(lv_of.values()) if lv_of else base
            r = roster.copy()
            for t, lv in prior.items():
                r.last[C.line_root(t)] = lv
            for t in targets:
                if t not in prior: r.last.pop(C.line_root(t), None)
            r.kept -= roots
            fly_ok = any(S.field_can_learn(f, "MOVE_FLY") for f in forms.values())
            # The levels rise fight by fight on the route. Not at the League: its
            # level is set by real-roll replays of one party (league_replays), and
            # a level entered at is the level the player can check at the door.
            led = start.copy()
            for t, lv in lv_of.items(): led.raise_to(t, lv)
            levelling = (FightLevels(led, {f: t for t, f in forms.items()}, avail,
                                     stage, (at, floor, who) if at else None, teaching, bag)
                         if stage != TAC.LEAGUE_STAGE else None)
            res = S.solve_section(
                stage, encs, starter, avail, tm_value,
                carry=carry if stage in S.cold_stage_starts() else None,
                moon_used=moon, level_override=level, train_roster=r,
                core=list(forms.values()), specialists=specialists,
                hm_helpers=tuple(helpers),
                skip_hms=frozenset() if fly_ok else frozenset({"MOVE_FLY"}),
                member_levels={f: lv_of[t] for t, f in forms.items()},
                replay_seed=replay_seed, idle_share=idle_share, levelling=levelling,
                pp_items=bag.pp_items() if stage == TAC.LEAGUE_STAGE else ())
            # a grind at its real time, as the experience that saves one is priced (catch_up)
            cost = res["turns"] + sum(b["sec"] for b in res.get("training", [])) / _exp().SEC_PER_TURN
            walked = res.get("_walk")
            if walked:
                # what it takes from the bag, whoever falls or fights on too low, and the
                # grinding that the experience of these fights saves later
                cost += walked.use.cost + FB.faint_turns() * (res["faints"] + walked.use.low)
                cost -= catch_up(led, walked, prior)
            held = {k: set(v) for k, v in S.HM_HELD.items()}
            # a field move nobody can make leaves the walk as stuck as a lost battle
            stuck = res["unanswered"] + len(uncovered(res))
            return ((stuck, round(cost, 1)), res, held, lv_of, specialists,
                    res.pop("_walk", None), led, (floor, specialists, at, who, teaching))

        def grown_for(moves):
            """{line: level} raises that each bring a form able to learn one of `moves`, the
            shortest first: no helper has a seat beside six, and a Rhyhorn one level short of
            Rhydon left nobody to Cut the way into Berry Forest."""
            out = []
            for t, lv in own.items():
                for up in range(lv + 1, lv + RAISE_MAX + 1):
                    f = core_form(t, stage, up, avail)
                    if f and any(S.field_can_learn(f, mv) for mv in moves):
                        out.append((TC.grind_seconds(t, lv, up, avail), t, up)); break
            return [{t: up} for _sec, t, up in sorted(out)]

        def spared(t):
            """The attempt `t` again without the grinds of the lines it then never sends
            into a fight: a raise is asked of all six, but one that sits the section out
            has its grind wait for the first fight that needs it. A line left at its own
            level can only take less of the experience and the fights, so whoever is
            raised is asked again until everyone raised fights."""
            floor, specialists, at, _who, teaching = t[7]
            # one raised to learn a field move (grown_for) is wanted whether it fights or not
            if isinstance(floor, dict): return t
            while True:
                res, lv_of, walk = t[1], t[3], t[5]
                line = {f: x for x, lv in lv_of.items() for f in chain(x)}
                late = next((i for i, l in enumerate(res["log"]) if l["id"] == at), 0) if at else 0
                fights = {line.get(e.get("bySpecies") or _species_by_name(e.get("by")))
                          for l in res["log"][late:] for e in l["steps"]}
                up = ({line[b["species"]] for b in walk.bills} if at
                      else {x for x, lv in lv_of.items() if lv > own[x]})
                if up <= fights: return t
                t = attempt(floor, specialists, at=at, who=up & fights, teaching=teaching)

        def league_tries():
            """The League's attempts, ending at the level the replays accept
            (LEAGUE_RATE); each counts as cleared only by its replays."""
            out = []
            def tried(floor):
                S.LAST_SOLVE.clear()
                return attempt(floor, False, idle_share=None)
            def holds(floor):
                tried(floor)
                return bool(S.LAST_SOLVE) and league_holds(LEAGUE_HOLD)
            def wins(floor):
                """(the attempt at `floor`, its win rate and typical win, is it good enough)"""
                t = tried(floor)
                rate, seed = league_replays(targets, LEAGUE_RATE) if S.LAST_SOLVE else (0.0, None)
                above = ((lambda d: {x: lv + d for x, lv in floor.items()}) if isinstance(floor, dict)
                         else (lambda d: max(floor, base) + d))
                return t, rate, seed, (rate >= LEAGUE_RATE and seed is not None
                                       and all(holds(above(d)) for d in LEAGUE_ABOVE))
            def ground(at):
                """Seconds of grinding to go in at these levels, the Rare Candies used."""
                rows = [{"species": t, "from": own[t], "to": lv, "turns": 0, "sec":
                         TC.grind_seconds(t, own[t], lv, avail)} for t, lv in at.items() if lv > own[t]]
                return sum(r["sec"] for r in CANDY.spend(rows, CANDY.held(S._route_stages()), avail))
            def trimmed(floor):
                """The levels that still win with less grinding than all at `floor`: one
                line at a time, the longest grind first, down to the level it comes with
                or else half-way there. One level for all six grinds up the ones whose
                fights are won lower."""
                at = {t: max(lv, floor) for t, lv in own.items()}
                for t in sorted(own, key=lambda t: (-TC.grind_seconds(t, own[t], at[t], avail), t)):
                    low, top = own[t], at[t]
                    while low < top:
                        if wins({**at, t: low})[3]: at[t] = low; break
                        low = low + (top - low + 1) // 2 if top - low > 2 else top
                return at
            first = None      # the lowest level that wins, but never with all six landing a KO
            for floor in [0] + raise_floors(own, base):
                if first is not None and floor > first + PASSENGER_RAISE:
                    # One of them is a passenger here. Twenty levels on it lands its KO too, at
                    # eight hours of grinding; the six is left as it wins, marked, and not
                    # offered (sections._core_drop), so the next in line is.
                    t, rate, _seed, _good = wins(first)
                    t[1].update(clearRate=round(rate, 3), passenger=True)
                    out.append(((0, t[0][1]),) + t[1:])
                    break
                t, rate, seed, good = wins(floor)
                if first is None and rate >= LEAGUE_RATE and seed is None: first = floor
                if good and floor and tm_value is None:
                    # The lowest shared level is not always the cheapest place to trim
                    # from: a little higher, fewer of the six need to be at it.
                    options = [trimmed(floor)] + [trimmed(up) for up in (floor + d for d in LEAGUE_TRIMS)
                                                  if wins(up)[3]]
                    floor = min(options, key=lambda at: (ground(at), sorted(at.items())))
                    t, rate, seed, good = wins(floor)
                if good:
                    show = t[0][0] or league_idle(targets, t[1]["log"]) or S.league_drawn(t[1]["log"])
                    expected = t[1]["foeItemUses"]
                    # a shop TM few of the replays throw isn't bought, if they still win
                    # without it
                    for share in (S.LEAGUE_THROW_SHARE, 0):
                        t = attempt(floor, False, replay_seed=seed if show else None, idle_share=share)
                        left, _seed = league_replays(targets, LEAGUE_RATE)
                        if left >= LEAGUE_RATE: break
                    rate = left
                    # a replay is one game, in which the Elite Four may never drop low
                    # enough to heal: keep what the model expects them to spend too
                    if show: t[1]["expectedFoeItemUses"] = expected
                t[1]["clearRate"] = round(rate, 3)
                out.append(((0 if good else max(1, t[0][0]), t[0][1]),) + t[1:])
                if good: break
            return out

        # the measuring run (tm_value) only prices TMs: the typical outcome will do
        by_replay = stage == TAC.LEAGUE_STAGE and tm_value is None
        kept = []       # raises that clear the section only with a line that never fights raised too
        def lean_raise(t):
            """A clearing raise without its idle grinds, or, where the section is then lost,
            that; the clearing one is kept for when nothing else clears."""
            if t[0][0] or tm_value is not None: return t
            s = spared(t)
            if s[0][0]: kept.append(t)
            return s
        tries = league_tries() if by_replay else [attempt(0, False)]
        for raised in grown_for(uncovered(tries[0][1])) if not by_replay else []:
            tries.append(attempt(raised, False))
            if not tries[-1][0][0]: break
        if not by_replay and tm_value is None and tries[0][5] and not tries[0][0][0]:
            tries.append(attempt(0, False, teaching=False))
        if all(t[0][0] for t in tries) and not by_replay:
            tries.append(attempt(0, True))
            # The hits the switches bring can be what loses it: the strong ones alone.
            tries.append(attempt(0, False, teaching=False))
            # A few levels on one that is already strong cost less than bringing the ones
            # far behind up to it.
            if tries[-1][0][0]:
                for t in sorted(own, key=lambda t: (-own[t], targets.index(t)))[:LEADERS_RAISED]:
                    for floor in range(own[t] + 1, own[t] + RAISE_MAX + 1):
                        one = lean_raise(attempt(floor, False, who={t}))
                        if one[0][1] >= min((x[0][1] for x in tries if not x[0][0]), default=math.inf): break
                        tries.append(one)
                        if not one[0][0]: break
            # Grind at the fight the six first lose, from the levels they reach it
            # at: the fights before it were won without, and the XP they paid has
            # already covered part of the gap.
            stuck = tries[0][5].failed_at if tries[0][5] else None
            there = next((l.get("levels") for l in tries[0][1]["log"] if l["id"] == stuck), None)
            if there and stuck != next(l["id"] for l in tries[0][1]["log"] if "levels" in l):
                for floor in raise_floors(there, max(there.values())):
                    t = lean_raise(attempt(floor, False, at=stuck))
                    tries.append(t)
                    if not t[0][0]: break
            # ...or before the section, which also fields the form and the moves
            # the higher level brings (the raise on the way keeps the section's)
            for floor in raise_floors(own, base):
                t = lean_raise(attempt(floor, False))
                tries.append(t)
                if not t[0][0]: break
        best = min(tries, key=lambda x: x[0])
        if best[0][0] and kept: best = min(kept, key=lambda x: x[0])
        if best[0][0] and not by_replay and tm_value is None: best = spared(best)
        key, res, held, lv_of, spec, walk, led, how = best
        level = max(lv_of.values()) if lv_of else base
        # ...and how the same section goes for a player who made none of the grinds
        without = needs = None
        if tm_value is None and lean.exp != ledger.exp:
            below = {t: lv for t, lv in levels_in(lean).items() if lv < own[t]}
            if by_replay:
                needs = bool(below)       # its level is the replays' own: be at it
            else:
                floor, specialists, at, who, teaching = how
                without = attempt(floor, specialists, at=at, who=who, start=lean, teaching=teaching)
                needs = without[0][0] > key[0]
                # nobody starts a level lower, but one levels up too late on the way
                if needs and not below:
                    below = {t: lv for t, lv in levels_in(lean).items() if lean.exp[t] < ledger.exp[t]}
                needs = needs and bool(below)
        S.HM_HELD.clear(); S.HM_HELD.update(held)
        res["approach"] = {"level": level, "ledgerLevel": base,
                           # traded lines benched here for disobedience (verify.py)
                           "obeyBench": sorted(C.line_root(t) for t, lv in lv_of.items()
                                               if core_form(t, stage, lv, avail)
                                               and over_obey_cap(core_form(t, stage, lv, avail),
                                                                 lv, stage, avail)),
                           # line root -> the level it was fielded at here
                           "levels": {C.line_root(t): lv for t, lv in lv_of.items()},
                           "specialists": [m["species"] for m in res["team"]
                                           if C.line_root(m["species"]) not in roots],
                           "options": len(tries),
                           # line root -> the level it goes in at without the evolution
                           # grinds' experience, where the section can't be cleared so
                           **({"needsGrinds": {C.line_root(t): lv for t, lv in below.items()}}
                              if needs else {}),
                           # the core alone at its ledger level: what had to be fixed
                           "coreAlone": tries[0][0][0],
                           # line root -> experience as the section starts, raise
                           # included, and the XP no level has absorbed yet: what
                           # verify.py replays the fights' levels from
                           "exp": {C.line_root(t): x for t, x in led.exp.items()},
                           "pool": led.pool,
                           # line root -> the ledger's level going in (verify.py
                           # re-derives the core's training bill from it)
                           "ledger": {C.line_root(t): lv for t, lv in prior.items()}}
        if grinds: res["evoGrinds"] = grinds
        if stage == TAC.LEAGUE_STAGE and res.get("training"):
            res["training"] = CANDY.spend(res["training"], CANDY.held(S._route_stages()), avail)
        result[stage] = res
        S.remember_party(res)
        for h in res.get("hms", []):
            sp = h.get("species")
            if sp and h.get("how") in ("carrier", "swap") and C.line_root(sp) not in roots \
                    and C.line_root(sp) not in helpers:
                helpers.append(C.line_root(sp))
        carry = res.get("carryOut") or carry
        team = [m["species"] for m in res["team"]]
        moon.update(sp for sp in team if sp in S.MOON_EVOS)
        S.field_party(roster, res)
        core_sp = {m["species"] for m in res["team"] if C.line_root(m["species"]) in roots}
        if walk:
            res["bagUse"] = {"low": walk.use.low, "turns": round(walk.use.cost, 1)}
            bag = walk.use.bag
            ledger = walk.ledger      # fight by fight: raises and XP are already in
        else:
            ledger = led
            ledger.credit(earned_xp(res, core_sp, avail))
        if without is None or needs: lean = ledger
        else: lean = without[5].ledger if without[5] else without[6]
        # The wild battles of the walk: where in the section each comes isn't known, so
        # they count from the next one on
        for w in res.get("wildPlan", []):
            for name, xp in wild_xp(w, avail).items():
                t = next((t for t in targets if C.line_root(t) == C.line_root(_species_by_name(name))), None)
                if t not in ledger.exp: continue
                ledger.earn(t, xp)
                if lean is not ledger: lean.earn(t, xp)
        res["approach"]["levelAfter"] = max(ledger.level(t) for t in targets
                                            if ledger.level(t) is not None)
        for t in targets:
            lv = ledger.level(t)
            if lv is not None: roster.last[C.line_root(t)] = lv
        roster.kept -= roots
    return result
