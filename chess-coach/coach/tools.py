"""What the coach can do. Each tool returns text; ToolError text goes back to the model so it can correct itself."""
import hashlib
import os
import re
import sqlite3

import chess

from . import chesslogic as cl
from . import opponents as opp
from . import study
from .llm import SAN, describe
from .physical import Refused
from .store import READ_SECONDS

NOTES_MAX = int(os.environ.get("NOTES_MAX") or 20000)   # characters; the whole file is read at the start of every conversation
ANSWER_MAX = 24000
FEN = re.compile(r"[1-8pnbrqkPNBRQK]+(?:/[1-8pnbrqkPNBRQK]+){7} [wb] \S+ \S+ \d+ \d+")
FIRST_NOTES = "# Notes on this player\n"


class ToolError(Exception):
    pass


def pov(cp, board, me):
    """Evaluation in words, from the player's side."""
    v = cp if board.turn == me else -cp
    if abs(v) > 9000:
        return "forced checkmate for " + ("the player" if v > 0 else "the opponent")
    return f"{v / 100:+.1f} pawns for the player"


class Toolbox:
    def __init__(self, ctrl, home):
        self.ctrl, self.notes_path = ctrl, home / "CLAUDE.md"
        if not self.notes_path.exists():
            self.notes_path.write_text(FIRST_NOTES)
        self.seen_notes = self.digest()
        self.in_review, self.studying = False, None   # set by the coach: he is in a review, or the game being studied
        self.sans, self.boards = [], []  # moves and positions the coach has been shown

    def remember(self, board, moves=()):
        self.boards = (self.boards + [board.copy(stack=False)])[-50:]
        t = board.copy(stack=False)
        for m in moves:
            self.sans.append(t.san(m))
            t.push(m)
        self.sans = self.sans[-2000:]

    def me(self):
        return self.ctrl.me if self.ctrl.game else chess.WHITE

    def board(self):
        """The board on his screen: the practice board when it is open, else the game."""
        p = self.ctrl.practice.now
        return p["board"] if p else self.ctrl.board

    # Tools ----------------------------------------------------------------
    def see_board(self):
        c = self.ctrl
        with c.lock:
            p = c.practice.now
            if p:
                b = p["board"].copy()
                self.remember(p["start"], b.move_stack)
                self.remember(b)
                return (f"The practice board is on his screen. {p['source']}. Goal: {p['goal']}\nHe has {'White' if p['me'] else 'Black'}, against Stockfish.\n{describe(b)}\n"
                        f"Moves so far: {p['start'].variation_san(b.move_stack) if b.move_stack else 'none'}\n{p['note']}").strip()
            if not c.game:
                return "No game has been started yet."
            b, me, st = c.board.copy(stack=False), c.me, c.state()
            f, held, over = c.feedback, c.held(), not c.active()
            for x in c.last_boards:
                self.remember(x)
            self.remember(b)
            self.sans += c.known + st["moves"]
        out = [f"The player is {'White' if me else 'Black'}, against {c.opponent_name()}. " + ("The game is over: " + f"{c.game['result']}, {c.game['reason']}." if over else ""),
               describe(b), "Moves so far: " + (" ".join(st["moves"][-16:]) or "none")]
        if f:
            out.append(f"Player's last move: {f['san']}. " + (f"Mistake: {f['fact']} Better was {c.known[0]}." if f["fact"]
                       else "It was the engine's first choice." if f["best_was"] else "It was fine."))
        if c.link.wanted:
            out.append("They are playing on a physical board. Your marks appear on the web page beside it.")
        if held:
            out.append("PAUSED: the player is choosing between taking the move back and playing on.")
        if not over:
            for side in (b.turn, not b.turn):
                t = b.copy(stack=False)
                if side != t.turn:
                    if b.is_check():
                        continue
                    t.push(chess.Move.null())
                who = "The player" if side == me else "The opponent"
                mates = cl.mates_in_one(t)
                wins = sorted(((cl.capture_gain(t, m), m) for m in t.generate_legal_captures()), key=lambda x: -x[0])
                wins = [f"{t.san(m)} (wins about {g})" for g, m in wins if g > 0][:4]
                self.sans += [t.san(m) for m in mates] + [w.split()[0] for w in wins]
                soon = "now" if side == b.turn else "if given a free move"
                if mates:
                    out.append(f"{who} can checkmate {soon}: {', '.join(t.san(m) for m in mates)}.")
                out.append(f"{who} can win material {soon}: {', '.join(wins) or 'nothing'}.")
        return "\n".join(x for x in out if x)

    def analyse(self, moves="", fen=""):
        try:
            with self.ctrl.lock:
                b = chess.Board(fen) if fen else self.board().copy(stack=False)
        except ValueError:
            raise ToolError("That FEN is not valid.")
        if not b.is_valid():
            raise ToolError("That position is not legal.")
        for s in moves.replace(",", " ").split():
            try:
                m = b.parse_san(s)
            except ValueError:
                raise ToolError(f"{s} is not legal here. {describe(b)}")
            self.remember(b, [m])
            b.push(m)
        if b.is_game_over():
            return f"The game is over in this position: {b.outcome().termination.name.lower()}."
        out = [describe(b)]
        for l in self.ctrl.engine.lines(b, 3):
            self.remember(b, l["pv"])
            out.append(f"{b.san(l['move'])}: {pov(l['cp'], b, self.me())}. Line: {b.variation_san(l['pv'])}")
        return "\n".join(out)

    def player_stats(self):
        p = self.ctrl.store.progress()
        done = [g for g in p["games"] if g["result"] in ("1-0", "0-1", "1/2-1/2")]
        won = sum(g["result"] == ("1-0" if g["color"] == "white" else "0-1") for g in done)
        rows = [f"- {t['label']}: {t['recent']} per game in the last 5, {t['before'] if t['before'] is not None else 'no data'} in the 5 before"
                for t in p["themes"] if t["recent"] is not None]
        return (f"Last {len(done)} finished games: {won} won, {sum(g['result'] == '1/2-1/2' for g in done)} drawn.\n"
                + "".join(f"- Against {opp.name(r['opponent'], r['level'], self.ctrl.llm.model)}: {r['won']} won, {r['drawn']} drawn, {r['lost']} lost.\n" for r in p["rivals"])
                + ("\n".join(rows) or "No game of five or more moves is finished, so there are no rates yet.")
                + f"\nSuggested focus: {p['focus_label']}.\nPractice: {p['due']} due today, {p['waiting']} scheduled, {p['fixed']} retired.")

    def viewing(self, mistake):
        """The mistake he has open in a game review."""
        m = self.ctrl.store.one("SELECT * FROM mistakes WHERE id=?", mistake)
        if not m:
            return "The mistake on his screen is no longer in the record."
        s, b = self.ctrl.shown(m), chess.Board(m["fen"])
        self.remember(b, [chess.Move.from_uci(m["played"])])
        line = b.copy(stack=False)
        for san in re.sub(r"\d+\.+", " ", s["better_line"]).split():
            try:
                move = line.parse_san(san)
            except ValueError:
                break
            self.remember(line, [move])
            line.push(move)
        self.remember(line)
        return (f"Game {m['game_id']}, move {s['move_no']}, mistake {m['id']}.\n{describe(b)}\nHe played {s['played_san']}. {m['fact']}\n"
                f"The review shows {s['better_san']} as the better move, with the line {s['better_line']}. " + (f"It tells him: {m['why']}" if m["why"] else "")
                + "\nTo analyse this position, give its FEN. mark_board draws on the live game or the practice board.")

    def moves_so_far(self):
        """The game as a list of moves, with what each of the player's cost him."""
        g = self.ctrl.game
        rows = self.ctrl.store.rows("SELECT * FROM moves WHERE game_id=? AND undone=0 ORDER BY ply", g["id"])
        return ", ".join(m["san"] + (f" (cost {m['win_drop']:.0f}, {m['seconds'] or 0:.0f} s)" if m["by_player"] else "") for m in rows) or "none"

    # Practice board --------------------------------------------------------
    def practise(self, act, *a, **kw):
        try:
            act(*a, **kw)
        except (Refused, ValueError) as e:
            raise ToolError(str(e))
        return self.see_board()

    def show_position(self, goal, mistake=0, game=0, ply=0, fen="", mate_in=0):
        c, p = self.ctrl, self.ctrl.practice
        if c.active() and not self.in_review and not p.now:
            raise ToolError("He is in the middle of a game. The practice board opens in reviews and between games.")
        if mistake:
            m = c.store.one("SELECT * FROM mistakes WHERE id=?", mistake)
            if not m:
                raise ToolError(f"There is no mistake {mistake}.")
            game, ply = m["game_id"], m["ply"]
        if game:
            def act():
                board, me = p.recorded(game, ply)
                p.open(goal, board, f"Game {game}, move {board.fullmove_number}", me, mate_in, game, ply)
            return self.practise(act)
        try:
            board = chess.Board(fen)
        except ValueError:
            raise ToolError("Give a mistake, a game and ply, or a valid FEN.")
        return self.practise(p.open, goal, board, "Made-up position", None, mate_in)

    def play_moves(self, moves):
        return self.practise(self.ctrl.practice.watch, moves)

    def step_back(self, to_start=False):
        return self.practise(self.ctrl.practice.back, to_start)

    def save_moment(self, ply, kind, title, text, line, goal="", mate_in=0):
        try:
            better = study.save(self.ctrl, self.studying, ply, kind, title, text, line, goal, mate_in)
        except ValueError as e:
            raise ToolError(f"Not saved. {e}")
        return f"Saved, with {better} as the move to show."

    def query_history(self, sql):
        """Read anything in the record. Moves and positions in the answer count as shown to the coach."""
        try:
            names, rows, more = self.ctrl.store.read(sql)
        except sqlite3.Error as e:
            raise ToolError(f"{e}. Only a single SELECT on games, moves, mistakes and tries is possible, and it must finish in {READ_SECONDS} seconds.")
        lines = ["\t".join(names)] + ["\t".join("" if v is None else str(v) for v in r) for r in rows]
        text = "\n".join(lines)
        if len(text) > ANSWER_MAX:
            text, more = text[:ANSWER_MAX].rsplit("\n", 1)[0], True
        self.sans += SAN.findall(text)
        for fen in FEN.findall(text)[:40]:
            try:
                self.remember(chess.Board(fen))
            except ValueError:
                pass
        return text + ("\n(cut short: narrow the query, or count and group instead)" if more else "") if rows else "No rows."

    def find_mistakes(self, theme="", limit=5):
        if theme and theme not in cl.THEMES:
            raise ToolError("theme must be one of: " + ", ".join(cl.THEMES))
        q = "SELECT m.*, g.started FROM mistakes m JOIN games g ON g.id=m.game_id WHERE kind<>'opponent' {} ORDER BY m.id DESC LIMIT ?"
        n = max(1, min(int(limit), 10))
        rows = self.ctrl.store.rows(q.format("AND theme=?"), theme, n) if theme else self.ctrl.store.rows(q.format(""), n)
        out = []
        for r in rows:
            b, played, best = chess.Board(r["fen"]), chess.Move.from_uci(r["played"]), chess.Move.from_uci(r["best"])
            self.remember(b, [played])
            self.remember(b, [best])
            out.append(f"- {r['started'][:10]}, game {r['game_id']}, move {b.fullmove_number}: played {b.san(played)}, better {b.san(best)}. "
                       f"{cl.THEMES[r['theme']]}. {r['fact']} FEN: {r['fen']}")
        return "\n".join(out) or "None recorded."

    def mark_board(self, marks):
        c, clean = self.ctrl, []
        with c.lock:
            for m in marks[:12]:
                shape, colour = m.get("shape"), m.get("colour", "blue")
                if shape not in ("circle", "shade", "arrow") or colour not in ("red", "green", "blue"):
                    raise ToolError("shape is circle, shade or arrow. colour is red, green or blue.")
                try:
                    sq = chess.parse_square(m.get("square", ""))
                    to = chess.parse_square(m["to"]) if shape == "arrow" else None
                except (ValueError, KeyError):
                    raise ToolError("Squares look like e4. An arrow needs both square and to.")
                p, name = self.board().piece_at(sq), m["square"]
                real = f"{'white' if p.color else 'black'} {chess.piece_name(p.piece_type)}" if p else "empty"
                if shape == "circle" and p and not m.get("piece"):
                    raise ToolError(f"Say which piece you mean when you circle one. {name} holds a {real}.")
                if m.get("piece") and m["piece"].strip().lower() != real:
                    raise ToolError(f"{name} is not a {m['piece']}. It is {real}. Nothing was drawn.")
                clean.append({"shape": shape, "square": name, "colour": colour, **({"to": m["to"]} if to is not None else {})})
            c.set_marks(clean)
        return f"{len(clean)} marks are on the board. They clear at the next move." if clean else "Marks cleared."

    # Notes ----------------------------------------------------------------
    def digest(self):
        return hashlib.sha256(self.notes_path.read_bytes()).hexdigest()

    def notes_edited(self):
        """The player's own edits to the notes file, once."""
        if self.digest() == self.seen_notes:
            return None
        self.seen_notes = self.digest()
        return self.notes_path.read_text()[:NOTES_MAX]

    def update_notes(self, notes):
        if len(notes) > NOTES_MAX:
            raise ToolError(f"Too long: {len(notes)} characters, the limit is {NOTES_MAX}. Merge or drop older points.")
        if not notes.strip():
            raise ToolError("The notes cannot be empty.")
        edited = self.notes_edited()
        if edited is not None:
            raise ToolError("The player edited the notes since you last saw them. Merge with this version and save again:\n" + edited)
        self.notes_path.with_suffix(".bak").write_text(self.notes_path.read_text())
        new = self.notes_path.with_suffix(".new")  # swap files, so this works even if the old one has another owner
        new.write_text(notes.strip() + "\n")
        new.replace(self.notes_path)
        self.seen_notes = self.digest()
        return "Saved."
