"""Offline arena: strategies play simulated hands against bots built from the opponent model.

Every comparison is paired: both strategies get the same cards, seats and opponents, so most of
the luck cancels out. Amounts are in big blinds, stacks start at 100, and there is no rake.
"""
import json
import math
import os
import random
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from .cards import rank
from .hand import Event
from .profile import POOL, STATS, estimate, observe

HOME = Path(__file__).resolve().parent.parent / "arena"
STREETS = ("preflop", "flop", "turn", "river")
STACK = 100.0
SAMPLES = 60  # random showdowns behind each hand-strength number

# ---------------------------------------------------------------- hand strength

# Each card as one number: suit counts in the low 16 bits, rank counts (base 5) above them.
_CARD = [(5 ** (c >> 2) << 16) + (1 << 4 * (c & 3)) for c in range(52)]
_SEEN = {}


def _score(total, cards):
    """Same order as cards.rank for seven cards; remembers hands without a flush."""
    if (total + 0x3333) & 0x8888:
        return rank(cards)
    key = total >> 16
    found = _SEEN.get(key)
    if found is None:
        found = _SEEN[key] = rank(cards)
    return found


def _chen(hi, lo, suited):
    """Chen's formula: a standard rough ranking of starting hands."""
    value = {12: 10, 11: 8, 10: 7, 9: 6}.get(hi, (hi + 2) / 2)
    if hi == lo:
        return max(5, 2 * value)
    gap = hi - lo - 1
    value += 2 * suited - {0: 0, 1: 1, 2: 2, 3: 4}.get(gap, 5) + (gap < 2 and hi < 10)
    return value + lo / 100


def _percentiles():
    hands = sorted(((_chen(hi, lo, s), hi, lo, s) for hi in range(13) for lo in range(hi + 1)
                    for s in ((0,) if hi == lo else (0, 1))), reverse=True)
    out, seen = {}, 0
    for _, hi, lo, s in hands:
        n = 6 if hi == lo else 4 if s else 12
        out[hi, lo, s] = (seen + n / 2) / 1326
        seen += n
    return out


_PRE = _percentiles()


class Deal:
    """Cards, plus each player's private random numbers, fixed by the seed."""

    def __init__(self, seed, n):
        rng = self.rng = random.Random(seed)
        deck = list(range(52))
        rng.shuffle(deck)
        self.holes = [deck[2 * i:2 * i + 2] for i in range(n)]
        self.board, self.rest = deck[2 * n:2 * n + 5], deck[2 * n + 5:]
        self.luck = [[(rng.random(), rng.random(), rng.random()) for _ in STREETS] for _ in range(n)]
        self.pre = []
        for a, b in self.holes:
            hi, lo = max(a >> 2, b >> 2), min(a >> 2, b >> 2)
            self.pre.append(_PRE[hi, lo, int(hi != lo and a & 3 == b & 3)])
        self._runs, self._strength = {}, {}

    def strength(self, seat, street):
        """How often the hand beats one random hand, from here to showdown."""
        key = seat, street
        if key not in self._strength:
            if street not in self._runs:
                board, runs = self.board[:street + 2], []
                rng = random.Random(self.rest[0] * 64 + street)
                for _ in range(SAMPLES):
                    draw = rng.sample(self.rest, 7 - len(board))
                    full = board + draw[2:]
                    total = sum(_CARD[c] for c in full)
                    opp = _score(total + _CARD[draw[0]] + _CARD[draw[1]], full + draw[:2])
                    runs.append((total, full, opp))
                self._runs[street] = runs
            a, b = self.holes[seat]
            mine, won = _CARD[a] + _CARD[b], 0.0
            for total, full, opp in self._runs[street]:
                s = _score(total + mine, full + [a, b])
                won += 1 if s > opp else 0.5 if s == opp else 0
            self._strength[key] = won / SAMPLES
        return self._strength[key]


# ---------------------------------------------------------------- the game


