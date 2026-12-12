import asyncio
import hmac
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from evosched import __version__
from evosched.control_plane.events import EventSink
from evosched.control_plane.storage import FileTooLarge, LocalStorage, StorageBackend
from evosched.control_plane.store import Store, StoreError, new_id
from evosched.plugins.scheduler import Scheduler
from evosched.sdk.models import (
    ExecutionSpec,
    FileRecord,
    ImageCreate,
    ImageRecord,
    JobCreate,
    JobRecord,
    LogChunk,
    NodeRecord,
    NodeReport,
    StatusUpdate,
)

API_PREFIX = "/api/v1"
log = logging.getLogger(__name__)


def token_dependency(token: str | None):
    def verify(authorization: Annotated[str | None, Header()] = None):
        if token and not hmac.compare_digest(authorization or "", f"Bearer {token}"):
            raise HTTPException(
                401, "Invalid or missing bearer token", headers={"WWW-Authenticate": "Bearer"}
            )

    return verify


def valid_name(name: str, allow_path: bool = False) -> str:
    name = name.replace("\\", "/")
    path = PurePosixPath(name)
    if (
        not name
        or len(name) > 512
        or path.is_absolute()
        or ":" in name
        or any(part in ("", ".", "..") for part in name.split("/"))
        or any(ord(char) < 32 or char in '<>"|?*' for char in name)
        or (not allow_path and len(path.parts) != 1)
    ):
        raise HTTPException(400, "Invalid filename")
    return path.as_posix()


