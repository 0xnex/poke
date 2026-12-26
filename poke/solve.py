"""Check finished hands against GTOpen's solver.

Runs a private GTOpen server in a temporary folder, so your own GTOpen sessions are untouched.
Set GTOPEN_DIR if GTOpen isn't in a folder next to this project.
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .cards import parse_range, show
from .export import to_history
from .hand import SEATS
from .review import range_for

ROOT = Path(__file__).resolve().parent.parent
GTOPEN = Path(os.environ.get("GTOPEN_DIR", ROOT.parent / "GTOpen"))
CACHE = ROOT / "solved"
STREET = {0: "FLOP", 1: "TURN", 2: "RIVER"}
COSTLY = 0.25  # flag decisions that gave up at least this many big blinds


class SolveError(Exception):
    pass


def make_jobs(named_hands):
    """[(name, hand)] -> GTOpen jobs, or {'skip': why} for hands it can't solve."""
    if not shutil.which("node"):
        raise SolveError("Node.js is needed to build GTOpen jobs, and 'node' wasn't found.")
    if not (GTOPEN / "web/js/hand_check.js").exists():
        raise SolveError(f"GTOpen isn't at {GTOPEN}. Set GTOPEN_DIR to its folder.")
    asks = []
    for name, h in named_hands:
        order = [s for s in SEATS if s in h.stacks]
        combos = {s: parse_range(range_for(h, s, None)[0]) for s in order}
        asks.append({
            "text": to_history(h, name),
            "ranges": [",".join(show(c).replace(" ", "") for c in combos[s]) for s in order],
            "held": tuple(sorted(h.cards)) in combos[h.hero],
        })
    run = subprocess.run(["node", str(Path(__file__).with_name("gtopen_jobs.mjs")), str(GTOPEN)],
                         input=json.dumps(asks), capture_output=True, text=True)
    if run.returncode:
        raise SolveError("GTOpen's hand code failed, maybe after an update:\n" + run.stderr.strip()[-800:])
    return json.loads(run.stdout)


