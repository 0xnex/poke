import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import rival  # noqa: E402

from poke import arena  # noqa: E402


class Rival(unittest.TestCase):
    def test_sizes_follow_its_rules(self):
        t = rival.Table()  # player 2 is first to act; 20 chips is a big blind
        self.assertEqual([(o[0], o[1], o[3]) for o in t.options(2)],
                         [(0, "f", None), (2, "c", 20), *((7 + i, "r", x) for i, x in enumerate((40, 46, 54, 64, 80)))])
        t.follow(2, "raise", 57)
        self.assertEqual(t.history[-1], ("r", 2.7, 2))  # the nearest size it knows
        self.assertEqual((t.current, t.step, t.raises), (57, 37, 1))
        for p in (3, 4, 5, 0):
            t.follow(p, "fold", 0)
        t.follow(1, "call", 57)
        t.next_street(1)
        self.assertEqual([o[3] for o in t.options(1)], [None, 41, 83, 124, 186])  # shares of a 124 pot

    def test_inputs(self):
        t = rival.Table()
        t.follow(2, "raise", 60)
        x = t.inputs(3, [48, 51], [])
        on = {i: v for i, v in enumerate(x) if v}
        self.assertEqual((on[48], on[51], on[104], on[109], on[115]), (1, 1, 1, 1, 1))
        self.assertAlmostEqual(on[120], 90 / 12000)
        self.assertAlmostEqual(on[121], .03)
        self.assertEqual((on[150 + 6], on[150 + 8 + 2], on[150 + 14]), (1, 1, .8))

    def test_replays_reuse_answers_only_for_the_same_spot(self):
        asked = []

        class Fake:
            def run(self, x, mask):
                asked.append(x)
                return [m / sum(mask) for m in mask]

        def results(bot, deals):
            out = []
            for deal in deals:
                bot.events = []
                out.append(arena.play(deal, [bot] * 6, bot.events))
            return out

        with mock.patch.object(rival, "net", lambda folder: Fake()):
            deals = [arena.Deal(s, 6) for s in range(30)]
            bot = rival.talibus("")
            twice = results(bot, [d for d in deals for _ in range(2)])
            first = len(asked)
            fresh = [results(rival.talibus(""), [d])[0] for d in deals]
        self.assertEqual(first, len(asked) - first)  # the second time round needed no new answers
        self.assertEqual(twice[::2], fresh)
        self.assertEqual(twice[1::2], fresh)

    def test_rounding_dust_is_not_a_raise(self):
        """91.9 against a shove of 91.89999999999999 is a call."""
        def script(*totals):
            left = iter(totals)
            return lambda v: next(left, 1e6)
        fold, events = lambda v: None, []
        bots = [script(3, 0, 25, 1e6), fold, script(8.1, 0, 0), fold, script(0, 8.35, 1e6), fold]
        arena.play(arena.Deal(1, 6), bots, events)
        self.assertEqual([e.verb for e in events][-5:], ["raise", "call", "raise", "call", "call"])


if __name__ == "__main__":
    unittest.main()
