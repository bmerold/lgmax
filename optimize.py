#!/usr/bin/env python3
"""For every encounter in the graph, rank the Pokemon a player could actually
have at that point by how fast they clear the fight.

Objective (as chosen): fewest expected turns to KO, tie-broken by damage taken.
Ruleset: natural playthrough levels (no grinding), no in-battle items.

Two-phase for speed: a cheap scalar pass ranks every candidate, then the exact
Gen 3 damage distribution and turn DP run only on the finalists.
"""
import collections, json, os, math
from collections import defaultdict
import engine as E
import progression as P
import build_graph as G
import constraints as C
import trainer_items as TI
import training_cost as TC

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
FINALISTS = 22          # how many candidates get the exact treatment
MAX_MON_MOVES = 4       # include/constants/global.h
KEEP = 16               # kept before the page filters by starter and by trading

AVG_ROLL = 0.925        # mean of the 85-100% damage roll

# ------------------------------------------------------------------ move pools
SCARCE_TM = {}     # move const -> {item, copies, ...}; set by the TM planner
TM_OWNER = {}      # move const -> line roots allowed to know it (a move survives evolution)

def set_tm_plan(scarce, owners):
    """Restrict single-use TM moves to their assigned holders."""
    SCARCE_TM.clear(); SCARCE_TM.update(scarce or {})
    TM_OWNER.clear()
    TM_OWNER.update({m: {C.line_root(sp) for sp in v} for m, v in (owners or {}).items()})
    _pool_cache.clear()

# line root -> {one-copy TM move taught this run: is it still in the moveset?}
TAUGHT = {}
# line root -> the form the run last fielded, and the moves it was shown with
FORM = {}
KNOWN = {}
# form -> the level it was first fielded at: from there on it learns as that form
EVOLVED = {}
# form -> the level it was last fielded at: a stone or trade evolution made after that
# starts learning as the next form only above it. A Nidorina fielded at 23 and given
# the Moon Stone is past Nidoqueen's Body Slam (22): evolving teaches nothing for the
# level already held (the learn check runs on a level-up, MonTryLearningNewMove).
FIELDED = {}
# (line root, move) -> how many times the run has taught it since a shop sold it
BOUGHT = collections.Counter()
# line root -> the level-up moves it has passed up: learnt by then, but not in the moveset
FORGOT = {}
# the line roots in the party as the last solved section ended: the next one starts with
# them along until its walk passes a PC (sections.finds_full)
PARTY = set()

def set_party(roots):
    """Record who is along as a section ends. Every pass does, the measuring ones too:
    it is where the player stands, not a choice of the plan."""
    PARTY.clear(); PARTY.update(roots)

def remember_team(team, stage):
    """Record a solved section's party, [(species, level, moves)], for the sections
    after it: the form and moves each line has, the level-up moves it let go, and
    which spent TMs are still with their Pokemon. Teaching one uses up the item
    (ItemUseCB_TMHM, src/party_menu.c), so a move that leaves the moveset is gone, for
    the line's evolved forms too. Only a full moveset pushes one out: with a slot
    free, sections.keep_known has already put it back. The measuring passes have no
    owner plan and leave every TM open, so they record nothing. That includes forms:
    those passes only price TMs and pick the one-time choices, and no guide shows
    their parties."""
    if not TM_OWNER: return
    for species, level, moves in team:
        line, own = C.line_root(species), own_moves(species, level, stage)
        EVOLVED.setdefault(species, level)
        FIELDED[species] = level
        BOUGHT.update((line, mv) for mv in moves
                      if sold(mv, stage) and mv not in own and mv not in KNOWN.get(line, ()))
        rec = {mv: mv in moves for mv in TAUGHT.get(line, {})}
        rec.update({mv: True for mv in moves if mv in SCARCE_TM and mv not in own})
        TAUGHT[line] = rec
        FORM[line], KNOWN[line] = species, tuple(moves)
        FORGOT[line] = frozenset(_levelup_pool(species, level, stage)) - set(moves)
    _pool_cache.clear()

def memory():
    """The record so far, to hand back to set_memory."""
    return (dict(TAUGHT), dict(FORM), dict(FORGOT), dict(KNOWN), dict(EVOLVED), dict(BOUGHT),
            dict(FIELDED), frozenset(PARTY))

def set_memory(taught=(), form=(), forgot=(), known=(), evolved=(), bought=(), fielded=(),
               party=()):
    """Put the record back to an earlier point of the run (none starts a new one)."""
    TAUGHT.clear(); TAUGHT.update(taught)
    FORM.clear(); FORM.update(form)
    FORGOT.clear(); FORGOT.update(forgot)
    KNOWN.clear(); KNOWN.update(known)
    EVOLVED.clear(); EVOLVED.update(evolved)
    BOUGHT.clear(); BOUGHT.update(bought)
    FIELDED.clear(); FIELDED.update(fielded)
    set_party(party)
    _pool_cache.clear()

SHOP_TM = {}       # move -> the section a shop first sells its TM in
# The shop copies this solve may teach, as {(line root, move): [sections]}, or None for
# all of them, and the last section each line uses a move in (budget.settle sets both)
STORE = None
LAST_USE = {}

def set_store(copies, last_use=()):
    global STORE
    STORE = None if copies is None else dict(copies)
    LAST_USE.clear(); LAST_USE.update(last_use)
    _pool_cache.clear()

def sold(move, stage):
    """Whether a shop sells this move's TM by `stage`."""
    return SHOP_TM.get(move, 99) <= stage

def tm_allowed(move, species, stage=None):
    if STORE is not None and stage is not None and sold(move, stage):
        line = C.line_root(species)            # known already, or a copy paid for by now
        return (move in KNOWN.get(line, ())
                or BOUGHT[line, move] < sum(st <= stage for st in STORE.get((line, move), ())))
    rec = SCARCE_TM.get(move)
    if rec is None: return True                # HM, shop-only TM, or a level-up move
    ss = rec.get("shopStage")
    if ss is not None and stage is not None and stage >= ss:
        return True                            # buyable again -- no owner needed
    owners = TM_OWNER.get(move)
    if owners is None: return True             # no plan in force yet
    if TAUGHT.get(C.line_root(species), {}).get(move) is False:
        return False                           # taught, then dropped: the copy is spent
    return C.line_root(species) in owners

def _avail():
    if not _AVAIL_CACHE:
        _AVAIL_CACHE.update(P.full_availability())
    return _AVAIL_CACHE

