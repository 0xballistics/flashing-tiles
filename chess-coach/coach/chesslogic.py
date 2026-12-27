"""Exact chess facts computed in code: material, mistake themes, hints."""
import math
import re

import chess

VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
THEMES = {
    "missed_mate": "Missed checkmate in one",
    "allowed_mate": "Allowed checkmate in one",
    "hung_piece": "Left a piece to be taken",
    "missed_capture": "Missed winning material",
    "missed_tactic": "Missed a better move",
    "other": "Other mistake",
}
NAMED = [t for t in THEMES if t != "other"]


def win_pct(cp):
    """Centipawns to winning chances (0-100), using the Lichess curve."""
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * max(-1500, min(1500, cp)))) - 1)


def captured_value(board, move):
    if board.is_en_passant(move):
        return 1
    piece = board.piece_at(move.to_square)
    return VALUE[piece.piece_type] if piece and board.is_capture(move) else 0


def capture_gain(board, move):
    """Net material a capture wins after best recaptures on that square."""
    gain = captured_value(board, move)
    if move.promotion:
        gain += VALUE[move.promotion] - 1
    after = board.copy(stack=False)
    after.push(move)
    back = [m for m in after.legal_moves if m.to_square == move.to_square and after.is_capture(m)]
    if back:
        cheapest = min(back, key=lambda m: VALUE[after.piece_type_at(m.from_square)])
        gain -= max(0, capture_gain(after, cheapest))
    return gain


def best_capture(board):
    best = (0, None)
    for m in board.generate_legal_captures():
        g = capture_gain(board, m)
        if g > best[0]:
            best = (g, m)
    return best


def mates_in_one(board):
    out = []
    for m in board.legal_moves:
        if board.gives_check(m):
            b = board.copy(stack=False)
            b.push(m)
            if b.is_checkmate():
                out.append(m)
    return out


def mate_in_two(board):
    """A move after which every reply allows mate in one, with one such line. Exact, unlike a quick engine search."""
    for m in sorted(board.legal_moves, key=board.gives_check, reverse=True):
        b, line = board.copy(stack=False), None
        b.push(m)
        for reply in b.legal_moves:
            c = b.copy(stack=False)
            c.push(reply)
            mates = mates_in_one(c)
            if not mates:
                break
            line = line or [m, reply, mates[0]]
        else:
            if line:
                return line
    return None


def phase(board):
    heavy = sum(VALUE[p.piece_type] for p in board.piece_map().values() if p.piece_type != chess.PAWN)
    if heavy <= 26:
        return "endgame"
    return "opening" if board.fullmove_number <= 10 else "middlegame"


def where(board, square):
    return f"{chess.piece_name(board.piece_type_at(square))} on {chess.square_name(square)}"


def parse_line(board, text):
    """Moves in standard notation, such as "21. Nxe5 dxe5 22. Rxe5+", played from this position."""
    b, out = board.copy(stack=False), []
    for san in re.sub(r"\d+\s*\.+", " ", text).replace(",", " ").split():
        try:
            out.append(b.parse_san(san))
        except ValueError:
            raise ValueError(f"{san} is not legal at that point in the line.")
        b.push(out[-1])
    if not out:
        raise ValueError("The line is empty.")
    return out


def classify(before, move, best, cp_loss, drop):
    """Return (theme, plain-English fact) or None if the move was fine."""
    after = before.copy(stack=False)
    after.push(move)
    if after.is_checkmate():
        return None
    if mates_in_one(before):
        return "missed_mate", "You had checkmate in one move."
    if mates_in_one(after):
        return "allowed_mate", "This lets your opponent checkmate you next move."
    gain, reply = best_capture(after)
    if reply and cp_loss >= 100 and gain - captured_value(before, move) >= 2:
        target = where(after, reply.to_square) if after.piece_at(reply.to_square) else "pawn"
        return "hung_piece", f"Your {target} can now be taken, and you lose material."
    if best and best != move and before.is_capture(best) and cp_loss >= 150 and capture_gain(before, best) >= 2:
        target = where(before, best.to_square) if before.piece_at(best.to_square) else "pawn"
        return "missed_capture", f"You could have won material by taking the {target}."
    if drop >= 10:
        return "other", "This gave away part of your position."
    return None


def severity(theme, drop):
    if drop >= 30 or theme in ("allowed_mate", "missed_mate"):
        return "blunder"
    if drop >= 20 or theme in ("hung_piece", "missed_capture"):
        return "mistake"
    return "inaccuracy" if drop >= 10 else "good"


def hint(board, best, level):
    """Staged hints: 1 what to look for, 2 which piece, 3 the move."""
    if level >= 3:
        return f"Play {board.san(best)}.", [best.from_square, best.to_square]
    if level == 2:
        return f"Look at your {where(board, best.from_square)}.", [best.from_square]
    if mates_in_one(board):
        return "You have a very strong check. Look at every check you can give.", []
    if board.is_check():
        return "You are in check. Can you block, capture or step away, and which helps you most?", []
    if board.is_capture(best) and capture_gain(board, best) >= 1:
        return "Something can be captured at a profit. Check every capture.", []
    passed = board.copy(stack=False)
    passed.push(chess.Move.null())
    if mates_in_one(passed):
        return "Your opponent is threatening checkmate. Find a way to stop it.", []
    if best_capture(passed)[0] >= 2:
        return "One of your pieces is in danger. Find it first.", []
    if phase(board) == "opening":
        return "Nothing urgent. Bring out a new piece, fight for the centre, or castle.", []
    return "Nothing is hanging. Find your least useful piece and improve it.", []


def start_fen(handicap, robot):
    b = chess.Board()
    rank = 0 if robot == chess.WHITE else 7
    if handicap == "queen":
        b.remove_piece_at(chess.square(3, rank))
    elif handicap == "rook":
        b.remove_piece_at(chess.square(0, rank))
    b.castling_rights = b.clean_castling_rights()
    return b.fen()
