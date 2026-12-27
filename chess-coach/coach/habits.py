"""The player's recurring mistakes, counted in code so the coach never has to guess about the past."""
import statistics
from collections import Counter

import chess

from . import chesslogic as cl

GAMES = 10   # how many earlier games count
OFTEN = 3    # a mistake made in this many of them is a habit


class Habit:
    """One kind of mistake: in the games before `game_id`, and in that game so far."""

    def __init__(self, store, game_id, theme):
        self.theme = theme
        games = [r["id"] for r in store.rows(
            "SELECT id FROM games g WHERE id<? AND EXISTS(SELECT 1 FROM moves WHERE game_id=g.id AND by_player=1) ORDER BY id DESC LIMIT ?", game_id, GAMES)]
        ids = ",".join(map(str, games + [game_id]))
        rows = store.rows(f"""SELECT m.*, g.started, (SELECT seconds FROM moves v WHERE v.game_id=m.game_id AND v.ply=m.ply AND v.uci=m.played
            AND v.by_player=1 LIMIT 1) seconds FROM mistakes m JOIN games g ON g.id=m.game_id WHERE theme=? AND game_id IN ({ids}) ORDER BY m.id DESC""", theme)
        times = [r["seconds"] for r in store.rows(f"SELECT seconds FROM moves WHERE by_player=1 AND seconds IS NOT NULL AND game_id IN ({ids})")]
        self.usual = statistics.median(times) if len(times) >= 20 else None
        self.games, self.rows = len(games), rows
        self.here = [r for r in rows if r["game_id"] == game_id]
        self.before = [r for r in rows if r["game_id"] != game_id]
        self.games_with = len({r["game_id"] for r in self.before})

    @property
    def strong(self):
        return self.theme != "other" and self.games_with >= OFTEN   # "other" is a mix, never one habit

    def pattern(self):
        """What these mistakes have in common, only where most of them share it."""
        n, out, shared = len(self.rows), [], Counter()
        if n < OFTEN:
            return ""
        for r in self.rows:
            shared["in the " + r["phase"]] += 1
            if self.usual and r["seconds"] is not None and r["seconds"] < self.usual / 2:
                shared[f"played in under half his usual time ({self.usual:.0f} s)"] += 1
            if self.theme == "hung_piece":
                after = chess.Board(r["fen"])
                move = chess.Move.from_uci(r["played"])
                after.push(move)
                _, reply = cl.best_capture(after)
                if reply:
                    shared["moved the piece onto a square where it could be taken" if reply.to_square == move.to_square
                           else "moved something else while the lost piece was not safe"] += 1
                    shared[f"lost a {chess.piece_name(after.piece_type_at(reply.to_square) or chess.PAWN)}"] += 1
        out = [f"{k}: {v} of {n}" for k, v in shared.most_common() if v >= OFTEN and v * 2 > n]
        return "In common: " + "; ".join(out) + "." if out else ""

    def text(self):
        name = cl.THEMES[self.theme]
        if self.theme == "other":
            return f"'{name}': {len(self.here)} in this game. This is a mix of different things, not a habit."
        if not self.before:
            return f"'{name}': {len(self.here)} in this game, none in his {self.games} earlier games on record. Not a habit."
        return (f"'{name}': in {self.games_with} of his last {self.games} games before this one ({len(self.before)} times), "
                f"{len(self.here)} in this game. {'This is a habit.' if self.strong else 'Too few games to call it a habit.'} {self.pattern()}").strip()


def moment(board):
    """The kinds of mistake that this position invites, for the side to move."""
    out, passed = [], board.copy(stack=False)
    if cl.mates_in_one(board):
        out.append("missed_mate")
    if not board.is_check():
        passed.push(chess.Move.null())
        if cl.mates_in_one(passed):
            out.append("allowed_mate")
        if cl.best_capture(passed)[0] >= 2:
            out.append("hung_piece")
    if cl.best_capture(board)[0] >= 2:
        out.append("missed_capture")
    return out
