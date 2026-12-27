"""Bots playing each other until one has all the points, with every card and decision shown.

The page keeps the score and asks for one hand at a time; the server only plays it. Amounts are points.
"""
import math
import secrets

from . import arena, brain, practice
from .cards import rank, show

START, BIG = 2000, 8  # points per bot, and the big blind; the small blind is half
CHAIRS = (("Our model", "model"), ("Rosa", "loose"), ("Theo", "tight"), ("Lena", "loose"), ("Max", "wild"), ("Ivan", "loose"))
MADE = ("high card", "a pair", "two pair", "three of a kind", "a straight", "a flush", "a full house", "four of a kind",
        "a straight flush")
SEATS = {2: ("BTN", "BB"), 3: ("BTN", "SB", "BB"), 4: ("CO", "BTN", "SB", "BB"), 5: ("HJ", "CO", "BTN", "SB", "BB"), 6: practice.SEATS}


def _order(points, button):
    """(chairs in the order they act before the flop, the button's chair)."""
    n = len(points)
    alive = [c for c in ((button + k) % n for k in range(n)) if points[c]]
    button = alive[0]
    return (alive if len(alive) == 2 else alive[3:] + alive[:3]), button


def _options(v):
    """Our model's estimate for each move after the flop, in points against folding or checking."""
    kind = brain.stage(v)
    trees = brain.learned().get(kind)
    if not trees:
        return None
    worth, allowed = brain.value(trees, brain.features(v)), brain.moves(v)
    best = max(allowed, key=lambda j: worth[j])
    out = []
    for j in allowed:
        move = brain.MOVES[kind][j]
        name = "Fold" if move is None else ("Call" if v.owed > 0 else "Check") if not move else "Raise" if kind == "face" else (
            f"Bet {move:.0%} of the pot")
        out.append({"name": name, "worth": worth[j] / len(trees) * BIG, "chosen": j == best})
    return out


def _whole(start, net):
    """Scores after the hand in whole points; odd points from split pots go to the largest fractions."""
    exact = [s + x * BIG for s, x in zip(start, net)]
    out = [math.floor(x + 1e-6) for x in exact]
    for i in sorted(range(len(out)), key=lambda i: out[i] - exact[i])[:sum(start) - sum(out)]:
        out[i] += 1
    return out


def hand(points, button, seed=None):
    """Play one hand. `points` has one score per chair, 0 for a bot that is out."""
    size = len(CHAIRS)
    if (not isinstance(points, list) or len(points) != size or any(type(x) is not int or x < 0 for x in points)
            or sum(points) != START * size or type(button) is not int or not 0 <= button < size):
        raise ValueError("bad table")
    if sum(x > 0 for x in points) < 2:
        raise practice.Illegal("This game is over. Start a new one.")
    return run(CHAIRS, points, button, seed, lambda chair, *_: house(CHAIRS[chair][1]))


def house(style):
    return practice.coach() if style == "model" else practice.foes()[style]


def run(chairs, points, button, seed, sit):
    """Play one hand with any bots: `sit(chair, order, events)` returns the strategy for a chair."""
    size = len(chairs)
    order, button = _order(points, button)
    n = len(order)
    deal = arena.Deal(secrets.randbits(128) if seed is None else seed, n)
    views, events = [], []

    def noted(bot):
        def act(v):
            views.append(v)
            return bot(v)
        return act

    bots = [noted(sit(c, order, events)) for c in order]
    net = arena.play(deal, bots, events, [points[c] / BIG for c in order])

    left, bets, folded, frames = list(points), [0] * size, [], []

    def frame(street, **more):
        frames.append({"street": arena.STREETS[street], "board": show(deal.board[:street and street + 2]).split(),
                       "pot": sum(points) - sum(left), "points": list(left), "bets": list(bets), "folded": list(folded), **more})

    for chair, blind in zip(order[-2:], (BIG // 2, BIG)):
        bets[chair] = min(blind, points[chair])
        left[chair] -= bets[chair]
    street = 0
    frame(0, text="Blinds are in.")
    for e, v in zip(events, views):
        while street < v.street:
            street, bets = street + 1, [0] * size
            frame(street, text=f"The {arena.STREETS[street]} is dealt.")
        chair, add = order[e.seat], round(e.add * BIG)
        left[chair] -= add
        bets[chair] += add
        if e.verb == "fold":
            folded.append(chair)
        model = chairs[chair][1] == "model"
        frame(street, actor=chair, verb=e.verb, amount=bets[chair] if e.verb in ("bet", "raise") else add,
              all_in=e.verb != "fold" and left[chair] == 0,
              strength=v.deal.strength(v.seat, v.street) if v.street else v.deal.pre[v.seat],
              options=_options(v) if model and v.street else None)
    live = [i for i in range(n) if order[i] not in folded]
    if len(live) > 1:
        while street < 3:
            street, bets = street + 1, [0] * size
            frame(street, text=f"The {arena.STREETS[street]} is dealt.")
    after = list(points)
    for c, x in zip(order, _whole([points[c] for c in order], net)):
        after[c] = x
    frame(street, over=True, net=[a - b for a, b in zip(after, points)])
    frames[-1].update(points=after, bets=[0] * size)
    made = {order[i]: MADE[rank(deal.holes[i] + deal.board)[0]] for i in live} if len(live) > 1 else {}
    players = [c for c in range(size) if points[c]]
    return {"button": button, "next": next(c for c in ((button + k) % size for k in range(1, size + 1)) if after[c]),
            "frames": frames, "points": after, "made": made,
            "seats": [{"name": chairs[c][0], "style": chairs[c][1], "playing": c in players,
                       "pos": SEATS[n][order.index(c)] if c in players else None,
                       "cards": show(deal.holes[order.index(c)]).split() if c in players else []} for c in range(size)]}


def ahead(points, button, hands):
    """Play up to `hands` hands, stopping when one bot has everything; returns the last one."""
    if type(hands) is not int or not 1 <= hands <= 500:
        raise ValueError("bad count")
    for played in range(1, hands + 1):
        last = hand(points, button)
        points, button = last["points"], last["next"]
        if max(points) == sum(points):
            break
    return {"ready": True, "played": played, **last}