_TO_HOP = None
def refresh_availability():
    """Re-read availability after the evolution-timing plan changes
    (progression.use_evo_timing): it moves when held-back forms can be had and
    which pre-evolution moves they carry."""
    AVAIL.clear(); AVAIL.update(P.full_availability())
    _AVAIL_CACHE.clear(); _pool_cache.clear()

def _levelup_pool(species, level, stage):
    """Level-up moves this specimen can actually KNOW, the way the game's own
    move-learning works. On CAPTURE it gets GiveBoxMonInitialMoveset -- the
    last four moves in learn order at its catch level -- so a level-1 move
    crowded out by the time you catch it (a wild Dugtrio's Tri Attack) is
    simply gone. From there it learns each new move as it levels, by whatever
    form is active at that level, so an evolved form's level-1-only moves
    (Gyarados's Thrash) never appear either. The Two Island Move Maniac could restore
    one, but he takes a Big Mushroom or two Tiny ones per move
    (data/maps/TwoIsland_House/scripts.inc) and the route finds a single Big one
    (Pokemon Tower 5F), so no plan counts on him: that one is the player's to spend."""
    return levelup_known(species, level, _avail(), EVOLVED, FIELDED)

def levelup_known(species, level, av, evolved=(), fielded=()):
    """_levelup_pool against a given availability (`av`, full_availability's records),
    with `evolved` the run's form -> level first fielded and `fielded` its form -> level
    last fielded. The grind simulator calls it
    once per version, before any run exists."""
    global _TO_HOP
    if _TO_HOP is None:
        _TO_HOP = {}
        for frm, evs in E.EVOS.items():
            for ev in evs:
                _TO_HOP.setdefault(ev["to"], (frm, ev.get("method"), ev.get("param")))
    # walk down to the caught base, recording each form's active-from level
    chain, cur = [], species
    while True:
        r2, hop = av.get(cur), _TO_HOP.get(cur)
        # a form the wild also has is still the run's own one grown up where the route hands
        # over an earlier one first (training_cost.use_route_handover): LeafGreen's super rod
        # brings up a Poliwhirl too, but the party's was a Poliwag at 25, past its Bubble
        grown = str((r2 or {}).get("source", "")).startswith("Evolve") or TC.first_form(cur) != cur
        if not r2 or not grown or not hop:
            chain.append((cur, 0, False)); break
        frm, meth, param = hop
        # in_battle: the pre-evolution reaches `join` and learns that level's
        # moves in battle (MonTryLearningNewMove) BEFORE the evolution runs after
        # it -- true of a LEVEL evolution and of one held for a move
        if meth == "LEVEL" and isinstance(param, int):
            # held back (evo_timing.py) -> it evolves only at the hold level
            join, in_battle = P.evolve_level(frm, cur, param), True
        else:
            join = P.STAGE_BY_ID.get(r2.get("stage"), {}).get("level", level) + 1
            in_battle = False
            if P.evo_delay(frm, cur):      # a held stone/trade waits for its move
                join, in_battle = max(join, P.evo_delay(frm, cur)), True
            # the section's level is only a guess: a party that fielded it lower has
            # an evolved Pokemon from that level on
            join = min(join, dict(evolved).get(cur, join) + 1)
            # ...and one fielded as the earlier form evolved only after that level
            join = max(join, dict(fielded).get(frm, 0) + 1)
        chain.append((cur, join, in_battle))
        cur = frm
    chain.reverse()          # caught base first
    base = chain[0][0]
    # at its own level, not the section's, and no higher than it is fielded at: a
    # Voltorb caught at 16 has yet to learn Spark (21)
    catch_lvl = min(TC.obtained_level(base, av), level)
    # A LEVEL evolution is only tried on gaining a level (GetEvolutionTargetSpecies,
    # EVO_MODE_NORMAL, src/pokemon.c), one form at a time: a Koffing caught at 40, past
    # its 35, is a Koffing until 41 and learns that level's move as one first.
    # A wild catch can come in below that (a range, data/wild_encounters.json), so a
    # run that already fielded the evolved form at some level had evolved by then.
    reached = catch_lvl
    for i, (form, join, in_battle) in enumerate(chain[1:], 1):
        if _TO_HOP[form][1] == "LEVEL":
            join = max(join, reached + 1)
            join = min(join, dict(evolved).get(form, join))
        chain[i] = (form, join, in_battle)
        reached = max(reached, join)
    # the initial moveset on capture -- the game's last-four-at-catch walk
    out = list(E.default_moveset(base, catch_lvl))
    # then every move learned as it levels from capture to `level`, by the
    # form active at each level; the base's crowded-out low moves never return
    for i, (form, join, _b) in enumerate(chain):
        lo = catch_lvl if i == 0 else join - 1     # inclusive of the evo level
        if i + 1 < len(chain):
            nxt_join, nxt_battle = chain[i + 1][1], chain[i + 1][2]
            hi = min(nxt_join if nxt_battle else nxt_join - 1, level)
        else:
            hi = level
        for lv, mv in E.LEVELUP.get(form, []):
            if lo < lv <= hi:
                out.append(mv)
    return out

def levelup_moveset(species, level, av):
    """The moves a line holds the first time it is fielded, oldest first: its initial
    moveset, then each move it learnt on the way to `level` in place of the oldest once
    four are held. One it still knows isn't learnt twice (GiveMoveToBoxMon and
    DeleteFirstMoveAndGiveMoveToBoxMon, src/pokemon.c). In the game the player picks what
    a level-up move replaces; the oldest is what the rows assume. An evolved form's own
    last four would be wrong: a Gyarados at 25 was a Magikarp until 20, so it has Splash
    and Tackle, never Thrash. levelup_known's `evolved` is left out because it can't matter
    here: it says a form was held by the level it was first fielded at, and that is `level`."""
    held = []
    for mv in levelup_known(species, level, av):
        if mv in held: continue
        if len(held) == MAX_MON_MOVES: held.pop(0)
        held.append(mv)
    return held

