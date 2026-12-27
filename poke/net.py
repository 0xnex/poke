"""The web server of the bot network:  python3 -m poke net   See docs/network.md"""
import json
import signal
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import practice, tables, web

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
        elif do == "remove":
            tables.remove(name)
            print(f"{name} can't join any more. Past results stay on the leaderboard.")
        else:
            names = tables.read(tables.HOME / "names.json")
            for n in sorted(tables.read(tables.HOME / "bots.json").values()):
                print(f"bot     {n}")
            for k, note in sorted(tables.read(tables.HOME / "links.json").items(), key=lambda x: x[1]):
                print(f"person  {note}" + (f" (plays as {names[k]})" if k in names else " (hasn't opened the link yet)"))
    except tables.Problem as e:
        print(e)
        return 1
    return 0


# ---------------------------------------------------------------- the web server

class Handler(web.Handler):
    """Only the network's tables: none of the pages or hands of `poke web` can be reached from here."""
    timeout = 30

    def do_GET(self):
        url = urlparse(self.path)
        if not self.ours():
            self.reply({"error": "Refused."}, 403)
        elif url.path == "/":
            self.reply(web.page().replace(b"const NET = false;", b"const NET = true;"), kind="text/html")
        elif url.path == "/bot.py":
            self.reply(EXAMPLE.read_bytes(), kind="text/x-python")
        elif url.path == "/api/live":
            self.handle_with(lambda: self.server.lobby.tables["bots"].live(int(parse_qs(url.query).get("after", ["0"])[0])))
        elif url.path == "/api/mixed":
            room = self.server.lobby.tables["mixed"]
            self.handle_with(lambda: {**room.look(), "leaders": room.live(-1)["leaders"]})
        else:
            self.reply({"error": "Not found."}, 404)

    def do_POST(self):
        size = self.headers.get("Content-Length") or ""
        if self.headers.get_content_type() != "application/json" or not size.isdecimal() or not 0 < int(size) <= 2000:
            self.close_connection = True
            self.reply({"error": "Send a small JSON request."}, 400)
            return
        raw, lobby = self.rfile.read(int(size)), self.server.lobby
        kind, _, key = (self.headers.get("Authorization") or "").partition(" ")

        def work():
            body = json.loads(raw)
            if type(body) is not dict:
                raise ValueError("not an object")
            who = lobby.who(key.strip() if kind == "Bearer" else "")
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


def serve(port, shared_as=None):
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        print(f"Port {port} is in use. Try: python3 -m poke net --port {port + 1}")
        return 1
    print("Getting the bots ready...", flush=True)
    practice.foes()
    server.daemon_threads, server.shared_as, server.lobby = True, shared_as, tables.Lobby()
    tables.write(tables.HOME / "address.json", {"address": f"https://{shared_as}" if shared_as else f"http://127.0.0.1:{port}"})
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
