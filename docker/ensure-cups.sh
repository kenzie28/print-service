#!/usr/bin/env bash
# =============================================================================
# Keep the host CUPS scheduler running. Run once on the print server, as root:
#   sudo ./ensure-cups.sh
# =============================================================================
# - removes a directory left at /run/cups/cups.sock (it stops cupsd listening)
# - enables cups.socket and cups.service so they start on every boot
# - adds a systemd drop-in that restarts cupsd if it crashes
# - checks that lpstat -r reports the scheduler as running
# - installs a systemd timer that runs this check every minute and repairs
#   CUPS by itself when the scheduler stops answering
# Safe to run again.
#
#   sudo ./ensure-cups.sh                       # repair now, install watchdog
#   sudo ./ensure-cups.sh --check               # what the timer runs
#   sudo ./ensure-cups.sh --uninstall-watchdog
# =============================================================================

set -euo pipefail

SOCKET="${CUPS_SOCKET:-/run/cups/cups.sock}"
DROPIN_DIR=/etc/systemd/system/cups.service.d
DROPIN="${DROPIN_DIR}/10-print-service-restart.conf"
INSTALLED_SCRIPT=/usr/local/sbin/print-service-ensure-cups
WATCHDOG_UNIT=print-service-cups-watchdog
UNIT_DIR=/etc/systemd/system
MODE="${1:-install}"

scheduler_running() {
    [[ -S "${SOCKET}" ]] \
        && CUPS_SERVER="${SOCKET}" timeout 10 lpstat -r 2>/dev/null | grep -qi 'scheduler is running'
}

# The host scheduler can be fine while the container still talks to an old,
# deleted socket (for example after the nightly logrotate restart of cupsd).
# Check from inside the container too; a restart re-binds the mount.
CONTAINER="${PRINT_CONTAINER:-print-service}"

container_sees_scheduler() {
    timeout 15 docker exec "${CONTAINER}" lpstat -r 2>/dev/null | grep -qi 'scheduler is running'
}

repair_container() {
    local running
    running="$(docker inspect -f '{{.State.Running}}' "${CONTAINER}" 2>/dev/null || true)"
    if [[ -z "${running}" ]]; then
        return 0  # container not deployed on this machine
    fi
    if [[ "${running}" != "true" ]]; then
        echo "==> ${CONTAINER} is stopped; starting it."
        docker start "${CONTAINER}" >/dev/null
        return 0
    fi
    if container_sees_scheduler; then
        return 0
    fi
    echo "==> Host CUPS is running but ${CONTAINER} cannot reach it; restarting the container."
    docker restart "${CONTAINER}" >/dev/null
    sleep 3
    if container_sees_scheduler; then
        echo "==> ${CONTAINER} reaches the scheduler again."
    else
        echo "WARNING: ${CONTAINER} still cannot reach the scheduler after a restart." >&2
        echo "Mounts: $(docker inspect -f '{{json .Mounts}}' "${CONTAINER}")" >&2
        return 1
    fi
}

install_watchdog() {
    local self
    self="$(readlink -f "${BASH_SOURCE[0]}")"
    if [[ "${self}" != "${INSTALLED_SCRIPT}" ]]; then
        install -m 0755 "${self}" "${INSTALLED_SCRIPT}"
    fi
    printf '%s\n' \
        '[Unit]' \
        'Description=Repair CUPS for the print-service container when the scheduler is down' \
        '' \
        '[Service]' \
        'Type=oneshot' \
        "Environment=CUPS_SOCKET=${SOCKET}" \
        "ExecStart=${INSTALLED_SCRIPT} --check" \
        > "${UNIT_DIR}/${WATCHDOG_UNIT}.service"
    printf '%s\n' \
        '[Unit]' \
        'Description=Check the CUPS scheduler every minute' \
        '' \
        '[Timer]' \
        'OnBootSec=1min' \
        'OnUnitActiveSec=1min' \
        'AccuracySec=10s' \
        '' \
        '[Install]' \
        'WantedBy=timers.target' \
        > "${UNIT_DIR}/${WATCHDOG_UNIT}.timer"
    systemctl daemon-reload
    systemctl enable --now "${WATCHDOG_UNIT}.timer" >/dev/null
    echo "==> Watchdog installed: ${WATCHDOG_UNIT}.timer (every minute)"
    echo "    Repairs are logged: journalctl -u ${WATCHDOG_UNIT} --no-pager"
}

case "${MODE}" in
    install|--check|--uninstall-watchdog) ;;
    *) echo "Usage: $0 [--check|--uninstall-watchdog]" >&2; exit 1 ;;
esac

if [[ "${EUID}" -ne 0 ]]; then
    echo "Run as root: sudo $0" >&2
    exit 1
fi

if ! command -v systemctl >/dev/null 2>&1; then
    echo "Error: systemd is not available on this machine." >&2
    exit 1
fi

if [[ "${MODE}" == "--uninstall-watchdog" ]]; then
    systemctl disable --now "${WATCHDOG_UNIT}.timer" 2>/dev/null || true
    rm -f "${UNIT_DIR}/${WATCHDOG_UNIT}.timer" "${UNIT_DIR}/${WATCHDOG_UNIT}.service" "${INSTALLED_SCRIPT}"
    systemctl daemon-reload
    echo "==> Watchdog removed."
    exit 0
fi

if [[ "${MODE}" == "--check" ]]; then
    if scheduler_running; then
        repair_container
        exit $?
    fi
    echo "CUPS scheduler is not answering; repairing."
fi

if ! systemctl list-unit-files cups.service 2>/dev/null | grep -q '^cups.service'; then
    echo "Error: CUPS is not installed (no cups.service)." >&2
    echo "Install it with: apt-get install cups" >&2
    exit 1
fi

if [[ -d "${SOCKET}" && ! -L "${SOCKET}" ]]; then
    echo "==> ${SOCKET} is a directory; removing it so cupsd can listen."
    docker stop "${CONTAINER}" >/dev/null 2>&1 || true
    rm -rf "${SOCKET}"
fi

if [[ ! -f "${DROPIN}" ]]; then
    echo "==> Installing ${DROPIN} (restart cupsd if it crashes)"
    mkdir -p "${DROPIN_DIR}"
    printf '%s\n' \
        '[Unit]' \
        'StartLimitIntervalSec=0' \
        '' \
        '[Service]' \
        'Restart=on-failure' \
        'RestartSec=5' \
        > "${DROPIN}"
    systemctl daemon-reload
fi

echo "==> Enabling and restarting CUPS"
if systemctl list-unit-files cups.socket 2>/dev/null | grep -q '^cups.socket'; then
    systemctl enable cups.socket
    systemctl restart cups.socket
fi
systemctl enable cups.service
systemctl restart cups.service

repaired=false
for _ in $(seq 1 15); do
    if scheduler_running; then
        repaired=true
        break
    fi
    sleep 1
done

if [[ "${MODE}" == "install" ]]; then
    # Install even when this repair failed, so the timer keeps retrying.
    install_watchdog
fi

if [[ "${repaired}" == true ]]; then
    echo "==> lpstat -r: scheduler is running"
    ls -l "${SOCKET}"
    repair_container || exit 1
    exit 0
fi

echo "FAIL: the scheduler is still not running. Recent cupsd log:" >&2
systemctl --no-pager status cups.service >&2 || true
journalctl -u cups.service -n 50 --no-pager >&2 || true
exit 1
