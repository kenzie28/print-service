import fcntl
import json
import os
import sys
from pathlib import Path


def update_state(mutator):
    root = os.environ.get("FAKE_CUPS_DIR")
    if not root:
        sys.stderr.write("FAKE_CUPS_DIR is not set\n")
        sys.exit(1)
    path = Path(root) / "state.json"
    with path.open("r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        state = json.load(handle)
        result = mutator(state)
        handle.seek(0)
        handle.truncate()
        json.dump(state, handle)
        handle.flush()
        return result


def printer_line(name, info):
    if not info.get("enabled", True) or info.get("state") == "disabled":
        return f"printer {name} disabled since Thu 03 Dec 2026 09:00:00 AM WIB -"
    if info.get("state") == "printing":
        return (
            f"printer {name} now printing {name}-1.  "
            "enabled since Thu 03 Dec 2026 09:00:00 AM WIB"
        )
    if info.get("state") == "idle":
        return f"printer {name} is idle.  enabled since Thu 03 Dec 2026 09:00:00 AM WIB"
    state = info.get("state", "unknown")
    return f"printer {name} is {state}.  enabled since Thu 03 Dec 2026 09:00:00 AM WIB"


def accepting_line(name, info):
    if info.get("accepting"):
        return f"{name} accepting requests since Thu 03 Dec 2026 09:00:00 AM WIB"
    return f"{name} not accepting requests since Thu 03 Dec 2026 09:00:00 AM WIB -"


def job_line(job_id):
    return f"{job_id} print 128 Thu 03 Dec 2026 04:14:00 PM WIB"


def select_jobs(dest, jobs, printers):
    if dest is None:
        return list(jobs), False
    if dest in printers:
        prefix = dest + "-"
        return [job for job in jobs if job.startswith(prefix)], False
    printer, sep, number = dest.rpartition("-")
    if sep and number.isdigit() and printer in printers:
        return [job for job in jobs if job == dest], False
    return [], True
