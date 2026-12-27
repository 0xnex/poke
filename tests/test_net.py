import base64
import hashlib
import importlib.util
import json
import random
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from poke import google, net, practice, tables, watch, web
from tests.test_practice import FOES

spec = importlib.util.spec_from_file_location("example_bot", net.EXAMPLE)
example = importlib.util.module_from_spec(spec)
spec.loader.exec_module(example)


class Site(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for where, name, value in ((tables, "HOME", Path(folder.name) / "network"), (practice, "foes", lambda: FOES)):
            patch = mock.patch.object(where, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def open(self, seconds=5, passed=True, **room):
        """Start a server. With `passed`, bots skip their test."""
        self.server = net.Server(("127.0.0.1", 0), net.Handler)
        self.server.gate = net.Gate(*[(10 ** 6, 10 ** 6, 100)] * 2)
        self.lobby = self.server.lobby = tables.Lobby(seconds, **{"delay": 0, "rest": 0, **room})
        self.table, self.room = self.lobby.tables["bots"], self.lobby.tables["mixed"]
        self.table.pause = 0
        self.passed = passed
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.server.google = net.SignIns(self.url)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.lobby.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.lobby.stop)

    def bot(self, name):
        key = tables.invite(name)
        if self.passed:
            self.lobby.passed[tables.hash_(key)] = 1
        return key

    def person(self, name):
        key = tables.link(f"for {name}").partition("/")[2]
        self.assertEqual(self.call("/api/name", {"name": name}, key)[1]["name"], name)
        return key

    def until(self, test, seconds=15):
        end = time.time() + seconds
        while not test():
            self.assertLess(time.time(), end, "timed out")
            time.sleep(.01)

    def call(self, path, body=None, key=None, **headers):
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {}), **headers}
        req = urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return r.status, json.loads(raw) if path.startswith("/api") else raw.decode()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())


