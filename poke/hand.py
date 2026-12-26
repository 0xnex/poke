"""Parse a finished hand from text and replay the betting."""
import re
from collections import namedtuple
from dataclasses import dataclass, field

from .cards import fmt, parse_cards, parse_range

STREETS = ("preflop", "flop", "turn", "river")
SEATS = ("UTG", "UTG1", "UTG2", "MP", "LJ", "HJ", "CO", "BTN", "SB", "BB")  # preflop order
SEAT_ALIASES = {"UTG+1": "UTG1", "UTG+2": "UTG2", "BU": "BTN", "BUTTON": "BTN"}
ALIASES = {"f": "fold", "x": "check", "k": "check", "c": "call", "b": "bet", "r": "raise",
           "a": "allin", "all-in": "allin", "folds": "fold", "checks": "check",
           "calls": "call", "bets": "bet", "raises": "raise"}


class HandError(ValueError):
    pass


# One action. add: chips put in; to: total in on this street afterwards; owed: what a
# call cost; level: bets and raises made on the street before it (blinds don't count).
Event = namedtuple("Event", "street seat verb add to owed level allin")


def seat_name(text):
    name = text.strip().upper()
    name = SEAT_ALIASES.get(name, name)
    if name not in SEATS:
        raise HandError(f"unknown seat {text.strip()!r}: use {', '.join(SEATS)}")
    return name


@dataclass
class Decision:
    street: str
    board: list
    action: str
    amount: float      # chips added by this action
    pot: float         # chips hero can win before acting (side pots excluded)
    to_call: float     # capped at hero's stack
    stack: float       # behind, before acting
    opponents: list    # opponents known to be in the hand
    raise_to: float = 0


@dataclass
class Hand:
    hero: str = ""
    cards: list = field(default_factory=list)
    blinds: tuple = ()
    ante: float = 0
    stacks: dict = field(default_factory=dict)
    board: list = field(default_factory=list)
    actions: dict = field(default_factory=dict)
    ranges: dict = field(default_factory=dict)   # (player, street or None) -> range text
    shown: dict = field(default_factory=dict)
    result: float = None
    notes: str = ""
    decisions: list = field(default_factory=list)
    preflop_role: dict = field(default_factory=dict)
    players: dict = field(default_factory=dict)  # seat -> your name for the player
    events: list = field(default_factory=list)
    invested: dict = field(default_factory=dict)
    alive: list = field(default_factory=list)    # seats still in at the end

    @property
    def alive_at_flop(self):
        out = {e.seat for e in self.events if e.street == "preflop" and e.verb == "fold"}
        return [s for s in self.stacks if s not in out]


def _num(text, what):
    try:
        return float(text.replace(",", ""))
    except ValueError:
        raise HandError(f"{what}: {text!r} is not a number") from None


def _parse_actions(text, street):
    out = []
    for item in filter(None, (p.strip() for p in re.split(r"[,;](?!\d{3})", text))):
        parts = item.split()
        if len(parts) < 2:
            raise HandError(f"{street}: {item!r} should look like 'CO raise 6'")
        verb = ALIASES.get(parts[1].lower(), parts[1].lower())
        if verb not in ("fold", "check", "call", "bet", "raise", "allin"):
            raise HandError(f"{street}: unknown action {parts[1]!r}")
        amount = None
        if verb in ("bet", "raise"):
            nums = [p for p in parts[2:] if p.lower() != "to"]
            if len(nums) != 1:
                raise HandError(f"{street}: {item!r} needs one amount (raises are the total 'raise to')")
            amount = _num(nums[0], street)
        out.append((seat_name(parts[0]), verb, amount))
    return out


