import hashlib

from tests.conftest import AUTH, post_print, read_state, write_state

PIN_QUEUES = [
    "lx-ati",
    "lx-ayu",
    "lx-diana",
    "lx-eka",
    "lx-erni",
    "lx-fitri",
    "lx-indah",
    "lx-lisa",
    "lx-mindo",
    "lx-nardi",
    "lx-nurul",
    "lx-parni",
    "lx-pbb",
    "lx-ratna",
    "lx-risti",
    "lx-salsa",
    "lx-lely",
    "lx-lili",
    "LQ-Minar",
]


def test_healthz_does_not_require_an_api_key(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_healthz_reports_a_stopped_scheduler(client, cups_state):
    state = read_state(cups_state)
    state["scheduler_running"] = False
    write_state(cups_state, **state)
    response = client.get("/healthz")
    assert response.status_code == 503
    assert "not running" in response.json()["detail"]


def test_api_requires_the_key(client):
    missing = client.get("/api/printers")
    wrong = client.get("/api/printers", headers={"X-Api-Key": "nope"})
    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert missing.json()["detail"] == "Invalid or missing API key."


def test_open_api_is_refused_when_the_key_is_not_configured(make_client):
    with make_client(api_key="") as client:
        response = client.get("/api/printers")
        assert response.status_code == 503
        health = client.get("/healthz")
        assert health.status_code == 200


def test_print_submits_with_lp_destination_and_file(client, cups_state):
    payload = b"\x1b@\x00slip"
    response = post_print(client, payload=payload, title="Invoice 9")
    assert response.status_code == 202
    body = response.json()
    assert body == {
        "job_id": "lx-ayu-42",
        "printer": "lx-ayu",
        "printer_state": "idle",
        "accepting": True,
        "replayed": False,
    }
    invocation = read_state(cups_state)["invocations"][0]
    assert invocation["argv"][:2] == ["-d", "lx-ayu"]
    assert len(invocation["argv"]) == 3
    assert invocation["argv"][2].endswith(".prn")
    assert "Invoice 9" not in invocation["argv"]
    assert invocation["file_size"] == len(payload)
    assert invocation["cups_server"] == "/run/cups/cups.sock"


def test_title_is_not_passed_to_lp(client, cups_state):
    response = post_print(client, name="slip.prn", title="Invoice\n9")
    assert response.status_code == 202
    argv = read_state(cups_state)["invocations"][0]["argv"]
    assert argv[:2] == ["-d", "lx-ayu"]
    assert len(argv) == 3

    response = post_print(client, printer="LQ-Minar", name="wide.PRN")
    assert response.status_code == 202
    assert response.json()["job_id"] == "LQ-Minar-43"
    argv = read_state(cups_state)["invocations"][1]["argv"]
    assert argv[1] == "LQ-Minar"
    assert len(argv) == 3
    assert argv[2].endswith(".prn")


def test_printing_queue_still_accepts_another_job(client, cups_state):
    state = read_state(cups_state)
    state["printers"]["lx-ayu"] = {"state": "printing", "enabled": True, "accepting": True}
    write_state(cups_state, **state)
    response = post_print(client)
    assert response.status_code == 202
    assert response.json()["printer_state"] == "printing"


def test_rejects_unknown_and_driverless_queues(client, cups_state):
    unknown = post_print(client, printer="not-a-queue")
    assert unknown.status_code == 400
    assert "lx-ayu" in unknown.json()["detail"]

    driverless = post_print(client, printer="lx_ayu_webserver")
    assert driverless.status_code == 400
    assert "Send raw .prn jobs to lx-ayu" in driverless.json()["detail"]

    inkjet = post_print(client, printer="EPSON_L5290_Series")
    assert inkjet.status_code == 400
    assert "not a pin printer" in inkjet.json()["detail"]

    injected = post_print(client, printer="lx-ayu;rm")
    assert injected.status_code == 400
    assert injected.json()["detail"] == "Invalid printer name."
    assert read_state(cups_state)["invocations"] == []


def test_rejects_a_non_prn_or_empty_file(client, cups_state):
    pdf = post_print(client, name="slip.pdf", payload=b"%PDF")
    assert pdf.status_code == 400
    assert pdf.json()["detail"] == "File name must end in .prn."

    empty = post_print(client, payload=b"")
    assert empty.status_code == 400
    assert empty.json()["detail"] == "File is empty."
    assert read_state(cups_state)["invocations"] == []


def test_rejects_an_oversized_file(make_client):
    with make_client(max_upload_bytes=8) as client:
        response = post_print(client, payload=b"123456789")
    assert response.status_code == 413


def test_disabled_or_not_accepting_does_not_submit(client, cups_state):
    state = read_state(cups_state)
    state["printers"]["lx-diana"] = {"state": "disabled", "enabled": False, "accepting": False}
    state["printers"]["lx-fitri"] = {"state": "idle", "enabled": True, "accepting": False}
    write_state(cups_state, **state)

    disabled = post_print(client, printer="lx-diana")
    assert disabled.status_code == 409
    assert "disabled" in disabled.json()["detail"]

    paused = post_print(client, printer="lx-fitri")
    assert paused.status_code == 409
    assert "not accepting" in paused.json()["detail"]
    assert read_state(cups_state)["invocations"] == []


def test_disabled_printer_releases_the_idempotency_key(client, cups_state):
    state = read_state(cups_state)
    state["printers"]["lx-diana"] = {"state": "disabled", "enabled": False, "accepting": False}
    write_state(cups_state, **state)
    blocked = post_print(client, printer="lx-diana", key="invoice-d")
    assert blocked.status_code == 409

    state = read_state(cups_state)
    state["printers"]["lx-diana"] = {"state": "idle", "enabled": True, "accepting": True}
    write_state(cups_state, **state)
    accepted = post_print(client, printer="lx-diana", key="invoice-d")
    assert accepted.status_code == 202
    assert accepted.json()["replayed"] is False


def test_empty_cups_catalogue_is_missing_not_a_scheduler_failure(client, cups_state):
    state = read_state(cups_state)
    state["printers"] = {}
    write_state(cups_state, **state)
    listed = client.get("/api/printers", headers=AUTH)
    assert listed.status_code == 200
    assert listed.json()["printers"][0]["state"] == "missing"
    missing = post_print(client, printer="lx-ayu")
    assert missing.status_code == 404


def test_allowlisted_printer_missing_from_cups(client, cups_state):
    response = post_print(client, printer="lx-lisa")
    assert response.status_code == 404
    assert "not on this CUPS server" in response.json()["detail"]
    assert read_state(cups_state)["invocations"] == []


def test_cups_rejection_is_returned_and_the_key_can_be_retried(client, cups_state):
    state = read_state(cups_state)
    state["lp_fail"] = "Raw printing is not supported."
    write_state(cups_state, **state)

    failed = post_print(client, key="invoice-1")
    assert failed.status_code == 502
    assert "Raw printing is not supported." in failed.json()["detail"]

    state = read_state(cups_state)
    state["lp_fail"] = ""
    write_state(cups_state, **state)
    retried = post_print(client, key="invoice-1")
    assert retried.status_code == 202
    assert retried.json()["job_id"] == "lx-ayu-42"


def test_scheduler_down_is_a_cups_error(client, cups_state):
    state = read_state(cups_state)
    state["scheduler_running"] = False
    write_state(cups_state, **state)
    response = post_print(client, key="invoice-down")
    assert response.status_code == 502
    listed = client.get("/api/printers", headers=AUTH)
    assert listed.status_code == 502
    job = client.get("/api/jobs/lx-ayu-42", headers=AUTH)
    assert job.status_code == 502


def test_idempotency_replays_the_same_file_and_conflicts_otherwise(client, cups_state):
    first = post_print(client, payload=b"ABC", key="invoice-7")
    second = post_print(client, payload=b"ABC", key="invoice-7")
    assert first.status_code == 202
    assert second.status_code == 202
    assert second.json()["job_id"] == first.json()["job_id"]
    assert second.json()["replayed"] is True
    assert len(read_state(cups_state)["invocations"]) == 1

    changed = post_print(client, payload=b"DIFFERENT", key="invoice-7")
    assert changed.status_code == 409
    other_printer = post_print(client, printer="LQ-Minar", payload=b"ABC", key="invoice-7")
    assert other_printer.status_code == 409
    assert len(read_state(cups_state)["invocations"]) == 1


def test_idempotency_key_in_progress(client, cups_state):
    digest = hashlib.sha256(b"\x1b@").hexdigest()
    claim = client.app.state.store.claim("invoice-8", "lx-ayu", digest)
    assert claim.kind == "claimed"
    response = post_print(client, key="invoice-8")
    assert response.status_code == 409
    assert "already in progress" in response.json()["detail"]
    assert read_state(cups_state)["invocations"] == []


def test_replay_survives_the_printer_being_disabled(client, cups_state):
    first = post_print(client, payload=b"ABC", key="invoice-9")
    state = read_state(cups_state)
    state["printers"]["lx-ayu"] = {"state": "disabled", "enabled": False, "accepting": False}
    write_state(cups_state, **state)
    second = post_print(client, payload=b"ABC", key="invoice-9")
    assert first.status_code == 202
    assert second.status_code == 202
    assert second.json()["replayed"] is True
    assert second.json()["job_id"] == first.json()["job_id"]
    assert second.json()["printer_state"] == "disabled"
    assert len(read_state(cups_state)["invocations"]) == 1


def test_invalid_idempotency_key(client, cups_state):
    response = post_print(client, key="has space")
    assert response.status_code == 400
    assert read_state(cups_state)["invocations"] == []


def test_shell_characters_in_the_title_are_not_passed_to_lp(client, cups_state):
    response = post_print(client, title="$(touch /tmp/pwned)")
    assert response.status_code == 202
    argv = read_state(cups_state)["invocations"][0]["argv"]
    assert argv[:2] == ["-d", "lx-ayu"]
    assert len(argv) == 3
    assert all("pwned" not in part for part in argv)


def test_printer_list_marks_queues_missing_from_cups(client):
    response = client.get("/api/printers", headers=AUTH)
    assert response.status_code == 200
    printers = {item["name"]: item for item in response.json()["printers"]}
    assert list(printers) == PIN_QUEUES
    assert printers["lx-ayu"]["state"] == "idle"
    assert printers["lx-ayu"]["accepting"] is True
    assert printers["lx-lisa"]["state"] == "missing"
    assert printers["lx-lisa"]["accepting"] is False
    assert "lx_ayu_webserver" not in printers
    assert "EPSON_L5290_Series" not in printers


def test_job_status_reads_active_and_completed_history(client, cups_state):
    state = read_state(cups_state)
    state["jobs_active"] = ["lx-ayu-42"]
    state["jobs_completed"] = ["LQ-Minar-3"]
    write_state(cups_state, **state)

    active = client.get("/api/jobs/lx-ayu-42", headers=AUTH)
    assert active.status_code == 200
    assert active.json() == {"job_id": "lx-ayu-42", "printer": "lx-ayu", "status": "queued"}

    done = client.get("/api/jobs/LQ-Minar-3", headers=AUTH)
    assert done.json()["status"] == "completed"

    unknown = client.get("/api/jobs/lx-ayu-99", headers=AUTH)
    assert unknown.json()["status"] == "unknown"

    invalid = client.get("/api/jobs/lx-ayu-42;rm", headers=AUTH)
    assert invalid.status_code == 400
    excluded = client.get("/api/jobs/EPSON_L5290_Series-1", headers=AUTH)
    assert excluded.status_code == 400


def test_diagnostics_return_cups_command_output(make_client, cups_state):
    state = read_state(cups_state)
    state["jobs_active"] = ["lx-ayu-42"]
    state["jobs_completed"] = ["lx-ayu-3"]
    state["next_job"] = 43
    write_state(cups_state, **state)

    with make_client() as plain:
        quiet = plain.get("/api/jobs/lx-ayu-42", headers=AUTH)
    assert quiet.status_code == 200
    assert "diagnostics" not in quiet.json()

    with make_client(diagnostics=True) as client:
        status = client.get("/api/jobs/lx-ayu-42", headers=AUTH)
        created = post_print(client)

    assert status.status_code == 200
    body = status.json()
    assert body["status"] == "queued"
    by_label = {item["label"]: item for item in body["diagnostics"]["commands"]}
    assert "lx-ayu-42" in by_label["job_active"]["stdout"]
    assert by_label["job_active"]["returncode"] == 0
    assert "lx-ayu-42" in by_label["queue_all"]["stdout"]
    assert "lx-ayu-3" in by_label["queue_all"]["stdout"]
    assert "device for lx-ayu:" in by_label["device"]["stdout"]
    assert "PreserveJobHistory" in by_label["server"]["stdout"]
    assert "unknown" in body["diagnostics"]["note"]

    assert created.status_code == 202
    created_commands = {item["label"]: item for item in created.json()["diagnostics"]["commands"]}
    assert "request id is lx-ayu-43" in created_commands["submit"]["stdout"]
    submit_argv = created_commands["submit"]["argv"]
    assert submit_argv[0] == "/bin/bash"
    assert submit_argv[1].endswith("print_samba.sh")
    assert submit_argv[2] == "lx-ayu"
    assert submit_argv[3].endswith(".prn")
    assert len(submit_argv) == 4
    assert "device for lx-ayu:" in created_commands["device"]["stdout"]


def test_trimmed_printer_name(client):
    response = post_print(client, printer=" lx-ayu ")
    assert response.status_code == 202
    assert response.json()["printer"] == "lx-ayu"


def test_content_length_over_the_limit_is_refused(make_client):
    with make_client(max_upload_bytes=8) as client:
        response = client.post(
            "/api/print",
            headers={
                **AUTH,
                "content-type": "multipart/form-data; boundary=bound",
                "content-length": "999999",
            },
            content=b"",
        )
    assert response.status_code == 413
    assert "8 byte limit" in response.json()["detail"]
