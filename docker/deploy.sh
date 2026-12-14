#!/usr/bin/env bash
# =============================================================================
# Deploy the print service.
# =============================================================================
# Builds and starts the API that submits raw .prn files to the CUPS queues
# on this machine. The host CUPS directory (default /run/cups) is mounted
# into the container, so a socket cupsd recreates stays visible.
# Idempotency data is kept in the print-data volume.
#
# Usage:
#   ./deploy.sh              # build the image and start
#   ./deploy.sh --build      # same as a normal start; rebuilds the image
#   ./deploy.sh --down       # stop and remove the container (keeps the volume)
#   ./deploy.sh --restart    # restart the container without rebuilding
#   ./deploy.sh --status     # show container status
#   ./deploy.sh --logs       # follow logs (Ctrl+C to stop)
#   ./deploy.sh --help
#
# Prerequisites: Docker with the Compose plugin, and cupsd on this machine.
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_PATH="${SCRIPT_DIR}/$(basename "${BASH_SOURCE[0]}")"
cd "${SCRIPT_DIR}"

ENV_FILE="${SCRIPT_DIR}/.env"
ENV_EXAMPLE="${SCRIPT_DIR}/.env.example"
COMPOSE_FILE="${SCRIPT_DIR}/docker-compose.yml"
COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-docker-print-service}"

DO_BUILD=false
DO_DOWN=false
DO_RESTART=false
DO_STATUS=false
DO_LOGS=false

usage() {
    sed -n '2,20p' "${SCRIPT_PATH}" | sed 's/^# \?//'
    exit 0
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --build|-b)
            DO_BUILD=true
            shift
            ;;
        --down|-d)
            DO_DOWN=true
            shift
            ;;
        --restart|-r)
            DO_RESTART=true
            shift
            ;;
        --status|-s)
            DO_STATUS=true
            shift
            ;;
        --logs|-l)
            DO_LOGS=true
            shift
            ;;
        --help|-h)
            usage
            ;;
        -*)
            echo "Unknown option: $1"
            echo "Use --help for usage."
            exit 1
            ;;
        *)
            echo "Error: unexpected argument: $1"
            echo "Use --help for usage."
            exit 1
            ;;
    esac
done

if ! command -v docker >/dev/null 2>&1; then
    echo "Error: docker is not installed."
    exit 1
fi

if ! docker info >/dev/null 2>&1; then
    echo "Error: Docker daemon is not running."
    exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
    echo "Error: Docker Compose plugin is not available."
    exit 1
fi

compose() {
    docker compose -p "${COMPOSE_PROJECT_NAME}" --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" "$@"
}

env_value() {
    local key="$1"
    local default="${2:-}"
    local value=""
    if [[ -f "${ENV_FILE}" ]]; then
        value="$(grep -E "^${key}=" "${ENV_FILE}" | head -n1 | cut -d'=' -f2- || true)"
    fi
    echo "${value:-${default}}"
}

set_env_var() {
    local key="$1"
    local value="$2"
    if grep -qE "^${key}=" "${ENV_FILE}"; then
        sed -i.bak "s|^${key}=.*|${key}=${value}|" "${ENV_FILE}" && rm -f "${ENV_FILE}.bak"
    else
        echo "${key}=${value}" >> "${ENV_FILE}"
    fi
}

ensure_env_var() {
    local key="$1"
    local generated_value="$2"
    if [[ -n "$(env_value "${key}")" ]]; then
        return
    fi
    set_env_var "${key}" "${generated_value}"
    echo "==> Generated a random value for ${key} in docker/.env"
}

ensure_env_default() {
    local key="$1"
    local default_value="$2"
    if [[ -n "$(env_value "${key}")" ]]; then
        return
    fi
    set_env_var "${key}" "${default_value}"
    echo "==> Set ${key}=${default_value} in docker/.env"
}

random_hex() {
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex 32
    else
        head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'
    fi
}

pull_image() {
    local image="$1"
    local attempt
    for attempt in 1 2 3 4 5; do
        echo "==> Pulling ${image} (attempt ${attempt}/5)..."
        if docker pull "${image}"; then
            return 0
        fi
        echo "    pull failed, retrying in $((attempt * 5))s..."
        sleep $((attempt * 5))
    done
    return 1
}