def parse(text):
    h = Hand()
    try:
        for raw in text.splitlines():
            line = raw.split("#")[0].strip()
            if not line:
                continue
            if ":" not in line:
                raise HandError(f"expected 'name: value', got {line!r}")
            key, val = (p.strip() for p in line.split(":", 1))
            words = key.lower().split()
            if not words:
                raise HandError(f"missing name in {line!r}")
            name = words[0]
            if name == "blinds":
                h.blinds = tuple(_num(p, "blinds") for p in val.split("/"))
                if len(h.blinds) != 2:
                    raise HandError("blinds should look like 1/2")
            elif name == "ante":
                h.ante = _num(val, "ante")
            elif name == "hero":
                seat, _, cards = val.partition(" ")
                h.hero, h.cards = seat_name(seat), parse_cards(cards)
                if len(h.cards) != 2:
                    raise HandError("hero should look like: BTN AhKd")
            elif name == "seats":
                for part in re.split(r",(?!\d{3})", val):
                    bits = part.split("=")
                    if len(bits) != 2:
                        raise HandError("seats should look like: BTN=200, SB=180, BB=200")
                    seat = seat_name(bits[0])
                    if seat in h.stacks:
                        raise HandError(f"seat {seat} is listed twice")
                    h.stacks[seat] = _num(bits[1].strip(), "seats")
            elif name == "players":
                for part in val.split(","):
                    seat, eq, who = part.partition("=")
                    if not eq or not who.strip():
                        raise HandError("players should look like: CO=joe, BB=fish22")
                    h.players[seat_name(seat)] = who.strip()
            elif name in STREETS:
                if name != "preflop":
                    cards = parse_cards("".join(words[1:]))
                    if len(h.board) != {"flop": 0, "turn": 3, "river": 4}[name]:
                        raise HandError(f"{name} is out of order")
                    if len(cards) != (3 if name == "flop" else 1):
                        raise HandError(f"wrong number of cards for the {name}")
                    h.board += cards
                h.actions[name] = _parse_actions(val, name)
            elif name == "range":
                if len(words) not in (2, 3) or (len(words) == 3 and words[2] not in STREETS):
                    raise HandError("range should look like 'range CO: 22+, ATs+' or 'range CO river: ...'")
                parse_range(val)
                h.ranges[seat_name(words[1]), words[2] if len(words) == 3 else None] = val
            elif name == "shows":
                seat, _, cards = val.partition(" ")
                h.shown[seat_name(seat)] = parse_cards(cards)
                if len(h.shown[seat_name(seat)]) != 2:
                    raise HandError("shows should look like: CO QsQd")
            elif name == "result":
                h.result = _num(val, "result")
            elif name == "notes":
                h.notes = val
            else:
                raise HandError(f"unknown line {key!r}")
    except HandError:
        raise
    except ValueError as e:
        raise HandError(str(e)) from None
    _check(h)
    _replay(h)
    return h


def _check(h):
    for name, ok in (("blinds", h.blinds), ("hero", h.hero), ("seats", h.stacks),
                     ("preflop", "preflop" in h.actions)):
        if not ok:
            raise HandError(f"missing '{name}' line")
    if h.result is None:
        raise HandError("missing 'result' line: this reviews finished hands only, "
                        "so add your net chips won or lost")
    if h.blinds[1] <= 0:
        raise HandError("the big blind must be more than 0")
    if h.hero not in h.stacks:
        raise HandError(f"hero seat {h.hero} is not in seats")
    if "BB" not in h.stacks or ("SB" not in h.stacks and set(h.stacks) != {"BTN", "BB"}):
        raise HandError("seats must include SB and BB (heads-up: BTN and BB)")
    if min(h.stacks.values()) <= 0:
        raise HandError("every stack must be more than 0")
    named = {p for p, _ in h.ranges} | set(h.shown) | set(h.players)
    if named - set(h.stacks):
        raise HandError(f"not in seats: {', '.join(sorted(named - set(h.stacks)))}")
    known = h.cards + h.board + [c for p, cs in h.shown.items() if p != h.hero for c in cs]
    if len(set(known)) != len(known):
        raise HandError("the same card appears twice")


def _fill_folds(h):
    """Add the preflop folds of seats that were left out, at their turn."""
    order = [s for s in SEATS if s in h.stacks]
    given = h.actions["preflop"]
    silent = [s for s in order if s not in {p for p, _, _ in given}]
    out, seen = [], set()
    for action in given:
        p = action[0]
        while silent and p in order and (p in seen or order.index(silent[0]) < order.index(p)):
            out.append((silent.pop(0), "fold", None))
        out.append(action)
        seen.add(p)
    folds = sum(verb == "fold" for _, verb, _ in out)
    while silent and folds < len(order) - 1:
        out.append((silent.pop(0), "fold", None))
        folds += 1
    return out, set(order) - {p for p, _, _ in given}


def _next(order, last, out):
    """Whose turn it is after `last` (None at the start of a street)."""
    at = order.index(last) + 1 if last else 0
    return next((p for p in order[at:] + order[:at] if p not in out), None)