def settle(put, live, scores):
    """Net result per seat, with side pots. `scores` compares the live hands."""
    net, left = [-x for x in put], list(put)
    while True:
        inside = [i for i, x in enumerate(left) if x > 1e-9]
        if not inside:
            return net
        layer = min(left[i] for i in inside)
        owners = [i for i in inside if i in live] or sorted(live)
        best = max(scores[i] for i in owners)
        winners = [i for i in owners if scores[i] == best]
        for i in inside:
            left[i] -= layer
        for i in winners:
            net[i] += layer * len(inside) / len(winners)


def play(deal, bots, events=None):
    """Play one hand; returns each seat's result. Seats are in preflop order, big blind last."""
    n = len(bots)
    put, live = [0.0] * n, set(range(n))
    aggressor = None
    preflop = list(range(n))
    later = [1, 0] if n == 2 else [n - 2, n - 1, *range(n - 2)]
    for street in range(4):
        inn, level, raised_by, limpers, step = [0.0] * n, 0, None, 0, 1.0
        current, acted = 0.0, set()
        if street == 0:
            inn[n - 2], inn[n - 1], current = 0.5, 1.0, 1.0
            put[n - 2], put[n - 1] = 0.5, 1.0
        order = preflop if street == 0 else later
        todo = [i for i in order if i in live and put[i] < STACK]
        if street and len(todo) < 2:
            continue
        while todo and len(live) > 1:
            i = todo.pop(0)
            owed, left = current - inn[i], STACK - put[i]
            others = [o for o in live if o != i and put[o] < STACK]
            if not others and owed <= 0:
                continue
            see = SimpleNamespace(
                deal=deal, seat=i, n=n, street=street, pot=sum(put), owed=min(owed, left), left=left,
                current=current, level=level, limpers=limpers, against=len(live) - 1, inn=inn[i],
                lead=aggressor == i, opener=raised_by == i, entered=i in acted, luck=deal.luck[i][street])
            to = bots[i](see)  # None folds, 0 checks or calls, a number raises to that total
            if to is None and owed <= 0:
                to = 0
            was = level
            if to and (level >= 4 or not others or left <= owed):
                to = 0
            if to:
                to = max(to, current + step)
                if to - inn[i] > 0.85 * left:
                    to = inn[i] + left
                if to < current + step - 1e-9 and to < inn[i] + left - 1e-9:
                    to = 0
            if to is None:
                verb, add = "fold", 0.0
                live.discard(i)
            elif not to:
                verb, add = ("call", min(owed, left)) if owed > 0 else ("check", 0.0)
                limpers += street == 0 and level == 0 and verb == "call"
            else:
                verb, add = "raise" if current else "bet", to - inn[i]
                step = max(step, to - current)
                current, aggressor = to, i
                if street == 0 and level == 0:
                    raised_by = i
                level += 1
                at = order.index(i)
                todo = [o for o in order[at + 1:] + order[:at] if o in live and put[o] < STACK]
            put[i] += add
            inn[i] += add
            acted.add(i)
            if events is not None:
                events.append(Event(STREETS[street], i, verb, add, inn[i], max(0.0, owed), was,
                                    put[i] >= STACK - 1e-9))
        if len(live) == 1:
            break
    scores = {i: 0 for i in live}
    if len(live) > 1:
        scores = {i: rank(deal.holes[i] + deal.board) for i in live}
    return settle(put, live, scores)


# ---------------------------------------------------------------- opponents

# Published averages (GTOpen docs/preflop_modeling_research.md, full ring).
TABLES = {
    "loose": {k: p for k, (_, p) in STATS.items()} | {"cold": .28, "limp_fold": .47},
    "tight": dict(vpip=.17, pfr=.12, threebet=.04, fold_to_3bet=.55, cbet=.71, fold_flop=.65,
                  fold_turn=.56, fold_river=.58, cold=.11, limp_fold=.61),
    "wild": dict(vpip=.58, pfr=.34, threebet=.10, fold_to_3bet=.33, cbet=.76, fold_flop=.45,
                 fold_turn=.38, fold_river=.50, cold=.48, limp_fold=.41),
}