ensure_image() {
    local ecr_image="$1"
    local hub_image="$2"
    if docker image inspect "${ecr_image}" >/dev/null 2>&1; then
        echo "==> Using local image ${ecr_image}"
        return 0
    fi
    if docker image inspect "${hub_image}" >/dev/null 2>&1; then
        echo "==> Tagging local ${hub_image} as ${ecr_image}"
        docker tag "${hub_image}" "${ecr_image}"
        return 0
    fi
    if pull_image "${ecr_image}"; then
        return 0
    fi
    echo "==> ECR pull failed; trying Docker Hub ${hub_image}..."
    if pull_image "${hub_image}"; then
        docker tag "${hub_image}" "${ecr_image}"
        return 0
    fi
    echo "Error: could not pull ${ecr_image} or ${hub_image}." >&2
    echo "Check outbound HTTPS to public.ecr.aws and registry-1.docker.io." >&2
    return 1
}

enforce_restart_always() {
    local ids
    ids="$(compose ps -aq)"
    if [[ -z "${ids}" ]]; then
        echo "WARNING: no containers found to set restart=always."
        return
    fi
    # shellcheck disable=SC2086
    docker update --restart=always ${ids} >/dev/null
    echo "==> Restart policy:"
    # shellcheck disable=SC2086
    docker inspect --format '  {{slice .Name 1}} {{.HostConfig.RestartPolicy.Name}}' ${ids}
}

require_env_file() {
    if [[ ! -f "${ENV_FILE}" ]]; then
        echo "Error: docker/.env not found. Run ./deploy.sh first."
        exit 1
    fi
}

load_env_exports() {
    API_KEY="$(env_value API_KEY)"
    PRINT_PORT="$(env_value PRINT_PORT 8048)"
    CUPS_SOCKET="$(env_value CUPS_SOCKET /run/cups/cups.sock)"
    CUPS_RUN_DIR="$(env_value CUPS_RUN_DIR "$(dirname "${CUPS_SOCKET}")")"
    CUPS_SERVER="$(env_value CUPS_SERVER /run/cups/cups.sock)"
    MAX_UPLOAD_BYTES="$(env_value MAX_UPLOAD_BYTES 20971520)"
    IDEMPOTENCY_TTL_HOURS="$(env_value IDEMPOTENCY_TTL_HOURS 24)"
    PYTHON_IMAGE="$(env_value PYTHON_IMAGE public.ecr.aws/docker/library/python:3.12-slim)"
    export API_KEY PRINT_PORT CUPS_SOCKET CUPS_RUN_DIR CUPS_SERVER MAX_UPLOAD_BYTES IDEMPOTENCY_TTL_HOURS PYTHON_IMAGE
}

