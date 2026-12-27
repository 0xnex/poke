"""The tables of `poke net`: who may join, the seats, and the games.  See docs/network.md

A table tells each guest only what a player may know, checks every move, and fills empty chairs with our bots.
"""
import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import arena, watch
from .cards import show

HOME = Path(__file__).resolve().parent.parent / "network"
START, BIG = watch.START, watch.BIG
HOUSE = watch.CHAIRS  # our model always plays; the others fill what guests leave empty
SECONDS, LATE, GONE, STAY = 5, 3, 60, 60  # bots: per decision; late in a row; silent before leaving; hands per seating
THINK, AWAY, HOLD = 30, 12, 120  # people: per decision; silent before they count as away; how long the seat is kept
STAYS = 30 * 86400  # seconds a Google sign-in lasts
TEST = 20  # hands a new bot plays first
LOG = 50_000_000  # bytes of finished bot hands kept per file; there are at most two files
PAST = 5_000_000  # the same for each guest's own history
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,19}")


class Problem(Exception):
    """Shown to the user as is."""


class Refused(Exception):
    """The key is missing or wrong."""


class Stopped(Exception):
    pass


def write(path, data):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f)
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


# ---------------------------------------------------------------- who may join

def hash_(key):
    return hashlib.sha256(key.encode()).hexdigest()


def check_name(name):
    if not NAME.fullmatch(name):
        raise Problem("Use up to 20 letters, digits, spaces, - or _, starting with a letter or digit.")
    invited = {*read(HOME / "links.json"), *read(HOME / "google.json").values()}
    people = [n for k, n in read(HOME / "names.json").items() if k in invited]
    taken = [*read(HOME / "bots.json").values(), *people, *(n for n, _ in HOUSE)]
    if name.lower() in [t.lower() for t in taken]:
        raise Problem("That name is taken.")


def _new_key(file, value):
    key = "poke_" + secrets.token_urlsafe(24)
    write(HOME / file, {**read(HOME / file), hash_(key): value})
    return key


def invite(name):
    """Allow one bot; returns its key. Only a hash of the key is kept."""
    check_name(name)
    return _new_key("bots.json", name)


def link(note):
    """Allow one person; returns the end of their invite link. `note` only helps you remember who it is for."""
    if not 0 < len(note) <= 40 or not note.isprintable():
        raise Problem("Use a note of up to 40 characters.")
    if note.lower() in [n.lower() for n in read(HOME / "links.json").values()]:
        raise Problem("You already have a link with that note.")
    return "#play/" + _new_key("links.json", note)


def remove(name):
    """Take back a bot's key or a person's link, by bot name, note or chosen name."""
    names, found, gone = read(HOME / "names.json"), False, set()
    for file in ("bots.json", "links.json"):
        kept = read(HOME / file)
        left = {k: n for k, n in kept.items() if name.lower() not in (n.lower(), names.get(k, "").lower())}
        if left != kept:
            found, gone = True, gone | (set(kept) - set(left))
            write(HOME / file, left)
    accounts = read(HOME / "google.json")
    gone |= {k for k in accounts.values() if k and names.get(k, "").lower() == name.lower()}
    if gone & set(accounts.values()):
        found = True
        write(HOME / "google.json", {g: None if k in gone else k for g, k in accounts.items()})  # None: may not return
    if not found:
        raise Problem("Nobody with that name was invited.")


# ---------------------------------------------------------------- history

def _append(path, row, limit):
    """Add a line; a full file becomes the older one, replacing the one before it."""
    for folder in (HOME, path.parent):
        folder.mkdir(mode=0o700, exist_ok=True)
    if path.exists() and path.stat().st_size > limit:
        path.replace(path.with_name(f"{path.stem}-older.jsonl"))
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
        f.write(json.dumps(row, separators=(",", ":")) + "\n")


def kind(style):
    return "person" if style == "person" else "bot"


