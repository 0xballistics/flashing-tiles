"""Game controller. The only place that changes the position. Everything it accepts is legal."""
import datetime as dt
import random
import threading
import time

import chess

from . import chesslogic as cl
from . import opponents as opp
from .explain import explain
from .llm import LLM, describe, schema
from .physical import BoardLink, Refused
from .practice import Practice


class Rejected(Refused):
    pass


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


class Controller:
    def __init__(self, engine, store, opponents, rng=None):
        self.engine, self.store, self.opponents, self.llm = engine, store, opponents, opponents.llm
        self.rng = rng or random.Random()
        self.lock = threading.RLock()
        self.game, self.board, self.feedback, self.say = None, chess.Board(), None, None
        self.last_boards, self.known, self.clock = [], [], time.time()
        self.version = int(time.time())  # the revision: grows with every change, also across restarts
        self.marks, self.marks_id, self.notify = [], 0, lambda kind, text: None
        self.went_on, self.background, self.seq, self.listeners = False, False, 0, set()
        self.teacher, self.notes = LLM(opponents.llm.budget, "COACH", who="study"), lambda: ""
        self.link, self.practice = BoardLink(self), Practice(self)
        self.resume()

    def touch(self):
        """Something visible changed: tell every connected client."""
        self.seq += 1
        for tell in list(self.listeners):
            tell()

    # Turn loop ------------------------------------------------------------
    def phase(self):
        """Where the game stands. Every client shows this; none of them decides it."""
        if not self.game:
            return "idle"
        if self.link.sync != "ok":
            return self.link.sync
        if not self.active():
            return "over"
        if self.held():
            return "decide"
        return "your_move" if self.board.turn == self.me else "opponent"

    def go(self):
        """Start running games by itself. Until then, reply() has to be called."""
        self.background = True
        self.advance()

    def advance(self):
        if self.background and self.phase() == "opponent":
            threading.Thread(target=self.reply_quietly, daemon=True).start()

    def reply_quietly(self):
        try:
            self.reply()
        except Rejected:
            pass  # the player took a move back, or another thread already replied

    # State ----------------------------------------------------------------
    def resume(self):
        g = self.store.one("SELECT * FROM games WHERE ended IS NULL ORDER BY id DESC LIMIT 1")
        if g:
            if g["opponent"] is None:  # started before opponents could be chosen
                g["opponent"] = "llm" if self.llm.on else "stockfish"
                g["level"] = "free" if g["mode"] == "free" else "gentle" if g["level"] == "sharp" else g["level"]
                self.store.run("UPDATE games SET opponent=?, level=? WHERE id=?", g["opponent"], g["level"], g["id"])
            self.game, self.board = g, chess.Board(g["start_fen"])
            for m in self.store.rows("SELECT uci FROM moves WHERE game_id=? AND undone=0 ORDER BY ply", g["id"]):
                self.board.push_uci(m["uci"])
            if self.board.is_game_over():
                self.finish_if_over()

    @property
    def me(self):
        return chess.WHITE if self.game["color"] == "white" else chess.BLACK

    def active(self):
        return bool(self.game) and self.game["ended"] is None

    def players_turn(self):
        return self.active() and self.board.turn == self.me

    def state(self):
        with self.lock:
            return self._state()

    def _state(self):
        b, dests, sans, replay = self.board, {}, [], None
        if self.phase() == "your_move" and not self.link.wanted:
            for m in b.legal_moves:
                dests.setdefault(chess.square_name(m.from_square), []).append(chess.square_name(m.to_square))
        if self.game:
            replay = chess.Board(self.game["start_fen"])
            for m in b.move_stack:
                sans.append(replay.san(m))
                replay.push(m)
        last = b.peek().uci() if b.move_stack else None
        return {"game": self.game, "active": self.active(), "fen": b.fen(), "turn": "white" if b.turn else "black",
                "yours": self.players_turn(), "dests": dests, "last": [last[:2], last[2:4]] if last else None,
                "check": b.is_check(), "moves": sans, "feedback": self.feedback, "say": self.say, "marks": self.marks, "marks_id": self.marks_id,
                "can_take_back": self.active() and any(self.is_mine(i) for i in range(len(b.move_stack))),
                "llm": {"on": self.llm.on, "model": self.llm.model},
                "phase": self.phase(), "rev": self.version, "seq": self.seq, "board": self.link.state(), "practice": self.practice.state(),
                "opponent": self.opponent_name(), "choices": self.opponents.choices()}

    def opponent_name(self):
        return opp.name(self.game["opponent"], self.game["level"], self.llm.model) if self.game else ""

    def is_mine(self, i):
        first = chess.Board(self.game["start_fen"]).turn
        return (first if i % 2 == 0 else not first) == self.me

    # Actions --------------------------------------------------------------
    def new(self, color="white", opponent="maia", level="", handicap="none"):
        with self.lock:
            if color == "random":
                color = self.rng.choice(["white", "black"])
            level = level or opp.DEFAULT.get(opponent, "")
            if (color not in ("white", "black") or level not in opp.LEVELS.get(opponent, {})
                    or handicap not in ("none", "queen", "rook")):
                raise Rejected("Unknown game option.")
            if why := self.opponents.why_not(opponent):
                raise Rejected(f"That opponent is not available: {why}.")
            if self.active():
                self.end("*", "abandoned")
            fen = cl.start_fen(handicap, robot=color == "black")
            gid = self.store.insert("games", started=now(), color=color, opponent=opponent, level=level, handicap=handicap,
                                    start_fen=fen)
            self.game = self.store.one("SELECT * FROM games WHERE id=?", gid)
            self.board, self.feedback, self.say, self.last_boards, self.known = chess.Board(fen), None, None, [], []
            self.practice.close()
            self.changed()
            self.clock = time.time()
            self.notify("new", f"A new game started. The player has {color}. Opponent: {self.opponent_name()}. "
                               f"Head start given to the player: {handicap}.")
            self.advance()

    def changed(self):
        self.version += 1
        self.link.target_changed()
        self.set_marks([])

    def set_marks(self, marks):
        self.marks, self.marks_id = marks, self.marks_id + 1
        self.touch()

    def end(self, result, reason):
        self.store.run("UPDATE games SET ended=?,result=?,reason=? WHERE id=?", now(), result, reason, self.game["id"])
        self.game = self.store.one("SELECT * FROM games WHERE id=?", self.game["id"])
        self.touch()
        if reason != "abandoned":
            self.notify("over", f"The game ended: {result}, {reason}.")

    def finish_if_over(self):
        o = self.board.outcome(claim_draw=True)
        if o:
            self.end(o.result(), o.termination.name.lower().replace("_", " "))

    def record(self, move, by_player, drop=None, seconds=None):
        san = self.board.san(move)
        self.store.insert("moves", game_id=self.game["id"], ply=len(self.board.move_stack), fen_before=self.board.fen(),
                          uci=move.uci(), san=san, by_player=int(by_player), win_drop=drop, seconds=seconds)
        self.board.push(move)
        self.changed()
        return san

    def play_on_screen(self, uci, rev):
        """A move from the web page. Refused while a physical board is in use, even if it has dropped out."""
        with self.lock:
            if self.link.wanted:
                raise Rejected("You are playing on the physical board. Make your move there.")
            if rev != self.version:
                raise Rejected("The position has changed since then. Look again and move.")
            self.play(uci)

    def play(self, uci):
        """The owner's move, already matched to a legal one if it came from a physical board."""
        with self.lock:
            if not self.players_turn():
                raise Rejected("It is not your turn.")
            try:
                move = chess.Move.from_uci(uci)
            except ValueError:
                raise Rejected("That is not a move.")
            if move not in self.board.legal_moves:
                raise Rejected("That move is not legal.")
            before, ply = self.board.copy(stack=False), len(self.board.move_stack)
            j = self.engine.judge(before, move)
            drop = max(0, cl.win_pct(j["cp_best"]) - cl.win_pct(j["cp"]))
            found = cl.classify(before, move, j["best"], j["loss"], drop)
            line = before.variation_san(j["pv"])
            san = self.record(move, True, round(drop, 1), round(min(time.time() - self.clock, 3600), 1))
            theme, fact = found or (None, None)
            sev = cl.severity(theme, drop) if found else "good"
            if found:
                self.store.add_mistake(game_id=self.game["id"], ply=ply, fen=before.fen(), played=move.uci(),
                                       best=j["best"].uci(), best_line=line, fact=fact, win_drop=round(drop, 1),
                                       theme=theme, severity=sev, phase=cl.phase(before))
            self.feedback = {"san": san, "severity": sev, "theme": theme, "label": cl.THEMES.get(theme), "fact": fact,
                             "best_was": move == j["best"]}
            self.say, self.went_on = None, False
            self.last_boards = [before, self.board.copy(stack=False)]
            self.known = [before.san(j["best"])]
            self.finish_if_over()
            if self.active() and self.held():
                self.notify("held", self.last_move_facts() + " The game is paused and he is deciding whether to take it back.")
            self.touch()
            self.advance()
            return self.feedback

    def play_on(self):
        with self.lock:
            if not self.held():
                raise Rejected("Nothing is waiting for a decision.")
            self.went_on = True
            self.touch()
            self.advance()

    def serious(self):
        return bool(self.feedback) and self.feedback["severity"] in ("mistake", "blunder")

    def held(self):
        """True while a serious mistake waits for "take it back" or "play on"."""
        return self.active() and self.board.turn != self.me and self.serious() and not self.went_on

    def candidates(self, board):
        lines = self.engine.lines(board, 12)
        limit = opp.GIVEAWAY.get(self.game["level"], opp.GIVEAWAY["gentle"])
        # A mate score is ±10000, so this also refuses to walk into a forced mate or throw one away.
        return [l for l in lines if lines[0]["cp"] - l["cp"] <= limit]

    def reply(self):
        """The opponent's move. If it cannot answer, Stockfish covers for it so the game goes on."""
        with self.lock:
            if not self.active() or self.board.turn == self.me:
                raise Rejected("It is not the robot's turn.")
            version, board = self.version, self.board.copy()
            who, level, label = self.game["opponent"], self.game["level"], self.opponent_name()
        move, error = None, None
        try:
            move = self.choose(board, who, level)
        except Exception as e:
            error = str(e)[:200] or type(e).__name__
        if move not in board.legal_moves:
            error = error or "It did not give a legal move."
            move, label = self.rng.choice(self.candidates(board))["move"], "Stockfish"
        with self.lock:
            if self.version != version:
                raise Rejected("The game changed while the robot was thinking.")
            san = self.record(move, False)
            self.say = {"san": san, "by": label, "error": error}
            self.clock = time.time()
            self.finish_if_over()
            if self.active() and self.feedback and not self.serious():  # a held mistake was already reported
                self.notify("round", f"{self.last_move_facts()} The opponent replied {san}.")
            elif self.active():
                self.notify("round", f"The opponent played {san}.")
            self.touch()
            self.advance()

    def last_move_facts(self):
        """The raw numbers on the player's last move. What they mean is for the coach to judge."""
        m = self.store.one("SELECT san, win_drop, seconds FROM moves WHERE game_id=? AND by_player=1 AND undone=0 ORDER BY id DESC LIMIT 1", self.game["id"])
        return f"The player played {m['san']} after {m['seconds']:.0f} s. It cost {m['win_drop']:.0f} points of winning chance out of 100."

    def choose(self, board, who, level):
        if who == "maia":
            return self.opponents.maia.move(board, level)
        if who == "stockfish":
            return self.rng.choice(self.candidates(board))["move"] if level in opp.GIVEAWAY else self.opponents.stockfish.move(board, level)
        cands, teaching = self.candidates(board), level != "free"
        allowed = {board.san(l["move"]): l["move"] for l in cands} if teaching else {board.san(m): m for m in board.legal_moves}
        prompt = self.reply_prompt(board, cands, allowed, teaching)
        shape = schema(move="Your move, copied exactly from the list.")
        data = self.llm.call(prompt, shape, game=self.game["id"])
        move = self.match(allowed, data)
        if data and move is None:
            data = self.llm.call(prompt + f"\n\n{data['move']!r} is not in the list. Choose one that is.", shape, game=self.game["id"])
            move = self.match(allowed, data)
        if data is None:
            raise RuntimeError(self.llm.error or "No API key.")
        return move

    @staticmethod
    def match(allowed, data):
        want = (data or {}).get("move", "").strip().rstrip("+#!?")
        return next((m for s, m in allowed.items() if s.rstrip("+#") == want), None)

    def reply_prompt(self, board, cands, allowed, beginner):
        if beginner:
            opts = "\n".join(f"{board.san(l['move'])}: {l['cp'] / 100:+.1f} for you, line {board.variation_san(l['pv'])}"
                             for l in cands)
            how = ("Choose the move that makes the most instructive game for this player, not simply the strongest. "
                   f"They are working on this weakness: {self.store.progress()['focus_label']}.")
        else:
            opts, how = ", ".join(allowed), "Choose the best move you can. Play to win."
        return (f"{describe(board)}\n\nYou play {'White' if board.turn else 'Black'}.\n\n"
                f"Your allowed moves:\n{opts}\n\n{how}")

    def take_back(self):
        """Undo to the owner's last decision. The mistake stays recorded: it did happen."""
        with self.lock:
            if not self._state()["can_take_back"]:
                raise Rejected("There is nothing to take back.")
            while True:
                i = len(self.board.move_stack) - 1
                self.board.pop()
                self.store.run("UPDATE moves SET undone=1 WHERE game_id=? AND ply=? AND undone=0", self.game["id"], i)
                self.store.run("UPDATE mistakes SET undone=1 WHERE game_id=? AND ply=?", self.game["id"], i)
                if self.is_mine(i):
                    break
            self.feedback, self.say, self.last_boards, self.known = None, None, [], []
            self.changed()
            self.clock = time.time()
            self.advance()

    def resign(self):
        with self.lock:
            if not self.active():
                raise Rejected("There is no game to resign.")
            self.changed()
            self.end("0-1" if self.me else "1-0", "resigned")

    def hint(self, level):
        with self.lock:
            if self.phase() != "your_move":
                raise Rejected("Hints are for your turn.")
            text, squares = cl.hint(self.board, self.engine.lines(self.board)[0]["move"], level)
            return {"text": text, "squares": [chess.square_name(s) for s in squares], "level": min(level, 3)}

    # Review and practice --------------------------------------------------
    def review(self, gid):
        g = self.store.one("SELECT * FROM games WHERE id=?", gid)
        if not g:
            raise Rejected("No such game.")
        n = self.store.one("SELECT count(*) n FROM moves WHERE game_id=? AND by_player=1 AND undone=0", gid)["n"]
        ms = self.store.rows("SELECT * FROM mistakes WHERE game_id=? ORDER BY win_drop DESC", gid)
        # Once a game has been studied, the study decides what is worth showing. Until then it is the five costliest mistakes.
        ms = [{**self.shown(m), "chosen": bool(m["title"]) or not g["studied"] and i < 5} for i, m in enumerate(ms)]
        total = self.store.one("SELECT count(*) n FROM mistakes WHERE game_id=?", gid)["n"]
        return {"game": g, "name": opp.name(g["opponent"], g["level"], self.llm.model), "moves": n, "cost": self.teacher.budget.of_game(gid) if self.teacher.budget else {}, "mistakes": sorted(ms, key=lambda m: m["ply"]), "total": total}

    def shown(self, m):
        """A mistake as the review shows it. `better` is the move to learn from, or Stockfish's first choice until one is picked."""
        b, better = chess.Board(m["fen"]), m["teach"] or m["best"]
        return {**m, "played_san": b.san(chess.Move.from_uci(m["played"])), "better": better, "better_san": b.san(chess.Move.from_uci(better)),
                "better_line": m["teach_line"] or m["best_line"], "label": m["title"] or cl.THEMES.get(m["theme"], ""), "move_no": b.fullmove_number}

    def explain(self, mid):
        """Pick the move to learn from and say why, once per mistake. Without a model the mistake comes back unchanged."""
        m = self.store.one("SELECT * FROM mistakes WHERE id=?", mid)
        if not m:
            raise Rejected("No such mistake.")
        if not m["why"] and self.teacher.on and (found := explain(self.engine, self.teacher, m, self.notes())):
            self.store.run("UPDATE mistakes SET teach=?, teach_line=?, why=? WHERE id=?", found["teach"], found["teach_line"], found["why"], mid)
            m = {**m, **found}
        return self.shown(m)

    def exercise(self, early=False, skip=0):
        m = self.store.next_exercise(early, skip)
        if not m:
            return None
        b, dests = chess.Board(m["fen"]), {}
        for mv in b.legal_moves:
            dests.setdefault(chess.square_name(mv.from_square), []).append(chess.square_name(mv.to_square))
        return {"id": m["id"], "fen": m["fen"], "turn": "white" if b.turn else "black", "dests": dests,
                "check": b.is_check(), "label": cl.THEMES[m["theme"]], "step": m["step"], "early": early}

    def keeps(self, board, move, m):
        """Whether a move is as good as what he missed: the mate if there was one, else about the best."""
        after = board.copy(stack=False)
        after.push(move)
        if m["mate_in"]:
            return after.is_checkmate() or bool(self.engine.mated(after, m["mate_in"] - 1))
        return self.engine.judge(board, move)["loss"] <= 100

    def attempt(self, mid, uci):
        m = self.store.one("SELECT * FROM mistakes WHERE id=?", mid)
        if not m:
            raise Rejected("No such exercise.")
        b = chess.Board(m["fen"])
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            raise Rejected("That is not a move.")
        if move not in b.legal_moves:
            raise Rejected("That move is not legal.")
        if m["theme"] == "missed_mate":
            ok = move in cl.mates_in_one(b)
        elif m["kind"] == "missed":   # there was something special here, so an ordinary good move is not enough
            ok = self.keeps(b, move, m)
        else:
            j = self.engine.judge(b, move)
            drop = cl.win_pct(j["cp_best"]) - cl.win_pct(j["cp"])
            ok = cl.classify(b, move, j["best"], j["loss"], drop) is None and drop < 5
        due, s = self.store.grade(mid, ok), self.shown(m)
        return {"ok": ok, "san": b.san(move), "best": s["better_san"], "best_squares": [s["better"][:2], s["better"][2:4]],
                "line": s["better_line"], "why": m["why"], "fact": m["fact"], "next": due}
