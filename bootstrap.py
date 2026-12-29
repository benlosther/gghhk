#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rootless browser bootstrap for panel hosts (Wispbyte / Pterodactyl / VPS).

What it does:
  1. Looks for a usable browser: $CHROMIUM_PATH -> Playwright's chromium
     -> Playwright's chromium *headless shell* -> a system chromium/chrome.
  2. If none is there, installs Playwright's chromium headless shell
     (~110 MB download, far smaller than the full browser) and retries over
     a few download mirrors when the default one is unreachable.
  3. Runs `ldd` on the binary; pulls only the missing Debian libraries into
     ~/pwlibs without root (dpkg-deb if available, pure-python .deb extractor
     otherwise) and writes ~/pwlibs/env.sh.
  4. Smoke-tests a real headless launch so we know it actually works.

Nothing in here raises out of `ensure()`: the bot stays online even when the
host refuses to give us a browser, and bootstrap.py's `main()` just returns a
non-zero exit code.
"""

from __future__ import annotations

import lzma
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

HOME = Path(os.path.expanduser("~"))
LIBS_DIR = HOME / "pwlibs"
CACHE_DIR = HOME / ".cache" / "pwboot"
ENV_FILE = LIBS_DIR / "env.sh"

MIRROR = os.getenv("DEBIAN_MIRROR", "https://deb.debian.org/debian").rstrip("/")
SUITE = os.getenv("DEBIAN_SUITE", "bookworm")
ARCH = os.getenv("DEBIAN_ARCH", "amd64")

# Download mirrors for the Playwright browser build. "" = Playwright's CDN.
DOWNLOAD_HOSTS = [
    "",
    "https://npmmirror.com/mirrors/playwright",
    "https://cdn.npmmirror.com/binaries/playwright",
]

# Debian packages the headless shell needs on a slim container (same list
# Playwright documents for `install-deps chromium`, minus the desktop junk).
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

# Never unpack these into ~/pwlibs: they are the C runtime itself and loading
# a foreign glibc over the host one breaks every child process.
SKIP_PACKAGES = {"libc6", "libc-bin", "libgcc-s1", "base-files", "dpkg"}

LAUNCH_ARGS = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]


def log(*a) -> None:
    print("[bootstrap]", *a, flush=True)


def _run(cmd, env=None, check=False, timeout=None):
    try:
        return subprocess.run(
            cmd, env=env, check=check, timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
    except FileNotFoundError:
        class R:
            returncode = 127
            stdout = f"not found: {cmd[0]}"
        return R()
    except subprocess.TimeoutExpired:
        class R:
            returncode = 124
            stdout = "timeout"
        return R()
    except Exception as exc:  # pragma: no cover
        class R:
            returncode = 1
            stdout = str(exc)
        return R()


def _free_mb(path: Path) -> float:
    try:
        p = path if path.exists() else path.parent
        return shutil.disk_usage(p).free / (1024 * 1024)
    except Exception:
        return -1.0


# ------------------------------------------------------------------ browser
def browsers_dir() -> Path:
    raw = os.getenv("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if raw and raw not in ("0", ""):
        return Path(raw).expanduser()
    return HOME / ".cache" / "ms-playwright"


def find_playwright_browser() -> str:
    """Newest executable inside Playwright's browser cache (shell or full)."""
    root = browsers_dir()
    if not root.is_dir():
        return ""
    patterns = [
        "chromium_headless_shell-*/chrome-linux/headless_shell",
        "chromium_headless_shell-*/chrome-linux/chrome-headless-shell",
        "chromium-*/chrome-linux/chrome",
        "chromium-*/chrome-headless-shell-linux64/chrome-headless-shell",
    ]
    for pat in patterns:
        hits = sorted(root.glob(pat), key=lambda p: p.stat().st_mtime, reverse=True)
        for hit in hits:
            if hit.is_file() and os.access(hit, os.X_OK):
                return str(hit)
    return ""


def find_system_browser() -> str:
    cands: list[str] = []
    envp = os.getenv("CHROMIUM_PATH", "").strip()
    if envp:
        cands.append(envp)
    for name in (
        "chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
        "chrome", "chrome-headless-shell", "headless_shell",
    ):
        found = shutil.which(name)
        if found:
            cands.append(found)
    cands += [
        "/usr/bin/chromium", "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
        "/opt/google/chrome/chrome", "/usr/lib/chromium/chromium",
    ]
    for c in cands:
        if not c or not Path(c).is_file() or not os.access(c, os.X_OK):
            continue
        r = _run([c, "--version"], timeout=20)
        if r.returncode == 0 and re.search(r"chrom|headless", r.stdout or "", re.I):
            return c
    return ""


