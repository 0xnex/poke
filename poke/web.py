"""A local web page for the whole tool. It listens on this computer only."""
import json
import re
import threading
import webbrowser
from datetime import datetime
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import arena, practice, watch
from .cards import show
from .hand import HandError, parse
from .profile import POOL, PRIOR_WEIGHT, STATS, build, estimate, priors_for
from .review import DEFAULTS, range_for, review
from .solve import SolveError, cached, river_price, solve_all
from .tables import Problem

PAGE = Path(__file__).with_name("web.html")
HANDS = Path(__file__).resolve().parent.parent / "hands"
NAME = re.compile(r"hand-[A-Za-z0-9-]{1,60}|example")
ACCURACY = 0.5


@lru_cache(1)
def page():
    """Read once, so editing the file can't break a running server."""
    return PAGE.read_bytes()


def path_of(name):
    if not NAME.fullmatch(name or ""):
        raise Problem("There is no such hand.")
    path = HANDS / f"{name}.txt"
    if not path.exists():
        raise Problem("There is no such hand.")
    return path


def read_all():
    """[(name, hand or None, error)], newest first, the example last."""
    out = []
    for f in sorted(HANDS.glob("hand-*.txt"), reverse=True) + [HANDS / "example.txt"]:
        if f.exists() and NAME.fullmatch(f.stem):
            try:
                out.append((f.stem, parse(f.read_text()), None))
            except HandError as e:
                out.append((f.stem, None, str(e)))
    return out


def saved_hands():
    return [h for name, h, _ in read_all() if h and name != "example"]


def list_hands():
    return [{"name": n, "error": e} | ({} if h is None else {
        "hero": h.hero, "cards": show(h.cards).split(), "board": show(h.board).split(),
        "bb": h.result / h.blinds[1]}) for n, h, e in read_all()]


def solved_view(h, result):
    """The solver's result with each river call's price added."""
    after_flop = [d for d in h.decisions if d.street != "preflop"]
    prices = [river_price(d, p.to_call / h.blinds[1]) for d, p in zip(result["decisions"], after_flop)]
    return dict(result, prices=[p and p.strip() for p in prices])


def show_hand(name):
    text = path_of(name).read_text()
    try:
        h = parse(text)
    except HandError as e:
        return {"name": name, "text": text, "error": str(e)}
    decisions = [{
        "street": d.street, "board": show(d.board).split(), "action": d.action, "amount": d.raise_to or d.amount,
        "pot": d.pot, "to_call": d.to_call, "need": j["need"], "equity": j["equity"], "actual": j["actual"],
        "against": d.opponents, "flag": j["flag"], "comment": j["comment"]} for d, j in review(h)]
    against = sorted({s for d in h.decisions for s in d.opponents})
    ranges = [{"seat": s, "player": h.players.get(s), "text": r[0], "assumed": r[1]}
              for s in against for r in [range_for(h, s, None)]]
    out = {"name": name, "text": text, "hero": h.hero, "cards": show(h.cards).split(), "board": show(h.board).split(),
           "result": h.result, "bb": h.blinds[1], "notes": h.notes, "decisions": decisions, "ranges": ranges}
    try:
        kept, skip = cached(name, h, ACCURACY)
        out |= {"solved": kept and solved_view(h, kept), "skip": skip}
    except SolveError as e:
        out |= {"solved": None, "skip": str(e)}
    return out


