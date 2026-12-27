"""Practice against five bots, with every decision graded.

The bots act like the real players in learned.json. A decision is graded by dealing out hidden cards
that fit what the bots did, trying each option, and letting the coach finish the hand. So a grade
measures the choice, not how the cards happened to fall. Amounts are big blinds inside, chips outside.
"""
import json
import math
import random
import secrets
import threading
import time
import zlib
from concurrent.futures import ProcessPoolExecutor
from copy import copy
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from . import arena, brain
from .cards import DECK, fmt, rank, show
from .hand import parse
from .profile import STATS, observe

HOME = Path(__file__).resolve().parent.parent / "practice"
VERSION = 3       # raise it when grades or bots change, so old ones are redone
CHIPS = 2         # chips per big blind, so half a big blind is a whole chip
N = 6
SEATS = ("UTG", "HJ", "CO", "BTN", "SB", "BB")
LINEUPS = {"mixed": ("loose", "tight", "loose", "wild", "loose"), "loose": ("loose",) * 5, "tight": ("tight",) * 5}
SAMPLES = 240     # hidden-card deals behind each grade
# The arena's starting strategy with the two changes that also won on new hands.
COACH = {**arena.START, "bet_flop": .66, "margin": .29}


def coach():
    """Those rules before the flop, and what tools/train.py learned after it."""
    return whole(brain.player(brain.learned(), arena.strategy(COACH)))


def whole(bot):
    """The same bot, betting whole chips."""
    def act(v):
        to = bot(v)
        return to and max(1 / CHIPS, round(to * CHIPS) / CHIPS)
    return act


# ---------------------------------------------------------------- setting up the bots

def _key():
    files = Path(__file__).with_name("learned.json"), brain.PATH
    return f"{VERSION}-" + "-".join(str(zlib.crc32(p.read_bytes())) for p in files if p.exists())


def _coach_habits(cuts, deals=6000):
    """How often the coach does each thing in `profile.STATS` at the mixed table."""
    hero_bot, stats = coach(), {k: [0, 0] for k in STATS}
    foes = {s: whole(arena.opponent(arena.TABLES[s], cuts[s])) for s in cuts}
    for seed in range(deals):
        hero, events = seed % N, []
        bots = [hero_bot if i == hero else foes[LINEUPS["mixed"][(i - hero) % N - 1]] for i in range(N)]
        arena.play(arena.Deal(3 * 10 ** 9 + seed, N), bots, events)
        for seat, stat, did in observe(SimpleNamespace(events=events)):
            if seat == hero:
                stats[stat][0] += did
                stats[stat][1] += 1
    return {k: a / b if b else None for k, (a, b) in stats.items()}


def prepare():
    """Tune the bots once and keep the result; takes a few seconds the first time."""
    path = HOME / "bots.json"
    if path.exists():
        kept = json.loads(path.read_text())
        if kept["key"] == _key():
            return kept
    with ProcessPoolExecutor(3) as pool:
        cuts = dict(zip(arena.TABLES, pool.map(arena.calibrate, arena.TABLES.values())))
        habits = pool.submit(_coach_habits, cuts).result()
    kept = {"key": _key(), "cuts": cuts, "coach": habits}
    HOME.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(kept))
    tmp.replace(path)
    return kept


@lru_cache(1)
def foes():
    cuts = prepare()["cuts"]
    return {s: whole(arena.opponent(arena.TABLES[s], cuts[s])) for s in cuts}


# ---------------------------------------------------------------- one hand

class Illegal(ValueError):
    pass


class _Waiting(Exception):
    def __init__(self, see):
        self.see = see