def find_browser() -> tuple[str, str]:
    """Returns (exe, source) - source is 'env' | 'playwright' | 'system' | ''."""
    envp = os.getenv("CHROMIUM_PATH", "").strip()
    if envp and Path(envp).is_file():
        return envp, "env"
    exe = find_playwright_browser()
    if exe:
        return exe, "playwright"
    exe = find_system_browser()
    if exe:
        return exe, "system"
    return "", ""


def _supports_only_shell() -> bool:
    r = _run([sys.executable, "-m", "playwright", "install", "--help"], timeout=60)
    return "--only-shell" in (r.stdout or "")


def _install_flags() -> list[list[str]]:
    """Try the headless shell first (small), then the full browser."""
    if _supports_only_shell():
        return [["--only-shell"], []]
    return [[]]


def install_browser() -> str:
    """Download Playwright chromium. Returns the executable path or ''."""
    free = _free_mb(browsers_dir().parent)
    if 0 <= free < 450:
        log(f"only {free:.0f} MB free in home - need ~500 MB for the browser, skipping")
        return ""

    hosts = list(DOWNLOAD_HOSTS)
    extra = os.getenv("PLAYWRIGHT_DOWNLOAD_HOSTS", "").strip()
    if extra:
        hosts = [h.strip() for h in extra.split(",") if h.strip()] + hosts

    for flags in _install_flags():
        for host in hosts:
            env = os.environ.copy()
            # some panels mount a tiny /tmp; the node downloader needs real space
            tmpdir = CACHE_DIR / "tmp"
            tmpdir.mkdir(parents=True, exist_ok=True)
            env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(tmpdir)
            if host:
                env["PLAYWRIGHT_DOWNLOAD_HOST"] = host
            else:
                env.pop("PLAYWRIGHT_DOWNLOAD_HOST", None)
            label = host or "default cdn"
            log("installing chromium", " ".join(flags) or "(full)", "via", label)
            r = _run(
                [sys.executable, "-m", "playwright", "install", *flags, "chromium"],
                env=env, timeout=600,
            )
            tail = (r.stdout or "").strip().splitlines()
            if tail:
                log(tail[-1][:200])
            exe = find_playwright_browser()
            if exe:
                return exe
            log("attempt failed (exit", r.returncode, ")")
            time.sleep(2)
    return ""


# --------------------------------------------------------------- system libs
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
    if not shutil.which("ldd"):
        return []
    r = _run(["ldd", exe], env=env or os.environ.copy(), timeout=60)
    out = r.stdout or ""
    if "not a dynamic executable" in out:
        return []
    missing = []
    for line in out.splitlines():
        if "not found" in line:
            m = re.match(r"\s*(\S+)", line)
            if m:
                missing.append(m.group(1))
    return sorted(set(missing))


def _download(url: str, dest: Path, timeout: int = 180) -> bool:
    import urllib.request

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "pwboot/2.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as fh:
            shutil.copyfileobj(resp, fh)
        return dest.stat().st_size > 1024
    except Exception as exc:
        log("download failed:", url.rsplit("/", 1)[-1], str(exc)[:120])
        try:
            dest.unlink()
        except OSError:
            pass
        return False


def _installed_packages() -> set[str]:
    """Packages already present in the container (so we don't re-download them)."""
    out: set[str] = set()
    status = Path(os.getenv("DPKG_STATUS", "/var/lib/dpkg/status"))
    try:
        with open(status, "r", errors="replace") as fh:
            pkg = state = ""
            for line in fh:
                if line.startswith("Package:"):
                    pkg = line.split(":", 1)[1].strip()
                elif line.startswith("Status:"):
                    state = line.split(":", 1)[1].strip()
                elif not line.strip():
                    if pkg and "installed" in state and "not-installed" not in state:
                        out.add(pkg)
                    pkg = state = ""
    except OSError:
        return out
    return out


