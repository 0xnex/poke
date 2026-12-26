"""Learn how groups of players act from real hands in PHH format, and write poke/learned.json.

usage: python3 tools/learn.py FOLDER [--workers N]     (FOLDER holds .phhs files)

Data used for the version in this project: the 25NL and 50NL PokerStars and PartyPoker hands
(July 2009) from "A Dataset of Poker Hand Histories", CC BY 4.0,
https://doi.org/10.5281/zenodo.10796885. Only totals are written, never hands or names.
"""
import argparse
import json
import math
import os
import re
import sys
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from poke.cards import parse_cards, rank  # noqa: E402
from poke.hand import Event  # noqa: E402
from poke.population import STREETS, faced_cell, open_cell, pre_cell, size_bin, strength_of  # noqa: E402
from poke.profile import observe  # noqa: E402

FIELD = re.compile(rb"^(blinds_or_straddles|antes|starting_stacks|actions|players) = \[(.*)\]\r?$", re.M)
MIN_HANDS = 100


def hands_in(path):
    for block in re.split(rb"^\[\d+\]\r?$", Path(path).read_bytes(), flags=re.M):
        got = dict(FIELD.findall(block))
        if len(got) < 5:
            continue
        try:
            blinds = [float(x) for x in got[b"blinds_or_straddles"].split(b",")]
            stacks = [float(x) for x in got[b"starting_stacks"].split(b",")]
            antes = [float(x) for x in got[b"antes"].split(b",")]
        except ValueError:
            continue
        # Plain two-blind games with 4 to 9 players.
        if not 4 <= len(blinds) <= 9 or any(antes) or blinds[1] <= 0 or any(blinds[2:]) or blinds[0] <= 0:
            continue
        yield (blinds, stacks, [a.decode() for a in re.findall(rb"'([^']*)'", got[b"actions"])],
               re.findall(rb"'([^']*)'", got[b"players"]))


def replay(blinds, stacks, actions):
    """(steps, shown cards, board). A step: seat, street, verb, size of pot, owed, and context."""
    n, bb = len(blinds), blinds[1]
    put, inn = list(blinds), list(blinds)
    live, street, level, limpers = set(range(n)), 0, 0, 0
    current, lead, opener, entered = bb, None, None, set()
    steps, shown, board = [], {}, []
    for a in actions:
        w = a.split()
        if w[0] == "d":
            if w[1] == "db":
                board += parse_cards(w[2])
                street, level, current, inn = {3: 1, 4: 2, 5: 3}[len(board)], 0, 0.0, [0.0] * n
            elif "?" not in w[3]:
                shown[int(w[2][1:]) - 1] = parse_cards(w[3])
            continue
        i = int(w[0][1:]) - 1
        if w[1] == "sm":
            if len(w) > 2 and "?" not in w[2]:
                shown[i] = parse_cards(w[2])
            continue
        owed, pot = max(0.0, current - inn[i]), sum(put)
        if w[1] == "f":
            verb, add = "fold", 0.0
        elif w[1] == "cc":
            verb, add = ("call" if owed > 0 else "check"), min(owed, stacks[i] - put[i])
        else:
            verb, add = "raise" if current else "bet", float(w[2]) - inn[i]
        steps.append(SimpleNamespace(
            seat=i, street=street, verb=verb, add=add / bb, to=(inn[i] + add) / bb, owed=owed / bb, pot=pot / bb,
            level=level, limpers=limpers, against=len(live) - 1, lead=lead == i, opener=opener == i,
            entered=i in entered, current=current / bb))
        put[i] += add
        inn[i] += add
        entered.add(i)
        if verb == "fold":
            live.discard(i)
        elif verb == "call" and street == 0 and level == 0:
            limpers += 1
        elif verb in ("bet", "raise"):
            if street == 0 and level == 0:
                opener = i
            level, current, lead = level + 1, inn[i], i
    return steps, shown, board


def players_in(path):
    """{player: [hands, played, raised]}"""
    out = defaultdict(lambda: [0, 0, 0])
    for blinds, stacks, actions, names in hands_in(path):
        did = {}
        for a in actions:
            w = a.split()
            if w[0] == "d":
                if w[1] == "db":
                    break
                continue
            i = int(w[0][1:]) - 1
            did.setdefault(i, set()).add(w[1])
            if w[1] == "cc" and i == 1 and "cbr" not in {x for s in did.values() for x in s}:
                did[i].discard("cc")  # the big blind checking isn't playing by choice
        for i, verbs in did.items():
            if i < len(names):
                row = out[names[i]]
                row[0] += 1
                row[1] += "cc" in verbs or "cbr" in verbs
                row[2] += "cbr" in verbs
    return dict(out)


