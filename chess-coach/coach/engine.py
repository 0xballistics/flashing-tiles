"""Stockfish wrapper."""
import os
import shutil
import threading

import chess
import chess.engine

from . import chesslogic as cl

MATE = 10000


def find_stockfish():
    for p in (os.environ.get("STOCKFISH_PATH"), shutil.which("stockfish"), "/usr/games/stockfish",
              "/opt/homebrew/bin/stockfish", "/usr/local/bin/stockfish"):
        if p and os.path.exists(p):
            return p
    raise SystemExit("Stockfish not found. Install it (see README) or set STOCKFISH_PATH in .env.")


class Engine:
    def __init__(self, nodes=250_000):
        self.path, self.nodes = find_stockfish(), nodes
        self.lock = threading.Lock()
        self.proc = None

    def _run(self, board, multipv, limit=None):
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.proc is None:
                        self.proc = chess.engine.SimpleEngine.popen_uci(self.path)
                    return self.proc.analyse(board, limit or chess.engine.Limit(nodes=self.nodes, time=5), multipv=multipv)
                except chess.engine.EngineTerminatedError:
                    self.proc = None
                    if attempt == 2:
                        raise

    def lines(self, board, n=1):
        """Best n moves as dicts; cp is from the side to move."""
        if board.is_game_over():
            return []
        out = []
        for info in self._run(board, n):
            if info.get("pv"):
                out.append({"move": info["pv"][0], "pv": info["pv"][:6],
                            "cp": info["score"].pov(board.turn).score(mate_score=MATE)})
        return out

    def cp(self, board):
        """Evaluation for the side to move, including finished positions."""
        if board.is_checkmate():
            return -MATE
        if board.is_game_over():
            return 0
        return self.lines(board)[0]["cp"]

    def mate(self, board, within):
        """The line of a forced mate in at most `within` moves for the side to move, or None."""
        now = cl.mates_in_one(board)
        if now:
            return now[:1]
        line = cl.mate_in_two(board) if within >= 2 else None
        if line or within <= 2:
            return line
        return self._forced(board, within, 1)

    def mated(self, board, within):
        """In how many moves the side to move is mated whatever it does, if that is at most `within`, else None."""
        replies = []
        for m in board.legal_moves:
            b = board.copy(stack=False)
            b.push(m)
            replies.append(bool(cl.mates_in_one(b)))
        if replies and all(replies):
            return 1
        line = self._forced(board, within, -1) if within >= 2 else None
        return len(line) // 2 if line else None

    def _forced(self, board, within, side):
        info = self._run(board, 1, chess.engine.Limit(mate=within, time=5))[0]
        n = info["score"].relative.mate()
        return info["pv"] if n and n * side > 0 and abs(n) <= within else None

    def judge(self, before, move):
        """Compare a move with the best one, from the mover's point of view."""
        top = self.lines(before)[0]
        if move == top["move"]:
            cp = top["cp"]
        else:
            after = before.copy(stack=False)
            after.push(move)
            cp = min(-self.cp(after), top["cp"])
        return {"best": top["move"], "pv": top["pv"], "cp_best": top["cp"], "cp": cp, "loss": top["cp"] - cp}

    def close(self):
        if self.proc:
            self.proc.quit()
