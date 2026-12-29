#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Entry point for panel hosts (Wispbyte / Pterodactyl and friends).

The panel starts `/usr/local/bin/python /home/container/main.py` unless you
change PY_FILE. Everything happens in this one process:

  * the python deps are checked on import (bot.py does it),
  * the browser is installed in the background by the engine,
  * the supervisor loop keeps the process alive, so an error in the bot can
    never show up to the panel as "server crashed / offline".
"""

from __future__ import annotations

import os
import sys

os.environ.setdefault("PYTHONUNBUFFERED", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main() -> None:
    from bot import run_forever

    run_forever()


if __name__ == "__main__":
    main()
