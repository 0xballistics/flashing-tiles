"""The practice board and the study of a finished game."""
import time

import chess
import pytest

from coach import study
from coach.physical import Refused
from coach.tools import Toolbox, ToolError
from fake_api import say, use
from test_coach import REVIEWED, engine, make, models, settle, talk, wait_for  # noqa: F401  (fixtures)

MATE_IN_2 = "kbK5/pp6/1P6/8/8/8/8/R7 w - - 0 1"             # Ra6 bxa6 b7 mate


def idle(c, moves):
    wait_for(lambda: c.practice.now and len(c.practice.now["board"].move_stack) >= moves and not c.practice.now["watching"])


def finished(c, fen=REVIEWED, played="a3a4"):
    """A finished game with one recorded move in this position."""
    b, g = chess.Board(fen), c.game["id"]
    c.store.insert("moves", game_id=g, ply=0, fen_before=fen, uci=played, san=b.san(chess.Move.from_uci(played)), by_player=1, win_drop=20, seconds=4)
    b.push_uci(played)
    c.store.insert("moves", game_id=g, ply=1, fen_before=b.fen(), uci="d7a4", san="Qxa4", by_player=0)
    c.resign()
    return g


def test_mate_in_two_is_played_out(make):
    c = make()
    c.resign()
    c.practice.open("Mate in two. Your move.", chess.Board(MATE_IN_2), "Made-up position", mate_in=2)
    sid = c.practice.now["id"]
    c.practice.play("a1a6", sid)
    assert c.practice.state()["note"] == "Still on track. Mate in 1."
    idle(c, 2)
    b = c.practice.now["board"]
    mate = next(m for m in b.legal_moves if b.gives_check(m) and b.san(m).endswith("#"))
    c.practice.play(mate.uci(), sid)
    s = c.practice.state()
    assert s["done"] and s["note"] == "Checkmate." and s["dests"] == {}
    row = c.store.one("SELECT * FROM tries")
    assert row["result"] == "done" and "Ra6" in row["moves"] and c.store.one("SELECT count(*) n FROM moves")["n"] == 0


def test_a_slip_is_named_and_can_be_retried(make):
    c = make()
    c.resign()
    c.practice.open("Mate in two.", chess.Board(MATE_IN_2), "Made-up position", mate_in=2)
    c.practice.play("a1a2", c.practice.now["id"])
    assert "lets the mate in 2 go" in c.practice.state()["note"]
    idle(c, 2)
    c.practice.back()
    assert c.practice.now["board"].fen() == MATE_IN_2 and c.practice.state()["note"] == ""


def test_wrong_requests(make):
    c = make()
    c.resign()
    p = c.practice
    with pytest.raises(Refused, match="no mate in 1"):
        p.open("x", chess.Board(MATE_IN_2), "x", mate_in=1)
    with pytest.raises(Refused, match="not possible"):
        p.open("x", chess.Board("8/8/8/8/8/8/8/8 w - - 0 1"), "x")
    p.open("x", chess.Board(MATE_IN_2), "x")
    with pytest.raises(Refused, match="not legal"):
        p.play("a1h8", p.now["id"])
    with pytest.raises(Refused, match="closed"):
        p.play("a1a6", 99)
    p.close()
    with pytest.raises(Refused):
        p.back()


def test_a_new_game_closes_it_and_the_real_game_is_untouched(make):
    c = make()
    c.play("e2e4"); c.reply()
    before = c.board.fen()
    c.practice.open("x", chess.Board(MATE_IN_2), "x")
    c.practice.play("a1a6", c.practice.now["id"])
    idle(c, 2)
    assert c.board.fen() == before
    c.new()
    assert c.state()["practice"] is None


def test_tools_rebuild_the_recorded_position(make, tmp_path):
    c = make()
    g, box = finished(c), Toolbox(c, tmp_path)
    assert REVIEWED in box.show_position("Find the knight move.", game=g, ply=0)
    assert c.practice.state()["you"] == "white" and "move 21" in c.practice.state()["source"]
    box.mark_board([{"shape": "circle", "square": "d7", "colour": "green", "piece": "black queen"}])   # checked against the practice board
    box.play_moves("21. Nxe5 dxe5 22. Rxe5+")
    assert len(c.practice.now["board"].move_stack) == 3
    with pytest.raises(ToolError, match="not legal"):
        box.play_moves("Qh8")
    assert REVIEWED in box.step_back(True)
    with pytest.raises(ToolError, match="no half-move"):
        box.show_position("x", game=g, ply=70)
    with pytest.raises(ToolError, match="valid FEN"):
        box.show_position("x", fen="nonsense")
    c.practice.close()
    c.new()
    with pytest.raises(ToolError, match="middle of a game"):
        box.show_position("x", fen=MATE_IN_2)
    box.in_review = True
    assert "Made-up position" in box.show_position("x", fen=MATE_IN_2)


GOOD = dict(ply=0, kind="missed", title="A knight fork in disguise", text="Nxe5 takes a pawn and attacks the queen on d7.", line="Nxe5 dxe5 Rxe5+ Kd8 Bxf8", goal="Win the bishop")


