import hashlib
import logging
import os
import re
import secrets
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from app.config import PRINTER_NAME, Settings, load_allowlist
from app.cups import CupsClient, CupsRejected, CupsUnavailable, PrinterStatus
from app.diagnostics import collect_diagnostics
from app.store import IdempotencyStore

logger = logging.getLogger("print_service")

PRINTER_HINTS = {
    "lx_ayu_webserver": (
        "lx_ayu_webserver is a driverless queue. Send raw .prn jobs to lx-ayu."
    ),
    "EPSON_L5290_Series": (
        "EPSON_L5290_Series is not a pin printer. "
        "This service only prints raw .prn files to the pin-printer queues."
    ),
}
REQUEST_ID_NAME = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_-]*)-([0-9]+)$")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    application = FastAPI(title="Print service")
    application.state.settings = settings
    application.state.cups = CupsClient(settings.cups_server, settings.lp_timeout_seconds)
    application.state.store = IdempotencyStore(
        settings.data_dir / "idempotency.sqlite3",
        settings.idempotency_ttl_hours,
    )
    application.state.printers = load_allowlist(settings.printers_file)

    @application.middleware("http")
    async def limit_upload(request: Request, call_next):
        if request.url.path == "/api/print":
            raw_length = request.headers.get("content-length", "")
            if raw_length.isdigit():
                slack = 256 * 1024
                if int(raw_length) > settings.max_upload_bytes + slack:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": f"File exceeds the {settings.max_upload_bytes} byte limit."},
                    )
        return await call_next(request)

    @application.get("/healthz")
    def healthz(request: Request) -> dict:
        running, detail = request.app.state.cups.scheduler_running()
        if not running:
            raise HTTPException(status_code=503, detail=detail or "CUPS scheduler is not running.")
        return {"status": "ok"}

    api = APIRouter(prefix="/api", dependencies=[Depends(_require_api_key)])

    @api.post("/print", status_code=202)
    async def print_job(
        request: Request,
        printer: str = Form(...),
        file: UploadFile = File(...),
        title: str = Form(default=""),
        idempotency_key: str = Header(default="", alias="Idempotency-Key"),
    ) -> dict:
        allowlist: tuple[str, ...] = request.app.state.printers
        printer = printer.strip()
        _reject_unknown_printer(printer, allowlist)
        filename = _prn_filename(file)
        data = await _read_upload(file, request.app.state.settings.max_upload_bytes)
        job_title = _job_title(title, filename)
        key = _idempotency_key(idempotency_key)
        digest = hashlib.sha256(data).hexdigest()
        cups: CupsClient = request.app.state.cups
        store: IdempotencyStore = request.app.state.store

        claimed = False
        if key:
            claim = store.claim(key, printer, digest)
            if claim.kind == "replay":
                logger.info("replayed job_id=%s printer=%s", claim.job_id, printer)
                return _accepted(
                    cups,
                    printer,
                    claim.job_id or "",
                    replayed=True,
                    diagnostics=_diagnostics(request, printer, claim.job_id or ""),
                )
            if claim.kind == "conflict":
                raise HTTPException(
                    status_code=409,
                    detail="Idempotency-Key was already used for a different file or printer.",
                )
            if claim.kind == "in_progress":
                raise HTTPException(
                    status_code=409,
                    detail="A print with this Idempotency-Key is already in progress.",
                )
            claimed = True

        submitted = False
        try:
            status = cups.get_printer(printer)
            _require_ready(status)
            path = _write_temp(data)
            try:
                job_id, submitted_command = cups.submit(printer, path, job_title)
                submitted = True
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    logger.warning("temp file was not removed")
        except HTTPException:
            if claimed and not submitted:
                store.release(key)
            raise
        except CupsRejected as exc:
            if claimed and not submitted:
                store.release(key)
            raise HTTPException(status_code=502, detail=f"CUPS rejected the job: {exc.message}") from exc
        except CupsUnavailable as exc:
            if claimed and not submitted:
                store.release(key)
            raise HTTPException(status_code=502, detail=exc.message) from exc
        except Exception:
            if claimed and not submitted:
                store.release(key)
            raise

        if claimed:
            try:
                store.complete(key, job_id)
            except Exception:
                logger.exception("idempotency record was not saved after job %s", job_id)
        logger.info("queued job_id=%s printer=%s bytes=%s", job_id, printer, len(data))
        return _accepted(
            cups,
            printer,
            job_id,
            replayed=False,
            status=status,
            diagnostics=_diagnostics(request, printer, job_id, submitted_command),
        )

    @api.get("/printers")
    def list_printers(request: Request) -> dict:
        try:
            statuses = request.app.state.cups.list_printers(request.app.state.printers)
        except CupsUnavailable as exc:
            raise HTTPException(status_code=502, detail=exc.message) from exc
        return {"printers": [status.as_dict() for status in statuses]}

    @api.get("/jobs/{request_id}")
    def job_status(request_id: str, request: Request) -> dict:
        printer = _printer_from_request_id(request_id, request.app.state.printers)
        try:
            status = request.app.state.cups.job_status(request_id)
        except CupsUnavailable as exc:
            raise HTTPException(status_code=502, detail=exc.message) from exc
        payload = {"job_id": request_id, "printer": printer, "status": status}
        # DIAG: temporary CUPS dump. Delete with app/diagnostics.py.
        diagnostics = _diagnostics(request, printer, request_id)
        if diagnostics is not None:
            payload["diagnostics"] = diagnostics
        return payload

    application.include_router(api)
    return application


