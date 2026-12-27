"""The practice board: a position to play out against Stockfish, apart from the real game. Its moves never count as games."""
import datetime as dt
import threading
import time

import chess

from . import chesslogic as cl
from .physical import Refused

STEP = 1.0   # seconds between moves that are played for him to watch


class Practice:
    def __init__(self, ctrl):
        self.c, self.now, self.count = ctrl, None, 0

    # Opening ----------------------------------------------------------------
    def recorded(self, game, ply):
        """The position before half-move `ply` of a game, and the player's side in it."""
        g = self.c.store.one("SELECT * FROM games WHERE id=?", game)
        m = self.c.store.one("SELECT * FROM moves WHERE game_id=? AND ply=? ORDER BY undone, id DESC LIMIT 1", game, ply)
        if not g or not m:
            raise Refused(f"There is no half-move {ply} in game {game}.")
        return chess.Board(m["fen_before"]), g["color"] == "white"

    def open(self, goal, board, source, me=None, mate_in=0, game=None, ply=None):
        if not board.is_valid():
            raise Refused("That position is not possible in chess.")
        if board.is_game_over():
            raise Refused("The game is already over in that position.")
        me = board.turn if me is None else me
        if mate_in:
            if board.turn != me or not self.c.engine.mate(board, mate_in):
                raise Refused(f"There is no mate in {mate_in} for the player here.")
        with self.c.lock:
            self.count += 1
            tid = self.c.store.insert("tries", at=dt.datetime.now().isoformat(timespec="seconds"), game_id=game, ply=ply, fen=board.fen(), goal=goal, moves="")
            self.now = {"id": self.count, "row": tid, "goal": goal, "source": source, "me": me, "mate_in": mate_in, "start": board.copy(stack=False),
                        "board": board.copy(stack=False), "note": "", "done": False, "watching": False}
            self.changed()

    def open_mistake(self, mid):
        """The "Play it" button: a moment from a review."""
        m = self.c.store.one("SELECT * FROM mistakes WHERE id=?", mid)
        if not m:
            raise Refused("No such moment.")
        s, board = self.c.shown(m), chess.Board(m["fen"])
        me = self.c.store.one("SELECT color FROM games WHERE id=?", m["game_id"])["color"] == "white"
        source = f"Game {m['game_id']}, move {s['move_no']}"
        if m["kind"] == "opponent":
            self.open(m["goal"] or "Watch what your opponent had in mind.", board, source, me, game=m["game_id"], ply=m["ply"])
            threading.Thread(target=self.watch, args=(s["better_line"],), daemon=True).start()
        else:
            self.open(m["goal"] or "Find a better move than the one you played.", board, source, me, m["mate_in"] or 0, m["game_id"], m["ply"])

    def close(self):
        with self.c.lock:
            if self.now:
                self.now = None
                self.c.set_marks([])

    # Playing ----------------------------------------------------------------
    def changed(self):
        s = self.now
        self.c.store.run("UPDATE tries SET moves=?, result=? WHERE id=?", s["start"].variation_san(s["board"].move_stack) if s["board"].move_stack else "",
                         "done" if s["done"] else "", s["row"])
        self.c.set_marks([])

    def current(self, wanted=None):
        if not self.now or wanted is not None and wanted != self.now["id"]:
            raise Refused("That practice position is closed.")
        return self.now

    def left(self, s):
        """How many moves the player still has for the mate he was asked to find."""
        played = sum(1 for i in range(len(s["board"].move_stack)) if (s["start"].turn == s["me"]) == (i % 2 == 0))
        return s["mate_in"] - played

    def play(self, uci, sid):
        with self.c.lock:
            s = self.current(sid)
            before, at = s["board"].copy(), len(s["board"].move_stack)
            if s["watching"] or before.turn != s["me"]:
                raise Refused("It is not your turn.")
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            raise Refused("That is not a move.")
        if move not in before.legal_moves:
            raise Refused("That move is not legal.")
        j, san, after = self.c.engine.judge(before, move), before.san(move), before.copy()
        after.push(move)
        drop = max(0, cl.win_pct(j["cp_best"]) - cl.win_pct(j["cp"]))
        found = cl.classify(before, move, j["best"], j["loss"], drop)
        note, done = "", False
        if after.is_checkmate():
            note, done = "Checkmate.", True
        elif after.is_game_over():
            note, done = "The game is drawn.", True
        elif s["mate_in"]:
            left = self.left(s) - 1
            n = self.c.engine.mated(after, left) if left > 0 else None
            note = f"Still on track. Mate in {n}." if n else f"{san} lets the mate in {s['mate_in']} go."
        elif found:
            note = f"{san}: {found[1]}"
        with self.c.lock:
            if self.now is not s or len(s["board"].move_stack) != at:
                raise Refused("The practice board has changed. Look again and move.")
            s["board"].push(move)
            s["note"], s["done"] = note, done
            self.changed()
            if done:
                self.tell(f"He played {san}. {note}")
            else:
                threading.Thread(target=self.reply, args=(s, at + 1, f"He played {san}. It cost {drop:.0f} points of winning chance out of 100. {note}"), daemon=True).start()

    def reply(self, s, at, told):
        """Stockfish answers with its best move."""
        with self.c.lock:
            board = s["board"].copy()
        move = self.c.engine.lines(board)[0]["move"]
        time.sleep(.3)
        with self.c.lock:
            if self.now is not s or len(s["board"].move_stack) != at:
                return
            san = s["board"].san(move)
            s["board"].push(move)
            if s["board"].is_game_over():
                s["note"], s["done"] = "Your opponent gives checkmate." if s["board"].is_checkmate() else "The game is drawn.", True
            self.changed()
            self.tell(f"{told} Stockfish answered {san}.")

    def tell(self, text):
        self.c.notify("practice", f"On the practice board: {text}")

    def watch(self, moves):
        """Play moves for both sides, one at a time, for him to watch."""
        with self.c.lock:
            s = self.current()
            line = cl.parse_line(s["board"], moves)
            s["watching"] = True
        try:
            for i, m in enumerate(line):
                time.sleep(STEP)
                with self.c.lock:
                    if self.now is not s:
                        return
                    s["board"].push(m)
                    s["note"], s["watching"] = "", i < len(line) - 1
                    self.changed()
        finally:
            s["watching"] = False

    def back(self, whole=False):
        """Undo to the player's last decision, or to the start."""
        with self.c.lock:
            s = self.current()
            while s["board"].move_stack:
                s["board"].pop()
                if not whole and s["board"].turn == s["me"]:
                    break
            s["note"], s["done"] = "", False
            self.changed()

    # What the page draws ------------------------------------------------------
    def state(self):
        s = self.now
        if not s:
            return None
        b, dests = s["board"], {}
        if b.turn == s["me"] and not s["done"] and not s["watching"]:
            for m in b.legal_moves:
                dests.setdefault(chess.square_name(m.from_square), []).append(chess.square_name(m.to_square))
        last = b.peek().uci() if b.move_stack else None
        return {"id": s["id"], "goal": s["goal"], "source": s["source"], "note": s["note"], "done": s["done"], "watching": s["watching"],
                "fen": b.fen(), "turn": "white" if b.turn else "black", "you": "white" if s["me"] else "black", "dests": dests,
                "last": [last[:2], last[2:4]] if last else None, "check": b.is_check(), "moves": len(b.move_stack)}