# Two things the published numbers don't say, changed to see whether a result depends on them:
# size_fear, how much more they fold to bigger bets (0.15), and blind_bets, the share of betting
# decisions made without looking at how strong the hand is (0.25).
DOUBTS = {"if big bets scare them more": {"size_fear": .45}, "if they never bet blindly": {"blind_bets": 0.0},
          "if they bet blindly more": {"blind_bets": .5}}


def table_from_model(model):
    """The opponents you have recorded, blended with the loose average."""
    base = TABLES["loose"]
    if not model:
        return dict(base)
    out = {k: estimate(*model[POOL][k], base[k]) for k in STATS}
    return out | {"cold": min(.9, base["cold"] * out["vpip"] / base["vpip"]), "limp_fold": base["limp_fold"]}


def opponent(t):
    """A bot whose habits come from the cut-offs in `t` (see calibrate)."""

    def act(v):
        u, w, x = v.luck
        if v.street == 0:
            p = v.deal.pre[v.seat] + 0.10 * (u - 0.5)  # plays by feel, not from a chart
            if v.level == 0:
                return 3.0 + v.limpers if p < t["pfr"] else 0 if p < t["vpip"] else None
            if v.level == 1:
                price = min(1.2, math.sqrt(3.5 / v.current))  # bigger raises get fewer callers
                if p < t["threebet"]:
                    return 3 * v.current
                keep = t["vpip"] * (1 - t["limp_fold"]) if v.entered else t["cold"]
                return 0 if p < keep * price else None
            if p < 0.015:
                return 2.5 * v.current
            return 0 if p < (t["stay"] if v.opener else 0.05) else None
        s = v.deal.strength(v.seat, v.street) + 0.08 * (u - 0.5)
        if v.owed > 0:
            size = v.owed / max(1e-9, v.pot - v.owed)
            need = t["fold_" + STREETS[v.street]] + t.get("size_fear", 0.15) * (size - 0.66) + 0.12 * (v.level > 1)
            return None if s < need else v.current * 3 if s > 0.93 and v.level < 3 else 0
        mood = x if w < t.get("blind_bets", 0.25) else s
        return 0.66 * v.pot if mood > (t["cbet"] if v.lead else 0.68) else 0

    return act


def habits(cuts, seeds, n=6):
    """How often a table of these bots does each thing, counted as `profile` counts it."""
    seen = {k: [0, 0] for k in STATS}
    bots = [opponent(cuts)] * n
    for seed in seeds:
        events = []
        play(_deal(seed, n), bots, events)
        for _, stat, did in observe(SimpleNamespace(events=events)):
            seen[stat][0] += did
            seen[stat][1] += 1
    return seen


def calibrate(target, n=6, deals=2500, rounds=16):
    """Find cut-offs that make the bots' habits match the target rates."""
    cuts = dict(target, stay=target["pfr"] * (1 - target["fold_to_3bet"]),
                fold_flop=.45, fold_turn=.45, fold_river=.45, cbet=.35)
    for k in range(rounds):
        seen = habits(cuts, range(-deals, 0), n)
        gain = 0.9 if k < 9 else 0.4
        for stat, (done, chances) in seen.items():
            if chances < 20:
                continue
            miss = target[stat] - done / chances
            if stat == "fold_to_3bet":
                cuts["stay"] = max(0.005, cuts["stay"] - gain * miss * target["pfr"])
            else:
                cuts[stat] = min(.99, max(.001, cuts[stat] + gain * miss * (-1 if stat == "cbet" else 1)))
    return cuts


# ---------------------------------------------------------------- the strategy being improved

