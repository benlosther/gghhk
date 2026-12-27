#!/usr/bin/env bash
# One-shot startup for panel hosts (Wispbyte / Pterodactyl / Railway / Koyeb).
# System libs needed by chromium (if panel lets you pick packages):
#   libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2
#   libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2
#   libgbm1 libasound2 libpango-1.0-0 libcairo2 fonts-liberation
set -euo pipefail

cd "$(dirname "$0")"
export PYTHONUNBUFFERED=1

PY="${PYTHON:-python3}"

# 1) python deps
if ! "$PY" -c "import aiogram, playwright, pypdf" >/dev/null 2>&1; then
  echo "[setup] installing python deps"
  "$PY" -m pip install --no-cache-dir --upgrade pip >/dev/null 2>&1 || true
  "$PY" -m pip install --no-cache-dir -r requirements.txt
fi

# 1b) optional captcha OCR (only when AUTO_CAPTCHA=true)
if [ "${AUTO_CAPTCHA:-false}" = "true" ] && ! "$PY" -c "import ddddocr" >/dev/null 2>&1; then
  echo "[setup] installing captcha OCR (ddddocr)"
  "$PY" -m pip install --no-cache-dir ddddocr==1.5.6 onnxruntime==1.19.2 || true
fi

# 2) chromium (only once; marker keeps restarts fast)
if [ ! -f ".chromium_installed" ]; then
  echo "[setup] installing chromium for playwright"
  if "$PY" -m playwright install chromium 2>/dev/null; then
    touch .chromium_installed
  else
    echo "[setup] plain install failed, trying --with-deps (needs root)"
    if "$PY" -m playwright install --with-deps chromium 2>/dev/null; then
      touch .chromium_installed
    else
      echo "[setup] chromium install failed - see README troubleshooting"
    fi
  fi
fi

# 3) go
exec "$PY" bot.py
