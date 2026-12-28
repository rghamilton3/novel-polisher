#!/usr/bin/env bash
# One-time setup on Linux: creates listen_env/ next to app.py and installs the Python packages into it.
# Speech (Listen tab, audiobook export) is optional: ./setup_linux.sh --listen
# Run it again at any time to repair or update the packages. Pick a Python yourself with: PYTHON=/path/to/python3.13 ./setup_linux.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

supported() {  # kokoro-onnx / onnxruntime have no packages for other versions
    "$1" -c 'import sys, venv, ensurepip; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 14))' >/dev/null 2>&1
}

py="${PYTHON:-}"
if [ -z "$py" ]; then
    for c in python3.13 python3.14 python3.12 python3.11 /usr/bin/python3 python3; do
        if command -v "$c" >/dev/null 2>&1 && supported "$c"; then py="$c"; break; fi
    done
fi
if [ -z "$py" ]; then
    echo "No suitable Python found. Install Python 3.11 to 3.14 with venv support (Debian/Ubuntu: sudo apt install python3 python3-venv)." >&2
    exit 1
fi

if ! listen_env/bin/python -c 'import pip' >/dev/null 2>&1; then
    if [ -e listen_env ]; then
        echo "listen_env exists but does not work on this system. Move or delete it, then run this again." >&2
        exit 1
    fi
    echo "Creating listen_env with $("$py" --version) ..."
    "$py" -m venv listen_env
fi
echo "Installing packages into listen_env ..."
listen_env/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt
if [ "${1:-}" = "--listen" ]; then
    listen_env/bin/python -m pip install --quiet --disable-pip-version-check -r requirements-listen.txt
    command -v ffmpeg >/dev/null 2>&1 || echo "Note: ffmpeg was not found. Audiobook export needs it (for example: sudo apt install ffmpeg)."
fi
echo "SETUP OK"
