"""The learned coach: small decision trees that choose an action from what a player can see.

`tools/train.py` grows them. In simulated hands it stops at one decision, tries every option on the
same deal, lets the current coach finish, and learns which option earned most in spots like it.
Then it repeats with the better coach finishing the hands, so later streets are played well too.
"""
import json
import math
from functools import lru_cache
from pathlib import Path

PATH = Path(__file__).with_name("coach.json")
# What each stage may do: None folds, 0 checks or calls, "r" raises, a number bets that share of the pot.
MOVES = {"pre": (None, 0, "r"), "open": (0, .5, 1.0), "face": (None, 0, "r")}


def stage(v):
    return "pre" if v.street == 0 else "face" if v.owed > 0 else "open"


def size(v, move):
    """The bet or raise total for a move; folds and calls pass through."""
    if move == "r":
        if v.street == 0 and v.level == 0:
            return 3 + v.limpers
        return (2.3 if v.street == 0 and v.level > 1 else 3) * v.current
    return move * v.pot if move else move


def moves(v):
    """The moves that are allowed here, as indexes into MOVES."""
    can_raise = v.others and v.level < 4 and v.left > v.owed
    return [j for j, m in enumerate(MOVES[stage(v)]) if (m is not None or v.owed > 0) and (not m or can_raise)]


def _straight_outs(ranks):
    """Ranks that would complete a straight; 13 if one is already there."""
    have = {r + 1 for r in ranks} | ({0} if 12 in ranks else set())
    runs = [set(range(a, a + 5)) for a in range(10)]
    if any(run <= have for run in runs):
        return 13
    return len({next(iter(run - have)) % 13 for run in runs if len(run - have) == 1})


def shape(hole, board):
    """What the two cards make with the visible board."""
    (hi, lo), on = sorted((c >> 2 for c in hole), reverse=True), sorted((c >> 2 for c in board), reverse=True)
    paired = len(set(on)) < len(on)
    hits = [r for r in {hi, lo} if r in on]
    if hi == lo:
        made = 7 if hi in on else 4 if hi > on[0] else 2 if hi > on[1] else 1
    elif any(on.count(r) > 1 for r in hits):
        made = 6
    elif len(hits) == 2:
        made = 5
    elif hits:
        made = 3 if hits[0] == on[0] else 2 if hits[0] == on[1] else 1
    else:
        made = 0
    suits = [[c & 3 for c in board].count(s) for s in range(4)]
    flush = max((suits[s] + n for s in range(4) for n in [[c & 3 for c in hole].count(s)] if n), default=0)
    mine, theirs = _straight_outs([hi, lo, *on]), _straight_outs(on)
    if mine == 13 and theirs != 13:
        made = max(made, 8)
    if flush >= 5:
        made = max(made, 9)
    outs = 0 if mine == 13 or len(board) == 5 else max(0, mine - (theirs if theirs != 13 else mine))
    kicker = hi if not hits or hits[0] != hi else lo
    return made, kicker, outs, flush, max(suits), int(paired), on[0]


def features(v):
    price = v.owed / (v.pot + v.owed)
    common = [price, v.left / v.pot, v.against, v.behind, v.level]
    a, b = v.deal.holes[v.seat]
    if v.street == 0:
        hi, lo = max(a >> 2, b >> 2), min(a >> 2, b >> 2)
        return [*common, v.deal.pre[v.seat], hi, lo, int(a & 3 == b & 3), hi - lo, v.limpers, v.current,
                v.n - 1 - v.seat, int(v.entered)]
    key = "shape", v.seat, v.street
    found = v.deal._strength.get(key)
    if found is None:
        found = v.deal._strength[key] = shape((a, b), v.deal.board[:v.street + 2])
    return [*common, v.deal.strength(v.seat, v.street), v.street, int(v.lead), v.pot, v.past[0], sum(v.past[1:]), *found]


def value(trees, x):
    """What each move is worth compared with the first one, averaged over the trees."""
    total = None
    for node in trees:
        while len(node) == 4:  # feature, edge, at or below, above
            node = node[2] if x[node[0]] <= node[1] else node[3]
        total = node[0] if total is None else [p + q for p, q in zip(total, node[0])]
    return total


def player(model, rules):
    """A strategy for arena.play. Stages without trees follow `rules`."""
    def act(v):
        kind = stage(v)
        if not model.get(kind):
            return rules(v)
        worth = value(model[kind], features(v))
        return size(v, MOVES[kind][max(moves(v), key=lambda j: worth[j])])
    return act


@lru_cache(1)
def learned():
    return json.loads(PATH.read_text()) if PATH.exists() else {}


# ---------------------------------------------------------------- growing trees


def bins(rows, count=24):
    """Edges that split each feature into roughly equal groups."""
    out = []
    for f in range(len(rows[0])):
        xs = sorted(r[f] for r in rows)
        edges = sorted({xs[len(xs) * i // count] for i in range(1, count)} - {xs[-1]})
        out.append(edges)
    return out


def grow(rows, worth, rng, leaf=300, depth=9, tries=8):
    """One regression tree. `rows` hold bin numbers; `worth` holds each move's result over the first."""
    k, width = len(worth[0]), max(map(max, rows)) + 1

    def node(ids, left):
        n = len(ids)
        sums = [sum(worth[i][a] for i in ids) for a in range(k)]
        end = [[round(s / n, 3) for s in sums]]
        if left == 0 or n < 2 * leaf:
            return end
        best, base = (0, None, None), sum(s * s for s in sums) / n
        for f in rng.sample(range(len(rows[0])), tries):
            count, total = [0] * width, [[0.0] * width for _ in range(k)]
            for i in ids:
                count[rows[i][f]] += 1
            for a in range(1, k):
                t = total[a]
                for i in ids:
                    t[rows[i][f]] += worth[i][a]
            m, part = 0, [0.0] * k
            for b in range(width - 1):
                m += count[b]
                for a in range(1, k):
                    part[a] += total[a][b]
                if count[b] and m >= leaf and n - m >= leaf:
                    gain = sum(p * p / m + (s - p) ** 2 / (n - m) for p, s in zip(part, sums)) - base
                    if gain > best[0]:
                        best = gain, f, b
        if best[1] is None:
            return end
        _, f, b = best
        return [f, b, node([i for i in ids if rows[i][f] <= b], left - 1),
                node([i for i in ids if rows[i][f] > b], left - 1)]

    return node(list(range(len(rows))), depth)


def unbin(tree, edges):
    if len(tree) != 4:
        return tree
    f, b, low, high = tree
    return [f, edges[f][b], unbin(low, edges), unbin(high, edges)]
