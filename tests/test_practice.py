import json
import random
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from poke import arena, practice
from poke.hand import parse


def rough_foes():
    """Untuned bots: quick, and enough to test the rules."""
    return {s: practice.whole(arena.opponent(t, {})) for s, t in arena.TABLES.items()}


FOES = rough_foes()


def play_out(seed, rng):
    g = practice.Game(rng.choice(list(practice.LINEUPS)), seed % 6, seed)
    while g.net is None:
        limits, x = g.limits(), rng.random()
        if limits and x < .3:
            low, high = (int(y * 2) for y in limits)
            g.act(high if x < .05 else min(high, low + rng.randrange(12)))
        else:
            g.act("fold" if g.see.owed > 0 and x > .7 else "call")
    return g


@mock.patch.object(practice, "foes", lambda: FOES)
class Practice(unittest.TestCase):
    def test_every_hand_reads_back(self):
        rng = random.Random(1)
        for seed in range(1500):
            g = play_out(seed, rng)
            h = parse(g.text())
            self.assertAlmostEqual(sum(g.net), 0)
            self.assertAlmostEqual(h.result, 2 * g.net[g.hero])
            real = [(practice.SEATS[e.seat], e.verb, e.to * 2) for e in g.events]
            self.assertEqual([(e.seat, e.verb, e.to) for e in h.events], real)
            self.assertTrue(all(to is None or to * 2 == int(to * 2) for _, to in g.moves))

    def test_hidden_cards_stay_hidden(self):
        rng = random.Random(2)
        for seed in range(300):
            g = practice.Game("mixed", seed % 6, seed)
            while g.net is None:
                v = g.view()
                self.assertTrue(all(s["cards"] is None for s in v["seats"][1:]))
                self.assertEqual(len(v["board"]), [0, 3, 4, 5][g.see.street])
                self.assertNotIn("seed", json.dumps(v))
                g.act("call" if rng.random() < .8 or g.see.owed <= 0 else "fold")
            folded = [s for s in g.view()["seats"][1:] if s["folded"]]
            self.assertTrue(all(s["cards"] is None for s in folded))

    def test_illegal_actions(self):
        g = next(g for g in (practice.Game("loose", 3, s) for s in range(50)) if g.see and g.limits())
        for bad in (1, 9999, 6.5, True, "raise", None):
            with self.assertRaises(practice.Illegal):
                g.act(bad)
        self.assertEqual(g.acts, [])

    def test_grades_know_good_from_bad(self):
        def hand(hole, act, board="2c7d9hJsKd"):
            from poke.cards import parse_cards
            for seed in range(400):  # everyone folds to the button
                g = practice.Game("mixed", 3, seed)
                if g.see and [e.verb for e in g.events] == ["fold"] * 3:
                    g.deal.holes[3] = parse_cards(hole)
                    used = set(parse_cards(hole))
                    rest = [c for c in range(52) if c not in used]
                    random.Random(seed).shuffle(rest)
                    for i in (0, 1, 2, 4, 5):
                        g.deal.holes[i] = [rest.pop(), rest.pop()]
                    g.act(act)
                    while g.net is None:
                        g.act("fold" if g.see.owed > 0 else "call")
                    return practice.grade(dict(g.record(), id=str(seed)), 400)["decisions"][0]
        aces = hand("AsAh", "fold")
        self.assertGreater(aces["loss"], 1.96 * aces["se"])
        self.assertNotEqual(aces["best"][0], "fold")
        trash = hand("7c2d", "fold")
        self.assertLess(trash["loss"], 1.96 * trash["se"] + .2)

    def test_suggestions_use_only_what_you_see(self):
        def pending(seed):
            g = practice.Game("mixed", 3, seed)
            while g.see and g.see.street < 1:
                g.act("call")
            return g
        g = next(g for g in map(pending, range(100)) if g.see)
        first = practice.suggest(g.question(), 60)
        self.assertTrue(all(v.deal is None and v.luck is None for v in g.question()["views"]))
        for i in range(6):
            if i != g.hero:
                g.deal.holes[i] = [0, 1]  # the answer must not depend on the hidden cards
        g.deal.board[3:] = [2, 3]
        self.assertEqual(practice.suggest(g.question(), 60), first)
        self.assertTrue(0 <= first["win"] <= 1)

    def test_helped_hands_are_left_out(self):
        g = play_out(1, random.Random(1))
        coach = {k: .2 for k in practice.STATS}
        r = practice.report([g.record(), dict(g.record(), id="2", helped=True)], {}, coach)
        self.assertEqual((r["hands"], r["helped"]), (1, 1))

    def test_unbiased_when_options_are_equal(self):
        rng, total = random.Random(3), 0
        for _ in range(400):
            total += practice._loss([[rng.gauss(0, 10) for _ in range(4)] for _ in range(100)], 0)[0]
        self.assertLess(abs(total / 400), .25)

    def test_leaks_need_evidence(self):
        d = {"street": "flop", "owed": 6, "level": 1, "did": ["call", 0], "best": ["fold", None], "loss": 2.0, "se": .5}
        self.assertEqual(practice.leaks([{"decisions": [d]}] * 2), [])
        found = practice.leaks([{"decisions": [d]}] * 4)
        self.assertEqual((found[0]["did"], found[0]["better"], found[0]["cost"]), ("call", "fold", 200))
        self.assertEqual(practice.leaks([{"decisions": [dict(d, se=9)]}] * 4), [])

    def test_room_saves_and_reports(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(practice, "HOME", Path(home)):
            room = practice.Room()
            room.coach, room._grade = {k: .2 for k in practice.STATS}, lambda rec: None
            for _ in range(35):
                s = room.deal("mixed")
                while not s["game"]["over"]:
                    with self.assertRaises(practice.Illegal):
                        room.deal("mixed")
                    s = room.act(s["game"]["id"], s["game"]["step"], "fold" if s["game"]["turn"]["owed"] else "call")
            with self.assertRaises(practice.Illegal):
                room.act("old", 0, "call")
            self.assertEqual(len(practice._lines(practice.HOME / "hands.jsonl")), 35)
            r = room.report()
            self.assertEqual((r["hands"], r["style"][0], r["leaks"]), (35, "Tight", []))


if __name__ == "__main__":
    unittest.main()