def _parse_index(idx_file: Path) -> dict:
    idx: dict[str, dict] = {}
    try:
        with lzma.open(idx_file, "rt", encoding="utf-8", errors="replace") as fh:
            fields: dict[str, str] = {}
            for line in fh:
                if not line.strip():
                    if "Package" in fields and "Filename" in fields:
                        deps = []
                        for chunk in re.split(r"[,\n]", fields.get("Depends", "") or ""):
                            name = re.sub(r"\(.*?\)|\|.*", "", chunk).strip().split(" ")[0].strip()
                            if name:
                                deps.append(name)
                        idx[fields["Package"]] = {
                            "filename": fields["Filename"],
                            "depends": deps,
                        }
                    fields = {}
                    continue
                if line[:1] in (" ", "\t") or ":" not in line:
                    continue
                k, v = line.split(":", 1)
                fields[k.strip()] = v.strip()
    except Exception as exc:
        log("package index parse failed:", str(exc)[:120])
    return idx


def _packages_index() -> dict:
    """name -> {'filename':..., 'depends': [...]} from bookworm Packages.xz"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    idx_file = CACHE_DIR / f"Packages-{SUITE}-{ARCH}.xz"
    if not idx_file.exists() or idx_file.stat().st_size < 1_000_000:
        url = f"{MIRROR}/dists/{SUITE}/main/binary-{ARCH}/Packages.xz"
        log("fetching package index")
        if not _download(url, idx_file, timeout=240):
            return {}
    return _parse_index(idx_file)


def _resolve(idx: dict, wanted: list[str]) -> list[str]:
    seen, order = set(), []

    def add(name: str) -> None:
        if name in seen or name not in idx or name in SKIP_PACKAGES:
            return
        seen.add(name)
        for d in idx[name]["depends"]:
            add(d)
        order.append(name)

    for w in wanted:
        add(w)
    return order


def _extract_deb_python(deb: Path, dest: Path) -> bool:
    """Extract a .deb without dpkg-deb: ar container -> data.tar.* -> tarfile."""
    try:
        with open(deb, "rb") as fh:
            if fh.read(8) != b"!<arch>\n":
                return False
            while True:
                hdr = fh.read(60)
                if len(hdr) < 60:
                    return False
                name = hdr[0:16].decode("utf-8", "replace").strip().rstrip("/")
                try:
                    size = int(hdr[48:58].decode("ascii", "replace").strip() or 0)
                except ValueError:
                    return False
                if name.startswith("data.tar"):
                    tmp = CACHE_DIR / ("_payload_" + name.replace("/", "_"))
                    tmp.parent.mkdir(parents=True, exist_ok=True)
                    with open(tmp, "wb") as out:
                        remaining = size
                        while remaining > 0:
                            chunk = fh.read(min(1 << 20, remaining))
                            if not chunk:
                                break
                            out.write(chunk)
                            remaining -= len(chunk)
                    ok = _untar(tmp, name, dest)
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
                    return ok
                fh.seek(size + (size % 2), 1)
    except Exception as exc:
        log("deb extract failed:", deb.name, str(exc)[:120])
        return False


def _untar(path: Path, name: str, dest: Path) -> bool:
    try:
        if name.endswith(".xz"):
            tf = tarfile.open(path, "r:xz")
        elif name.endswith(".gz"):
            tf = tarfile.open(path, "r:gz")
        elif name.endswith(".bz2"):
            tf = tarfile.open(path, "r:bz2")
        elif name.endswith(".zst"):
            zstd = shutil.which("zstd") or shutil.which("unzstd")
            if not zstd:
                return False
            proc = subprocess.run([zstd, "-dc", str(path)],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            if proc.returncode != 0:
                return False
            import io

            tf = tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:")
        else:
            tf = tarfile.open(path, "r:")
        with tf:
            for kwargs in ({"filter": "data"}, {"filter": "tar"}, {}):
                try:
                    tf.extractall(dest, **kwargs)
                    return True
                except TypeError:
                    continue
                except Exception:
                    return False
        return False
    except Exception as exc:
        log("tar extract failed:", name, str(exc)[:120])
        return False


def _extract_deb(deb: Path, dest: Path) -> bool:
    if shutil.which("dpkg-deb"):
        r = _run(["dpkg-deb", "-x", str(deb), str(dest)], timeout=180)
        if r.returncode == 0:
            return True
    return _extract_deb_python(deb, dest)


def install_libs(exe: str) -> bool:
    """Pull missing libs (plus a sane chromium baseline) into ~/pwlibs."""
    missing = missing_libs(exe)
    if not missing:
        return True

    log("missing system libs:", ", ".join(missing[:10])
        + (" ..." if len(missing) > 10 else ""))

    free = _free_mb(LIBS_DIR.parent)
    if 0 <= free < 120:
        log(f"low disk ({free:.0f} MB free) - cannot unpack system libs")
        return False

    idx = _packages_index()
    if not idx:
        log("package index unavailable")
        return False

    wanted = [p for p in BASE_PACKAGES if p in idx and p not in SKIP_PACKAGES]
    debs_dir = CACHE_DIR / "debs"
    debs_dir.mkdir(parents=True, exist_ok=True)
    LIBS_DIR.mkdir(parents=True, exist_ok=True)

    installed_marker = LIBS_DIR / ".installed"
    already: set[str] = set()
    if installed_marker.exists():
        already = set(installed_marker.read_text().split())

    installed_in_system = _installed_packages()
    todo = [
        p for p in _resolve(idx, wanted)
        if p not in already and p not in installed_in_system
    ]
    log(f"downloading {len(todo)} library packages")

    extracted = []
    for name in todo:
        meta = idx[name]
        deb = debs_dir / meta["filename"].split("/")[-1]
        if not deb.exists() or deb.stat().st_size < 1024:
            if not _download(f"{MIRROR}/{meta['filename']}", deb):
                continue
        if _extract_deb(deb, LIBS_DIR):
            extracted.append(name)
        else:
            log("extract failed:", name)
        try:
            deb.unlink()  # keep disk lean
        except OSError:
            pass

    installed_marker.write_text(" ".join(sorted(already | set(extracted))))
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


def smoke_test(exe: str = "") -> tuple[bool, str]:
    """Launch the browser once, headless, and read its version."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return False, f"playwright import failed: {exc}"
    try:
        pw = sync_playwright().start()
    except Exception as exc:
        return False, f"playwright driver failed: {str(exc).splitlines()[0][:180]}"
    try:
        kwargs = {"headless": True, "args": LAUNCH_ARGS, "timeout": 60000}
        if exe:
            kwargs["executable_path"] = exe
        browser = pw.chromium.launch(**kwargs)
        version = browser.version
        browser.close()
        return True, version
    except Exception as exc:
        first = (str(exc).splitlines() or [""])[0][:200]
        return False, first
    finally:
        try:
            pw.stop()
        except Exception:
            pass