# name: (start, lowest, highest, what it means)
KNOBS = {
    "open": (.20, .08, .50, "Hands you open, share of all hands (middle seat)"),
    "iso": (.15, .05, .50, "Hands you raise after someone limps"),
    "open_size": (3.0, 2.5, 5.0, "Opening raise, big blinds (+1 per limper)"),
    "call_open": (.08, .02, .35, "Hands you call a raise with"),
    "threebet": (.04, .01, .15, "Hands you re-raise with"),
    "bet_flop": (.68, .50, .92, "Strength needed to bet the flop for value"),
    "bet_turn": (.72, .50, .94, "Strength needed to bet the turn for value"),
    "bet_river": (.76, .50, .96, "Strength needed to bet the river for value"),
    "size": (.66, .33, 1.0, "Bet size, share of the pot"),
    "bluff": (.30, .0, .80, "How often you bluff one opponent after raising"),
    "margin": (.08, -.10, .30, "Extra equity needed to call the flop or turn"),
    "margin_river": (.15, -.10, .45, "Extra equity needed to call the river"),
    "raise": (.90, .80, .99, "Strength needed to raise a bet"),
}
START = {k: v[0] for k, v in KNOBS.items()}


def strategy(k):
    def act(v):
        w = v.luck[1]
        if v.street == 0:
            p = v.deal.pre[v.seat]
            if v.level == 0:
                from_button = 0 if v.seat >= v.n - 2 else v.n - 3 - v.seat
                seat = max(0.5, 1.5 - 0.25 * from_button) if v.seat < v.n - 1 else 1.0
                if p < (k["iso"] if v.limpers else k["open"]) * seat:
                    return k["open_size"] + v.limpers
                return None
            if v.level == 1:
                return 3 * v.current + v.limpers if p < k["threebet"] else 0 if p < k["call_open"] else None
            return 2.3 * v.current if p < 0.013 else 0 if p < 0.045 else None
        s = v.deal.strength(v.seat, v.street)
        if v.owed > 0:
            if s > k["raise"] + 0.02 * (v.against - 1) and v.level < 3:
                return 3 * v.current
            need = v.owed / (v.pot + v.owed) + k["margin_river" if v.street == 3 else "margin"]
            return 0 if s ** (1 + 0.5 * (v.against - 1)) > need else None
        if s > k["bet_" + STREETS[v.street]] + 0.04 * (v.against - 1):
            return k["size"] * v.pot
        if v.lead and v.against == 1 and w < k["bluff"]:
            return k["size"] * v.pot
        return 0

    return act


# ---------------------------------------------------------------- measuring

_DEALS = {}


def _deal(seed, n):
    """Calibration deals (negative seeds) are played many times, so they are kept."""
    if seed >= 0:
        return Deal(seed, n)
    if (seed, n) not in _DEALS:
        _DEALS[seed, n] = Deal(seed, n)
    return _DEALS[seed, n]


def _chunk(job):
    """Sums needed for means and paired errors; the first strategy is the reference."""
    knobs, cuts, seeds, n = job
    bots, foe = [strategy(k) for k in knobs], opponent(cuts)
    sums = [[0.0] * 4 for _ in bots]  # total, squares, difference, difference squared
    for seed in seeds:
        deal, seat, base = Deal(seed, n), seed % n, None
        table = [foe] * n
        for j, bot in enumerate(bots):
            table[seat] = bot
            won = play(deal, table)[seat]
            base = won if j == 0 else base
            d = won - base
            for a, x in enumerate((won, won * won, d, d * d)):
                sums[j][a] += x
    return len(seeds), sums


def _rate(total, squares, count):
    """bb/100 and its 95% margin."""
    mean = total / count
    sd = math.sqrt(max(0.0, squares / count - mean * mean))
    return 100 * mean, 196 * sd / math.sqrt(count)


def measure(pool, knobs, cuts, start, hands, n):
    """[(bb/100, +/-, gain over the first strategy, +/-)] on deals start..start+hands."""
    size = 500
    jobs = [(knobs, cuts, range(a, min(a + size, start + hands)), n) for a in range(start, start + hands, size)]
    count, sums = 0, [[0.0] * 4 for _ in knobs]
    for got, part in pool.map(_chunk, jobs):
        count += got
        for row, more in zip(sums, part):
            for a in range(4):
                row[a] += more[a]
    return [(*_rate(s[0], s[1], count), *_rate(s[2], s[3], count)) for s in sums]


def mutate(k, rng):
    out = dict(k)
    for name in rng.sample(sorted(KNOBS), rng.choice((1, 1, 2, 3))):
        _, low, high, _ = KNOBS[name]
        out[name] = round(min(high, max(low, out[name] + rng.gauss(0, 0.18) * (high - low))), 3)
    return out


