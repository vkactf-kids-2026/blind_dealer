import concurrent.futures
import http.cookiejar
import importlib.util
import json
from pathlib import Path
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


server = load("challenge", ROOT / "dev" / "server.py")
solver = load("solver", ROOT / "solution" / "solve.py")


class ChallengeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.FLAG = "vka{integration_test}"
        cls.service = server.Server(("127.0.0.1", 0))
        host, port = cls.service.server_address
        cls.url = f"http://{host}:{port}"
        cls.thread = threading.Thread(target=cls.service.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.service.shutdown()
        cls.service.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        self.cookies = http.cookiejar.CookieJar()
        self.client = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies))

    def request(self, path, message=None, *, raw=None, content_type="application/json"):
        body = raw if raw is not None else (
            json.dumps(message).encode() if message is not None else None)
        request = urllib.request.Request(self.url + path, data=body,
                                         headers={"Content-Type": content_type})
        try:
            response = self.client.open(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, response.read(), response.headers

    def post(self, path, message, expected=200):
        status, body, _ = self.request(path, message)
        self.assertEqual(status, expected, body)
        return json.loads(body)

    def test_exploit_recovers_flag_in_30_independent_sessions(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(solver.solve, [self.url] * 30))
        self.assertEqual(results, [server.FLAG] * 30)

    def test_static_files_and_source(self):
        for route, relative, mime in [
            ("/", "static/index.html", "text/html"),
            ("/app.js", "static/app.js", "text/javascript"),
            ("/style.css", "static/style.css", "text/css"),
            ("/source", "server.py", "text/plain"),
        ]:
            with self.subTest(route=route):
                status, body, headers = self.request(route)
                self.assertEqual(status, 200)
                self.assertIn(mime, headers["Content-Type"])
                self.assertEqual(body, (ROOT / "dev" / relative).read_bytes())
        for path in ("/../solution/solve.py", "/solution/solve.py", "/unknown"):
            self.assertEqual(self.request(path)[0], 404)

    def test_invalid_requests_do_not_advance_game(self):
        self.post("/api/new", {})
        for raw, expected in [(b"nope", 400), (b"[]", 400),
                              (b"\xff", 400), (b"x" * 1025, 413), (b"", 413)]:
            with self.subTest(raw=raw[:40]):
                status, body, _ = self.request("/api/guess", raw=raw)
                self.assertEqual(status, expected)
                self.assertNotIn("flag", json.loads(body))
        self.assertEqual(self.request("/api/guess", raw=b"{}",
                                      content_type="text/plain")[0], 415)
        for cards in [[], ["JC"], ["JC"] * 5,
                      [[], "QC", "KC", "AC", "JD"],
                      ["XX", "QC", "KC", "AC", "JD"]]:
            self.post("/api/guess", {"round": 1, "cards": cards}, 400)
        for number in (None, True, "1", 0, 2):
            self.post("/api/guess", {"round": number, "cards": list(server.CARDS[:5])}, 409)
        state = json.loads(self.request("/api/state")[1])
        self.assertEqual(state["round"], 1)
        self.assertEqual(state["wins"], 0)
        self.assertNotIn("flag", state)

    def test_wrong_guess_ends_game_and_new_game_replaces_session(self):
        self.post("/api/new", {})
        token = next(iter(self.cookies)).value
        with self.service.lock:
            dealer = self.service.sessions[token].dealer
            wrong = server.shuffle((dealer.a * dealer.state + dealer.c) % server.MODULUS)[:5]
        wrong[0], wrong[1] = wrong[1], wrong[0]
        result = self.post("/api/guess", {"round": 1, "cards": wrong})
        self.assertEqual(result["status"], "lost")
        self.assertNotIn("flag", result)
        self.assertEqual(len(result["deck"]), 16)
        self.post("/api/guess", {"round": 1, "cards": wrong}, 409)
        self.assertEqual(json.loads(self.request("/api/state")[1])["status"], "lost")
        new = self.post("/api/new", {})
        self.assertEqual(new["status"], "playing")
        self.assertNotEqual(next(iter(self.cookies)).value, token)
        with self.service.lock:
            self.assertNotIn(token, self.service.sessions)

    def test_missing_and_expired_sessions(self):
        self.assertEqual(self.request("/api/state")[0], 404)
        self.post("/api/guess", {}, 404)
        self.post("/api/new", {})
        token = next(iter(self.cookies)).value
        with self.service.lock:
            self.service.sessions[token].expires = time.monotonic() - 1
        self.assertEqual(self.request("/api/state")[0], 404)
        self.post("/api/guess", {}, 404)

    def test_round_replay_and_won_state(self):
        game = self.post("/api/new", {})
        x1, x2, state = map(solver.decode, game["practice"])
        p = solver.MODULUS
        a = (state - x2) * pow((x2 - x1) % p, -1, p) % p
        c = (x2 - a * x1) % p
        for number in range(1, 11):
            state = (a * state + c) % p
            guess = {"round": number, "cards": solver.encode(state)[:5]}
            game = self.post("/api/guess", guess)
            self.assertEqual(game["wins"], number)
            self.post("/api/guess", guess, 409)
            if number < 10:
                self.assertNotIn("flag", game)
        self.assertEqual(game["status"], "won")
        self.assertEqual(game["flag"], server.FLAG)
        self.assertEqual(json.loads(self.request("/api/state")[1])["flag"], server.FLAG)


if __name__ == "__main__":
    unittest.main()
