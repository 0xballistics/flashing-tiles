"""The physical board: move recognition, the board check, the arm's planner, and whole games through the simulated robot."""
import random
import socket
import threading
import time

import chess
import pytest
import uvicorn

from coach.agent import Coach
from coach.app import create_app
from coach.budget import Budget
from coach.game import Rejected
from coach.physical import Refused, colours, letters
from robot.driver import Driver
from robot.planner import START, CannotDo, off_board, plan, settle
from robot.sim import SimBoard
from test_coach import FakeMaia, engine, make, wait_for  # noqa: F401


# Planner ----------------------------------------------------------------------
def carry_out(have, steps):
    b, tray = list(have), off_board(have)
    for piece, src, dst in steps:
        if src is None:
            assert tray[piece] > 0
            tray[piece] -= 1
        else:
            assert b[src] == piece
            b[src] = "."
        if dst is None:
            tray[piece] += 1
        else:
            assert b[dst] == "."  # never put a piece on top of another
            b[dst] = piece
    return "".join(b)


def test_plans_for_every_kind_of_move():
    rng, most = random.Random(5), 0
    for _ in range(40):
        b = chess.Board()
        while not b.is_game_over() and len(b.move_stack) < 200:
            m, have = rng.choice(list(b.legal_moves)), letters(b)
            b.push(m)
            try:
                steps = plan(have, letters(b))
            except CannotDo:
                break  # more promotions than spare queens
            assert carry_out(have, steps) == letters(b)
            most = max(most, len(steps))
            back = plan(letters(b), have)  # and taking it back
            assert carry_out(letters(b), back) == have
    assert most <= 3  # capture and promotion at once


def test_plans_between_unrelated_positions():
    rng = random.Random(2)
    def somewhere():
        b = chess.Board()
        for _ in range(rng.randrange(60)):
            if b.is_game_over():
                break
            b.push(rng.choice([m for m in b.legal_moves if not m.promotion]))
        return letters(b)
    for _ in range(100):
        a, z = somewhere(), somewhere()
        assert carry_out(a, plan(a, z)) == z
    with pytest.raises(CannotDo):
        plan(START, START.replace("P", "N", 1))


def test_settle_follows_a_stray_piece():
    b = chess.Board()
    seen = list(colours(b)); seen[12], seen[28] = ".", "w"
    assert settle(START, seen, [1] * 64)[28] == "P"
    seen[13] = "."
    with pytest.raises(CannotDo):
        settle(START, seen, [1] * 64)


# The board link, without a network ------------------------------------------------
@pytest.fixture
def wood(make):
    """A game on a physical board with no arm: the player moves both sides' pieces."""
    def _wood(can=(), **kw):
        c = make(**kw)
        c.link.attach("Test", list(can))
        look(c, c.board)
        assert c.phase() in ("your_move", "opponent")
        return c
    return _wood


def look(c, board, sure=None, **kw):
    c.link.look(colours(board) if isinstance(board, chess.Board) else board, sure, c.version, kw.pop("pressed", False), kw.pop("done", False), kw.pop("failed", ""))


def after(board, *ucis):
    b = board.copy()
    for u in ucis:
        b.push_uci(u)
    return b


def test_screen_is_locked_while_board_in_use(wood):
    c = wood()
    assert c.state()["dests"] == {}
    with pytest.raises(Rejected, match="physical board"):
        c.play_on_screen("e2e4", c.version)
    with pytest.raises(Refused):
        c.link.release()
    c.link.detach()  # the board drops out: still locked, the game waits
    assert c.phase() == "check"
    with pytest.raises(Rejected):
        c.play_on_screen("e2e4", c.version)
    c.link.release()
    c.play_on_screen("e2e4", c.version)


def test_move_is_read_from_colours(wood):
    c = wood()
    look(c, after(c.board, "e2e4"))
    assert not c.board.move_stack  # nothing happens until the button
    look(c, after(c.board, "e2e4"), pressed=True)
    assert c.board.peek().uci() == "e2e4" and c.phase() == "opponent"
    c.reply()
    assert c.phase() == "place"
    look(c, after(chess.Board(), "e2e4"), pressed=True)
    assert c.link.problem and c.phase() == "place"
    look(c, c.board, pressed=True)
    assert c.phase() == "your_move" and not c.link.problem


def test_every_legal_move_can_be_read(wood):
    """Castling, en passant and captures included, in positions from random games."""
    c, rng = wood(), random.Random(3)
    b = chess.Board()
    for _ in range(400):
        if b.is_game_over():
            b = chess.Board()
        for m in b.legal_moves:
            c.link.seen, c.link.sure = colours(after(b, m.uci())), [1.0] * 64
            found = c.link.options(b)
            assert len(found) == 1 and m in found[0] and (len(found[0]) == 1 or m.promotion)
        b.push(rng.choice(list(b.legal_moves)))


