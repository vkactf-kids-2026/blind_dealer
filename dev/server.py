#!/usr/bin/env python3
"""Blind Dealer: browser card game. Source distributed to players."""
import json
import os
import secrets
import threading
import time
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MODULUS = 2**31 - 1
CARDS = tuple(rank + suit for suit in "CDHS" for rank in "JQKA")
ROUNDS = 10
FLAG = os.environ.get("FLAG", "vka{local_test_only}")
SESSION_TTL = 1800
MAX_SESSIONS = 4096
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
        files = {"/": (STATIC / "index.html", "text/html; charset=utf-8"),
                 "/app.js": (STATIC / "app.js", "text/javascript; charset=utf-8"),
                 "/style.css": (STATIC / "style.css", "text/css; charset=utf-8"),
                 "/source": (Path(__file__).resolve(), "text/plain; charset=utf-8")}
        if route in files:
            path, mime = files[route]
            self.send(200, path.read_bytes(), mime)
        elif route == "/api/state":
            with self.server.lock:
                game = self.server.sessions.get(self.session_id())
                if game is None or game.expires <= time.monotonic():
                    self.send(404, dict(error="Сначала начните новую игру."))
                else:
                    self.send(200, game.view())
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
        with self.server.lock:
            now = time.monotonic()
            for key in list(self.server.sessions):
                if self.server.sessions[key].expires <= now:
                    del self.server.sessions[key]
            if self.path == "/api/new":
                self.server.sessions.pop(self.session_id(), None)
                if len(self.server.sessions) >= MAX_SESSIONS:
                    self.send(503, dict(error="Все столы заняты. Попробуйте позже."))
                    return
                token = secrets.token_urlsafe(32)
                game = Game()
                self.server.sessions[token] = game
                self.send(200, game.view(), cookie=
                          f"dealer={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}")
                return
            game = self.server.sessions.get(self.session_id())
            if game is None:
                self.send(404, dict(error="Сессия истекла. Начните новую игру."))
                return
            if game.status != "playing":
                self.send(409, dict(error="Игра закончена. Начните новую игру."))
                return
            if type(message.get("round")) is not int or message["round"] != game.wins + 1:
                self.send(409, dict(error="Неверный номер раунда. Обновите страницу."))
                return
            cards = message.get("cards")
            if (not isinstance(cards, list) or len(cards) != 5
                    or any(not isinstance(card, str) or card not in CARDS for card in cards)
                    or len(set(cards)) != 5):
                self.send(400, dict(error="Выберите пять разных карт."))
                return
            deck = game.dealer.deal()
            if cards != deck[:5]:
                game.status = "lost"
                game.last_deck = deck
            else:
                game.wins += 1
                if game.wins == ROUNDS:
                    game.status = "won"
            self.send(200, game.view())


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, handler=Handler):
        self.sessions = {}
        self.lock = threading.Lock()
        super().__init__(address, handler)


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    with Server((host, port)) as server:
        print(f"Blind Dealer: http://{host}:{port}", flush=True)
        server.serve_forever()
