"""Who you can play. Maia and Stockfish run on this computer and cost nothing; the language model uses the monthly budget."""
import importlib.util
import os
import random
import sys
import threading

import chess
import chess.engine

MAIA = {str(n): str(n) for n in range(600, 2601, 100)}
STOCKFISH = {"gentle": "Gentle: makes clear mistakes", "steady": "Steady: makes small mistakes",
             "1350": "About 1350", "1600": "About 1600", "2000": "About 2000", "max": "Full strength"}
MODEL = {"gentle": "Teaching, gentle", "steady": "Teaching, steady", "sharp": "Teaching, sharp", "free": "Plays its best"}
LEVELS = {"maia": MAIA, "stockfish": STOCKFISH, "llm": MODEL}
DEFAULT = {"maia": "600", "stockfish": "gentle", "llm": "gentle"}
GIVEAWAY = {"gentle": 300, "steady": 150, "sharp": 50}  # centipawns the opponent may give away per move

REPO, FILE = "UofTCSSLab/Maia3-5M", "maia3-5m.pt"


def name(opponent, level, model=""):
    if opponent == "maia":
        return f"Maia {level}"
    if opponent == "stockfish":
        return "Stockfish" + {"max": ", full strength"}.get(level, f" {level}")
    return (model.split("/")[-1] or "Language model") if opponent == "llm" else "Earlier opponent"


class Local:
    """A chess engine in its own process, restarted if it dies."""
    def __init__(self):
        self.proc, self.lock = None, threading.Lock()

    def command(self):
        raise NotImplementedError

    def ask(self, board, options, limit):
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.proc is None:
                        self.proc = chess.engine.SimpleEngine.popen_uci(self.command(), timeout=60)
                    self.proc.configure(options)
                    return self.proc.play(board, limit).move
                except (chess.engine.EngineError, chess.engine.EngineTerminatedError, TimeoutError, OSError):
                    self.stop()
                    if attempt == 2:
                        raise

    def stop(self):
        if self.proc:
            try:
                self.proc.close()
            except Exception:
                pass
            self.proc = None


class Maia(Local):
    """Maia-3: predicts the move a human of a given Lichess rating would play."""
    def __init__(self, data):
        super().__init__()
        self.path = data / "maia" / FILE
        if importlib.util.find_spec("maia3") is None:
            self.status = "missing"
        elif self.path.exists():
            self.status = "ready"
            threading.Thread(target=self.warm, daemon=True).start()
        else:
            self.status = "downloading"
            threading.Thread(target=self.download, daemon=True).start()

    def download(self):
        try:
            from huggingface_hub import hf_hub_download
            hf_hub_download(REPO, FILE, local_dir=self.path.parent)  # moved into place only when complete
            self.status = "ready"
            self.warm()
        except Exception as e:
            print(f"  Maia could not be downloaded: {type(e).__name__}: {str(e)[:200]}", flush=True)
            self.status = "failed"

    def warm(self):
        """Load the model now, so the first move of the day is not the slow one."""
        try:
            with self.lock:
                if self.proc is None:
                    self.proc = chess.engine.SimpleEngine.popen_uci(self.command(), timeout=60)
                    self.proc.ping()
        except Exception:
            self.stop()  # move() will try again and report it

    def command(self):
        # Maia samples moves with a fixed seed by default, which would replay the same game after every restart.
        return [sys.executable, "-m", "maia3.uci", "--model", "maia3-5m", "--checkpoint-path", str(self.path),
                "--use-uci-history", "--device", "cpu", "--no-use-amp", "--multipv", "1", "--seed", str(random.randrange(2**31))]

    def move(self, board, level):
        return self.ask(board, {"Elo": int(level)}, chess.engine.Limit(nodes=1))


class Stockfish(Local):
    """Separate from the engine that judges your moves, so its strength limit never affects the coaching."""
    def __init__(self, path):
        super().__init__()
        self.path = path

    def command(self):
        return self.path

    def move(self, board, level):
        options = {"UCI_LimitStrength": False} if level == "max" else {"UCI_LimitStrength": True, "UCI_Elo": int(level)}
        return self.ask(board, options, chess.engine.Limit(time=0.5))


class Opponents:
    def __init__(self, llm, maia, stockfish):
        self.llm, self.maia, self.stockfish = llm, maia, stockfish

    def choices(self):
        """What the new-game screen offers."""
        maia = {"ready": "", "downloading": "downloading, ready in a moment", "failed": "download failed, restart to retry",
                "missing": "not installed, see README"}[self.maia.status]
        return [
            {"id": "maia", "label": "Maia: plays like a person", "why_not": maia, "levels": list(MAIA.items()), "default": DEFAULT["maia"],
             "about": "Free, runs on your computer. Levels are Lichess blitz ratings."},
            {"id": "stockfish", "label": "Stockfish: a chess engine", "why_not": "", "levels": list(STOCKFISH.items()), "default": DEFAULT["stockfish"],
             "about": "Free, runs on your computer. Its mistakes look less human than Maia's."},
            {"id": "llm", "label": f"Language model: {name('llm', '', self.llm.model)}", "why_not": "" if self.llm.on else "needs an API key",
             "levels": list(MODEL.items()), "default": DEFAULT["llm"], "about": "Uses your monthly budget, on top of the coach."}]

    def why_not(self, opponent):
        return next(c["why_not"] for c in self.choices() if c["id"] == opponent)

    def close(self):
        self.maia.stop()
        self.stockfish.stop()