class Server:
    """A private GTOpen, stopped when the `with` block ends."""

    def __enter__(self):
        exe = GTOPEN / "target/release/gto-server"
        if not exe.exists():
            raise SolveError(f"GTOpen isn't built. Run in {GTOPEN}: cargo build --release -p server")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.dir = tempfile.TemporaryDirectory(prefix="poke-gtopen-")
        env = dict(os.environ, PORT=str(port), GTOPEN_HOST="127.0.0.1")
        env.setdefault("SOLVER_THREADS", str(max(1, (os.cpu_count() or 4) - 2)))
        ram_mb = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e6
        env.setdefault("SOLVER_MEM_MB", str(int(ram_mb * 0.5)))
        self.proc = subprocess.Popen([str(exe.resolve())], cwd=self.dir.name, env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if self.proc.poll() is not None:
                    raise SolveError("GTOpen stopped while starting.")
                try:
                    self.call("/api/hands/status")
                    return self
                except urllib.error.URLError:
                    time.sleep(0.1)
            raise SolveError("GTOpen didn't start within 10 seconds.")
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.dir.cleanup()

    def call(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise SolveError(f"GTOpen refused the hand: {e.read().decode(errors='replace')[:400]}") from None

    def solve(self, job, accuracy):
        sent = {k: v for k, v in job.items() if k != "added"}  # a note for us, not for the solver
        self.call("/api/hands/run", {"name": "poke", "jobs": [sent], "target": accuracy})
        while True:
            status = self.call("/api/hands/status")
            if not status["running"]:
                break
            if self.proc.poll() is not None:
                raise SolveError("GTOpen stopped during the solve.")
            time.sleep(0.25)
        result = self.call("/api/hands/get", {"name": "poke", "results_only": True})["results"].get(job["id"])
        if not result or not result.get("ok"):
            raise SolveError(status.get("error") or (result or {}).get("error") or "GTOpen gave no result.")
        return result


def cache_path(name, job, accuracy):
    key = hashlib.sha256(json.dumps([job, accuracy], sort_keys=True).encode()).hexdigest()[:16]
    return CACHE / f"{name}-{key}.json"


def cached(name, h, accuracy):
    """(the kept result or None, why the hand can't be solved or None), without solving."""
    job = make_jobs([(name, h)])[0]
    if "skip" in job:
        return None, job["skip"]
    kept = cache_path(name, job, accuracy)
    return (json.loads(kept.read_text()) if kept.exists() else None), None


def solve_all(named_hands, accuracy, say=print):
    """Yield (name, hand, result or None, why not). Solved hands are kept in solved/."""
    jobs = make_jobs(named_hands)
    server = None
    try:
        for (name, h), job in zip(named_hands, jobs):
            if "skip" in job:
                yield name, h, None, job["skip"]
                continue
            kept = cache_path(name, job, accuracy)
            if kept.exists():
                yield name, h, json.loads(kept.read_text()), None
                continue
            if server is None:
                server = Server().__enter__()
            say(f"Solving {name} (a deep flop can take a minute or two)...")
            try:
                full = server.solve(job, accuracy)
            except SolveError as e:
                if server.proc.poll() is not None:
                    raise
                yield name, h, None, str(e)
                continue
            keep = ("street", "pot", "actions", "freqs", "mine", "chosen", "evs", "loss", "eq")
            result = {"exploit_pct": full["exploit_pct"], "seconds": full["seconds"], "cut": full["cut"],
                      "added": job["added"],
                      "decisions": [{k: d[k] for k in keep} for d in full["decisions"]]}
            CACHE.mkdir(exist_ok=True)
            tmp = kept.with_suffix(".tmp")
            tmp.write_text(json.dumps(result))
            tmp.replace(kept)
            yield name, h, result, None
    finally:
        if server:
            server.__exit__()


def bluff_room(eq, need):
    """How much less often they can hold hands you beat before a river call loses money.

    Cutting those hands by a share f turns equity eq into eq(1-f) / (1-f*eq). None: already losing.
    """
    return (eq - need) / (eq * (1 - need)) if eq > need > 0 else None


def river_price(d, to_call):
    """Words on a river call. It ends the betting, so equity against the bettor decides it."""
    if d["street"] != 2 or not to_call or d.get("eq") is None:
        return None
    need = to_call / (d["pot"] + to_call)
    text = f"     Calling needs {need:.1%}; you win {d['eq']:.1%} against a balanced bettor. "
    room = bluff_room(d["eq"], need)
    if room is None:
        return text + "Against someone who bluffs less, it only gets worse."
    if room >= 1:
        return text + "It pays even if they never bluff."
    return text + f"It stops paying if they bluff {room:.0%} less than that."


def report(h, result):
    out = [f"{h.hero} with {show(h.cards)}   solved to {result['exploit_pct']:.2f}% of pot "
           f"in {result['seconds']:.0f}s. Amounts are in big blinds."]
    after_flop = [d for d in h.decisions if d.street != "preflop"]
    for d, played in zip(result["decisions"], after_flop):
        loss, evs = d["loss"], d["evs"]
        flag = "!!" if loss is not None and loss >= COSTLY else "  "
        out += ["", f"{flag} {STREET.get(d['street'], d['street'])}  pot {d['pot']:.1f}  ->  you: "
                    f"{d['actions'][d['chosen']]['label']}"
                + (f"   gave up {loss:.2f} bb" if loss is not None else "")]
        top = max((e for e in evs if e is not None), default=None)
        for i, a in enumerate(d["actions"]):
            mix = f"{d['mine'][i]:>4.0%}" if d["mine"] else "   -"
            ev = f"{round(evs[i] - top, 2) + 0.0:+.2f} bb" if i < len(evs) and evs[i] is not None else "-"
            out.append(f"     {a['label']:<16} solver plays {mix}   vs best {ev:>9}")
        price = river_price(d, played.to_call / h.blinds[1])
        if price:
            out.append(price)
    if not result["decisions"]:
        out.append("  No decision could be checked.")
    cut = result["cut"]
    if cut:
        why = cut.get("why") or f"the solver almost never plays the opponent's {cut.get('action', 'action')} here"
        out += ["", f"Checked up to the {STREET.get(cut['street'], 'end').lower()}: {why}."]
    guessed = [s for s in SEATS if s in h.alive_at_flop and range_for(h, s, None)[1]]
    if guessed:
        out += ["", f"Default ranges were used for {', '.join(guessed)}. Add 'range SEAT: ...' lines for a better answer."]
    if result["added"]:
        out.append("Your cards weren't in your own range, so they were added with a small weight.")
    return "\n".join(out)
