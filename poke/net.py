"""A table that other people's bots can join over HTTP.  See docs/network.md

Everyone starts every hand with 2,000 points, so bots can come and go and scores stay comparable. The server
deals, checks every move and tells a bot only what a player may know. Empty chairs are filled by our own bots.
"""
import hashlib
import json
import os
import re
import secrets
import signal
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import arena, practice, watch, web
from .cards import show

HOME = Path(__file__).resolve().parent.parent / "network"
EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "bot.py"
START, BIG = watch.START, watch.BIG
HOUSE = watch.CHAIRS  # our model always plays; the others fill what guests leave empty
SECONDS, LATE, GONE, STAY = 5, 3, 60, 60  # per decision; late in a row; silent before leaving; hands per seating
LOG = 50_000_000  # bytes of finished hands kept per file; there are at most two files
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,19}")


class Refused(Exception):
    """The key is missing or wrong."""


class Stopped(Exception):
    pass


def _write(path, data):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f)
    tmp.replace(path)


def _read(path):
    return json.loads(path.read_text()) if path.exists() else {}


# ---------------------------------------------------------------- who may join

def _hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def invite(name):
    """Allow one bot; returns its key. Only a hash of the key is kept."""
    bots = _read(HOME / "bots.json")
    if not NAME.fullmatch(name):
        raise ValueError("Use up to 20 letters, digits, spaces, - or _, starting with a letter or digit.")
    if name.lower() in [b.lower() for b in bots.values()] + [n.lower() for n, _ in HOUSE]:
        raise ValueError("That name is taken.")
    key = "poke_" + secrets.token_urlsafe(24)
    _write(HOME / "bots.json", {**bots, _hash(key): name})
    return key


def remove(name):
    bots = _read(HOME / "bots.json")
    left = {k: n for k, n in bots.items() if n.lower() != name.lower()}
    if left == bots:
        raise ValueError("There is no bot with that name.")
    _write(HOME / "bots.json", left)


def manage(do, name):
    try:
        if do == "invite":
            print(f"Key for {name}: {invite(name)}\nSend it privately. It can't be shown again.")
        elif do == "remove":
            remove(name)
            print(f"{name} can't join any more. Its past results stay on the leaderboard.")
        else:
            print("\n".join(sorted(_read(HOME / "bots.json").values())) or "No bots have been invited.")
    except ValueError as e:
        print(e)
        return 1
    return 0


# ---------------------------------------------------------------- the table

class Guest:
    def __init__(self, name):
        self.name, self.turn, self.answer, self.late, self.poll, self.sat = name, None, None, 0, 0, 0
        self.seen, self.last, self.total = time.monotonic(), None, 0


