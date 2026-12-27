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
from .population import faced_cell, learned, logit, open_cell, pre_cell, shifted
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


def percentile(hole):
    """Where two cards rank among all starting hands: near 0 is best, near 1 is worst."""
    a, b = hole
    hi, lo = max(a >> 2, b >> 2), min(a >> 2, b >> 2)
    return _PRE[hi, lo, int(hi != lo and a & 3 == b & 3)]


class Deal:
    """Cards, plus each player's private random numbers, fixed by the seed."""

    def __init__(self, seed, n):
        rng = self.rng = random.Random(seed)
        deck = list(range(52))
        rng.shuffle(deck)
        self.holes = [deck[2 * i:2 * i + 2] for i in range(n)]
        self.board, self.rest = deck[2 * n:2 * n + 5], deck[2 * n + 5:]
        self.luck = [[tuple(rng.random() for _ in range(4)) for _ in STREETS] for _ in range(n)]
        self.pre = [percentile(h) for h in self.holes]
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


def play(deal, bots, events=None, stacks=None):
    """Play one hand; returns each seat's result. Seats are in preflop order, big blind last."""
    n = len(bots)
    stacks = stacks or [STACK] * n
    put, live = [0.0] * n, set(range(n))
    aggressor, past = None, ()  # past: how many bets and raises each earlier street had
    preflop = list(range(n))
    later = [1, 0] if n == 2 else [n - 2, n - 1, *range(n - 2)]
    for street in range(4):
        if street:
            past += (level,)
        inn, level, raised_by, limpers, step = [0.0] * n, 0, None, 0, 1.0
        current, acted = 0.0, set()
        if street == 0:
            inn[n - 2], inn[n - 1], current = min(0.5, stacks[n - 2]), min(1.0, stacks[n - 1]), 1.0
            put[n - 2], put[n - 1] = inn[n - 2:]
        order = preflop if street == 0 else later
        todo = [i for i in order if i in live and put[i] < stacks[i]]
        if street and len(todo) < 2:
            continue
        while todo and len(live) > 1:
            i = todo.pop(0)
            owed, left = current - inn[i], stacks[i] - put[i]
            others = [o for o in live if o != i and put[o] < stacks[o]]
            if not others and owed <= 0:
                continue
            see = SimpleNamespace(
                deal=deal, seat=i, n=n, street=street, pot=sum(put), owed=min(owed, left), left=left,
                current=current, step=step, others=bool(others), level=level, limpers=limpers, against=len(live) - 1, inn=inn[i],
                lead=aggressor == i, opener=raised_by == i, entered=i in acted, luck=deal.luck[i][street],
                past=past, behind=len(todo))
            to = bots[i](see)  # None folds, 0 checks or calls, a number raises to that total
            if to is None and owed <= 0:
                to = 0
            was = level
            if to and (level >= 4 or not others or left <= owed + 1e-9):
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
                todo = [o for o in order[at + 1:] + order[:at] if o in live and put[o] < stacks[o]]
            put[i] += add
            inn[i] += add
            acted.add(i)
            if events is not None:
                events.append(Event(STREETS[street], i, verb, add, inn[i], max(0.0, owed), was,
                                    put[i] >= stacks[i] - 1e-9))
        if len(live) == 1:
            break
    scores = {i: 0 for i in live}
    if len(live) > 1:
        scores = {i: rank(deal.holes[i] + deal.board) for i in live}
    return settle(put, live, scores)


# ---------------------------------------------------------------- opponents

BET_SIZES = (.33, .50, .72, 1.0, 1.5)  # typical bet in each of population.SIZES' ranges


def table_from(group):
    """How one group plays: fold and raise rates by situation, bet sizes and bluffing."""
    weak = [x for x in group["river_curve"][:6] if x is not None]
    # Bluffing can only be measured on the river, two players, after a check. The same share of
    # bets is assumed to ignore hand strength everywhere else.
    blind = sum(weak) / len(weak) / group["cells"]["river/open/other/1"][1]
    opens = {int(k): v for k, v in group["open_sizes"].items() if 2 <= int(k) <= 6}
    return {"cells": group["cells"], "bets": group["bet_sizes"], "opens": opens, "blind": min(.95, blind),
            "stats": group["stats"]}


TABLES = {name: table_from(group) for name, group in learned().items()}