def group_of(hands, played, raised):
    if hands < MIN_HANDS:
        return None
    vpip, share = played / hands, raised / max(1, played)
    if vpip >= .48 and share >= .5:
        return "wild"
    if vpip >= .30 and share < .6:
        return "loose"
    if .12 <= vpip < .24 and share >= .5:
        return "tight"
    return None


_GROUPS = {}


def _load(groups):
    _GROUPS.update(groups)


def count(path):
    """Counters keyed (group, 'train' or 'test', ...). A player is wholly in one or the other."""
    out = Counter()
    for blinds, stacks, actions, names in hands_in(path):
        who = [_GROUPS.get(p) for p in names]
        if not any(who):
            continue
        try:
            steps, shown, board = replay(blinds, stacks, actions)
        except (ValueError, IndexError, KeyError):
            out["bad"] += 1
            continue
        out["hands"] += 1
        fold = ["test" if zlib.crc32(p) % 5 == 0 else "train" for p in names]
        tag = lambda i: (who[i], fold[i])
        for s in steps:
            if not who[s.seat]:
                continue
            act = {"fold": "f", "call": "c", "check": "c"}.get(s.verb, "r")
            if s.street == 0:
                out[(*tag(s.seat), "act", pre_cell(s), act)] += 1
                if act == "r" and s.level == 0:
                    out[(*tag(s.seat), "opensize", min(12, round(s.to - s.limpers)))] += 1
            elif s.owed > 0:
                out[(*tag(s.seat), "act", faced_cell(s), act)] += 1
            else:
                out[(*tag(s.seat), "act", open_cell(s), act)] += 1
                if act == "r":
                    out[(*tag(s.seat), "betsize", size_bin(s.add / s.pot))] += 1
        events = [Event(STREETS[s.street], s.seat, s.verb, s.add, s.to, s.owed, s.level, False) for s in steps]
        for seat, stat, did in observe(SimpleNamespace(events=events)):
            if who[seat]:
                out[(*tag(seat), "stat", stat, bool(did))] += 1
        # Two players left on the river and the first has checked: does the second bet or check?
        if len(board) == 5:
            river = [s for s in steps if s.street == 3]
            for k, s in enumerate(river):
                if k != 1 or s.level or s.against != 1 or not who[s.seat]:
                    continue
                if s.verb == "check":
                    seen = "check"
                elif river[-1].verb == "call" and len(river) == k + 2:
                    seen = "called"
                else:
                    out[(*tag(s.seat), "river", "hidden", size_bin(s.add / s.pot))] += river[-1].verb == "fold" and len(river) == k + 2
                    continue
                size = size_bin(s.add / s.pot) if seen == "called" else 0
                cards = shown.get(s.seat)
                out[(*tag(s.seat), "river", seen, size, "known" if cards else "mucked")] += 1
                if cards:
                    out[(*tag(s.seat), "river", seen, size, min(9, int(10 * strength_of(cards, board))))] += 1
    return out


