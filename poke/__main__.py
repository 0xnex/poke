import argparse
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from . import arena
from .export import to_history
from .hand import HandError, parse
from .profile import build, report as profile_report
from .review import report, review
from .solve import SolveError, report as solve_report, solve_all

HANDS = Path(__file__).resolve().parent.parent / "hands"
PROMPTS = [
    ("blinds", "Blinds (1/2)"),
    ("ante", "Ante (blank for none)"),
    ("seats", "Seats and starting stacks (CO=200, BTN=200, SB=200, BB=200)"),
    ("players", "Player names by seat (CO=joe, BB=fish22; blank for none)"),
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


def load(files):
    """Yield (path, hand); files that can't be read are reported and skipped."""
    for f in map(Path, files or sorted(HANDS.glob("hand-*.txt"))):
        try:
            yield f, parse(f.read_text())
        except (HandError, OSError) as e:
            print(f"skipped {f.name}: {e}", file=sys.stderr)


def export(files, out):
    blocks = [to_history(h, f.stem) for f, h in load(files)]
    if not blocks:
        print("Nothing to export.")
        return 1
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n\n".join(blocks) + "\n")
    print(f"Exported {len(blocks)} hands to {out.resolve()}\nLoad it in GTOpen's My Hands tab.")
    return 0


def profile(files, player):
    print(profile_report(build(h for _, h in load(files)), player))
    return 0


def solve(files, accuracy):
    hands = [(f.stem, h) for f, h in load(files)]
    if not hands:
        print("No hands to solve.")
        return 1
    solved, lost = 0, 0.0
    try:
        for name, h, result, why in solve_all(hands, accuracy, lambda m: print(m, flush=True)):
            print(f"\n=== {name}")
            if result is None:
                print(f"Not solved: {why}.")
                continue
            print(solve_report(h, result), flush=True)
            solved += 1
            lost += sum(d["loss"] or 0 for d in result["decisions"])
    except SolveError as e:
        print(f"Problem: {e}")
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Hands already solved are kept.")
        return 1
    print(f"\n{solved} of {len(hands)} hands solved, {lost:.2f} bb given up after the flop.")
    return 0


def stats():
    seats, leaks = defaultdict(lambda: [0, 0.0]), defaultdict(int)
    count = 0
    for _, h in load(None):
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
    p = sub.add_parser("export", help="write hands as a hand history GTOpen can read")
    p.add_argument("files", nargs="*", help="default: every saved hand")
    p.add_argument("-o", "--out", default=str(HANDS.parent / "exports" / "gtopen.txt"))
    p = sub.add_parser("profile", help="how your opponents play, learned from saved hands")
    p.add_argument("files", nargs="*", help="default: every saved hand")
    p.add_argument("--player", help="only this player")
    p = sub.add_parser("solve", help="check hands against GTOpen's solver")
    p.add_argument("files", nargs="*", help="default: every saved hand")
    p.add_argument("--accuracy", type=float, default=0.5, help="%% of pot; lower is slower (default 0.5)")
    p = sub.add_parser("arena", help="improve a strategy against simulated opponents")
    p.add_argument("--table", choices=["mine", *arena.TABLES], default="mine",
                   help="who to play: 'mine' uses your saved hands (default)")
    p.add_argument("--players", type=int, default=6, choices=range(2, 10), metavar="2-9")
    p.add_argument("--seconds", type=float, default=60, help="time spent improving; 0 only scores (default 60)")
    p.add_argument("--hands", type=int, default=200000, help="hands in the final score (default 200000)")
    p = sub.add_parser("web", help="use everything from a page in your browser")
    p.add_argument("--port", type=int, default=8093)
    p.add_argument("--no-open", action="store_true", help="don't open the browser")
    p.add_argument("--shared-as", metavar="NAME", help="also answer to this HTTPS name, for a private proxy such as tailscale serve")
    p = sub.add_parser("net", help="tables that other people and their bots can join")
    p.add_argument("do", nargs="?", choices=["serve", "invite", "link", "google", "remove", "list"], default="serve",
                   help="invite a bot, make a link for a person, turn on Google sign-in, remove someone, or list them (default: run the tables)")
    p.add_argument("name", nargs="?", help="the bot's name, or a note about the person, or the file from Google")
    p.add_argument("--port", type=int, default=8094)
    p.add_argument("--shared-as", metavar="NAME", action="append", default=[],
                   help="also answer to this HTTPS name, as for web; may be repeated, the main one first")
    a = ap.parse_args()
    if a.cmd == "net":
        from . import net
        if a.do in ("invite", "link", "google", "remove") and not a.name:
            ap.error(f"net {a.do} needs a name")
        return net.serve(a.port, a.shared_as) if a.do == "serve" else net.manage(a.do, a.name)
    if a.cmd == "web":
        from .web import serve
        return serve(a.port, not a.no_open, a.shared_as)
    if a.cmd == "arena":
        if a.hands < 1000 or not a.seconds >= 0:
            ap.error("--hands must be at least 1000 and --seconds at least 0")
        hands = [h for _, h in load(None)] if a.table == "mine" else []
        if a.table == "mine":
            print(f"Opponents: {len(hands)} of your saved hands, blended with the loose average.")
        target = arena.table_from_model(build(hands)) if a.table == "mine" else arena.TABLES[a.table]
        try:
            arena.run(a.table, target, a.players, a.seconds, a.hands, lambda m: print(m, flush=True))
        except KeyboardInterrupt:
            print("\nStopped. Changes already kept are saved.")
            return 1
        return 0
    if a.cmd == "solve":
        if not a.accuracy > 0:
            ap.error("--accuracy must be more than 0")
        return solve(a.files, a.accuracy)
    if a.cmd == "export":
        return export(a.files, a.out)
    if a.cmd == "profile":
        return profile(a.files, a.player)
    try:
        return new() if a.cmd == "new" else stats() if a.cmd == "stats" else review_files(a.files)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled, nothing saved.")
        return 1


if __name__ == "__main__":  # the arena starts worker processes that import this file
    sys.exit(main())