def _require_api_key(
    request: Request,
    x_api_key: str = Header(default="", alias="X-Api-Key"),
) -> None:
    expected = request.app.state.settings.api_key
    if not expected:
        raise HTTPException(status_code=503, detail="API_KEY is not configured.")
    provided = x_api_key or ""
    if not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")


def _reject_unknown_printer(printer: str, allowlist: tuple[str, ...]) -> None:
    if printer in PRINTER_HINTS:
        raise HTTPException(status_code=400, detail=PRINTER_HINTS[printer])
    if not PRINTER_NAME.fullmatch(printer):
        raise HTTPException(status_code=400, detail="Invalid printer name.")
    if printer not in allowlist:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unknown printer '{printer}'. "
                "Use a pin-printer queue name such as lx-ayu or LQ-Minar."
            ),
        )


def _prn_filename(upload: UploadFile) -> str:
    name = Path(upload.filename or "").name
    if not name.lower().endswith(".prn"):
        raise HTTPException(status_code=400, detail="File name must end in .prn.")
    return name


async def _read_upload(upload: UploadFile, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        block = await upload.read(1024 * 1024)
        if not block:
            break
        total += len(block)
        if total > limit:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds the {limit} byte limit.",
            )
        chunks.append(block)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(status_code=400, detail="File is empty.")
    return data


def _job_title(title: str, filename: str) -> str:
    source = title.strip() or Path(filename).stem or "print"
    cleaned = []
    for char in source:
        cleaned.append(char if 32 <= ord(char) <= 126 else " ")
    text = " ".join("".join(cleaned).split())[:80].strip()
    return text or "print"


def _idempotency_key(value: str) -> str:
    key = value.strip()
    if not key:
        return ""
    if len(key) > 200 or any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise HTTPException(
            status_code=400,
            detail="Idempotency-Key must be 1-200 printable characters.",
        )
    return key


def _require_ready(status: PrinterStatus) -> None:
    if status.state == "missing":
        raise HTTPException(
            status_code=404,
            detail=f"Printer '{status.name}' is not on this CUPS server.",
        )
    if not status.enabled:
        raise HTTPException(status_code=409, detail=f"Printer {status.name} is disabled.")
    if not status.accepting:
        raise HTTPException(
            status_code=409,
            detail=f"Printer {status.name} is not accepting jobs.",
        )


def _write_temp(data: bytes) -> Path:
    fd, name = tempfile.mkstemp(prefix="print-", suffix=".prn")
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return Path(name)


def _accepted(
    cups: CupsClient,
    printer: str,
    job_id: str,
    replayed: bool,
    status: PrinterStatus | None = None,
    diagnostics: dict | None = None,
) -> dict:
    if status is None:
        try:
            status = cups.get_printer(printer)
        except CupsUnavailable:
            status = PrinterStatus(printer, "unknown", False, False)
    payload = {
        "job_id": job_id,
        "printer": printer,
        "printer_state": status.state,
        "accepting": status.accepting,
        "replayed": replayed,
    }
    # DIAG: temporary CUPS dump. Delete with app/diagnostics.py.
    if diagnostics is not None:
        payload["diagnostics"] = diagnostics
    return payload


def _diagnostics(
    request: Request,
    printer: str,
    job_id: str,
    submitted: dict | None = None,
) -> dict | None:
    # DIAG: temporary. Delete this function with app/diagnostics.py.
    if not request.app.state.settings.diagnostics:
        return None
    report = collect_diagnostics(request.app.state.cups, printer, job_id, submitted)
    for command in report["commands"]:
        argv = " ".join(str(part) for part in command.get("argv") or [])
        logger.info(
            "diagnostic job_id=%s label=%s rc=%s argv=%s error=%s stdout=%s stderr=%s",
            job_id,
            command.get("label", ""),
            command.get("returncode"),
            argv,
            _log_text(command.get("error", "")),
            _log_text(command.get("stdout", "")),
            _log_text(command.get("stderr", "")),
        )
    return report


def _log_text(value: object) -> str:
    return str(value).replace("\n", "\\n")[:4000]


def _printer_from_request_id(request_id: str, allowlist: tuple[str, ...]) -> str:
    match = REQUEST_ID_NAME.fullmatch(request_id)
    if not match:
        raise HTTPException(status_code=400, detail="Invalid job id.")
    printer = match.group(1)
    if printer not in allowlist:
        raise HTTPException(status_code=400, detail="Invalid job id.")
    return printer


app = create_app()
