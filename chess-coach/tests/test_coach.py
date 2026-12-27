import os
import random
import time

import chess
import pytest
from fastapi.testclient import TestClient

from coach import chesslogic as cl
from coach.agent import Coach
from coach.app import create_app
from coach.budget import Budget
from coach.engine import Engine
from coach import opponents as opp
from coach.game import Controller, Rejected
from coach.llm import LLM, openrouter_name, unsupported
from coach.store import Store
from coach.tools import Toolbox, ToolError
from fake_api import FakeAPI, say, use


@pytest.fixture(scope="module")
def engine():
    e = Engine(nodes=30_000)
    yield e
    e.close()


class FakeLLM(LLM):
    """Answers from a script, so the model path is tested without a network."""
    def __init__(self, answers):
        super().__init__()
        self.client, self.answers, self.prompts = object(), list(answers), []

    def call(self, prompt, shape):
        self.prompts.append(prompt)
        a = self.answers.pop(0) if self.answers else None
        return a(prompt) if callable(a) else a


def wait_for(what, seconds=20):
    end = time.time() + seconds
    while not what():
        assert time.time() < end, "timed out"
        time.sleep(.01)


class FakeMaia:
    status = "ready"
    levels = []

    def move(self, board, level):
        self.levels.append(level)
        return next(iter(board.legal_moves))

    def stop(self): pass


