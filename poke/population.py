"""The situations the learned opponent model tells apart, shared by training and the arena."""
import json
import math
import random
from pathlib import Path

from .cards import rank

STREETS = ("preflop", "flop", "turn", "river")
SIZES = (.40, .60, .85, 1.20)  # bet as a share of the pot: under 40%, 40-60%, ... over 120%


def size_bin(share):
    return sum(share > edge for edge in SIZES)


def pre_cell(s):
    """Before the flop: limped to, facing one raise (by its size) or a re-raise."""
    if s.owed <= 0:
        return "pre/option"  # big blind after limps, or a completed small blind
    if s.level == 0:
        return "pre/first" if not s.limpers else "pre/limped"
    if s.level == 1:
        size = "small" if s.current <= 3.5 else "medium" if s.current <= 5 else "big"
        return f"pre/{'limper' if s.entered else 'cold'}/{size}"
    return "pre/reraised/" + ("opener" if s.opener else "other")


def faced_cell(s):
    """After the flop, facing a bet: street, size, raised or not, one opponent or more."""
    share = s.owed / max(1e-9, s.pot - s.owed)
    return f"{STREETS[s.street]}/face/{size_bin(share)}/{min(s.level, 2)}/{min(s.against, 2)}"


def open_cell(s):
    """After the flop, nothing to call: street, whether they raised last, how many opponents."""
    return f"{STREETS[s.street]}/open/{'lead' if s.lead else 'other'}/{min(s.against, 3)}"


def strength_of(cards, board, samples=60):
    """River strength against one random hand, measured as the arena measures it."""
    rest = [c for c in range(52) if c not in cards and c not in board]
    rng = random.Random(sum(cards) * 53 + sum(board))
    mine, won = rank(cards + board), 0.0
    for _ in range(samples):
        them = rank(rng.sample(rest, 2) + board)
        won += 1 if mine > them else 0.5 if mine == them else 0
    return won / samples


def logit(p):
    p = min(.999, max(.001, p))
    return math.log(p / (1 - p))


def shifted(p, by):
    return 1 / (1 + math.exp(-logit(p) - by))


def learned():
    """{'loose' | 'tight' | 'wild': what tools/learn.py measured}"""
    return json.loads(Path(__file__).with_name("learned.json").read_text())["groups"]