def test_saved_moments_are_checked(make, tmp_path):
    c = make()
    g, box = finished(c), Toolbox(c, tmp_path)
    box.studying = g
    for change, why in [({"line": "Qxa4"}, "not close"), ({"line": "Nxe5 Qh1"}, "not legal"), ({"text": "Rh7 wins the queen."}, "mentions Rh7"),
                        ({"mate_in": 1}, "no mate"), ({"kind": "opponent"}, "played by the player"), ({"ply": 9}, "no half-move"), ({"title": " "}, "title")]:
        with pytest.raises(ToolError, match=why):
            box.save_moment(**{**GOOD, **change})
    assert c.store.one("SELECT count(*) n FROM mistakes")["n"] == 0
    box.save_moment(**GOOD)
    box.save_moment(**{**GOOD, "title": "Better title"})           # saving again corrects it
    box.save_moment(ply=1, kind="opponent", title="Your queen was loose", text="Qxa4 takes your queen for free.", line="Qxa4")
    ms = c.review(g)["mistakes"]
    assert [(m["kind"], m["label"], m["better_san"]) for m in ms] == [("missed", "Better title", "Nxe5"), ("opponent", "Your queen was loose", "Qxa4")]
    c.practice.open_mistake(ms[0]["id"])
    assert c.practice.state()["goal"] == "Win the bishop"
    c.practice.open_mistake(ms[1]["id"])                            # the opponent's idea is shown, not played
    idle(c, 1)
    # the missed one comes back as practice and wants the good move; the opponent's never does
    e = c.exercise(early=True)
    assert e["id"] == ms[0]["id"] and c.exercise(early=True, skip=e["id"]) is None
    assert not c.attempt(e["id"], "a1d1")["ok"] and c.attempt(e["id"], "f3e5")["ok"]
    assert c.store.progress()["fixed"] == 0


def test_study_decides_what_the_review_shows(make, tmp_path):
    c = make()
    g, box = finished(c), Toolbox(c, tmp_path)
    box.studying = g
    for k in range(7):
        c.store.add_mistake(game_id=g, ply=20 + k, fen=REVIEWED, played="a3a4", best="f3e5", best_line="", fact="x", win_drop=30 - k, theme="other", severity="mistake", phase="middlegame")
    box.save_moment(**GOOD)
    chosen = lambda: [m["ply"] for m in c.review(g)["mistakes"] if m["chosen"]]
    assert chosen() == [0, 20, 21, 22, 23, 24]                      # not finished yet: what is saved so far, and the five costliest
    c.store.run("UPDATE games SET studied='now' WHERE id=?", g)
    assert chosen() == [0] and len(c.review(g)["mistakes"]) == 8     # the others are still there to be shown
    assert c.exercise(early=True)["id"] != c.review(g)["mistakes"][0]["id"] and c.store.progress()["waiting"] == 8


def test_scan_covers_both_sides(make, tmp_path):
    c = make()
    text = study.scan(c, finished(c), Toolbox(c, tmp_path))
    assert "He had mate" not in text
    assert "ply 0: 21. Qxa4, he, 4 s, cost 20" in text and "Best: 21. Nxe5" in text and "ply 1: 21... Qxa4, opponent" in text and "+1" in text


def test_a_missed_mate_in_two_is_found_even_where_a_quick_search_misses_it(make, tmp_path):
    c = make()
    g, box = finished_mate(c), Toolbox(c, tmp_path)
    box.studying = g
    assert "He had mate in 2: 1. Ra6" in study.scan(c, g, box)
    box.save_moment(ply=0, kind="missed", title="Mate in two", text="Ra6 gives up the rook. After bxa6 the pawn mates with b7#.", line="Ra6 bxa6 b7#", goal="Mate in two", mate_in=2)
    m = c.review(g)["mistakes"][0]
    assert not c.attempt(m["id"], "a1a3")["ok"] and c.attempt(m["id"], "a1a6")["ok"]


def finished_mate(c):
    g = c.game["id"]
    c.store.insert("moves", game_id=g, ply=0, fen_before=MATE_IN_2, uci="a1a3", san="Ra3", by_player=1, win_drop=0, seconds=4)
    c.resign()
    return g


def test_a_finished_game_is_studied_by_the_strong_model_beside_the_chat(talk):
    def script(body, last):
        if "Saved, with" in last:
            return [use("update_notes", notes="- Leaves the queen loose.")]
        if "Before it:" in last and "ply 0:" in last:
            time.sleep(1)
            return [use("save_moment", **GOOD)]
        return [say("Hello.")] if "are you there" in last else [say("(silent)")]
    api, ctrl, co = talk(script)
    g = finished(ctrl)
    wait_for(lambda: g in co.state()["studying"])
    co.ask("are you there?")
    assert settle(co)[-1]["text"] == "Hello."                      # the chat answers meanwhile
    wait_for(lambda: not co.state()["studying"], 60)
    r = ctrl.review(g)
    assert r["game"]["studied"] and r["mistakes"][0]["why"] == GOOD["text"] and "queen loose" in co.box.notes_path.read_text()
    first = next(b for b in api.bodies if "Before it:" in str(b["messages"]))
    assert first["model"] == "anthropic/claude-opus-5.6" and {t["name"].split("__")[-1] for t in first["tools"]} == {"analyse", "query_history", "update_notes", "save_moment"}


def test_coach_opens_the_board_and_sees_the_moves(talk):
    def script(body, last):
        if "show me" in last:
            return [use("show_position", goal="Mate in two. Your move.", fen=MATE_IN_2, mate_in=2)]
        if "On the practice board" in last:
            return [say("Good, now look at b7.")]
        return [say("Your move.")] if "Goal: Mate in two" in last else [say("(silent)")]
    api, ctrl, co = talk(script)
    ctrl.resign()
    settle(co)
    co.ask("show me", None, ctrl.game["id"])
    settle(co)
    ctrl.practice.play("a1a6", ctrl.practice.now["id"])
    idle(ctrl, 2)
    time.sleep(.3)
    assert settle(co)[-1]["text"] == "Good, now look at b7." and models(api)[-1] == "anthropic/claude-opus-5.6"
    assert "He played Ra6" in str(api.bodies[-1]["messages"]) and "Stockfish answered" in str(api.bodies[-1]["messages"])