require_cups_socket() {
    if [[ -d "${CUPS_SOCKET}" && ! -L "${CUPS_SOCKET}" ]]; then
        echo "Error: ${CUPS_SOCKET} is a directory, so CUPS cannot create its socket." >&2
        echo "Stop the print container, remove that directory, then start CUPS again." >&2
        case "${CUPS_SOCKET}" in
            /run/cups/*|/var/run/cups/*)
                echo "  docker stop print-service" >&2
                echo "  rm -rf ${CUPS_SOCKET}" >&2
                echo "  systemctl restart cups.socket cups.service" >&2
                ;;
        esac
        exit 1
    fi
    if [[ ! -d "${CUPS_RUN_DIR}" ]]; then
        echo "Error: CUPS directory ${CUPS_RUN_DIR} is not present." >&2
        echo "Run this on the machine where the printers are already in CUPS." >&2
        exit 1
    fi
    if [[ ! -S "${CUPS_SOCKET}" ]]; then
        echo "Error: CUPS socket ${CUPS_SOCKET} is not present." >&2
        echo "Run this on the machine where the printers are already in CUPS." >&2
        echo "Check: ls -l ${CUPS_SOCKET}" >&2
        echo "Fix:   sudo ${SCRIPT_DIR}/ensure-cups.sh" >&2
        exit 1
    fi
    if command -v lpstat >/dev/null 2>&1 \
        && ! CUPS_SERVER="${CUPS_SOCKET}" lpstat -r 2>/dev/null | grep -qi 'scheduler is running'; then
        echo "Error: the socket exists but the CUPS scheduler is not running." >&2
        echo "Fix:   sudo ${SCRIPT_DIR}/ensure-cups.sh" >&2
        exit 1
    fi
}

PRINT_NETWORK="b2b-print"

# This repo is deployed beside b2b-system, not inside it. The nested path
# still works when print-service lives in that checkout.
find_backend_env() {
    local candidate
    local -a candidates=()
    if [[ -n "${BACKEND_ENV_FILE:-}" ]]; then
        candidates+=("${BACKEND_ENV_FILE}")
    fi
    candidates+=(
        "${SCRIPT_DIR}/../../docker/.env"
        "${SCRIPT_DIR}/../../b2b-system/docker/.env"
        "${SCRIPT_DIR}/../../konsinyasi/docker/.env"
        "/root/b2b-system/docker/.env"
        "/root/konsinyasi/docker/.env"
    )
    for candidate in "${candidates[@]}"; do
        if [[ -f "${candidate}" ]] && grep -qE '^(DJANGO_SECRET_KEY|MYSQL_DATABASE|PRINT_SERVICE_API_KEY)=' "${candidate}"; then
            echo "${candidate}"
            return 0
        fi
    done
    return 1
}

ensure_print_network() {
    if docker network inspect "${PRINT_NETWORK}" >/dev/null 2>&1; then
        return
    fi
    echo "==> Creating Docker network ${PRINT_NETWORK}"
    docker network create "${PRINT_NETWORK}"
}

# The backend env is the key the running site already sends. A blank API_KEY
# takes that value instead of inventing a second key the backend will reject.
adopt_backend_key() {
    local backend_env backend_key current
    backend_env="$(find_backend_env || true)"
    if [[ -z "${backend_env}" ]]; then
        echo "==> Backend docker/.env not found. Set BACKEND_ENV_FILE to the b2b-system docker/.env."
        return 0
    fi
    backend_key="$(grep -E '^PRINT_SERVICE_API_KEY=' "${backend_env}" | head -n1 | cut -d= -f2- | tr -d '\r' || true)"
    if [[ -z "${backend_key}" ]]; then
        return 0
    fi
    current="$(env_value API_KEY)"
    if [[ "${current}" == "${backend_key}" ]]; then
        return 0
    fi
    set_env_var "API_KEY" "${backend_key}"
    if [[ -z "${current}" ]]; then
        echo "==> Set API_KEY from PRINT_SERVICE_API_KEY in ${backend_env}"
    else
        echo "==> Updated API_KEY to match PRINT_SERVICE_API_KEY in ${backend_env}"
    fi
}

sync_backend_key() {
    local key="$1"
    local backend_env
    backend_env="$(find_backend_env || true)"
    if [[ -z "${key}" || -z "${backend_env}" ]]; then
        return 0
    fi
    if grep -qE '^PRINT_SERVICE_URL=' "${backend_env}"; then
        sed -i.bak 's|^PRINT_SERVICE_URL=.*|PRINT_SERVICE_URL=http://print-service:8048|' "${backend_env}" && rm -f "${backend_env}.bak"
    else
        echo 'PRINT_SERVICE_URL=http://print-service:8048' >> "${backend_env}"
    fi
    local current=""
    current="$(grep -E '^PRINT_SERVICE_API_KEY=' "${backend_env}" | head -n1 | cut -d= -f2- | tr -d '\r' || true)"
    if [[ -z "${current}" ]]; then
        if grep -qE '^PRINT_SERVICE_API_KEY=' "${backend_env}"; then
            sed -i.bak "s|^PRINT_SERVICE_API_KEY=.*|PRINT_SERVICE_API_KEY=${key}|" "${backend_env}" && rm -f "${backend_env}.bak"
        else
            echo "PRINT_SERVICE_API_KEY=${key}" >> "${backend_env}"
        fi
        echo "==> Wrote PRINT_SERVICE_API_KEY into ${backend_env}"
    fi
}

wait_for_health() {
    local port="$1"
    local attempt
    echo ""
    echo "==> Waiting for http://127.0.0.1:${port}/healthz"
    if ! command -v curl >/dev/null 2>&1; then
        echo "    WARNING: curl is not installed; skipped the HTTP check."
        return 0
    fi
    for attempt in $(seq 1 30); do
        if curl -fsS "http://127.0.0.1:${port}/healthz" >/dev/null 2>&1; then
            echo "    healthz OK"
            return 0
        fi
        sleep 2
    done
    echo "    FAIL: /healthz did not become ready. CUPS may be refusing the socket." >&2
    compose logs --tail 80 print-service >&2 || true
    exit 1
}

print_urls() {
    local port
    port="$(env_value PRINT_PORT 8048)"
    echo ""
    echo "=============================================="
    echo "Deploy complete!"
    echo "=============================================="
    echo ""
    echo "  Print API:  http://localhost:${port}/api/print"
    echo "  Health:     http://localhost:${port}/healthz"
    echo "  Printers:   http://localhost:${port}/api/printers"
    echo ""
    echo "Callers send X-Api-Key. The value is API_KEY in docker/.env."
    echo "A normal start rebuilds the app image. --build does the same."
    echo ""
    echo "Useful commands:"
    echo "  ./deploy.sh --status"
    echo "  ./deploy.sh --logs"
    echo "  ./deploy.sh --restart"
    echo "  ./deploy.sh --down"
    echo "=============================================="
}

if [[ "${DO_STATUS}" == true ]]; then
    require_env_file
    load_env_exports
    compose ps
    echo ""
    ids="$(compose ps -aq)"
    if [[ -n "${ids}" ]]; then
        echo "Restart policies:"
        # shellcheck disable=SC2086
        docker inspect --format '  {{slice .Name 1}} {{.HostConfig.RestartPolicy.Name}}' ${ids}
    fi
    exit 0
fi

if [[ "${DO_LOGS}" == true ]]; then
    require_env_file
    load_env_exports
    compose logs -f
    exit 0
fi

if [[ "${DO_DOWN}" == true ]]; then
    require_env_file
    load_env_exports
    echo "==> Stopping the print service..."
    compose down
    echo "Container stopped. The idempotency volume was kept."
    exit 0
fi

if [[ ! -f "${ENV_FILE}" ]]; then
    if [[ ! -f "${ENV_EXAMPLE}" ]]; then
        echo "Error: neither docker/.env nor docker/.env.example found."
        exit 1
    fi
    echo "==> Creating docker/.env from .env.example..."
    cp "${ENV_EXAMPLE}" "${ENV_FILE}"
fi

adopt_backend_key
ensure_env_var "API_KEY" "$(random_hex)"
ensure_env_default "PRINT_PORT" "8048"
ensure_env_default "CUPS_SOCKET" "/run/cups/cups.sock"
ensure_env_default "CUPS_RUN_DIR" "$(dirname "$(env_value CUPS_SOCKET /run/cups/cups.sock)")"
ensure_env_default "CUPS_SERVER" "/run/cups/cups.sock"
ensure_env_default "MAX_UPLOAD_BYTES" "20971520"
ensure_env_default "IDEMPOTENCY_TTL_HOURS" "24"
ensure_env_default "PYTHON_IMAGE" "public.ecr.aws/docker/library/python:3.12-slim"
load_env_exports
ensure_print_network
sync_backend_key "${API_KEY}"
require_cups_socket

if [[ "${DO_RESTART}" == true ]]; then
    echo "==> Restarting the print service..."
    compose up -d --no-build --remove-orphans
    compose restart
    enforce_restart_always
    wait_for_health "${PRINT_PORT}"
    compose ps
    print_urls
    exit 0
fi

if [[ ! -f "${SCRIPT_DIR}/printers.allow" ]]; then
    echo "Error: docker/printers.allow is missing." >&2
    exit 1
fi

echo "=============================================="
echo "Deploying print service"
echo "=============================================="
echo "API:    http://localhost:$(env_value PRINT_PORT 8048)"
echo "CUPS:   ${CUPS_RUN_DIR} (socket ${CUPS_SOCKET})"
if [[ "${DO_BUILD}" == true ]]; then
    echo "Mode:   --build"
else
    echo "Mode:   build and start"
fi
echo "=============================================="

echo "==> Ensuring the Python base image is present..."
ensure_image "${PYTHON_IMAGE}" "python:3.12-slim"

echo "==> Building the app image..."
if docker compose build --help 2>/dev/null | grep -Eq -- '--pull.*(never|missing)'; then
    compose build --pull never
else
    compose build
fi

echo "==> Starting the container..."
set +e
compose up -d --remove-orphans --no-build
up_status=$?
set -e
if [[ "${up_status}" -ne 0 ]]; then
    echo "==> Container did not start cleanly. Recent logs:" >&2
    compose logs --tail 80 print-service >&2 || true
    exit 1
fi

enforce_restart_always

wait_for_health "${PRINT_PORT}"

echo ""
echo "==> Service status:"
compose ps
print_urls