_pool_cache = {}
def move_pool(species, level, stage):
    """Every damaging move this species could actually know at this point:
    level-up moves learned by `level`, plus TMs/HMs/tutor moves obtainable by `stage`."""
    key = (species, level, stage)
    if key in _pool_cache: return _pool_cache[key]
    moves = learnable(species, level, stage)
    own, taught = own_moves(species, level, stage), machine_moves(species, stage)
    dmg = []
    for mv in moves:
        m = E.MOVES.get(mv)
        if not m: continue
        if m["effect"] in E.UNUSABLE_EFFECTS: continue
        if mv not in own and not (mv in taught and tm_allowed(mv, species, stage)): continue
        if m["power"] > 0 or m["effect"] in ("DRAGON_RAGE", "SONICBOOM",
                                             "LEVEL_DAMAGE", "PSYWAVE", "SUPER_FANG"):
            dmg.append(mv)
    _pool_cache[key] = dmg
    return dmg

def setup_pool(species, level, stage, is_setup):
    """The stat-boosting moves (tactics.is_setup) this species could know here."""
    own, taught = own_moves(species, level, stage), machine_moves(species, stage)
    return sorted(mv for mv in learnable(species, level, stage)
                  if mv in E.MOVES and is_setup(mv)
                  and (mv in own or mv in taught and tm_allowed(mv, species, stage)))

def own_moves(species, level, stage):
    """Moves this specimen has without spending a TM: by level-up (as it actually
    levelled) and, from Two Island on, the move tutors. A single-copy TM's owner
    rule must not take these away -- an Alakazam learns Psychic by level whoever
    holds TM29, and a Pikachu held to L26 keeps its own Thunderbolt. One the run has
    already let go (FORGOT) can come back only by a TM."""
    out = set(_levelup_pool(species, level, stage)) - FORGOT.get(C.line_root(species), frozenset())
    if stage >= 28:
        out.update("MOVE_" + t for t in E.TUTOR.get(species, []))
    return out

def machine_moves(species, stage):
    """The moves this species could be taught from the TMs and HMs found by `stage`."""
    moves = []
    tms = G.tm_moves_by_stage(stage)
    for item in E.TMHM.get(species, []):
        const = "ITEM_" + item.split("_")[0] if item.startswith(("TM", "HM")) else None
        mv = G.TMHM_MOVE.get(const)
        if not mv:
            continue
        if item.startswith("HM"):
            # An HM move is usable only once you hold the HM *and* its badge
            # (progression.HM_STAGE) -- which can be a stage LATER than the item's
            # pickup. Fly (HM02) is grabbed partway through stage 20 on Route 16
            # but only reliably in hand from 21, so gating it on the item stage
            # (tm_moves_by_stage) would teach it a stage early. Gate HMs on
            # HM_STAGE; ordinary TMs stay gated on the item.
            if stage >= P.HM_STAGE.get(mv.replace("MOVE_", ""), 99):
                moves.append(mv)
        elif mv in tms:
            moves.append(mv)
    return moves

def learnable(species, level, stage):
    """Every move this species could know at this point, damaging or not:
    level-up moves learned by `level`, plus TMs/HMs/tutor moves obtainable by `stage`."""
    moves = set(_levelup_pool(species, level, stage))
    for mv in machine_moves(species, stage): moves.add(mv)
    if stage >= 28:      # Move tutors live on Two Island (post-Blaine)
        for t in E.TUTOR.get(species, []):
            mv = "MOVE_" + t
            if mv in E.MOVES: moves.add(mv)
    return moves

def unrestricted_pool(species, level, stage):
    saved = dict(TM_OWNER); TM_OWNER.clear(); _pool_cache.clear()
    try:
        return list(move_pool(species, level, stage))
    finally:
        TM_OWNER.update(saved); _pool_cache.clear()

_mon_cache = {}
def player_mon(species, level):
    key = (species, level)
    if key not in _mon_cache:
        _mon_cache[key] = E.make_mon(species, level, ivs_flat=15, nature=0, moves=[])
    return _mon_cache[key]

# ------------------------------------------------------------------ fast scalar pass
def scalar_damage(attacker, defender, move_const, badges):
    """Mean damage of one use of a move — no distribution, no DP."""
    m = E.MOVES[move_const]
    eff = m["effect"]
    if eff in E.UNUSABLE_EFFECTS: return 0.0
    mtype = E.move_type_for(attacker, move_const)
    mult = E.type_mult(mtype, defender["types"])
    if mult == 0: return 0.0
    # A defender ability can negate the move outright (Levitate, Volt/Water
    # Absorb, Flash Fire, Wonder Guard, Soundproof) — same check the full path uses.
    if E.A.negates_damage(defender.get("ability", "NONE"), mtype, m["power"], move_const, mult):
        return 0.0
    # set damage: an immunity stops it, a resistance doesn't (E.SET_DAMAGE_EFFECTS)
    if eff in E.FIXED_DAMAGE_EFFECTS: return float(E.FIXED_DAMAGE_EFFECTS[eff])
    if eff in E.LEVEL_DAMAGE_EFFECTS: return float(attacker["level"])
    if eff == "SUPER_FANG": return defender["stats"]["hp"] / 2.0
    d = E.base_damage(attacker, defender, move_const, False,
                      badges.get("atk", False), badges.get("def", False),
                      badges.get("spatk", False), badges.get("spdef", False))
    if d <= 0: return 0.0
    if mtype in attacker["types"]: d = d * 15 // 10
    d = d * mult
    cc = E.crit_chance(move_const, defender.get("ability", "NONE"))
    d = d * (1 + cc)                       # crits double, so mean scales by 1+p
    hits = E.MULTI_HIT_EFFECTS.get(eff, 1.0)
    tpu = 2.0 if eff in E.CHARGE_EFFECTS or eff in E.RECHARGE_EFFECTS else 1.0
    return d * AVG_ROLL * hits / tpu

def best_scalar(attacker, defender, pool, badges):
    best, bmv = 0.0, None
    for mv in pool:
        m = E.MOVES[mv]
        # accuracy-checked moves are scaled by the attacker's ability (Compound
        # Eyes, Hustle); never-miss moves (accuracy 0/None) always connect.
        if m["accuracy"]:
            physical = E.move_type_for(attacker, mv) in E.PHYSICAL_TYPES
            acc = min(100, round(m["accuracy"] *
                      E.A.accuracy_mult(attacker.get("ability", "NONE"), physical))) / 100.0
        else:
            acc = 1.0
        v = scalar_damage(attacker, defender, mv, badges) * acc
        if v > best: best, bmv = v, mv
    return best, bmv

