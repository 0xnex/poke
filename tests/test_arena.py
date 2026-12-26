import random
import unittest

from poke.arena import (_CARD, START, TABLES, Deal, _chunk, _score, calibrate, habits, opponent, play, settle,
                        strategy, table_from_model)
from poke.cards import parse_cards, rank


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
        foe = opponent(TABLES["wild"] | {"stay": .2})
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
        for name, target in TABLES.items():
            seen = habits(calibrate(target, deals=1500), range(-5000, -1500))
            for stat, (done, chances) in seen.items():
                # A published 34% PFR is one wild player among calmer ones. At a table full of
                # them somebody else has usually raised first, so it can't be reached.
                if chances > 400 and (name, stat) != ("wild", "pfr"):
                    self.assertAlmostEqual(done / chances, target[stat], delta=.07, msg=f"{name} {stat}")

    def test_same_strategy_shows_no_gain(self):
        _, sums = _chunk(([START, dict(START)], TABLES["loose"] | {"stay": .05}, range(200), 6))
        self.assertEqual(sums[1][2:], [0, 0])

    def test_no_hands_means_the_loose_table(self):
        self.assertEqual(table_from_model({}), TABLES["loose"])


if __name__ == "__main__":
    unittest.main()
