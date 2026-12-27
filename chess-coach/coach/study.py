"""After a game: Stockfish goes over every move, then the strong model picks the moments worth showing and explains them."""
import chess

from . import chesslogic as cl
from . import opponents as opp
from .engine import MATE
from .explain import shown_by
from .llm import unsupported

KINDS = ("mistake", "missed", "opponent")


def value(cp, mine):
    cp = cp if mine else -cp
    return (f"mate in {MATE - cp} for him" if cp > 0 else f"mate in {MATE + cp} against him") if abs(cp) > MATE - 100 else f"{cp / 100:+.1f}"


def scan(ctrl, game, box):
    """Every move of the game beside Stockfish's best line, from the player's side."""
    g = ctrl.store.one("SELECT * FROM games WHERE id=?", game)
    out = []
    for m in ctrl.store.rows("SELECT * FROM moves WHERE game_id=? AND undone=0 ORDER BY ply", game):
        b, mine = chess.Board(m["fen_before"]), bool(m["by_player"])
        top, move = ctrl.engine.lines(b)[0], chess.Move.from_uci(m["uci"])
        box.remember(b, top["pv"])
        box.remember(b, [move])
        mate = ctrl.engine.mate(b, 2) if mine else None
        if mate:
            box.remember(b, mate)
        out.append(f"ply {m['ply']}: {b.fullmove_number}{'.' if b.turn else '...'} {m['san']}, {'he' if mine else 'opponent'}"
                   + (f", {m['seconds']:.0f} s, cost {m['win_drop']:.0f}" if mine and m["seconds"] is not None else "")
                   + f". Before it: {value(top['cp'], mine)}. " + ("This was the best move." if move == top["move"] else f"Best: {b.variation_san(top['pv'])}")
                   + (f" He had mate in {(len(mate) + 1) // 2}: {b.variation_san(mate)}" if mate else ""))
    taken = ctrl.store.rows("SELECT ply, san, win_drop FROM moves WHERE game_id=? AND undone=1 AND by_player=1 ORDER BY ply", game)
    if taken:
        out.append("Moves he took back: " + ", ".join(f"ply {t['ply']} {t['san']} (cost {t['win_drop']:.0f})" for t in taken))
    return f"Game {game}. He had {g['color']} against {opp.name(g['opponent'], g['level'], ctrl.llm.model)}. Result {g['result']}, {g['reason']}.\n" + "\n".join(out)


def save(ctrl, game, ply, kind, title, text, line, goal="", mate_in=0):
    """Check one moment against the record and Stockfish, then keep it. Raises ValueError with what is wrong."""
    if kind not in KINDS:
        raise ValueError("kind is mistake, missed or opponent.")
    m = ctrl.store.one("SELECT * FROM moves WHERE game_id=? AND ply=? ORDER BY undone, id DESC LIMIT 1", game, ply)
    if not m:
        raise ValueError(f"There is no half-move {ply} in game {game}.")
    if bool(m["by_player"]) != (kind != "opponent"):
        raise ValueError(f"Half-move {ply} was played by {'the player' if m['by_player'] else 'the opponent'}, so kind {kind} does not fit.")
    if not title.strip() or not text.strip():
        raise ValueError("A moment needs a title and a text.")
    board, played = chess.Board(m["fen_before"]), chess.Move.from_uci(m["uci"])
    moves = cl.parse_line(board, line)
    top = ctrl.engine.lines(board)[0]
    if kind != "opponent":
        j, forced = ctrl.engine.judge(board, moves[0]), mate_in and ctrl.engine.mate(board, mate_in)
        if j["loss"] > 100 and not (forced and forced[0] == moves[0]):
            raise ValueError(f"{board.san(moves[0])} is not close to the best move. Stockfish prefers {board.variation_san(top['pv'])}")
    if mate_in:
        if kind == "opponent" or not ctrl.engine.mate(board, mate_in):
            raise ValueError(f"There is no mate in {mate_in} for the player here.")
    boards = shown_by(board, moves) + shown_by(board, [played])
    after = chess.Board(m["fen_before"])
    after.push(played)
    if not after.is_game_over():
        boards += shown_by(after, ctrl.engine.lines(after)[0]["pv"])
    wrong = unsupported(f"{title} {text} {goal}", boards, [m["san"]])
    if wrong:
        raise ValueError(f"The text mentions {', '.join(wrong)}, which the position and the line do not show. Extend the line or change the text.")
    keep = {"kind": kind, "title": title.strip(), "why": text.strip(), "teach": moves[0].uci(), "teach_line": board.variation_san(moves), "goal": goal.strip(), "mate_in": int(mate_in)}
    old = ctrl.store.one("SELECT id FROM mistakes WHERE game_id=? AND ply=? AND played=? ORDER BY id DESC LIMIT 1", game, ply, m["uci"])
    if old:
        ctrl.store.run(f"UPDATE mistakes SET {', '.join(k + '=?' for k in keep)} WHERE id=?", *keep.values(), old["id"])
    else:
        ctrl.store.add_mistake(game_id=game, ply=ply, fen=m["fen_before"], played=m["uci"], best=top["move"].uci(), best_line=board.variation_san(top["pv"]), fact="",
                               win_drop=m["win_drop"] or 0, theme="opponent" if kind == "opponent" else "missed_tactic", severity="inaccuracy",
                               phase=cl.phase(board), retired=int(kind == "opponent"), **keep)
    return board.san(moves[0])
