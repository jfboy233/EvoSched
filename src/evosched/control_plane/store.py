import base64
import binascii
import json
import logging
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from evosched.control_plane.events import EventSink, SQLiteEventSink
from evosched.plugins.scheduler import FirstFitScheduler, Scheduler
from evosched.sdk.models import (
    ACTIVE,
    TERMINAL,
    ExecutionSpec,
    FileRecord,
    ImageCreate,
    ImageRecord,
    JobCreate,
    JobRecord,
    JobStatus,
    LogChunk,
    NodeRecord,
    NodeReport,
    PlacementDecision,
    StatusUpdate,
)

log = logging.getLogger(__name__)


class StoreError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def new_id() -> str:
    return uuid.uuid4().hex


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def decode(value):
    return json.loads(value)


class Store:
    """Single source of truth. Each placement and release is a SQLite transaction."""

    def __init__(
        self,
        path: Path,
        offline_after: float = 15,
        scheduler: Scheduler | None = None,
        event_sink: EventSink | None = None,
    ):
        self.path = path
        self.offline_after = offline_after
        self.scheduler = scheduler or FirstFitScheduler()
        self.event_sink = event_sink or SQLiteEventSink()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS nodes(
                    id TEXT PRIMARY KEY, report TEXT NOT NULL, last_seen REAL NOT NULL,
                    offline_marked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS images(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, reference TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL, created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS files(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL, created_at REAL NOT NULL, job_id TEXT,
                    UNIQUE(job_id, name)
                );
                CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY, spec TEXT NOT NULL, image_reference TEXT NOT NULL,
                    status TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    node_id TEXT, allocation_id TEXT UNIQUE, gpu_uuids TEXT NOT NULL DEFAULT '[]',
                    exit_code INTEGER, error TEXT, queue_reason TEXT
                );
                CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at);
                CREATE TABLE IF NOT EXISTS logs(
                    job_id TEXT NOT NULL, offset INTEGER NOT NULL, data BLOB NOT NULL,
                    PRIMARY KEY(job_id, offset)
                );
            """)
            self.event_sink.initialize(conn)
            # Early development databases may predate this field.
            if "offline_marked" not in {r["name"] for r in conn.execute("PRAGMA table_info(nodes)")}:
                conn.execute("ALTER TABLE nodes ADD COLUMN offline_marked INTEGER NOT NULL DEFAULT 0")

    @contextmanager
    def connect(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def event(self, conn, kind: str, *, job_id=None, node_id=None, allocation_id=None, payload=None):
        self.event_sink.publish(
            conn, kind, job_id=job_id, node_id=node_id, allocation_id=allocation_id, payload=payload
        )

    def images(self):
        with self.connect() as conn:
            return [ImageRecord(**dict(r)) for r in conn.execute("SELECT * FROM images ORDER BY created_at")]

    def add_image(self, image: ImageCreate):
        record = ImageRecord(**image.model_dump(), id=new_id(), created_at=time.time())
        with self.connect(True) as conn:
            try:
                conn.execute(
                    "INSERT INTO images VALUES(:id,:name,:reference,:description,:created_at)",
                    record.model_dump(),
                )
            except sqlite3.IntegrityError as exc:
                raise StoreError(409, "Image reference already exists") from exc
        return record

    def files(self, job_id: str | None = None):
        with self.connect() as conn:
            return [
                FileRecord(**dict(r))
                for r in conn.execute(
                    "SELECT * FROM files WHERE job_id IS ? ORDER BY created_at,name", (job_id,)
                )
            ]

    def file(self, file_id: str):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
            if not row:
                raise StoreError(404, "File not found")
            return FileRecord(**dict(row))

    def add_file(self, record: FileRecord, node_id: str | None = None, allocation_id: str | None = None):
        with self.connect(True) as conn:
            if record.job_id:
                self._assigned(conn, record.job_id, node_id, allocation_id)
                prev = conn.execute(
                    "SELECT * FROM files WHERE job_id=? AND name=?", (record.job_id, record.name)
                ).fetchone()
                if prev:
                    if prev["sha256"] != record.sha256:
                        raise StoreError(409, "Output path already published with different content")
                    return FileRecord(**dict(prev))
                row = conn.execute("SELECT status FROM jobs WHERE id=?", (record.job_id,)).fetchone()
                if row["status"] in TERMINAL:
                    raise StoreError(409, "Task already completed")
            conn.execute(
                "INSERT INTO files VALUES(:id,:name,:size_bytes,:sha256,:created_at,:job_id)",
                record.model_dump(),
            )
        return record

    def submit(self, spec: JobCreate):
        now, job_id = time.time(), new_id()
        with self.connect(True) as conn:
            image = conn.execute("SELECT * FROM images WHERE id=?", (spec.image_id,)).fetchone()
            if not image:
                raise StoreError(404, "Image not found")
            for file_id in spec.input_file_ids:
                if not conn.execute("SELECT 1 FROM files WHERE id=?", (file_id,)).fetchone():
                    raise StoreError(404, f"Input file not found: {file_id}")
            conn.execute(
                """INSERT INTO jobs(id,spec,image_reference,status,created_at,updated_at)
                            VALUES(?,?,?,?,?,?)""",
                (job_id, spec.model_dump_json(), image["reference"], JobStatus.QUEUED, now, now),
            )
            self.event(conn, "job.submitted", job_id=job_id, payload=spec.model_dump(mode="json"))
            self._schedule(conn)
            return self._job(conn, job_id)

    def _record(self, conn, row):
        data = dict(row)
        spec = decode(data.pop("spec"))
        data["gpu_uuids"] = decode(data["gpu_uuids"])
        if data["node_id"]:
            node = conn.execute("SELECT last_seen FROM nodes WHERE id=?", (data["node_id"],)).fetchone()
            data["node_online"] = bool(node and time.time() - node["last_seen"] <= self.offline_after)
        return JobRecord(**spec, **data)

    def _job(self, conn, job_id):
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise StoreError(404, "Job not found")
        return self._record(conn, row)

    def job(self, job_id):
        with self.connect() as conn:
            return self._job(conn, job_id)

    def jobs(self):
        with self.connect() as conn:
            return [
                self._record(conn, row)
                for row in conn.execute("SELECT * FROM jobs ORDER BY created_at DESC,id")
            ]

    def report(self, report: NodeReport):
        now = time.time()
        with self.connect(True) as conn:
            self._mark_offline(conn)
            prev = conn.execute("SELECT * FROM nodes WHERE id=?", (report.node_id,)).fetchone()
            known = self._nodes(conn)
            own = known.get(report.node_id)
            if (
                own
                and own.executor != report.executor
                and (own.reserved_cpu_cores > 0 or own.reserved_gpu_uuids)
            ):
                raise StoreError(409, "Cannot change executor while assignments exist")
            incoming = {g.uuid for g in report.resources.gpus}
            for other in known.values():
                if other.node_id != report.node_id and (
                    incoming.intersection(other.reserved_gpu_uuids)
                    or (other.online and incoming.intersection(g.uuid for g in other.resources.gpus))
                ):
                    raise StoreError(409, f"GPU UUID already registered or reserved by {other.node_id}")
            if prev is None or now - prev["last_seen"] > self.offline_after:
                self.event(conn, "node.online", node_id=report.node_id, payload={"executor": report.executor})
            elif NodeReport.model_validate_json(prev["report"]).ready != report.ready:
                self.event(
                    conn,
                    "node.ready" if report.ready else "node.unready",
                    node_id=report.node_id,
                    payload={"error": report.error},
                )
            conn.execute(
                """INSERT INTO nodes(id,report,last_seen) VALUES(?,?,?)
                            ON CONFLICT(id) DO UPDATE SET report=excluded.report,
                            last_seen=excluded.last_seen,offline_marked=0""",
                (report.node_id, report.model_dump_json(), now),
            )
            self._schedule(conn)
            return self._nodes(conn)[report.node_id]

    def _nodes(self, conn):
        now = time.time()
        nodes = {}
        allocations: dict[str, list[JobRecord]] = {}
        for row in conn.execute("SELECT * FROM jobs WHERE status IN (?,?,?)", ACTIVE):
            job = self._record(conn, row)
            allocations.setdefault(job.node_id, []).append(job)
        for row in conn.execute("SELECT * FROM nodes ORDER BY id"):
            report = NodeReport.model_validate_json(row["report"])
            reserved = allocations.get(report.node_id, [])
            nodes[report.node_id] = NodeRecord(
                **report.model_dump(),
                last_seen=row["last_seen"],
                online=now - row["last_seen"] <= self.offline_after,
                reserved_cpu_cores=sum(j.resources.cpu_cores for j in reserved),
                reserved_memory_mib=sum(j.resources.memory_mib for j in reserved),
                pending_memory_mib=sum(
                    j.resources.memory_mib for j in reserved if j.status != JobStatus.RUNNING
                ),
                reserved_gpu_uuids=[g for j in reserved for g in j.gpu_uuids],
            )
        return nodes

    def nodes(self):
        with self.connect() as conn:
            return list(self._nodes(conn).values())

    def _schedule(self, conn):
        self._mark_offline(conn)
        # FIFO scan: a blocked task does not block smaller independent tasks.
        pending = conn.execute(
            "SELECT * FROM jobs WHERE status=? ORDER BY created_at,id", (JobStatus.QUEUED,)
        ).fetchall()
        for row in pending:
            job = self._record(conn, row)
            nodes = self._nodes(conn)
            try:
                decision = PlacementDecision.model_validate(self.scheduler.plan(job, list(nodes.values())))
            except Exception:
                log.exception("Scheduler plugin failed to plan job %s", job.id)
                decision = PlacementDecision(
                    reason="Scheduler plugin error", policy=type(self.scheduler).__name__
                )
            if decision.node_id is not None:
                node = nodes.get(decision.node_id)
                # Never trust a research policy to enforce the resource invariants.
                allowed = {g.uuid for g in node.resources.gpus if g.allocatable} if node else set()
                if node:
                    allowed -= set(node.reserved_gpu_uuids)
                if (
                    not node
                    or not node.online
                    or not node.ready
                    or node.executor != job.executor
                    or len(set(decision.gpu_uuids)) != job.resources.gpu_count
                    or len(decision.gpu_uuids) != job.resources.gpu_count
                    or not set(decision.gpu_uuids) <= allowed
                    or node.reserved_cpu_cores + job.resources.cpu_cores
                    > node.resources.cpu_total_cores + 1e-8
                    or job.resources.memory_mib
                    > min(
                        node.resources.memory_available_mib - node.pending_memory_mib,
                        node.resources.memory_total_mib - node.reserved_memory_mib,
                    )
                ):
                    decision = decision.model_copy(
                        update={
                            "node_id": None,
                            "gpu_uuids": [],
                            "reason": "Policy proposed invalid allocation",
                        }
                    )
            trace = {
                **decision.model_dump(mode="json"),
                "request": job.resources.model_dump(),
                "resource_snapshot": [n.model_dump(mode="json") for n in nodes.values()],
            }
            if not decision.node_id:
                if row["queue_reason"] != decision.reason:
                    conn.execute(
                        "UPDATE jobs SET queue_reason=?,updated_at=? WHERE id=?",
                        (decision.reason, time.time(), job.id),
                    )
                    self.event(conn, "scheduler.waiting", job_id=job.id, payload=trace)
                continue
            alloc_id = new_id()
            conn.execute(
                """UPDATE jobs SET status=?,node_id=?,allocation_id=?,gpu_uuids=?,
                            queue_reason=NULL,updated_at=? WHERE id=?""",
                (
                    JobStatus.SCHEDULED,
                    decision.node_id,
                    alloc_id,
                    encode(decision.gpu_uuids),
                    time.time(),
                    job.id,
                ),
            )
            self.event(
                conn,
                "scheduler.allocated",
                job_id=job.id,
                node_id=decision.node_id,
                allocation_id=alloc_id,
                payload=trace,
            )

    def _mark_offline(self, conn):
        expired = conn.execute(
            "SELECT id FROM nodes WHERE last_seen<? AND offline_marked=0", (time.time() - self.offline_after,)
        ).fetchall()
        for node in expired:
            conn.execute("UPDATE nodes SET offline_marked=1 WHERE id=?", (node["id"],))
            self.event(
                conn,
                "node.offline",
                node_id=node["id"],
                payload={"reason": "Heartbeat expired; active allocations are retained"},
            )

    def schedule(self):
        with self.connect(True) as conn:
            self._schedule(conn)

    def assignments(self, node_id):
        with self.connect(True) as conn:
            node = self._nodes(conn).get(node_id)
            if not node or not node.online:
                raise StoreError(409, "Node must send a fresh heartbeat")
            self._schedule(conn)
            out = []
            for row in conn.execute(
                "SELECT * FROM jobs WHERE node_id=? AND status IN (?,?,?) ORDER BY created_at",
                (node_id, *ACTIVE),
            ):
                job = self._record(conn, row)
                inputs = [
                    FileRecord(**dict(conn.execute("SELECT * FROM files WHERE id=?", (i,)).fetchone()))
                    for i in job.input_file_ids
                ]
                out.append(
                    ExecutionSpec(
                        job_id=job.id,
                        allocation_id=job.allocation_id,
                        node_id=node_id,
                        image=job.image_reference,
                        command=job.command,
                        resources=job.resources,
                        gpu_uuids=job.gpu_uuids,
                        inputs=inputs,
                        executor=job.executor,
                        status=job.status,
                    )
                )
            return out

    def _assigned(self, conn, job_id, node_id, allocation_id):
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise StoreError(404, "Job not found")
        if not row["allocation_id"] or node_id != row["node_id"] or allocation_id != row["allocation_id"]:
            raise StoreError(409, "Allocation does not belong to this node")
        return row

    def update(self, job_id, update: StatusUpdate):
        rank = {JobStatus.SCHEDULED: 1, JobStatus.PREPARING: 2, JobStatus.RUNNING: 3}
        with self.connect(True) as conn:
            row = self._assigned(conn, job_id, update.node_id, update.allocation_id)
            if row["status"] in TERMINAL:
                if row["status"] == update.status and row["exit_code"] == update.exit_code:
                    return self._record(conn, row)
                raise StoreError(409, "Terminal state is immutable")
            if update.status == row["status"] or (
                update.status not in TERMINAL and rank[update.status] < rank[row["status"]]
            ):
                return self._record(conn, row)
            conn.execute(
                "UPDATE jobs SET status=?,updated_at=?,exit_code=?,error=? WHERE id=?",
                (update.status, time.time(), update.exit_code, update.error, job_id),
            )
            self.event(
                conn,
                f"job.{update.status}",
                job_id=job_id,
                node_id=update.node_id,
                allocation_id=update.allocation_id,
                payload=update.model_dump(mode="json"),
            )
            if update.status in TERMINAL:
                self.event(
                    conn,
                    "scheduler.released",
                    job_id=job_id,
                    node_id=update.node_id,
                    allocation_id=update.allocation_id,
                    payload={"gpu_uuids": decode(row["gpu_uuids"])},
                )
                self._schedule(conn)
            return self._job(conn, job_id)

    def append_log(self, job_id, chunk: LogChunk):
        try:
            data = base64.b64decode(chunk.data, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise StoreError(400, "Invalid log data") from exc
        with self.connect(True) as conn:
            self._assigned(conn, job_id, chunk.node_id, chunk.allocation_id)
            next_offset = conn.execute(
                "SELECT COALESCE(MAX(offset+length(data)),0) FROM logs WHERE job_id=?", (job_id,)
            ).fetchone()[0]
            if chunk.offset < next_offset:
                overlap = min(len(data), next_offset - chunk.offset)
                prior = b"".join(
                    row["data"][max(0, chunk.offset - row["offset"]) :]
                    for row in conn.execute(
                        "SELECT offset,data FROM logs WHERE job_id=? AND offset+length(data)>? "
                        "ORDER BY offset",
                        (job_id, chunk.offset),
                    )
                )[:overlap]
                if prior != data[:overlap]:
                    raise StoreError(409, "Log offset conflict")
                data = data[overlap:]
                if not data:
                    return next_offset
                conn.execute("INSERT INTO logs VALUES(?,?,?)", (job_id, next_offset, data))
                return next_offset + len(data)
            if chunk.offset != next_offset:
                raise StoreError(409, "Log offset gap")
            conn.execute("INSERT INTO logs VALUES(?,?,?)", (job_id, chunk.offset, data))
            return next_offset + len(data)

    def log_bytes(self, job_id):
        with self.connect() as conn:
            self._job(conn, job_id)
            return b"".join(
                r["data"]
                for r in conn.execute("SELECT data FROM logs WHERE job_id=? ORDER BY offset", (job_id,))
            )

    def events(self, job_id: str | None = None, limit=200):
        with self.connect() as conn:
            return self.event_sink.query(conn, job_id, limit)
