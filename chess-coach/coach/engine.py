"""Stockfish wrapper."""
import os
import shutil
import threading

import chess
import chess.engine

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

    def _run(self, board, multipv):
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.proc is None:
                        self.proc = chess.engine.SimpleEngine.popen_uci(self.path)
                    limit = chess.engine.Limit(nodes=self.nodes, time=5)
                    return self.proc.analyse(board, limit, multipv=multipv)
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
