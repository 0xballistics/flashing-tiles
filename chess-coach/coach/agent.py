"""The coach: one long conversation, run by the Claude Agent SDK.

The SDK provides the loop, saved sessions, compaction and loading of the notes file (CLAUDE.md).
This module only connects it to the chess tools and to the chat panel. What the coach should do is in rules.md, not here.
"""
import asyncio
import datetime as dt
import os
import re
import threading
from pathlib import Path

from claude_agent_sdk import (ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, create_sdk_mcp_server, tool)

from .budget import ROUTER
from .llm import openrouter_name, unsupported
from .study import scan
from .tools import Toolbox, ToolError

SILENT = "(silent)"
RULES = Path(__file__).with_name("rules.md")  # everything the coach is told about its job, in plain words
STUDY_RULES = Path(__file__).with_name("study.md")


def obj(required=(), **props):
    return {"type": "object", "properties": props, "required": list(required)}


S, N = {"type": "string"}, {"type": "integer"}
MARK = obj(["shape", "square", "colour"], shape={"type": "string", "enum": ["circle", "shade", "arrow"]},
           square={**S, "description": "Such as e4. For an arrow, where it starts."},
           to={**S, "description": "Arrows only: where it ends."},
           colour={"type": "string", "enum": ["red", "green", "blue"]},
           piece={**S, "description": "The piece you believe is there, such as 'white knight'. Required to circle a piece. It is checked."})
SPECS = [
    ("see_board", "The current position with checked facts: threats, loose pieces, the last move's verdict.", obj()),
    ("analyse", "Stockfish's three best lines. Starts from the current position, or from fen, after playing the given moves.",
     obj(moves={**S, "description": "Optional moves to try first, such as 'Nf3 Nc6'."}, fen={**S, "description": "Optional other position."})),
    ("player_stats", "The player's results, mistakes per game by type, trend and practice schedule.", obj()),
    ("query_history", "Run one SQLite SELECT over the complete record of every game ever played here. Tables: "
     "games(id, started, ended, color: the player's side, opponent, level, handicap, start_fen, result, reason); "
     "moves(id, game_id, ply: half-moves from 0, fen_before, uci, san, by_player: 1 player or 0 opponent, win_drop: points of winning chance lost out of 100, "
     "player only, seconds: time he took, player only, undone: 1 if taken back); "
     "mistakes(id, game_id, ply, fen, played, best, best_line, fact, win_drop, theme: a rough tag, severity, phase, undone, step, due, retired, attempts, passes, "
     "kind: mistake, missed or opponent, title, why, teach_line); tries(id, at, game_id, ply, fen, goal, moves, result: what he did on the practice board). "
     "moves holds everything he played, not only the mistakes. At most 400 rows come back, so count and group for long spans.",
     obj(["sql"], sql=S)),
    ("find_mistakes", "The player's recorded mistakes, newest first.",
     obj(theme={"type": "string", "enum": ["missed_mate", "allowed_mate", "hung_piece", "missed_capture", "missed_tactic", "other"]},
         limit={"type": "integer", "minimum": 1, "maximum": 10})),
    ("show_position", "Open the practice board on his screen so he can play a position himself. Stockfish answers his moves and you see each one. "
     "Take the position from a mistake, from a game and ply (the position before that half-move), or set one up with fen to teach an idea.",
     obj(["goal"], goal={**S, "description": "What he should do, such as 'Mate in two. Your move.'"}, mistake=N, game=N, ply=N, fen=S,
         mate_in={**N, "description": "Set it when he should find a forced mate in this many moves. Stockfish checks it."})),
    ("play_moves", "Play moves for both sides on the practice board, one by one, for him to watch.", obj(["moves"], moves={**S, "description": "Such as 'Nxe5 dxe5 Rxe5+'."})),
    ("step_back", "On the practice board, go back to his last decision, or to the start.", obj(to_start={"type": "boolean"})),
    ("mark_board", "Replace the marks on the player's board. An empty list clears them.",
     obj(["marks"], marks={"type": "array", "items": MARK, "maxItems": 12})),
    ("update_notes", "Replace your whole notes file. Include everything worth keeping.", obj(["notes"], notes=S)),
]
SAVE = ("save_moment", "Save one moment of this game for the review. Stockfish and the record check it, and an error says what to change.",
        obj(["ply", "kind", "title", "text", "line"], ply={**N, "description": "The half-move it is about, as numbered in the list."},
            kind={"type": "string", "enum": ["mistake", "missed", "opponent"]}, title=S, text=S,
            line={**S, "description": "The moves to show, from the position before that half-move. For mistake and missed it starts with the better move."},
            goal={**S, "description": "What he should do when he plays it, such as 'Win the rook'."}, mate_in=N))