def build(counts):
    """Turn totals into rates, and test them on players who weren't used for learning."""
    model = {}
    for g in ("loose", "tight", "wild"):
        side = {"train": defaultdict(Counter), "test": defaultdict(Counter)}
        sizes, opens, stats = defaultdict(Counter), Counter(), defaultdict(Counter)
        river = defaultdict(Counter)
        for (who, fold, kind, *rest), n in counts.items():
            if who != g:
                continue
            if kind == "act":
                side[fold][rest[0]][rest[1]] += n
            elif kind == "river":
                river[tuple(rest[:2])][rest[2] if len(rest) > 2 else "all"] += n
            elif fold == "train":
                if kind == "betsize":
                    sizes["all"][rest[0]] += n
                elif kind == "opensize":
                    opens[rest[0]] += n
                elif kind == "stat":
                    stats[rest[0]][rest[1]] += n
        street = lambda cell: "/".join(cell.split("/")[:2])
        broad = defaultdict(Counter)
        for cell, c in side["train"].items():
            broad[street(cell)].update(c)
        rate = lambda c, a: (c[a] + 1) / (sum(c.values()) + 3)
        cells = {}
        for cell, c in side["train"].items():
            up, n = broad[street(cell)], sum(c.values())
            cells[cell] = [(c[a] + 50 * rate(up, a)) / (n + 50) for a in "fr"]
        # Held-out test: average surprise per decision, against rates that ignore the details.
        loss, plain, total, worst = 0.0, 0.0, 0, []
        for cell, c in side["test"].items():
            if cell not in cells:
                continue
            f, r = cells[cell]
            p, n = {"f": f, "r": r, "c": 1 - f - r}, sum(c.values())
            for a, k in c.items():
                loss -= k * math.log(max(1e-9, p[a]))
                plain -= k * math.log(rate(broad[street(cell)], a))
            total += n
            if n >= 1000:
                worst.append((max(abs(c[a] / n - p[a]) for a in "fcr"), cell, n))
        print(f"\n{g}: {sum(sum(c.values()) for c in side['train'].values()):,} decisions learned, {total:,} held out")
        print(f"  surprise per held-out decision: {plain / total:.4f} using street averages -> {loss / total:.4f}")
        print("  largest misses on held-out players:", [(round(a, 3), b, n) for a, b, n in sorted(worst)[-3:]])
        # How a bet depends on hand strength. Bets are only seen when called, so each one shown
        # stands for 1 / (chance a bet of that size is called) bets.
        bets, checks, mucked = [0.0] * 10, [0.0] * 10, 0
        for (seen, size), c in river.items():
            if seen == "check":
                checks = [a + c[k] for k, a in enumerate(checks)]
                mucked = c["mucked"] / max(1, c["mucked"] + c["known"])
                # Unseen cards had just lost, so share them out by how often each strength loses.
                lost = [c[k] * (1 - (k + .5) / 10) for k in range(10)]
                checks = [a + c["mucked"] * b / max(1e-9, sum(lost)) for a, b in zip(checks, lost)]
            elif seen == "called":
                called = c["mucked"] + c["known"]
                hidden = river[("hidden", size)]["all"]
                bets = [a + c[k] * (called + hidden) / max(1, called) for k, a in enumerate(bets)]
        curve = [b / (b + c) if b + c >= 30 else None for b, c in zip(bets, checks)]
        print("  river bet rate by strength:", [None if x is None else round(x, 2) for x in curve],
              f"(checks with cards unseen: {mucked:.0%}; shown bets/checks {sum(bets):.0f}/{sum(checks):.0f})")
        model[g] = {"cells": {k: [round(x, 4) for x in v] for k, v in sorted(cells.items())},
                    "bet_sizes": [round(sizes["all"][k] / sum(sizes["all"].values()), 4) for k in range(5)],
                    "open_sizes": {str(k): round(v / sum(opens.values()), 4) for k, v in sorted(opens.items())},
                    "stats": {k: round(c[True] / sum(c.values()), 4) for k, c in stats.items()},
                    "river_curve": curve}
    return model


def finish(counts):
    path = Path(__file__).resolve().parent.parent / "poke/learned.json"
    source = "PokerStars and PartyPoker 25NL/50NL, July 2009, doi:10.5281/zenodo.10796885, CC BY 4.0"
    path.write_text(json.dumps({"source": source, "groups": build(counts)}, indent=1) + "\n")
    print("wrote", path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--reuse", action="store_true", help="use the totals from the last run")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 4) - 2))
    a = ap.parse_args()
    out = Path(a.folder).parent / "counts.json"
    if a.reuse:
        finish({tuple(k): v for k, v in json.loads(out.read_text())})
        return
    files = sorted(map(str, Path(a.folder).rglob("*.phhs")))
    totals = defaultdict(lambda: [0, 0, 0])
    with ProcessPoolExecutor(a.workers) as pool:
        for part in pool.map(players_in, files):
            for name, row in part.items():
                for k in range(3):
                    totals[name][k] += row[k]
    groups = {p: g for p, row in totals.items() if (g := group_of(*row))}
    print(f"{len(files)} files, {len(totals):,} players;", dict(Counter(groups.values())), flush=True)
    counts = Counter()
    with ProcessPoolExecutor(a.workers, initializer=_load, initargs=(groups,)) as pool:
        for part in pool.map(count, files):
            counts.update(part)
    print(f"{counts.pop('hands'):,} hands used, {counts.pop('bad', 0):,} unreadable")
    out.write_text(json.dumps([[list(k), v] for k, v in counts.items()]))
    finish(counts)


if __name__ == "__main__":
    main()
