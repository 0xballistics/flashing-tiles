"""Local web server. Listens on this computer only."""
import asyncio
import hmac
import json
import os
import secrets
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .agent import Coach
from .budget import Budget
from .engine import Engine
from .game import Controller, Rejected
from .physical import Refused
from .llm import LLM
from .opponents import Maia, Opponents, Stockfish, name
from .store import Store

ROOT = Path(__file__).resolve().parent
HOME = ROOT.parent


def load_env(path=HOME / ".env"):
    if path.exists():
        for line in path.read_text().splitlines():
            k, eq, v = line.partition("=")
            if eq and not k.lstrip().startswith("#") and v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


class NewGame(BaseModel):
    color: str = "white"
    opponent: str = "maia"
    level: str = ""
    handicap: str = "none"


class Move(BaseModel):
    uci: str = Field(max_length=5)
    rev: int = 0


class Seen(BaseModel):
    """What a physical board sees: 64 characters from a1, b1 to h8, each '.', 'w' or 'b'."""
    squares: str = Field(pattern=r"^[.wb]{64}$")
    sure: list[float] | None = Field(None, min_length=64, max_length=64)
    rev: int
    pressed: bool = False
    done: bool = False
    failed: str = Field("", max_length=200)


class Piece(BaseModel):
    piece: str = Field(pattern="^[qrbn]$")


class Level(BaseModel):
    level: int = Field(1, ge=1, le=3)


class Question(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    game: int | None = None      # in a review: the game, and the moment on screen
    mistake: int | None = None


class Try(BaseModel):
    uci: str = Field(max_length=5)
    id: int


class Back(BaseModel):
    start: bool = False


class Choice(BaseModel):
    strong: bool


def create_app(ctrl, coach, token):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # A form on another site cannot send this content type without a preflight, which is never granted.
        if request.method == "POST" and request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"detail": "JSON only."}, 415)
        r = await call_next(request)
        r.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; "
                                                "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        r.headers["Cache-Control"] = "no-cache"
        return r

    @app.exception_handler(Refused)
    async def rejected(_, e):
        return JSONResponse({"detail": str(e)}, 409)

    @app.get("/api/state")
    def state():
        return ctrl.state()

    @app.post("/api/new")
    def new(g: NewGame):
        ctrl.new(**g.model_dump())
        return ctrl.state()

    async def follow(request, make):
        """Server-sent events: the latest `make()` whenever something changed, and a sign of life every five seconds."""
        loop, changed = asyncio.get_running_loop(), asyncio.Event()

        def tell():
            loop.call_soon_threadsafe(changed.set)
        ctrl.listeners.add(tell)
        last = None
        try:
            while not await request.is_disconnected():
                changed.clear()
                data = await asyncio.to_thread(make)
                if data != last:
                    last = data
                    yield f"data: {json.dumps(data)}\n\n"
                else:
                    yield ": still here\n\n"
                try:
                    await asyncio.wait_for(changed.wait(), 5)
                except TimeoutError:
                    pass
        finally:
            ctrl.listeners.discard(tell)

    # For the web page. It shows the game and may play while no physical board is in use.
    @app.get("/api/events")
    async def events(request: Request, after: int = 0):
        return StreamingResponse(follow(request, lambda: {"state": ctrl.state(), "coach": coach.state(after)}), media_type="text/event-stream")

    @app.post("/api/move")
    def move(m: Move):
        ctrl.play_on_screen(m.uci, m.rev)
        return ctrl.state()

    @app.post("/api/playon")
    def play_on():
        ctrl.play_on()
        return ctrl.state()

    @app.post("/api/promotion")
    def promotion(p: Piece):
        ctrl.link.promote(p.piece)
        return ctrl.state()

    @app.post("/api/board/retry")
    def retry():
        ctrl.link.retry()
        return ctrl.state()

    @app.post("/api/board/release")
    def release():
        ctrl.link.release()
        return ctrl.state()

    # For a physical board. It needs the token, and it never sends moves, only what it sees.
    def board_only(authorization: str = Header("")):
        if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, "Wrong or missing board token.")

    @app.get("/api/board/events", dependencies=[Depends(board_only)])
    async def board_events(request: Request, name: str = "Board", can: str = ""):
        ctrl.link.attach(name, [c for c in can.split(",") if c in ("moves_pieces",)])

        async def stream():
            try:
                async for chunk in follow(request, ctrl.link.orders):
                    yield chunk
            finally:
                ctrl.link.detach()
        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/api/board/seen", dependencies=[Depends(board_only)])
    def seen(s: Seen):
        ctrl.link.look(s.squares, s.sure, s.rev, s.pressed, s.done, s.failed)
        return ctrl.link.orders()

    @app.post("/api/takeback")
    def takeback():
        ctrl.take_back()
        return ctrl.state()

    @app.post("/api/resign")
    def resign():
        ctrl.resign()
        return ctrl.state()

    @app.post("/api/hint")
    def hint(h: Level):
        return ctrl.hint(h.level)

    @app.post("/api/coach")
    def talk(q: Question):
        if not coach.on:
            raise Rejected("Add an API key to .env to talk to the coach.")
        if not coach.budget.ok():
            raise Rejected("The monthly spending limit is reached. Raise MONTHLY_LIMIT_USD in .env to go on.")
        coach.ask(q.text.strip(), q.mistake, q.game)
        return {}

    @app.post("/api/coach/model")
    def coach_model(c: Choice):
        coach.use_strong(c.strong)
        return {}

    @app.get("/api/progress")
    def progress():
        p = ctrl.store.progress()
        for row in p["rivals"] + p["games"]:
            row["name"] = name(row["opponent"], row["level"], ctrl.llm.model)
        return p

    @app.get("/api/review/{gid}")
    def review(gid: int):
        return ctrl.review(gid)

    @app.post("/api/study/{gid}")
    def study(gid: int):
        coach.study(gid)
        return {}

    # The practice board: a position to play out, apart from the real game.
    @app.post("/api/practice/open/{mid}")
    def practice_open(mid: int):
        ctrl.practice.open_mistake(mid)
        return ctrl.state()

    @app.post("/api/practice/move")
    def practice_move(m: Try):
        ctrl.practice.play(m.uci, m.id)
        return ctrl.state()

    @app.post("/api/practice/back")
    def practice_back(b: Back):
        ctrl.practice.back(b.start)
        return ctrl.state()

    @app.post("/api/practice/close")
    def practice_close():
        ctrl.practice.close()
        return ctrl.state()

    @app.post("/api/explain/{mid}")
    def explain(mid: int):
        return ctrl.explain(mid)

    @app.get("/api/exercise")
    def exercise(early: bool = False, skip: int = 0):
        return {"exercise": ctrl.exercise(early, skip)}

    @app.post("/api/exercise/{mid}")
    def attempt(mid: int, m: Move):
        return ctrl.attempt(mid, m.uci)

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    app.mount("/", StaticFiles(directory=ROOT / "static"))
    return app


