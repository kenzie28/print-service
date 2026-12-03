# Print service

Other services send a raw `.prn` file and a CUPS queue name. This API hands the bytes to that queue unchanged. It does not add printers and it does not wait for the paper to come out. CUPS already has the workstation queues on port 631.

A `.prn` for these Epson pin printers is a finished ESC/P stream. The 9-pin and 24-pin queues would rewrite it if it went through the driver, so every job is submitted as:

```bash
lp -d lx-ayu -o raw -t "<title>" /path/to/job.prn
```

The call returns when CUPS has accepted the job. A dot-matrix page can take a long time, and a printer that is switched off can hold the job. The response includes the queue state. If the queue is disabled or not accepting jobs, the API returns 409 and does not submit.

`LQ-Minar` is the 24-pin queue. The `lx-*` names are 9-pin. The caller picks the queue. A 24-pin file sent to a 9-pin queue is accepted and will look wrong on paper.

These two queues from the CUPS admin page are refused:

- `lx_ayu_webserver` is a driverless second queue for the same machine as `lx-ayu`. Send raw `.prn` jobs to `lx-ayu`.
- `EPSON_L5290_Series` is a driverless inkjet, not a pin printer.

## Call

```bash
curl -sS -X POST "http://<print-host>:8048/api/print" \
  -H "X-Api-Key: $API_KEY" \
  -H "Idempotency-Key: invoice-2026-00042" \
  -F "printer=lx-ayu" \
  -F "title=Invoice 00042" \
  -F "file=@slip.prn"
```

`202` body:

```json
{
  "job_id": "lx-ayu-42",
  "printer": "lx-ayu",
  "printer_state": "idle",
  "accepting": true,
  "replayed": false
}
```

Send `Idempotency-Key` on every call. The same key and the same file return the original job instead of printing again. The same key with a different file or printer returns 409. A retry that never got a response can otherwise print the slip twice.

`GET /api/printers` lists the allowlist with the live CUPS state. A name this server does not have is `missing`. `GET /api/jobs/lx-ayu-42` reads CUPS history and returns `queued`, `completed`, or `unknown`. CUPS drops old history, so an old id comes back as `unknown`. `GET /healthz` does not need the API key and returns 200 only while the scheduler answers.

`X-Api-Key` is required on every `/api/` route. The value is `API_KEY` in `docker/.env`. Keep port 8048 on the internal network.

The konsinyasi backend is the caller. Both compose projects join the Docker network `b2b-print`, and the backend calls `http://print-service:8048` with `PRINT_SERVICE_API_KEY` from the backend `docker/.env`. On the server this repo sits next to `b2b-system`. `./deploy.sh` creates the network and uses that backend key as `API_KEY`, so a fresh checkout does not invent a second key.

## Queues

9-pin: `lx-ati`, `lx-ayu`, `lx-diana`, `lx-eka`, `lx-erni`, `lx-fitri`, `lx-indah`, `lx-lisa`, `lx-mindo`, `lx-nardi`, `lx-nurul`, `lx-parni`, `lx-pbb`, `lx-ratna`, `lx-risti`, `lx-salsa`, `lx-lely`, `lx-lili`

24-pin: `LQ-Minar`

The list is `docker/printers.allow`. Add a pin queue there and run `./deploy.sh --restart`. A new name is not a code change.

## Deploy

Run this on the server that already has the printers in CUPS. This checkout cannot reach that machine.

```bash
cd docker
./deploy.sh
```

`./deploy.sh` creates `docker/.env` from the example, generates `API_KEY` when it is blank, pulls the Python image from AWS Public ECR (Docker Hub often times out from this region), builds the app image, and curls `/healthz`.

```bash
./deploy.sh --status
./deploy.sh --logs
./deploy.sh --restart
./deploy.sh --down
```

`--down` keeps the idempotency volume. The host port defaults to **8048** (`PRINT_PORT`). 8028 and 8038 are already used by hrd-system and b2b-system.

Before the container starts, the socket has to be there:

```bash
ls -l /run/cups/cups.sock
lpstat -r
lpstat -p
```

`/healthz` fails when that socket is missing or cupsd will not accept the container. `ls -l` should show a socket. If the mode is not world-accessible, the container still runs as root so it can open a root-owned socket. If CUPS is restarted, the socket inode changes and the mount goes stale. `./deploy.sh --restart` attaches the new socket.

A job that CUPS refuses, including a server that rejects raw printing, comes back as `502` with the `lp` error. The fix is the host CUPS configuration. This service does not rewrite the queues.

## Tests

The tests do not need a printer. They put fake `lp` and `lpstat` programs on `PATH`.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
```
