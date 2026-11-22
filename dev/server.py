#!/usr/bin/env python3
"""Blind Dealer: browser card game. Source distributed to players."""
import json
import hashlib
import hmac
import os
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MODULUS = 2**31 - 1
CARDS = tuple(rank + suit for suit in "CDHS" for rank in "JQKA")
ROUNDS = 10
FLAG = os.environ.get("FLAG", "vka{local_test_only}")
SESSION_TTL = 1800
MAX_SESSIONS = 4096
WORKERS = int(os.environ.get("WORKERS", "32"))
STATIC = Path(__file__).resolve().parent / "static"


def shuffle(ticket):
    remaining = list(CARDS)
    result = []
    while remaining:
        ticket, index = divmod(ticket, len(remaining))
        result.append(remaining.pop(index))
    return result


class Dealer:
    def __init__(self):
        self.a = secrets.randbelow(MODULUS - 2) + 2
        self.c = secrets.randbelow(MODULUS - 1) + 1
        while True:
            self.state = secrets.randbelow(MODULUS)
            if (self.a * self.state + self.c) % MODULUS != self.state:
                break

    def deal(self):
        self.state = (self.a * self.state + self.c) % MODULUS
        return shuffle(self.state)


class Game:
    def __init__(self):
        self.lock = threading.Lock()
        self.dealer = Dealer()
        self.practice = [self.dealer.deal() for _ in range(3)]
        self.wins = 0
        self.status = "playing"
        self.last_deck = None
        self.expires = time.monotonic() + SESSION_TTL

    def view(self):
        result = dict(practice=self.practice, wins=self.wins, rounds=ROUNDS,
                      round=self.wins + 1 if self.status == "playing" else None,
                      status=self.status)
        if self.status == "won":
            result["flag"] = FLAG
        if self.last_deck is not None:
            result["deck"] = self.last_deck
        return result


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def send(self, status, body, content_type="application/json; charset=utf-8", cookie=None):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        # Explicit framing for intermediaries; idle keep-alive connections must
        # not occupy the finite worker pool while players think about a move.
        self.send_header("Connection", "close")
        self.close_connection = True
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def session_id(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            return cookie["dealer"].value if "dealer" in cookie else None
        except CookieError:
            return None

    def do_GET(self):
        route = self.path.split("?", 1)[0]
        if route == "/":
            self.send(200, self.server.page, "text/html; charset=utf-8")
            return
        files = {"/app.js": (STATIC / "app.js", "text/javascript; charset=utf-8"),
                 "/style.css": (STATIC / "style.css", "text/css; charset=utf-8"),
                 "/source": (Path(__file__).resolve(), "text/plain; charset=utf-8")}
        if route in files:
            path, mime = files[route]
            self.send(200, path.read_bytes(), mime)
        elif route == "/api/state":
            game = self.server.get_game(self.session_id())
            if game is None:
                self.send(404, dict(error="Сначала начните новую игру."))
            else:
                with game.lock:
                    body = game.view()
                self.send(200, body)
        else:
            self.send(404, dict(error="Not found"))

    def do_POST(self):
        if self.path not in ("/api/new", "/api/guess"):
            self.send(404, dict(error="Not found"))
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024:
                self.send(413, dict(error="Expected 1–1024 bytes"))
                return
            if self.headers.get_content_type() != "application/json":
                self.send(415, dict(error="Expected application/json"))
                return
            message = json.loads(self.rfile.read(length))
            if not isinstance(message, dict):
                raise ValueError()
        except (ValueError, UnicodeDecodeError):
            self.send(400, dict(error="Expected JSON object"))
            return
        request_id = message.get("request_id")
        if request_id is not None and (not isinstance(request_id, str)
                or len(request_id) != 32
                or any(char not in "0123456789abcdef" for char in request_id)):
            self.send(400, dict(error="Invalid request_id"))
            return
        if self.path == "/api/new":
            # Creating a dealer and writing the response must not block other games.
            game = Game()
            # Retries of the same start request must return the same table and
            # cookie, even if the first response was lost. The secret prevents
            # deriving another session's cookie from its request identifier.
            token = (hmac.new(self.server.session_secret, request_id.encode(),
                              hashlib.sha256).hexdigest() if request_id is not None
                     else secrets.token_urlsafe(32))
            with self.server.lock:
                self.server.cleanup_sessions()
                existing = self.server.sessions.get(token)
                if existing is not None:
                    game = existing
                    available = True
                else:
                    self.server.sessions.pop(self.session_id(), None)
                    available = len(self.server.sessions) < MAX_SESSIONS
                    if available:
                        self.server.sessions[token] = game
            if available:
                with game.lock:
                    body = game.view()
                self.send(200, body, cookie=
                          f"dealer={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}")
            else:
                self.send(503, dict(error="Все столы заняты. Попробуйте позже."))
            return
        game = self.server.get_game(self.session_id())
        if game is None:
            self.send(404, dict(error="Сессия истекла. Начните новую игру."))
            return
        # Only requests for the same game are serialized. Never write to a
        # client socket while holding either the registry lock or a game lock.
        with game.lock:
            status, body = self.guess(game, message)
        self.send(status, body)

    def guess(self, game, message):
        if game.status != "playing":
            return 409, dict(error="Игра закончена. Начните новую игру.")
        if type(message.get("round")) is not int or message["round"] != game.wins + 1:
            return 409, dict(error="Неверный номер раунда. Обновите страницу.")
        cards = message.get("cards")
        if (not isinstance(cards, list) or len(cards) != 5
                or any(not isinstance(card, str) or card not in CARDS for card in cards)
                or len(set(cards)) != 5):
            return 400, dict(error="Выберите пять разных карт.")
        deck = game.dealer.deal()
        if cards != deck[:5]:
            game.status = "lost"
            game.last_deck = deck
        else:
            game.wins += 1
            if game.wins == ROUNDS:
                game.status = "won"
        return 200, game.view()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, handler=Handler):
        # Deliver a complete UI in one response so a failed asset request cannot
        # leave players with an unstyled page or an inactive start button.
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        css = (STATIC / "style.css").read_text(encoding="utf-8")
        js = (STATIC / "app.js").read_text(encoding="utf-8")
        page = page.replace('<link rel="stylesheet" href="/style.css">',
                            "<style>\n" + css + "\n</style>")
        page = page.replace('<script src="/app.js" defer></script>', "")
        page = page.replace("</body>", "<script>\n" + js + "\n</script>\n</body>")
        self.page = page.encode("utf-8")
        self.sessions = {}
        self.session_secret = secrets.token_bytes(32)
        self.lock = threading.Lock()
        self.next_cleanup = 0
        # Threads share the in-memory sessions; process workers would split them.
        self.workers = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="dealer")
        self.slots = threading.BoundedSemaphore(WORKERS + self.request_queue_size)
        super().__init__(address, handler)

    def cleanup_sessions(self):
        """Called under the registry lock, at most once a second."""
        now = time.monotonic()
        if now < self.next_cleanup and len(self.sessions) < MAX_SESSIONS:
            return
        self.sessions = {key: game for key, game in self.sessions.items()
                         if game.expires > now}
        self.next_cleanup = now + 1

    def get_game(self, token):
        with self.lock:
            game = self.sessions.get(token)
            if game is not None and game.expires <= time.monotonic():
                del self.sessions[token]
                return None
            return game

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            self.workers.submit(self.run_request, request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def run_request(self, request, client_address):
        try:
            self.process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def server_close(self):
        super().server_close()
        self.workers.shutdown(wait=True)


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    with Server((host, port)) as server:
        print(f"Blind Dealer: http://{host}:{port}", flush=True)
        server.serve_forever()
