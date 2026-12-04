import os
import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PRINTER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def load_allowlist(path: Path) -> tuple[str, ...]:
    if not path.is_file():
        raise FileNotFoundError(f"Printer allowlist not found: {path}")
    names: list[str] = []
    seen: set[str] = set()
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if not PRINTER_NAME.fullmatch(line):
            raise ValueError(f"Invalid printer name in {path}:{lineno}: {line}")
        if line not in seen:
            seen.add(line)
            names.append(line)
    if not names:
        raise ValueError(f"Printer allowlist is empty: {path}")
    return tuple(names)


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer.") from exc
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer.")
    return value


@dataclass(frozen=True)
class Settings:
    api_key: str
    cups_server: str
    max_upload_bytes: int
    idempotency_ttl_hours: int
    data_dir: Path
    printers_file: Path
    lp_timeout_seconds: int = 30
    diagnostics: bool = False
    samba_script: Path = REPO_ROOT / "print_samba.sh"

    @classmethod
    def from_env(cls) -> "Settings":
        data_default = REPO_ROOT / "data"
        printers_default = REPO_ROOT / "docker" / "printers.allow"
        return cls(
            api_key=os.environ.get("API_KEY", "").strip(),
            cups_server=os.environ.get("CUPS_SERVER", "/run/cups/cups.sock"),
            max_upload_bytes=_positive_int("MAX_UPLOAD_BYTES", 20 * 1024 * 1024),
            idempotency_ttl_hours=_positive_int("IDEMPOTENCY_TTL_HOURS", 24),
            data_dir=Path(os.environ.get("DATA_DIR", str(data_default))),
            printers_file=Path(os.environ.get("PRINTERS_FILE", str(printers_default))),
            lp_timeout_seconds=_positive_int("LP_TIMEOUT_SECONDS", 30),
            diagnostics=_flag("PRINT_DIAGNOSTICS"),
            samba_script=Path(os.environ.get("PRINT_SAMBA_SCRIPT", str(REPO_ROOT / "print_samba.sh"))),
        )
