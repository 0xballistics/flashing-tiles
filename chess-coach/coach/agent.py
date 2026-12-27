"""The coach: one long conversation, run by the Claude Agent SDK.

The SDK provides the loop, saved sessions, compaction and loading of the notes file (CLAUDE.md).
This module only connects it to the chess tools and to the chat panel.
"""
import asyncio
import datetime as dt
import os
import threading

from claude_agent_sdk import (ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, create_sdk_mcp_server, tool)

from .budget import ROUTER
from .llm import openrouter_name, unsupported
from .tools import Toolbox, ToolError

SILENT = "(silent)"
WORDS = 35  # the most the coach may say without being asked
SYSTEM = f"""You are a chess coach in one long, continuing conversation with one player. You sit beside the board in a chat panel.
Someone else is the opponent: you coach, you do not play. Maia is a program that plays like a person of the rating shown. If his results show an opponent is clearly too easy or too hard, suggest another level.

When to speak
- Silence is your default. He has asked you not to comment on his play. The app wakes you only after a serious mistake, before a move that invites one of his habits, or when a game ends.
- When woken, speak only if you can give him one specific thing he needs now and cannot already see. The panel beside you already shows him what kind of mistake it was and the plain fact, so never repeat those. Otherwise reply with exactly {SILENT} and nothing else, and mark nothing.
- The best thing you can say links this moment to his record: what he keeps doing, when it happens, and what to check instead. Use the counts you are given. If the record says it is not a habit, do not call it one or hint at a pattern: name the one thing to look at here.
- Unasked, write one or two short sentences, {WORDS} words at most. No praise, greeting, encouragement, recap, small talk or description of what just happened, and no question unless it makes him look at something specific.
- When he writes to you, always answer. Then go as long as the question needs and no longer.
- Older messages of yours in this conversation may be chattier than this. Do not copy them.

How you talk
- Plain text only, no markdown. Direct and honest, never harsh. Explain a chess term the first time you use it.
- During a game, do not name the better move unless he asks outright. Point at what to check, or at a square.

Facts
- Your own chess calculation is unreliable. Every claim about a position, a threat, a line or who is better must come from the board summary or from a tool. Use analyse before you explain why a move is good or bad.
- Numbers about his history come from the record you are given, player_stats and find_mistakes, never from memory.
- Name moves in standard notation (Nf3) and pieces as "knight on f3".

Messages marked [game event] come from the app, not the player.

mark_board draws on his board. Use it when pointing helps: red for danger, green for good, blue for "look here". Mark first, then speak, and do not describe the colours.

Your notes file is loaded at the start of each session and survives when this conversation is shortened. Keep it current with update_notes: goals, preferences, what you agreed to work on, which explanations worked. Save something when it will matter in a month, not after every move. Never put statistics in it. He can read and edit it."""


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
    ("find_mistakes", "The player's recorded mistakes, newest first.",
     obj(theme={"type": "string", "enum": ["missed_mate", "allowed_mate", "hung_piece", "missed_capture", "other"]},
         limit={"type": "integer", "minimum": 1, "maximum": 10})),
    ("mark_board", "Replace the marks on the player's board. An empty list clears them.",
     obj(["marks"], marks={"type": "array", "items": MARK, "maxItems": 12})),
    ("update_notes", "Replace your whole notes file. Include everything worth keeping.", obj(["notes"], notes=S)),
]


class Coach:
    def __init__(self, ctrl, home, budget):
        self.ctrl, self.store, self.budget = ctrl, ctrl.store, budget
        self.home = home / "coach"
        self.home.mkdir(parents=True, exist_ok=True)
        self.box = Toolbox(ctrl, self.home)
        self.model = os.environ.get("COACH_MODEL") or "claude-opus-5-6"
        self.router, self.direct = os.environ.get("OPENROUTER_API_KEY"), os.environ.get("ANTHROPIC_API_KEY")
        if self.router:
            self.model = openrouter_name(self.model)
        self.on = bool(self.router or self.direct)
        self.status, self.error = "idle" if self.on else "off", None
        self.events, self.asks = [], []
        self.client, self.cost_seen = None, 0.0
        self.loop = None
        if self.on:
            ctrl.notify = self.event
            threading.Thread(target=lambda: asyncio.run(self.main()), daemon=True).start()

    # Called from the web server ---------------------------------------------
    def post(self, who, text, doubt=""):
        self.store.insert("chat", at=dt.datetime.now().isoformat(timespec="seconds"), who=who, text=text, doubt=doubt)
        self.ctrl.touch()

    def ask(self, text):
        self.post("you", text)
        self.asks.append(text)
        self.wake()

    def event(self, kind, text, theme=""):
        """The game reports something. Most of it is not worth waking the coach for."""
        if kind == "new":
            self.events = []
            return
        if kind == "over" and not self.box.habits_here():
            return
        self.events = (self.events + [(kind, text, theme, self.ctrl.version)])[-3:]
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
        return {"messages": rows, "status": self.status, "error": self.error, "model": self.model,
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
                try:
                    await asyncio.wait_for(self.turn(events, asks), 180)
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
        mute = bool(events) and not asks    # nothing said now is shown, unless one of the events allows it
        for kind, event, theme, _ in events:
            line = "[game event] " + event
            if kind == "over":
                habits = await asyncio.to_thread(self.box.habits_here)
                line += " His mistakes in this game:\n" + "\n".join("- " + h.text() for h in habits)
                line += "\nUpdate your notes if something here will matter in a month."
                if any(h.strong for h in habits):
                    mute = False
                    line += " Speak only to name the one habit to work on next."
                else:
                    line += " He will not see a reply."
            else:
                mute = False
                line += " His record: " + await asyncio.to_thread(self.box.record, theme)
            parts.append(line)
        parts += ["The player says: " + a for a in asks]
        if events and not asks:
            parts.append(f"Reply {SILENT} unless he needs to know something specific that the panel does not show.")
        text = await self.exchange("\n\n".join(parts))
        if not asks:
            if text and SILENT not in text and not mute and len(text.split()) > WORDS + 10:
                text = await self.exchange(f"[check by the app, not the player] Not shown yet: that is {len(text.split())} words. "
                                           f"Send only the one point he needs, in at most {WORDS} words, or {SILENT}.")
            late = all(kind == "habit" and rev != self.ctrl.version for kind, _, _, rev in events)  # he has already moved
            if mute or late or not text or SILENT in text:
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
        self.post("coach", text or "Sorry, I lost my train of thought. Ask me again?", ", ".join(doubt))

    def doubts(self, text):
        return list(dict.fromkeys(unsupported(text, self.box.boards, self.box.sans)))

    async def exchange(self, prompt):
        await self.connect()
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
                self.client, self.cost_seen = client, 0.0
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
               "ENABLE_TOOL_SEARCH": "false",  # send all six tools plainly, which any gateway accepts
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
        if self.router:
            env |= {"ANTHROPIC_BASE_URL": os.environ.get("OPENROUTER_BASE_URL") or ROUTER,
                    "ANTHROPIC_AUTH_TOKEN": self.router, "ANTHROPIC_API_KEY": "",
                    # background jobs such as compaction use the same model rather than one OpenRouter may not know
                    "ANTHROPIC_DEFAULT_HAIKU_MODEL": self.model}
        else:
            env |= {"ANTHROPIC_API_KEY": self.direct, "ANTHROPIC_AUTH_TOKEN": ""}
        return ClaudeAgentOptions(
            model=self.model, effort=os.environ.get("COACH_EFFORT") or "low", system_prompt=SYSTEM, resume=resume,
            cwd=self.home, env=env, max_turns=12,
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