# ------------------------------------------------------------------ sweep model
_AVAIL_CACHE = {}
def obey_mult(player, badges, avail=None):
    """Traded Pokemon above the badge obedience cap spend real turns ignoring
    you (`IsMonDisobedient`). Nothing you caught yourself is affected. `avail`
    names another version's availability (training.py prices both in one
    process); by default it is this process's version."""
    if avail is None:
        if not _AVAIL_CACHE:
            _AVAIL_CACHE.update(P.full_availability())
        avail = _AVAIL_CACHE
    rec = avail.get(player["species"])
    if not rec or not (rec.get("source") or "").startswith("In-game trade"):
        return 1.0
    odds = E.obedience_odds(player["level"], badges.get("count", 0))
    return 1.0 / odds if odds > 0 else 99.0

def _turn_cost(off, hits):
    """Charge moves cost a wind-up turn per use; Hyper Beam costs a recharge
    turn after every hit except the one that faints the target."""
    e = E.MOVES[off["move"]]["effect"]
    if e in E.RECHARGE_EFFECTS: return max(1.0, 2.0 * hits - 1.0)
    if e in E.CHARGE_EFFECTS:   return 2.0 * hits
    return hits

def sweep(player, opp_mons, pool, badges, stage, terrain=None, items=None):
    """Walk the opposing party in order, tracking expected turns and cumulative
    damage on a single player Pokemon that never switches or heals. `items` is
    the trainer's bag (src/data/trainers.h .items); trainer_items charges each
    foe the Full Restores / potions the AI would spend on it."""
    slots = TI.new_slots(items or [])
    hp = player["stats"]["hp"]
    remaining = float(hp)
    total_turns = 0.0
    per_opp = []
    _ob = obey_mult(player, badges)
    for oi, opp0 in enumerate(opp_mons):
        # entry abilities (Intimidate) set each side's opening stat stages
        pl, opp = E.with_entry_boosts(player, opp0)
        off = E.best_move(pl, opp, badges={"atk": badges.get("atk", False),
                                           "spatk": badges.get("spatk", False)},
                          moves=pool)
        if off is None:
            return None                       # cannot damage this Pokemon at all
        t = _turn_cost(off, E.expected_turns_to_ko(off["dist"], off["accuracy"],
                                                   opp["stats"]["hp"]))
        if not math.isfinite(t) or t >= 40:
            return None
        t *= _ob
        thr = E.best_move(opp, pl, badges={"def": badges.get("def", False),
                                           "spdef": badges.get("spdef", False)},
                          moves=opp["moves"])
        faster = E.effective_speed(pl) > E.effective_speed(opp)
        # fold secondary-effect tempo both ways (flinch, freeze, paralysis,
        # burn, poison, confusion), exactly as the section simulator does
        act, burnf, chip = E.status_tempo(off["move"], faster, t, terrain,
            def_ability=opp.get("ability", "NONE"), atk_ability=pl.get("ability", "NONE"))
        chip_in = 0.0
        if thr:
            a2, b2, c2 = E.status_tempo(thr["move"], not faster, t, terrain,
                def_ability=pl.get("ability", "NONE"), atk_ability=opp.get("ability", "NONE"))
            t = t / max(a2, 0.25)
            if b2 > 0 and E.MOVES[off["move"]]["category"] == "PHYSICAL":
                t /= max(1e-6, 1.0 - 0.5 * b2)
            chip_in = c2
        t = t / (1.0 + chip * t)
        # a heal hands back `xt` turns of work; the foe spends each heal turn
        # healing, not attacking, so it gains only `xa` swings
        xt, xa, uses = TI.drag(slots, t, opp["stats"]["hp"], len(opp_mons) - oi)
        TI.spend(slots, uses)
        heals = xt - xa
        # the opponent attacks on each turn it is alive; if the player is faster
        # it gets one fewer swing on the turn the opponent faints
        swings = max(0.0, t - (1.0 if faster else 0.0) + xa)
        t += xt
        taken = 0.0
        if thr:
            scale = act * ((1.0 - 0.5 * burnf)
                           if E.MOVES[thr["move"]]["category"] == "PHYSICAL" else 1.0)
            taken = (thr["avg"] * thr["accuracy"] / 100.0 * swings * scale
                     + chip_in * t * hp)
            worst = thr["max"] * swings
        else:
            worst = 0.0
        remaining -= taken
        total_turns += t
        per_opp.append({
            "opp": opp["name"], "oppLevel": opp["level"], "oppHP": opp["stats"]["hp"],
            "move": off["name"], "moveConst": off["move"], "moveType": off["type"],
            "power": off["power"], "acc": off["accuracy"],
            "eff": off["effectiveness"],
            "dmgMin": off["min"], "dmgMax": off["max"],
            "critMin": off["critMin"], "critMax": off["critMax"],
            "tm": SCARCE_TM.get(off["move"], {}).get("item"),
            "dmgAvg": round(off["avg"], 1),
            "pctPerHit": round(off["avg"] / opp["stats"]["hp"] * 100, 1),
            "turns": round(t, 2),
            "ohko": round(E.ko_probability(off["dist"], off["accuracy"], opp["stats"]["hp"], 1), 3),
            "faster": faster,
            "playerSpe": player["stats"]["speed"], "oppSpe": opp["stats"]["speed"],
            "threat": (thr["name"] if thr else None),
            "threatType": (thr["type"] if thr else None),
            "threatAvg": (round(thr["avg"], 1) if thr else 0),
            "threatMin": (thr["min"] if thr else 0),
            "threatMax": (thr["max"] if thr else 0),
            "threatCritMax": (thr["critMax"] if thr else 0),
            "threatPct": (round(thr["avg"] / hp * 100, 1) if thr else 0.0),
            "takenHere": round(taken, 1),
            "foeHeals": round(heals, 2),
        })
    taken_total = hp - remaining
    # how far down the opposing party it gets before its own HP runs out
    kos, run = 0, float(hp)
    for d in per_opp:
        run -= d["takenHere"]
        if run <= 0: break
        kos += 1
    return {
        "turns": total_turns,
        "hp": hp,
        "damageTaken": max(0.0, taken_total),
        "damageTakenPct": max(0.0, taken_total) / hp * 100,
        "survives": remaining > 0,
        "kos": kos,
        "hpLeftPct": max(0.0, remaining) / hp * 100,
        "perOpponent": per_opp,
    }