def _replay(h):
    preflop, silent = _fill_folds(h)
    preflop_order = [s for s in SEATS if s in h.stacks]
    # After the flop the blinds act first; heads-up, the big blind does.
    later_order = preflop_order[-2:] + preflop_order[:-2]
    if len(preflop_order) == 2:
        later_order = preflop_order[::-1]
    total = {p: min(h.ante, s) for p, s in h.stacks.items()}
    street_in = dict.fromkeys(h.stacks, 0.0)
    folded, acted = set(), set()
    left = lambda p: h.stacks[p] - total[p]

    def put(p, amt):
        total[p] += amt
        street_in[p] += amt

    # Heads-up, the button posts the small blind.
    small = "SB" if "SB" in h.stacks else "BTN" if set(h.stacks) == {"BTN", "BB"} else None
    for seat, blind in ((small, h.blinds[0]), ("BB", h.blinds[1])):
        if seat in h.stacks:
            put(seat, min(blind, left(seat)))
    current = h.blinds[1]
    raises = 0
    for street in STREETS:
        if street not in h.actions:
            break
        if street != "preflop":
            street_in = dict.fromkeys(h.stacks, 0.0)
            current = 0.0
        board = h.board[:{"preflop": 0, "flop": 3, "turn": 4, "river": 5}[street]]
        moved, last, level = set(), None, 0
        order = later_order if street != "preflop" else preflop_order
        for p, verb, amt in preflop if street == "preflop" else h.actions[street]:
            where = f"{street}: {p} {verb}"
            if p not in h.stacks:
                raise HandError(f"{where}: {p} is not in seats")
            if p in folded:
                raise HandError(f"{where}: already folded")
            if left(p) <= 0:
                raise HandError(f"{where}: already all-in")
            turn = _next(order, last, folded | {s for s in h.stacks if left(s) <= 0})
            if p != turn:
                raise HandError(f"{where}: out of turn, {turn} acts next")
            owed = max(0.0, current - street_in[p])
            if p in moved and not owed:
                raise HandError(f"{where}: the betting on this street is already over")
            if verb == "fold" and not owed and p in silent and street == "preflop":
                raise HandError(f"preflop: {p} has nothing to call, so write '{p} check'")
            call = min(owed, left(p))
            if verb == "allin":
                target = street_in[p] + left(p)
                verb = "call" if target <= current else "raise" if current else "bet"
                amt = target
            if verb == "check" and owed:
                raise HandError(f"{where}: facing a bet of {fmt(owed)}")
            if verb == "call" and not owed:
                raise HandError(f"{where}: there is nothing to call")
            if verb == "bet" and current:
                raise HandError(f"{where}: there is already a bet, use raise")
            if verb == "raise" and not current:
                raise HandError(f"{where}: there is no bet to raise, use bet")
            if verb in ("bet", "raise") and amt <= current:
                raise HandError(f"{where}: must be more than {fmt(current)} (use the total 'raise to')")
            add = {"fold": 0, "check": 0, "call": call}.get(verb)
            if add is None:
                add = amt - street_in[p]
            if add > left(p) + 1e-9:
                raise HandError(f"{where}: only has {fmt(left(p))} left")
            if p == h.hero:
                cap = total[p] + call
                opps = [o for o in h.stacks if o != p and o not in folded
                        and (street != "preflop" or o in acted)]
                h.decisions.append(Decision(
                    street, board, verb, add, sum(min(t, cap) for t in total.values()),
                    call, left(p), opps, street_in[p] + add if verb in ("bet", "raise") else 0))
            put(p, add)
            h.events.append(Event(street, p, verb, add, street_in[p], owed, level, left(p) <= 1e-9))
            last = p
            if verb in ("bet", "raise"):
                current = amt
                level += 1
            if street == "preflop":
                if verb == "raise":
                    raises += 1
                    h.preflop_role[p] = "open" if raises == 1 else "3bet"
                elif verb == "call":
                    h.preflop_role[p] = ("limp" if not raises else "call" if raises == 1 else "call3bet")
            acted.add(p)
            moved.add(p)
            if verb == "fold":
                folded.add(p)
        alive = [p for p in h.stacks if p not in folded]
        if len(alive) == 1:
            break
        waiting = [p for p in alive if left(p) > 0 and street_in[p] < current]
        can_bet = [p for p in alive if left(p) > 0]
        if len(can_bet) > 1 or waiting:
            waiting += [p for p in can_bet if p not in moved and p not in waiting]
        later = STREETS[STREETS.index(street) + 1:]
        # Once hero has folded, the record may stop anywhere.
        if waiting and (h.hero not in folded or any(s in h.actions for s in later)):
            raise HandError(f"{street}: the action isn't finished ({', '.join(waiting)} still to act)")
    alive = [p for p in h.stacks if p not in folded]
    h.invested, h.alive = total, alive
    if h.hero in folded:
        if abs(h.result + total[h.hero]) > 0.01:
            raise HandError(f"you folded after putting in {fmt(total[h.hero])}, "
                            f"so result should be {fmt(-total[h.hero])}")
    elif len(alive) > 1 and len(h.board) < 5:
        raise HandError("the hand isn't finished: add the remaining streets "
                        "(after an all-in, write e.g. 'turn 7c:' with no actions)")
    if not h.decisions and len(alive) > 1:  # winning the blinds unopposed is a real hand
        raise HandError(f"no actions found for hero ({h.hero})")
