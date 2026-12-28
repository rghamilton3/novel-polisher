#!/usr/bin/env bash
# Opens the setup page (Ollama, language model, voice files, updates), then starts Novel Polisher in the background.
# Settings: update_settings.json. Stop Novel Polisher with its Quit button.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
listen_env/bin/python -c 'import flask' >/dev/null 2>&1 || bash ./setup_linux.sh
exec listen_env/bin/python updater.py "$@"
