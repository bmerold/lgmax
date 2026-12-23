#!/usr/bin/env python3
"""pc_walk prices the walk back to a PC for a party that changes before the next one.

Run: python3 -m unittest test_pc_walk
"""
import unittest
import pc_walk as PW

TOWN_PC = {"ViridianCity", "IndigoPlateau_Exterior"}


def pc_on_walk(step):
    """A flight lands at a PC; otherwise the first town corner on the path that has one."""
    if step.get("fly"): return step["fly"], 0
    return next(((m, n) for n, (m, _x, _y) in enumerate(step["path"]) if m in TOWN_PC), None)


def step(frm, to, walk, enc=None, **more):
    return {"path": [[frm, 0, 0], [to, 1, 1]], "walk": walk, "map": to,
            **({"enc": "trainer:" + enc} if enc else {}), **more}


BEFORE = [step("PalletTown", "ViridianCity", 100),
          step("ViridianCity", "Route22", 60, "RIVAL_SQUIRTLE"),
          step("Route22", "Route23", 140)]
VICTORY_ROAD = [step("Route23", "VictoryRoad_1F", 20, strength=True),
                step("VictoryRoad_1F", "VictoryRoad_1F", 30, "NAOMI"),
                step("VictoryRoad_1F", "VictoryRoad_2F", 40, "DAWSON")]
key = lambda const: const.removesuffix("_SQUIRTLE")
used = lambda s: {"MOVE_STRENGTH": [(2, s["map"])]} if s.get("strength") else {}
root = lambda sp: sp.lower()


def log(*fights):
    return [{"id": "trainer:" + t, "steps": [{"bySpecies": sp} for sp in who]} for t, who in fights]


class WalkBackTest(unittest.TestCase):
    def test_retraces_the_steps_since_the_one_that_left_the_last_town(self):
        self.assertEqual(PW.walk_back(BEFORE, pc_on_walk, flown=True), (140, "ViridianCity"))

    def test_before_fly_the_way_there_is_walked_too(self):
        self.assertEqual(PW.walk_back(BEFORE, pc_on_walk, flown=False), (280, "ViridianCity"))

    def test_no_town_yet_is_no_walk(self):
        self.assertIsNone(PW.walk_back(BEFORE[2:], pc_on_walk, flown=True))


class DetourTest(unittest.TestCase):
    def detour(self, steps=VICTORY_ROAD, before=BEFORE):
        return PW.detour(steps, before, pc_on_walk, key, used, flown=True)

    def test_a_section_with_no_pc_owes_for_every_fight_and_field_move(self):
        d = self.detour()
        self.assertEqual((d.steps, d.town), (140, "ViridianCity"))
        self.assertEqual(d.turns, round(140 * PW.TURNS_PER_STEP, 1))
        self.assertEqual(d.fights, {"NAOMI", "DAWSON"})
        self.assertEqual(d.moves, {"MOVE_STRENGTH"})

    def test_only_what_comes_before_the_first_pc_counts(self):
        steps = VICTORY_ROAD[:2] + [step("VictoryRoad_2F", "IndigoPlateau_Exterior", 50),
                                    step("IndigoPlateau_Exterior", "League", 5, "LORELEI")]
        self.assertEqual(self.detour(steps).fights, {"NAOMI"})

    def test_a_fight_at_the_stop_the_pc_is_on_the_way_to_is_free(self):
        steps = [step("Route23", "IndigoPlateau_Exterior", 50, "LORELEI")]
        self.assertIsNone(self.detour(steps))

    def test_a_section_that_starts_with_a_flight_owes_nothing(self):
        steps = [step("ViridianCity", "ViridianCity", 5, fly="ViridianCity")] + VICTORY_ROAD
        self.assertIsNone(self.detour(steps))

    def test_a_section_that_starts_in_town_owes_nothing(self):
        self.assertIsNone(self.detour(before=BEFORE[:1]))


class OwedTest(unittest.TestCase):
    D = PW.detour(VICTORY_ROAD, BEFORE, pc_on_walk, key, used, flown=True)

    def owed(self, stored, fights, carriers=None, seats=0):
        return PW.owed(self.D, set(stored), log(*fights), key, root, carriers, seats)

    def test_a_newcomer_in_an_early_fight_owes_the_walk_once(self):
        fights = [("NAOMI", ["JYNX", "MUK"]), ("DAWSON", ["JYNX"])]
        self.assertEqual(self.owed({"jynx", "muk"}, fights), self.D.turns)

    def test_a_party_that_was_already_along_owes_nothing(self):
        self.assertEqual(self.owed(set(), [("NAOMI", ["JYNX"])]), 0.0)

    def test_a_newcomer_that_only_fights_elsewhere_owes_nothing(self):
        self.assertEqual(self.owed({"jynx"}, [("LORELEI", ["JYNX"]), ("NAOMI", ["MUK"])]), 0.0)

    def test_free_seats_carry_the_newcomers_needed_soonest(self):
        fights = [("NAOMI", ["JYNX"]), ("DAWSON", ["MUK"])]
        self.assertEqual(self.owed({"jynx", "muk", "abra"}, fights, seats=2), 0.0)
        self.assertEqual(self.owed({"jynx", "muk", "abra"}, fights, seats=1), self.D.turns)

    def test_a_newcomer_carrying_an_early_field_move_owes_the_walk(self):
        self.assertEqual(self.owed({"machop"}, [], {"MOVE_STRENGTH": "machop"}), self.D.turns)
        self.assertEqual(self.owed({"machop"}, [], {"MOVE_SURF": "machop"}), 0.0)

    def test_no_detour_owes_nothing(self):
        self.assertEqual(PW.owed(None, {"jynx"}, log(("NAOMI", ["JYNX"])), key, root), 0.0)


if __name__ == "__main__":
    unittest.main()