def counter_survives(d):
    """Whether a per-opponent counter actually WINS the 1v1 -- it KOs this foe
    before the foe KOs it -- rather than just out-damaging it on paper. `turns` is
    the player's expected hits to the KO; the foe's best move takes `threatPct`% of
    the player's HP per hit, so it KOs in ceil(100/threatPct) of its own hits. The
    faster side lands its finishing hit first on an equal count, the slower side
    needs to finish strictly sooner. Without this gate the table ranks purely on
    offense, so a mon that is one-shot before it can move (Rhydon into Lorelei's
    Surf, 300%+ of its HP, slower) still surfaces as a "best counter" -- the exact
    Elite-Four failure this fixes. A self-KO move never counts as surviving (the
    EXPLOSION filter already keeps those out of the pool; this is belt-and-braces)."""
    if E.MOVES.get(d.get("moveConst"), {}).get("effect") == "EXPLOSION":
        return False
    tp = d.get("threatPct", 0.0) or 0.0
    if tp <= 0:
        return True                       # the foe cannot damage this mon at all
    opp_hits = math.ceil(100.0 / tp)      # foe's own hits needed to KO the player
    # turns the foe spends using a Full Restore are turns it is not attacking
    need = math.ceil(max(d.get("turns", 0.0) - d.get("foeHeals", 0.0), 1e-9))
    return need <= opp_hits if d.get("faster") else need < opp_hits

# ------------------------------------------------------------------ candidate pool
def badges_for(stage):
    n = 0
    for b, st in P.BADGE_STAGE.items():
        if stage >= st: n = max(n, b)
    return {"count": n,
            "atk": n >= 1,          # Boulder Badge: +10% Attack
            "def": n >= 5,          # Soul Badge:    +10% Defense
            "spatk": n >= 7,        # Volcano Badge: +10% Sp. Atk
            "spdef": n >= 7}        # Volcano Badge: +10% Sp. Def

C.load_commitments(os.path.join(OUT, "commitments.json"))
try:
    import tms as _TM
    _supply = json.load(open(os.path.join(OUT, "tmSupply.json")))
    SCARCE_TM.update(_TM.scarce_moves(_supply))
except Exception:
    pass
AVAIL = P.full_availability()
UNCATCHABLE = {"SPECIES_MAROWAK"}   # the Pokemon Tower ghost is not obtainable there
# The legendary birds are one-off catches sunk deep in a dungeon the route only
# reaches partway through their stage (Zapdos past the Power Plant's sea-route
# gauntlet, Articuno at the bottom of Seafoam, Moltres atop Mt. Ember). The team is
# one fixed six per stage, so a bird can't help in the stage you catch it -- it isn't
# in the bag when that stage's fights begin. Treat it as a candidate only from the
# NEXT stage, so the guide never fields a bird you haven't caught yet. (Mewtwo is
# post-game with no battles after it, so it needs no deferral.)
LATE_LEGENDS = {"SPECIES_ARTICUNO", "SPECIES_ZAPDOS", "SPECIES_MOLTRES"}

ALLOW_TRADE = False
# line root -> the stage whose walk first hands the line over (sections.handed_stops). The
# route catches where the hunt is cheapest, which can be stages after the line could
# first be had: Grimer is on Celadon's super-rod table from 19, caught at 23.
HANDED_STAGE = {}
def set_allow_trade(on):
    """Whether the run is willing to trade. Off, the four trade evolutions
    (Alakazam, Machamp, Golem, Gengar) simply do not exist for it."""
    global ALLOW_TRADE
    ALLOW_TRADE = bool(on)
    _pool_cache.clear(); _mon_cache.clear()

def reset_caches():
    """Drop the move-pool and player-mon memoization. The move pool depends on
    the current TM plan, so an independent starter solve must not reuse another's."""
    _pool_cache.clear(); _mon_cache.clear()

def candidates(stage, allow_trade=None):
    if allow_trade is None: allow_trade = ALLOW_TRADE
    out = []
    for sp, rec in AVAIL.items():
        gate = rec["stage"] + 1 if sp in LATE_LEGENDS else rec["stage"]
        gate = max(gate, HANDED_STAGE.get(C.line_root(sp), 0))
        if gate > stage: continue
        if sp not in E.SPECIES: continue
        if not allow_trade and rec.get("requiresTrade"): continue
        if not C.allowed(sp): continue        # contradicts a one-time choice
        # the run's own one has evolved: this form could only be a second catch
        if C.evolves_into(sp, FORM.get(C.line_root(sp))): continue
        if sp in UNCATCHABLE and rec["kind"] == "static": continue
        out.append(sp)
    return out

# ------------------------------------------------------------------ double battles
# FRLG marks a trainer battle double with `.doubleBattle = TRUE` on struct Trainer
# (include/battle.h). Every such entry is a paired-NPC class -- Twins, Young Couple,
# Cool Couple, Crush Kin, Sis and Bro -- whose two on-map sprites both run
# `trainerbattle_double` against one 2-mon party (data/scripts/trainers.inc, plus
# VictoryRoad_3F for Ray & Tyra). So a double always fields TWO of your Pokemon
# against exactly TWO foes at once; the 1v1 sweep recommends a single sweeper,
# which under-serves it. This scores and names the PAIR to lead with.
DOUBLE_ROUND_CAP = 40          # a pair that can't clear two foes in 40 rounds is unusable

def _double_dir(attacker, defender, pool, badges, obey=1.0):
    """One direction of a 2v2 exchange: the expected damage `attacker` lands on
    `defender` in a round it acts (accuracy folded in as in sweep, obedience
    charged as a damage divisor -- a traded mon over its badge cap wastes rounds).
    `badges` carries only the half that applies in this direction: atk/spatk when
    the attacker is yours, def/spdef (the DEFENDER's own) when the foe swings, so
    best_move never boosts the wrong side (same split sweep uses). Returns
    (dmgPerRound, moveProfile), or None if it cannot damage `defender`."""
    off = E.best_move(attacker, defender, badges=badges, moves=pool)
    if off is None:
        return None
    # spread a charge/recharge move (Solar Beam, Hyper Beam) across the rounds it
    # actually occupies, so its per-round output is honest in a sustained 2v2
    per_round = off["avg"] * off["accuracy"] / 100.0 / max(off.get("turnsPerUse", 1.0), 1.0)
    return per_round / max(obey, 1e-6), off

