import json
import sqlite3
import time
from typing import Protocol


class EventSink(Protocol):
    """Append within the state transaction so placement and trace stay consistent."""

    def initialize(self, conn: sqlite3.Connection) -> None: ...
    def publish(
        self,
        conn: sqlite3.Connection,
        kind: str,
        *,
        job_id: str | None = None,
        node_id: str | None = None,
        allocation_id: str | None = None,
        payload: dict | None = None,
    ) -> None: ...
    def query(self, conn: sqlite3.Connection, job_id: str | None, limit: int) -> list[dict]: ...


class SQLiteEventSink:
    def initialize(self, conn):
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, type TEXT NOT NULL,
                job_id TEXT, node_id TEXT, allocation_id TEXT, payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_job ON events(job_id, id);
        """)

    def publish(self, conn, kind, *, job_id=None, node_id=None, allocation_id=None, payload=None):
        conn.execute(
            "INSERT INTO events(at,type,job_id,node_id,allocation_id,payload) VALUES(?,?,?,?,?,?)",
            (
                time.time(),
                kind,
                job_id,
                node_id,
                allocation_id,
                json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":")),
            ),
        )

    def query(self, conn, job_id, limit):
        rows = conn.execute(
            "SELECT * FROM events WHERE (? IS NULL OR job_id=?) ORDER BY id DESC LIMIT ?",
            (job_id, job_id, limit),
        )
        return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]
