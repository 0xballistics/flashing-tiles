"""The web page in a real browser. Skipped unless Playwright and its Chromium are installed."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

from coach.store import Store

sync = pytest.importorskip("playwright.sync_api")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WATCH = """key => { window.seen = []; (function look() {   // the squares, of these, that show a white piece on screen
  const o = document.querySelector('cg-board').getBoundingClientRect(), u = o.width / 8;
  const p = [...document.querySelectorAll('cg-board piece.white:not(.ghost)')].map(p => { const r = p.getBoundingClientRect();
    return 'abcdefgh'[Math.floor((r.x + r.width / 2 - o.x) / u)] + (8 - Math.floor((r.y + r.height / 2 - o.y) / u)); });
  seen.push(key.filter(k => p.includes(k)));
  requestAnimationFrame(look); })() }"""


class Page:
    def __init__(self, data, browser):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.url = f"http://localhost:{s.getsockname()[1]}"
        env = {**os.environ, "COACH_DATA": str(data), "PORT": self.url.rsplit(":")[-1], "OPENROUTER_API_KEY": "", "ANTHROPIC_API_KEY": ""}
        self.server = subprocess.Popen([sys.executable, "-m", "coach"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        for _ in range(120):
            try:
                self.get("state")
                break
            except OSError:
                time.sleep(.25)
        self.errors, self.page = [], browser.new_page(viewport={"width": 1200, "height": 860})
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.goto(self.url)
        self.page.wait_for_selector("cg-board piece")

    def get(self, path):
        return json.load(urllib.request.urlopen(f"{self.url}/api/{path}"))

    def pieces(self):
        return set(self.page.evaluate("[...document.querySelectorAll('cg-board piece:not(.ghost)')].map(p => p.cgKey + ' ' + p.cgPiece)"))

    def drag(self, a, b):
        box = self.page.locator("cg-board").bounding_box()
        u, m = box["width"] / 8, self.page.mouse
        at = lambda s: (box["x"] + ("abcdefgh".index(s[0]) + .5) * u, box["y"] + (8 - int(s[1]) + .5) * u)
        self.page.wait_for_timeout(300)
        m.move(*at(a)); m.down(); m.move(*at(b), steps=4); m.up()
        self.page.evaluate("window.seen = []")

    def strayed(self, a, b):
        """Frames since the drop in which the piece was anywhere but on its new square."""
        frames = self.page.evaluate("seen")
        assert len(frames) > 5
        return [r for r in frames if r != [b]]


@pytest.fixture(scope="module")
def browser():
    with sync.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except sync.Error:
            pytest.skip("Chromium for Playwright is not installed")
        yield b
        b.close()


@pytest.fixture
def start(tmp_path, browser):
    opened = []

    def go(fen, mistake=None):
        store = Store(tmp_path / "coach.db")
        g = store.insert("games", started="2026-01-01T10:00:00", color="white", opponent="stockfish", level="gentle", handicap="none", start_fen=fen)
        for _ in range(2 if mistake else 0):      # the same position twice, so "Next position" has one to show
            store.add_mistake(game_id=g, ply=0, fen=fen, played=mistake[0], best=mistake[1], best_line="", fact="x", win_drop=50, theme="missed_mate", severity="blunder", phase="endgame")
        opened.append(Page(tmp_path, browser))
        return opened[-1]
    yield go
    for p in opened:
        p.page.close()
        p.server.terminate()
        p.server.wait(10)


def wait_moves(p, n):
    p.page.wait_for_function("n => document.querySelectorAll('.moves').length && document.querySelector('.moves').innerText.split(/\\s+/).filter(x => x && !/^\\d+\\.$/.test(x)).length >= n", arg=n, timeout=20000)
    p.page.wait_for_timeout(300)


def test_piece_stays_where_it_was_dropped(start):
    p = start("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
    p.page.evaluate(WATCH, ["e2", "e4"])
    p.drag("e2", "e4")
    wait_moves(p, 2)
    assert p.strayed("e2", "e4") == [] and not p.errors


def test_promotion_shows_the_chosen_piece(start):
    p = start("7k/P7/8/8/8/8/6pp/4K2R w K - 0 1")
    p.page.evaluate(WATCH, ["a7", "a8"])
    p.drag("a7", "a8")
    p.page.click("#promote button[value=r]")
    wait_moves(p, 1)
    assert p.strayed("a7", "a8") == [] and "a8 white rook" in p.pieces() and not p.errors


def test_castling_moves_both_pieces_at_once(start):
    p = start("rnbqk1nr/pppp1ppp/8/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 1")
    p.page.evaluate(WATCH, ["e1", "g1"])
    p.drag("e1", "g1")
    wait_moves(p, 2)
    assert p.strayed("e1", "g1") == [] and {"g1 white king", "f1 white rook"} <= p.pieces() and not p.errors


def test_piece_goes_back_when_the_move_cannot_be_sent(start):
    p = start("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
    before = p.pieces()
    p.page.route("**/api/move", lambda r: r.abort())
    p.drag("e2", "e4")
    p.page.wait_for_selector("#toast:not([hidden])")
    p.page.wait_for_timeout(400)
    assert p.pieces() == before
    p.page.unroute("**/api/move")
    p.drag("e2", "e4")          # and it can be tried again
    wait_moves(p, 2)
    assert "e4 white pawn" in p.pieces() and not p.errors


def test_practice_keeps_a_right_answer_and_resets_a_wrong_one(start):
    fen = "6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1"
    p = start(fen, ("a1a2", "a1a8"))
    p.page.click("nav button[data-view=practice]")
    p.page.click("text=Practise ahead")
    p.page.wait_for_selector("text=Find a good move")
    before = p.pieces()
    p.drag("a1", "a2")
    p.page.wait_for_selector("text=is not it")
    p.page.wait_for_timeout(400)
    assert p.pieces() == before
    p.page.click("text=Next position")
    p.page.wait_for_selector("text=Find a good move")
    p.page.evaluate(WATCH, ["a1", "a8"])
    p.drag("a1", "a8")
    p.page.wait_for_selector("text=works")
    p.page.wait_for_timeout(400)
    assert p.strayed("a1", "a8") == []
    p.page.click("text=Next position")
    p.page.wait_for_selector("text=Find a good move")
    p.page.wait_for_timeout(400)
    assert p.pieces() == before and not p.errors
