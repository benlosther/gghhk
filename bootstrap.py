#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rootless browser bootstrap for panel hosts (Wispbyte / Pterodactyl / plain VPS).

What it does, in order:
  1. Makes sure Playwright's chromium build is downloaded (~/.cache/ms-playwright).
  2. Checks `ldd` on the chrome binary; if system libraries are missing it pulls the
     Debian .deb packages straight from deb.debian.org, extracts them into
     ~/pwlibs with dpkg-deb -x (no root needed) and writes ~/pwlibs/env.sh.
  3. Verifies again that nothing is missing.

Run it once from the shell, or from .wispbyte/deploy.sh; engine.py also calls it
automatically when the browser fails to start.
"""

from __future__ import annotations

import lzma
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

HOME = Path(os.path.expanduser("~"))
LIBS_DIR = HOME / "pwlibs"
CACHE_DIR = HOME / ".cache" / "pwboot"
ENV_FILE = LIBS_DIR / "env.sh"

MIRROR = os.getenv("DEBIAN_MIRROR", "https://deb.debian.org/debian").rstrip("/")
SUITE = os.getenv("DEBIAN_SUITE", "bookworm")
ARCH = os.getenv("DEBIAN_ARCH", "amd64")

# Debian packages chromium needs for headless rendering (Playwright's own list).
BASE_PACKAGES = [
    "libasound2",
    "libatk-bridge2.0-0",
    "libatk1.0-0",
    "libatspi2.0-0",
    "libcairo2",
    "libcups2",
    "libdbus-1-3",
    "libdrm2",
    "libgbm1",
    "libglib2.0-0",
    "libnspr4",
    "libnss3",
    "libpango-1.0-0",
    "libx11-6",
    "libxcb1",
    "libxcomposite1",
    "libxdamage1",
    "libxext6",
    "libxfixes3",
    "libxkbcommon0",
    "libxrandr2",
    "libxss1",
    "libxtst6",
    "libxshmfence1",
    "libx11-xcb1",
    "libexpat1",
    "libuuid1",
    "libudev1",
    "libfontconfig1",
    "libfreetype6",
    "fonts-liberation",
]


def log(*a) -> None:
    print("[bootstrap]", *a, flush=True)


def _run(cmd, env=None, check=False, timeout=None):
    try:
        return subprocess.run(
            cmd, env=env, check=check, timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
    except subprocess.TimeoutExpired:
        class R:
            returncode = 124
            stdout = "timeout"
        return R()


# ------------------------------------------------------------------ 1. browser
def chromium_executable() -> str:
    """Ask Playwright where its chromium lives (works without launching it)."""
    try:
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        try:
            return pw.chromium.executable_path
        finally:
            pw.stop()
    except Exception as exc:  # pragma: no cover
        log("playwright probe failed:", exc)
        return ""


def ensure_browser() -> str:
    exe = chromium_executable()
    if exe and Path(exe).exists():
        return exe

    log("chromium missing -> installing with playwright")
    r = _run([sys.executable, "-m", "playwright", "install", "chromium"], timeout=900)
    log((r.stdout or "").strip()[-500:])

    exe = chromium_executable()
    if exe and Path(exe).exists():
        return exe

    if os.geteuid() == 0:
        log("retrying with --with-deps (we are root)")
        _run([sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"],
             timeout=1200)
        exe = chromium_executable()
        if exe and Path(exe).exists():
            return exe

    log("chromium install FAILED (check disk space / network)")
    return ""


# --------------------------------------------------------------- 2. system libs
def ld_env() -> dict:
    env = os.environ.copy()
    libdirs = [
        str(LIBS_DIR / "usr" / "lib" / "x86_64-linux-gnu"),
        str(LIBS_DIR / "lib" / "x86_64-linux-gnu"),
        str(LIBS_DIR / "usr" / "lib"),
        str(LIBS_DIR / "lib"),
    ]
    old = env.get("LD_LIBRARY_PATH", "")
    env["LD_LIBRARY_PATH"] = ":".join(libdirs + ([old] if old else []))
    fonts = LIBS_DIR / "usr" / "share" / "fonts"
    if fonts.exists():
        env.setdefault("FONTCONFIG_PATH", str(LIBS_DIR / "etc" / "fonts"))
        env["XDG_DATA_DIRS"] = f"{LIBS_DIR / 'usr' / 'share'}:{env.get('XDG_DATA_DIRS', '/usr/share')}"
    return env


def missing_libs(exe: str, env: dict | None = None) -> list[str]:
    r = _run(["ldd", exe], env=env or os.environ.copy())
    out = r.stdout or ""
    missing = []
    for line in out.splitlines():
        if "not found" in line:
            m = re.match(r"\s*(\S+)", line)
            if m:
                missing.append(m.group(1))
    return sorted(set(missing))


def _download(url: str, dest: Path) -> bool:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "pwboot/1.0"})
        with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as fh:
            shutil.copyfileobj(resp, fh)
        return dest.stat().st_size > 1024
    except Exception as exc:
        log("download failed:", url, exc)
        try:
            dest.unlink()
        except OSError:
            pass
        return False


def _installed_packages() -> set[str]:
    """Packages already present in the container (so we don't re-download glibc)."""
    out: set[str] = set()
    status = Path(os.getenv("DPKG_STATUS", "/var/lib/dpkg/status"))
    try:
        raw = status.read_text(errors="replace")
    except OSError:
        return out
    for stanza in raw.split("\n\n"):
        pkg = status_line = ""
        for line in stanza.splitlines():
            if line.startswith("Package:"):
                pkg = line.split(":", 1)[1].strip()
            elif line.startswith("Status:"):
                status_line = line.split(":", 1)[1].strip()
        if pkg and "installed" in status_line and "not-installed" not in status_line:
            out.add(pkg)
    return out


def _packages_index() -> dict:
    """name -> {'filename':..., 'depends': [...]} from bookworm Packages.xz"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    idx_file = CACHE_DIR / f"Packages-{SUITE}-{ARCH}.xz"
    if not idx_file.exists() or idx_file.stat().st_size < 1_000_000:
        url = f"{MIRROR}/dists/{SUITE}/main/binary-{ARCH}/Packages.xz"
        log("fetching package index")
        if not _download(url, idx_file):
            return {}
    raw = lzma.decompress(idx_file.read_bytes()).decode("utf-8", "replace")
    idx: dict[str, dict] = {}
    for stanza in raw.split("\n\n"):
        f: dict[str, str] = {}
        for line in stanza.splitlines():
            if line[:1] in (" ", "\t") or ":" not in line:
                continue
            k, v = line.split(":", 1)
            f[k.strip()] = v.strip()
        if "Package" in f and "Filename" in f:
            deps = []
            for chunk in re.split(r"[,\n]", f.get("Depends", "") or ""):
                name = re.sub(r"\(.*?\)|\|.*", "", chunk).strip().split(" ")[0].strip()
                if name:
                    deps.append(name)
            idx[f["Package"]] = {"filename": f["Filename"], "depends": deps}
    return idx


def _resolve(idx: dict, wanted: list[str]) -> list[str]:
    seen, order = set(), []

    def add(name: str) -> None:
        if name in seen or name not in idx:
            return
        seen.add(name)
        for d in idx[name]["depends"]:
            add(d)
        order.append(name)

    for w in wanted:
        add(w)
    return order


def install_libs(exe: str) -> bool:
    """Pull missing libs (plus a sane chromium baseline) into ~/pwlibs."""
    missing = missing_libs(exe)
    if not missing:
        return True

    log("missing system libs:", ", ".join(missing))
    idx = _packages_index()
    if not idx:
        log("package index unavailable")
        return False

    wanted = [p for p in BASE_PACKAGES if p in idx]
    debs_dir = CACHE_DIR / "debs"
    debs_dir.mkdir(parents=True, exist_ok=True)
    LIBS_DIR.mkdir(parents=True, exist_ok=True)

    installed_marker = LIBS_DIR / ".installed"
    already = set()
    if installed_marker.exists():
        already = set(installed_marker.read_text().split())

    installed_in_system = _installed_packages()
    todo = [
        p for p in _resolve(idx, wanted)
        if p not in already and p not in installed_in_system
    ]
    log(f"downloading {len(todo)} packages")

    extracted = []
    for name in todo:
        meta = idx[name]
        deb = debs_dir / meta["filename"].split("/")[-1]
        if not deb.exists() or deb.stat().st_size < 1024:
            if not _download(f"{MIRROR}/{meta['filename']}", deb):
                continue
        r = _run(["dpkg-deb", "-x", str(deb), str(LIBS_DIR)])
        if r.returncode != 0:
            log("extract failed:", name, (r.stdout or "").strip()[:200])
            continue
        extracted.append(name)
        try:
            deb.unlink()  # keep disk lean
        except OSError:
            pass

    if installed_marker.exists():
        installed_marker.write_text(" ".join(sorted(already | set(extracted))))
    else:
        installed_marker.write_text(" ".join(sorted(set(extracted))))

    write_env_file()
    return not missing_libs(exe, ld_env())


def apply_env() -> None:
    """Make sure inherited child processes (the browser) see our private libs."""
    env = ld_env()
    for key in ("LD_LIBRARY_PATH", "FONTCONFIG_PATH", "XDG_DATA_DIRS"):
        if key in env and env[key]:
            os.environ[key] = env[key]


def write_env_file() -> None:
    libdirs = [
        str(LIBS_DIR / "usr" / "lib" / "x86_64-linux-gnu"),
        str(LIBS_DIR / "lib" / "x86_64-linux-gnu"),
    ]
    ENV_FILE.write_text(
        "export LD_LIBRARY_PATH=\"%s:${LD_LIBRARY_PATH:-}\"\n" % ":".join(libdirs)
    )


def ensure(verbose: bool = True) -> dict:
    """Do everything. Returns {'ok': bool, 'exe': str, 'missing': [...]}"""
    exe = ensure_browser()
    if not exe:
        return {"ok": False, "exe": "", "missing": ["chromium"]}

    miss = missing_libs(exe)
    if miss:
        install_libs(exe)
        miss = missing_libs(exe, ld_env())

    if not miss:
        apply_env()
    ok = not miss
    if verbose:
        if ok:
            log("OK - chromium ready:", exe)
        else:
            log("still missing:", ", ".join(miss))
    return {"ok": ok, "exe": exe, "missing": miss}


def main() -> int:
    res = ensure()
    if res["ok"]:
        print("BOOTSTRAP_OK", res["exe"])
        return 0
    print("BOOTSTRAP_FAIL", ", ".join(res["missing"]))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
