"""Play our coach against Talibus, a neural network for the same game (six players, 100 big blinds).

    git clone https://github.com/Taliwanmli/Talibus-Deep-CFR-Poker-AI talibus     (MIT licence)
    python3 tools/rival.py talibus [hands]

Talibus plays from its network alone, without its optional search. None of its code is run: the weights are
read as plain numbers, and its inputs and bet sizes are rebuilt here from its source. macOS only, because the
arithmetic uses Apple's Accelerate library.
"""
import ctypes
import math
import os
import sys
import time
from array import array
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from poke import arena, practice  # noqa: E402

MODEL = "artifacts/models/talibus-6max-longrun-opt-v1/strategy_shared_best_ring.onnx"
N, BB, STACK, SLOTS, START = 6, 20, 2000, 13, 13 * 10 ** 9
OPEN = {1: (.33, .67, 1.0, 1.5), 2: (.5, .75, 1.0, 1.5), 3: (.33, .75, 1.25, 2.0)}
RAISE = {0: (2.0, 2.3, 2.7, 3.2, 4.0), 1: (2.0, 2.5, 3.0, 3.5, 4.5), 2: (2.0, 2.5, 3.0, 3.75, 5.0),
         3: (1.8, 2.3, 3.0, 4.0, 5.5)}


def half_up(x):
    return max(1, math.floor(x + .5))