def create_app(
    data_dir: str | Path = "data",
    *,
    api_token: str | None = None,
    node_token: str | None = None,
    offline_after: float = 15,
    max_file_bytes: int = 512 * 1024 * 1024,
    scheduler: Scheduler | None = None,
    storage: StorageBackend | None = None,
    event_sink: EventSink | None = None,
    web_dir: str | Path | None = None,
) -> FastAPI:
    root = Path(data_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    blobs = storage or LocalStorage(root / "files")
    store = Store(root / "state.sqlite3", offline_after, scheduler, event_sink)

    @asynccontextmanager
    async def lifespan(_app):
        async def tick():
            while True:
                await asyncio.sleep(2)
                try:
                    await asyncio.to_thread(store.schedule)
                except Exception:
                    log.exception("Periodic scheduling failed")

        task = asyncio.create_task(tick())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(
        title="EvoSched", version=__version__, description="Workload and node control API", lifespan=lifespan
    )
    app.state.store = store
    user = APIRouter(prefix=API_PREFIX, dependencies=[Depends(token_dependency(api_token))])
    agent = APIRouter(prefix=f"{API_PREFIX}/agent", dependencies=[Depends(token_dependency(node_token))])

    @app.exception_handler(StoreError)
    async def store_error(_request, exc: StoreError):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status)

    @app.get(f"{API_PREFIX}/health")
    def health():
        return {"status": "ok", "version": __version__}

    def persist(upload: UploadFile, name: str, job_id=None, node_id=None, allocation_id=None):
        file_id = new_id()
        stored = False
        try:
            info = blobs.put(file_id, upload.file, max_file_bytes)
            stored = True
            record = FileRecord(
                id=file_id,
                name=name,
                size_bytes=info.size_bytes,
                sha256=info.sha256,
                created_at=time.time(),
                job_id=job_id,
            )
            saved = store.add_file(record, node_id, allocation_id)
            if saved.id != file_id:
                blobs.delete(file_id)
            return saved
        except FileTooLarge as exc:
            raise HTTPException(413, str(exc)) from exc
        except BaseException:
            if stored:
                blobs.delete(file_id)
            raise
        finally:
            upload.file.close()

    def download(record: FileRecord):
        try:
            source = blobs.open(record.id)
        except FileNotFoundError as exc:
            raise HTTPException(404, "Stored contents not found") from exc

        def chunks():
            with source:
                while chunk := source.read(1024 * 1024):
                    yield chunk

        filename = quote(PurePosixPath(record.name).name)
        return StreamingResponse(
            chunks(),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                "Content-Length": str(record.size_bytes),
            },
        )

    @user.get("/images", response_model=list[ImageRecord])
    def list_images():
        return store.images()

    @user.post("/images", response_model=ImageRecord, status_code=201)
    def add_image(image: ImageCreate):
        return store.add_image(image)

    @user.get("/files", response_model=list[FileRecord])
    def list_files():
        return store.files()

    @user.post("/files", response_model=FileRecord, status_code=201)
    def add_file(file: Annotated[UploadFile, File()]):
        return persist(file, valid_name(file.filename or ""))

    @user.get("/files/{file_id}")
    def get_file(file_id: str):
        return download(store.file(file_id))

    @user.get("/nodes", response_model=list[NodeRecord])
    def list_nodes():
        return store.nodes()

    @user.get("/jobs", response_model=list[JobRecord])
    def list_jobs():
        return store.jobs()

    @user.post("/jobs", response_model=JobRecord, status_code=201)
    def submit(spec: JobCreate):
        return store.submit(spec)

    @user.get("/jobs/{job_id}", response_model=JobRecord)
    def get_job(job_id: str):
        return store.job(job_id)

    @user.get("/jobs/{job_id}/logs", response_class=PlainTextResponse)
    def get_logs(job_id: str):
        return PlainTextResponse(store.log_bytes(job_id).decode("utf-8", errors="replace"))

    @user.get("/jobs/{job_id}/outputs", response_model=list[FileRecord])
    def get_outputs(job_id: str):
        store.job(job_id)
        return store.files(job_id)

    @user.get("/jobs/{job_id}/events")
    def get_job_events(job_id: str, limit: int = 200):
        store.job(job_id)
        return store.events(job_id, min(1000, max(1, limit)))

    @user.get("/events")
    def get_events(limit: int = 200):
        return store.events(limit=min(1000, max(1, limit)))

    @agent.post("/heartbeat", response_model=NodeRecord)
    def heartbeat(report: NodeReport):
        return store.report(report)

    @agent.get("/nodes/{node_id}/assignments", response_model=list[ExecutionSpec])
    def assignments(node_id: str):
        return store.assignments(node_id)

    @agent.post("/jobs/{job_id}/status", response_model=JobRecord)
    def update_status(job_id: str, update: StatusUpdate):
        return store.update(job_id, update)

    @agent.post("/jobs/{job_id}/logs")
    def append_log(job_id: str, chunk: LogChunk):
        return {"next_offset": store.append_log(job_id, chunk)}

    @agent.get("/jobs/{job_id}/inputs/{file_id}")
    def get_input(job_id: str, file_id: str, node_id: str, allocation_id: str):
        job = store.job(job_id)
        if (
            not job.allocation_id
            or job.node_id != node_id
            or job.allocation_id != allocation_id
            or file_id not in job.input_file_ids
        ):
            raise HTTPException(403, "Input file is not assigned to this node")
        return download(store.file(file_id))

    @agent.post("/jobs/{job_id}/outputs", response_model=FileRecord, status_code=201)
    def add_output(
        job_id: str,
        file: Annotated[UploadFile, File()],
        node_id: Annotated[str, Form()],
        allocation_id: Annotated[str, Form()],
        name: Annotated[str, Form()],
    ):
        return persist(file, valid_name(name, allow_path=True), job_id, node_id, allocation_id)

    app.include_router(user)
    app.include_router(agent)
    web = Path(web_dir or Path(__file__).resolve().parents[3] / "web" / "dist")
    if (web / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web, html=True), name="web")
    else:

        @app.get("/")
        def no_web():
            return {
                "message": "Web build missing. Run npm ci and npm run build in web/.",
                "api": "/docs",
                "health": f"{API_PREFIX}/health",
            }

    return app
