"""A pretend wooden board with an arm and a camera, for testing the whole system without hardware.

It is a separate program that talks to the chess server exactly as the real one will. Its page plays the part of
your table: you can put any piece anywhere, legal or not, and make the arm and the camera fail on purpose.
"""
import json
import os
import random
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .driver import Driver
from .planner import SET, START, called, square

HERE = Path(__file__).resolve().parent
VENDOR = HERE.parent / "coach" / "static" / "vendor"


class SimBoard:
    """What is really on the table. The driver only learns about it through look()."""
    def __init__(self, seed=None, pace=0.0):
        self.rng, self.lock, self.pace = random.Random(seed), threading.RLock(), pace
        self.faults = {"grip": 0.0, "slip": 0.0, "blur": 0.0, "misread": 0.0}
        self.pieces, self.moves, self.happened = list(START), 0, []

    def tray(self):
        return SET - Counter(p for p in self.pieces if p != ".")

    def log(self, text):
        self.happened = (self.happened + [text])[-30:]

    def fault(self, kind):
        return self.rng.random() < self.faults[kind]

    # The camera and the arm ----------------------------------------------------
    def look(self):
        with self.lock:
            seen = ["." if p == "." else "w" if p.isupper() else "b" for p in self.pieces]
            sure = [1.0] * 64
            i = self.rng.randrange(64)
            if self.fault("blur"):
                seen[i], sure[i] = self.rng.choice(".wb"), 0.5
                self.log(f"Camera unsure about {square(i)}")
            elif self.fault("misread"):
                seen[i] = self.rng.choice([c for c in ".wb" if c != seen[i]])
                self.log(f"Camera wrong about {square(i)}")
            return "".join(seen), sure

    def move(self, piece, src, dst):
        time.sleep(self.pace)
        with self.lock:
            self.moves += 1
            if src is None:
                held = piece if self.tray()[piece] > 0 else None
            else:
                held = self.pieces[src] if self.pieces[src] != "." else None
            if held is None or self.fault("grip"):
                self.log(f"Arm failed to pick up from {square(src)}")
                return
            if src is not None:
                self.pieces[src] = "."
            if dst is not None and self.fault("slip"):
                near = [i for i in range(64) if i != dst and max(abs(i % 8 - dst % 8), abs(i // 8 - dst // 8)) == 1 and self.pieces[i] == "."]
                if near:
                    dst = self.rng.choice(near)
                    self.log(f"Arm dropped a {called(held)} on {square(dst)}")
            if dst is not None:
                if self.pieces[dst] != ".":
                    self.log(f"Arm knocked over {square(dst)}")
                self.pieces[dst] = held

    # Your hands --------------------------------------------------------------------
    def hand(self, src, dst):
        """Move whatever is on src to dst. Anything already there goes to the tray, and so does a move to None."""
        with self.lock:
            p, self.pieces[src] = self.pieces[src], "."
            if dst is not None and p != ".":
                self.pieces[dst] = p

    def put(self, piece, dst):
        with self.lock:
            if self.tray()[piece] > 0:
                self.pieces[dst] = piece

    def arrange(self, pieces):
        with self.lock:
            self.pieces = list(pieces)


def page(board, driver, port, host):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def send(self, data, kind="application/json", code=200):
            self.send_response(code)
            for k, v in {"content-type": kind, "content-length": str(len(data)), "cache-control": "no-cache",
                         "content-security-policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'"}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def local(self):
            return self.headers.get("host", "").rsplit(":", 1)[0] in ("localhost", "127.0.0.1")

        def do_GET(self):
            files = {"/": HERE / "static" / "index.html", "/sim.js": HERE / "static" / "sim.js",
                     **{f"/vendor/{f.name}": f for f in VENDOR.iterdir()}}
            path = self.path.split("?")[0]
            if not self.local():
                return self.send(b"{}", code=400)
            if path == "/state":
                o = driver.orders
                with board.lock:
                    return self.send(json.dumps({"pieces": "".join(board.pieces), "tray": sorted(board.tray().elements()), "faults": board.faults,
                                                 "log": board.happened[-8:], "status": driver.status if o else driver.status, "online": bool(o),
                                                 "message": o["message"] if o else "", "phase": o["phase"] if o else ""}).encode())
            f = files.get(path)
            if not f:
                return self.send(b"not found", "text/plain", 404)
            self.send(f.read_bytes(), {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css"}.get(f.suffix, "text/plain"))

        def do_POST(self):
            if not self.local() or self.headers.get("content-type") != "application/json":
                return self.send(b"{}", code=400)
            d = json.loads(self.rfile.read(int(self.headers["content-length"])))
            ok = True
            if self.path == "/hand":
                board.hand(int(d["src"]), None if d["dst"] is None else int(d["dst"]))
            elif self.path == "/put":
                board.put(d["piece"], int(d["dst"]))
            elif self.path == "/faults":
                board.faults[d["kind"]] = max(0.0, min(1.0, float(d["chance"])))
            elif self.path == "/arrange" and driver.orders:
                board.arrange(driver.orders["pieces"])
            elif self.path == "/press":
                ok = driver.press()
            self.send(json.dumps({"ok": ok}).encode())
    ThreadingHTTPServer((host, port), H).serve_forever()


def main():
    data = Path(os.environ.get("COACH_DATA") or HERE.parent / "data")
    token, port = os.environ.get("BOARD_TOKEN"), int(os.environ.get("SIM_PORT") or 8001)
    while not token:
        try:
            token = (data / "board-token").read_text().strip()
        except OSError:
            print("  Waiting for the chess server to start", flush=True)
            time.sleep(2)
    board = SimBoard(pace=0.7)
    driver = Driver(board, os.environ.get("COACH_SERVER") or "http://localhost:8000", token, "Simulated robot", say=board.log)
    driver.start()
    print(f"\n  Simulated board: http://localhost:{port}\n", flush=True)
    page(board, driver, port, os.environ.get("HOST") or "127.0.0.1")


if __name__ == "__main__":
    main()
