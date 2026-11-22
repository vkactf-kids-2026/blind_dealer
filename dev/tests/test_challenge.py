import concurrent.futures
from contextlib import closing
import http.cookiejar
import http.client
import importlib.util
import json
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch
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

    def test_solver_recovers_lost_start_and_move_responses(self):
        original_send = server.Handler.send
        dropped = set()
        guard = threading.Lock()
        recovered_reads = []

        def lose_first_response(handler, status, body, *args, **kwargs):
            with guard:
                if handler.path in ("/api/new", "/api/guess") and status == 200:
                    if handler.path not in dropped:
                        dropped.add(handler.path)
                        # The operation has committed, but no headers or body
                        # reach the client, including the first session cookie.
                        handler.close_connection = True
                        return
                if handler.path == "/api/state":
                    recovered_reads.append(handler.path)
            return original_send(handler, status, body, *args, **kwargs)

        with patch.object(server.Handler, "send", lose_first_response):
            self.assertEqual(solver.solve(self.url), server.FLAG)
        self.assertEqual(dropped, {"/api/new", "/api/guess"})
        self.assertTrue(recovered_reads)

    def test_solver_finishes_when_all_move_response_bodies_are_lost(self):
        original_send = server.Handler.send
        moves = []

        def lose_move_response(handler, status, body, *args, **kwargs):
            if handler.path == "/api/guess":
                moves.append(status)
                handler.close_connection = True
                return
            return original_send(handler, status, body, *args, **kwargs)

        with patch.object(server.Handler, "send", lose_move_response):
            self.assertEqual(solver.solve(self.url), server.FLAG)
        self.assertEqual(moves, [200] * 10)

    def test_start_retry_without_cookie_returns_same_table(self):
        request_id = "a1" * 16
        first = self.post("/api/new", {"request_id": request_id})
        token = next(iter(self.cookies)).value
        fresh = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(self.url + "/api/new",
            data=json.dumps({"request_id": request_id}).encode(),
            headers={"Content-Type": "application/json"})
        with fresh.open(request, timeout=5) as response:
            self.assertEqual(json.load(response), first)
            self.assertIn(f"dealer={token};", response.headers["Set-Cookie"])
        self.assertNotEqual(token, request_id)
        different = self.post("/api/new", {"request_id": "b2" * 16})
        self.assertNotEqual(next(iter(self.cookies)).value, token)
        self.assertEqual(different["round"], 1)

    def test_solver_recovers_after_more_than_five_lost_responses(self):
        original_send = server.Handler.send
        dropped = {"/api/new": 0, "/api/guess": 0, "/api/state": 0}
        guard = threading.Lock()

        def lose_responses(handler, status, body, *args, **kwargs):
            with guard:
                if handler.path in dropped and dropped[handler.path] < 6:
                    dropped[handler.path] += 1
                    handler.close_connection = True
                    return
            return original_send(handler, status, body, *args, **kwargs)

        with patch.object(server.Handler, "send", lose_responses):
            self.assertEqual(solver.solve(self.url), server.FLAG)
        self.assertEqual(dropped, dict.fromkeys(dropped, 6))

    def test_simultaneous_start_retries_create_only_one_table(self):
        request_id = "c3" * 16

        def start(_):
            request = urllib.request.Request(self.url + "/api/new",
                data=json.dumps({"request_id": request_id}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.headers["Set-Cookie"], json.load(response)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            replies = list(pool.map(start, range(8)))
        self.assertTrue(all(reply == replies[0] for reply in replies))

    def test_invalid_request_ids_are_rejected(self):
        for request_id in ([], 123, "", "x" * 32, "a" * 33):
            self.post("/api/new", {"request_id": request_id}, 400)

    def test_static_files_and_source(self):
        for route, relative, mime in [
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

    def test_page_contains_styles_and_script_without_asset_requests(self):
        status, body, headers = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        page = body.decode("utf-8")
        css = (ROOT / "dev/static/style.css").read_text(encoding="utf-8")
        js = (ROOT / "dev/static/app.js").read_text(encoding="utf-8")
        self.assertIn("<style>\n" + css + "\n</style>", page)
        self.assertIn("<script>\n" + js + "\n</script>", page)
        self.assertNotIn('href="/style.css"', page)
        self.assertNotIn('src="/app.js"', page)
        self.assertLess(page.index('id="new"'), page.index("<script>"))
        host, port = self.service.server_address
        with closing(http.client.HTTPConnection(host, port, timeout=5)) as client:
            client.request("GET", "/")
            response = client.getresponse()
            self.assertEqual(response.version, 11)
            self.assertEqual(response.getheader("Connection"), "close")
            payload = response.read()
            self.assertEqual(len(payload), int(response.getheader("Content-Length")))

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

    def test_slow_response_does_not_hold_session_or_registry_lock(self):
        self.post("/api/new", {})
        token = next(iter(self.cookies)).value
        entered = threading.Event()
        release = threading.Event()
        original_send = server.Handler.send

        def slow_send(handler, *args, **kwargs):
            if handler.headers.get("X-Test-Stall") == "yes":
                entered.set()
                if not release.wait(4):
                    raise RuntimeError("Test timed out waiting for release")
            return original_send(handler, *args, **kwargs)

        def slow_client():
            request = urllib.request.Request(self.url + "/api/state", headers={
                "Cookie": f"dealer={token}", "X-Test-Stall": "yes"})
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status

        with patch.object(server.Handler, "send", slow_send):
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(slow_client)
                try:
                    self.assertTrue(entered.wait(2))
                    self.assertEqual(self.request("/api/state")[0], 200)
                    self.post("/api/new", {})
                finally:
                    release.set()
                self.assertEqual(future.result(timeout=5), 200)

    def test_game_lock_does_not_block_other_players(self):
        self.post("/api/new", {})
        token = next(iter(self.cookies)).value
        game = self.service.get_game(token)

        def read_locked_game():
            request = urllib.request.Request(self.url + "/api/state", headers={
                "Cookie": f"dealer={token}"})
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            with game.lock:
                future = pool.submit(read_locked_game)
                # Requests for a new player must complete while this game's lock is held.
                request = urllib.request.Request(self.url + "/api/new", data=b"{}",
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(json.load(response)["status"], "playing")
            self.assertEqual(future.result(timeout=5), 200)

    def test_concurrent_duplicate_guess_advances_only_once(self):
        self.post("/api/new", {})
        token = next(iter(self.cookies)).value
        game = self.service.get_game(token)
        with game.lock:
            dealer = game.dealer
            cards = server.shuffle((dealer.a * dealer.state + dealer.c) % server.MODULUS)[:5]

        def guess(_):
            request = urllib.request.Request(self.url + "/api/guess",
                data=json.dumps({"round": 1, "cards": cards}).encode(),
                headers={"Content-Type": "application/json", "Cookie": f"dealer={token}"})
            try:
                response = urllib.request.urlopen(request, timeout=5)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                response.read()
                return response.status

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(guess, range(8)))
        self.assertEqual(statuses.count(200), 1)
        self.assertEqual(statuses.count(409), 7)
        self.assertEqual(json.loads(self.request("/api/state")[1])["wins"], 1)


if __name__ == "__main__":
    unittest.main()
