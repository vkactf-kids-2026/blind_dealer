#!/usr/bin/env python3
"""Reference exploit, Python standard library only."""

import argparse
import json
import http.cookiejar
import urllib.request

MODULUS = 2**31 - 1
CARDS = tuple(rank + suit for suit in "CDHS" for rank in "JQKA")


def decode(deck):
    remaining = list(CARDS)
    ticket = 0
    weight = 1
    for card in deck:
        index = remaining.index(card)
        ticket += index * weight
        weight *= len(remaining)
        remaining.pop(index)
    return ticket


def encode(ticket):
    remaining = list(CARDS)
    deck = []
    while remaining:
        ticket, index = divmod(ticket, len(remaining))
        deck.append(remaining.pop(index))
    return deck


def solve(base_url):
    """Recover the generator and win a fresh cookie-backed HTTP session."""
    base_url = base_url.rstrip("/")
    client = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def post(path, message):
        request = urllib.request.Request(
            base_url + path, data=json.dumps(message).encode(),
            headers={"Content-Type": "application/json"})
        with client.open(request, timeout=10) as response:
            return json.load(response)

    game = post("/api/new", {})
    x1, x2, x3 = map(decode, game["practice"])
    a = (x3 - x2) * pow((x2 - x1) % MODULUS, -1, MODULUS) % MODULUS
    c = (x2 - a * x1) % MODULUS
    state = x3
    for number in range(1, game["rounds"] + 1):
        if game.get("round") != number:
            raise RuntimeError(f"Unexpected round: {game}")
        state = (a * state + c) % MODULUS
        game = post("/api/guess", {"round": number, "cards": encode(state)[:5]})
        if game.get("wins") != number or game.get("status") == "lost":
            raise RuntimeError(f"Prediction failed: {game}")
    if game.get("status") != "won":
        raise RuntimeError(f"Unexpected final state: {game}")
    return game["flag"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("url", nargs="?", default="http://127.0.0.1:8080")
    args = parser.parse_args()
    print(solve(args.url))