def board_token(data):
    """The password a physical board uses. Made once and kept next to the database."""
    path = data / "board-token"
    if not path.exists():
        path.touch(mode=0o600)
        path.write_text(secrets.token_urlsafe(24))
    return path.read_text().strip()


def main():
    import uvicorn
    load_env()
    port = int(os.environ.get("PORT") or 8000)
    data = Path(os.environ.get("COACH_DATA") or HOME / "data").resolve()
    data.mkdir(parents=True, exist_ok=True)
    shut = [p for p in (data, *data.rglob("*")) if not os.access(p, os.R_OK | (os.W_OK | os.X_OK if p.is_dir() else os.W_OK))]
    if shut:
        raise SystemExit(f"\n  Cannot use {shut[0].relative_to(data.parent)}: it belongs to another user than the folder {data.name}/.\n"
                         f"  In chess-coach/, run: sudo chown -R $(id -u):$(id -g) data\n")
    old = HOME / "coach.db"
    if old.exists() and not (data / "coach.db").exists():  # the first version kept it here
        old.rename(data / "coach.db")
    store = Store(data / "coach.db")
    budget, engine = Budget(store), Engine()
    llm = LLM(budget)
    opponents = Opponents(llm, Maia(data), Stockfish(engine.path))
    ctrl = Controller(engine, store, opponents)
    coach = Coach(ctrl, data, budget)
    print(f"\n  Chess coach: http://localhost:{port}")
    print(f"  Coach: {coach.model if coach.on else 'off (no API key in .env)'}")
    print(f"  Maia: {opponents.maia.status}\n", flush=True)
    ctrl.go()
    try:
        uvicorn.run(create_app(ctrl, coach, board_token(data)), host=os.environ.get("HOST") or "127.0.0.1", port=port,
                    log_level="warning", timeout_graceful_shutdown=2)
    finally:
        opponents.close()
        engine.close()