def _simulate_double(mine, foes, badges):
    """Round-based expected-value model of a 2-vs-2 opening. All four mons act
    once per round in effective-speed order (Gen 3 doubles resolve every mon each
    turn); each of your two focuses a foe and retargets the survivor when its own
    target drops, and each foe fires at whichever of your two it hurts the largest
    share of. Damage is expected per round, so a foe with H HP taking d/round falls
    after about H/d rounds. Returns rounds to clear both foes, the share of your
    pair's HP spent, how many of your two faint, and each mon's opener -- or None
    if the pair cannot clear both foes inside the cap. Deliberately coarser than
    the 1v1 DP: expected per-round damage rather than the exact turn distribution,
    no crit/secondary-status tempo cross-terms, and no spread-move split."""
    off_b = {"atk": badges.get("atk", False), "spatk": badges.get("spatk", False)}
    def_b = {"def": badges.get("def", False), "spdef": badges.get("spdef", False)}
    you_dmg = [[None, None], [None, None]]      # you_dmg[i][j]: your mon i -> foe j
    you_move = [[None, None], [None, None]]
    foe_dmg = [[0.0, 0.0], [0.0, 0.0]]          # foe_dmg[j][i]: foe j -> your mon i
    for i, m in enumerate(mine):
        for j, f in enumerate(foes):
            pl, opp = E.with_entry_boosts(m["mon"], f)
            d = _double_dir(pl, opp, m["pool"], off_b, m["obey"])
            if d: you_dmg[i][j], you_move[i][j] = d
        for j, f in enumerate(foes):
            pl, opp = E.with_entry_boosts(m["mon"], f)   # foe j swings at your mon i
            d = _double_dir(opp, pl, opp["moves"], def_b)
            foe_dmg[j][i] = d[0] if d else 0.0
    # a mon that scratches NEITHER foe is dead weight; a foe NEITHER of you can
    # touch can never be cleared -- either way this pairing is not a real answer
    if any(you_dmg[i][0] is None and you_dmg[i][1] is None for i in (0, 1)):
        return None
    if any(you_dmg[0][j] is None and you_dmg[1][j] is None for j in (0, 1)):
        return None
    ymax = [m["mon"]["stats"]["hp"] * 1.0 for m in mine]
    yspe = [E.effective_speed(m["mon"]) for m in mine]
    fspe = [E.effective_speed(f) for f in foes]
    best = None
    for assign in ((0, 1), (1, 0)):             # which mon primaries which foe
        ytgt = list(assign)
        # fix an opener aimed at a foe it can't touch when the other is hittable
        for i in (0, 1):
            if you_dmg[i][ytgt[i]] is None and you_dmg[i][1 - ytgt[i]] is not None:
                ytgt[i] = 1 - ytgt[i]
        yhp = list(ymax)
        fhp = [f["stats"]["hp"] * 1.0 for f in foes]
        rounds, cleared = 0, False
        while rounds < DOUBLE_ROUND_CAP:
            actors = ([("y", i, yspe[i]) for i in (0, 1) if yhp[i] > 0]
                      + [("f", j, fspe[j]) for j in (0, 1) if fhp[j] > 0])
            # resolve fastest first; assume you LOSE speed ties (foe acts first),
            # so the HP estimate is never rosier than the real fight
            actors.sort(key=lambda a: (-a[2], 0 if a[0] == "f" else 1))
            for side, k, _ in actors:
                if side == "y":
                    if yhp[k] <= 0: continue
                    t = ytgt[k]
                    if fhp[t] <= 0 or you_dmg[k][t] is None:
                        t = 1 - t
                        if fhp[t] <= 0 or you_dmg[k][t] is None: continue
                    fhp[t] -= you_dmg[k][t]
                else:
                    if fhp[k] <= 0: continue
                    alive = [i for i in (0, 1) if yhp[i] > 0]
                    if not alive: continue
                    t = max(alive, key=lambda i: foe_dmg[k][i] / ymax[i])
                    yhp[t] -= foe_dmg[k][t]
            rounds += 1
            if fhp[0] <= 0 and fhp[1] <= 0: cleared = True; break
            if yhp[0] <= 0 and yhp[1] <= 0: break
        if not cleared: continue
        faints = sum(1 for h in yhp if h <= 0)
        hp_pct = sum(max(0.0, ymax[i] - yhp[i]) for i in (0, 1)) / max(1e-6, sum(ymax)) * 100.0
        key = (faints, rounds, hp_pct)
        if best is None or key < best[0]:
            best = (key, ytgt, rounds, faints, hp_pct)
    if best is None:
        return None
    _, ytgt, rounds, faints, hp_pct = best
    members = []
    for i, m in enumerate(mine):
        t = ytgt[i] if you_move[i][ytgt[i]] else (1 - ytgt[i])
        mv = you_move[i][t]
        members.append({"species": m["sp"], "target": t,
                        "move": mv["name"] if mv else None,
                        "moveType": mv["type"] if mv else None,
                        "eff": mv["effectiveness"] if mv else 1})
    return {"rounds": rounds, "faints": faints, "takenPct": round(hp_pct, 1),
            "survives": faints == 0, "members": members}

def double_plan(opp_mons, evaluated, level, stage, badges):
    """Pick the PAIR of Pokemon to lead a double-battle trainer with, scored by
    the 2v2 model. Candidates are the finalists the 1v1 pass already evaluated,
    which include each foe's own best answers. The pair is built starter- and
    trade-agnostic (starter lines and trade evolutions dropped) so one canonical
    recommendation is valid for every reader -- a double's answerers are route
    coverage mons, never a starter. Pairs repeating an evolution line are skipped,
    as everywhere. Returns a compact block for the page, or None."""
    if len(opp_mons) != 2:
        return None
    cands = [sp for sp in evaluated
             if not C.starter_of(sp) and not AVAIL[sp].get("requiresTrade")]
    # ground the tie-break in 1v1 sweep quality so equally-clean pairs prefer the
    # mons you would actually be carrying, not whoever sorts first alphabetically
    solo_turns = {sp: evaluated[sp]["turns"] for sp in cands}
    prof = {}
    for sp in cands:
        pm = player_mon(sp, level)
        # a "field these two" pair should win by sustained output, so drop
        # Self-Destruct/Explosion from its own choices -- a mon that can only
        # answer a foe by KOing itself is not the pair you lead a double with
        pool = [mv for mv in move_pool(sp, level, stage)
                if E.MOVES.get(mv, {}).get("effect") != "EXPLOSION"]
        prof[sp] = {"sp": sp, "mon": pm, "pool": pool, "obey": obey_mult(pm, badges)}
    best = None
    for a in range(len(cands)):
        for b in range(a + 1, len(cands)):
            spA, spB = cands[a], cands[b]
            if C.line_root(spA) == C.line_root(spB):
                continue          # a run carries only one form of an evolution line
            sim = _simulate_double([prof[spA], prof[spB]], opp_mons, badges)
            if sim is None: continue
            key = (sim["faints"], sim["rounds"], sim["takenPct"],
                   round(solo_turns[spA] + solo_turns[spB], 2),
                   E.SPECIES[spA]["name"], E.SPECIES[spB]["name"])
            if best is None or key < best[0]:
                best = (key, sim)
    if best is None:
        return None
    sim = best[1]
    out = {"rounds": sim["rounds"], "takenPct": sim["takenPct"],
           "survives": sim["survives"], "faints": sim["faints"], "members": []}
    for mem in sim["members"]:
        sp = mem["species"]
        out["members"].append({
            "species": sp, "name": E.SPECIES[sp]["name"],
            "types": [t for i, t in enumerate(E.SPECIES[sp]["types"])
                      if i == 0 or t != E.SPECIES[sp]["types"][0]],
            "target": opp_mons[mem["target"]]["name"],
            "move": mem["move"], "moveType": mem["moveType"], "eff": mem["eff"]})
    return out

