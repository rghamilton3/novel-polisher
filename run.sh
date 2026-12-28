#!/usr/bin/env bash
# Starts Novel Polisher in this terminal and opens it in the browser. Stop it with Ctrl+C, the tray icon or the Quit button.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
if ! listen_env/bin/python -c 'import flask, dbus_fast' >/dev/null 2>&1; then
    # the tray icon package is optional: without it (for example offline) the program still starts
    bash ./setup_linux.sh || listen_env/bin/python -c 'import flask'
fi
exec listen_env/bin/python app.py "$@"
