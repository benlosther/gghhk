#!/usr/bin/env bash
# One-shot startup for panel hosts (Wispbyte / Pterodactyl / Railway / Koyeb).
#
# Bot first, browser later: this script only installs the python packages and
# starts bot.py. The browser (Playwright chromium headless shell) is fetched in
# the background by the bot itself, so a slow / blocked download can never put
# the server into a crash loop again.
set -uo pipefail

cd "$(dirname "$0")"
export PYTHONUNBUFFERED=1
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}"

PY="${PYTHON:-python3}"

# 1) python deps (non-fatal: the panel may already have installed them)
if ! "$PY" -c "import aiogram, playwright, pypdf" >/dev/null 2>&1; then
  echo "[setup] installing python deps"
  "$PY" -m pip install --no-cache-dir --disable-pip-version-check -r requirements.txt \
    || "$PY" -m pip install --no-cache-dir --user -r requirements.txt \
    || echo "[setup] pip install failed - continuing anyway"
fi

# 1b) optional captcha OCR (only when AUTO_CAPTCHA=true)
if [ "${AUTO_CAPTCHA:-false}" = "true" ] && ! "$PY" -c "import ddddocr" >/dev/null 2>&1; then
  echo "[setup] installing captcha OCR (ddddocr)"
  "$PY" -m pip install --no-cache-dir ddddocr==1.5.6 onnxruntime==1.19.2 || true
fi

# 2) go (browser bootstrap runs inside bot.py, in the background)
exec "$PY" main.py
