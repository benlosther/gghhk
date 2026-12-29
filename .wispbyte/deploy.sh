#!/bin/sh
# Wispbyte deploy hook - runs before the panel starts the python file.
#
# Keep this fast and non-fatal: python deps only. The chromium download used to
# happen here, which made the first boot look like a crash on small/free panels.
# The bot itself installs the browser in the background after it is online.

cd /home/container 2>/dev/null || cd "$(dirname "$0")/.." 2>/dev/null || true

PY=/usr/local/bin/python
[ -x "$PY" ] || PY=$(command -v python3 || command -v python)
if [ -z "$PY" ]; then
  echo "[deploy] python not found"
  exit 0
fi

if "$PY" -c "import aiogram, playwright, pypdf" >/dev/null 2>&1; then
  echo "[deploy] python deps already installed"
  exit 0
fi

echo "[deploy] installing python requirements"
"$PY" -m pip install -q --disable-pip-version-check --no-cache-dir -r requirements.txt 2>/dev/null \
  || "$PY" -m pip install -q --disable-pip-version-check --no-cache-dir --user -r requirements.txt 2>/dev/null \
  || echo "[deploy] pip install failed, bot will try again on start"

exit 0