def test_illegal_missing_and_unclear_moves(wood):
    c = wood()
    look(c, c.board, pressed=True)
    assert "No move seen" in c.link.problem["text"]
    wrong = list(colours(c.board)); wrong[12], wrong[36] = ".", "w"  # e2 to e5
    look(c, "".join(wrong), pressed=True)
    assert "not a legal move" in c.link.problem["text"] and set(c.link.problem["squares"]) == {"e2", "e5"}
    assert not c.board.move_stack
    sure = [1.0] * 64; sure[28] = 0.4  # unsure about e4, but only one move explains the rest
    blurred = list(colours(after(c.board, "e2e4"))); blurred[28] = "."
    look(c, "".join(blurred), sure, pressed=True)
    assert c.board.peek().uci() == "e2e4"


def test_doubt_is_asked_not_guessed(wood):
    c = wood()
    sure = [1.0] * 64
    for sq in ("e3", "e4"):
        sure[chess.parse_square(sq)] = 0.4
    look(c, after(c.board, "e2e4"), sure, pressed=True)
    assert not c.board.move_stack and set(c.link.problem["squares"]) == {"e3", "e4"}


def test_old_reports_are_refused(wood):
    c = wood()
    with pytest.raises(Refused, match="older"):
        c.link.look(colours(after(c.board, "e2e4")), None, c.version - 1, True, False, "")


BAD = "rnbqkb1r/pppp1ppp/5n2/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 3"  # Qg4 loses the queen


@pytest.mark.parametrize("then,phase,moves", [("leave", "opponent", ["d1g4"]), ("undo", "your_move", []), ("other", "opponent", ["g1f3"])])
def test_mistakes_are_settled_on_the_board(wood, then, phase, moves):
    c = wood(fen=BAD)
    before = c.board.copy()
    look(c, after(before, "d1g4"), pressed=True)
    assert c.phase() == "decide"
    look(c, {"leave": after(before, "d1g4"), "undo": before, "other": after(before, "g1f3")}[then], pressed=True)
    assert c.phase() == phase and [m.uci() for m in c.board.move_stack] == moves


def test_promotion_is_asked(wood):
    c = wood(fen="8/P6k/8/8/8/8/8/K7 w - - 0 1")
    look(c, after(c.board, "a7a8q"), pressed=True)
    assert c.state()["board"]["promotion"] and not c.board.move_stack
    c.link.promote("n")
    assert c.board.piece_at(chess.A8).piece_type == chess.KNIGHT


def test_arm_gets_three_tries_then_asks(wood):
    c = wood(can=["moves_pieces"])
    look(c, after(c.board, "e2e4"), pressed=True)
    c.reply()
    stuck = after(chess.Board(), "e2e4")
    for left in (True, True, False):
        assert c.phase() == "arm"
        look(c, stuck, done=True)
    assert c.phase() == "fix" and c.link.problem["squares"]
    c.link.retry()
    assert c.phase() == "arm"
    look(c, stuck, failed="gripper jammed")
    assert "gripper jammed" in c.link.problem["text"]
    look(c, c.board, pressed=True)
    assert c.phase() == "your_move"


def test_board_that_does_not_match_when_it_connects(make):
    c = make()
    c.play("e2e4"); c.reply()
    c.link.attach("Test", ["moves_pieces"])
    look(c, chess.Board())
    assert c.phase() == "fix"  # the arm does not move by itself
    look(c, c.board, pressed=True)
    assert c.phase() == "your_move"


