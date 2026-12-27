"""Train the coach used at the practice table:  python3 tools/train.py [rounds] [hands per round] [--talibus FOLDER]

Each round adds trees to the ones already kept, and is itself kept only if it beats the coach before
it on deals it hasn't seen. Delete poke/coach.json to start again from the plain rules.

With --talibus (see tools/rival.py), half the hands are against five copies of Talibus. A round is then
kept only if it gains against Talibus and loses at most SLACK bb/100 against the practice bots.
"""
import argparse
import json
import random
import sys
import time
from bisect import bisect_left
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from poke import arena, brain, practice  # noqa: E402
from tools import rival  # noqa: E402

N, TREES, CLIP, LEAF = 6, 12, 60.0, 400
KINDS = ("open", "face")  # before the flop, the coach keeps its starting-hand rules
TRAIN, CHECK = 5 * 10 ** 9, 6 * 10 ** 9
SLACK = 5


class Folded(Exception):
    """The hero is out before the flop, so the hand has nothing to teach."""


def coach_of(model):
    return practice.whole(brain.player(model or {}, arena.strategy(practice.COACH)))


def collect(job):
    """[(stage, features, result of each move over the first, weight)] from hands in `seeds`."""
    model, seeds, folder = job
    coach, foes, out = coach_of(model), practice.foes(), []
    them = rival.talibus(folder) if folder else None
    for seed in seeds:
        rng = random.Random(seed)
        hero, wander = rng.randrange(N), rng.random() < .6
        table = [foes[rng.choice(("loose", "loose", "loose", "tight", "wild"))] for _ in range(N)]
        if them and rng.random() < .5:
            table = [them] * N
        deal, seen, did = arena.Deal(seed, N), [], []

        def replay():
            events = []
            if them:
                them.events = events
            return arena.play(deal, table, events)[hero]

        def explore(v):
            """Mostly the coach, sometimes anything: it must also learn spots it wouldn't reach."""
            seen.append(v)
            to = coach(v)
            kind = brain.stage(v)
            if kind == "pre" and to is None and v.deal.pre[hero] < .6 and rng.random() < .5:
                to = 0  # see more flops, with weaker hands too
            elif wander and rng.random() < .4:
                to = brain.size(v, brain.MOVES[kind][rng.choice([j for j in brain.moves(v) if brain.MOVES[kind][j] is not None])])
                to = to and round(to * 2) / 2
            if to is None and kind == "pre":
                raise Folded
            did.append(to)
            return to

        table[hero] = explore
        try:
            replay()
        except Folded:
            continue
        after = [k for k, v in enumerate(seen) if v.street]
        if not after:
            continue
        k = rng.choice(after)
        v = seen[k]
        kind, allowed = brain.stage(v), brain.moves(v)
        if len(allowed) < 2:
            continue
        nets = [None] * len(brain.MOVES[kind])
        for j in allowed:
            to, step = brain.size(v, brain.MOVES[kind][j]), [0]
            to = to and round(to * 2) / 2

            def scripted(v):
                step[0] += 1
                return did[step[0] - 1] if step[0] <= k else to if step[0] == k + 1 else coach(v)

            table[hero] = scripted
            nets[j] = replay()
        # A raise that isn't allowed is really a call, and so is folding when checking is free.
        nets = [nets[1] if x is None else x for x in nets]
        worth = [max(-CLIP, min(CLIP, x - nets[0])) for x in nets]
        out.append((kind, brain.features(v), worth))
    return out


def tree(job):
    rows, worth, edges, seed, leaf = job
    rng = random.Random(seed)
    ids = rng.sample(range(len(rows)), int(.6 * len(rows)))
    return brain.unbin(brain.grow([rows[i] for i in ids], [worth[i] for i in ids], rng, leaf), edges)


def fit(pool, data, seed):
    jobs, kinds = [], []
    for kind in KINDS:
        part = [(x, w) for k, x, w in data if k == kind]
        edges = brain.bins([x for x, _ in part[:20000]])
        rows = [[bisect_left(e, a) for e, a in zip(edges, x)] for x, _ in part]
        for t in range(TREES):
            jobs.append((rows, [w for _, w in part], edges, seed * 100 + t, LEAF))
            kinds.append(kind)
    model = {k: [] for k in KINDS}
    for kind, t in zip(kinds, pool.map(tree, jobs)):
        model[kind].append(t)
    return model


def _score(job):
    models, foes, lineup, seeds, folder = job
    bots, foes = [coach_of(m) for m in models], foes or practice.foes()
    if folder:
        them = rival.talibus(folder)
        foes = {**foes, "talibus": them}
    sums = [[0.0] * 4 for _ in bots]
    for seed in seeds:
        hero, deal, base = seed % N, arena.Deal(seed, N), None
        for j, bot in enumerate(bots):
            table = [bot if i == hero else foes[lineup[(i - hero) % N - 1]] for i in range(N)]
            events = []
            if folder:
                them.events = events
            won = arena.play(deal, table, events)[hero]
            base = won if j == 0 else base
            for a, x in enumerate((won, won * won, won - base, (won - base) ** 2)):
                sums[j][a] += x
    return len(seeds), sums


def compare(pool, models, lineup, start, hands, folder=None, size=500):
    """[(bb/100, +/-, gain over the first model, +/-)] on the same deals."""
    jobs = [(models, None, lineup, range(a, a + size), folder) for a in range(start, start + hands, size)]
    count, sums = 0, [[0.0] * 4 for _ in models]
    for n, part in pool.map(_score, jobs):
        count += n
        sums = [[p + q for p, q in zip(a, b)] for a, b in zip(sums, part)]
    return [(*arena._rate(s[0], s[1], count), *arena._rate(s[2], s[3], count)) for s in sums]


def main():
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("rounds", nargs="?", type=int, default=1)
    ask.add_argument("hands", nargs="?", type=int, default=800000)
    ask.add_argument("--talibus", metavar="FOLDER")
    ask.add_argument("--out", type=Path, default=brain.PATH)
    ask = ask.parse_args()
    practice.foes()
    model = json.loads(ask.out.read_text()) if ask.out.exists() else None
    done = len(model[KINDS[0]]) // TREES if model else 0
    with ProcessPoolExecutor(arena.workers()) as pool:
        for r in range(done, done + ask.rounds):
            t, start = time.time(), TRAIN + r * 10 ** 8
            jobs = [(model, range(a, a + 1000), ask.talibus) for a in range(start, start + ask.hands, 1000)]
            data = [d for part in pool.map(collect, jobs) for d in part]
            t2 = time.time()
            new = fit(pool, data, r)
            if model:
                new = {k: model[k] + new[k] for k in KINDS}
            t3, fresh = time.time(), CHECK + r * 10 ** 7
            _, (_, _, gain, margin) = compare(pool, [model, new], practice.LINEUPS["mixed"], fresh, 100000)
            keep, said = gain > margin, f"gain {gain:+.0f} (+/-{margin:.0f}) against the bots"
            if ask.talibus:
                _, (_, _, more, error) = compare(pool, [model, new], ("talibus",) * 5, fresh, 100000, ask.talibus)
                keep, said = more > error and gain - margin > -SLACK, said + f", {more:+.0f} (+/-{error:.0f}) against Talibus"
            print(f"round {r + 1}: {len(data):,} decisions, {said}, {'kept' if keep else 'dropped'}  "
                  f"[{t2 - t:.0f}s play, {t3 - t2:.0f}s trees, {time.time() - t3:.0f}s check]", flush=True)
            if not keep:
                break
            model = new
            ask.out.write_text(json.dumps(model, separators=(",", ":")))


if __name__ == "__main__":
    main()
