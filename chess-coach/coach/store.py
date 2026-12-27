"""SQLite storage: games, moves, mistakes. This is the coach's long-term memory."""
import datetime as dt
import sqlite3
import threading
import time
from pathlib import Path

from .chesslogic import NAMED, THEMES

GAPS = [1, 3, 7, 21]
READ_SECONDS, READ_ROWS = 3, 400
SCHEMA = """
CREATE TABLE IF NOT EXISTS games(id INTEGER PRIMARY KEY, started TEXT, ended TEXT, color TEXT, mode TEXT,
  level TEXT, handicap TEXT, start_fen TEXT, result TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS moves(id INTEGER PRIMARY KEY, game_id INTEGER, ply INTEGER, fen_before TEXT, uci TEXT,
  san TEXT, by_player INTEGER, win_drop REAL, seconds REAL, undone INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS mistakes(id INTEGER PRIMARY KEY, game_id INTEGER, ply INTEGER, fen TEXT, played TEXT,
  best TEXT, best_line TEXT, fact TEXT, win_drop REAL, theme TEXT, severity TEXT, phase TEXT, undone INTEGER DEFAULT 0,
  step INTEGER DEFAULT 0, due TEXT, retired INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0, passes INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS tries(id INTEGER PRIMARY KEY, at TEXT, game_id INTEGER, ply INTEGER, fen TEXT, goal TEXT, moves TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS chat(id INTEGER PRIMARY KEY, at TEXT, who TEXT, text TEXT, doubt TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS spend(id INTEGER PRIMARY KEY, at TEXT, who TEXT, usd REAL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


def today():
    return dt.date.today()


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.lock, self.path = threading.RLock(), path
        if "opponent" not in [c["name"] for c in self.rows("PRAGMA table_info(games)")]:
            self.run("ALTER TABLE games ADD COLUMN opponent TEXT")
        if "why" not in [c["name"] for c in self.rows("PRAGMA table_info(mistakes)")]:
            for name in ("teach", "teach_line", "why"):  # the move to learn from, and the reason, once they have been worked out
                self.run(f"ALTER TABLE mistakes ADD COLUMN {name} TEXT")
        if "kind" not in [c["name"] for c in self.rows("PRAGMA table_info(mistakes)")]:
            for column in ("kind TEXT DEFAULT 'mistake'", "title TEXT", "goal TEXT", "mate_in INTEGER DEFAULT 0"):  # moments from the study of a game
                self.run(f"ALTER TABLE mistakes ADD COLUMN {column}")
            self.run("ALTER TABLE games ADD COLUMN studied TEXT")
        if "game_id" not in [c["name"] for c in self.rows("PRAGMA table_info(spend)")]:
            self.run("ALTER TABLE spend ADD COLUMN game_id INTEGER")

    def rows(self, sql, *a):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, a).fetchall()]

    def read(self, sql):
        """Run a SELECT written by the coach: read-only, only the chess tables, and stopped if it takes too long."""
        allowed = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE)

        def permit(action, table, *_):
            ok = action in allowed or action == sqlite3.SQLITE_READ and table in ("games", "moves", "mistakes", "tries")
            return sqlite3.SQLITE_OK if ok else sqlite3.SQLITE_DENY
        db = sqlite3.connect(f"{Path(self.path).resolve().as_uri()}?mode=ro", uri=True)
        try:
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)
            db.set_authorizer(permit)
            end = time.monotonic() + READ_SECONDS
            db.set_progress_handler(lambda: time.monotonic() > end, 10_000)
            c = db.execute(sql)
            rows = c.fetchmany(READ_ROWS + 1)
            return [d[0] for d in c.description or []], rows[:READ_ROWS], len(rows) > READ_ROWS
        finally:
            db.close()

    def run(self, sql, *a):
        with self.lock:
            return self.db.execute(sql, a).lastrowid

    def one(self, sql, *a):
        r = self.rows(sql, *a)
        return r[0] if r else None

    def insert(self, table, **kw):
        cols = ",".join(kw)
        marks = ",".join("?" * len(kw))
        return self.run(f"INSERT INTO {table}({cols}) VALUES({marks})", *kw.values())

    def get(self, key):
        r = self.one("SELECT value FROM meta WHERE key=?", key)
        return r["value"] if r else None

    def put(self, key, value):
        self.run("INSERT OR REPLACE INTO meta VALUES(?,?)", key, value)

    def add_mistake(self, **kw):
        return self.insert("mistakes", due=(today() + dt.timedelta(days=GAPS[0])).isoformat(), **kw)

    # Practice -------------------------------------------------------------
    def due_count(self):
        return self.one("SELECT count(*) n FROM mistakes WHERE retired=0 AND due<=?", today().isoformat())["n"]

    def next_exercise(self, early=False, skip=0):
        q = "SELECT * FROM mistakes WHERE retired=0 AND id<>? {} ORDER BY due, win_drop DESC LIMIT 1"
        if early:
            return self.one(q.format("AND due>?"), skip, today().isoformat())
        return self.one(q.format("AND due<=?"), skip, today().isoformat())

    def grade(self, mid, passed):
        """Move the exercise along its schedule. Early practice never advances it."""
        m = self.one("SELECT * FROM mistakes WHERE id=?", mid)
        if m["retired"] or m["due"] > today().isoformat():
            return m["due"]
        step = m["step"] + 1 if passed else 0
        retired = int(step >= len(GAPS))
        due = (today() + dt.timedelta(days=GAPS[min(step, len(GAPS) - 1)])).isoformat()
        self.run("UPDATE mistakes SET step=?,due=?,retired=?,attempts=attempts+1,passes=passes+? WHERE id=?",
                 step, due, retired, int(passed), mid)
        return None if retired else due

    # Profile --------------------------------------------------------------
    def progress(self):
        """Mistakes per finished game, last five games against the five before."""
        games = self.rows("""SELECT g.*, (SELECT count(*) FROM moves m WHERE m.game_id=g.id AND by_player=1 AND undone=0) n,
          (SELECT sum(usd) FROM spend s WHERE s.game_id=g.id) cost
          FROM games g WHERE ended IS NOT NULL ORDER BY g.id DESC""")
        counted = [g for g in games if g["n"] >= 5]

        def rate(group, theme):
            if not group:
                return None
            ids = ",".join(str(g["id"]) for g in group)
            n = self.one(f"SELECT count(*) n FROM mistakes WHERE theme=? AND game_id IN ({ids})", theme)["n"]
            return round(n / len(group), 2)

        themes = [{"theme": t, "label": THEMES[t], "recent": rate(counted[:5], t), "before": rate(counted[5:10], t)}
                  for t in THEMES]
        named = [t for t in themes if t["theme"] in NAMED and t["recent"]]
        focus = max(named, key=lambda t: t["recent"])["theme"] if named else "hung_piece"
        rivals = {}
        for g in games:
            if g["result"] not in ("1-0", "0-1", "1/2-1/2"):
                continue
            r = rivals.setdefault((g["opponent"], g["level"] if g["opponent"] else ""), {"won": 0, "drawn": 0, "lost": 0})
            won = g["result"] == ("1-0" if g["color"] == "white" else "0-1")
            r["drawn" if g["result"] == "1/2-1/2" else "won" if won else "lost"] += 1
        rivals = [{"opponent": o, "level": lv, **r} for (o, lv), r in rivals.items()]
        return {"games": games[:20], "rivals": rivals, "counted": len(counted), "themes": themes, "focus": focus,
                "focus_label": THEMES[focus], "due": self.due_count(),
                "fixed": self.one("SELECT count(*) n FROM mistakes WHERE retired=1 AND kind<>'opponent'")["n"],
                "waiting": self.one("SELECT count(*) n FROM mistakes WHERE retired=0")["n"]}