# The whole system over HTTP ------------------------------------------------------
@pytest.fixture
def system(make, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    running = []

    def _system(seed=1, **kw):
        c = make(**kw)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        srv = uvicorn.Server(uvicorn.Config(create_app(c, Coach(c, tmp_path, Budget(c.store)), "tok"), port=port, log_level="error", timeout_graceful_shutdown=1))
        threading.Thread(target=srv.run, daemon=True).start()
        wait_for(lambda: srv.started)
        sim = SimBoard(seed)
        d = Driver(sim, f"http://127.0.0.1:{port}", "tok", say=sim.log)
        d.start()
        wait_for(lambda: c.link.connected and c.link.sync == "ok")
        c.go()
        running.extend([d.close, lambda: setattr(srv, "should_exit", True)])
        return c, sim, d
    yield _system
    for stop in running:
        stop()
    time.sleep(.5)


def by_hand(sim, uci, board):
    """What a person does with their hands to make a move."""
    m = chess.Move.from_uci(uci)
    if board.is_en_passant(m):
        sim.hand(m.to_square + (-8 if board.turn else 8), None)
    if board.is_castling(m):
        rank = m.from_square // 8 * 8
        short = m.to_square % 8 == 6
        sim.hand(rank + (7 if short else 0), rank + (5 if short else 3))
    sim.hand(m.from_square, m.to_square)


def settled(c):
    return c.phase() in ("your_move", "decide", "fix", "over") or bool(c.link.promotion)


def play_through(c, sim, d, rng, moves, clumsy=0.0):
    seen = {"illegal": 0, "decide": 0, "fix": 0}
    for _ in range(moves * 8):
        wait_for(lambda: settled(c), 40)
        p = c.phase()
        if c.link.promotion:
            c.link.promote("q")
            sim.arrange(letters(c.board))
        elif p == "over" or len(c.board.move_stack) >= moves * 2:
            break
        elif p == "fix":
            seen["fix"] += 1
            sim.arrange(letters(c.board))
            d.press()
        elif p == "decide":
            seen["decide"] += 1
            if rng.random() < .4:  # put it back by hand and press
                sim.arrange(letters(c.last_boards[0]))
            d.press()
        else:
            before = letters(c.board)
            if rng.random() < clumsy:  # an illegal shove first
                own = [i for i in range(64) if before[i] != "." and before[i].isupper() == c.me]
                sim.hand(rng.choice(own), rng.choice([i for i in range(64) if before[i] == "."]))
                n = len(c.board.move_stack)
                d.press()
                if len(c.board.move_stack) == n:
                    seen["illegal"] += 1
                    sim.arrange(before)
                continue
            by_hand(sim, rng.choice(list(c.board.legal_moves)).uci(), c.board)
            d.press()
            if c.phase() == "your_move" and c.link.problem and not c.link.promotion:
                wait_for(lambda: not d.press() or c.phase() != "your_move" or not c.link.problem or c.link.promotion or sim.arrange(before), 5)
    return seen


def test_game_with_a_perfect_robot(system):
    c, sim, d = system()
    wait_for(lambda: c.link.connected and c.phase() == "your_move")
    play_through(c, sim, d, random.Random(4), 25)
    wait_for(lambda: c.phase() in ("your_move", "decide", "over"), 40)
    assert "".join(sim.pieces) == letters(c.board) and len(c.board.move_stack) > 20


def test_game_as_black(system):
    c, sim, d = system(color="black")
    wait_for(lambda: c.phase() == "your_move" and len(c.board.move_stack) == 1)
    assert "".join(sim.pieces) == letters(c.board)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_game_with_everything_going_wrong(system, seed):
    c, sim, d = system(seed)
    wait_for(lambda: c.phase() == "your_move")
    sim.faults.update(grip=.15, slip=.15, blur=.2, misread=.03)
    seen = play_through(c, sim, d, random.Random(seed), 25, clumsy=.2)
    sim.faults.update(grip=0, slip=0, blur=0, misread=0)
    assert seen["illegal"] > 0 and len(c.board.move_stack) > 10
    wait_for(lambda: settled(c), 40)
    if c.phase() == "fix":
        sim.arrange(letters(c.board)); d.press()
    replay = chess.Board(c.game["start_fen"])
    for m in c.board.move_stack:
        assert m in replay.legal_moves
        replay.push(m)


def test_take_back_and_new_game_move_real_pieces(system):
    c, sim, d = system()
    wait_for(lambda: c.phase() == "your_move")
    by_hand(sim, "e2e4", c.board); d.press()
    wait_for(lambda: c.phase() == "your_move" and len(c.board.move_stack) == 2)
    c.take_back()
    wait_for(lambda: c.phase() == "your_move")
    assert "".join(sim.pieces) == START
    c.new(handicap="queen")
    wait_for(lambda: c.phase() == "your_move")
    assert "q" not in sim.pieces


def test_unplugging_mid_game(system):
    c, sim, d = system()
    wait_for(lambda: c.phase() == "your_move")
    d.close()
    wait_for(lambda: not c.link.connected, 15)
    with pytest.raises(Rejected):
        c.play_on_screen("e2e4", c.version)
    again = Driver(sim, d.server, "tok", say=sim.log)
    again.start()
    wait_for(lambda: c.phase() == "your_move" and c.link.connected)
    by_hand(sim, "e2e4", c.board); again.press()
    wait_for(lambda: len(c.board.move_stack) == 2)
    again.close()
