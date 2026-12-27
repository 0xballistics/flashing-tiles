# Chess coach

Play chess in your browser with a coach you can talk to. Stockfish checks every move, and your mistakes come back as practice.

## Start with Docker

Everything is included in the image, so Docker is all you need.

1. `cp .env.example .env`, then put an OpenRouter or Anthropic API key in it.
2. `docker compose up --build -d`, then open http://localhost:8000.

The first start downloads Maia's model (about 21 MB). After changing `.env`, run `docker compose up -d` again. Without a key you can still play Maia and Stockfish, but the coach is off.

Your games, the conversation and the coach's notes are in `data/`, next to this file. Git ignores that folder. To back them up, stop the app and copy it.

An older version kept them in a Docker volume. To move them, run this once, after updating and before starting:

```
docker compose stop
docker compose cp coach:/data/. data/
```

## Start without Docker

1. Install Python 3.10 or newer and Stockfish: `sudo apt install stockfish python3-venv`, or `brew install stockfish`.
2. Run `./start.sh`, then open http://localhost:8000.

## Opponents

| Opponent | Levels | Cost |
|---|---|---|
| Maia (default, 600) | 600 to 2600 in steps of 100, on the Lichess blitz scale | Free |
| Stockfish | Gentle and Steady (not rated), about 1350, 1600, 2000, full strength | Free |
| Language model | Three teaching levels, or playing its best | Your monthly budget |

If an opponent fails in the middle of a game, Stockfish plays that move and the screen says so.

## Physical board

The server holds the only true position. The web page and a physical board are both clients of it.

- A physical board never sends moves. It sends the 64 squares it sees, each empty, white or black. The server works out which legal move that is, or says which squares are wrong.
- While a physical board is in use, the web page does not accept moves. It shows the game, the coach's marks and the wrong squares. If the board drops out, the game waits until it returns, or until you choose to play on the screen.
- The server tells the arm what the board should look like, not how to get there. Replies, castling, taking back and setting up a new game all work the same way.
- The arm moves only after something you did: the board's button, or a button on the web page.

### Try it with the simulated board

With Docker: `docker compose --profile sim up -d`. Without: `.venv/bin/python -m robot.sim` in a second terminal. Then open http://localhost:8001 beside the web page. You can move any piece anywhere and make the arm and camera fail on purpose. To stop it: `docker compose stop sim`.

### Connecting real hardware

`robot/driver.py` does all the talking. A real arm and camera need an object with two methods, `look()` and `move(piece, src, dst)`, and a call to `press()` for the button. `robot/sim.py` is a complete example. The board's password is in `data/board-token`.

`robot/camera.py` does the reading for `look()`: give it a photo of the printed A3 board and it returns the 64 squares and how sure it is of each. Teach it once, with a photo of the empty board (`learn_board`) and one of the starting position (`learn_pieces`), then `save` the colours. So far it has only been tested on computer-made photos. It is not connected to a camera yet.

| Call | Purpose |
|---|---|
| `GET /api/state` | The whole game. `rev` is the revision |
| `GET /api/events` | The same, pushed on every change, for the web page |
| `POST /api/move` | `{uci, rev}` from the web page |
| `GET /api/board/events` | Orders for a physical board. Staying connected is what "connected" means |
| `POST /api/board/seen` | `{squares, sure, rev, pressed, done, failed}` from a physical board |

Anything sent about an older revision is refused.

## The coach

- Sonnet sits beside you during a game, and a button in the chat switches to Opus. Reviews, and the study after each game, always use Opus.
- You can write to it during a review. It knows which moment is on your screen.
- After each game, Opus studies every move beside Stockfish's best lines. It picks the moments for the review: mistakes, better moves you missed, and what your opponent was up to. Stockfish and the record check each one before it is saved. This runs beside the chat. Older games have a button for it.
- "Play it", or asking the coach to show you, opens a practice board where you play the position against Stockfish. The coach sees your moves and can step back or play a line for you to watch. These moves are kept apart from your games.
- The conversation runs on the Claude Agent SDK, which saves it, resumes it after a restart, and shortens it when it gets long.
- It keeps notes about you in `data/coach/CLAUDE.md`, up to 20,000 characters. When they are full, it has to merge or drop something. You can edit that file, and the coach will notice.
- What it is told to do is in `coach/rules.md`, in plain words. `watch.md` and `study.md` do the same for the other two jobs. Edit them, then run `docker compose restart coach`.
- The coach reads every move. To save money, set `WATCH=on` in `.env`: a small model (Haiku) then reads the quiet moves and wakes the coach when something may be worth a word. Mistakes and your messages still go straight to the coach, and it learns the quiet moves the next time it looks.
- Each game is a new conversation. It starts with the coach's notes and your last messages, which keeps the cost of a move from growing with every game.
- It can read the record of every game you have played, so it can find patterns over any span. It has read access only.
- Unasked messages that name a move or piece position the app cannot confirm are not shown.
- It can see the board, analyse with Stockfish, query the game history, read your statistics, look up your mistakes, run the practice board, mark the board and update its notes. Nothing else. It has no shell, web or file access.
- A review shows what the game cost. The models, the length of the notes and the number of messages carried over are settings in `.env`.
- To start over, stop the app and delete `data/coach`.

## What does what

| Part | Job |
|---|---|
| `coach/agent.py` | Connects the Agent SDK to the chat panel. |
| `coach/rules.md` | The coach's instructions |
| `coach/explain.py`, `explain.md` | Picks the move a mistake is best learned from, among Stockfish's good moves, and explains it |
| `coach/practice.py` | The practice board |
| `coach/study.py`, `study.md` | The study of a finished game |
| `coach/tools.py` | The coach's tools |
| `coach/game.py` | Owns the position. Only legal moves get through |
| `coach/physical.py` | What the board should show against what it sees |
| `robot/` | The board's side: arm planner, driver, camera reader and simulator |
| `coach/engine.py`, `chesslogic.py` | Stockfish, mistake labels and hints |
| `coach/opponents.py` | Maia, Stockfish levels, and the list of choices |
| `coach/llm.py` | A language model as opponent, and the check on what models claim |
| `coach/budget.py` | Monthly spending limit |
| `coach/store.py` | Database, practice schedule and progress |

## Limits

- The app checks the moves and piece positions the coach names. If one cannot be confirmed after a second try, the message is shown with a warning. It cannot check general advice.
- Monthly spending is OpenRouter's own figure for the key. The cost of a game, and the total with an Anthropic key, are worked out from the price list in `coach/budget.py`.
- Maia's ratings are Lichess blitz ratings, which differ from Chess.com or over-the-board ones. Gentle, Steady and Sharp only cap how much is given away per move (3, 1.5 or 0.5 pawns).
- The camera sees colours, not piece types. If two pieces of the same colour are swapped by hand, nothing notices.
- Forks, pins and other tactics count as "Other mistake" for now.
- The server only accepts connections from this computer.

## Tests

`pip install pytest httpx`, then `python -m pytest`. They run the real Agent SDK against a stand-in model, so no key is needed. `tests/test_page.py` also needs `pip install playwright && playwright install chromium`, and is skipped without it. To include the test of the real Maia engine, set `MAIA_CHECKPOINT` to `data/maia/maia3-5m.pt`.

## Licence

The board is [Chessground](https://github.com/lichess-org/chessground) from Lichess, licensed GPL-3.0, and so is this app. [Maia-3](https://github.com/CSSLab/maia3) is AGPL-3.0 and runs as a separate program.
