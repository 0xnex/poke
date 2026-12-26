import unittest
from pathlib import Path

from poke.cards import equity, parse_cards, parse_range, rank
from poke.hand import HandError, parse
from poke.review import DEFAULTS, report, review

EXAMPLE = (Path(__file__).parent.parent / "hands/example.txt").read_text()
BASE = "blinds: 1/2\nseats: BTN=100, SB=100, BB=100\nhero: BTN AhAd\n"


class Cards(unittest.TestCase):
    def test_ranking_order(self):
        hands = ["AhKd9c7s5h3d2c", "AhAd9c7s5h3d2c", "AhAd9c9s5h3d2c", "AhAdAc9s5h3d2c",
                 "Ah2d3c4s5h9dKc", "2d3c4s5h6h9dKc", "Ah9h7h5h2hKdKc", "AhAdAcKsKh3d2c",
                 "AhAdAcAsKh3d2c", "Ah2h3h4h5hKdKc"]
        r = [rank(parse_cards(x)) for x in hands]
        self.assertEqual(r, sorted(r))
        self.assertEqual(len(set(r)), len(r))

    def test_two_trips_and_three_pairs(self):
        self.assertEqual(rank(parse_cards("AhAdAcKsKhKd2c")), (6, 12, 11))
        self.assertEqual(rank(parse_cards("AhAdKcKsQhQdJc")), (2, 12, 11, 10))

    def test_range_sizes(self):
        for text, n in (("AA", 6), ("AKs", 4), ("AKo", 12), ("AK", 16), ("22+", 78), ("ATs+", 16),
                        ("55-88", 24), ("A2s-A5s", 16), ("any", 1326), ("AhKh", 1)):
            self.assertEqual(len(parse_range(text)), n, text)
        for text in DEFAULTS.values():
            parse_range(text)
        for bad in ("AX", "AAs", "", "A2s-K5s"):
            with self.assertRaises(ValueError):
                parse_range(bad)

    def test_known_equities(self):
        for hero, vill, want in (("AhAd", "KK", .82), ("AhKh", "QQ", .46), ("AhAd", "any", .852)):
            self.assertAlmostEqual(equity(parse_cards(hero), [parse_range(vill)]), want, delta=.015)
        three = equity(parse_cards("AhAd"), [parse_range("any")] * 2)
        self.assertAlmostEqual(three, .734, delta=.015)

    def test_river_split(self):
        self.assertEqual(equity(parse_cards("2c3d"), [parse_range("4c5d")], parse_cards("AsKsQsJsTs")), .5)


class Hands(unittest.TestCase):
    def test_example(self):
        h = parse(EXAMPLE)
        self.assertEqual([(d.pot, d.to_call) for d in h.decisions], [(9, 6), (25, 10), (60, 25), (165, 80)])
        river = review(h)[-1][1]
        self.assertTrue(river["flag"])
        self.assertEqual(river["actual"], 0)

    def test_unfinished_hands_rejected(self):
        cases = {
            "result": "preflop: BTN raise 6, SB fold, BB fold",
            "isn't finished": "preflop: BTN raise 6, SB fold, BB call\nresult: 5",
            "still to act": "preflop: BTN raise 6, SB fold, BB call\nflop 2c3c4d: BB bet 5\nresult: 5",
            "should be -6": "preflop: BTN raise 6, SB fold, BB raise 20, BTN fold\nresult: -9",
        }
        for msg, body in cases.items():
            with self.subTest(msg), self.assertRaisesRegex(HandError, msg):
                parse(BASE + body)

    def test_bad_actions(self):
        for body in ("BTN check", "BTN raise 2", "BTN raise 500", "BTN bet 6", "UTG call"):
            with self.subTest(body), self.assertRaises(HandError):
                parse(BASE + f"preflop: {body}\nresult: 1")

    def test_allin_runout_and_side_pot(self):
        h = parse("blinds: 1/2\nseats: BTN=50, SB=100, BB=100\nhero: BTN AhAd\n"
                  "preflop: BTN raise 6, SB raise 100, BB call, BTN allin\n"
                  "flop 2c3c4d:\nturn 9s:\nriver Kd:\nresult: 100")
        d = h.decisions[-1]
        self.assertEqual((d.action, d.to_call, d.pot), ("call", 44, 106))

    def test_turn_order(self):
        for msg, body in {
            "SB acts next": "preflop: BTN raise 6, BB call, SB fold",
            "BB check": "preflop: BTN call, SB call",
            "already over": "preflop: BTN call, SB call, BB check, BTN check",
            "BB acts next": "preflop: BTN call, SB fold, BB check\nflop 2c3c4d: BTN check, BB check",
        }.items():
            with self.subTest(msg), self.assertRaisesRegex(HandError, msg):
                parse(BASE + body + "\nresult: 1")

    def test_left_out_seats_fold_in_turn(self):
        h = parse("blinds: 1/2\nseats: UTG=9, CO=99, BTN=99, SB=99, BB=99\nhero: CO AhAd\n"
                  "preflop: CO raise 6, SB raise 20, CO call\nflop 2c3c4d: SB bet 9, CO fold\nresult: -20")
        self.assertEqual([e.seat for e in h.events[:6]], ["UTG", "CO", "BTN", "SB", "BB", "CO"])

    def test_action_after_hero_folds_is_kept(self):
        body = "preflop: BTN fold, SB call, BB check\nflop 2c3c4d: SB bet 2"
        h = parse(BASE + body + ", BB fold\nresult: 0")
        self.assertEqual([(e.seat, e.verb) for e in h.events[-2:]], [("SB", "bet"), ("BB", "fold")])
        self.assertEqual(len(h.decisions), 1)
        parse(BASE + body + "\nresult: 0")  # stopping early is fine
        with self.assertRaisesRegex(HandError, "still to act"):
            parse(BASE + body + "\nturn 9h: SB check\nresult: 0")

    def test_large_chip_counts(self):
        h = parse("blinds: 10,000/20,000\nseats: BTN=2,000,000, SB=2,000,000, BB=1,234,567\nhero: BTN AhAd\n"
                  "preflop: BTN raise 60,000, SB fold, BB allin, BTN fold\nresult: -60,000")
        self.assertEqual(h.stacks["BB"], 1234567)
        self.assertIn("to call 1174567", report(h))

    def test_blinds_win_and_heads_up(self):
        self.assertEqual(parse(BASE + "preflop: BTN raise 6, SB fold, BB fold\nresult: 3").result, 3)
        h = parse("blinds: 1/2\nseats: BTN=100, BB=100\nhero: BTN AhAd\npreflop: BTN fold\nresult: -1")
        self.assertEqual(h.decisions[0].to_call, 1)


if __name__ == "__main__":
    unittest.main()