# Separate deals for searching, for confirming a change and for the final score.
SEARCH, CONFIRM, FINAL = 0, 10 ** 9, 2 * 10 ** 9


def improve(pool, best, cuts, n, seconds, state, keep, say=print):
    """Try random changes; keep one only if it also wins on deals it hasn't seen."""
    end = time.monotonic() + seconds
    rng = random.Random(state["round"])
    while time.monotonic() < end:
        state["round"] += 1
        tries = [mutate(best, rng) for _ in range(11)]
        rows = measure(pool, [best, *tries], cuts, SEARCH + state["search"], 20000, n)
        state["search"] += 20000
        top = max(range(1, 12), key=lambda j: rows[j][2])
        if rows[top][2] <= 0:
            continue
        _, (_, _, gain, margin) = measure(pool, [best, tries[top - 1]], cuts, CONFIRM + state["confirm"], 100000, n)
        state["confirm"] += 100000
        if gain > margin:
            best = tries[top - 1]
            keep(best)
            say(f"  round {state['round']}: kept a change worth {gain:+.1f} bb/100 (+/-{margin:.1f})")
    return best


def workers():
    return max(1, (os.cpu_count() or 4) - 2)


def saved(name, n):
    path = HOME / f"{name}-{n}max.json"
    if path.exists():
        return path, json.loads(path.read_text())
    return path, {"knobs": START, "state": {"round": 0, "search": 0, "confirm": 0, "final": 0}}


def run(name, target, n, seconds, hands, say=print):
    """Improve for `seconds` (0 only measures), then score on fresh deals."""
    path, kept = saved(name, n)
    before, state = {**START, **kept["knobs"]}, kept["state"]

    def keep(knobs):
        HOME.mkdir(exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"knobs": knobs, "state": state}, indent=1))
        tmp.replace(path)

    say(f"Setting up {n - 1} opponents ({name})...")
    cuts = calibrate(target, n)
    say(f"  {'':<30}target  bots")
    check = habits(cuts, range(-6000, -2500), n)
    for stat, (label, _) in STATS.items():
        done, chances = check[stat]
        say(f"  {label:<30}{target[stat]:>5.0%}  {done / chances if chances else 0:>5.0%}")
    with ProcessPoolExecutor(workers()) as pool:
        best = before
        if seconds:
            say(f"\nImproving for {seconds:.0f} seconds...")
            best = improve(pool, before, cuts, n, seconds, state, keep, say)
        say(f"\nScoring on {hands:,} new hands...")
        rows = measure(pool, [START, before, best], cuts, FINAL + state["final"], hands, n)
        state["final"] += hands
        others = {}
        tables = {f"at a {k} table": v for k, v in TABLES.items() if v != target}
        for other, rates in ({k: {**target, **v} for k, v in DOUBTS.items()} | tables).items():
            others[other] = measure(pool, [START, best], calibrate(rates, n), FINAL + state["final"], hands // 4, n)
    say(f"  starting strategy  {rows[0][0]:+7.1f} bb/100 (+/-{rows[0][1]:.1f})")
    say(f"  best so far        {rows[2][0]:+7.1f} bb/100 (+/-{rows[2][1]:.1f})")
    say(f"  improvement        {rows[2][2]:+7.1f} bb/100 (+/-{rows[2][3]:.1f})")
    say("\nThe same improvement when the opponents are different:")
    for other, r in others.items():
        say(f"    {other:<30}{r[1][2]:+7.1f} bb/100 (+/-{r[1][3]:.1f})")
    changed = [k for k in KNOBS if f"{best[k]:.2f}" != f"{START[k]:.2f}"]
    if changed:
        say("\nWhat changed from the starting strategy:")
        for k in changed:
            say(f"  {KNOBS[k][3]:<52}{START[k]:>6.2f} -> {best[k]:.2f}")
    keep(best)
    say("\nThese are results against simulated opponents, not a forecast of your win rate.")
    return rows, best
