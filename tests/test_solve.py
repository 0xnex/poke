import shutil
import unittest

from poke.hand import parse
from poke.solve import GTOPEN, bluff_room, make_jobs, report, river_price
from tests.test_core import BASE, EXAMPLE

READY = shutil.which("node") and (GTOPEN / "web/js/hand_check.js").exists()


@unittest.skipUnless(READY, "needs Node.js and GTOpen")
class Jobs(unittest.TestCase):
    def job(self, text):
        return make_jobs([("t", parse(text))])[0]

    def test_example(self):
        job = self.job(EXAMPLE)
        spot = job["spot"]
        self.assertEqual((job["hero"], job["combo"], job["added"]), (1, "AhJh", False))
        self.assertEqual((spot["board"], spot["starting_pot"], spot["effective_stack"]), ("Jc8h3d", 7.5, 97))
        self.assertEqual(spot["positions"], ["CO", "BTN"])
        self.assertIn("AsKd", spot["range_oop"].replace("KdAs", "AsKd"))
        self.assertEqual([s.get("to") for s in job["steps"] if s.get("action") == "bet"], [5, 12.5, 40])

    def test_blind_is_first_and_heads_up(self):
        job = self.job(BASE + "preflop: BTN raise 6, SB fold, BB call\nflop 2c3c4d: BB check, BTN bet 5, BB fold\nresult: 7")
        self.assertEqual((job["hero"], job["spot"]["positions"]), (1, ["BB", "BTN"]))
        job = self.job("blinds: 1/2\nseats: BTN=50, BB=50\nhero: BB AhAd\npreflop: BTN call, BB check\n"
                       "flop 2c3c4d: BB bet 2, BTN fold\nresult: 2")
        self.assertEqual((job["hero"], job["spot"]["starting_pot"]), (0, 2))

    def test_hands_it_cannot_solve(self):
        self.assertIn("no flop", self.job(BASE + "preflop: BTN raise 6, SB fold, BB fold\nresult: 3")["skip"])
        three = self.job(BASE + "preflop: BTN call, SB call, BB check\n"
                                "flop 2c3c4d: SB check, BB check, BTN bet 5, SB fold, BB fold\nresult: 4")
        self.assertIn("3 players", three["skip"])


class Report(unittest.TestCase):
    def test_bluff_room(self):
        # 28 value hands and 20 bluffs, needing 1/3: break-even is 14 bluffs, 30% fewer.
        self.assertAlmostEqual(bluff_room(20 / 48, 1 / 3), .3)
        self.assertIsNone(bluff_room(.3, 1 / 3))
        self.assertAlmostEqual(bluff_room(1, 1 / 3), 1)
        self.assertIn("never bluff", river_price({"street": 2, "pot": 80, "eq": 1}, 40))
        self.assertIsNone(river_price({"street": 1, "pot": 80, "eq": 1}, 40))

    def test_flags_a_costly_choice(self):
        result = {"exploit_pct": .4, "seconds": 5, "cut": None, "added": False, "decisions": [
            {"street": 0, "pot": 80, "actions": [{"label": "Fold"}, {"label": "Call"}], "freqs": [.5, .5],
             "mine": [1, 0], "chosen": 1, "evs": [0, -3], "loss": 3, "eq": .1}]}
        text = report(parse(EXAMPLE), result)
        self.assertIn("!! FLOP  pot 80.0  ->  you: Call   gave up 3.00 bb", text)
        self.assertIn("Default ranges were used for BTN.", text)


if __name__ == "__main__":
    unittest.main()