def remember(table, number, chairs, done, everything):
    """Save the hand for each guest who played it, with only the cards that guest was shown."""
    end, now = done["frames"][-1], int(time.time())
    playing = [i for i, s in enumerate(done["seats"]) if s["playing"]]
    moves = [[f["street"], chairs[f["actor"]][0], f["verb"], f["bets"][f["actor"]] if f["verb"] in ("bet", "raise") else f["amount"]]
             for f in done["frames"] if "actor" in f]
    for me in playing:
        who = chairs[me][2]
        if who:
            players = [{"name": chairs[i][0], "kind": kind(chairs[i][1]), "guest": bool(chairs[i][2]), "position": done["seats"][i]["pos"],
                        "net": end["net"][i], "folded": i in end["folded"], "made": done["made"].get(i),
                        "cards": done["seats"][i]["cards"] if i == me or everything or i in done["made"] else None} for i in playing]
            _append(HOME / "history" / f"{who}.jsonl", {"table": table, "hand": number, "time": now, "you": chairs[me][0],
                                                        "board": end["board"], "pot": end["pot"], "players": players, "moves": moves}, PAST)


def recall(who, skip, count=25):
    """([hands, newest first], whether there are more)"""
    lines = []
    for name in (f"{who}-older.jsonl", f"{who}.jsonl"):
        path = HOME / "history" / name
        if path.exists():
            lines += path.read_text().splitlines()
    end = max(0, len(lines) - skip)
    start = max(0, end - count)
    return [json.loads(x) for x in reversed(lines[start:end])], start > 0


# ---------------------------------------------------------------- the table

class Guest:
    """A person or a bot at a table."""

    def __init__(self, name, person=False):
        self.name, self.person, self.turn, self.answer, self.poll, self.sat = name, person, None, None, 0, 0
        self.late, self.lates, self.refused = 0, 0, []  # late in a row, late in all, moves that weren't allowed
        self.seen, self.last, self.total = time.monotonic(), None, 0
        self.cards, self.idle, self.out_since, self.ends = [], False, None, 0.0  # used at the mixed table

    def connected(self):
        return time.monotonic() - self.seen < AWAY


