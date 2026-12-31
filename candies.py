"""Where the route's Rare Candies go: the last levels before the League.

A Rare Candy gives one level whatever that level costs (PokemonUseItemEffects,
src/pokemon.c: the experience is set to the next level's), and a level costs more the
higher it is. So each is worth most as the last level of the dearest grind of the run, and
the dearest grinds are the ones that bring the last members up for the Elite Four. They are
kept until then and used once the grind is made: a candy first and the grind after would
save the cheap levels and leave the dear ones.

It changes no party, level or battle: a training row of the League's section gets
`candies`, the levels at its end that need no grinding, and is billed without them."""
import tactics as TAC
import training_cost as TC

WHAT = "Rare Candy"


def held(stages, stage=TAC.LEAGUE_STAGE):
    """How many the route has picked up before `stage`."""
    return sum(1 for st in stages if st["stage"] < stage for s in st["steps"]
               if s["kind"] in ("item", "hidden") and s["what"] == WHAT)


def spend(rows, n, avail):
    """The training rows with `n` candies given to the levels that take longest to grind.
    A line's levels are only taken from its top down, so the last one always comes first."""
    left = {i: r["to"] for i, r in enumerate(rows)}
    took = dict.fromkeys(left, 0)
    for _ in range(n):
        ask = [(TC.grind_seconds(rows[i]["species"], top - 1, top, avail), -i)
               for i, top in left.items() if top > rows[i]["from"]]
        if not ask: break
        i = -max(ask)[1]
        left[i] -= 1; took[i] += 1
    out = []
    for i, r in enumerate(rows):
        if not took[i]: out.append(r); continue
        out.append({**r, "candies": took[i],
                    "turns": round(TC.join_cost(r["species"], left[i], r["from"], avail), 1),
                    "sec": round(TC.grind_seconds(r["species"], r["from"], left[i], avail))})
    return out
