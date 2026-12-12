#!/usr/bin/env bash

set -Eeuo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${POSTHUMOUS_VENV:-${PROJECT_DIR}/.venv}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
HOST="${POSTHUMOUS_HOST:-127.0.0.1}"
PORT="${POSTHUMOUS_PORT:-8000}"
OLLAMA_PID=""

log() {
    printf '[posthumous] %s\n' "$*"
}

die() {
    printf '[posthumous] Error: %s\n' "$*" >&2
    exit 1
}

ollama_is_ready() {
    "${VENV_DIR}/bin/python" -c '
import os
import urllib.request

url = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/") + "/api/tags"
try:
    with urllib.request.urlopen(url, timeout=1) as response:
        raise SystemExit(0 if response.status == 200 else 1)
except Exception:
    raise SystemExit(1)
' >/dev/null 2>&1
}

cleanup() {
    if [[ -n "${OLLAMA_PID}" ]] && kill -0 "${OLLAMA_PID}" 2>/dev/null; then
        log "Stopping the Ollama process started by this script..."
        kill "${OLLAMA_PID}" 2>/dev/null || true
        wait "${OLLAMA_PID}" 2>/dev/null || true
    fi
}

trap cleanup EXIT INT TERM
cd "${PROJECT_DIR}"

if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
    command -v "${PYTHON_BIN}" >/dev/null 2>&1 \
        || die "${PYTHON_BIN} was not found. Install Python 3.12 or newer and try again."
    log "Creating virtual environment at ${VENV_DIR}..."
    "${PYTHON_BIN}" -m venv "${VENV_DIR}" \
        || die "Could not create the virtual environment. Install your system's python3-venv package and try again."
fi

"${VENV_DIR}/bin/python" -c 'import sys; raise SystemExit(sys.version_info < (3, 12))' \
    || die "Python 3.12 or newer is required."

REQUIREMENTS_MARKER="${VENV_DIR}/.posthumous-requirements-installed"
if [[ ! -f "${REQUIREMENTS_MARKER}" ]] \
    || [[ "${PROJECT_DIR}/requirements.txt" -nt "${REQUIREMENTS_MARKER}" ]] \
    || ! "${VENV_DIR}/bin/python" -c 'import bs4, django, feedparser, numpy, requests' >/dev/null 2>&1; then
    log "Installing Python dependencies..."
    "${VENV_DIR}/bin/python" -m pip install -r "${PROJECT_DIR}/requirements.txt"
    touch "${REQUIREMENTS_MARKER}"
fi

if [[ "${POSTHUMOUS_SKIP_OLLAMA:-0}" != "1" ]] && ! ollama_is_ready; then
    command -v ollama >/dev/null 2>&1 \
        || die "Ollama is not running and the ollama command was not found. Install Ollama, or set POSTHUMOUS_SKIP_OLLAMA=1 to start without generation support."

    log "Starting Ollama..."
    ollama serve >"${PROJECT_DIR}/.ollama.log" 2>&1 &
    OLLAMA_PID=$!

    for _ in {1..30}; do
        ollama_is_ready && break
        kill -0 "${OLLAMA_PID}" 2>/dev/null \
            || die "Ollama exited during startup. See ${PROJECT_DIR}/.ollama.log."
        sleep 0.5
    done

    ollama_is_ready \
        || die "Ollama did not become ready. See ${PROJECT_DIR}/.ollama.log."
fi

log "Preparing the database..."
"${VENV_DIR}/bin/python" manage.py migrate --noinput
"${VENV_DIR}/bin/python" manage.py seed_roster

log "Studio ready at http://${HOST}:${PORT}/ (press Ctrl-C to stop)"
"${VENV_DIR}/bin/python" manage.py runserver --noreload "${HOST}:${PORT}"
