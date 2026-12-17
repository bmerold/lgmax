"""Who holds the Amulet Coin, battle by battle.

The coin doubles a prize only in a battle its holder is sent out in, as the lead or on
a later switch (ITEMEFFECT_ON_SWITCH_IN sets moneyMultiplier, src/battle_util.c; every
battle starts it back at 1, src/battle_main.c). So after its pickup the coin has to
follow the run's own battle plan. Like the stand-in flyer (standin.py) this only
annotates a finished solve: no party, level or battle changes.

Doubling every battle would take about 60 hand-overs in a run, because the parties
share the fights out. A hand-over therefore has to earn its keep (HANDOVER_YEN), and
a battle the holder sits out is listed and pays the normal prize: economy.py's income
follows this plan. A held item stays with its Pokémon when it evolves (the evolution
only rewrites the species, src/evolution_scene.c) and in the PC (the box structure
keeps it, include/pokemon.h), and an opponent can't steal it (MOVE_EFFECT_STEAL_ITEM,
src/battle_script_commands.c).
"""
import functools, re
import constraints as C
import economy as EC
import engine as E
import standin
from standin import gives

# What one hand-over has to add in prize money to be worth opening the menu for. At
# ¥1,000 a run passes the coin about twice a section and still doubles about nine
# tenths of the prize money.
HANDOVER_YEN = 1000


@functools.lru_cache(maxsize=None)
def species_needed():
    """How many caught species Oak's aide asks for before he hands the coin over."""
    txt = open(f"{E.REPO}/data/maps/{EC.COIN_MAP}/scripts.inc").read()
    return int(re.search(r"\.equ REQUIRED_CAUGHT_MONS, (\d+)", txt).group(1))


def species_caught(route, names):
    """How many species the route has put in the player's hands when it reaches the
    aide, the same for every run: the starter, each catch stop, gift and in-game trade.
    He counts the Pokédex's caught entries (GetPokedexCount). Evolutions come on top
    and differ by run, so they are left out. None when the route has no pickup."""
    got = 1
    seen = set()
    for st in route["stages"]:
        for step in st["steps"]:
            if step["map"] == EC.COIN_MAP: return got + len(seen)
            seen |= standin.received(step, names)
            seen |= {n for n, _ in standin.species_of(step)}   # a trade's give-away was caught too
    return None


@functools.lru_cache(maxsize=None)
def _grows_into(a, b):
    return a == b or any(_grows_into(ev["to"], b) for ev in E.EVOS.get(a, []))


def _individuals(result):
    """stage -> {individual: display name} of each six-slot party. Form alone isn't enough
    to follow a holder: a Staryu fielded after Starmie is another catch, and the coin is
    not on it."""
    forms, out = {}, {}              # line root -> [latest form of each individual]
    for s in sorted(result):
        out[s] = {}
        for m in result[s]["team"] + result[s]["partyPlan"]:
            mine = forms.setdefault(C.line_root(m["species"]), [])
            i = next((i for i, f in enumerate(mine) if f == m["species"]), None)
            if i is None:
                i = next((i for i, f in enumerate(mine) if _grows_into(f, m["species"])), len(mine))
            mine[i:i + 1] = [m["species"]]
            out[s][C.line_root(m["species"]), i] = m["name"]
    return out


def _seats(result, route, names, avail):
    """The walk from the pickup on, as [(stage, route step, {individual: name} in the party
    there)]. Step -1 is a section's start, where the Maximalist party changes. While a
    stand-in flies, the party is the one standin.py seats, its swaps on the way to a step
    already made. A Pokémon the section's own route hands over is in the party from the
    next step on: a plan can field it sooner, but nobody can give it the coin."""
    party = _individuals(result)
    fields = {}                      # individual -> first section it is on the team
    for s in sorted(result):
        team = {m["name"] for m in result[s]["team"]}
        for who, name in party[s].items():
            if name in team: fields.setdefault(who, s)
    out, known, got = [], {}, False
    for st in route["stages"]:
        s = st["stage"]
        if s not in result: continue
        known.update({who[0]: (who, name) for who, name in party[s].items()})
        fly = result[s].get("standIn") or {}
        bird = (fly.get("bird") or {}).get("name")
        def who_is(ns): return {known[C.line_root(names[n])][0] for n in ns if n != bird}
        walked = fly.get("start") is not None
        here = who_is(fly["start"]) if walked else set(party[s])
        late = {who: next((i for i, x in enumerate(st["steps"])
                           if gives(x, who[0], names, avail)), -2)
                for who in party[s] if fields.get(who) == s}
        for i, step in [(-1, None), *enumerate(st["steps"])]:
            events = [e for e in fly.get("events", ()) if e["i"] == i] if walked else []
            for e in (e for e in events if e["how"] == "pc"):
                here = here - who_is(e["out"]) | who_is(m["name"] for m in e["in"])
            got = got or (step is not None and step["map"] == EC.COIN_MAP)
            if got:
                out.append((s, i, {w: known[w[0]][1] if walked else party[s][w] for w in here
                                   if i > late.get(w, -2)}))
            for e in (e for e in events if e["how"] == "joins"):
                here = here | who_is(m["name"] for m in e["in"])
    return out