def view(v, names, positions, events, starts):
    """What the bot to act may know, in points. Built field by field, so nothing hidden slips in."""
    bets, left, folded, street, moves = [0] * v.n, list(starts), set(), "preflop", []
    for i, blind in ((v.n - 2, BIG // 2), (v.n - 1, BIG)):
        bets[i] = min(blind, starts[i])
        left[i] -= bets[i]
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
    """The bot table, and what every table has in common."""
    FILE, KEEP = "results.json", True

    def __init__(self, seconds=SECONDS, pause=.05, allowed=lambda who: True):
        self.cond, self.seconds, self.pause, self.allowed = threading.Condition(), seconds, pause, allowed
        self.guests = {}  # by key hash, in the order they joined
        self.scores = read(HOME / self.FILE) if self.KEEP else {}  # name: [style, hands, points, points squared]
        self.count, self.shown, self.error = sum(s[1] for s in self.scores.values() if s[0] == "model"), None, None
        self.chairs, self.seated, self.button, self.stopping, self.saved = [], [], 0, False, 0.0
        self.thread = threading.Thread(target=self.loop, daemon=True)

    # ---- called by web requests

    def join(self, who, name, person=False):
        with self.cond:
            if who not in self.guests:
                self.guests[who] = Guest(name, person)
                self.changed()

    def leave(self, who):
        with self.cond:
            self.guests.pop(who, None)
            self.changed()

    def changed(self):
        self.cond.notify_all()

    def _guest(self, who):
        guest = self.guests.get(who)
        if not guest:
            raise Problem("You aren't at the table. Join first.")
        guest.seen = time.monotonic()
        return guest

    def turn(self, who, wait):
        """Wait until it's this bot's turn. A newer request from the same bot replaces an older one."""
        if type(wait) not in (int, float) or not 0 <= wait <= 20:
            raise Problem("wait must be from 0 to 20 seconds.")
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
                raise Problem("That turn is over.")
            wrong = None
            if act == "raise":
                if not t["can_raise"]:
                    wrong = "You can't raise here. Call or fold."
                elif type(to) is not int or not t["min_raise_to"] <= to <= t["max_raise_to"]:
                    wrong = f"Raise to a whole number from {t['min_raise_to']} to {t['max_raise_to']}."
            elif act not in ("fold", "call", "check"):
                wrong = "act must be fold, call or raise."
            elif act == "check" and t["to_call"]:
                wrong = f"You can't check: there are {t['to_call']} points to call."
            if wrong:
                guest.refused = [*guest.refused, wrong][-3:]
                raise Problem(wrong)
            guest.answer, guest.turn = (None if act == "fold" else to / BIG if act == "raise" else 0,), None
            self.changed()
            return {"ok": True}

    def live(self, after):
        with self.cond:
            shown = self.shown if self.shown and after >= 0 and self.shown["id"] != after else None
            rows = []
            for name, (style, n, total, squares) in self.scores.items():
                rate, margin = arena._rate(total, squares, n)
                rows.append({"name": name, "style": style, "kind": kind(style), "hands": n, "net": total, "rate": rate, "margin": margin})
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
            guest.late, guest.lates = guest.late + 1, guest.lates + 1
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
            for who in [w for w, g in self.guests.items() if now - g.seen > GONE or not self.allowed(w)]:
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
            return lambda v: self.ask(who, guests[who], view(v, names, positions, events, [START] * v.n))

        done = watch.run([c[:2] for c in chairs], [START] * len(chairs), self.button, None, sit)
        net = done["frames"][-1]["net"]
        self.button = done["next"]
        with self.cond:
            self.count += 1
            self.shown = {"id": self.count, **done}
            self.score(chairs, net, guests)
        self.log(done, net)
        if self.KEEP:
            remember("bots", self.count, chairs, done, True)

    def score(self, chairs, net, guests):
        for (name, style, who), x in zip(chairs, net):
            s = self.scores.setdefault(name, [style, 0, 0, 0])
            s[1], s[2], s[3] = s[1] + 1, s[2] + x, s[3] + x * x
            if who:
                g = guests[who]
                g.total += x
                g.last = {"hand": self.count, "net": x, "total": g.total}  # since it joined

    def log(self, done, net):
        """Keep finished hands, for study and training."""
        row = {"id": self.count, "time": int(time.time()), "button": done["button"], "board": done["frames"][-1]["board"],
               "seats": [[s["name"], s["style"], s["pos"], s["cards"]] for s in done["seats"]], "net": net,
               "moves": [[f["street"], f["actor"], f["verb"], f["amount"]] for f in done["frames"] if "actor" in f]}
        _append(HOME / "hands.jsonl", row, LOG)

    def save(self):
        with self.cond:
            scores, self.saved = {k: list(v) for k, v in self.scores.items()}, time.monotonic()
        if scores and self.KEEP:
            write(HOME / self.FILE, scores)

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

class Trial(Table):
    """Twenty private hands a new bot must play cleanly before it can join a real table."""
    KEEP = False

    def __init__(self, seconds, done):
        super().__init__(seconds, 0)
        self.done, self.guest = done, None

    def log(self, *_):
        pass

    def loop(self):
        who, self.guest = next(iter(self.guests.items()))
        while self.count < TEST and self.guests and not self.stopping and not self.error:
            try:
                self.play()
            except Stopped:
                return
            except Exception as e:  # reported to the bot's owner below
                self.error = f"{type(e).__name__}: {e}"
        g = self.guest
        why = (f"The table had a problem: {self.error}" if self.error else
               f"A move was refused: {g.refused[-1]}" if g.refused else
               f"It was late {g.lates} times. Each move has {self.seconds} seconds." if g.lates > 1 else
               "It stopped before the test was over." if self.count < TEST else None)
        self.done(who, self, why)
        self.leave(who)


class Room(Table):
    """The mixed table. People keep their chair and points; bots fill in. Folded cards are never shown."""
    FILE = "people.json"

    def __init__(self, seconds=SECONDS, think=THINK, delay=.8, rest=5, allowed=lambda who: True):
        super().__init__(seconds, 0, allowed)
        self.think, self.delay, self.rest = think, delay, rest
        self.chairs, self.points, self.state, self.version = [(*h, None) for h in HOUSE], [START] * len(HOUSE), None, 1

    def log(self, *_):
        pass  # nobody's folded cards go into a shared file

    def changed(self):
        self.version += 1
        self.cond.notify_all()

    # ---- called by web requests

    def back(self, who):
        with self.cond:
            guest = self._guest(who)
            guest.idle, guest.late = False, 0
            self.changed()
            return {"ok": True}

    def _line(self, who):
        """Place in the waiting line, 0 when seated or about to be."""
        people = [w for w, g in self.guests.items() if g.person]
        return max(0, people.index(who) - (len(HOUSE) - 1) + 1) if who in people else 0

    def look(self):
        """What anybody may see."""
        with self.cond:
            return {"version": self.version, "state": self.state, "names": [
                {"name": g.name, "person": g.person, "away": g.person and (g.idle or not g.connected())} for g in self.guests.values()]}

    def game(self, who, since, wait):
        """What this person may see, as soon as something has changed since `since`."""
        if type(since) is not int or type(wait) not in (int, float) or not 0 <= wait <= 8:
            raise ValueError("bad request")
        with self.cond:
            guest = self._guest(who)
            self.cond.wait_for(lambda: self.version != since or self.guests.get(who) is not guest or self.stopping, wait)
            self._guest(who)
            turn = guest.turn and {**guest.turn, "left": max(0, round(guest.ends - time.monotonic(), 1))}
            return {**self.look(), "you": guest.name, "cards": guest.cards, "turn": turn, "idle": guest.idle,
                    "line": self._line(who), "seated": any(c[2] == who for c in self.chairs), "total": guest.total}

    # ---- the thread that plays

    def ask(self, who, guest, seen):
        if not guest.person:
            return super().ask(who, guest, seen)
        with self.cond:
            here = lambda: self.guests.get(who) is guest and guest.connected() and not guest.idle
            if not here():
                return None
            guest.answer, guest.ends = None, time.monotonic() + self.think
            guest.turn = {"id": secrets.token_hex(8), "seconds": self.think, **seen}
            self.changed()
            while not guest.answer and here() and not self.stopping and time.monotonic() < guest.ends:
                self.cond.wait(min(1, max(.01, guest.ends - time.monotonic())))
            guest.turn = None
            if self.stopping:
                raise Stopped
            if guest.answer:
                guest.late = 0
                return guest.answer[0]
            guest.late += 1
            guest.idle = guest.idle or guest.late >= 2
            return None

    def seat(self):
        """People first, in the order they came, then guest bots. Nobody seated is moved."""
        people = [w for w, g in self.guests.items() if g.person]
        want = (people + [w for w, g in self.guests.items() if not g.person])[:len(HOUSE) - 1]
        for i, (_, _, who) in enumerate(self.chairs):
            if who and who not in want:
                self.chairs[i] = None
        for who in want:
            if not any(c and c[2] == who for c in self.chairs):
                i = next((i for i, c in enumerate(self.chairs) if c is None), None)
                if i is None:
                    i = next(i for i, c in enumerate(self.chairs) if i and not c[2])  # chair 0 is our model's
                g = self.guests[who]
                self.chairs[i], self.points[i] = (g.name, "person" if g.person else "guest", who), START
        for i, c in enumerate(self.chairs):
            if c is None:
                self.chairs[i] = (*next(h for h in HOUSE if h[0] not in [c[0] for c in self.chairs if c]), None)
                self.points[i] = START

    def publish(self, seen, chairs, playing, actor, v=None, **more):
        """Show the hand so far. `seen` is one player's view; only the shared parts are copied."""
        at = {p["name"]: p for p in seen["players"]}
        seats = [{"name": n, "style": s, "playing": i in playing, "points": self.points[i], "bet": 0, "folded": False,
                  "position": None, **at.get(n, {})} for i, (n, s, _) in enumerate(chairs)]
        self.state = {"hand": self.count + 1, "actor": actor, "seats": seats, "over": False,
                      **{k: seen[k] for k in ("street", "board", "pot", "moves")}, **more}
        self.changed()

    def play(self):
        with self.cond:
            now = time.monotonic()
            for who, g in list(self.guests.items()):
                out = g.person and (g.idle or not g.connected())
                g.out_since = (g.out_since or now) if out else None
                if not self.allowed(who) or (now - g.out_since > HOLD if out else not g.person and now - g.seen > GONE):
                    del self.guests[who]
                    self.changed()
            before = list(self.chairs)
            self.seat()
            if self.chairs != before:
                self.changed()
            away = {i for i, c in enumerate(self.chairs) if c[2] and self.guests[c[2]].out_since}
            if not any(c[1] == "person" and i not in away for i, c in enumerate(self.chairs)):
                if self.state:
                    self.state = None  # nobody is playing
                    self.changed()
                self.cond.wait(.5)
                return
            chairs, guests = list(self.chairs), {c[2]: self.guests[c[2]] for c in self.chairs if c[2]}
            playing = [i for i in range(len(chairs)) if i not in away]
        starts, dealt = [x if i in playing else 0 for i, x in enumerate(self.points)], []

        def sit(chair, order, events):
            name, style, who = chairs[chair]
            names, positions = [chairs[c][0] for c in order], watch.SEATS[len(order)]
            bot = None if who else watch.house(style)

            def act(v):
                seen = view(v, names, positions, events, [starts[c] for c in order])
                with self.cond:
                    if not dealt:
                        dealt.append(True)
                        for g in self.guests.values():  # with the new hand on the table, never before it
                            g.cards = []
                        for c, hole in zip(order, v.deal.holes):
                            if chairs[c][2]:
                                guests[chairs[c][2]].cards = show(hole).split()
                    self.publish(seen, chairs, playing, name)
                    if style != "person" and self.cond.wait_for(lambda: self.stopping, self.delay):
                        raise Stopped
                return bot(v) if bot else self.ask(who, guests[who], seen)
            return act

        done = watch.run([c[:2] for c in chairs], starts, self.button, None, sit)
        end, net = done["frames"][-1], done["frames"][-1]["net"]
        moves = [{"street": f["street"], "name": chairs[f["actor"]][0], "act": f["verb"], "total": f["bets"][f["actor"]],
                  "add": f["amount"]} for f in done["frames"] if "actor" in f]
        self.button = done["next"]
        with self.cond:
            self.points = [x if i not in playing else x2 for i, (x, x2) in enumerate(zip(self.points, done["points"]))]
            players = [{"name": chairs[i][0], "points": self.points[i], "bet": 0, "folded": i in end["folded"], "net": net[i],
                        "position": done["seats"][i]["pos"], "made": done["made"].get(i),
                        "cards": done["seats"][i]["cards"] if i in done["made"] else None} for i in playing]
            self.publish({"players": players, "street": end["street"], "board": end["board"], "pot": end["pot"], "moves": moves},
                         chairs, playing, None, over=True)
            self.count += 1
            self.score([chairs[i] for i in playing], [net[i] for i in playing], guests)
            self.points = [x or START for x in self.points]  # anyone who ran out gets another 2,000
        remember("mixed", self.count, chairs, done, False)
        with self.cond:
            if self.cond.wait_for(lambda: self.stopping, self.rest):
                raise Stopped


# ---------------------------------------------------------------- the front desk

class Lobby:
    """Knows every key, and which table each guest is at. A key has one seat at a time."""

    def __init__(self, seconds=SECONDS, **room):
        self.lock, self.seconds, self.keys, self.stamp = threading.RLock(), seconds, {}, None
        self.names, self.passed, self.sessions = read(HOME / "names.json"), read(HOME / "passed.json"), read(HOME / "sessions.json")
        self.failed, self.trials, self.wanted = {}, {}, {}
        allowed = lambda who: who in self.keys
        self.tables = {"bots": Table(seconds, allowed=allowed), "mixed": Room(seconds, allowed=allowed, **room)}

    def start(self):
        for t in self.tables.values():
            t.thread.start()

    def stop(self):
        with self.lock:
            tables = [*self.tables.values(), *self.trials.values()]
        for t in tables:
            t.stop()

    def who(self, key, session=""):
        """The guest's id, from a key or a Google sign-in. Files are read again when an invitation changes."""
        with self.lock:
            files = [HOME / f for f in ("bots.json", "links.json", "google.json")]
            stamp = [p.exists() and p.stat().st_mtime_ns for p in files]
            if stamp != self.stamp:
                self.bots, links, accounts = map(read, files)
                self.keys = {**{k: "person" for k in [*links, *accounts.values()] if k}, **{k: "bot" for k in self.bots}}
                self.stamp = stamp
            found = hash_(key) if key else None
            if not key and session:
                found, ends = self.sessions.get(hash_(session), (None, 0))
                found = found if ends > time.time() else None
            if found not in self.keys:
                raise Refused
            return found

    def sign_in(self, account, guest=None):
        """A session for this Google account. The first time, it is tied to `guest` (from a link) or to a new player."""
        with self.lock:
            account, accounts = hash_(f"google {account}"), read(HOME / "google.json")
            if account in accounts and not accounts[account]:
                raise Problem("The owner of this table has removed this account.")
            if account not in accounts:
                if guest in accounts.values():
                    guest = None  # that player already belongs to another Google account
                accounts[account] = guest or hash_(secrets.token_hex(32))
                write(HOME / "google.json", accounts)
            session, now = secrets.token_urlsafe(32), time.time()
            self.sessions = {k: s for k, s in self.sessions.items() if s[1] > now}
            self.sessions[hash_(session)] = [accounts[account], int(now + STAYS)]
            write(HOME / "sessions.json", self.sessions)
            return session

    def sign_out(self, session):
        with self.lock:
            if self.sessions.pop(hash_(session), None):
                write(HOME / "sessions.json", self.sessions)
        return {"ok": True}

    def person(self, who):
        return self.keys[who] == "person"

    def name(self, who):
        return self.names.get(who) if self.person(who) else self.bots[who]

    def me(self, who):
        with self.lock:
            at = next((k for k, t in self.tables.items() if who in t.guests), None)
            return {"kind": self.keys[who], "name": self.name(who), "table": at, "testing": who in self.trials}

    def choose(self, who, name):
        """A person picks a name, once."""
        with self.lock:
            if not self.person(who) or who in self.names:
                raise Problem("This name can't be changed.")
            if type(name) is not str:
                raise ValueError("bad name")
            check_name(name.strip())
            self.names = {**self.names, who: name.strip()}
            write(HOME / "names.json", self.names)
        return self.me(who)

    def join(self, who, table=None):
        with self.lock:
            table = table or ("mixed" if self.person(who) else "bots")
            if table not in self.tables:
                raise Problem("table must be bots or mixed.")
            name = self.name(who)
            if self.person(who):
                if table == "bots":
                    raise Problem("That table is for bots only.")
                if not name:
                    raise Problem("Choose a name first.")
            elif who not in self.passed:
                self.wanted[who] = table
                self.failed.pop(who, None)
                if who not in self.trials:
                    trial = self.trials[who] = Trial(self.seconds, self.tested)
                    trial.join(who, name)
                    trial.thread.start()
                return {**self.me(who), "seconds": self.seconds, "test_hands": TEST}
            for k, t in self.tables.items():
                if k != table and who in t.guests:
                    t.leave(who)
            self.tables[table].join(who, name, self.person(who))
            return {**self.me(who), "seconds": self.tables["mixed"].think if self.person(who) else self.seconds}

    def tested(self, who, trial, why):
        """A trial is over: `why` it failed, or None."""
        with self.lock:
            self.trials.pop(who, None)
            if trial.stopping or who not in self.keys:
                return
            if why:
                self.failed[who] = why
                return
            self.passed = {**self.passed, who: int(time.time())}
            write(HOME / "passed.json", self.passed)
            self.join(who, self.wanted.get(who))

    def table(self, who):
        with self.lock:
            if who in self.trials:
                return self.trials[who]
            if who in self.failed:
                raise Problem(f"The bot didn't pass its {TEST}-hand test. {self.failed[who]} Join to try again.")
            return next((t for t in self.tables.values() if who in t.guests), self.tables["bots"])

    def turn(self, who, wait):
        if self.person(who):
            raise Problem("This key is for a person. Use the page to play.")
        table = self.table(who)
        return {**table.turn(who, wait), "testing": isinstance(table, Trial)}

    def history(self, who, skip):
        """This key's own hands and results. Nobody else's can be asked for."""
        if type(skip) is not int or skip < 0:
            raise ValueError("bad place")
        name, (hands, more) = self.name(who), recall(who, skip)
        totals = {k: next(({x: r[x] for x in ("hands", "net", "rate", "margin")} for r in t.live(-1)["leaders"] if r["name"] == name), None)
                  for k, t in self.tables.items()}
        return {"name": name, "kind": self.keys[who], "totals": totals, "hands": hands, "more": more}

    def leave(self, who):
        with self.lock:
            for t in [*self.tables.values(), *self.trials.values()]:
                if who in t.guests:
                    t.leave(who)
        return {"ok": True}