STUDY = [s for s in SPECS if s[0] in ("analyse", "query_history", "update_notes")] + [SAVE]


def label(model):
    """anthropic/claude-sonnet-5.6 is Sonnet 5.6 on the button."""
    return re.sub(r"(\d)-(\d)", r"\1.\2", model.split("/")[-1].removeprefix("claude-")).replace("-", " ").title()


class Coach:
    def __init__(self, ctrl, home, budget):
        self.ctrl, self.store, self.budget = ctrl, ctrl.store, budget
        self.home = home / "coach"
        self.home.mkdir(parents=True, exist_ok=True)
        self.box = Toolbox(ctrl, self.home)
        self.strong = os.environ.get("COACH_MODEL") or "claude-opus-5-6"    # reviews and studying a finished game
        self.light = os.environ.get("PLAY_MODEL") or "claude-sonnet-5-6"    # during a game, unless the player asks for the strong one
        self.router, self.direct = os.environ.get("OPENROUTER_API_KEY"), os.environ.get("ANTHROPIC_API_KEY")
        if self.router:
            self.strong, self.light = openrouter_name(self.strong), openrouter_name(self.light)
        self.model = self.light
        self.on = bool(self.router or self.direct)
        self.status, self.error, self.seen = "idle" if self.on else "off", None, ""
        self.events, self.asks = [], []
        self.client, self.cost_seen, self.using, self.unsent = None, 0.0, "", ""
        self.loop, self.studying, self.to_study = None, None, []
        if self.on:
            ctrl.notify = self.event
            ctrl.notes = lambda: self.box.notes_path.read_text()[:4000]
            threading.Thread(target=lambda: asyncio.run(self.main()), daemon=True).start()

    # Called from the web server ---------------------------------------------
    def post(self, who, text, doubt=""):
        self.store.insert("chat", at=dt.datetime.now().isoformat(timespec="seconds"), who=who, text=text, doubt=doubt)
        self.ctrl.touch()

    def ask(self, text, mistake=None, game=None):
        """The player writes. In a review, `game` is the game and `mistake` the moment on his screen."""
        self.post("you", text)
        self.asks.append((text, mistake, game))
        self.wake()

    def study(self, game):
        """Queue a finished game for the strong model. It runs beside the conversation, so the coach stays free."""
        if self.on and game != self.studying and game not in self.to_study:
            self.to_study.append(game)
            if self.loop:
                self.loop.call_soon_threadsafe(self.study_bell.set)
            self.ctrl.touch()

    def use_strong(self, on):
        self.store.put("play_strong", "1" if on else "")
        self.ctrl.touch()

    def event(self, kind, text):
        """The coach hears about everything. Whether it is worth a word is its own decision."""
        if kind == "over":
            text += " It is now being studied, and the moments worth showing will appear in its review."
            self.study(self.ctrl.game["id"])
        self.events = (self.events + [(kind, text)])[-6:]
        self.wake()

    def wake(self):
        if self.loop:
            self.loop.call_soon_threadsafe(self.bell.set)

    def set_status(self, status, error=None):
        self.status, self.error = status, error
        self.ctrl.touch()

    def state(self, after=0):
        """The conversation since message number `after`."""
        rows = self.store.rows("SELECT * FROM (SELECT * FROM chat WHERE id>? ORDER BY id DESC LIMIT 100) ORDER BY id", after)
        return {"messages": rows, "status": self.status, "seen": self.seen, "error": self.error,
                "light": label(self.light), "strong": label(self.strong), "use_strong": bool(self.store.get("play_strong")),
                "studying": [g for g in [self.studying, *self.to_study] if g],
                "spent": round(self.budget.shown(), 2), "limit": self.budget.limit}

    # The coach's own thread ---------------------------------------------------
    async def main(self):
        self.study_bell = asyncio.Event()
        self.loop, self.bell = asyncio.get_running_loop(), asyncio.Event()
        studies = asyncio.create_task(self.studies())   # kept in a variable so that it is not collected
        if self.events or self.asks:
            self.bell.set()
        while True:
            await self.bell.wait()
            self.bell.clear()
            while self.events or self.asks:
                events, self.events = self.events, []
                asks, self.asks = self.asks, []
                if not self.budget.ok():
                    self.set_status("budget")
                    continue
                self.set_status("thinking")
                last = self.ctrl.state()["moves"][-1:]
                try:
                    await asyncio.wait_for(self.turn(events, asks), 300)
                    self.seen = "".join(last)
                    self.set_status("idle")
                except Exception as e:  # network, bad key, crashed runtime: the game carries on, the next message reconnects
                    await self.drop()
                    self.set_status("idle", "The coach took too long to answer." if isinstance(e, TimeoutError) else str(e)[:300])

    async def turn(self, events, asks):
        parts = []
        edited = self.box.notes_edited()
        if edited:
            parts.append("[Your notes have changed. They now read:]\n" + edited)
        parts.append("[Board right now]\n" + await asyncio.to_thread(self.box.see_board))
        parts += ["[game event] " + e for _, e in events]
        viewing = next((m for _, m, _ in reversed(asks) if m), None)
        self.box.in_review = any(m or g for _, m, g in asks)
        if viewing:
            parts.append("[On his screen: a game review]\n" + await asyncio.to_thread(self.box.viewing, viewing))
        study = self.box.in_review or self.ctrl.practice.now or self.store.get("play_strong")
        self.model = self.strong if study else self.light
        if self.unsent:
            parts.append(f"[from the app] He did not see your last message, because he had already moved: {self.unsent!r}. Say it now only if it still matters.")
            self.unsent = ""
        parts += ["The player says: " + a for a, _, _ in asks]
        rev = self.moment()
        text = await self.exchange("\n\n".join(parts))
        if not asks and (not text or SILENT in text):
            return
        text = text.replace(SILENT, "").strip()
        doubt = self.doubts(text)
        if doubt:
            fixed = await self.exchange(
                f"[check by the app, not the player] Your message was not shown yet. It mentions {', '.join(doubt)}, which does not match "
                "any position or line you were shown. Check with a tool, then send the corrected message in full. If you meant it as a "
                "general example, send it again and say that it is an example.")
            text = fixed.replace(SILENT, "").strip() or text
            doubt = self.doubts(text)
            if not asks and (doubt or SILENT in fixed):
                return  # unasked and unconfirmed: better to say nothing
        if not asks and self.moment() != rev and (self.ctrl.active() or self.ctrl.practice.now):
            self.unsent = text  # about a position that is gone; the next move brings another chance
            return
        self.post("coach", text or "Sorry, I lost my train of thought. Ask me again?", ", ".join(doubt))

    def moment(self):
        """Changes whenever the board on his screen does."""
        p = self.ctrl.practice.now
        return self.ctrl.version, p and (p["id"], len(p["board"].move_stack))

    async def studies(self):
        while True:
            await self.study_bell.wait()
            self.study_bell.clear()
            while self.to_study:
                self.studying = self.to_study.pop(0)
                self.ctrl.touch()
                try:
                    if self.budget.ok():
                        await asyncio.wait_for(self.study_game(self.studying), 900)
                        self.store.run("UPDATE games SET studied=? WHERE id=?", dt.datetime.now().isoformat(timespec="seconds"), self.studying)
                except Exception as e:  # the review still works from Stockfish alone, and offers to try again
                    self.error = f"Studying the game failed. {str(e)[:200]}"
                self.studying = None
                self.ctrl.touch()

    async def study_game(self, game):
        box = Toolbox(self.ctrl, self.home)
        box.studying = game
        moves = await asyncio.to_thread(scan, self.ctrl, game, box)
        client = ClaudeSDKClient(self.options(None, self.strong, STUDY_RULES, box, STUDY))
        try:
            await client.connect()
            await client.query(moves)
            async for m in client.receive_response():
                if isinstance(m, ResultMessage):
                    self.budget.add("coach", m.total_cost_usd or 0.0)
                    if m.is_error:
                        raise RuntimeError(m.result or m.subtype)
        finally:
            await client.disconnect()

    def doubts(self, text):
        return list(dict.fromkeys(unsupported(text, self.box.boards, self.box.sans)))

    async def exchange(self, prompt):
        await self.connect()
        if self.using != self.model:
            await self.client.set_model(self.model)
            self.using = self.model
        await self.client.query(prompt)
        result = None
        async for m in self.client.receive_response():
            if isinstance(m, ResultMessage):
                result = m
        if result is None:
            raise RuntimeError("The coach stopped unexpectedly.")
        cost = result.total_cost_usd or 0.0  # running total for this connection
        self.budget.add("coach", cost - self.cost_seen)
        self.cost_seen = max(cost, self.cost_seen)
        if result.is_error:
            raise RuntimeError(result.result or "; ".join(result.errors or []) or result.subtype)
        self.store.put("session", result.session_id)
        return (result.result or "").strip()

    async def connect(self):
        if self.client:
            return
        session = self.store.get("session")
        for resume in ([session, None] if session else [None]):
            client = ClaudeSDKClient(self.options(resume, self.model, RULES, self.box, SPECS))
            try:
                await client.connect()
                await client.get_server_info()
                self.client, self.cost_seen, self.using = client, 0.0, self.model
                return
            except Exception:
                try:
                    await client.disconnect()
                except Exception:
                    pass
                if resume is None:
                    raise
                self.store.put("session", "")  # the saved session is unusable: start fresh, the notes file carries over

    async def drop(self):
        client, self.client = self.client, None
        if client:
            try:
                await asyncio.wait_for(client.disconnect(), 10)
            except Exception:
                pass

    def options(self, resume, model, rules, box, specs):
        env = {"CLAUDE_CONFIG_DIR": str(self.home / "sessions"), "CLAUDE_CODE_OAUTH_TOKEN": "",
               "ENABLE_TOOL_SEARCH": "false",  # send all the tools plainly, which any gateway accepts
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
        if self.router:
            env |= {"ANTHROPIC_BASE_URL": os.environ.get("OPENROUTER_BASE_URL") or ROUTER,
                    "ANTHROPIC_AUTH_TOKEN": self.router, "ANTHROPIC_API_KEY": "",
                    # background jobs such as compaction use the same model rather than one OpenRouter may not know
                    "ANTHROPIC_DEFAULT_HAIKU_MODEL": model}
        else:
            env |= {"ANTHROPIC_API_KEY": self.direct, "ANTHROPIC_AUTH_TOKEN": ""}
        return ClaudeAgentOptions(
            model=model, effort=os.environ.get("COACH_EFFORT") or "low", system_prompt=rules.read_text(), resume=resume,
            cwd=self.home, env=env, max_turns=40,
            tools=[],                       # no shell, files or web: only the chess tools below exist
            mcp_servers={"chess": self.server(box, specs)}, strict_mcp_config=True,
            allowed_tools=[f"mcp__chess__{n}" for n, _, _ in specs], permission_mode="dontAsk",
            setting_sources=["project"])    # loads CLAUDE.md, the notes file, from cwd

    def server(self, box, specs):
        def wrap(name, about, shape):
            fn = getattr(box, name)

            @tool(name, about, shape)
            async def run(args):
                try:
                    text, bad = await asyncio.to_thread(fn, **args), False
                except (ToolError, TypeError, ValueError) as e:
                    text, bad = str(e), True
                return {"content": [{"type": "text", "text": text}], "is_error": bad}
            return run
        return create_sdk_mcp_server("chess", tools=[wrap(*s) for s in specs])
