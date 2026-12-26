import unittest

from poke.export import to_history
from poke.hand import parse
from poke.profile import POOL, STATS, build, estimate, priors_for
from tests.test_core import EXAMPLE

THREE_BET = """blinds: 1/2
seats: CO=200, BTN=200, SB=200, BB=200
players: CO=joe
hero: BTN AhAd
preflop: CO raise 6, BTN raise 20, SB fold, BB fold, CO call
flop 2c7d9s: CO check, BTN bet 20, CO fold
result: 23
"""


class Model(unittest.TestCase):
    def test_counts(self):
        m = build([parse(THREE_BET)])
        self.assertEqual({k: v for k, v in m["joe"].items() if v[1]},
                         {"vpip": [1, 1], "pfr": [1, 1], "fold_to_3bet": [0, 1], "fold_flop": [1, 1]})
        # SB and BB fold to a 3-bet, so neither had a chance to 3-bet an open.
        self.assertEqual(m[POOL]["threebet"], [0, 0])
        self.assertEqual(m[POOL]["vpip"], [1, 3])

    def test_example_counts(self):
        m = build([parse(EXAMPLE)])[POOL]
        self.assertEqual((m["cbet"], m["threebet"], m["pfr"]), ([1, 1], [0, 2], [1, 3]))

    def test_estimate(self):
        self.assertAlmostEqual(estimate(9, 10, .5), 19 / 30)
        m = build([parse(THREE_BET)])
        self.assertAlmostEqual(priors_for(m, "joe")["fold_flop"], (20 * STATS["fold_flop"][1] + 1) / 21)

    def test_export(self):
        text = to_history(parse(THREE_BET), "hand-20261226-010203")
        for line in ("Poke Hand #20261226010203: Hold'em No Limit (1/2) - 2026/12/26 01:02:03",
                     "Table 'poke' 4-max Seat #2 is the button", "Hero: raises 14 to 20", "CO: calls 14",
                     "*** FLOP *** [2c 7d 9s]", "Hero collected 43 from pot"):
            self.assertIn(line, text.splitlines())
        self.assertNotIn("joe", text)


if __name__ == "__main__":
    unittest.main()