def save(text, name=None):
    parse(text)  # raises HandError with the reason
    HANDS.mkdir(exist_ok=True)
    if name and name != "example":
        path = path_of(name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(path)
        return name
    stamp, k = datetime.now().strftime("hand-%Y%m%d-%H%M%S"), 1
    while True:
        name = stamp if k == 1 else f"{stamp}-{k}"
        try:
            with open(HANDS / f"{name}.txt", "x") as f:
                f.write(text)
            return name
        except FileExistsError:
            k += 1


def profile():
    model = build(saved_hands())
    names = sorted(model, key=lambda n: (n != POOL, -model[n]["vpip"][1]))
    players = []
    for n in names:
        priors = priors_for(model, n)
        players.append({"name": "Everyone" if n == POOL else n, "hands": model[n]["vpip"][1], "stats": [
            {"label": label, "done": model[n][k][0], "chances": model[n][k][1], "prior": priors[k],
             "estimate": estimate(*model[n][k], priors[k]), "thin": model[n][k][1] < PRIOR_WEIGHT}
            for k, (label, _) in STATS.items()]})
    return {"hands": len(saved_hands()), "players": players}


class Job:
    """One long task at a time: a solve or an arena run, since each uses most of the processor."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"kind": None, "running": False, "name": None, "log": [], "error": None, "result": None}

    def start(self, kind, name, work):
        with self.lock:
            if self.state["running"]:
                raise Problem("Something is already running. Try again when it finishes.")
            state = self.state = {"kind": kind, "running": True, "name": name, "log": [], "error": None, "result": None}

        def go():
            try:
                state["result"] = work(lambda m: state["log"].extend(str(m).split("\n")))
            except (Problem, SolveError) as e:
                state["error"] = str(e)
            except Exception as e:  # shown on the page instead of vanishing in a thread
                state["error"] = f"{type(e).__name__}: {e}"
            finally:
                state["running"] = False

        threading.Thread(target=go, daemon=True).start()


JOB = Job()
ROOM = practice.Room()


def start_solve(name):
    h = parse(path_of(name).read_text())

    def work(say):
        for _, _, result, why in solve_all([(name, h)], ACCURACY, say):
            if result is None:
                raise Problem(f"This hand can't be solved: {why}.")
        return True

    JOB.start("solve", name, work)


def start_arena(table, players, seconds):
    if table not in ("mine", *arena.TABLES) or players not in range(2, 10) or not 0 <= seconds <= 900:
        raise Problem("Those arena settings aren't valid.")
    hands = saved_hands() if table == "mine" else []
    target = arena.table_from_model(build(hands)) if table == "mine" else arena.TABLES[table]

    def work(say):
        rows, best = arena.run(table, target, players, seconds, 100000, say)
        return {"start": rows[0][:2], "best": rows[2][:2], "gain": rows[2][2:], "hands": len(hands),
                "changes": [{"label": v[3], "from": v[0], "to": best[k]} for k, v in arena.KNOBS.items()
                            if f"{best[k]:.2f}" != f"{v[0]:.2f}"]}

    JOB.start("arena", table, work)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body, status=200, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def ours(self):
        """Refuse other websites that try to reach this server through the browser."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        origins = {f"http://{h}" for h in hosts}
        for shared in getattr(self.server, "shared_as", ()):
            hosts.add(shared)
            origins.add(f"https://{shared}")
        return self.headers.get("Host") in hosts and (origin is None or origin in origins)

    def handle_with(self, work):
        if not self.ours():
            self.reply({"error": "Refused."}, 403)
            return
        try:
            self.reply(work())
        except (Problem, HandError, practice.Illegal) as e:
            self.reply({"error": str(e)}, 400)
        except (KeyError, TypeError, ValueError):
            self.reply({"error": "That request wasn't understood."}, 400)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/" and self.ours():
            self.reply(page(), kind="text/html")
            return
        name = parse_qs(url.query).get("name", [""])[0]
        routes = {"/api/hands": list_hands, "/api/hand": lambda: show_hand(name), "/api/profile": profile,
                  "/api/job": lambda: JOB.state, "/api/defaults": lambda: DEFAULTS,
                  "/api/play": ROOM.state, "/api/style": ROOM.report}
        if url.path not in routes:
            self.reply({"error": "Not found."}, 404)
            return
        self.handle_with(routes[url.path])

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if self.headers.get_content_type() != "application/json" or not 0 < size <= 100_000:
            self.reply({"error": "Send a small JSON request."}, 400)
            return
        raw = self.rfile.read(size)

        def work():
            body = json.loads(raw)
            if self.path == "/api/save":
                return {"name": save(str(body["text"]), body.get("name"))}
            if self.path == "/api/deal":
                return ROOM.deal(body["table"])
            if self.path == "/api/hint":
                return ROOM.hint(body["game"], body["step"])
            if self.path == "/api/act":
                return ROOM.act(body["game"], body["step"], body["act"])
            if self.path == "/api/watch":
                if not ROOM.open():
                    return {"ready": False, "error": ROOM.error}
                return watch.ahead(body["points"], body["button"], body["hands"])
            if self.path == "/api/solve":
                start_solve(body["name"])
            elif self.path == "/api/arena":
                start_arena(body["table"], int(body["players"]), float(body["seconds"]))
            else:
                raise Problem("Not found.")
            return {"ok": True}

        self.handle_with(work)


def serve(port, open_browser=True, shared_as=None):
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        print(f"Port {port} is in use. Try: python3 -m poke web --port {port + 1}")
        return 1
    server.daemon_threads = True
    server.shared_as = [shared_as] if shared_as else []
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"poke is running at {url}\nPress Ctrl+C to stop.", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        ROOM.close()
    return 0
