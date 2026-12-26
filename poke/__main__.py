import argparse
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .hand import HandError, parse
from .review import report, review

HANDS = Path(__file__).resolve().parent.parent / "hands"
PROMPTS = [
    ("blinds", "Blinds (1/2)"),
    ("ante", "Ante (blank for none)"),
    ("seats", "Seats and starting stacks (CO=200, BTN=200, SB=200, BB=200)"),
    ("hero", "Your seat and cards (BTN AhKd)"),
    ("preflop", "Preflop actions (CO raise 6, BTN call, SB fold, BB fold)"),
    ("flop", "Flop cards"), ("turn", "Turn card"), ("river", "River card"),
    ("shows", "Cards shown (CO QsQd; blank for none)"),
    ("result", "Your net result in chips (+45 or -30)"),
    ("notes", "Notes (optional)"),
]


def new():
    print("Enter a finished hand. Raises are the total amount ('raise to').\n")
    lines, streets_done = [], False
    for key, prompt in PROMPTS:
        if key in ("flop", "turn", "river"):
            if streets_done:
                continue
            cards = input(f"{prompt} (blank if the hand ended): ").strip()
            if not cards:
                streets_done = True
                continue
            lines.append(f"{key} {cards}: " + input(f"  {key.title()} actions: ").strip())
        elif key == "shows":
            while val := input(f"{prompt}: ").strip():
                lines.append(f"shows: {val}")
        elif val := input(f"{prompt}: ").strip():
            lines.append(f"{key}: {val}")
    text = "\n".join(lines) + "\n"
    HANDS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        h = parse(text)
    except HandError as e:
        path = HANDS / f"draft-{stamp}.txt"
        path.write_text(text)
        print(f"\nProblem: {e}\nSaved as a draft. Fix it, rename it to hand-{stamp}.txt, then review it:\n  {path}")
        return 1
    path = HANDS / f"hand-{stamp}.txt"
    path.write_text(text)
    print(f"\nSaved {path}\n\n{report(h)}")
    return 0


def review_files(files):
    bad = 0
    for i, f in enumerate(files):
        print(("\n" if i else "") + f"=== {f}")
        try:
            print(report(parse(Path(f).read_text())))
        except (HandError, OSError) as e:
            bad = 1
            print(f"Problem: {e}")
    return bad


def stats():
    seats, leaks = defaultdict(lambda: [0, 0.0]), defaultdict(int)
    count = 0
    for f in sorted(HANDS.glob("hand-*.txt")):
        try:
            h = parse(f.read_text())
        except HandError as e:
            print(f"skipped {f.name}: {e}")
            continue
        count += 1
        seats[h.hero][0] += 1
        seats[h.hero][1] += h.result / h.blinds[1]
        for d, j in review(h):
            if j["flag"]:
                leaks[d.street, d.action] += 1
    if not count:
        print("No saved hands yet. Add one with: python3 -m poke new")
        return 0
    print(f"{count} hands, {sum(s[1] for s in seats.values()):+.1f} bb\n\nBy seat:")
    for seat, (n, net) in sorted(seats.items(), key=lambda x: x[1][1]):
        print(f"  {seat:<5} {n:>4} hands  {net:+.1f} bb")
    print("\nLikely mistakes:")
    for (street, action), n in sorted(leaks.items(), key=lambda x: -x[1]):
        print(f"  {n:>3} x {street} {action}")
    if not leaks:
        print("  none flagged")
    return 0


def main():
    ap = argparse.ArgumentParser(prog="python3 -m poke", description="Review finished hold'em hands.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("new", help="type in a finished hand, save it and review it")
    sub.add_parser("review", help="review hand files").add_argument("files", nargs="+")
    sub.add_parser("stats", help="results by seat and repeated mistakes")
    a = ap.parse_args()
    try:
        return new() if a.cmd == "new" else stats() if a.cmd == "stats" else review_files(a.files)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled, nothing saved.")
        return 1


sys.exit(main())
