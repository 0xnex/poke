"""The web server of the bot network:  python3 -m poke net   See docs/network.md"""
import html
import ipaddress
import json
import secrets
import signal
import sys
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import google, practice, tables, web

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "bot.py"


def manage(do, name):
    """The owner's commands."""
    try:
        if do == "invite":
            print(f"Key for the bot {name}: {tables.invite(name)}\nSend it privately. It can't be shown again.")
        elif do == "link":
            end = tables.link(name)
            address = tables.read(tables.HOME / "address.json").get("address", "http://127.0.0.1:8094")
            print(f"Link for {name}: {address}/{end}\nSend it privately, to one person. It can't be shown again.")
        elif do == "google":
            path = Path(name).expanduser()
            if not path.is_file():
                raise tables.Problem(f"There is no file {path}.")
            tables.write(tables.HOME / "google-client.json", google.client(json.loads(path.read_text())))
            print(f"Google sign-in is on. You can delete {path} now.")
        elif do == "remove":
            tables.remove(name)
            print(f"{name} can't join any more. Past results stay on the leaderboard.")
        else:
            names = tables.read(tables.HOME / "names.json")
            for n in sorted(tables.read(tables.HOME / "bots.json").values()):
                print(f"bot     {n}")
            for k, note in sorted(tables.read(tables.HOME / "links.json").items(), key=lambda x: x[1]):
                print(f"person  {note}" + (f" (plays as {names[k]})" if k in names else " (hasn't opened the link yet)"))
            links = tables.read(tables.HOME / "links.json")
            for k in tables.read(tables.HOME / "google.json").values():
                if k and k not in links:
                    print(f"google  {names.get(k, '(no name yet)')}")
    except (tables.Problem, google.Failed) as e:
        print(e)
        return 1
    except ValueError:
        print("That file isn't the one Google made.")
        return 1
    return 0


class SignIns:
    """Sign-ins that have gone to Google and not come back yet."""

    def __init__(self, address):
        self.address, self.lock, self.open = address, threading.Lock(), {}
        self.back, self.safe = f"{address}/google/callback", address.startswith("https:")
        # A __Host- cookie can only be set by this exact host over HTTPS.
        self.session, self.trip = ("__Host-poke", "__Host-poke-trip") if self.safe else ("poke", "poke-trip")

    def client(self):
        return tables.read(tables.HOME / "google-client.json")

    def begin(self, guest):
        if not self.client():
            raise tables.Problem("Google sign-in isn't set up yet.")
        url, kept = google.begin(self.client(), self.back)
        trip, now = secrets.token_urlsafe(24), time.time()
        with self.lock:
            self.open = {k: v for k, v in list(self.open.items())[-5000:] if v["ends"] > now}
            self.open[trip] = {**kept, "guest": guest, "ends": now + 600}
        return url, trip

    def finish(self, trip, state, code):
        """(Google's account number, the guest who started). Each trip works once, in the browser that began it."""
        with self.lock:
            kept = self.open.pop(trip, None)
        if not kept or kept["ends"] < time.time() or not secrets.compare_digest(kept["state"].encode(), state.encode()):
            raise google.Failed("This sign-in is too old or was started in another browser.")
        if not code:
            raise google.Failed("You didn't finish signing in with Google.")
        return google.finish(self.client(), self.back, code, kept), kept["guest"]

    def cookie(self, name, value, seconds):
        return f"{name}={value}; Path=/; Max-Age={seconds}; HttpOnly; SameSite=Lax" + ("; Secure" if self.safe else "")


# ---------------------------------------------------------------- the web server

