"""Temporary CUPS diagnostics.

DIAG: delete this module, the PRINT_DIAGNOSTICS setting, and the call sites
marked DIAG to remove the extra output.
"""

import time

from app.cups import CupsClient

NOTE = (
    "queued means lpstat -o lists the job. "
    "completed means lpstat -W completed -o lists it. "
    "unknown means neither list contains the job id, so CUPS is not holding it "
    "and is not showing it in history. "
    "device is where the queue sends bytes. "
    "server includes PreserveJobHistory and ErrorPolicy."
)

# Stay inside the caller's read timeout. Each command is capped, and the
# whole probe stops once the budget is spent.
PER_COMMAND_TIMEOUT = 3
BUDGET_SECONDS = 6

PROBES = (
    ("scheduler", ["lpstat", "-r"]),
    ("server", ["cupsctl"]),
    ("device", ["lpstat", "-v", "{printer}"]),
    ("printer", ["lpstat", "-l", "-p", "{printer}"]),
    ("accepting", ["lpstat", "-a", "{printer}"]),
    ("job_active", ["lpstat", "-o", "{job}"]),
    ("job_completed", ["lpstat", "-W", "completed", "-o", "{job}"]),
    ("job_all", ["lpstat", "-W", "all", "-o", "{job}"]),
    ("job_long", ["lpstat", "-l", "-o", "{job}"]),
    ("queue_active", ["lpstat", "-o", "{printer}"]),
    ("queue_completed", ["lpstat", "-W", "completed", "-o", "{printer}"]),
    ("queue_all", ["lpstat", "-W", "all", "-o", "{printer}"]),
    ("queue_all_long", ["lpstat", "-W", "all", "-l", "-o", "{printer}"]),
    ("options", ["lpoptions", "-p", "{printer}"]),
)


def collect_diagnostics(
    cups: CupsClient,
    printer: str,
    job_id: str,
    submitted: dict | None = None,
) -> dict:
    commands: list[dict] = []
    if submitted:
        commands.append(submitted)
    started = time.monotonic()
    stopped = False
    for label, template in PROBES:
        if not job_id and "{job}" in template:
            continue
        if time.monotonic() - started > BUDGET_SECONDS:
            stopped = True
            break
        args = [part.format(printer=printer, job=job_id) for part in template]
        commands.append({"label": label, **cups.capture(args, timeout=PER_COMMAND_TIMEOUT)})
    if stopped:
        commands.append(
            {
                "label": "stopped",
                "argv": [],
                "returncode": None,
                "stdout": "",
                "stderr": "",
                "error": "Stopped because the diagnostic time budget was used.",
            }
        )
    return {"note": NOTE, "commands": commands}
