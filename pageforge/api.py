import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, Header, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .access import parse_keys, protect
from .database import Database
from .parser import SUPPORTED
from .queue import Queue, Rejected
from .settings import Settings
from .storage import save
from .worker import Pool, online

WEB = Path(__file__).resolve().parents[1] / "web"


def create_app(settings: Settings | None = None):
    cfg = settings or Settings.from_env()
    if (
        not 0 <= cfg.workers <= 12
        or not 0 < cfg.timeout <= 7200
        or not 0 < cfg.max_bytes <= 200 * 1024 * 1024
    ):
        raise ValueError("invalid capacity or timeout")
    keys = parse_keys(cfg.keys, cfg.host)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(cfg.dsn, cfg.root)
        app.state.queue = Queue(db, cfg.limits)
        worker = Pool(app.state.queue, cfg.storage, cfg.workers, cfg.timeout) if cfg.workers else None
        try:
            if worker:
                worker.start()
            yield
        finally:
            if worker:
                await asyncio.to_thread(worker.close)
            db.close()

    app = FastAPI(title="PageForge", version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)
    protect(app, keys, cfg.max_bytes + 256 * 1024)

    @app.exception_handler(Rejected)
    async def failed(request, exc):
        headers = {"Retry-After": "5"} if exc.status == 429 else {}
        return JSONResponse({"error": exc.code}, exc.status, headers=headers)

    @app.get("/", include_in_schema=False)
    def root():
        return FileResponse(WEB / "index.html")

    @app.get("/live")
    def live():
        return {"status": "up"}

    @app.get("/ready")
    def ready():
        status = online(app.state.queue.db)
        if not status["slots"]:
            return JSONResponse({"status": "no_workers"}, 503)
        return {"status": "ready"}

    @app.get("/api/capacity")
    def capacity(request: Request):
        q = app.state.queue
        return {
            **q.capacity(request.state.tenant),
            "workers": online(q.db),
            "max_bytes": cfg.max_bytes,
            "ocr": cfg.enabled_ocr,
            "formats": sorted(SUPPORTED),
        }

    @app.post("/api/jobs", status_code=202)
    def submit(
        request: Request,
        file: UploadFile = File(...),
        ocr: bool = Form(False),
        idempotency_key: str | None = Header(default=None, max_length=128),
    ):
        name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
        if not name or len(name) > 140 or re.search(r"[\x00-\x1f]", name):
            raise Rejected("invalid_filename", 422)
        kind = Path(name).suffix.lower().lstrip(".")
        if kind not in SUPPORTED:
            raise Rejected("unsupported_format", 415)
        if ocr and not cfg.enabled_ocr:
            raise Rejected("ocr_disabled", 422)
        if kind in {"png", "jpg", "jpeg"} and not ocr:
            raise Rejected("ocr_required", 422)
        if idempotency_key is not None and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", idempotency_key):
            raise Rejected("invalid_idempotency_key", 422)
        tenant = request.state.tenant
        try:
            digest, size = save(
                cfg.storage,
                tenant,
                file.file,
                cfg.max_bytes,
                preflight=lambda digest: app.state.queue.preflight(
                    tenant, kind, digest, ocr, idempotency_key
                ),
            )
        except Rejected:
            raise
        except Exception as exc:
            raise Rejected("storage_unavailable", 503) from exc
        job, reused = app.state.queue.submit(tenant, name, kind, digest, size, ocr, idempotency_key)
        return JSONResponse(
            {"job": job, "reused": reused},
            200 if reused else 202,
            headers={"Location": "/api/jobs/" + job["id"]},
        )

    @app.get("/api/jobs")
    def recent(request: Request, limit: int = Query(50, ge=1, le=200)):
        return app.state.queue.recent(request.state.tenant, limit)

    @app.get("/api/jobs/{jid}")
    def status(request: Request, jid: str):
        return app.state.queue.get(request.state.tenant, jid)

    @app.get("/api/jobs/{jid}/history")
    def audit(request: Request, jid: str):
        return app.state.queue.history(request.state.tenant, jid)

    @app.post("/api/jobs/{jid}/cancel")
    def cancel(request: Request, jid: str):
        return app.state.queue.cancel(request.state.tenant, jid)

    @app.post("/api/jobs/{jid}/retry")
    def retry(request: Request, jid: str):
        return app.state.queue.retry(request.state.tenant, jid)

    @app.get("/api/jobs/{jid}/pages")
    def pages(
        request: Request, jid: str, after: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=50)
    ):
        return app.state.queue.pages(request.state.tenant, jid, after, limit)

    @app.get("/api/jobs/{jid}/markdown")
    def markdown(request: Request, jid: str):
        tenant = request.state.tenant
        q = app.state.queue
        info = q.get(tenant, jid)
        if info["phase"] != "done":
            raise Rejected("result_not_ready")

        def content():
            for offset in range(0, info["unit_count"], 10):
                for unit in q.pages(tenant, jid, offset, 10):
                    yield f"## {unit['title']}\n\n{unit['body']}\n\n"

        return StreamingResponse(
            content(),
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{jid}.md"'},
        )

    @app.get("/api/jobs/{jid}/events")
    async def changes(request: Request, jid: str):
        tenant = request.state.tenant
        q = app.state.queue
        initial = await asyncio.to_thread(q.get, tenant, jid)

        async def updates():
            last = None
            for tick in range(180):
                if await request.is_disconnected():
                    return
                job = initial if tick == 0 else await asyncio.to_thread(q.get, tenant, jid)
                if job != last:
                    yield "event: progress\ndata: " + json.dumps(job, ensure_ascii=False) + "\n\n"
                    last = job
                elif tick % 15 == 0:
                    yield ": keep-alive\n\n"
                if job["phase"] in ("done", "failed", "cancelled"):
                    return
                await asyncio.sleep(0.5)

        return StreamingResponse(
            updates(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    app.mount("/assets", StaticFiles(directory=WEB / "assets", check_dir=False), name="assets")
    return app
