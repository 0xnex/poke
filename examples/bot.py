"""An example bot for the poke table. It needs Python 3 and nothing else.

    python3 bot.py ADDRESS          joins the table for bots
    python3 bot.py ADDRESS mixed    joins the table with people

A new bot first plays a short private test. It asks for your key, or reads it from the environment variable POKE_KEY. Change `decide` to play your way.
"""
import getpass
import json
import os
import sys
import time
import urllib.error
import urllib.request

RANKS = "23456789TJQKA"


def decide(t):
    """Return "fold", "call" (also checks) or ("raise", total). `t` is everything your bot may know:

    cards ["Ah", "Kd"], board, street, pot, to_call, can_raise, min_raise_to, max_raise_to, points (yours),
    position, big_blind, players [{name, position, points, bet, folded}] and moves [{street, name, act, add, total}].
    """
    a, b = sorted((RANKS.index(c[0]) for c in t["cards"]), reverse=True)
    board = [RANKS.index(c[0]) for c in t["board"]]
    if t["street"] == "preflop":
        strong = a == b and a >= 8 or a == 12 and b >= 10            # TT or better, AK, AQ
        fine = strong or a == b or a == 12 and b >= 8 or b >= 9      # any pair, AT or better, two cards from J up
        aim = 3 * max(p["bet"] for p in t["players"])
        cheap = t["to_call"] <= 4 * t["big_blind"]
    else:
        pairs = sum(r in board for r in {a, b}) + (a == b)
        strong = pairs == 2 or a in board and a == max(board) or a == b and a > max(board)  # top pair or better
        fine = pairs > 0
        aim = t["pot"] * 2 // 3 + 3 * t["to_call"]
        cheap = t["to_call"] <= t["pot"] // 3
    if strong and t["can_raise"] and len([m for m in t["moves"] if m["street"] == t["street"] and m["act"] in ("bet", "raise")]) < 2:
        return "raise", max(t["min_raise_to"], min(aim, t["max_raise_to"]))
    if t["to_call"] == 0 or strong or fine and cheap:
        return "call"
    return "fold"


class Refused(Exception):
    pass


def send(address, key, path, body):
    request = urllib.request.Request(f"{address.rstrip('/')}/api/{path}", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": f"Bearer {key}",
                                      "User-Agent": "poke-bot/1.0"})  # some networks refuse Python's usual name
    try:
        with urllib.request.urlopen(request, timeout=40) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as e:
        reason = json.loads(e.read() or b"{}").get("error", "") if e.code in (400, 401, 429) else ""
        if e.code == 401:
            sys.exit(reason)
        raise Refused(reason or f"The table answered with error {e.code}.")


def main(address, table):
    key = os.environ.get("POKE_KEY") or getpass.getpass("Your key: ")
    joined, last, testing = False, None, False
    while True:
        try:
            if not joined:
                me = send(address, key, "join", {"table": table})
                joined, testing = True, me["testing"]
                print(f"{me['name']}: " + (f"playing {me['test_hands']} test hands first." if testing else f"at the {me['table']} table.")
                      + " Press Ctrl+C to leave.", flush=True)
            got = send(address, key, "turn", {"wait": 20})
            if testing and not got["testing"]:
                testing, last = False, None
                print("Test passed. Your bot is at the table.", flush=True)
            if got["last"] and got["last"] != last:
                last = got["last"]
                print(f"Hand {last['hand']}: {last['net']:+d} points, {last['total']:+d} since joining", flush=True)
            if got["turn"]:
                move = decide(got["turn"])
                act, to = (move, None) if isinstance(move, str) else move
                try:
                    send(address, key, "act", {"id": got["turn"]["id"], "act": act, "to": to})
                except Refused as e:
                    print(f"Move refused: {e}", flush=True)
                    if "over" not in str(e):  # still our turn: take the safe way out
                        send(address, key, "act", {"id": got["turn"]["id"], "act": "fold" if got["turn"]["to_call"] else "call"})
        except Refused as e:
            print(e, flush=True)
            joined = False
            time.sleep(5)
        except (OSError, ValueError) as e:
            print(f"Can't reach the table ({e}). Trying again in 5 seconds.", flush=True)
            joined = False
            time.sleep(5)
        except KeyboardInterrupt:
            try:
                send(address, key, "leave", {})
            except (OSError, Refused):
                pass
            print("\nLeft the table.")
            return


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or sys.argv[2:] not in ([], ["bots"], ["mixed"]):
        sys.exit(__doc__)
    main(sys.argv[1], (sys.argv[2:] or ["bots"])[0])