class Game:
    """A hand in progress. It is replayed from the start after each of your actions."""

    def __init__(self, table, hero, seed=None):
        self.table, self.hero = table, hero
        self.id = str(time.time_ns())
        self.deal = arena.Deal(secrets.randbits(60) if seed is None else seed, N)
        self.acts, self.helped = [], False
        self.advance()

    def style(self, seat):
        return LINEUPS[self.table][(seat - self.hero) % N - 1]

    def advance(self):
        self.events, self.moves, self.views, self.see, self.net = [], [], [], None, None
        mine = iter(self.acts)

        def me(v):
            for to in mine:
                return to
            raise _Waiting(v)

        def noted(bot, seat):
            def act(v):
                self.views.append(v)
                to = bot(v)
                self.moves.append([seat, to])
                return to
            return act

        bots = [noted(me if i == self.hero else foes()[self.style(i)], i) for i in range(N)]
        try:
            self.net = arena.play(self.deal, bots, self.events)
        except _Waiting as w:
            self.see = w.see

    def limits(self):
        """(lowest, highest) total to raise to, or None if raising isn't allowed."""
        v = self.see
        top = v.inn + v.left
        if not v.others or v.level >= 4 or v.left <= v.owed:
            return None
        return min(v.current + v.step, top), top

    def act(self, what):
        if self.see is None:
            raise Illegal("This hand is over.")
        if what == "fold":
            if self.see.owed <= 0:
                raise Illegal("You can check for free.")
            to = None
        elif what == "call":
            to = 0
        else:
            if isinstance(what, bool) or not isinstance(what, (int, float)) or what != int(what):
                raise Illegal("Bet a whole number of chips.")
            to, limits = what / CHIPS, self.limits()
            if not limits:
                raise Illegal("You can't raise here.")
            if not limits[0] <= to <= limits[1]:
                raise Illegal(f"Choose from {fmt(limits[0] * CHIPS)} to {fmt(limits[1] * CHIPS)}.")
        self.acts.append(to)
        self.advance()

    def folded(self):
        return {e.seat for e in self.events if e.verb == "fold"}

    def street(self):
        """The last street dealt."""
        if self.see is not None:
            return self.see.street
        return 3 if N - len(self.folded()) > 1 else arena.STREETS.index(self.events[-1].street)

    def board(self):
        street = self.street()
        return self.deal.board[:street and street + 2]

    def lines(self):
        """[(street, new cards, events)]"""
        out = []
        for s in range(self.street() + 1):
            cards = self.deal.board[:3] if s == 1 else self.deal.board[s + 1:s + 2] if s else []
            out.append((arena.STREETS[s], cards, [e for e in self.events if e.street == arena.STREETS[s]]))
        return out

    def shown(self):
        """Seats whose cards were turned over."""
        live = set(range(N)) - self.folded()
        return sorted(live) if self.net and len(live) > 1 else []

    def text(self):
        """The finished hand in the same format as the hands folder."""
        chips = lambda x: fmt(x * CHIPS)
        out = [f"blinds: {chips(.5)}/{chips(1)}", "seats: " + ", ".join(f"{s}={chips(arena.STACK)}" for s in SEATS),
               f"hero: {SEATS[self.hero]} {show(self.deal.holes[self.hero]).replace(' ', '')}"]
        for street, cards, events in self.lines():
            acts = ", ".join(f"{SEATS[e.seat]} {e.verb}" + (f" {chips(e.to)}" if e.verb in ("bet", "raise") else "")
                             for e in events)
            out.append(f"{street} {show(cards).replace(' ', '')}".strip() + f": {acts}")
        out += [f"shows: {SEATS[i]} {show(self.deal.holes[i]).replace(' ', '')}" for i in self.shown() if i != self.hero]
        return "\n".join([*out, f"result: {chips(self.net[self.hero])}"]) + "\n"

    def record(self):
        return {"id": self.id, "table": self.table, "hero": self.hero, "holes": self.deal.holes,
                "board": self.deal.board, "moves": self.moves, "net": self.net[self.hero], "text": self.text(),
                "helped": self.helped}

    def question(self):
        """What a suggestion may use: your cards, the visible board and the actions so far."""
        views = []
        for v in self.views:
            v = copy(v)
            v.deal = v.luck = None  # these hold the hidden cards and the bots' private luck
            views.append(v)
        return {"table": self.table, "hero": self.hero, "cards": self.deal.holes[self.hero], "board": self.board(),
                "views": views, "moves": [list(m) for m in self.moves]}

    def view(self):
        """Everything you may see, and nothing you may not."""
        street, folded, shown = arena.STREETS[self.street()], self.folded(), self.shown()
        put, inn = [0.0] * N, [0.0] * N
        put[N - 2], put[N - 1] = .5, 1.0
        if street == "preflop":
            inn = list(put)
        last = {}
        for e in self.events:
            put[e.seat] += e.add
            if e.street == street:
                inn[e.seat], last[e.seat] = e.to, e.verb
        letters = iter("ABCDE")
        seats = []
        for ring in range(N):
            i = (self.hero + ring) % N
            seats.append({
                "pos": SEATS[i], "name": "You" if not ring else f"Bot {next(letters)}", "style": ring and self.style(i),
                "stack": (arena.STACK - put[i]) * CHIPS, "bet": inn[i] * CHIPS, "last": last.get(i), "folded": i in folded,
                "cards": show(self.deal.holes[i]).split() if not ring or i in shown else None,
                "net": self.net and self.net[i] * CHIPS})
        name = {(self.hero + r) % N: s["name"] for r, s in enumerate(seats)}
        out = {"id": self.id, "step": len(self.acts), "table": self.table, "seats": seats, "street": street,
               "board": show(self.board()).split(), "pot": sum(put) * CHIPS, "over": self.net is not None, "turn": None,
               "log": [{"street": s, "cards": show(c).split(), "acts": [
                   f"{name[e.seat]} {e.verb}" + (f" {fmt((e.to if e.verb in ('bet', 'raise') else e.add) * CHIPS)}" if e.add else "")
                   for e in ev]} for s, c, ev in self.lines()]}
        if self.see is not None:
            v, limits = self.see, self.limits()
            out["turn"] = {"owed": v.owed * CHIPS, "current": v.current * CHIPS, "min": limits and limits[0] * CHIPS,
                           "max": limits and limits[1] * CHIPS}
        return out


