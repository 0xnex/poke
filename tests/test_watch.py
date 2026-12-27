import random
import unittest
from unittest import mock

from poke import arena, practice, watch
from tests.test_practice import FOES


@mock.patch.object(practice, "foes", lambda: FOES)
class Watch(unittest.TestCase):
    def test_games_run_to_one_winner(self):
        rng = random.Random(1)
        for _ in range(4):
            points, button, hands = [watch.START] * 6, 0, 0
            while sum(x > 0 for x in points) > 1:
                h = watch.hand(points, button, rng.random())
                self.check(points, h)
                self.assertGreater(h["points"][h["next"]], 0)
                points, button, hands = h["points"], h["next"], hands + 1
                self.assertLess(hands, 20000)
            self.assertEqual(max(points), 12000)
            with self.assertRaises(practice.Illegal):
                watch.hand(points, button)

    def check(self, points, h):
        self.assertEqual(sum(h["points"]), 12000)
        self.assertTrue(all(a == 0 for a, b in zip(h["points"], points) if not b))  # nobody comes back
        cards = [c for s in h["seats"] for c in s["cards"]] + h["frames"][-1]["board"]
        self.assertEqual(len(cards), len(set(cards)))
        for f in h["frames"][:-1]:
            self.assertEqual(sum(f["points"]) + f["pot"], 12000)
            self.assertTrue(all(type(x) is int and x >= 0 for x in f["points"] + f["bets"]))
        self.assertTrue(h["frames"][-1]["over"])
        self.assertEqual(sum(h["frames"][-1]["net"]), 0)

    def test_blinds_and_seats(self):
        h = watch.hand([2000] * 6, 0, 1)
        self.assertEqual([s["pos"] for s in h["seats"]], ["BTN", "SB", "BB", "UTG", "HJ", "CO"])
        self.assertEqual((h["frames"][0]["bets"], h["frames"][0]["pot"]), ([0, 4, 8, 0, 0, 0], 12))
        h = watch.hand([6000, 0, 0, 5997, 0, 3], 0, 1)
        self.assertEqual([s["pos"] for s in h["seats"]], ["BTN", None, None, "SB", None, "BB"])
        self.assertEqual(h["frames"][0]["bets"], [0, 0, 0, 4, 0, 3])
        h = watch.hand([0, 11998, 0, 0, 2, 0], 1, 1)
        self.assertEqual((h["seats"][1]["pos"], h["seats"][4]["pos"]), ("BTN", "BB"))

    def test_bad_requests(self):
        for points, button in (([2000] * 5, 0), ([2000] * 6, 9), ([2001] * 6, 0), ([14000, -2000, 0, 0, 0, 0], 0), ("x", 0), ([2000.0] * 6, 0)):
            with self.assertRaises(ValueError):
                watch.hand(points, button)

    def test_uneven_stacks_pay_only_what_they_can_win(self):
        shove = lambda v: 1e6 if not v.level else 0
        for seed in range(50):
            net = arena.play(arena.Deal(seed, 3), [shove] * 3, None, [10.0, 50.0, 100.0])
            self.assertAlmostEqual(sum(net), 0)
            self.assertTrue(-10 <= net[0] <= 20 and -50 <= net[1] and net[2] >= -50)


if __name__ == "__main__":
    unittest.main()
