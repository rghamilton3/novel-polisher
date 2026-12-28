#!/usr/bin/env bash
# Opens the setup page (Ollama, language model, voice files, updates), then starts Novel Polisher in the background.
# Settings: update_settings.json. Stop Novel Polisher with the tray icon or its Quit button.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
if ! listen_env/bin/python -c 'import flask, dbus_fast' >/dev/null 2>&1; then
    # the tray icon package is optional: without it (for example offline) the program still starts
    bash ./setup_linux.sh || listen_env/bin/python -c 'import flask'
fi
exec listen_env/bin/python updater.py "$@"