def _prizes(result, route, seats, battle_key):
    """Every trainer the route beats with the coin in hand, in walking order: [(place in
    `seats`, line roots sent out, prize)]."""
    steps = {st["stage"]: st["steps"] for st in route["stages"]}
    sent = {s: standin.fighters(result[s], steps[s], battle_key) for s, _, _ in seats}
    return [(t, sent[s].get(i, set()), EC.prize(steps[s][i]["enc"].split(":")[-1]))
            for t, (s, i, _) in enumerate(seats) if i >= 0 and steps[s][i]["kind"] == "trainer"]


def _assign(battles, seats):
    """The holder to have at each battle, for the most prize money after paying
    HANDOVER_YEN per hand-over. The holder is always in the party there."""
    best = {None: (0, 0, ())}        # holder -> (yen net of hand-overs, -hand-overs, chain)
    for t, sent, yen in battles:
        top = max(best.values(), key=lambda b: b[:2])
        step = {}
        for who in sorted(seats[t][2]):
            passed = (top[0] - HANDOVER_YEN, top[1] - 1, top[2])
            net, hands, chain = max(passed, best.get(who, passed), key=lambda b: b[:2])
            step[who] = (net + (yen if who[0] in sent else 0), hands, (chain, who))
        best = step
    out, chain = [], max(best.values(), key=lambda b: b[:2])[2]
    while chain:
        chain, who = chain
        out.append(who)
    return out[::-1]


def _hand_overs(battles, wanted, seats):
    """{place in `seats`: (to, from)} for each time the coin changes hands; None is the
    bag. A holder passes it on just before the battle that wants it elsewhere, or where it
    leaves the party, whichever comes first. Out of the bag, and from a holder that leaves,
    it goes straight to the next holder if that one is there to take it."""
    out, cur = {}, None
    for (t, sent, _), want in zip(battles, wanted):
        # not while the next holder only waits: the old one may still be sent out
        if want == cur or want[0] not in sent: continue
        free = 0 if not out else t                 # where the coin can change hands
        if cur and cur not in seats[t][2]:
            free = 1 + max(u for u in range(t) if cur in seats[u][2])
        there = t
        while there > free and want in seats[there - 1][2]: there -= 1
        if cur and there > free: out[free], cur = (None, cur), None
        out[there] = (want, cur)
        cur = want
    return out


def plan(result, route, avail, names, battle_key):
    """stage -> the coin's part in that section, from its pickup on:

      holds   who has it when the section starts, None for the bag
      moves   [{i, to, from, leaves}] the hand-overs, each on the way to the route step
              `i` (-1: as the section starts; the pickup's own step: there). None is the
              bag; `leaves`: the old holder goes in the PC there, so the coin comes off
              it first
      plain   encounter ids of the battles the holder sits out: normal prize
    """
    result = {int(s): sec for s, sec in result.items() if sec}
    seats = _seats(result, route, names, avail)
    battles = _prizes(result, route, seats, battle_key)
    if not battles: return {}
    changes = _hand_overs(battles, _assign(battles, seats), seats)
    sent = {t: roots for t, roots, _ in battles}
    steps = {st["stage"]: st["steps"] for st in route["stages"]}
    out, cur, name = {}, None, None
    for t, (s, i, here) in enumerate(seats):
        name = here.get(cur, name) if cur else None
        rec = out.setdefault(s, {"holds": name, "moves": [], "plain": []})
        if t in changes:
            to, frm = changes[t]
            rec["moves"].append({"i": i, "to": here.get(to), "from": name if frm else None,
                                 "leaves": bool(frm) and frm not in here})
            cur, name = to, here.get(to)
        if t in sent and not (cur in here and cur[0] in sent[t]): rec["plain"].append(steps[s][i]["enc"])
    fought = {seats[t][0] for t in sent}
    return {s: rec for s, rec in out.items() if s in fought or rec["moves"]}
