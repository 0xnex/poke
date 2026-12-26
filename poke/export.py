"""Write a hand as a PokerStars-style history, the format GTOpen's My Hands reads."""
import re

from .cards import fmt, show
from .hand import SEATS


def to_history(h, name):
    """`name` gives the hand its id and, for hand-YYYYMMDD-HHMMSS, its date."""
    order = [s for s in SEATS if s in h.stacks]
    who = {s: "Hero" if s == h.hero else s for s in order}
    stamp = re.search(r"(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)", name)
    date = " - {}/{}/{} {}:{}:{}".format(*stamp.groups()) if stamp else ""
    ident = "".join(stamp.groups()) if stamp else re.sub(r"[^A-Za-z0-9-]", "-", name)
    small, big = map(fmt, h.blinds)
    heads_up = len(order) == 2
    button = 1 if heads_up else len(order) - 2
    out = [f"Poke Hand #{ident}: Hold'em No Limit ({small}/{big}){date}",
           f"Table 'poke' {len(order)}-max Seat #{button} is the button"]
    out += [f"Seat {i}: {who[s]} ({fmt(h.stacks[s])} in chips)" for i, s in enumerate(order, 1)]
    left = dict(h.stacks)

    def post(seat, what, chips):
        chips = min(chips, left[seat])
        left[seat] -= chips
        if chips > 0:
            out.append(f"{who[seat]}: posts {what} {fmt(chips)}")

    if h.ante:
        for s in order:
            post(s, "the ante", h.ante)
    post(order[-2], "small blind", h.blinds[0])
    post(order[-1], "big blind", h.blinds[1])
    out += ["*** HOLE CARDS ***", f"Dealt to Hero [{show(h.cards)}]"]

    for street, n in (("preflop", 0), ("flop", 3), ("turn", 4), ("river", 5)):
        if n and len(h.board) >= n:
            old = "" if n == 3 else f"[{show(h.board[:n - 1])}] "
            out.append(f"*** {street.upper()} *** {old}[{show(h.board[0 if n == 3 else n - 1:n])}]")
        facing = h.blinds[1] if not n else 0
        for e in (e for e in h.events if e.street == street):
            text = {"fold": "folds", "check": "checks", "call": f"calls {fmt(e.add)}",
                    "bet": f"bets {fmt(e.add)}",
                    "raise": f"raises {fmt(e.to - facing)} to {fmt(e.to)}"}[e.verb]
            out.append(f"{who[e.seat]}: {text}" + (" and is all-in" if e.allin and e.add else ""))
            facing = max(facing, e.to)

    if len(h.alive) > 1:
        out.append("*** SHOW DOWN ***")
        for s in h.alive:
            cards = h.cards if s == h.hero else h.shown.get(s)
            if cards:
                out.append(f"{who[s]}: shows [{show(cards)}]")
    # Chips nobody matched go back to the bettor and aren't part of the pot.
    top, second = sorted(h.invested.values(), reverse=True)[:2]
    unmatched = top - second if h.invested[h.hero] == top else 0
    won = h.result + h.invested[h.hero] - unmatched
    others = [s for s in h.alive if s != h.hero]
    if won > 0.005:
        out.append(f"Hero collected {fmt(won)} from pot")
    elif len(others) == 1:
        out.append(f"{who[others[0]]} collected {fmt(sum(h.invested.values()) - (top - second))} from pot")
    return "\n".join(out)
