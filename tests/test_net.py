import importlib.util
import json
import random
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from poke import arena, net, practice, watch, web
from tests.test_practice import FOES

spec = importlib.util.spec_from_file_location("example_bot", net.EXAMPLE)
example = importlib.util.module_from_spec(spec)
spec.loader.exec_module(example)


class Net(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for where, name, value in ((net, "HOME", Path(folder.name) / "network"), (practice, "foes", lambda: FOES)):
            patch = mock.patch.object(where, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def open(self, seconds=5):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), net.Handler)
        self.server.daemon_threads = True
        self.table = self.server.table = net.Table(seconds, 0)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.table.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.table.stop)

    def call(self, path, body=None, key=None, **headers):
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {}), **headers}
        req = urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return r.status, json.loads(raw) if path.startswith("/api") else raw.decode()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_a_view_hides_everything_a_player_cannot_see(self):
        """Changing every card a bot can't see must not change what it is told."""
        checked = 0
        for seed in range(150):
            def sit(chair, order, events):
                names, bot = [f"p{c}" for c in order], watch.house("loose")

                def act(v):
                    nonlocal checked
                    told = net.view(v, names, watch.SEATS[6], events)
                    kept = v.deal.holes, v.deal.board, v.deal.rest, v.deal.luck
                    v.deal.holes = [h if i == v.seat else None for i, h in enumerate(kept[0])]
                    v.deal.board, v.deal.rest, v.deal.luck = kept[1][:v.street and v.street + 2], None, None
                    self.assertEqual(net.view(v, names, watch.SEATS[6], events), told)
                    v.deal.holes, v.deal.board, v.deal.rest, v.deal.luck = kept
                    self.assertEqual(sum(net.START - p["points"] for p in told["players"]), told["pot"])
                    self.assertEqual(max(p["bet"] for p in told["players"]) - told["players"][v.seat]["bet"], told["to_call"])
                    self.assertEqual(told["players"][v.seat]["points"], told["points"])
                    checked += 1
                    return bot(v)
                return act
            watch.run(net.HOUSE, [net.START] * 6, seed % 6, seed, sit)
        self.assertGreater(checked, 900)

    def test_two_bots_play_over_http(self):
        self.open()
        keys = [net.invite(n) for n in ("Alpha", "Beta")]
        stop, problems, moves = threading.Event(), [], [0, 0]

        def run(i):
            rng = random.Random(i)
            self.call("/api/join", {}, keys[i])
            while not stop.is_set():
                code, got = self.call("/api/turn", {"wait": 1}, keys[i])
                if code != 200:
                    problems.append(got)
                    return
                t = got["turn"]
                if t:
                    move = example.decide(t) if i else rng.choice(["fold", "call", "call", ("raise", rng.choice([t["min_raise_to"], t["max_raise_to"]]))])
                    act, to = (move, None) if isinstance(move, str) else move if t["can_raise"] else ("call", None)
                    code, got = self.call("/api/act", {"id": t["id"], "act": act, "to": to}, keys[i])
                    moves[i] += 1
                    if code != 200:
                        problems.append(got)
        threads = [threading.Thread(target=run, args=(i,)) for i in (0, 1)]
        for t in threads:
            t.start()
        end = time.time() + 20
        while self.table.count < 60 and time.time() < end:
            time.sleep(.05)
        stop.set()
        for t in threads:
            t.join(10)
        self.assertEqual((problems, self.table.error), ([], None))
        self.assertGreaterEqual(self.table.count, 60)
        self.assertGreater(min(moves), 30)
        live = self.call("/api/live?after=0")[1]
        self.assertEqual({s["name"] for s in live["hand"]["seats"]} & {"Alpha", "Beta", "Our model"}, {"Alpha", "Beta", "Our model"})
        self.table.stop()
        self.assertEqual(sum(s[2] for s in self.table.scores.values()), 0)  # points won are points lost
        self.assertEqual(net.Table().count, self.table.count)  # scores survive a restart
        rows = [json.loads(x) for x in (net.HOME / "hands.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows), self.table.count)
        self.assertNotIn(keys[0], "".join(p.read_text() for p in net.HOME.iterdir()))

    def test_bad_moves_are_refused_and_slow_bots_leave(self):
        self.open(seconds=.4)
        key = net.invite("Slow one")
        self.assertEqual(self.call("/api/turn", {}, key)[0], 400)  # not joined yet
        self.call("/api/join", {}, key)
        t = None
        while not t:
            t = self.call("/api/turn", {"wait": 5}, key)[1]["turn"]
        for body in ({"act": "jump"}, {"act": "raise"}, {"act": "raise", "to": t["max_raise_to"] + 1}, {"act": "raise", "to": 40.5},
                     {"act": "raise", "to": True}, {"act": "call", "id": "x"}, {"act": ["fold"]}, *([{"act": "check"}] if t["to_call"] else [])):
            self.assertEqual(self.call("/api/act", {"id": t["id"], **body}, key)[0], 400, body)
        end = time.time() + 10
        while self.table.guests and time.time() < end:
            time.sleep(.05)
        self.assertEqual((self.table.guests, self.table.error), ({}, None))
        self.assertIn("Join first", self.call("/api/turn", {}, key)[1]["error"])

    def test_strangers_and_other_pages(self):
        self.open()
        for key in (None, "poke_wrong"):
            for path in ("join", "turn", "act", "leave"):
                self.assertEqual(self.call(f"/api/{path}", {}, key)[0], 401)
        for path in ("/api/hands", "/api/profile", "/api/style", "/api/play", "/api/job"):
            self.assertEqual(self.call(path)[0], 404)
        key = net.invite("Gone")
        for path in ("/api/save", "/api/solve", "/api/deal"):
            self.assertEqual(self.call(path, {"text": "x"}, key)[0], 400)
        self.assertEqual(self.call("/api/join", {}, key, Host="evil.example")[0], 403)
        self.assertEqual(self.call("/api/join", {}, key, Origin="https://evil.example")[0], 403)
        self.assertEqual(self.call("/api/join", {"x": "y" * 3000}, key)[0], 400)
        self.assertEqual(self.call("/api/join", {}, key)[0], 200)
        net.remove("gone")
        self.assertEqual(self.call("/api/join", {}, key)[0], 401)
        self.assertIn("const NET = true;", self.call("/")[1])
        self.assertIn("def decide", self.call("/bot.py")[1])
        self.assertIn("const NET = false;", web.PAGE.read_text())

    def test_names(self):
        net.invite("Rex 9")
        for bad in ("rex 9", "Our Model", "", " x", "a" * 21, "<b>", "a\n"):
            with self.assertRaises(ValueError):
                net.invite(bad)

    def test_everyone_gets_a_turn_at_the_table(self):
        table = net.Table(0, 0)
        for i in range(8):
            table.guests[str(i)] = net.Guest(f"g{i}")
        played = set()
        for _ in range(2):
            table.seat()
            self.assertEqual((len(table.chairs), sum(c[1] == "guest" for c in table.chairs)), (6, 5))
            table.count += net.STAY
            for who in table.seated:
                table.guests[who].sat = table.count
            played |= set(table.seated)
        self.assertEqual(len(played), 8)


if __name__ == "__main__":
    unittest.main()