class Gate:
    """Limits how much one visitor or one player can ask for, so nobody can slow the site down for the rest."""
    # requests per second, requests saved up at most, requests at the same time
    VISITOR, GUEST = (10, 60, 20), (100, 200, 6)

    def __init__(self, visitor=VISITOR, guest=GUEST):
        self.lock, self.limits, self.seen = threading.Lock(), {"visitor": visitor, "guest": guest}, {}

    def enter(self, kind, who):
        """Whether this request may go on. If so, `leave` must follow."""
        rate, most, together = self.limits[kind]
        now = time.monotonic()
        with self.lock:
            if len(self.seen) > 5000:  # forget those who have been quiet
                self.seen = {k: v for k, v in self.seen.items() if v[2] or now - v[1] < 60}
            left, then, busy = self.seen.get((kind, who), (most, now, 0))
            left = min(most, left + (now - then) * rate)
            fine = left >= 1 and busy < together
            self.seen[kind, who] = (left - fine, now, busy + fine)
            return fine

    def leave(self, kind, who):
        with self.lock:
            left, then, busy = self.seen[kind, who]
            self.seen[kind, who] = left, then, busy - 1


class Server(ThreadingHTTPServer):
    """At most ROOM requests at once; more are hung up on instead of using up the computer."""
    daemon_threads, request_queue_size, ROOM = True, 128, 250

    def __init__(self, *args):
        super().__init__(*args)
        self.room = threading.BoundedSemaphore(self.ROOM)

    def handle_error(self, request, address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):  # a visitor hanging up is normal
            super().handle_error(request, address)

    def process_request(self, request, address):
        if not self.room.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.room.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.room.release()


