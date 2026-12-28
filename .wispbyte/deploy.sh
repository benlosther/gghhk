#!/bin/sh
# Wispbyte startup hook - runs before the panel's pip install + bot.py.
# Downloads Playwright's chromium and (if needed) its system libraries
# into the home directory, without root. Safe to run over and over.

cd /home/container 2>/dev/null || cd "$(dirname "$0")/.." 2>/dev/null || true

PY=/usr/local/bin/python
[ -x "$PY" ] || PY=$(command -v python3 || command -v python)
if [ -z "$PY" ]; then
  echo "[deploy] python not found"
  exit 0
fi

# playwright package must exist before we can download its browser
if ! "$PY" -c "import playwright" >/dev/null 2>&1; then
  echo "[deploy] installing python requirements first"
  "$PY" -m pip install -q --prefix .local -r requirements.txt || true
fi

echo "[deploy] checking chromium..."
"$PY" bootstrap.py || echo "[deploy] browser setup reported a problem, bot will retry at start"

exit 0
