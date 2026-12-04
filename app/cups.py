import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

REQUEST_ID = re.compile(r"request id is (\S+)", re.IGNORECASE)
MISSING_MARKERS = (
    "invalid destination",
    "unknown destination",
    "does not exist",
    "no such printer",
)


class CupsError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class CupsUnavailable(CupsError):
    pass


class CupsRejected(CupsError):
    pass


@dataclass(frozen=True)
class PrinterStatus:
    name: str
    state: str
    enabled: bool
    accepting: bool

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "state": self.state,
            "enabled": self.enabled,
            "accepting": self.accepting,
        }


def _public_text(text: str, fallback: str) -> str:
    collapsed = " ".join(text.split())
    return (collapsed[:500] or fallback)


def _failure_kind(result: subprocess.CompletedProcess[str]) -> str:
    if result.returncode == 0:
        return "ok"
    text = f"{result.stderr}\n{result.stdout}".lower()
    # cupsd with an empty queue list exits 1. That is an empty catalogue,
    # not a dead scheduler, so the allowlist can still be reported as missing.
    if "no destinations added" in text:
        return "ok"
    if any(marker in text for marker in MISSING_MARKERS):
        return "missing"
    return "unavailable"


def _index_printers(stdout: str) -> dict[str, tuple[str, bool]]:
    found: dict[str, tuple[str, bool]] = {}
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line.startswith("printer "):
            continue
        rest = line[len("printer ") :]
        name, _, detail = rest.partition(" ")
        if not name:
            continue
        tokens = _words(detail)
        if "disabled" in tokens:
            found[name] = ("disabled", False)
        elif "printing" in tokens:
            found[name] = ("printing", True)
        elif "idle" in tokens:
            found[name] = ("idle", True)
        else:
            found[name] = ("unknown", True)
    return found


def _index_accepting(stdout: str) -> dict[str, bool]:
    found: dict[str, bool] = {}
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        name, _, remainder = line.partition(" ")
        if remainder.startswith("not accepting"):
            found[name] = False
        elif remainder.startswith("accepting"):
            found[name] = True
    return found


def _words(text: str) -> list[str]:
    cleaned = "".join(char.lower() if char.isalnum() else " " for char in text)
    return cleaned.split()


def _job_listed(stdout: str, request_id: str) -> bool:
    for raw in stdout.splitlines():
        parts = raw.split()
        if parts and parts[0] == request_id:
            return True
    return False


def _clip(text: str, limit: int = 12000) -> str:
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return f"{text[:limit]}\n… truncated, {omitted} more characters"


def _command_record(args: list[str], result: subprocess.CompletedProcess[str]) -> dict:
    return {
        "argv": args,
        "returncode": result.returncode,
        "stdout": _clip(result.stdout or ""),
        "stderr": _clip(result.stderr or ""),
    }


class CupsClient:
    def __init__(self, cups_server: str, timeout_seconds: int, samba_script: Path) -> None:
        self.cups_server = cups_server
        self.timeout_seconds = timeout_seconds
        self.samba_script = samba_script

    def _run(self, args: list[str], timeout: int | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["CUPS_SERVER"] = self.cups_server
        try:
            return subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds if timeout is None else timeout,
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise CupsUnavailable("CUPS timed out.") from exc
        except OSError as exc:
            raise CupsUnavailable(f"Could not run {args[0]}: {exc.strerror or exc}") from exc

    def _raise_if_unavailable(self, result: subprocess.CompletedProcess[str]) -> str:
        kind = _failure_kind(result)
        if kind == "unavailable":
            raise CupsUnavailable(
                _public_text(result.stderr or result.stdout, "CUPS is not reachable.")
            )
        return kind

    def scheduler_running(self) -> tuple[bool, str]:
        try:
            result = self._run(["lpstat", "-r"])
        except CupsUnavailable as exc:
            return False, exc.message
        text = _public_text(result.stdout or result.stderr, "CUPS scheduler is not running.")
        running = result.returncode == 0 and "scheduler is running" in result.stdout.lower()
        return running, text

    def list_printers(self, names: tuple[str, ...] | list[str]) -> list[PrinterStatus]:
        described = self._run(["lpstat", "-p"])
        accepting = self._run(["lpstat", "-a"])
        self._raise_if_unavailable(described)
        self._raise_if_unavailable(accepting)
        by_name = _index_printers(described.stdout)
        accepting_by_name = _index_accepting(accepting.stdout)
        statuses: list[PrinterStatus] = []
        for name in names:
            if name not in by_name:
                statuses.append(PrinterStatus(name, "missing", False, False))
                continue
            state, enabled = by_name[name]
            statuses.append(
                PrinterStatus(name, state, enabled, accepting_by_name.get(name, False))
            )
        return statuses

    def get_printer(self, name: str) -> PrinterStatus:
        described = self._run(["lpstat", "-p", name])
        if self._raise_if_unavailable(described) == "missing":
            return PrinterStatus(name, "missing", False, False)
        accepting = self._run(["lpstat", "-a", name])
        if self._raise_if_unavailable(accepting) == "missing":
            return PrinterStatus(name, "missing", False, False)
        by_name = _index_printers(described.stdout)
        if name not in by_name:
            return PrinterStatus(name, "missing", False, False)
        state, enabled = by_name[name]
        accepting_by_name = _index_accepting(accepting.stdout)
        return PrinterStatus(name, state, enabled, accepting_by_name.get(name, False))

    def capture(self, args: list[str], timeout: int = 3) -> dict:
        # DIAG: raw command output for temporary diagnostics. Safe to delete with app/diagnostics.py.
        try:
            result = self._run(args, timeout=timeout)
        except CupsUnavailable as exc:
            return {
                "argv": args,
                "returncode": None,
                "stdout": "",
                "stderr": "",
                "error": exc.message,
            }
        return _command_record(args, result)

    def submit(self, printer: str, file_path: Path) -> tuple[str, dict]:
        # Same call as print.py's samba branch: bash print_samba.sh <printer> <file>.
        args = ["/bin/bash", str(self.samba_script), printer, str(file_path)]
        result = self._run(args)
        record = _command_record(args, result)
        record["label"] = "submit"
        if result.returncode != 0:
            raise CupsRejected(
                _public_text(result.stderr or result.stdout, "lp failed.")
            )
        match = REQUEST_ID.search(result.stdout)
        if not match:
            raise CupsRejected("CUPS did not return a job id.")
        job_id = match.group(1)
        prefix = printer + "-"
        number = job_id[len(prefix) :] if job_id.startswith(prefix) else ""
        if not number.isdigit():
            raise CupsRejected("CUPS returned an unexpected job id.")
        return job_id, record

    def job_status(self, request_id: str) -> str:
        active = self._run(["lpstat", "-o", request_id])
        active_kind = self._raise_if_unavailable(active)
        if active_kind != "missing" and _job_listed(active.stdout, request_id):
            return "queued"
        completed = self._run(["lpstat", "-W", "completed", "-o", request_id])
        completed_kind = self._raise_if_unavailable(completed)
        if completed_kind != "missing" and _job_listed(completed.stdout, request_id):
            return "completed"
        return "unknown"