# ---------------------------------------------------------------- grading

def _kind(to):
    return "fold" if to is None else "raise" if to else "call"


def _deal(holes, board, rest, luck):
    d = arena.Deal.__new__(arena.Deal)
    d.holes, d.board, d.rest, d.luck = holes, board, rest, luck
    d.pre = [arena.percentile(h) for h in holes]
    d._runs, d._strength = {}, {}
    return d


class _Known:
    """Hand strength for any hidden hand, given only your cards and the visible board."""

    def __init__(self, hero, board, rng):
        self.runs, self.kept, self.pre = {}, {}, {}
        rest = [c for c in DECK if c not in hero and c not in board]
        for street in range(1, len(board) - 1):
            seen, runs = board[:street + 2], []
            for _ in range(80):
                draw = rng.sample(rest, 7 - len(seen))
                full = seen + draw[2:]
                total = sum(arena._CARD[c] for c in full)
                runs.append((set(draw), total, full, arena._score(total + arena._CARD[draw[0]] + arena._CARD[draw[1]], full + draw[:2])))
            self.runs[street] = runs

    def of(self, hole, street):
        key = hole, street
        if key not in self.kept:
            (a, b), won, n = hole, 0.0, 0
            for used, total, full, opp in self.runs[street]:
                if a not in used and b not in used:
                    s = arena._score(total + arena._CARD[a] + arena._CARD[b], full + [a, b])
                    won, n = won + (1 if s > opp else .5 if s == opp else 0), n + 1
            self.kept[key] = won / max(1, n)
        return self.kept[key]


def _fits(seat, seen, bot, known, unseen, rng, want=300, tries=40000):
    """Hidden hands, with private luck, that make this bot do what it did."""
    hole, out = None, []
    probe = SimpleNamespace(strength=lambda _, street: known.of(hole, street))
    views = []
    for v, to in seen:
        v = copy(v)
        v.deal = probe
        views.append((v, _kind(to)))
    for _ in range(tries):
        hole = tuple(sorted(rng.sample(unseen, 2)))
        probe.pre = {seat: arena.percentile(hole)}
        luck = [tuple(rng.random() for _ in range(4)) for _ in arena.STREETS]
        for v, did in views:
            v.luck = luck[v.street]
            if _kind(bot(v)) != did:
                break
        else:
            out.append((hole, luck))
            if len(out) == want:
                break
    return out


def _options(v, mine):
    """What to compare: fold, check or call, the usual raises, and what you did."""
    out = ([None] if v.owed > 0 else []) + [0]
    if v.others and v.level < 4 and v.left > v.owed:
        if v.street == 0:
            sizes = [3 + v.limpers] if v.level == 0 else [3 * v.current] if v.level == 1 else [2.3 * v.current]
        else:
            sizes = [3 * v.current] if v.owed > 0 else [.5 * v.pot, v.pot]
            if v.left < 1.5 * v.pot:
                sizes.append(v.inn + v.left)
        for to in sizes:
            to = max(round(to * CHIPS) / CHIPS, v.current + v.step)
            to = v.inn + v.left if to - v.inn > .85 * v.left else to
            if to not in out:
                out.append(to)
    if mine and mine - v.inn > .85 * v.left:
        mine = v.inn + v.left
    if mine not in out:
        out.append(mine)
    return out, out.index(mine)


