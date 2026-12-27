import random
import unittest

from poke import arena, brain
from poke.cards import parse_cards


def made(hole, board):
    return brain.shape(parse_cards(hole), parse_cards(board))


class Brain(unittest.TestCase):
    def test_shapes(self):
        for hole, board, want in (("AsKd", "2c7d9h", 0), ("As9d", "2c7d9h", 3), ("JsJd", "Ac5dQh", 1), ("AsAd", "2c7d9h", 4),
                                  ("7s7c", "2c7d9h", 7), ("9s7c", "2c7d9h", 5), ("9s8d", "8h8cTh", 6), ("8s6s", "5c7d9h", 8),
                                  ("As2s", "5s7s9s", 9)):
            self.assertEqual(made(hole, board)[0], want, (hole, board))
        self.assertEqual(made("8s6d", "7c5hKd")[2], 2)  # open-ended: a 4 or a 9
        self.assertEqual(made("As2s", "5s7sKd")[3], 4)  # flush draw
        self.assertEqual(made("As2d", "5s7s9s")[0], 0)

    def test_trees_find_the_better_move(self):
        rng = random.Random(1)
        xs = [[rng.random(), rng.random()] for _ in range(4000)]
        worth = [[0.0, (1 if x[0] > .5 else -1) + rng.gauss(0, 2)] for x in xs]
        edges = brain.bins(xs)
        rows = [[sum(a > e for e in ed) for a, ed in zip(x, edges)] for x in xs]
        tree = brain.unbin(brain.grow(rows, worth, rng, leaf=200, depth=3, tries=2), edges)
        self.assertGreater(brain.value([tree], [.8, .5])[1], .5)
        self.assertLess(brain.value([tree], [.2, .5])[1], -.5)

    def test_never_folds_for_free_and_ignores_unseen_cards(self):
        coach = brain.player(brain.learned(), arena.strategy(arena.START))
        self.assertTrue(all(brain.learned()[k] for k in ("open", "face")))

        def bot(v):
            to = coach(v)
            if v.owed <= 0 and v.street:
                self.assertIsNotNone(to)
            v.deal._strength.pop(("shape", v.seat, v.street), None)
            kept = v.deal.board, v.deal.holes
            strength = v.deal.strength(v.seat, v.street)  # estimated once from the visible board
            v.deal.board = kept[0][:v.street and v.street + 2]
            v.deal.holes = [h if i == v.seat else None for i, h in enumerate(kept[1])]
            self.assertEqual((coach(v), v.deal.strength(v.seat, v.street)), (to, strength))
            v.deal.board, v.deal.holes = kept
            return to

        for seed in range(300):
            self.assertAlmostEqual(sum(arena.play(arena.Deal(seed, 6), [bot] * 6)), 0)


if __name__ == "__main__":
    unittest.main()
