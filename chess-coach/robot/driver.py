"""Connects a physical board to the chess server. It never decides anything about the game.

The hardware object needs two methods, which is all a real arm and camera have to provide:
  look()                 -> (64 characters '.', 'w', 'b' from a1 to h8, 64 confidences from 0 to 1)
  move(piece, src, dst)  -> pick up at square index src, put down at dst. None means the tray.
Call press() when the player presses the button.
"""
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .planner import START, CannotDo, called, plan, settle, square

ROUNDS = 6


class Driver:
    def __init__(self, hardware, server, token, name="Board", say=print):
        self.hw, self.server, self.token, self.name, self.say = hardware, server, token, name, say
        self.orders, self.belief, self.status = None, START, "Connecting"
        self.new, self.stop = threading.Condition(), False
        self.stream = None

    # Talking to the server ---------------------------------------------------
    def request(self, path, data=None, timeout=20):
        body = None if data is None else json.dumps(data).encode()
        return urllib.request.urlopen(urllib.request.Request(self.server + path, data=body, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}), timeout=timeout)

    def report(self, rev, **what):
        """Send what the board looks like. Returns False if the game has moved on since `rev`."""
        squares, sure = self.hw.look()
        try:
            with self.request("/api/board/seen", {"squares": squares, "sure": sure, "rev": rev, **what}) as r:
                r.read()
            return True
        except urllib.error.HTTPError as e:
            if e.code != 409:
                raise
            return False

    def listen(self):
        query = urllib.parse.urlencode({"name": self.name, "can": "moves_pieces"})
        while not self.stop:
            try:
                self.stream = self.request(f"/api/board/events?{query}")  # a sign of life comes every five seconds
                for line in self.stream:
                    if line.startswith(b"data: "):
                        with self.new:
                            self.orders = json.loads(line[6:])
                            self.new.notify_all()
                    if self.stop:
                        break
            except urllib.error.HTTPError as e:
                self.status = "Wrong board token" if e.code == 401 else "Another board is connected"
            except (OSError, ValueError, AttributeError):  # the last one is what closing a stream mid-read raises
                self.status = "Server not reachable"
            with self.new:
                self.orders = None
            if not self.stop:
                time.sleep(1)

    def start(self):
        threading.Thread(target=self.listen, daemon=True).start()
        threading.Thread(target=self.work, daemon=True).start()

    def close(self):
        self.stop = True
        if self.stream:
            try:
                self.stream.close()
            except Exception:
                pass
        with self.new:
            self.new.notify_all()

    # Following orders ------------------------------------------------------------
    def work(self):
        handled = None
        while not self.stop:
            with self.new:
                self.new.wait_for(lambda: self.stop or (self.orders and self.orders != handled), 1)
                o = self.orders
            if self.stop or not o or o == handled:
                continue
            handled = o
            self.status = o["phase"]
            try:
                if o["phase"] == "arm":
                    self.arrange(o)
                elif o["phase"] == "check":
                    self.report(o["rev"])
                elif o["phase"] in ("your_move", "decide", "opponent", "over"):
                    self.belief = o["pieces"]  # the server has just confirmed that the board matches
            except OSError as e:
                self.say(f"Lost contact: {e}")

    def current(self, rev):
        return self.orders and self.orders["rev"] == rev

    def arrange(self, o):
        """Make the board match, checking with the camera after every piece."""
        rev, step = o["rev"], None
        try:
            for _ in range(ROUNDS):
                self.belief = settle(self.belief, *self.hw.look(), step)
                steps = plan(self.belief, o["pieces"])
                if not steps:
                    break
                for step in steps:
                    if not self.current(rev):
                        return  # the game changed; new orders are waiting
                    piece, src, dst = step
                    self.say(f"{called(piece)}: {square(src)} to {square(dst)}")
                    self.hw.move(piece, src, dst)
                    b = list(self.belief)
                    if src is not None:
                        b[src] = "."
                    if dst is not None:
                        b[dst] = piece
                    self.belief = "".join(b)
                    checked = settle(self.belief, *self.hw.look(), step)
                    if checked != self.belief:
                        self.say("That did not go as planned. Correcting.")
                        self.belief = checked
                        break
            self.report(rev, done=True)
        except CannotDo as e:
            self.report(rev, failed=str(e).rstrip("."))

    def press(self):
        """The player's button."""
        for _ in range(10):
            o = self.orders
            if o and self.report(o["rev"], pressed=True):
                return True
            time.sleep(.1)  # the game had just moved on; the new orders arrive in a moment
        return False
