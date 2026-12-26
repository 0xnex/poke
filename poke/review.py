"""Judge each hero decision in a finished hand."""
from .cards import equity, fmt, parse_range, show

# Starting assumptions, on the loose side. Override with 'range SEAT: ...' lines.
DEFAULTS = {
    "open": "22+, A2s+, K8s+, Q9s+, J9s+, T8s+, 97s+, 86s+, 75s+, 65s, 54s, A8o+, KTo+, QTo+, JTo",
    "3bet": "99+, AJs+, KQs, AQo+",
    "call": "22-JJ, A2s-AQs, K8s+, Q9s+, J8s+, T8s+, 97s+, 86s+, 75s+, 64s+, 54s, A9o-AQo, KTo+, QTo+, JTo",
    "call3bet": "66-QQ, ATs+, KJs+, QJs, JTs, AQo+",
    "limp": "22-99, A2s-ATs, K2s+, Q6s+, J7s+, T7s+, 96s+, 85s+, 74s+, 64s+, 53s+, "
            "A2o-ATo, K8o+, Q9o+, J9o+, T9o",
    "blind": "any",
}
MARGIN = 0.05


def range_for(h, seat, street):
    """(range text, whether it is only a default)."""
    text = h.ranges.get((seat, street)) or h.ranges.get((seat, None))
    return (text, False) if text else (DEFAULTS[h.preflop_role.get(seat, "blind")], True)


def judge(h, d):
    """Return a dict: equity, need, flag (True for a likely mistake), comment."""
    out = {"equity": None, "need": None, "actual": None, "flag": False, "comment": "", "assumed": []}
    if d.to_call:
        out["need"] = d.to_call / (d.pot + d.to_call)
    if not d.opponents:
        out["comment"] = "No one has entered the pot, so there's no range to compare against."
        return out
    ranges = []
    for seat in d.opponents:
        text, assumed = range_for(h, seat, d.street)
        ranges.append(parse_range(text))
        if assumed:
            out["assumed"].append(seat)
    eq = out["equity"] = equity(h.cards, ranges, d.board)
    if all(o in h.shown for o in d.opponents):
        out["actual"] = equity(h.cards, [[tuple(h.shown[o])] for o in d.opponents], d.board)
    need, fair = out["need"], 1 / (len(d.opponents) + 1)
    final = d.street == "river" or d.to_call >= d.stack
    if d.action == "call":
        if eq < need - MARGIN:
            out["flag"] = True
            out["comment"] = "Likely too loose: not enough equity for the price."
            if not final:
                out["comment"] += " Only good if you win enough extra when you hit."
        elif eq > (0.7 if len(d.opponents) == 1 else fair + 0.25) and d.stack > d.to_call:
            out["comment"] = "Good call, but you're well ahead of this range. Consider raising for value."
        else:
            out["comment"] = "The price supports a call." if eq >= need else "Close to break-even."
    elif d.action == "fold":
        if not d.to_call:
            out["flag"], out["comment"] = True, "You could have checked for free."
        elif eq > need + MARGIN:
            out["flag"] = final
            out["comment"] = ("Likely too tight: you had the equity to call." if final else
                              "You had the raw equity to call, though later bets can make that hard to realize.")
        else:
            out["comment"] = "Good fold against this range."
    elif d.action == "check":
        if eq > fair + 0.2:
            out["comment"] = "You're ahead of this range. Consider betting for value."
        else:
            out["comment"] = "Reasonable check."
    else:
        # Risking `amount` to win `pot`, if everyone folds.
        fold_need = d.amount / (d.amount + d.pot)
        size = (d.amount - d.to_call) / (d.pot + d.to_call)
        out["comment"] = f"Size: {size:.0%} of pot. As a pure bluff it needs folds {fold_need:.0%} of the time. "
        out["comment"] += ("Ahead of the range before they respond, so it works as a value bet if worse hands call."
                           if eq > fair + 0.05 else
                           "Not ahead of the range, so it relies on folds or improving.")
    return out


def review(h):
    return [(d, judge(h, d)) for d in h.decisions]


def report(h):
    bb = h.blinds[1]
    lines = [f"{h.hero} with {show(h.cards)}   result {'+' if h.result > 0 else ''}{fmt(h.result)} ({h.result / bb:+.1f} bb)"]
    assumed = {}
    for d, j in review(h):
        act = f"{d.action} to {fmt(d.raise_to)}" if d.action == "raise" else (
            f"{d.action} {fmt(d.amount)}" if d.amount else d.action)
        lines += ["", f"{'!!' if j['flag'] else '  '} {d.street.upper()} {show(d.board)}".rstrip() + f"  ->  {act}"]
        facts = [f"pot {fmt(d.pot)}"]
        if d.to_call:
            facts.append(f"to call {fmt(d.to_call)}")
            facts.append(f"need {j['need']:.0%}")
        if j["equity"] is not None:
            facts.append(f"equity {j['equity']:.0%} vs {', '.join(d.opponents)}")
        if j["actual"] is not None:
            facts.append(f"{j['actual']:.0%} vs cards shown")
        lines += ["     " + " | ".join(facts), "     " + j["comment"]]
        for seat in j["assumed"]:
            assumed[seat] = h.preflop_role.get(seat, "blind")
    if assumed:
        lines += ["", "Default ranges used (add 'range SEAT: ...' to replace them):"]
        lines += [f"  {s} ({role}): {DEFAULTS[role]}" for s, role in assumed.items()]
    if h.notes:
        lines += ["", f"Notes: {h.notes}"]
    return "\n".join(lines)
