#!/usr/bin/env bash
# Starts Novel Polisher in this terminal and opens it in the browser. Stop it with Ctrl+C or the Quit button.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
listen_env/bin/python -c 'import flask' >/dev/null 2>&1 || bash ./setup_linux.sh
exec listen_env/bin/python app.py "$@"
