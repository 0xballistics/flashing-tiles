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
from .tools import Toolbox, ToolError

SILENT = "(silent)"
RULES = Path(__file__).with_name("rules.md")  # everything the coach is told about its job, in plain words


def obj(required=(), **props):
    return {"type": "object", "properties": props, "required": list(required)}


S = {"type": "string"}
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
     "mistakes(id, game_id, ply, fen, played, best, best_line, fact, win_drop, theme: a rough tag, severity, phase, undone, step, due, retired, attempts, passes). "
     "moves holds everything he played, not only the mistakes. At most 400 rows come back, so count and group for long spans.",
     obj(["sql"], sql=S)),
    ("find_mistakes", "The player's recorded mistakes, newest first.",
     obj(theme={"type": "string", "enum": ["missed_mate", "allowed_mate", "hung_piece", "missed_capture", "other"]},
         limit={"type": "integer", "minimum": 1, "maximum": 10})),
    ("mark_board", "Replace the marks on the player's board. An empty list clears them.",
     obj(["marks"], marks={"type": "array", "items": MARK, "maxItems": 12})),
    ("update_notes", "Replace your whole notes file. Include everything worth keeping.", obj(["notes"], notes=S)),
]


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
        self.loop = None
        if self.on:
            ctrl.notify = self.event
            ctrl.notes = lambda: self.box.notes_path.read_text()[:4000]
            threading.Thread(target=lambda: asyncio.run(self.main()), daemon=True).start()

    # Called from the web server ---------------------------------------------
    def post(self, who, text, doubt=""):
        self.store.insert("chat", at=dt.datetime.now().isoformat(timespec="seconds"), who=who, text=text, doubt=doubt)
        self.ctrl.touch()

    def ask(self, text, mistake=None):
        """The player writes. `mistake` is the one on his screen, when he is in a game review."""
        self.post("you", text)
        self.asks.append((text, mistake))
        self.wake()

    def use_strong(self, on):
        self.store.put("play_strong", "1" if on else "")
        self.ctrl.touch()

    def event(self, kind, text):
        """The coach hears about everything. Whether it is worth a word is its own decision."""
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
                "spent": round(self.budget.shown(), 2), "limit": self.budget.limit}

    # The coach's own thread ---------------------------------------------------
    async def main(self):
        self.loop, self.bell = asyncio.get_running_loop(), asyncio.Event()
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
            parts.append("[The player edited your notes. They now read:]\n" + edited)
        parts.append("[Board right now]\n" + await asyncio.to_thread(self.box.see_board))
        parts += ["[game event] " + e for _, e in events]
        viewing = next((m for _, m in reversed(asks) if m), None)
        if viewing:
            parts.append("[On his screen: a game review]\n" + await asyncio.to_thread(self.box.viewing, viewing))
        study = viewing or any(kind == "over" for kind, _ in events) or self.store.get("play_strong")
        self.model = self.strong if study else self.light
        if self.unsent:
            parts.append(f"[from the app] He did not see your last message, because he had already moved: {self.unsent!r}. Say it now only if it still matters.")
            self.unsent = ""
        parts += ["The player says: " + a for a, _ in asks]
        rev = self.ctrl.version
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
        if not asks and self.ctrl.version != rev and self.ctrl.active():
            self.unsent = text  # about a position that is gone; the next move brings another chance
            return
        self.post("coach", text or "Sorry, I lost my train of thought. Ask me again?", ", ".join(doubt))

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
            client = ClaudeSDKClient(self.options(resume))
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

    def options(self, resume):
        env = {"CLAUDE_CONFIG_DIR": str(self.home / "sessions"), "CLAUDE_CODE_OAUTH_TOKEN": "",
               "ENABLE_TOOL_SEARCH": "false",  # send all the tools plainly, which any gateway accepts
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
        if self.router:
            env |= {"ANTHROPIC_BASE_URL": os.environ.get("OPENROUTER_BASE_URL") or ROUTER,
                    "ANTHROPIC_AUTH_TOKEN": self.router, "ANTHROPIC_API_KEY": "",
                    # background jobs such as compaction use the same model rather than one OpenRouter may not know
                    "ANTHROPIC_DEFAULT_HAIKU_MODEL": self.model}
        else:
            env |= {"ANTHROPIC_API_KEY": self.direct, "ANTHROPIC_AUTH_TOKEN": ""}
        return ClaudeAgentOptions(
            model=self.model, effort=os.environ.get("COACH_EFFORT") or "low", system_prompt=RULES.read_text(), resume=resume,
            cwd=self.home, env=env, max_turns=25,
            tools=[],                       # no shell, files or web: only the chess tools below exist
            mcp_servers={"chess": self.server()}, strict_mcp_config=True,
            allowed_tools=[f"mcp__chess__{n}" for n, _, _ in SPECS], permission_mode="dontAsk",
            setting_sources=["project"])    # loads CLAUDE.md, the notes file, from cwd

    def server(self):
        def wrap(name, about, shape):
            fn = getattr(self.box, name)

            @tool(name, about, shape)
            async def run(args):
                try:
                    text, bad = await asyncio.to_thread(fn, **args), False
                except (ToolError, TypeError) as e:
                    text, bad = str(e), True
                return {"content": [{"type": "text", "text": text}], "is_error": bad}
            return run
        return create_sdk_mcp_server("chess", tools=[wrap(*s) for s in SPECS])
