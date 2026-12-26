"""Opponent model: action frequencies from finished hands, blended with a prior.

Every number is times done / times there was a chance, because someone can play a hundred
hands and face only a few river bets.
"""
from collections import defaultdict

from .population import learned

PRIOR_WEIGHT = 20  # the prior counts as this many chances
POOL = "(everyone)"
# Loose players at real 25NL and 50NL tables, measured by tools/learn.py.
_LOOSE = learned()["loose"]["stats"]
STATS = {
    "vpip": ("Plays a hand (VPIP)", _LOOSE["vpip"]),
    "pfr": ("Raises before the flop (PFR)", _LOOSE["pfr"]),
    "threebet": ("3-bets an open", _LOOSE["threebet"]),
    "fold_to_3bet": ("Folds an open to a 3-bet", _LOOSE["fold_to_3bet"]),
    "cbet": ("Bets the flop after raising", _LOOSE["cbet"]),
    "fold_flop": ("Folds to a flop bet", _LOOSE["fold_flop"]),
    "fold_turn": ("Folds to a turn bet", _LOOSE["fold_turn"]),
    "fold_river": ("Folds to a river bet", _LOOSE["fold_river"]),
}


def observe(h):
    """Yield (seat, stat, did it) for every chance in one hand."""
    entered, raised, chance = {}, set(), set()
    aggressor = opener = None
    for e in h.events:
        if e.street == "preflop":
            put_in = e.verb in ("call", "raise")
            entered[e.seat] = entered.get(e.seat, False) or put_in
            if e.level == 1 and e.seat != opener and e.seat not in chance:
                chance.add(e.seat)
                yield e.seat, "threebet", e.verb == "raise"
            if e.level == 2 and e.seat == opener:
                yield e.seat, "fold_to_3bet", e.verb == "fold"
            if e.verb == "raise":
                raised.add(e.seat)
                aggressor = e.seat
                if e.level == 0:
                    opener = e.seat
        else:
            if e.street == "flop" and e.seat == aggressor and e.level == 0:
                yield e.seat, "cbet", e.verb == "bet"
            if e.level == 1:
                yield e.seat, f"fold_{e.street}", e.verb == "fold"
    for seat, played in entered.items():
        yield seat, "vpip", played
        yield seat, "pfr", seat in raised


def build(hands):
    """{player: {stat: [times done, chances]}, ...} for opponents, plus everyone pooled."""
    model = defaultdict(lambda: {k: [0, 0] for k in STATS})
    for h in hands:
        for seat, stat, did in observe(h):
            if seat == h.hero:
                continue
            for name in {POOL, h.players.get(seat, POOL)}:
                model[name][stat][0] += did
                model[name][stat][1] += 1
    return dict(model)


def estimate(done, chances, prior, weight=PRIOR_WEIGHT):
    return (weight * prior + done) / (weight + chances)


def priors_for(model, name):
    """The pool starts from the published averages; a player starts from the pool."""
    base = {k: p for k, (_, p) in STATS.items()}
    if name == POOL:
        return base
    return {k: estimate(*model[POOL][k], base[k]) for k in STATS}


def report(model, player=None):
    if not model:
        return "No opponents to learn from yet. Add hands with: python3 -m poke new"
    if player and player not in model:
        return f"No hands with {player!r}. Known: {', '.join(sorted(set(model) - {POOL})) or 'none'}"
    names = [player] if player else sorted(model, key=lambda n: (n != POOL, -model[n]["vpip"][1]))
    out = []
    for name in names:
        priors = priors_for(model, name)
        out += [f"{name}: {model[name]['vpip'][1]} hands seen",
                f"  {'':<30}{'seen':>9}  {'prior':>5}  estimate"]
        for k, (label, _) in STATS.items():
            done, chances = model[name][k]
            thin = "  (mostly prior)" if chances < PRIOR_WEIGHT else ""
            out.append(f"  {label:<30}{f'{done}/{chances}':>9}  {priors[k]:>5.0%}  "
                       f"{estimate(done, chances, priors[k]):>8.0%}{thin}")
        out.append("")
    out.append("Only reliable if you enter every hand of a session, not just the big pots.")
    return "\n".join(out)
