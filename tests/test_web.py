import json
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from poke import web
from tests.test_core import EXAMPLE


class Web(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name) / "hands"
        for name, value in (("HANDS", self.dir), ("cached", lambda *a: (None, "no solver in this test"))):
            patch = mock.patch.object(web, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, **headers):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data, {"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req) as r:
                raw = r.read()
                return r.status, json.loads(raw) if path != "/" else raw.decode()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_save_list_review_edit(self):
        self.assertIn("<title>poke</title>", self.call("/")[1])
        name = self.call("/api/save", {"text": EXAMPLE})[1]["name"]
        self.assertNotEqual(name, self.call("/api/save", {"text": EXAMPLE})[1]["name"])
        self.assertEqual(len(self.call("/api/hands")[1]), 2)
        hand = self.call(f"/api/hand?name={name}")[1]
        self.assertEqual([d["flag"] for d in hand["decisions"]], [False, False, False, True])
        self.assertEqual(self.call("/api/profile")[1]["hands"], 2)
        code, reply = self.call("/api/save", {"name": name, "text": EXAMPLE.replace("result: -121", "")})
        self.assertEqual(code, 400)
        self.assertIn("finished hands only", reply["error"])
        self.assertEqual((self.dir / f"{name}.txt").read_text(), EXAMPLE)

    def test_page_script_is_valid(self):
        """One name declared twice stops the whole page."""
        script = web.PAGE.read_text().split("<script>")[1]
        names = re.findall(r"^(?:const|let|(?:async )?function) ([$\w]+)", script, re.M)
        if shutil.which("node"):
            check = subprocess.run(["node", "--check", "-"], input=script.split("</script>")[0], text=True, capture_output=True)
            self.assertEqual(check.returncode, 0, check.stderr)
        self.assertGreater(len(names), 40)
        self.assertEqual(sorted(n for n in set(names) if names.count(n) > 1), [])

    def test_watch(self):
        from poke import practice
        from tests.test_practice import FOES
        with mock.patch.object(practice, "foes", lambda: FOES), mock.patch.object(web.ROOM, "open", lambda: True):
            code, h = self.call("/api/watch", {"points": [2000] * 6, "button": 0, "hands": 3})
            self.assertEqual((code, h["played"], sum(h["points"])), (200, 3, 12000))
            for bad in ({"points": [1] * 6, "button": 0, "hands": 1}, {"points": [2000] * 6, "button": 0, "hands": 10 ** 9}, {}):
                self.assertEqual(self.call("/api/watch", bad)[0], 400)

    def test_everyone_folds_to_the_big_blind(self):
        text = "blinds: 1/2\nseats: BTN=100, SB=100, BB=100\nhero: BB Ts8d\npreflop: BTN fold, SB fold\nresult: 1\n"
        name = self.call("/api/save", {"text": text})[1]["name"]
        self.assertEqual(self.call(f"/api/hand?name={name}")[1]["decisions"], [])
        self.assertEqual(self.call("/api/profile")[1]["hands"], 1)

    def test_stays_inside_the_hands_folder(self):
        for name in ("../README", "hand-../../x", "/etc/passwd", ""):
            self.assertEqual(self.call(f"/api/hand?name={name}")[0], 400)
            if name:
                self.assertEqual(self.call("/api/save", {"name": name, "text": EXAMPLE})[0], 400)

    def test_other_websites_are_refused(self):
        self.assertEqual(self.call("/api/hands", Host="evil.example")[0], 403)
        self.assertEqual(self.call("/api/save", {"text": EXAMPLE}, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.call("/api/save", {"text": EXAMPLE}, **{"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(self.call("/api/hands")[1], [])

    def test_shared_name(self):
        name = "box.example.ts.net"
        self.assertEqual(self.call("/api/hands", Host=name)[0], 403)
        self.server.shared_as = [name]
        self.assertEqual(self.call("/api/hands", Host=name)[0], 200)
        self.assertEqual(self.call("/api/save", {"text": EXAMPLE}, Host=name, Origin=f"https://{name}")[0], 200)
        self.assertEqual(self.call("/api/save", {"text": EXAMPLE}, Host=name, Origin="https://evil.example")[0], 403)

    def test_practice_routes(self):
        with mock.patch.object(web.ROOM, "open", lambda: False):
            self.assertEqual(self.call("/api/play")[1]["ready"], False)
            self.assertEqual(self.call("/api/deal", {"table": "mixed"})[0], 400)
        self.assertEqual(self.call("/api/deal", {"table": "nope"})[0], 400)
        self.assertEqual(self.call("/api/act", {"game": "x", "step": 0, "act": "call"})[0], 400)

    def test_bad_arena_settings(self):
        for bad in ({"table": "x", "players": 6, "seconds": 1}, {"table": "loose", "players": 99, "seconds": 1}, {}):
            self.assertEqual(self.call("/api/arena", bad)[0], 400)


if __name__ == "__main__":
    unittest.main()