class Net(Site):
    def test_a_view_hides_everything_a_player_cannot_see(self):
        """Changing every card a bot can't see must not change what it is told."""
        checked = 0
        for seed in range(150):
            def sit(chair, order, events):
                names, bot = [f"p{c}" for c in order], watch.house("loose")

                def act(v):
                    nonlocal checked
                    told = tables.view(v, names, watch.SEATS[6], events, [tables.START] * 6)
                    kept = v.deal.holes, v.deal.board, v.deal.rest, v.deal.luck
                    v.deal.holes = [h if i == v.seat else None for i, h in enumerate(kept[0])]
                    v.deal.board, v.deal.rest, v.deal.luck = kept[1][:v.street and v.street + 2], None, None
                    self.assertEqual(tables.view(v, names, watch.SEATS[6], events, [tables.START] * 6), told)
                    v.deal.holes, v.deal.board, v.deal.rest, v.deal.luck = kept
                    self.assertEqual(sum(tables.START - p["points"] for p in told["players"]), told["pot"])
                    self.assertEqual(max(p["bet"] for p in told["players"]) - told["players"][v.seat]["bet"], told["to_call"])
                    self.assertEqual(told["players"][v.seat]["points"], told["points"])
                    checked += 1
                    return bot(v)
                return act
            watch.run(tables.HOUSE, [tables.START] * 6, seed % 6, seed, sit)
        self.assertGreater(checked, 900)

    def test_two_bots_play_over_http(self):
        self.open()
        keys = [self.bot(n) for n in ("Alpha", "Beta")]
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
        self.assertEqual(tables.Table().count, self.table.count)  # scores survive a restart
        rows = [json.loads(x) for x in (tables.HOME / "hands.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows), self.table.count)
        self.assertNotIn(keys[0], "".join(p.read_text() for p in tables.HOME.rglob("*") if p.is_file()))

    def test_bad_moves_are_refused_and_slow_bots_leave(self):
        self.open(seconds=.4)
        key = self.bot("Slow one")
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
            for path in ("me", "history", "name", "join", "turn", "game", "act", "back", "leave"):
                self.assertEqual(self.call(f"/api/{path}", {}, key)[0], 401)
        for path in ("/api/hands", "/api/profile", "/api/style", "/api/play", "/api/job"):
            self.assertEqual(self.call(path)[0], 404)
        key = self.bot("Gone")
        for path in ("/api/save", "/api/solve", "/api/deal"):
            self.assertEqual(self.call(path, {"text": "x"}, key)[0], 400)
        self.assertEqual(self.call("/api/join", {}, key, Host="evil.example")[0], 403)
        self.assertEqual(self.call("/api/join", {}, key, Origin="https://evil.example")[0], 403)
        self.assertEqual(self.call("/api/join", {"x": "y" * 3000}, key)[0], 400)
        self.assertEqual(self.call("/api/join", {}, key)[0], 200)
        tables.remove("gone")
        self.assertEqual(self.call("/api/join", {}, key)[0], 401)
        self.assertIn("const NET = true;", self.call("/")[1])
        self.assertIn("def decide", self.call("/bot.py")[1])
        self.assertIn("const NET = false;", web.PAGE.read_text())

    def test_two_addresses(self):
        self.open()
        self.server.shared_as = ["a.example", "b.example:8443"]
        for host, want in (("a.example", 200), ("b.example:8443", 200), ("b.example", 403)):
            self.assertEqual(self.call("/api/mixed", Host=host, Origin=f"https://{host}")[0], want)
        self.assertEqual(self.call("/api/mixed", Host="a.example", Origin="http://a.example")[0], 403)

    def test_floods_are_limited_one_by_one(self):
        self.open()
        self.server.gate = net.Gate((5, 20, 3), (50, 60, 2))
        flood = lambda ip, n=40: [self.call("/api/mixed", **{"CF-Connecting-IP": ip})[0] for _ in range(n)].count(429)
        self.assertGreater(flood("203.0.113.5"), 10)
        self.assertEqual(flood("203.0.113.6", 5), 0)  # others aren't affected
        flood("2001:db8:1:2::1")
        self.assertGreater(flood("2001:db8:1:2:ffff::9", 5), 0)  # the same home
        key = self.person("Kim")
        self.assertEqual(self.call("/api/me", {}, key, **{"CF-Connecting-IP": "203.0.113.5"})[0], 200)  # nor are players
        self.assertEqual([self.call("/api/me", {}, "poke_guess", **{"CF-Connecting-IP": "203.0.113.7"})[0] for _ in range(40)].count(429) > 10, True)
        self.call("/api/join", {}, key)
        codes = []
        wait = [threading.Thread(target=lambda: codes.append(self.call("/api/game", {"since": -1 if i else 0, "wait": 1}, key)[0])) for i in range(8)]
        with mock.patch.object(tables.Room, "game", lambda *a: time.sleep(.5) or {}):
            for t in wait:
                t.start()
            for t in wait:
                t.join()
        self.assertEqual((codes.count(200), codes.count(429)), (2, 6))
        self.until(lambda: all(v[2] == 0 for v in self.server.gate.seen.values()))

    def test_the_server_never_runs_out_of_room(self):
        with mock.patch.object(net.Server, "ROOM", 10):
            self.open()
            place = self.server.server_address
            idle = [socket.create_connection(place) for _ in range(30)]  # connect and say nothing
            time.sleep(.3)
            self.assertLess(threading.active_count(), 30)
            for c in idle:
                c.close()
            time.sleep(.3)
            self.assertEqual(self.call("/api/mixed")[0], 200)

    def test_names(self):
        tables.invite("Rex 9")
        for bad in ("rex 9", "Our Model", "", " x", "a" * 21, "<b>", "a\n"):
            with self.assertRaises(tables.Problem):
                tables.invite(bad)

    def test_everyone_gets_a_turn_at_the_table(self):
        table = tables.Table(0, 0)
        for i in range(8):
            table.guests[str(i)] = tables.Guest(f"g{i}")
        played = set()
        for _ in range(2):
            table.seat()
            self.assertEqual((len(table.chairs), sum(c[1] == "guest" for c in table.chairs)), (6, 5))
            table.count += tables.STAY
            for who in table.seated:
                table.guests[who].sat = table.count
            played |= set(table.seated)
        self.assertEqual(len(played), 8)


    def test_new_bots_are_tested_first(self):
        self.open(seconds=.5, passed=False)
        good, bad = self.bot("Good"), self.bot("Bad")

        def play(key, move):
            self.assertTrue(self.call("/api/join", {"table": "bots"}, key)[1]["testing"])
            end = time.time() + 15
            while time.time() < end:
                code, got = self.call("/api/turn", {"wait": 2}, key)
                if code != 200 or not got["testing"]:
                    return code, got
                if got["turn"]:
                    if self.call("/api/act", {"id": got["turn"]["id"], **move(got["turn"])}, key)[0] != 200:
                        time.sleep(.05)
            self.fail("the test never ended")
        code, got = play(bad, lambda t: {"act": "raise", "to": 1})
        self.assertEqual(code, 400)
        self.assertIn("A move was refused: ", got["error"])
        code, got = play(good, lambda t: {"act": "call"})
        self.assertEqual((code, got["testing"]), (200, False))
        self.assertEqual([g.name for g in self.table.guests.values()], ["Good"])
        self.assertNotIn("Bad", self.table.scores)
        self.assertFalse(self.call("/api/join", {}, good)[1]["testing"])
        self.assertIn(tables.hash_(good), tables.Lobby().passed)  # remembered after a restart
        code, got = play(bad, lambda t: (time.sleep(.7), {"act": "call"})[1])
        self.assertIn("It was late", got["error"])

    def test_people_and_bots_play_and_never_see_hidden_cards(self):
        self.open()
        keys = {n: self.person(n) for n in ("Ann", "Bo")}
        robot = self.bot("Robo")
        self.assertEqual(self.call("/api/join", {"table": "bots"}, keys["Ann"])[0], 400)
        stop, problems, hands, turns = threading.Event(), [], {n: {} for n in keys}, {n: 0 for n in keys}

        def look(state, me=None, cards=()):
            shown = {}
            for x in state["seats"]:
                if x.get("cards"):
                    if not state["over"] or x["folded"]:
                        problems.append(("shown too early", x))
                    shown[x["name"]] = x["cards"]
            if len(shown) == 1:
                problems.append(("a winner nobody called showed cards", shown))
            if state["over"] and sum(x.get("net") or 0 for x in state["seats"]):
                problems.append("points appeared")
            if state["over"] and me in shown and shown[me] != cards:
                problems.append(("wrong cards", me))

        def human(name):
            rng, since, key = random.Random(name), 0, keys[name]
            self.call("/api/join", {}, key)
            while not stop.is_set():
                code, g = self.call("/api/game", {"since": since, "wait": 1}, key)
                if code != 200:
                    problems.append(g)
                    return
                since, state = g["version"], g["state"]
                if state:
                    look(state, name, g["cards"])
                    if g["cards"]:
                        hands[name][state["hand"]] = g["cards"]
                t = g["turn"]
                if t:
                    turns[name] += 1
                    if t["cards"] != g["cards"] or t["you"] != name:
                        problems.append("wrong cards in turn")
                    act = rng.choice(["fold", "call", "call", "call", "raise"]) if t["can_raise"] else "call"
                    self.call("/api/act", {"id": t["id"], "act": act, "to": rng.choice([t["min_raise_to"], t["max_raise_to"]])}, key)

        def machine():
            self.call("/api/join", {"table": "mixed"}, robot)
            while not stop.is_set():
                code, g = self.call("/api/turn", {"wait": 1}, robot)
                if code != 200:
                    problems.append(g)
                    return
                if g["turn"]:
                    self.call("/api/act", {"id": g["turn"]["id"], "act": "call"}, robot)

        def stranger():
            while not stop.is_set():
                g = self.call("/api/mixed")[1]
                if g["state"]:
                    look(g["state"])
                if {"cards", "turn"} & set(g):
                    problems.append("a stranger saw too much")
        threads = [threading.Thread(target=human, args=(n,)) for n in keys] + [threading.Thread(target=machine), threading.Thread(target=stranger)]
        for t in threads:
            t.start()
        self.until(lambda: self.room.count >= 60 or problems or self.room.error)
        stop.set()
        for t in threads:
            t.join(10)
        self.assertEqual((problems, self.room.error), ([], None))
        self.assertGreater(min(turns.values()), 20)
        self.assertEqual({c[0] for c in self.room.chairs} & {"Ann", "Bo", "Robo", "Our model"}, {"Ann", "Bo", "Robo", "Our model"})
        both = set(hands["Ann"]) & set(hands["Bo"])
        self.assertTrue(both and all(not set(hands["Ann"][h]) & set(hands["Bo"][h]) for h in both))
        self.lobby.stop()
        self.assertEqual(sum(s[2] for s in self.room.scores.values()), 0)
        self.assertFalse((tables.HOME / "hands.jsonl").exists())  # no shared record of folded cards
        self.check_history(keys, robot, hands)

    def check_history(self, keys, robot, hands):
        lobby = tables.Lobby()
        for key, name in [*((k, n) for n, k in keys.items()), (robot, "Robo")]:
            who = lobby.who(key)
            got, skip = [], 0
            while True:
                page = lobby.history(who, skip)
                got, skip = got + page["hands"], skip + len(page["hands"])
                if not page["more"]:
                    break
            self.assertEqual((page["name"], page["kind"]), (name, "bot" if name == "Robo" else "person"))
            self.assertEqual(len(got), page["totals"]["mixed"]["hands"])
            self.assertEqual([h["hand"] for h in got], sorted((h["hand"] for h in got), reverse=True))
            self.assertEqual(sum(p["net"] for h in got for p in h["players"] if p["name"] == name), page["totals"]["mixed"]["net"])
            for h in got:
                self.assertEqual(h["you"], name)
                for p in h["players"]:
                    self.assertEqual(p["kind"], "person" if p["name"] in keys else "bot")
                    if p["name"] == name:
                        self.assertEqual(p["cards"], hands.get(name, {}).get(h["hand"], p["cards"]))
                    elif p["cards"]:
                        self.assertTrue(p["made"] and not p["folded"])  # shown at a showdown
                    if p["folded"] and p["name"] != name:
                        self.assertIsNone(p["cards"])

    def test_people_who_leave_or_stop_answering(self):
        with mock.patch.object(tables, "AWAY", .6), mock.patch.object(tables, "HOLD", 1.5):
            self.open(think=.3)
            key = self.person("Cy")
            self.call("/api/join", {}, key)
            game = lambda since=0: self.call("/api/game", {"since": since, "wait": .1}, key)
            self.until(lambda: game()[1]["idle"])  # two late turns: sits out, and the table waits
            count = self.room.count
            time.sleep(.2)
            self.assertLessEqual(self.room.count, count + 1)
            self.assertEqual(self.call("/api/back", {}, key)[0], 200)
            self.until(lambda: game()[1]["turn"])
            self.until(lambda: not self.room.guests, 6)  # connection lost: the chair is given up
            self.assertEqual(game()[0], 400)
            self.assertIsNone(self.room.error)
            self.call("/api/join", {}, key)
            self.until(lambda: game()[1]["seated"])
            self.assertEqual(self.call("/api/leave", {}, key)[0], 200)
            self.until(lambda: not any(c[2] for c in self.room.chairs))

    def test_people_come_before_bots_and_wait_in_line(self):
        room = tables.Room()
        for i in range(3):
            room.join(f"b{i}", f"bot{i}")
        room.seat()
        self.assertEqual(sorted(c[2] for c in room.chairs if c[2]), ["b0", "b1", "b2"])
        room.join("p0", "person0", True)
        room.seat()
        chair = [c[2] for c in room.chairs].index("p0")
        room.points[chair] = 3210
        for i in range(1, 7):
            room.join(f"p{i}", f"person{i}", True)
        room.seat()
        self.assertEqual(sorted(c[2] or "" for c in room.chairs), ["", "p0", "p1", "p2", "p3", "p4"])
        self.assertEqual((room.chairs[chair][2], room.points[chair], room.chairs[0][0]), ("p0", 3210, "Our model"))
        self.assertEqual([room._line(f"p{i}") for i in range(7)], [0, 0, 0, 0, 0, 1, 2])
        room.leave("p1")
        room.seat()
        self.assertIn("p5", [c[2] for c in room.chairs])
        self.assertEqual(len({c[0] for c in room.chairs}), 6)

    def test_history_keeps_the_latest_hands(self):
        path = tables.HOME / "history" / "x.jsonl"
        for i in range(100):
            tables._append(path, {"i": i}, 200)
        hands, more = tables.recall("x", 0, 5)
        self.assertEqual(([h["i"] for h in hands], more), ([99, 98, 97, 96, 95], True))
        self.assertEqual(tables.recall("x", 5, 2)[0][0]["i"], 94)
        self.assertEqual(tables.recall("x", 1000), ([], False))
        self.assertEqual(tables.recall("nobody", 0), ([], False))
        self.assertLess(sum(p.stat().st_size for p in path.parent.iterdir()), 600)

    def test_names_and_links(self):
        self.open()
        key = self.person("Dee")
        self.assertEqual(self.call("/api/name", {"name": "Other"}, key)[0], 400)  # only once
        other = tables.link("somebody").partition("/")[2]
        self.assertEqual(self.call("/api/join", {}, other)[0], 400)  # no name yet
        for bad in ("dee", "Our model", "<img>", "", 5):
            self.assertEqual(self.call("/api/name", {"name": bad}, other)[0], 400)
        with self.assertRaises(tables.Problem):
            tables.invite("DEE")
        tables.remove("dee")
        self.assertEqual(self.call("/api/me", {}, key)[0], 401)



class Quiet(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


class Browser:
    """Keeps cookies and doesn't follow redirects."""

    def __init__(self, url):
        self.url, self.jar, self.open = url, {}, urllib.request.build_opener(Quiet).open

    def __call__(self, path, body=None, key=None):
        headers = {"Content-Type": "application/json", "Cookie": "; ".join(f"{k}={v}" for k, v in self.jar.items() if v)}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            r = self.open(urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(), headers), timeout=20)
        except urllib.error.HTTPError as e:
            r = e
        for c in r.headers.get_all("Set-Cookie") or []:
            name, _, value = c.partition(";")[0].partition("=")
            assert "HttpOnly" in c and "SameSite=Lax" in c
            self.jar[name] = value
        raw = r.read().decode()
        return r.code, json.loads(raw) if path.startswith("/api") else raw


class GoogleSignIn(Site):
    """The whole sign-in against a stand-in for Google."""

    def setUp(self):
        super().setUp()
        case = self
        self.codes, self.change = {}, {}

        class Fake(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
                asked, sub = case.codes.pop(form["code"], (None, None))
                proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).decode().rstrip("=")
                good = asked and proof == asked["code_challenge"] and form["client_secret"] == "shh" and form["redirect_uri"] == asked["redirect_uri"]
                claims = {"iss": "https://accounts.google.com", "aud": "me.apps", "sub": sub, "exp": time.time() + 600,
                          "nonce": asked and asked["nonce"], **case.change}
                body = json.dumps({"id_token": "x." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".x"}).encode()
                self.send_response(200 if good else 400)
                self.end_headers()
                self.wfile.write(body if good else b"{}")

        fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake.shutdown)
        patch = mock.patch.object(google, "TOKEN", f"http://127.0.0.1:{fake.server_address[1]}/")
        patch.start()
        self.addCleanup(patch.stop)
        self.open()

    def turn_on(self):
        path = tables.HOME.parent / "client.json"
        path.write_text(json.dumps({"web": {"client_id": "me.apps", "client_secret": "shh"}}))
        self.assertEqual(net.manage("google", str(path)), 0)

    def go(self, browser, sub, key=None):
        """Press the button and agree at Google; returns the path Google sends the browser back to."""
        code, got = browser("/api/google", {}, key)
        self.assertEqual(code, 200, got)
        asked = {k: v[0] for k, v in parse_qs(urlparse(got["url"]).query).items()}
        self.assertEqual((asked["scope"], asked["code_challenge_method"]), ("openid", "S256"))
        self.codes[f"code-{sub}"] = asked, sub
        return f"/google/callback?state={asked['state']}&code=code-{sub}"

    def sign_in(self, sub, key=None):
        browser = Browser(self.url)
        self.assertEqual(browser(self.go(browser, sub, key))[0], 303)
        return browser

    def test_sign_in_play_and_sign_out(self):
        self.assertFalse(Browser(self.url)("/api/config")[1]["google"])
        self.assertEqual(Browser(self.url)("/api/google", {})[0], 400)  # not set up
        self.turn_on()
        a = self.sign_in("111")
        self.assertEqual(a("/api/config")[1], {"google": True, "signed_in": True})
        self.assertEqual(a("/api/me", {})[1], {"kind": "person", "name": None, "table": None, "testing": False})
        self.assertEqual(a("/api/name", {"name": "Gil"})[1]["name"], "Gil")
        self.assertEqual(a("/api/join", {})[1]["table"], "mixed")
        self.until(lambda: a("/api/game", {"since": 0, "wait": 1})[1]["turn"])
        self.assertEqual(self.sign_in("111")("/api/me", {})[1]["name"], "Gil")  # the same account elsewhere
        self.assertIsNone(self.sign_in("222")("/api/me", {})[1]["name"])  # another account is another player
        with mock.patch.object(self.server, "lobby", tables.Lobby()):
            self.assertEqual(a("/api/me", {})[1]["name"], "Gil")  # still signed in after a restart
        old = dict(a.jar)
        a("/api/signout", {})
        self.assertEqual(a("/api/me", {})[0], 401)
        a.jar = old
        self.assertEqual(a("/api/me", {})[0], 401)  # the old cookie is dead, not only deleted
        saved = "".join(p.read_text() for p in tables.HOME.rglob("*") if p.is_file())
        self.assertFalse(any(x in saved for x in old.values() if x))

    def test_a_link_and_google_are_the_same_player(self):
        self.turn_on()
        key = self.person("Hal")
        a = self.sign_in("333", key)
        self.assertEqual(a("/api/me", {})[1]["name"], "Hal")
        self.assertEqual(self.call("/api/me", {}, key)[1]["name"], "Hal")  # the link still works
        self.assertIsNone(self.sign_in("444", key)("/api/me", {})[1]["name"])  # a second account can't take it over
        robot = self.bot("Hex")
        self.assertIsNone(self.sign_in("555", robot)("/api/me", {})[1]["name"])  # nor a bot

    def test_removed_players_stay_out(self):
        self.turn_on()
        a = self.sign_in("666")
        a("/api/name", {"name": "Ike"})
        tables.remove("ike")
        self.assertEqual(a("/api/me", {})[0], 401)
        b = Browser(self.url)
        code, page = b(self.go(b, "666"))
        self.assertEqual(code, 400)
        self.assertIn("has removed this account", page)

    def test_forged_and_reused_sign_ins(self):
        self.turn_on()
        a, b = Browser(self.url), Browser(self.url)
        back = self.go(a, "777")
        self.assertEqual(b(back)[0], 400)  # finished in another browser
        self.assertEqual(a(back.replace("state=", "state=x"))[0], 400)
        self.assertEqual(a(back)[0], 400)  # one try each
        back = self.go(a, "777")
        self.assertEqual(a(back)[0], 303)
        self.assertEqual(a(back)[0], 400)  # used twice
        self.assertEqual(a("/google/callback?error=access_denied")[0], 400)
        for change in ({"aud": "someone.else"}, {"iss": "https://evil.example"}, {"nonce": "x"}, {"exp": time.time() - 5}, {"sub": ""}):
            c, self.change = Browser(self.url), change
            self.assertEqual(c(self.go(c, "888"))[0], 400, change)
            self.assertFalse(c("/api/config")[1]["signed_in"])
        self.assertIn("__Host-", net.SignIns("https://a.example:8443").session)
        self.assertIn("; Secure", net.SignIns("https://a.example:8443").cookie("x", "y", 1))


if __name__ == "__main__":
    unittest.main()