@pytest.fixture
def make(engine, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    def _make(answers=None, fen=None, **opts):
        ops = opp.Opponents(FakeLLM(answers) if answers is not None else LLM(), FakeMaia(), opp.Stockfish(engine.path))
        c = Controller(engine, Store(tmp_path / "t.db"), ops, random.Random(1))
        c.new(**opts)
        if fen:
            c.board = chess.Board(fen)
            c.game["start_fen"] = fen
            c.store.run("UPDATE games SET start_fen=?", fen)
        return c
    return _make


def test_exchange_maths():
    b = chess.Board("4k3/8/3p4/4p3/8/5N2/8/4K3 w - - 0 1")
    assert cl.capture_gain(b, chess.Move.from_uci("f3e5")) == -2  # pawn for a knight
    assert cl.capture_gain(chess.Board("4k3/8/8/4q3/8/5N2/8/4K3 w - - 0 1"), chess.Move.from_uci("f3e5")) == 9


@pytest.mark.parametrize("fen,uci,theme", [
    ("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1", "h2h3", "missed_mate"),
    ("6k1/p4ppp/8/8/8/8/5PPP/1R4K1 b - - 0 1", "a7a6", "allowed_mate"),
    ("rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2", "d1h5", None),
    ("rnbqkb1r/pppp1ppp/5n2/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 3", "d1g4", "hung_piece"),
    ("rnb1kbnr/pppp1ppp/8/4p1q1/4P3/3P4/PPP2PPP/RNBQKBNR w KQkq - 0 3", "a2a3", "missed_capture"),
])
def test_themes(make, fen, uci, theme):
    c = make(fen=fen, color="white" if " w " in fen else "black")
    assert c.play(uci)["theme"] == theme


def test_checkmate_is_never_a_mistake(make):
    c = make(fen="6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
    assert c.play("a1a8")["severity"] == "good"
    assert c.game["result"] == "1-0" and not c.active()


def test_rejects_illegal_and_out_of_turn(make):
    c = make()
    for bad in ("e2e5", "zzzz", "e7e5"):
        with pytest.raises(Rejected):
            c.play(bad)
    c.play("e2e4")
    with pytest.raises(Rejected):
        c.play("d2d4")


def test_model_move_is_used(make):
    c = make([{"move": "e5"}], opponent="llm", level="free")
    c.play("e2e4"); c.reply()
    assert c.say == {"san": "e5", "by": c.llm.model, "error": None}


def test_illegal_model_move_falls_back(make):
    c = make([{"move": "Qxf7"}, {"move": "Ke9"}], opponent="llm", level="free")
    c.play("e2e4"); c.reply()
    assert c.say["by"] == "Stockfish" and c.say["error"] and len(c.board.move_stack) == 2


def test_unsupported():
    b = chess.Board()
    assert unsupported("Nf3 or O-O, and the knight on g1", [b]) == ["O-O"]
    assert unsupported("the queen on e4", [b]) == ["queen on e4"]


def test_no_key_still_plays(make):
    c = make(color="black", opponent="stockfish")
    c.reply()
    assert c.players_turn() and c.say["by"] == "Stockfish gentle"
    with pytest.raises(Rejected, match="API key"):
        c.new(opponent="llm")


def test_beginner_mode_respects_level(make, engine):
    c = make([], opponent="llm", level="sharp", fen="r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5Q2/PPPP1PPP/RNB1K1NR b KQkq - 0 3", color="white")
    c.board.turn = chess.BLACK
    cands = c.candidates(c.board)
    assert all(cands[0]["cp"] - x["cp"] <= opp.GIVEAWAY["sharp"] for x in cands)


def test_take_back_keeps_mistake(make):
    c = make(fen="rnbqkb1r/pppp1ppp/5n2/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 3")
    start = c.board.fen()
    c.play("d1g4"); c.reply(); c.take_back()
    assert c.board.fen() == start and c.players_turn()
    assert c.store.one("SELECT undone FROM mistakes")["undone"] == 1


def test_handicap(make):
    c = make(color="white", handicap="queen")
    assert not c.board.pieces(chess.QUEEN, chess.BLACK) and c.board.pieces(chess.QUEEN, chess.WHITE)
    c = make(color="white", handicap="rook")
    assert c.board.fen().split()[2] == "KQk"


def test_resume_after_restart(make, engine):
    c = make(); c.play("e2e4"); c.reply()
    again = Controller(engine, c.store, c.opponents)
    assert again.board.fen() == c.board.fen() and again.players_turn()


def test_practice_schedule(make):
    c = make(fen="6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
    c.play("h2h3")
    assert c.exercise() is None
    ex = c.exercise(early=True)
    c.attempt(ex["id"], "a1a8")
    assert c.store.one("SELECT step FROM mistakes")["step"] == 0  # early practice does not count
    for step in range(4):
        c.store.run("UPDATE mistakes SET due='2000-01-01'")
        r = c.attempt(ex["id"], "a1a8")
        assert r["ok"]
    assert r["next"] is None and c.store.progress()["fixed"] == 1


def test_wrong_answer_resets(make):
    c = make(fen="6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
    c.play("h2h3")
    c.store.run("UPDATE mistakes SET due='2000-01-01', step=2")
    assert not c.attempt(1, "h2h3")["ok"]
    assert c.store.one("SELECT step FROM mistakes")["step"] == 0


@pytest.mark.parametrize("mode,color,handicap", [("gentle", "white", "none"), ("gentle", "black", "queen"), ("free", "white", "rook")])
def test_full_games(make, mode, color, handicap):
    """A random player finishes whole games; the model answers with junk half the time."""
    rng = random.Random(7)

    def answer(prompt):
        if rng.random() < .5:
            return {"move": "Zz9"}
        opts = prompt.split("Your allowed moves:\n")[1].split("\n\n")[0]
        sans = [l.split(":")[0] for l in opts.splitlines()] if mode != "free" else opts.split(", ")
        return {"move": rng.choice(sans)}
    c = make([answer] * 5000, opponent="llm", level=mode, color=color, handicap=handicap)
    for _ in range(400):
        if not c.active():
            break
        if c.players_turn():
            c.play(rng.choice([m.uci() for m in c.board.legal_moves]))
        else:
            c.reply()
    assert not c.active() and c.game["result"]
    r = c.review(c.game["id"])
    assert r["moves"] > 0 and r["total"] > 0
    replay = chess.Board(c.game["start_fen"])
    for m in c.store.rows("SELECT uci FROM moves WHERE undone=0 ORDER BY ply"):
        replay.push_uci(m["uci"])
    assert replay.fen() == c.board.fen()


def test_api(make, tmp_path):
    ctrl = make()
    t = TestClient(create_app(ctrl, Coach(ctrl, tmp_path, Budget(ctrl.store)), "secret"), base_url="http://localhost")
    ctrl.go()
    assert t.get("/").status_code == 200
    rev = t.get("/api/state").json()["rev"]
    assert t.post("/api/move", json={"uci": "e2e4", "rev": rev - 1}).status_code == 409  # decided on an old position
    assert t.post("/api/move", json={"uci": "e2e4", "rev": rev}).status_code == 200
    wait_for(lambda: ctrl.phase() == "your_move")  # the server plays the reply by itself
    assert len(ctrl.board.move_stack) == 2
    assert t.post("/api/move", json={"uci": "e4e6", "rev": ctrl.version}).status_code == 409
    assert t.post("/api/coach", json={"text": "why?"}).status_code == 409
    assert t.post("/api/resign", data="x").status_code == 415
    assert t.get("/api/state", headers={"host": "evil.example"}).status_code == 400
    assert t.get("/api/progress").json()["focus"] == "hung_piece"
    seen = {"squares": "." * 64, "rev": 1}
    assert t.post("/api/board/seen", json=seen).status_code == 401
    assert t.post("/api/board/seen", json=seen, headers={"authorization": "Bearer wrong"}).status_code == 401
    assert t.post("/api/board/seen", json=seen, headers={"authorization": "Bearer secret"}).status_code == 409
    assert t.get("/api/board/events").status_code == 401


def test_openrouter(monkeypatch):
    assert openrouter_name("claude-opus-5-6") == "anthropic/claude-opus-5.6"
    assert openrouter_name("claude-sonnet-5") == "anthropic/claude-sonnet-5"
    assert openrouter_name("google/some-model") == "google/some-model"
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "direct-key")
    monkeypatch.delenv("OPPONENT_MODEL", raising=False)
    llm = LLM()
    assert str(llm.client.base_url).startswith("https://openrouter.ai/api")
    assert llm.client.auth_headers == {"Authorization": "Bearer or-key"}  # the direct key must not leak to OpenRouter
    assert llm.model == "anthropic/claude-opus-5.6"


def test_openrouter_without_structured_outputs(monkeypatch):
    """If the JSON option is refused, ask in words and stop trying it."""
    import json as js
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_POST(self):
            body = js.loads(self.rfile.read(int(self.headers["content-length"])))
            seen.append((self.path, self.headers["authorization"], "output_config" in body))
            ok = "output_config" not in body
            out = {"id": "m", "type": "message", "role": "assistant", "model": "x", "stop_reason": "end_turn", "stop_sequence": None,
                   "content": [{"type": "text", "text": '```json\n{"answer": "hi"}\n```'}], "usage": {"input_tokens": 1, "output_tokens": 1}}
            data = js.dumps(out if ok else {"type": "error", "error": {"type": "invalid_request_error", "message": "no"}}).encode()
            self.send_response(200 if ok else 400)
            self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(data)))
            self.end_headers(); self.wfile.write(data)
    srv = HTTPServer(("127.0.0.1", 0), H)
    Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_BASE_URL", f"http://127.0.0.1:{srv.server_port}/api")
    llm = LLM()
    shape = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
    assert llm.call("q", shape) == {"answer": "hi"} and llm.call("q", shape) == {"answer": "hi"}
    srv.shutdown()
    assert seen == [("/api/v1/messages", "Bearer k", True), ("/api/v1/messages", "Bearer k", False), ("/api/v1/messages", "Bearer k", False)]


# The coach ------------------------------------------------------------------
def test_marks_are_checked(make, tmp_path):
    c = make()
    box = Toolbox(c, tmp_path)
    box.mark_board([{"shape": "circle", "square": "g1", "colour": "blue", "piece": "white knight"},
                    {"shape": "shade", "square": "e4", "colour": "green"},
                    {"shape": "arrow", "square": "g1", "to": "f3", "colour": "green"}])
    assert len(c.state()["marks"]) == 3
    for bad in ({"shape": "circle", "square": "g1", "colour": "blue", "piece": "white bishop"},
                {"shape": "circle", "square": "g1", "colour": "blue"},
                {"shape": "circle", "square": "e4", "colour": "blue", "piece": "white pawn"},
                {"shape": "arrow", "square": "g1", "colour": "blue"}, {"shape": "shade", "square": "z9", "colour": "red"}):
        with pytest.raises(ToolError):
            box.mark_board([bad])
    assert len(c.state()["marks"]) == 3  # a rejected call changes nothing
    c.play("e2e4")
    assert c.state()["marks"] == []


def test_tools_read(make, tmp_path):
    c = make(fen="rnbqkb1r/pppp1ppp/5n2/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 3")
    c.play("d1g4")
    box = Toolbox(c, tmp_path)
    seen = box.see_board()
    assert "PAUSED" in seen and "Nxg4" in seen
    assert "Line:" in box.analyse("Nxg4")
    with pytest.raises(ToolError):
        box.analyse("Qh8")
    assert "Qg4" in box.find_mistakes("hung_piece") and box.find_mistakes("missed_mate") == "None recorded."
    assert "Suggested focus" in box.player_stats()


def test_notes_respect_player_edits(make, tmp_path):
    box = Toolbox(make(), tmp_path)
    box.update_notes("- plays quickly")
    box.notes_path.write_text("- my own words")
    with pytest.raises(ToolError, match="my own words"):
        box.update_notes("- overwrite")
    assert box.notes_path.read_text() == "- my own words"
    box.update_notes("- merged")
    with pytest.raises(ToolError):
        box.update_notes("x" * 9000)


@pytest.fixture
def talk(make, tmp_path, monkeypatch):
    """The real Agent SDK, talking to a stand-in model."""
    made = []

    def _talk(script, **env):
        api = FakeAPI(script)
        ctrl = make()
        for k, v in {"OPENROUTER_API_KEY": "or-key", "OPENROUTER_BASE_URL": api.url, **env}.items():
            monkeypatch.setenv(k, v)
        co = Coach(ctrl, tmp_path, Budget(ctrl.store))
        made.append(co)
        return api, ctrl, co
    yield _talk
    for co in made:
        co.loop.call_soon_threadsafe(lambda co=co: co.loop.create_task(co.drop()))
    time.sleep(1)


def settle(co):
    end = time.time() + 60
    time.sleep(.3)
    while (co.status == "thinking" or co.asks or co.events) and time.time() < end:
        time.sleep(.05)
    return [m for m in co.state()["messages"] if m["who"] == "coach"]


def test_coach_uses_tools_and_only_ours(talk):
    def script(body, last):
        if "marks are on" in last:
            return [say("Look at your knight on g1.")]
        return [use("mark_board", marks=[{"shape": "circle", "square": "g1", "colour": "blue", "piece": "white knight"}])]
    api, ctrl, co = talk(script)
    co.ask("where should I look?")
    assert settle(co)[-1]["text"] == "Look at your knight on g1." and ctrl.marks[0]["square"] == "g1"
    assert all(t["name"].startswith("mcp__chess__") for t in api.bodies[-1]["tools"])
    assert api.heads[-1]["Authorization"] == "Bearer or-key"
    assert "about 600 Elo" in str(api.bodies[-1]["messages"])  # the notes file was loaded
    assert co.store.one("SELECT sum(usd) s FROM spend")["s"] > 0


HANGS_QUEEN = "rnbqkb1r/pppp1ppp/5n2/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 3"   # Qg4 loses the queen to the knight


def put(ctrl, fen):
    ctrl.board = chess.Board(fen)
    ctrl.game["start_fen"] = fen


def past(ctrl, games, theme="hung_piece"):
    """Earlier games in which the queen was lost this way, played much faster than usual. Then a new game."""
    for _ in range(games):
        g = ctrl.game["id"]
        for ply in range(10):
            ctrl.store.insert("moves", game_id=g, ply=ply, uci="a2a3", san="a3", by_player=1, seconds=20)
        ctrl.store.insert("moves", game_id=g, ply=50, uci="d1g4", san="Qg4", by_player=1, seconds=3)
        ctrl.store.add_mistake(game_id=g, ply=50, fen=HANGS_QUEEN, played="d1g4", best="b1c3", best_line="", fact="x", win_drop=50, theme=theme, severity="blunder", phase="opening")
        ctrl.new()


def test_coach_is_not_even_asked_about_ordinary_play(talk):
    api, ctrl, co = talk(lambda b, last: [say("Nice move!")])
    ctrl.play("e2e4"); ctrl.reply()
    ctrl.play("g1f3"); ctrl.reply()
    ctrl.resign()
    ctrl.new()
    assert settle(co) == [] and api.bodies == []


def test_coach_speaks_on_a_mistake_and_knows_it_is_new(talk):
    api, ctrl, co = talk(lambda b, last: [say("What can take your queen?")])
    put(ctrl, HANGS_QUEEN)
    ctrl.play("d1g4")
    assert [m["text"] for m in settle(co)] == ["What can take your queen?"]
    assert "PAUSED" in str(api.bodies[-1]["messages"]) and "Not a habit" in str(api.bodies[-1]["messages"])


def test_coach_gets_the_habit_behind_a_mistake(talk):
    api, ctrl, co = talk(lambda b, last: [say("Fourth game like this. Check what attacks a square before you land on it.")])
    past(ctrl, 3)
    put(ctrl, HANGS_QUEEN)
    ctrl.play("d1g4")
    assert len(settle(co)) == 1
    told = str(api.bodies[-1]["messages"])
    for fact in ("in 3 of his last 3 games", "This is a habit", "lost a queen: 4 of 4", "moved the piece onto a square where it could be taken: 4 of 4",
                 "played in under half his usual time (20 s)", "in the opening: 4 of 4"):
        assert fact in told, fact


def test_coach_warns_once_before_a_habit_repeats(talk):
    api, ctrl, co = talk(lambda b, last: [say("Look at every piece of yours that can be taken.")])
    loose = "rnbqkb1r/pppp1ppp/5n2/4p3/4P1Q1/8/PPPP1PPP/RNB1KBNR w KQkq - 0 4"
    put(ctrl, loose)
    ctrl.watch("Nf6")
    assert settle(co) == [] and api.bodies == []      # no record of it yet
    past(ctrl, 3)
    put(ctrl, loose)
    ctrl.watch("Nf6"); ctrl.watch("Nf6")
    assert len(settle(co)) == 1 and len(api.bodies) == 1


def test_a_warning_that_comes_too_late_is_dropped(talk):
    def slow(body, last):
        time.sleep(1)
        return [say("Look at your queen.")]
    api, ctrl, co = talk(slow)
    past(ctrl, 3)
    put(ctrl, "rnbqkb1r/pppp1ppp/5n2/4p3/4P1Q1/8/PPPP1PPP/RNB1KBNR w KQkq - 0 4")
    ctrl.watch("Nf6")
    time.sleep(.3)
    ctrl.play("g4e2")
    assert settle(co) == [] and len(api.bodies) == 1


def test_long_unasked_messages_are_cut_down(talk):
    api, ctrl, co = talk(lambda b, last: [say("Check what attacks it.")] if "Not shown yet" in last else [say("word " * 80)])
    put(ctrl, HANGS_QUEEN)
    ctrl.play("d1g4")
    assert [m["text"] for m in settle(co)] == ["Check what attacks it."]


def test_unasked_and_unconfirmed_claims_are_not_shown(talk):
    api, ctrl, co = talk(lambda b, last: [say("Rxa8 wins.")])
    put(ctrl, HANGS_QUEEN)
    ctrl.play("d1g4")
    assert settle(co) == [] and len(api.bodies) == 2


@pytest.mark.parametrize("earlier,shown", [(1, 0), (3, 1)])
def test_after_a_game_it_speaks_only_about_a_habit(talk, earlier, shown):
    api, ctrl, co = talk(lambda b, last: [say("Queen safety is the one to work on.")] if "The game ended" in last else [say("(silent)")])
    past(ctrl, earlier)
    put(ctrl, HANGS_QUEEN)
    ctrl.play("d1g4")
    settle(co)
    ctrl.resign()
    assert len(settle(co)) == shown and "The game ended" in str(api.bodies[-1]["messages"])


def test_false_claims_are_caught(talk):
    answers = iter(["Qxf7 wins, because your rook on d5 is loose.", "Develop a knight."])
    api, ctrl, co = talk(lambda b, last: [say(next(answers))])
    co.ask("what now?")
    m = settle(co)
    assert [x["text"] for x in m] == ["Develop a knight."] and m[0]["doubt"] == ""
    assert "Qxf7" in str(api.bodies[-1]["messages"])


def test_stubborn_false_claim_is_labelled(talk):
    api, ctrl, co = talk(lambda b, last: [say("Qxf7 wins.")])
    co.ask("what now?")
    assert settle(co)[-1]["doubt"] == "Qxf7"


def test_conversation_survives_restart(talk, tmp_path):
    api, ctrl, co = talk(lambda b, last: [say("Hi.")])
    co.ask("my favourite piece is the knight")
    settle(co)
    again = Coach(ctrl, tmp_path, Budget(ctrl.store))
    again.ask("still there?")
    settle(again)
    assert "my favourite piece is the knight" in str(api.bodies[-1]["messages"])
    # and a broken session starts fresh rather than failing
    ctrl.store.put("session", "00000000-0000-0000-0000-000000000000")
    third = Coach(ctrl, tmp_path, Budget(ctrl.store))
    third.ask("hello?")
    assert settle(third)[-1]["text"] == "Hi." and third.error is None


def test_bad_key_is_reported_and_game_goes_on(talk):
    api, ctrl, co = talk(lambda b, last: 401)
    co.ask("hello?")
    settle(co)
    assert co.error and co.status == "idle"
    ctrl.play("e2e4"); ctrl.reply()
    assert ctrl.players_turn()


def test_spending_cap(talk):
    api, ctrl, co = talk(lambda b, last: [say("Hi.")], MONTHLY_LIMIT_USD="1")
    assert co.budget.spent() == 1.5  # OpenRouter's own figure
    co.ask("hello?")
    settle(co)
    assert co.status == "budget" and not api.bodies
    monthly = LLM(co.budget)
    monthly.client = object()
    assert monthly.call("x", {}) is None and "limit" in monthly.error


# Opponents ------------------------------------------------------------------
def test_maia_is_default_at_600(make):
    c = make()
    assert (c.game["opponent"], c.game["level"], c.opponent_name()) == ("maia", "600", "Maia 600")
    c.play("e2e4"); c.reply()
    assert c.say["by"] == "Maia 600" and FakeMaia.levels[-1] == "600"
    c.new(level="1400")
    assert c.opponent_name() == "Maia 1400"
    for bad in ("650", "3000", "gentle"):
        with pytest.raises(Rejected):
            c.new(level=bad)


def test_maia_not_ready_or_broken(make):
    c = make()
    c.opponents.maia.status = "downloading"
    with pytest.raises(Rejected, match="downloading"):
        c.new()
    c.new(opponent="stockfish")
    c.opponents.maia.status = "ready"
    c.new()
    c.opponents.maia.move = lambda *a: 1 / 0
    c.play("e2e4"); c.reply()
    assert c.players_turn() and c.say["by"] == "Stockfish" and c.say["error"]


@pytest.mark.parametrize("level", list(opp.STOCKFISH))
def test_stockfish_levels(make, level):
    c = make(opponent="stockfish", level=level, handicap="queen")
    c.play("e2e4"); c.reply()
    assert c.say["error"] is None and c.players_turn()
    c.opponents.close()


def test_results_by_opponent(make):
    c = make(opponent="stockfish")
    c.resign()
    c.new(); c.resign()
    c.new(); c.resign()
    assert {(r["opponent"], r["level"]): r["lost"] for r in c.store.progress()["rivals"]} == {("stockfish", "gentle"): 1, ("maia", "600"): 2}


def test_old_database_is_upgraded(tmp_path, engine):
    import sqlite3
    db = sqlite3.connect(tmp_path / "old.db")
    db.execute("""CREATE TABLE games(id INTEGER PRIMARY KEY, started TEXT, ended TEXT, color TEXT, mode TEXT,
      level TEXT, handicap TEXT, start_fen TEXT, result TEXT, reason TEXT)""")
    for ended in ("2026-12-27", None):
        db.execute("INSERT INTO games(started,ended,color,mode,level,handicap,start_fen,result) VALUES('2026-12-27',?,'white','beginner','gentle','none',?,?)",
                   (ended, chess.STARTING_FEN, "0-1" if ended else None))
    db.commit(); db.close()
    c = Controller(engine, Store(tmp_path / "old.db"), opp.Opponents(LLM(), FakeMaia(), opp.Stockfish(engine.path)))
    assert c.active() and c.game["opponent"] in ("stockfish", "llm")
    assert c.store.progress()["rivals"][0]["opponent"] is None


@pytest.mark.skipif(not os.environ.get("MAIA_CHECKPOINT"), reason="needs Maia installed and MAIA_CHECKPOINT set to its weights file")
def test_real_maia(tmp_path):
    import shutil
    (tmp_path / "maia").mkdir()
    shutil.copy(os.environ["MAIA_CHECKPOINT"], tmp_path / "maia" / opp.FILE)
    lines = []
    for _ in range(3):
        m = opp.Maia(tmp_path)
        assert m.status == "ready"
        b = chess.Board("rnb1kbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
        for level in ("600", "2600") * 5:
            b.push(m.move(b, level))
        lines.append(" ".join(x.uci() for x in b.move_stack))
        m.stop()
    assert len(set(lines)) > 1  # a restart does not replay the same game
