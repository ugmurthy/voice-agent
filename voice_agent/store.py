import json
import sqlite3
from datetime import datetime, timezone
from uuid import uuid4


def uid():
    return str(uuid4())


def now():
    return datetime.now(timezone.utc).isoformat()


class Store:
    """Single-user ledger. Each command and finalized turn commit in one transaction."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS commands (
                id TEXT PRIMARY KEY, payload TEXT NOT NULL, task TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS turns (
                id TEXT PRIMARY KEY, role TEXT, text TEXT, created TEXT);
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT UNIQUE,
                kind TEXT NOT NULL, data TEXT NOT NULL, created TEXT NOT NULL);
        """)
        if not self.get("conversationId"):
            self.set("conversationId", uid())
            self.set("sessionId", uid())
        # Never dispatch a queued command on restart: the crash may have happened after writing.
        for row in self.db.execute("SELECT id, task FROM commands").fetchall():
            task = json.loads(row["task"])
            if task["status"] in {"recorded", "running", "resolving", "stopping"}:
                task.update(
                    status="unknown", note="Application restarted. Inspect before recovery."
                )
                self.save_task(task)

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (key, json.dumps(value)))

    def turn(self, ident, role, text):
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO turns VALUES (?,?,?,?)", (ident, role, text, now())
            )

    def event(self, kind, data, source=None):
        with self.db:
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO events(source,kind,data,created) VALUES (?,?,?,?)",
                (source, kind, json.dumps(data), now()),
            )
        return cursor.rowcount > 0

    def command(self, ident):
        row = self.db.execute("SELECT * FROM commands WHERE id=?", (ident,)).fetchone()
        return dict(row) if row else None

    def record(self, ident, payload, task):
        with self.db:
            self.db.execute(
                "INSERT INTO commands VALUES (?,?,?)", (ident, payload, json.dumps(task))
            )
            self.db.execute(
                "INSERT OR IGNORE INTO turns VALUES (?,?,?,?)", (ident, "user", task["goal"], now())
            )
            self.db.execute(
                "INSERT INTO events(kind,data,created) VALUES (?,?,?)",
                ("command.recorded", json.dumps({"commandId": ident}), now()),
            )

    def save_task(self, task):
        with self.db:
            self.db.execute(
                "UPDATE commands SET task=? WHERE id=?", (json.dumps(task), task["commandId"])
            )

    def record_control(self, key, payload, receipt, task, message, event):
        with self.db:
            self.db.execute(
                "INSERT INTO state VALUES (?,?)",
                (key, json.dumps({"payload": payload, "receipt": receipt})),
            )
            self.db.execute(
                "UPDATE commands SET task=? WHERE id=?", (json.dumps(task), task["commandId"])
            )
            if message:
                self.db.execute(
                    "INSERT OR IGNORE INTO turns VALUES (?,?,?,?)", (key, "user", message, now())
                )
            self.db.execute(
                "INSERT INTO events(kind,data,created) VALUES (?,?,?)",
                ("control.recorded", json.dumps(event), now()),
            )

    def tasks(self):
        return [
            json.loads(row[0])
            for row in self.db.execute("SELECT task FROM commands ORDER BY rowid DESC LIMIT 30")
        ]

    def turns(self):
        rows = self.db.execute("SELECT * FROM turns ORDER BY rowid DESC LIMIT 80").fetchall()
        return [dict(row) for row in reversed(rows)]

    def events(self, after=0):
        return [
            {**dict(row), "data": json.loads(row["data"])}
            for row in self.db.execute(
                "SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT 200", (after,)
            )
        ]

    def cursor(self):
        return self.db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]

    def close(self):
        self.db.close()
