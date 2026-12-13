#!/bin/bash
# DPR Validation Assistant: start the graphical interface and open it in the browser.
# Double-click the desktop icon, or run this file. Close the terminal window (or press Ctrl+C) to stop.
HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$HERE" || exit 1
PY="$HERE/../Hvenv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"
PORT=8501
if curl -s -o /dev/null "http://127.0.0.1:$PORT/_stcore/health"; then
    xdg-open "http://127.0.0.1:$PORT" >/dev/null 2>&1 &     # already running: just show it
    exit 0
fi
echo "Starting DPR Validation Assistant on http://127.0.0.1:$PORT ..."
exec "$PY" -m dprcheck.cli ui --port "$PORT" --open