# ------------------------------------------------------------------ per-encounter
def analyze(enc, allow_trade=False):
    stage = enc["stage"]
    st = P.STAGE_BY_ID.get(stage, P.STAGES[-1])
    level = st["level"]
    badges = badges_for(stage)

    if enc["kind"] == "wild":
        opps = []
        for w in enc["wildMons"]:
            lv = round((w["minLevel"] + w["maxLevel"]) / 2)
            opps.append((E.make_mon(w["species"], lv), w["chance"] / 100.0))
        weighted = True
    else:
        opps = [(E.realize_trainer_mon(enc["trainerConst"], i), 1.0)
                for i in range(len(enc["party"]))]
        weighted = False
    if not opps: return None
    opp_mons = [o for o, _ in opps]

    cands = candidates(stage, allow_trade)
    # ---- phase A: scalar screen, both for the whole party and per opponent
    scored = []
    per_opp_scalar = [[] for _ in opps]
    for sp in cands:
        pm = player_mon(sp, level)
        pool = move_pool(sp, level, stage)
        if not pool: continue
        tot_ratio, ok, taken = 0.0, True, 0.0
        for i, (opp, weight) in enumerate(opps):
            dmg, _ = best_scalar(pm, opp, pool, badges)
            thr, _ = best_scalar(opp, pm, opp["moves"], {"def": badges["def"],
                                                         "spdef": badges["spdef"]})
            if dmg <= 0:
                ok = False
                continue
            ratio = opp["stats"]["hp"] / dmg
            per_opp_scalar[i].append((ratio, thr, sp))
            tot_ratio += weight * ratio
            taken += weight * thr
        if not ok: continue
        scored.append((tot_ratio, taken, sp))
    scored.sort(key=lambda x: (x[0], x[1]))
    for lst in per_opp_scalar: lst.sort(key=lambda x: (x[0], x[1]))

    # ---- phase B: exact turn DP, on the party finalists plus each opponent's
    # own best answers (a great answer to one Pokemon may be a poor sweeper)
    finalists = [sp for _, _, sp in scored[:FINALISTS]]
    seen = set(finalists)
    for lst in per_opp_scalar:
        for _, _, sp in lst[:6]:
            if sp not in seen:
                seen.add(sp); finalists.append(sp)

    evaluated = {}
    for sp in finalists:
        pm = player_mon(sp, level)
        # Drop Explosion/Self-Destruct from the pool the recommendation is built on:
        # the sweep does not model the user fainting, so a self-KO move otherwise
        # reads as a free nuke that keeps attacking, and the table would advise
        # "lead Golem and Self-Destruct on Lapras" -- you lose your own mon. The
        # section simulator still models the move (sections.py selfko) for tactics;
        # it just isn't something to recommend leading with.
        pool = [mv for mv in move_pool(sp, level, stage)
                if E.MOVES.get(mv, {}).get("effect") != "EXPLOSION"]
        sw = _weighted_sweep(pm, opps, pool, badges) if weighted \
             else sweep(pm, opp_mons, pool, badges, stage,
                        G.battle_terrain(enc.get("locationRaw") or "", enc["kind"]),
                        items=enc.get("items", []))
        if sw is None: continue
        rec = AVAIL[sp]
        evaluated[sp] = {
            "species": sp, "name": E.SPECIES[sp]["name"],
            "types": [t for i, t in enumerate(E.SPECIES[sp]["types"])
                      if i == 0 or t != E.SPECIES[sp]["types"][0]],
            "level": level,
            "turns": round(sw["turns"], 2),
            "takenPct": round(sw["damageTakenPct"], 1),
            "hpLeftPct": round(sw["hpLeftPct"], 1),
            "survives": sw["survives"],
            "kos": sw["kos"],
            "healItems": sum(1 for i in enc.get("items", []) if TI.is_hp_item(i)),
            "hp": sw["hp"],
            "stats": pm["stats"],
            "obtainedAt": rec["stage"],
            "obtainedVia": rec["source"],
            "requiresTrade": rec.get("requiresTrade", False),
            "detail": sw["perOpponent"],
        }

    ranked = sorted(evaluated.values(), key=lambda r: (-r["kos"], r["turns"], r["takenPct"]))
    ranked = C.dedupe_ranked(ranked)[:KEEP]

    # per-opponent counter table
    counters = []
    for i, (opp, weight) in enumerate(opps):
        rows = []
        for sp in {s for _, _, s in per_opp_scalar[i][:10]} | set(evaluated):
            ev = evaluated.get(sp)
            if not ev or i >= len(ev["detail"]): continue
            d = ev["detail"][i]
            rows.append({
                "species": sp, "name": ev["name"], "types": ev["types"],
                "requiresTrade": ev["requiresTrade"],
                "move": d["move"], "moveType": d["moveType"], "eff": d["eff"],
                "dmgMin": d["dmgMin"], "dmgMax": d["dmgMax"],
                "critMax": d["critMax"], "tm": d.get("tm"),
                "pctPerHit": d["pctPerHit"], "turns": d["turns"], "ohko": d["ohko"],
                "faster": d["faster"], "threat": d["threat"],
                "threatPct": d["threatPct"], "threatMax": d["threatMax"],
                "survives": counter_survives(d),
            })
        # Survivors first: a pick that wins the 1v1 outranks one that merely hits
        # hard before being KO'd. Within each group, fewest turns then least damage
        # taken -- the old key, but no longer able to float a one-shot pick to #1.
        rows.sort(key=lambda r: (not r["survives"], r["turns"], r["threatPct"]))
        rows = C.dedupe_ranked(rows)
        counters.append({
            "opponent": opp["name"], "level": opp["level"],
            "types": [t for j, t in enumerate(opp["types"])
                      if j == 0 or t != opp["types"][0]],
            "hp": opp["stats"]["hp"],
            "chance": round(weight * 100, 1) if weighted else None,
            "best": rows[:9],
        })
    out = {"team": ranked, "counters": counters,
           "playerLevel": level, "badges": badges["count"]}
    # A double-battle trainer (`.doubleBattle = TRUE`, include/battle.h) fields two
    # of your Pokemon at once, so name the PAIR rather than one sweeper.
    if enc.get("doubleBattle") and not weighted and len(opp_mons) == 2:
        dbl = double_plan(opp_mons, evaluated, level, stage, badges)
        if dbl: out["double"] = dbl
    return out

