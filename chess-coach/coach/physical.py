"""The link to a physical board: real, or simulated by robot/sim.py.

Two positions are kept apart. The target is what the game says the board should show, and only the game controller
changes it. What is seen is what the board reports: 64 squares, each empty, white or black. A physical board never
sends a move. It sends what it sees, and the server works out whether that is a legal move.

sync says how the two stand:
  ok     they agreed at the last look
  check  the board has just connected and has not reported yet
  arm    the arm should make the board match the target
  place  same, but the board has no arm, so the player does it
  fix    they differ in a way only the player can sort out
"""
import chess

SURE = 0.9
TRIES = 3


class Refused(Exception):
    pass


def colours(board):
    """64 characters from a1, b1 to h8: '.', 'w' or 'b'."""
    return "".join("." if (p := board.piece_at(s)) is None else "w" if p.color else "b" for s in chess.SQUARES)


def letters(board):
    """The same with piece letters, white in capitals. An arm needs these to know which piece goes where."""
    return "".join(p.symbol() if (p := board.piece_at(s)) else "." for s in chess.SQUARES)


def differing(a, b):
    return [chess.square_name(i) for i in range(64) if a[i] != b[i]]


class BoardLink:
    def __init__(self, ctrl):
        self.ctrl, self.store = ctrl, ctrl.store
        self.wanted = self.store.get("physical") == "1"  # stays on if the board drops out, until the player says otherwise
        self.connected, self.name, self.can = False, "", []
        self.sync = "check" if self.wanted else "ok"
        self.problem, self.promotion, self.seen, self.sure, self.attempt = None, [], None, None, 0

    # For clients ------------------------------------------------------------
    def state(self):
        return {"physical": self.wanted, "connected": self.connected, "name": self.name, "arm": "moves_pieces" in self.can,
                "sync": self.sync, "problem": self.problem, "promotion": bool(self.promotion)}

    def orders(self):
        """What a physical board is told. It may move pieces only while phase is "arm"."""
        c = self.ctrl
        with c.lock:
            return {"rev": c.version, "phase": c.phase(), "attempt": self.attempt, "fen": c.board.fen(),
                    "squares": colours(c.board), "pieces": letters(c.board),
                    "message": self.problem["text"] if self.problem else ""}

    # Connecting ---------------------------------------------------------------
    def attach(self, name, can):
        c = self.ctrl
        with c.lock:
            if self.connected:
                raise Refused("Another board is already connected.")
            self.connected, self.wanted, self.name, self.can = True, True, name[:40], can
            self.store.put("physical", "1")
            self.seen, self.problem, self.promotion, self.attempt = None, None, [], 0
            self.sync = "check"
            c.version += 1  # anything decided before the board arrived is out of date
            c.touch()

    def detach(self):
        c = self.ctrl
        with c.lock:
            self.connected = False
            self.sync = "check"
            c.touch()

    def release(self):
        """Go back to playing on the screen. Only possible once the board is gone."""
        c = self.ctrl
        with c.lock:
            if self.connected:
                raise Refused("The board is still connected. Turn it off first.")
            self.wanted, self.sync, self.problem, self.promotion = False, "ok", None, []
            self.store.put("physical", "0")
            c.touch()
            c.advance()

    # Keeping target and board together ------------------------------------------
    def target_changed(self):
        """The game moved on. If the board already looks right, the player made that move on it."""
        self.problem, self.promotion, self.attempt = None, [], 0
        if not self.wanted or self.sync == "check":
            return
        self.sync = "ok" if self.seen == colours(self.ctrl.board) else self.mover()

    def mover(self):
        return "arm" if "moves_pieces" in self.can else "place"

    def trouble(self, text, squares=()):
        self.problem = {"text": text, "squares": list(squares)}

    def look(self, squares, sure, rev, pressed, done, failed):
        """A report from the board. pressed: the player pressed the button. done or failed: the arm has finished."""
        c = self.ctrl
        with c.lock:
            if not self.connected:
                raise Refused("No board is connected.")
            if rev != c.version:
                raise Refused("That report is about an older position.")
            self.seen, self.sure = squares, sure or [1.0] * 64
            if self.sync == "ok":
                if pressed:
                    self.pressed()
            else:
                self.compare(pressed, done, failed)
            c.touch()
            c.advance()

    def compare(self, pressed, done, failed):
        wrong = differing(self.seen, colours(self.ctrl.board))
        if self.sync == "check":
            if not self.ctrl.game or not wrong:
                self.sync, self.problem = "ok", None
            else:
                self.sync = "fix"
                self.trouble("The board does not match the game. Set up the marked squares as shown, then press the button.", wrong)
        elif self.sync == "arm":
            if not (done or failed):
                return
            if not wrong:
                self.sync, self.problem = "ok", None
                return
            self.attempt += 1
            if failed or self.attempt >= TRIES:
                self.sync = "fix"
                self.trouble((f"The arm stopped: {failed}. " if failed else "The arm could not get the pieces right. ")
                             + "Set up the marked squares as shown, then press the button.", wrong)
        elif pressed:  # place or fix
            if not wrong:
                self.sync, self.problem = "ok", None
            else:
                self.trouble("Not quite. The marked squares still differ. Fix them, then press the button.", wrong)

    def retry(self):
        c = self.ctrl
        with c.lock:
            if self.sync != "fix" or "moves_pieces" not in self.can or not self.connected:
                raise Refused("There is nothing for the arm to retry.")
            self.sync, self.attempt, self.problem = "arm", 0, None
            c.version += 1
            c.touch()

    # Reading the player's move ----------------------------------------------------
    def fits(self, board):
        """True if what was seen could be this position. Squares the camera is unsure about may differ."""
        want = colours(board)
        return all(self.seen[i] == want[i] or self.sure[i] < SURE for i in range(64))

    def options(self, board):
        """Legal moves that fit what was seen, grouped by how the board would look."""
        found = {}
        for m in board.legal_moves:
            after = board.copy(stack=False)
            after.push(m)
            if self.fits(after):
                found.setdefault(colours(after), []).append(m)
        return list(found.values())

    def pressed(self):
        c, phase = self.ctrl, self.ctrl.phase()
        self.problem, self.promotion = None, []
        if phase == "your_move":
            self.read_move(c.board)
        elif phase == "decide":  # a mistake is waiting: leave it, put it back, or play something else instead
            before = c.last_boards[0]
            if self.fits(c.board):
                c.play_on()
            elif self.fits(before):
                self.seen = colours(before)
                c.take_back()
            else:
                self.read_move(before, replacing=True)

    def read_move(self, board, replacing=False):
        c, found, still = self.ctrl, self.options(board), self.fits(board)
        if len(found) == 1 and not still:
            if replacing:
                seen, sure = self.seen, self.sure
                c.take_back()
                self.seen, self.sure = seen, sure
                self.sync, self.problem = "ok", None
            moves = found[0]
            if len(moves) > 1:  # colours cannot show which piece a pawn became
                self.promotion = moves
                self.trouble("Your pawn reached the end. Choose what it becomes on the web page.")
                return
            self.accept(moves[0])
        elif still and not found:
            self.trouble("No move seen yet. Make your move, then press the button.")
        elif found:
            unsure = [chess.square_name(i) for i in range(64) if self.sure[i] < SURE]
            self.trouble("The camera could not read the marked squares. Straighten the pieces and press again.", unsure)
        else:
            check = "You are in check. " if board.is_check() else ""
            self.trouble(f"That is not a legal move. {check}Put the marked squares back, or make a legal move, then press the button.",
                         differing(self.seen, colours(board)))

    def accept(self, move):
        after = self.ctrl.board.copy(stack=False)
        after.push(move)
        self.seen = colours(after)  # settled: unsure squares were explained by the move
        self.ctrl.play(move.uci())

    def promote(self, piece):
        c = self.ctrl
        with c.lock:
            want = {"q": chess.QUEEN, "r": chess.ROOK, "b": chess.BISHOP, "n": chess.KNIGHT}.get(piece)
            move = next((m for m in self.promotion if m.promotion == want), None)
            if not move:
                raise Refused("There is no pawn waiting to be promoted.")
            self.accept(move)