def _scripted(moves, k, option, later):
    """Everyone repeats the hand up to decision `k`, you take `option`, then `later` takes over."""
    at = [0]

    def make(seat):
        def act(v):
            i = at[0]
            at[0] += 1
            return moves[i][1] if i < k else option if i == k else later[seat](v)
        return act
    return [make(i) for i in range(N)]


def _loss(rows, mine):
    """(cost of your choice, its standard error, index of the best option).

    One half of the deals picks the best option and the other half prices it, then they swap.
    Picking and pricing on the same deals would make every choice look like a mistake.
    """
    n, diffs = len(rows), []
    for a, b in ((rows[::2], rows[1::2]), (rows[1::2], rows[::2])):
        best = max(range(len(rows[0])), key=lambda j: (sum(r[j] for r in a), j == mine))
        diffs += [r[best] - r[mine] for r in b]
    mean = sum(diffs) / n
    se = math.sqrt(sum((d - mean) ** 2 for d in diffs) / n / max(1, n - 1))
    return mean, se, max(range(len(rows[0])), key=lambda j: (sum(r[j] for r in rows), j == mine))


def price(hero, cards, board, views, moves, k, did, policy, rng, samples=SAMPLES):
    """Price decision `k`, using only what you could see then. `board` is the visible board."""
    v = views[k]
    unseen = [c for c in DECK if c not in cards and c not in board]
    known, pools = _Known(cards, board, rng), {}
    for i in range(N):
        if i == hero:
            continue
        seen = [(views[j], moves[j][1]) for j in range(k) if moves[j][0] == i]
        if seen and seen[-1][1] is None:
            seen = seen[:1]  # out of the hand: only a rough idea of the cards it holds matters
        pools[i] = _fits(i, seen, policy[i], known, unseen, rng)
    row = {"street": arena.STREETS[v.street], "board": show(board).split(), "pot": v.pot * CHIPS,
           "owed": v.owed * CHIPS, "level": v.level, "did": [_kind(did), did and did * CHIPS], "loss": None}
    if min(map(len, pools.values())) < 20:
        return row  # a bot did something too unusual to work backwards from
    options, mine = _options(v, did)
    order, rows, won = sorted(pools, key=lambda i: len(pools[i])), [], 0.0
    live = [i for i in pools if [i, None] not in [list(m) for m in moves[:k]]]
    for _ in range(20 * samples):
        if len(rows) == samples:
            break
        used, hands, luck = set(), [None] * N, [None] * N
        hands[hero], luck[hero] = cards, [tuple(rng.random() for _ in range(4)) for _ in arena.STREETS]
        for i in order:
            for _ in range(50):
                hole, its = rng.choice(pools[i])
                if not used & set(hole):
                    used |= set(hole)
                    hands[i], luck[i] = list(hole), its
                    break
        if None in hands:
            continue
        left = [c for c in unseen if c not in used]
        rng.shuffle(left)
        need = 5 - len(board)
        deal = _deal(hands, board + left[:need], left[need:], luck)
        full = deal.board
        mine_, best_ = rank(cards + full), [rank(hands[i] + full) for i in live]
        won += mine_ >= max(best_) and 1 / (1 + best_.count(mine_))
        rows.append([arena.play(deal, _scripted(moves, k, o, policy))[hero] for o in options])
    if len(rows) < samples:
        return row
    loss, se, best = _loss(rows, mine)
    means = [sum(r[j] for r in rows) / len(rows) for j in range(len(options))]
    row.update(loss=loss, se=se, win=won / len(rows), best=[_kind(options[best]), options[best] and options[best] * CHIPS],
               options=[{"kind": _kind(o), "to": o and o * CHIPS, "behind": max(means) - m, "mine": j == mine}
                        for j, (o, m) in enumerate(zip(options, means))])
    return row


def policies(table, hero):
    """Who sits where, with the coach in your seat."""
    out = [None if i == hero else foes()[LINEUPS[table][(i - hero) % N - 1]] for i in range(N)]
    out[hero] = coach()
    return out


