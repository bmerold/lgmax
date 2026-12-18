"""When the route can shop in Celadon, and what is in hand there.

The Game Corner's prize room and the Dept. Store both open onto Celadon City
(data/maps/CeladonCity/map.json), and no other town sells what they do. A purchase
therefore has to be made the last time the route walks through the city before the
section that needs it. Shared by economy.py, which lists each purchase there, and by
any solver that has to keep to a budget.

A point on the route is (section, step): on the way to that step, so what the step
itself pays isn't in hand yet.
"""
CITY = "CeladonCity"


def visits(route):
    """Every point where the route is in Celadon City, in walking order."""
    return [(st["stage"], i) for st in route["stages"] for i, step in enumerate(st["steps"])
            if any(p[0] == CITY for p in step.get("path") or [])]


def deadline(route, need):
    """The last point that still comes before section `need`'s first trainer battle. Its
    own walk counts; a section without a battle allows its whole route."""
    steps = next(st["steps"] for st in route["stages"] if st["stage"] == need)
    return need, next((i for i, x in enumerate(steps) if x["kind"] == "trainer"), len(steps) - 1)


def in_hand(earned, point):
    """Money held at a point, before any purchase: `earned` is [(section, step, yen)]."""
    return sum(yen for stage, step, yen in earned if (stage, step) < point)


def last_visit(route, need):
    """The last visit that still comes before section `need`'s battles, or None."""
    return max((v for v in visits(route) if v <= deadline(route, need)), default=None)


def buying_point(route, need, earned):
    """Where to buy something section `need` uses: (the last visit to Celadon before it,
    the money earned by then), or None if the route hasn't been there yet."""
    point = last_visit(route, need)
    return point and (point, in_hand(earned, point))


def trips(route, after, need, walked=()):
    """Points between `after` and section `need`'s first battle where a detour is cheap:
    the route is about to fly, so it can fly to Celadon first (it never flies in the
    Sevii Islands, which verify.py checks). `walked` holds the {(section, landing)} hops
    a run can't fly (standin.py)."""
    return [(st["stage"], i) for st in route["stages"] for i, step in enumerate(st["steps"])
            if after < (st["stage"], i) <= deadline(route, need)
            and step.get("fly") and step["fly"] != CITY
            and (st["stage"], step["fly"]) not in walked]