def view(v, names, positions, events):
    """What the bot to act may know, in points. Built field by field, so nothing hidden slips in."""
    bets, left, folded, street, moves = [0] * v.n, [START] * v.n, set(), "preflop", []
    for i, blind in ((v.n - 2, BIG // 2), (v.n - 1, BIG)):
        bets[i], left[i] = blind, START - blind
    for e in events:
        if e.street != street:
            street, bets = e.street, [0] * v.n
        add = round(e.add * BIG)
        bets[e.seat] += add
        left[e.seat] -= add
        if e.verb == "fold":
            folded.add(e.seat)
        moves.append({"street": e.street, "name": names[e.seat], "act": e.verb, "add": add, "total": bets[e.seat]})
    if street != arena.STREETS[v.street]:
        bets = [0] * v.n
    points = lambda x: round(x * BIG)
    most = points(v.inn + v.left)
    return {"street": arena.STREETS[v.street], "cards": show(v.deal.holes[v.seat]).split(),
            "board": show(v.deal.board[:v.street and v.street + 2]).split(), "pot": points(v.pot), "to_call": points(v.owed),
            "can_raise": bool(v.others and v.level < 4 and v.left > v.owed), "min_raise_to": min(points(v.current + v.step), most),
            "max_raise_to": most, "you": names[v.seat], "position": positions[v.seat], "points": points(v.left), "big_blind": BIG,
            "players": [{"name": names[i], "position": positions[i], "points": left[i], "bet": bets[i], "folded": i in folded}
                        for i in range(v.n)], "moves": moves}


class Table:
    def __init__(self, seconds=SECONDS, pause=.05):
        self.cond, self.seconds, self.pause = threading.Condition(), seconds, pause
        self.guests, self.keys, self.stamp = {}, {}, None  # joined bots by key hash; everyone invited
        self.scores = _read(HOME / "results.json")  # name: [style, hands, points, points squared]
        self.count, self.shown, self.error = sum(s[1] for s in self.scores.values() if s[0] == "model"), None, None
        self.chairs, self.seated, self.button, self.stopping, self.saved = [], [], 0, False, 0.0
        self.thread = threading.Thread(target=self.loop, daemon=True)

    # ---- called by web requests

    def who(self, key):
        path = HOME / "bots.json"
        stamp = path.stat().st_mtime_ns if path.exists() else None
        if stamp != self.stamp:
            self.keys, self.stamp = _read(path), stamp
        found = _hash(key)
        if found not in self.keys:
            raise Refused
        return found

    def join(self, who):
        with self.cond:
            if who not in self.guests:
                self.guests[who] = Guest(self.keys[who])
                self.cond.notify_all()
            return {"name": self.guests[who].name, "seconds": self.seconds}

    def leave(self, who):
        with self.cond:
            self.guests.pop(who, None)
            self.cond.notify_all()
            return {"ok": True}

    def _guest(self, who):
        guest = self.guests.get(who)
        if not guest:
            raise web.Problem("Your bot isn't at the table. Join first.")
        guest.seen = time.monotonic()
        return guest

    def turn(self, who, wait):
        """Wait until it's this bot's turn. A newer request from the same bot replaces an older one."""
        if type(wait) not in (int, float) or not 0 <= wait <= 20:
            raise web.Problem("wait must be from 0 to 20 seconds.")
        with self.cond:
            guest = self._guest(who)
            guest.poll += 1
            mine = guest.poll
            self.cond.notify_all()
            self.cond.wait_for(lambda: guest.turn or guest.poll != mine or self.guests.get(who) is not guest or self.stopping, wait)
            if self.guests.get(who) is guest:
                guest.seen = time.monotonic()
            return {"turn": guest.turn if guest.poll == mine else None, "last": guest.last}

    def act(self, who, turn, act, to=None):
        with self.cond:
            guest = self._guest(who)
            t = guest.turn
            if not t or turn != t["id"]:
                raise web.Problem("That turn is over.")
            if act == "raise":
                if not t["can_raise"]:
                    raise web.Problem("You can't raise here. Call or fold.")
                if type(to) is not int or not t["min_raise_to"] <= to <= t["max_raise_to"]:
                    raise web.Problem(f"Raise to a whole number from {t['min_raise_to']} to {t['max_raise_to']}.")
            elif act not in ("fold", "call", "check"):
                raise web.Problem("act must be fold, call or raise.")
            elif act == "check" and t["to_call"]:
                raise web.Problem(f"You can't check: there are {t['to_call']} points to call.")
            guest.answer, guest.turn = (None if act == "fold" else to / BIG if act == "raise" else 0,), None
            self.cond.notify_all()
            return {"ok": True}

    def live(self, after):
        with self.cond:
            shown = self.shown if self.shown and after >= 0 and self.shown["id"] != after else None
            rows = []
            for name, (style, n, total, squares) in self.scores.items():
                rate, margin = arena._rate(total, squares, n)
                rows.append({"name": name, "style": style, "hands": n, "net": total, "rate": rate, "margin": margin})
            return {"hand": shown, "guests": [g.name for g in self.guests.values()], "error": self.error,
                    "leaders": sorted(rows, key=lambda r: (r["hands"] < 1000, -r["rate"]))}

    # ---- the thread that plays

    def ask(self, who, guest, seen):
        """The guest's move in big blinds. A late bot checks, or folds to a bet."""
        with self.cond:
            if self.guests.get(who) is not guest:
                return None
            guest.answer, guest.turn = None, {"id": secrets.token_hex(8), "seconds": self.seconds, **seen}
            self.cond.notify_all()
            self.cond.wait_for(lambda: guest.answer or self.guests.get(who) is not guest or self.stopping, self.seconds)
            guest.turn = None
            if self.stopping:
                raise Stopped
            if guest.answer:
                guest.late = 0
                return guest.answer[0]
            guest.late += 1
            if guest.late >= LATE and self.guests.get(who) is guest:
                del self.guests[who]
            return None

    def seat(self):
        """[(name, style, key or None)]: our model, up to five guests who waited longest, then our other bots."""
        waiting = sorted(self.guests.items(), key=lambda g: g[1].sat)[:len(HOUSE) - 1]
        chairs = [(*HOUSE[0], None)] + [(g.name, "guest", who) for who, g in waiting]
        chairs += [(*h, None) for h in HOUSE[1:len(HOUSE) + 1 - len(chairs)]]
        secrets.SystemRandom().shuffle(chairs)
        self.chairs, self.seated = chairs, [who for who, _ in waiting]
        self.until = self.count + STAY

    def play(self):
        with self.cond:
            now = time.monotonic()
            for who in [w for w, g in self.guests.items() if now - g.seen > GONE or w not in self.keys]:
                del self.guests[who]
            if not self.guests:
                return
            if not self.chairs or self.count >= self.until or any(w not in self.guests for w in self.seated) or (
                    len(self.seated) < min(len(self.guests), len(HOUSE) - 1)):
                self.seat()
            chairs, guests = self.chairs, {w: self.guests[w] for w in self.seated}
            for g in guests.values():
                g.sat = self.count + 1

        def sit(chair, order, events):
            _, style, who = chairs[chair]
            if style != "guest":
                return watch.house(style)
            names, positions = [chairs[c][0] for c in order], watch.SEATS[len(order)]
            return lambda v: self.ask(who, guests[who], view(v, names, positions, events))

        done = watch.run([c[:2] for c in chairs], [START] * len(chairs), self.button, None, sit)
        net = done["frames"][-1]["net"]
        self.button = done["next"]
        with self.cond:
            self.count += 1
            self.shown = {"id": self.count, **done}
            for (name, style, who), x in zip(chairs, net):
                s = self.scores.setdefault(name, [style, 0, 0, 0])
                s[1], s[2], s[3] = s[1] + 1, s[2] + x, s[3] + x * x
                if who:
                    g = guests[who]
                    g.total += x
                    g.last = {"hand": self.count, "net": x, "total": g.total}  # since it joined
        self.log(done, net)

    def log(self, done, net):
        """Keep finished hands, for study and training."""
        HOME.mkdir(mode=0o700, exist_ok=True)
        path = HOME / "hands.jsonl"
        if path.exists() and path.stat().st_size > LOG:
            path.replace(HOME / "hands-older.jsonl")
        row = {"id": self.count, "time": int(time.time()), "button": done["button"], "board": done["frames"][-1]["board"],
               "seats": [[s["name"], s["style"], s["pos"], s["cards"]] for s in done["seats"]], "net": net,
               "moves": [[f["street"], f["actor"], f["verb"], f["amount"]] for f in done["frames"] if "actor" in f]}
        with open(path, "a") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")

    def save(self):
        with self.cond:
            scores, self.saved = {k: list(v) for k, v in self.scores.items()}, time.monotonic()
        if scores:
            _write(HOME / "results.json", scores)

    def loop(self):
        while not self.stopping:
            try:
                with self.cond:
                    if not self.guests:
                        self.cond.wait(1)
                self.play()
                if time.monotonic() - self.saved > 10:
                    self.save()
            except Stopped:
                break
            except Exception as e:  # one bad hand shouldn't end the table
                self.error = f"{type(e).__name__}: {e}"
                print(f"A hand failed and wasn't counted. {self.error}", flush=True)
                time.sleep(1)
            time.sleep(self.pause)

    def stop(self):
        with self.cond:
            self.stopping = True
            self.cond.notify_all()
        if self.thread.is_alive():
            self.thread.join(5)
        self.save()


# ---------------------------------------------------------------- the web server

class Handler(web.Handler):
    """Only the table: none of the pages or hands of `poke web` can be reached from here."""
    timeout = 30

    def do_GET(self):
        url = urlparse(self.path)
        if not self.ours():
            self.reply({"error": "Refused."}, 403)
        elif url.path == "/":
            page = web.PAGE.read_text()
            self.reply(page.replace("const NET = false;", "const NET = true;").encode(), kind="text/html")
        elif url.path == "/bot.py":
            self.reply(EXAMPLE.read_bytes(), kind="text/x-python")
        elif url.path == "/api/live":
            self.handle_with(lambda: self.server.table.live(int(parse_qs(url.query).get("after", ["0"])[0])))
        else:
            self.reply({"error": "Not found."}, 404)

    def do_POST(self):
        size = self.headers.get("Content-Length") or ""
        if self.headers.get_content_type() != "application/json" or not size.isdecimal() or not 0 < int(size) <= 2000:
            self.close_connection = True
            self.reply({"error": "Send a small JSON request."}, 400)
            return
        raw, table = self.rfile.read(int(size)), self.server.table
        kind, _, key = (self.headers.get("Authorization") or "").partition(" ")

        def work():
            body = json.loads(raw)
            if type(body) is not dict:
                raise ValueError("not an object")
            who = table.who(key.strip() if kind == "Bearer" else "")
            if self.path == "/api/join":
                return table.join(who)
            if self.path == "/api/turn":
                return table.turn(who, body.get("wait", 20))
            if self.path == "/api/act":
                return table.act(who, body["id"], body["act"], body.get("to"))
            if self.path == "/api/leave":
                return table.leave(who)
            raise web.Problem("Not found.")

        try:
            self.handle_with(work)
        except Refused:
            self.reply({"error": "That key isn't valid."}, 401)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the bot hung up while waiting


def serve(port, shared_as=None):
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        print(f"Port {port} is in use. Try: python3 -m poke net --port {port + 1}")
        return 1
    print("Getting the bots ready...", flush=True)
    practice.foes()
    server.daemon_threads, server.shared_as, server.table = True, shared_as, Table()
    server.table.thread.start()

    def quit_(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, quit_)  # so scores are saved however it is stopped
    print(f"The bot table is at http://127.0.0.1:{port}\nPress Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        server.table.stop()
    return 0