def grade(rec, samples=SAMPLES):
    """Price each of your decisions in a finished hand."""
    hero, moves, holes, board = rec["hero"], rec["moves"], rec["holes"], rec["board"]
    rng, policy, views = random.Random(int(rec["id"])), policies(rec["table"], rec["hero"]), []

    def again(v):
        views.append(v)
        return moves[len(views) - 1][1]

    rest = [c for c in DECK if c not in board and not any(c in h for h in holes)]
    arena.play(_deal(holes, board, rest, [[(.5,) * 4] * 4] * N), [again] * N)
    return {"id": rec["id"], "version": VERSION, "decisions": [
        price(hero, holes[hero], board[:views[k].street and views[k].street + 2], views, moves, k, did, policy, rng, samples)
        for k, (seat, did) in enumerate(moves) if seat == hero]}


def suggest(q, samples=400):
    """The model's choice for a hand in progress at the practice table."""
    policy, rng = policies(q["table"], q["hero"]), random.Random(repr(q["cards"] + q["board"] + q["moves"]))
    return price(q["hero"], q["cards"], q["board"], q["views"], q["moves"], len(q["moves"]), 0, policy, rng, samples)


# ---------------------------------------------------------------- your style

ADVICE = {
    ("call", "fold"): "Fold more of these. They don't win often enough for the price.",
    ("fold", "call"): "Call more of these. You are giving up hands that win often enough for the price.",
    ("fold", "raise"): "Raise more of these instead of giving up.",
    ("call", "raise"): "Raise more of these for value, or to win the pot right away.",
    ("check", "raise"): "Bet more of these. Checking gives free cards and misses calls from weaker hands.",
    ("raise", "check"): "Check more of these. The bet gets called too often by better hands.",
    ("raise", "call"): "Just call with more of these.",
    ("raise", "fold"): "Fold more of these instead of raising.",
    ("raise", "bigger"): "Use a bigger size.",
    ("raise", "smaller"): "Use a smaller size.",
}
ENOUGH = 30  # hands before describing a style


def _spot(d):
    if d["street"] == "preflop":
        return "Before the flop, " + ("no one has raised" if not d["level"] else "facing a raise" if d["level"] == 1
                                       else "facing a re-raise")
    return ("On the river, " if d["street"] == "river" else "On the flop or turn, ") + (
        "facing a bet" if d["owed"] else "with no bet yet")


def _swap(d):
    """(what you did, what was better), in the words ADVICE uses."""
    free = lambda kind: "check" if kind == "call" and not d["owed"] else kind
    did, best = free(d["did"][0]), free(d["best"][0])
    if did == best == "raise":
        best = "bigger" if d["best"][1] > d["did"][1] else "smaller"
    return did, best


def leaks(graded):
    """Repeated mistakes, most expensive first; only those that stand out from the noise."""
    groups = {}
    for g in graded:
        for d in g["decisions"]:
            if d["loss"] is not None and d["best"] != d["did"] and _swap(d) in ADVICE:
                row = groups.setdefault((_spot(d), *_swap(d)), [0, 0.0, 0.0])
                row[0] += 1
                row[1] += d["loss"]
                row[2] += d["se"] ** 2
    hands = max(1, len(graded))
    out = [{"spot": spot, "did": did, "better": better, "times": n, "advice": ADVICE[did, better],
            "cost": 100 * cost / hands, "margin": 196 * math.sqrt(var) / hands}
           for (spot, did, better), (n, cost, var) in groups.items() if n >= 3 and cost > 1.96 * math.sqrt(var)]
    return sorted(out, key=lambda r: -r["cost"])


def style_name(stats):
    """The usual six-player rules of thumb."""
    vpip, pfr = (stats[k][0] / max(1, stats[k][1]) for k in ("vpip", "pfr"))
    return ("Tight" if vpip < .18 else "Loose" if vpip > .28 else "Balanced",
            "aggressive" if vpip and pfr / vpip >= .6 else "passive")


