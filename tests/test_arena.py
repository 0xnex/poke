import random
import unittest
from types import SimpleNamespace

from poke.arena import (_blend, _CARD, START, TABLES, Deal, _chunk, _score, calibrate, habits, opponent, play, settle,
                        strategy, table_from_model)
from poke.cards import parse_cards, rank
from poke.population import faced_cell
from poke.profile import POOL, STATS


class Arena(unittest.TestCase):
    def test_fast_scores_match(self):
        rng = random.Random(3)
        for _ in range(3000):
            h = rng.sample(range(52), 7)
            self.assertEqual(_score(sum(_CARD[c] for c in h), h), rank(h))

    def test_side_pots(self):
        # The short stack wins the main pot, the next best hand the side pot.
        self.assertEqual(settle([10, 40, 40, 5], {0, 1, 2}, {0: 9, 1: 5, 2: 1}), [25, 20, -40, -5])
        # A split pot, and an unmatched bet going back.
        self.assertEqual(settle([10, 30], {0, 1}, {0: 4, 1: 4}), [0, 0])
        # Everyone else folded.
        self.assertEqual(settle([1, 3, 6], {2}, {2: 0}), [-1, -3, 4])

    def test_chips_add_up_and_actions_are_legal(self):
        foe = opponent(TABLES["wild"], {})
        wild = lambda v: random.Random(v.deal.rest[0] + v.seat + v.street).choice([None, 0, 1, 9, 500])
        for n in (2, 3, 6, 9):
            for seed in range(300):
                events = []
                net = play(Deal(seed, n), [strategy(START), wild] + [foe] * (n - 2), events)
                self.assertAlmostEqual(sum(net), 0)
                self.assertGreaterEqual(min(net), -100 - 1e-9)
                for e in events:
                    self.assertFalse(e.verb == "check" and e.owed > 1e-9)
                    self.assertFalse(e.verb in ("fold", "call") and e.owed <= 0)

    def test_strength_is_sensible(self):
        d = Deal(1, 2)
        d.holes, d.board = [parse_cards("AhAd"), parse_cards("7c2d")], parse_cards("AsAc9h4s3d")
        d.rest = [c for c in range(52) if c not in d.holes[0] + d.holes[1] + d.board]
        self.assertEqual(d.strength(0, 3), 1)
        self.assertLess(d.strength(1, 3), .3)

    def test_bots_match_their_table(self):
        for name, table in TABLES.items():
            _, seen = habits(table, calibrate(table), range(-9000, -5000))
            for cell, (n, want_fold, want_raise, folds, raises) in seen.items():
                if n > 800:
                    self.assertAlmostEqual(folds / n, want_fold / n, delta=.07, msg=f"{name} {cell} fold")
                    self.assertAlmostEqual(raises / n, want_raise / n, delta=.07, msg=f"{name} {cell} raise")

    def test_no_jump_at_the_edge_of_a_size_range(self):
        def reaction(share):
            v = SimpleNamespace(street=3, owed=share * 10, pot=10 + share * 10, level=1, against=1, current=share * 10)
            return sum(w * TABLES["loose"]["cells"][c][0] for c, w in _blend(faced_cell(v), v))

        self.assertAlmostEqual(reaction(.849), reaction(.851), delta=.002)
        self.assertLess(reaction(.33), reaction(1.5))

    def test_your_hands_move_the_table(self):
        stats = {k: [0, 0] for k in STATS} | {"fold_river": [0, 60], "vpip": [10, 100]}
        mine, loose = table_from_model({POOL: stats}), TABLES["loose"]
        self.assertLess(mine["cells"]["river/face/2/1/1"][0], loose["cells"]["river/face/2/1/1"][0])
        self.assertGreater(mine["cells"]["pre/first"][0], loose["cells"]["pre/first"][0])
        self.assertAlmostEqual(mine["cells"]["turn/face/2/1/1"][0], loose["cells"]["turn/face/2/1/1"][0])

    def test_same_strategy_shows_no_gain(self):
        _, sums = _chunk(([START, dict(START)], (TABLES["loose"], {}), range(200), 6))
        self.assertEqual(sums[1][2:], [0, 0])

    def test_no_hands_means_the_loose_table(self):
        self.assertEqual(table_from_model({}), TABLES["loose"])


if __name__ == "__main__":
    unittest.main()