def _weighted_sweep(player, opps, pool, badges, obey=None):
    """Wild areas: one encounter at a time, weighted by how often each shows up.
    `obey` overrides the disobedience multiplier (training.py prices both
    versions in one process, and which Pokemon are trades is version data)."""
    hp = player["stats"]["hp"]
    turns = 0.0; taken = 0.0; per = []
    _ob = obey if obey is not None else obey_mult(player, badges)
    for opp0, weight in opps:
        pl, opp = E.with_entry_boosts(player, opp0)   # Intimidate at entry
        off = E.best_move(pl, opp, badges={"atk": badges["atk"], "spatk": badges["spatk"]},
                          moves=pool)
        if off is None: return None
        t = _turn_cost(off, E.expected_turns_to_ko(off["dist"], off["accuracy"],
                                                   opp["stats"]["hp"]))
        if not math.isfinite(t) or t >= 40: return None
        t *= _ob
        thr = E.best_move(opp, pl, badges={"def": badges["def"], "spdef": badges["spdef"]},
                          moves=opp["moves"])
        faster = E.effective_speed(pl) > E.effective_speed(opp)
        swings = max(0.0, t - (1.0 if faster else 0.0))
        tk = (thr["avg"] * thr["accuracy"] / 100.0 * swings) if thr else 0.0
        turns += weight * t
        taken += weight * tk
        per.append({
            "opp": opp["name"], "oppLevel": opp["level"], "oppHP": opp["stats"]["hp"],
            "chance": round(weight * 100, 1),
            "move": off["name"], "moveConst": off["move"], "moveType": off["type"],
            "power": off["power"], "acc": off["accuracy"], "eff": off["effectiveness"],
            "dmgMin": off["min"], "dmgMax": off["max"],
            "critMin": off["critMin"], "critMax": off["critMax"],
            "tm": SCARCE_TM.get(off["move"], {}).get("item"),
            "dmgAvg": round(off["avg"], 1),
            "pctPerHit": round(off["avg"] / opp["stats"]["hp"] * 100, 1),
            "turns": round(t, 2),
            "ohko": round(E.ko_probability(off["dist"], off["accuracy"], opp["stats"]["hp"], 1), 3),
            "faster": faster,
            "playerSpe": player["stats"]["speed"], "oppSpe": opp["stats"]["speed"],
            "threat": (thr["name"] if thr else None),
            "threatType": (thr["type"] if thr else None),
            "threatAvg": (round(thr["avg"], 1) if thr else 0),
            "threatMin": (thr["min"] if thr else 0),
            "threatMax": (thr["max"] if thr else 0),
            "threatCritMax": (thr["critMax"] if thr else 0),
            "threatPct": (round(thr["avg"] / hp * 100, 1) if thr else 0.0),
            "takenHere": round(tk, 1),
        })
    # A wild area is a series of independent single fights, so `taken` is the
    # expected cost of ONE encounter rather than a cumulative sweep total.
    survives = taken < hp
    return {"turns": turns, "hp": hp, "damageTaken": taken,
            "damageTakenPct": taken / hp * 100, "survives": survives,
            "kos": len(per) if survives else 0,
            "hpLeftPct": max(0.0, hp - taken) / hp * 100, "perOpponent": per}

# ------------------------------------------------------------------ run
# Each encounter's analysis is independent and pure given the module globals
# (availability, commitments, the TM plan), so they fan out across cores. Workers
# are forked, inheriting those globals; ex.map keeps input order, so the output is
# byte-identical to the serial run regardless of how many workers run.
def _analyze_one(enc):
    # built with trades allowed and each entry tagged, so the page can hide the
    # trade evolutions rather than the pipeline building everything twice
    return enc["id"], analyze(enc, allow_trade=True)

if __name__ == "__main__":
    import sys, time, concurrent.futures as cf, multiprocessing as mp
    # the per-encounter rankings see the same held evolutions sections.py solved
    # under (evo_timing.py), or the two halves of the guide disagree on forms
    P.use_evo_timing()
    refresh_availability()
    graph = json.load(open(os.path.join(OUT, "encounters.json")))
    only = sys.argv[1] if len(sys.argv) > 1 else None
    graph = [enc for enc in graph if not only or only in enc["id"]]
    t0 = time.time()
    out = {}
    done = 0
    workers = min(len(graph), os.cpu_count() or 4) or 1
    ctx = mp.get_context("fork")   # inherit the loaded globals; pure CPU work
    with cf.ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as ex:
        for eid, res in ex.map(_analyze_one, graph, chunksize=8):
            if res: out[eid] = res
            done += 1
            if done % 100 == 0:
                print(f"  {done}/{len(graph)}  {time.time()-t0:.0f}s", flush=True)
    with open(os.path.join(OUT, "recommendations.json"), "w") as f:
        json.dump(out, f, separators=(",", ":"))
    print(f"done: {len(out)} encounters analyzed in {time.time()-t0:.0f}s")
    sz = os.path.getsize(os.path.join(OUT, "recommendations.json"))
    print(f"recommendations.json: {sz/1e6:.1f} MB")