def ensure(verbose: bool = True) -> dict:
    """Do everything. Returns {'ok': bool, 'exe': str, 'missing': [...], ...}"""
    exe, source = find_browser()
    if not exe:
        if verbose:
            log("no browser found -> installing (headless shell)")
        exe = install_browser()
        source = "playwright" if exe else ""
    if not exe:
        if verbose:
            log("chromium install FAILED (check disk space / network)")
        return {"ok": False, "exe": "", "missing": ["chromium"], "source": ""}

    miss = missing_libs(exe)
    if miss:
        # libs that a previous boot unpacked into ~/pwlibs are already there -
        # just export them, no need to hit the package index again.
        if not missing_libs(exe, ld_env()):
            miss = []
        else:
            install_libs(exe)
            miss = missing_libs(exe, ld_env())
    if miss:
        if verbose:
            log("still missing:", ", ".join(miss[:12]))
        return {"ok": False, "exe": exe, "missing": miss, "source": source}

    apply_env()
    ok, detail = smoke_test(exe)
    if not ok:
        # libs may be half-installed: one more pass, then re-test
        if install_libs(exe):
            apply_env()
            ok, detail = smoke_test(exe)
        if not ok:
            if verbose:
                log("browser launch test failed:", detail)
            return {"ok": False, "exe": exe, "missing": [detail or "launch"], "source": source}

    if verbose:
        log("OK - browser ready:", exe, f"(v{detail}, source={source})")
    return {"ok": True, "exe": exe, "missing": [], "source": source, "version": detail}


def status() -> dict:
    exe, source = find_browser()
    return {
        "exe": exe,
        "source": source,
        "missing": missing_libs(exe) if exe else [],
        "free_mb": round(_free_mb(HOME), 1),
    }


def main() -> int:
    res = ensure()
    if res["ok"]:
        print("BOOTSTRAP_OK", res["exe"], flush=True)
    else:
        print("BOOTSTRAP_FAIL", ", ".join(str(x) for x in (res.get("missing") or [])),
              flush=True)

    only = os.getenv("BOOTSTRAP_ONLY", "").strip().lower() in ("1", "true", "yes", "on")
    if only:
        return 0 if res["ok"] else 1

    # If a panel was pointed at this file (PY_FILE=bootstrap.py), exiting here
    # reads as a crash to the host ("Exit code: 0 -> offline"). Stay in this
    # process and start the bot instead.
    print("[bootstrap] browser step done - starting the bot", flush=True)
    from bot import run_forever

    run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