class Handler(web.Handler):
    """Only the network's tables: none of the pages or hands of `poke web` can be reached from here."""
    timeout = 15
    headers_out = ()

    def end_headers(self):
        for name, value in self.headers_out:
            self.send_header(name, value)
        self.headers_out = ()
        super().end_headers()

    def cookie(self, name):
        try:
            found = SimpleCookie(self.headers.get("Cookie") or "").get(name)
        except CookieError:
            return ""
        return found.value if found else ""

    def guest(self, optional=False):
        """Who is asking: a key in the header wins over a Google sign-in."""
        kind, _, key = (self.headers.get("Authorization") or "").partition(" ")
        try:
            return self.server.lobby.who(key.strip() if kind == "Bearer" else "", self.cookie(self.server.google.session))
        except tables.Refused:
            if optional:
                return None
            raise

    def visitor(self):
        """The visitor's network address, as told by the proxy in front (Cloudflare or Tailscale)."""
        said = self.headers.get("CF-Connecting-IP") or (self.headers.get("X-Forwarded-For") or "").rpartition(",")[2]
        try:
            ip = ipaddress.ip_address(said.strip() or self.client_address[0])
        except ValueError:
            return "unknown"
        return str(ip if ip.version == 4 else ipaddress.ip_network((ip, 64), strict=False))  # one home has many IPv6 addresses

    def limited(self, work):
        """Do the work unless this player or visitor is asking for too much."""
        guest = self.guest(optional=True) if self.command == "POST" else None
        who, gate = ("guest", guest) if guest else ("visitor", self.visitor()), self.server.gate
        if not gate.enter(*who):
            self.close_connection, self.headers_out = True, [("Retry-After", "5")]
            self.reply({"error": "Too many requests. Wait a few seconds."}, 429)
            return
        try:
            work()
        finally:
            gate.leave(*who)

    def do_GET(self):
        self.limited(self.get)

    def do_POST(self):
        self.limited(self.post)

    def signed_in(self):
        try:
            return bool(self.server.lobby.who("", self.cookie(self.server.google.session)))
        except tables.Refused:
            return False

    def returned(self, query):
        """The browser is back from Google."""
        trips, first = self.server.google, lambda k: query.get(k, [""])[0]
        cookies = [("Set-Cookie", trips.cookie(trips.trip, "", 0))]
        try:
            account, guest = trips.finish(self.cookie(trips.trip), first("state"), first("code"))
            session = self.server.lobby.sign_in(account, guest)
        except (google.Failed, tables.Problem) as e:
            self.headers_out = cookies
            self.reply(f'<!DOCTYPE html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Sign-in</title>'
                       f'<body style="font:18px/1.5 system-ui;margin:3rem auto;max-width:34rem;padding:0 1rem"><h1>You aren\'t signed in</h1>'
                       f'<p>{html.escape(str(e))}</p><p><a href="/#play">Go back and try again</a></p>'.encode(), 400, "text/html")
            return
        self.headers_out = [*cookies, ("Set-Cookie", trips.cookie(trips.session, session, tables.STAYS)), ("Location", "/#play")]
        self.reply(b"", 303, "text/plain")

    def get(self):
        url = urlparse(self.path)
        if not self.ours():
            self.reply({"error": "Refused."}, 403)
        elif url.path == "/":
            self.reply(web.page().replace(b"const NET = false;", b"const NET = true;"), kind="text/html")
        elif url.path == "/bot.py":
            self.reply(EXAMPLE.read_bytes(), kind="text/x-python")
        elif url.path == "/api/live":
            self.handle_with(lambda: self.server.lobby.tables["bots"].live(int(parse_qs(url.query).get("after", ["0"])[0])))
        elif url.path == "/google/callback":
            self.returned(parse_qs(url.query))
        elif url.path == "/api/config":
            self.handle_with(lambda: {"google": bool(self.server.google.client()), "signed_in": self.signed_in()})
        elif url.path == "/api/mixed":
            room = self.server.lobby.tables["mixed"]
            self.handle_with(lambda: {**room.look(), "leaders": room.live(-1)["leaders"]})
        else:
            self.reply({"error": "Not found."}, 404)

    def post(self):
        size = self.headers.get("Content-Length") or ""
        if self.headers.get_content_type() != "application/json" or not size.isdecimal() or not 0 < int(size) <= 2000:
            self.close_connection = True
            self.reply({"error": "Send a small JSON request."}, 400)
            return
        raw, lobby = self.rfile.read(int(size)), self.server.lobby

        def work():
            body = json.loads(raw)
            if type(body) is not dict:
                raise ValueError("not an object")
            trips = self.server.google
            if self.path == "/api/google":
                if f"//{self.headers.get('Host')}" != trips.address.partition(":")[2]:
                    raise tables.Problem(f"To sign in with Google, open {trips.address}")
                who = self.guest(optional=True)
                url, trip = trips.begin(who if who and lobby.person(who) else None)
                self.headers_out = [("Set-Cookie", trips.cookie(trips.trip, trip, 600))]
                return {"url": url}
            if self.path == "/api/signout":
                self.headers_out = [("Set-Cookie", trips.cookie(trips.session, "", 0))]
                return lobby.sign_out(self.cookie(trips.session))
            who = self.guest()
            if self.path == "/api/me":
                return lobby.me(who)
            if self.path == "/api/name":
                return lobby.choose(who, body["name"])
            if self.path == "/api/join":
                return lobby.join(who, body.get("table"))
            if self.path == "/api/turn":
                return lobby.turn(who, body.get("wait", 20))
            if self.path == "/api/game":
                return lobby.tables["mixed"].game(who, body["since"], body["wait"])
            if self.path == "/api/back":
                return lobby.tables["mixed"].back(who)
            if self.path == "/api/act":
                return lobby.table(who).act(who, body["id"], body["act"], body.get("to"))
            if self.path == "/api/history":
                return lobby.history(who, body.get("skip", 0))
            if self.path == "/api/leave":
                return lobby.leave(who)
            raise tables.Problem("Not found.")

        try:
            self.handle_with(work)
        except tables.Refused:
            self.reply({"error": "That key isn't valid."}, 401)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the bot hung up while waiting


def serve(port, shared_as=()):
    """`shared_as` lists the HTTPS names of proxies in front; the first is used in links and for Google."""
    try:
        server = Server(("127.0.0.1", port), Handler)
    except OSError:
        print(f"Port {port} is in use. Try: python3 -m poke net --port {port + 1}")
        return 1
    print("Getting the bots ready...", flush=True)
    practice.foes()
    server.shared_as, server.gate, server.lobby = shared_as, Gate(), tables.Lobby()
    address = f"https://{shared_as[0]}" if shared_as else f"http://127.0.0.1:{port}"
    tables.write(tables.HOME / "address.json", {"address": address})
    server.google = SignIns(address)
    server.lobby.start()

    def quit_(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, quit_)  # so scores are saved however it is stopped
    print(f"The bot table is at http://127.0.0.1:{port}\nPress Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        server.lobby.stop()
    return 0