def report(records, grades, coach):
    stats, everything = {k: [0, 0] for k in STATS}, len(records)
    records = [r for r in records if not r.get("helped")]  # those show the model's style, not yours
    for r in records:
        h = parse(r["text"])
        for seat, stat, did in observe(h):
            if seat == h.hero:
                stats[stat][0] += did
                stats[stat][1] += 1
    n, total = len(records), sum(r["net"] for r in records)
    graded = [grades[r["id"]] for r in records if r["id"] in grades]
    by_id = {r["id"]: r for r in records}
    priced = [(d, g["id"]) for g in graded for d in g["decisions"] if d["loss"] is not None]
    worst = sorted((x for x in priced if x[0]["loss"] > max(.5, 1.96 * x[0]["se"])), key=lambda x: -x[0]["loss"])[:5]
    out = {"hands": n, "helped": everything - n, "graded": len(graded), "enough": ENOUGH, "net": total, "rate": None, "cost": None,
           "style": style_name(stats) if n >= ENOUGH else None, "leaks": leaks(graded),
           "stats": [{"label": label, "done": stats[k][0], "chances": stats[k][1], "coach": coach[k]}
                     for k, (label, _) in STATS.items()],
           "worst": [{**d, "cards": show(by_id[i]["holes"][by_id[i]["hero"]]).split(),
                      "pos": SEATS[by_id[i]["hero"]]} for d, i in worst]}
    if n > 1:
        out["rate"] = arena._rate(total, sum(r["net"] ** 2 for r in records), n)
    if graded:
        out["cost"] = [100 * sum(d["loss"] for d, _ in priced) / len(graded),
                       196 * math.sqrt(sum(d["se"] ** 2 for d, _ in priced)) / len(graded)]
    return out


# ---------------------------------------------------------------- the room: one player, one table

def _lines(path):
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass  # a line cut short by a crash
    return out


def _append(path, row):
    HOME.mkdir(exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(row) + "\n")


class Room:
    def __init__(self):
        self.lock, self.game, self.pool, self.coach = threading.RLock(), None, None, None
        self.records, self.grades, self.error, self.starting = [], {}, None, False

    def open(self):
        """Start getting the bots ready; returns True once they are."""
        with self.lock:
            if self.coach is None and not self.starting:
                self.starting, self.error = True, None
                threading.Thread(target=self._prepare, daemon=True).start()
            return self.coach is not None

    def _prepare(self):
        try:
            kept = prepare()
            foes()
            with self.lock:
                self.records = _lines(HOME / "hands.jsonl")
                self.grades = {g["id"]: g for g in _lines(HOME / "grades.jsonl") if g["version"] == VERSION}
                self.pool, self.coach = ProcessPoolExecutor(2), kept["coach"]
                for r in self.records:
                    if r["id"] not in self.grades:
                        self._grade(r)
        except Exception as e:  # shown on the page instead of vanishing in a thread
            self.error = f"{type(e).__name__}: {e}"
        finally:
            self.starting = False

    def _grade(self, rec):
        def done(future):
            if future.cancelled() or future.exception():
                return
            with self.lock:
                self.grades[rec["id"]] = future.result()
                _append(HOME / "grades.jsonl", future.result())
        self.pool.submit(grade, rec).add_done_callback(done)

    def _finish(self):
        if self.game.net is not None:
            rec = self.game.record()
            _append(HOME / "hands.jsonl", rec)
            self.records.append(rec)
            self._grade(rec)

    def state(self):
        if not self.open():
            return {"ready": False, "error": self.error}
        with self.lock:
            out = {"ready": True, "hands": len(self.records), "net": CHIPS * sum(r["net"] for r in self.records)}
            if self.game:
                out["game"] = self.game.view()
                if self.game.net is not None:
                    out["grade"] = self.grades.get(self.game.id)
            return out

    def deal(self, table):
        if table not in LINEUPS:
            raise Illegal("There is no such table.")
        if not self.open():
            raise Illegal("The bots are still getting ready.")
        with self.lock:
            if self.game and self.game.net is None:
                raise Illegal("Finish this hand first.")
            before = self.game.hero if self.game else self.records[-1]["hero"] if self.records else 0
            self.game = Game(table, (before - 1) % N)  # the button moves one seat
            self._finish()
        return self.state()

    def act(self, game, step, what):
        with self.lock:
            if not self.game or self.game.id != game or len(self.game.acts) != step:
                raise Illegal("The hand has moved on.")
            self.game.act(what)
            self._finish()
        return self.state()

    def hint(self, game, step):
        with self.lock:
            if not self.game or self.game.id != game or len(self.game.acts) != step or self.game.see is None:
                raise Illegal("The hand has moved on.")
            self.game.helped = True
            future = self.pool.submit(suggest, self.game.question())
        return future.result(timeout=30)

    def report(self):
        if not self.open():
            return {"ready": False, "error": self.error}
        with self.lock:
            records, grades = list(self.records), dict(self.grades)
        return {"ready": True, **report(records, grades, self.coach)}

    def close(self):
        if self.pool:
            self.pool.shutdown(wait=False, cancel_futures=True)