def table_from_model(model):
    """The learned loose table, moved toward the opponents you have recorded."""
    base = TABLES["loose"]
    if not model:
        return base
    stats = {k: estimate(*model[POOL][k], base["stats"][k]) for k in STATS}
    move = {k: logit(stats[k]) - logit(base["stats"][k]) for k in STATS}
    cells = {}
    for cell, (fold, raise_) in base["cells"].items():
        kind = cell.split("/")
        if cell == "pre/reraised/opener":
            fold = shifted(fold, move["fold_to_3bet"])
        elif kind[0] == "pre" and cell != "pre/option":
            fold = shifted(fold, -move["vpip"])
        elif kind[1] == "face":
            fold = shifted(fold, move["fold_" + kind[0]])
        if cell in ("pre/first", "pre/limped", "pre/option"):
            raise_ = shifted(raise_, move["pfr"])
        elif kind[:2] == ["pre", "cold"]:
            raise_ = shifted(raise_, move["threebet"])
        elif cell.startswith("flop/open/lead"):
            raise_ = shifted(raise_, move["cbet"])
        cells[cell] = [fold, min(raise_, 1 - fold)]
    return dict(base, cells=cells, stats=stats)


def _size_effect(table, factor):
    """The same table, reacting `factor` times as much to how big a bet is."""
    cells = dict(table["cells"])
    for cell, (fold, raise_) in table["cells"].items():
        kind = cell.split("/")
        if kind[1:2] == ["face"]:
            middle = table["cells"].get("/".join([*kind[:2], "2", *kind[3:]]), (fold,))[0]
            fold = shifted(middle, factor * (logit(fold) - logit(middle)))
            cells[cell] = [fold, min(raise_, 1 - fold)]
    return dict(table, cells=cells)


# What the data can't settle, changed to see whether a result depends on it.
DOUBTS = {"if they bluff half as much": lambda t: dict(t, blind=t["blind"] / 2),
          "if they never bluff": lambda t: dict(t, blind=0.0),
          "if they ignore bet size": lambda t: _size_effect(t, 0),
          "if they react more to bet size": lambda t: _size_effect(t, 1.5)}


def _pick(weights, u):
    u *= sum(w for _, w in weights)
    for value, w in weights:
        u -= w
        if u <= 0:
            return value
    return weights[-1][0]


_RAISES = (("small", 3.0), ("medium", 4.5), ("big", 7.0))  # typical raise-to in each range


def _blend(cell, v):
    """[(cell, weight)]: sizes between two typical ones get a mix of both reactions.

    Without this, a strategy could gain by betting just under the edge of a size range.
    """
    kind = cell.split("/")
    if v.street and v.owed > 0:
        x, at = v.owed / max(1e-9, v.pot - v.owed), [(str(i), c) for i, c in enumerate(BET_SIZES)]
    elif kind[1] in ("cold", "limper"):
        x, at = v.current, _RAISES
    else:
        return [(cell, 1.0)]
    name = lambda k: "/".join([*kind[:2], k, *kind[3:]])
    if x <= at[0][1]:
        return [(name(at[0][0]), 1.0)]
    for (a, low), (b, high) in zip(at, at[1:]):
        if x <= high:
            w = (x - low) / (high - low)
            return [(name(a), 1 - w), (name(b), w)]
    return [(name(at[-1][0]), 1.0)]


