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
    """stage -> {individual: display name} of each party. Form alone isn't enough to
    follow a holder: a Staryu fielded after Starmie is another catch, and the coin is
    not on it."""
    forms, out = {}, {}              # line root -> [latest form of each individual]
    for s in sorted(result):
        out[s] = {}
        for m in result[s]["team"]:
            mine = forms.setdefault(C.line_root(m["species"]), [])
            i = next((i for i, f in enumerate(mine) if f == m["species"]), None)
            if i is None:
                i = next((i for i, f in enumerate(mine) if _grows_into(f, m["species"])), len(mine))
            mine[i:i + 1] = [m["species"]]
            out[s][C.line_root(m["species"]), i] = m["name"]
    return out


def prize_battles(result, route, battle_key):
    """Every trainer the route beats with the coin in the bag, in walking order:
    [(stage, route's encounter id, line roots sent out, prize)]."""
    out, got = [], False
    for st in route["stages"]:
        sec = result.get(st["stage"])
        if not sec: continue
        sent = standin.fighters(sec, st["steps"], battle_key)
        for i, step in enumerate(st["steps"]):
            got = got or step["map"] == EC.COIN_MAP
            if got and step["kind"] == "trainer":
                out.append((st["stage"], step["enc"], sent.get(i, set()),
                            EC.prize(step["enc"].split(":")[-1])))
    return out


def _assign(battles, party):
    """The holder to have at each battle, for the most prize money after paying
    HANDOVER_YEN per hand-over. The holder is always one of the section's party."""
    best = {None: (0, 0, ())}        # holder -> (yen net of hand-overs, -hand-overs, chain)
    for stage, _enc, sent, yen in battles:
        top = max(best.values(), key=lambda b: b[:2])
        step = {}
        for who in sorted(party[stage]):
            passed = (top[0] - HANDOVER_YEN, top[1] - 1, top[2])
            net, hands, chain = max(passed, best.get(who, passed), key=lambda b: b[:2])
            step[who] = (net + (yen if who[0] in sent else 0), hands, (chain, who))
        best = step
    out, chain = [], max(best.values(), key=lambda b: b[:2])[2]
    while chain:
        chain, who = chain
        out.append(who)
    return out[::-1]


def plan(result, route, battle_key):
    """stage -> the coin's part in that section, from its pickup on:

      holds   who has it when the section starts, None when nobody in this party does
      off     the last holder, when this section puts it in the PC: take the coin back
              first. Else None
      moves   [{enc, to, from}] the hand-overs, each made just before that battle
              (from None: out of the bag)
      plain   encounter ids of the battles the holder sits out: normal prize
    """
    result = {int(s): sec for s, sec in result.items() if sec}
    battles = prize_battles(result, route, battle_key)
    if not battles: return {}
    party = _individuals(result)
    species = {v["name"]: k for k, v in E.SPECIES.items()}
    for s, sec in result.items():
        # a member the stand-in flyer sends to the PC for part of the section can't be
        # handed the coin there, nor give it up
        fly = sec.get("standIn") or {}
        away = [*fly.get("away", ())]
        for e in fly.get("events", ()):
            away += e["out"] + ([] if e["how"] == "joins" else [m["name"] for m in e["in"]])
        roots = {C.line_root(species[n]) for n in away}
        party[s] = {who: name for who, name in party[s].items() if who[0] not in roots}
    out, cur, last = {}, None, None
    for (stage, enc, sent, _yen), want in zip(battles, _assign(battles, party)):
        rec = out.get(stage)
        if rec is None:
            off = party[last][cur] if cur and cur not in party[stage] else None
            if off: cur = None
            rec = out[stage] = {"holds": party[stage].get(cur), "off": off, "moves": [], "plain": []}
            last = stage
        # hand it over at the first battle the new holder enters, not while it waits
        if want != cur and want[0] in sent:
            rec["moves"].append({"enc": enc, "to": party[stage][want],
                                 "from": party[stage].get(cur)})
            cur = want
        if cur is None or cur[0] not in sent: rec["plain"].append(enc)
    return out
