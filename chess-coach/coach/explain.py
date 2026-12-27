"""Picks the move a mistake is best learned from. Stockfish decides which moves are good; the language model chooses among them and says why."""
from pathlib import Path

import chess

from . import chesslogic as cl
from .llm import describe, schema, unsupported

CLOSE = 5   # points of winning chance: moves this close to the best one count as good
SYSTEM = (Path(__file__).with_name("explain.md")).read_text()


def good_moves(engine, board):
    """Every move Stockfish considers good here, strongest first, with its line."""
    lines = engine.lines(board, 10)
    top = lines[0]
    return [l for l in lines if l is top or cl.win_pct(top["cp"]) - cl.win_pct(l["cp"]) <= CLOSE
            and cl.classify(board, l["move"], top["move"], top["cp"] - l["cp"], 0) is None]


def shown_by(board, moves):
    """Every position along a line, and what each side threatens there if the other does nothing."""
    out, b = [board.copy(stack=False)], board.copy(stack=False)
    for m in moves:
        b.push(m)
        out.append(b.copy(stack=False))
    for x in out[:]:
        if not x.is_check() and not x.is_game_over():
            x = x.copy(stack=False)
            x.push(chess.Move.null())
            out.append(x)
    return out


def facts(board, line):
    """One good move in checked words: its line, the material it wins and what it threatens. Also the positions this shows."""
    b, shown, won, lost = board.copy(stack=False), [board], 0, 0
    for i, m in enumerate(line["pv"]):
        gain = cl.captured_value(b, m) + (cl.VALUE[m.promotion] - 1 if m.promotion else 0)
        won, lost = won + gain * (i % 2 == 0), lost + gain * (i % 2)
        b.push(m)
        shown.append(b.copy(stack=False))
    text = f"{board.san(line['move'])}: line {board.variation_san(line['pv'])}."
    if not shown[-2].is_capture(line["pv"][-1]):  # a line that stops in the middle of an exchange has no meaningful count
        text += f" In this line he wins {won} points of material and gives up {lost}."
    after = shown[1].copy(stack=False)
    if not after.is_check() and not after.is_game_over():
        after.push(chess.Move.null())
        shown.append(after)
        gain, m = cl.best_capture(after)
        mates = cl.mates_in_one(after)
        if mates:
            text += f" It threatens {after.san(mates[0])}, checkmate."
        elif gain >= 1:
            text += f" It threatens {after.san(m)}, taking the {cl.where(after, m.to_square)} and winning about {gain}." if after.piece_at(m.to_square) else ""
    return text, shown


def explain(engine, llm, mistake, notes=""):
    """Returns {teach, teach_line, why}, or None when the model is unavailable or cannot be confirmed."""
    board, played = chess.Board(mistake["fen"]), chess.Move.from_uci(mistake["played"])
    options, boards, known = {}, [], [board.san(played)]
    rows = []
    for l in good_moves(engine, board):
        text, shown = facts(board, l)
        options[board.san(l["move"])] = l
        boards += shown
        rows.append("- " + text)
    after = board.copy(stack=False)
    after.push(played)
    boards.append(after)
    prompt = (f"{describe(board)}\n\nHe played {board.san(played)}. {mistake['fact']}\n\nGood moves, strongest first:\n" + "\n".join(rows)
              + (f"\n\nThe coach's notes about him:\n{notes}" if notes else ""))
    shape = schema(move="The move, copied exactly from the list.", why="The explanation, for him to read.")
    ask = prompt
    for _ in range(2):
        data = llm.call(ask, shape, SYSTEM, mistake["game_id"])
        if not data:
            return None
        move = next((s for s in options if s.rstrip("+#") == data["move"].strip().rstrip("+#!?")), None)
        wrong = unsupported(data["why"], boards, known)
        if move and data["why"].strip() and not wrong:
            l = options[move]
            return {"teach": l["move"].uci(), "teach_line": board.variation_san(l["pv"]), "why": data["why"].strip()}
        ask = prompt + "\n\nYour last answer could not be used: " + (f"{data['move']!r} is not in the list." if not move else
              f"it mentions {', '.join(wrong)}, which none of these lines show." if wrong else "it had no explanation.")
    return None