def opponent(table, cuts, step=0.0, seen=None):
    """A bot that folds, calls and raises as often as `table` says in each situation.

    `cuts` holds the hand strengths where it changes its mind. With `step`, each decision nudges
    them toward the table's rates (see calibrate); `seen` collects what it did.
    """
    cells, blind = table["cells"], table["blind"]
    bets, opens = list(zip(BET_SIZES, table["bets"])), sorted(table["opens"].items())

    def act(v):
        u, w, _, y = v.luck
        if v.street == 0:
            cell = pre_cell(v)
            good = 1 - v.deal.pre[v.seat] + 0.10 * (u - 0.5)  # plays by feel, not from a chart
        else:
            cell = faced_cell(v) if v.owed > 0 else open_cell(v)
            good = v.deal.strength(v.seat, v.street) + 0.08 * (u - 0.5)
        fold = raise_ = low = high = 0.0
        parts = _blend(cell, v)
        for name, weight in parts:
            f, r = cells.get(name, (0.5, 0.05))
            f = f if v.owed > 0 else 0.0
            a, b = cuts.setdefault(name, [f, 1 - r])
            fold, raise_, low, high = fold + weight * f, raise_ + weight * r, low + weight * a, high + weight * b
        if v.street and v.owed <= 0:
            bluff = blind * raise_
            act_ = "r" if w < bluff or good > high else "c"
        else:
            act_ = "r" if good > high else "f" if good < low else "c"
        if step:
            for name, weight in parts:
                cuts[name][0] += step * weight * (fold - (act_ == "f"))
                cuts[name][1] += step * weight * ((act_ == "r") - raise_)
        if seen is not None:
            row = seen.setdefault(cell, [0, 0.0, 0.0, 0, 0])  # times, expected folds and raises, actual
            for k, x in enumerate((1, fold, raise_, act_ == "f", act_ == "r")):
                row[k] += x
        if act_ == "f":
            return None
        if act_ == "c":
            return 0
        if v.street == 0:
            return _pick(opens, y) + v.limpers if v.level == 0 else 3 * v.current
        return 3 * v.current if v.owed > 0 else _pick(bets, y) * v.pot

    return act


def calibrate(table, n=6, deals=5000):
    """Find the strengths at which the bots must change their minds to match the table's rates."""
    cuts = {}
    for step in (.1, .05, .02, .008, .003, .001):
        for seed in range(-deals, 0):
            play(_deal(seed, n), [opponent(table, cuts, step)] * n)
    return cuts


def habits(table, cuts, seeds, n=6):
    """What a table of these bots does: the eight `profile` habits, and counts by situation."""
    stats, seen = {k: [0, 0] for k in STATS}, {}
    bots = [opponent(table, cuts, 0, seen)] * n
    for seed in seeds:
        events = []
        play(_deal(seed, n), bots, events)
        for _, stat, did in observe(SimpleNamespace(events=events)):
            stats[stat][0] += did
            stats[stat][1] += 1
    return stats, seen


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
    knobs, foes, seeds, n = job
    bots, foe = [strategy(k) for k in knobs], opponent(*foes)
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


def measure(pool, knobs, foes, start, hands, n):
    """`foes` is (table, cuts). Returns [(bb/100, +/-, gain over the first strategy, +/-)] on deals start..start+hands."""
    size = 500
    jobs = [(knobs, foes, range(a, min(a + size, start + hands)), n) for a in range(start, start + hands, size)]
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


def improve(pool, best, foes, n, seconds, state, keep, say=print):
    """Try random changes; keep one only if it also wins on deals it hasn't seen."""
    end = time.monotonic() + seconds
    rng = random.Random(state["round"])
    while time.monotonic() < end:
        state["round"] += 1
        tries = [mutate(best, rng) for _ in range(11)]
        rows = measure(pool, [best, *tries], foes, SEARCH + state["search"], 20000, n)
        state["search"] += 20000
        top = max(range(1, 12), key=lambda j: rows[j][2])
        if rows[top][2] <= 0:
            continue
        _, (_, _, gain, margin) = measure(pool, [best, tries[top - 1]], foes, CONFIRM + state["confirm"], 100000, n)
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
    foes = target, calibrate(target, n)
    say(f"  {'':<30}people  bots")
    check, _ = habits(*foes, range(-8000, -5000), n)
    for stat, (label, _) in STATS.items():
        done, chances = check[stat]
        say(f"  {label:<30}{target['stats'][stat]:>5.0%}  {done / chances if chances else 0:>5.0%}")
    with ProcessPoolExecutor(workers()) as pool:
        best = before
        if seconds:
            say(f"\nImproving for {seconds:.0f} seconds...")
            best = improve(pool, before, foes, n, seconds, state, keep, say)
        say(f"\nScoring on {hands:,} new hands...")
        rows = measure(pool, [START, before, best], foes, FINAL + state["final"], hands, n)
        state["final"] += hands
        tables = {k: change(target) for k, change in DOUBTS.items()}
        tables |= {f"at a {k} table": v for k, v in TABLES.items() if v is not target}
        ready = pool.map(calibrate, tables.values(), [n] * len(tables))
        others = {}
        for name_, rates, cuts in zip(tables, tables.values(), ready):
            others[name_] = measure(pool, [START, best], (rates, cuts), FINAL + state["final"], hands // 4, n)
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