class Table:
    """The public state as Talibus sees it. Its player 0 is the small blind; chips are 20 to a big blind."""

    def __init__(self):
        self.total, self.inn = [BB // 2, BB, 0, 0, 0, 0], [BB // 2, BB, 0, 0, 0, 0]
        self.folded, self.street, self.current, self.step, self.raises = set(), 0, BB, BB, 0
        self.history = []  # (kind, number, player)

    def next_street(self, street):
        while self.street < street:
            self.street, self.inn, self.current, self.step = self.street + 1, [0] * N, 0, BB

    def options(self, p):
        """[(slot, kind, number, total)]; `number` is the size as Talibus writes it."""
        owed, left = max(0, self.current - self.inn[p]), STACK - self.total[p]
        top, out = self.inn[p] + left, []
        if owed:
            out += [(0, "f", 0, None), (2, "c", 0, self.inn[p] + min(owed, left))]
        else:
            out.append((1, "x", 0, None))
        sizes = {}
        if not self.current:
            if top >= BB:
                for x in OPEN[self.street]:
                    sizes.setdefault(min(top, max(BB, half_up(x * sum(self.total)))), x)
                out += [(3 + i, "b", x, to) for i, (to, x) in enumerate(sorted(sizes.items()))]
            elif left:
                out.append((12, "ai", 0, top))
        elif top > self.current:
            low = self.current + self.step
            if low <= top:
                for x in RAISE[self.street]:
                    to = half_up(self.current * x) if not self.street else self.current + half_up(max(owed, BB) * x)
                    sizes.setdefault(min(top, max(low, to)), x)
                out += [(7 + i, "r", x, to) for i, (to, x) in enumerate(sorted(sizes.items()))]
            else:
                out.append((12, "ai", 0, top))
        return out

    def apply(self, p, kind, number, total):
        self.history.append((kind, number, p))
        if kind == "f":
            self.folded.add(p)
        elif total is not None:
            self.total[p] += total - self.inn[p]
            self.inn[p] = total
            if total > self.current:
                if total - self.current >= self.step or not self.current:
                    self.step = max(BB, total - self.current)
                self.current = total
                self.raises += self.street == 0

    def follow(self, p, verb, total):
        """Someone acted. A size Talibus doesn't know is described as the nearest one it does."""
        if verb in ("fold", "check"):
            return self.apply(p, verb[0] if verb == "fold" else "x", 0, None)
        if verb == "call":
            return self.apply(p, "c", 0, total)
        near = min((o for o in self.options(p) if o[1] in ("b", "r", "ai")), key=lambda o: abs(o[3] - total))
        self.apply(p, near[1], near[2], total)

    def inputs(self, p, hole, board):
        x = [0.0] * 510
        for c in hole:
            x[c] = 1.0
        for c in board:
            x[52 + c] = 1.0
        x[104 + self.street] = 1.0
        x[108 + (p - 2) % N] = x[114 + (p - 2) % N] = 1.0
        left = STACK - self.total[p]
        x[120:125] = [sum(self.total) / (STACK * N), min(left, max(0, self.current - self.inn[p])) / STACK, left / STACK,
                      self.inn[p] / STACK, (N - len(self.folded)) / N]
        for i in range(N):
            x[125 + i] = float(i not in self.folded)
            x[131 + i], x[137 + i], x[143 + i] = (STACK - self.total[i]) / STACK, self.total[i] / STACK, self.inn[i] / STACK
        x[149] = min(1.0, self.raises / 6)
        for slot, (kind, number, who) in enumerate(self.history[-24:]):
            at, amount = 150 + 15 * slot, min(1.0, number / 4)
            bucket = {"f": 0, "x": 1, "c": 2, "r": 6, "ai": 7}.get(kind)
            x[at + (bucket if bucket is not None else 3 if amount <= .33 else 4 if amount <= .66 else 5)] = 1.0
            x[at + 8 + who], x[at + 14] = 1.0, amount
        return x


def _fields(b):
    """(field, value) pairs of one protobuf message; ONNX files are protobuf."""
    def number(i):
        x = shift = 0
        while True:
            x, more, i, shift = x | (b[i] & 127) << shift, b[i] & 128, i + 1, shift + 7
            if not more:
                return x, i
    i = 0
    while i < len(b):
        key, i = number(i)
        if key & 7 == 0:
            value, i = number(i)
        else:
            size, i = number(i) if key & 7 == 2 else ({1: 8, 5: 4}[key & 7], i)
            value, i = b[i:i + size], i + size
        yield key >> 3, value


def weights(path):
    graph = next(v for f, v in _fields(memoryview(Path(path).read_bytes())) if f == 7)
    out = {}
    for part in (list(_fields(v)) for f, v in _fields(graph) if f == 5):
        out[next(bytes(v).decode() for f, v in part if f == 8)] = array("f", next(bytes(v) for f, v in part if f == 9))
    return out


class Net:
    """Five layers of multiply, normalise and cut off below zero, then a softmax over the allowed slots."""

    def __init__(self, path):
        os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
        self.lib = ctypes.CDLL("/System/Library/Frameworks/Accelerate.framework/Accelerate")
        self.raw, floats = weights(path), lambda a: (ctypes.c_float * len(a)).from_buffer(a)
        self.w = {k: floats(a) for k, a in self.raw.items()}

    def run(self, x, mask):
        f, n, ref, lib = ctypes.c_float, ctypes.c_ulong, ctypes.byref, self.lib
        cur = (f * len(x))(*x)
        for name in ("1", "2", "3", "4", "5", "_out"):
            bias = self.w[f"model.fc{name}.bias"]
            rows, cols = len(bias), len(cur)
            out = (f * rows)(*bias)
            lib.cblas_sgemv(101, 111, rows, cols, f(1), self.w[f"model.fc{name}.weight"], cols, cur, 1, f(1), out, 1)
            if name != "_out":
                mean, square, zero = f(), f(), f(0)
                lib.vDSP_meanv(out, 1, ref(mean), n(rows))
                lib.vDSP_measqv(out, 1, ref(square), n(rows))
                scale = 1 / math.sqrt(max(0.0, square.value - mean.value ** 2) + 1e-5)
                lib.vDSP_vsmsa(out, 1, ref(f(scale)), ref(f(-mean.value * scale)), out, 1, n(rows))
                lib.vDSP_vma(out, 1, self.w[f"model.ln{name}.weight"], 1, self.w[f"model.ln{name}.bias"], 1, out, 1, n(rows))
                lib.vDSP_vthres(out, 1, ref(zero), out, 1, n(rows))
            cur = out
        return softmax(cur, mask)

    def slow(self, x, mask):
        """The same sums in plain Python, to check `run`."""
        for name in ("1", "2", "3", "4", "5", "_out"):
            w, bias = self.raw[f"model.fc{name}.weight"], self.raw[f"model.fc{name}.bias"]
            x = [b + sum(p * q for p, q in zip(w[i * len(x):(i + 1) * len(x)], x)) for i, b in enumerate(bias)]
            if name != "_out":
                mean = sum(x) / len(x)
                sd = math.sqrt(sum((a - mean) ** 2 for a in x) / len(x) + 1e-5)
                x = [max(0.0, (a - mean) / sd * g + b)
                     for a, g, b in zip(x, self.raw[f"model.ln{name}.weight"], self.raw[f"model.ln{name}.bias"])]
        return softmax(x, mask)


def softmax(x, mask):
    top = max(a for a, m in zip(x, mask) if m)
    e = [math.exp(a - top) if m else 0.0 for a, m in zip(x, mask)]
    return [a / sum(e) for a in e]


net = lru_cache(1)(lambda folder: Net(Path(folder) / MODEL))


def talibus(folder):
    """A strategy for arena.play. It reads the hand so far from `act.events`."""
    brain, known = net(folder), {}

    def choose(v):
        table, p = Table(), (v.seat + 2) % N
        for e in act.events:
            table.next_street(arena.STREETS.index(e.street))
            table.follow((e.seat + 2) % N, e.verb, round(e.to * BB))
        table.next_street(v.street)
        options, mask = table.options(p), [0.0] * SLOTS
        for o in options:
            mask[o[0]] = 1.0
        out = brain.run(table.inputs(p, v.deal.holes[v.seat], v.deal.board[:v.street and v.street + 2]), mask)
        _, kind, _, total = arena._pick([(o, out[o[0]]) for o in options], v.luck[3])
        return kind, None if kind == "f" else 0 if kind in "xc" else total / BB

    def act(v):
        if act.deal is not v.deal:  # the same deal is often replayed up to the same point
            act.deal = v.deal
            known.clear()
        key = v.seat, v.street, tuple((e.seat, e.verb, e.to) for e in act.events)
        if key not in known:
            known[key] = choose(v)
        kind, to = known[key]
        act.used[kind] = act.used.get(kind, 0) + 1
        return to

    act.events, act.used, act.deal = [], {}, None
    return act


def _hands(job):
    folder, seeds, lineup = job
    us, them, rows = practice.coach(), talibus(folder), []
    foes = practice.foes()
    for seed in seeds:
        deal, seat = arena.Deal(seed, N), seed % N
        others = [them if s == "talibus" else us if s == "ours" else foes[s] for s in lineup]
        row = []
        for hero in (us, them):
            table = [hero if i == seat else others[(i - seat) % N - 1] for i in range(N)]
            them.events = events = []
            row.append(arena.play(deal, table, events)[seat])
        rows.append(row)
    return rows, them.used


def main(folder, hands=6000):
    tables = {"one of us against five Talibus": ("talibus",) * 5, "one Talibus against five of us": ("ours",) * 5,
              "either one against our practice bots": practice.LINEUPS["mixed"]}
    practice.foes()
    with ProcessPoolExecutor(arena.workers()) as pool:
        for name, lineup in tables.items():
            t, rows, used = time.time(), [], {}
            for part, u in pool.map(_hands, [(folder, range(a, min(a + 100, START + hands)), lineup)
                                             for a in range(START, START + hands, 100)]):
                rows += part
                for k, n in u.items():
                    used[k] = used.get(k, 0) + n
            rate = lambda xs: arena._rate(sum(xs), sum(x * x for x in xs), len(xs))
            total = sum(used.values())
            print(f"{name}: {len(rows):,} deals, same cards and seat")
            for label, xs in (("ours", [a for a, _ in rows]), ("Talibus", [b for _, b in rows]), ("ours minus Talibus", [a - b for a, b in rows])):
                print("  {:<20}{:+7.0f} bb/100 (+/-{:.0f})".format(label, *rate(xs)))
            print("  Talibus chose: " + ", ".join(f"{k} {used[k] / total:.0%}" for k in sorted(used)) + f"  [{time.time() - t:.0f}s]", flush=True)


if __name__ == "__main__":
    main(sys.argv[1], *map(int, sys.argv[2:3]))
