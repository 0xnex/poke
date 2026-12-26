"""Cards, ranges, hand ranking and equity. A card is an int: rank * 4 + suit."""
import random
from itertools import combinations

RANKS, SUITS = "23456789TJQKA", "cdhs"
DECK = range(52)


def parse_cards(text):
    text = text.replace(" ", "").replace("10", "T")
    if len(text) % 2:
        raise ValueError(f"bad cards: {text!r}")
    out = []
    for i in range(0, len(text), 2):
        r, s = text[i].upper(), text[i + 1].lower()
        if r not in RANKS or s not in SUITS:
            raise ValueError(f"bad card: {text[i:i+2]!r} (write cards like Ah, Td, 7c)")
        out.append(RANKS.index(r) * 4 + SUITS.index(s))
    if len(set(out)) != len(out):
        raise ValueError(f"duplicate card in {text!r}")
    return out


def show(cards):
    return " ".join(RANKS[c >> 2] + SUITS[c & 3] for c in cards)


def fmt(x):
    """Chips without rounding or exponents: 6, 2.5, 1250000."""
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _straight(mask):
    """Highest card of a straight in a rank bitmask, or -1."""
    for hi in range(12, 3, -1):
        if (mask >> (hi - 4)) & 31 == 31:
            return hi
    return 3 if mask & 0x100F == 0x100F else -1


def _top(mask, n):
    out = []
    for r in range(12, -1, -1):
        if mask >> r & 1:
            out.append(r)
            if len(out) == n:
                break
    return tuple(out)


def rank(cards):
    """Best five-card hand from 5-7 cards, as a comparable tuple."""
    counts, suits, mask = [0] * 13, [0] * 4, 0
    for c in cards:
        counts[c >> 2] += 1
        suits[c & 3] |= 1 << (c >> 2)
        mask |= 1 << (c >> 2)
    flush = next((m for m in suits if bin(m).count("1") >= 5), 0)
    if flush and (hi := _straight(flush)) >= 0:
        return (8, hi)
    quads = [r for r in range(12, -1, -1) if counts[r] == 4]
    trips = [r for r in range(12, -1, -1) if counts[r] == 3]
    pairs = [r for r in range(12, -1, -1) if counts[r] == 2]
    if quads:
        return (7, quads[0], *_top(mask & ~(1 << quads[0]), 1))
    if trips and (len(trips) > 1 or pairs):
        return (6, trips[0], max(trips[1:2] + pairs[:1]))
    if flush:
        return (5, *_top(flush, 5))
    if (hi := _straight(mask)) >= 0:
        return (4, hi)
    if trips:
        return (3, trips[0], *_top(mask & ~(1 << trips[0]), 2))
    if len(pairs) > 1:
        a, b = pairs[:2]
        return (2, a, b, *_top(mask & ~(1 << a) & ~(1 << b), 1))
    if pairs:
        return (1, pairs[0], *_top(mask & ~(1 << pairs[0]), 3))
    return (0, *_top(mask, 5))


def _combos(hi, lo, kind):
    if hi == lo:
        return {tuple(sorted(c)) for c in combinations([hi * 4 + s for s in range(4)], 2)}
    return {
        tuple(sorted((hi * 4 + a, lo * 4 + b)))
        for a in range(4) for b in range(4)
        if not (kind == "s" and a != b) and not (kind == "o" and a == b)
    }


def parse_range(text):
    """'22+, A2s+, KTo+, 76s, T9, 55-88, AhKh, any' -> sorted list of combos."""
    out = set()
    for tok in text.replace(" ", "").split(","):
        if not tok:
            continue
        try:
            out |= _range_token(tok)
        except (ValueError, IndexError):
            raise ValueError(f"bad range item: {tok!r}") from None
    if not out:
        raise ValueError("empty range")
    return sorted(out)


def _range_token(tok):
    if tok.lower() in ("any", "random"):
        return set(combinations(DECK, 2))
    if len(tok) == 4 and tok[1] in SUITS and tok[3] in SUITS:
        return {tuple(sorted(parse_cards(tok)))}
    if "-" in tok:
        a, b = (sorted((RANKS.index(p[0].upper()), RANKS.index(p[1].upper()))) + [p[2:].lower()]
                for p in tok.split("-"))
        if a[0] == a[1] and b[0] == b[1] and a[2] == b[2] == "":
            pairs = range(min(a[0], b[0]), max(a[0], b[0]) + 1)
            return set().union(*(_combos(r, r, "") for r in pairs))
        if a[1] == b[1] and a[2] == b[2] and a[2] in ("", "s", "o") and max(a[0], b[0]) < a[1]:
            lows = range(min(a[0], b[0]), max(a[0], b[0]) + 1)
            return set().union(*(_combos(a[1], r, a[2]) for r in lows))
        raise ValueError
    plus = tok.endswith("+")
    core = tok.rstrip("+")
    lo, hi = sorted((RANKS.index(core[0].upper()), RANKS.index(core[1].upper())))
    kind = core[2:].lower()
    if kind not in ("", "s", "o") or (lo == hi and kind):
        raise ValueError
    if not plus:
        return _combos(hi, lo, kind)
    if lo == hi:
        return set().union(*(_combos(r, r, "") for r in range(lo, 13)))
    return set().union(*(_combos(hi, r, kind) for r in range(lo, hi)))


def equity(hero, ranges, board=(), trials=12000, seed=1):
    """Hero's pot share (0-1) against one or more ranges (lists of combos).

    Exact heads-up on the river, Monte Carlo otherwise (about +/-1% at default trials).
    """
    dead = set(hero) | set(board)
    live = [[c for c in r if not dead & set(c)] for r in ranges]
    if not live or not all(live):
        raise ValueError("a range has no combos left after removing known cards")
    hero, board = tuple(hero), tuple(board)
    if len(live) == 1 and len(board) == 5:
        mine = rank(hero + board)
        theirs = [rank(c + board) for c in live[0]]
        return sum(1 if mine > t else 0.5 if mine == t else 0 for t in theirs) / len(theirs)
    rng = random.Random(seed)
    rest = [c for c in DECK if c not in dead]
    need = 5 - len(board)
    share = done = attempts = 0
    while done < trials:
        attempts += 1
        if attempts > trials * 50:
            raise ValueError("ranges overlap too much to deal")
        opp = [rng.choice(r) for r in live]
        used = {c for o in opp for c in o}
        if len(used) < 2 * len(opp):
            continue
        run = []
        while len(run) < need:
            c = rng.choice(rest)
            if c not in used:
                used.add(c)
                run.append(c)
        full = board + tuple(run)
        mine = rank(hero + full)
        theirs = [rank(o + full) for o in opp]
        best = max(theirs)
        if mine > best:
            share += 1
        elif mine == best:
            share += 1 / (1 + theirs.count(best))
        done += 1
    return share / trials
