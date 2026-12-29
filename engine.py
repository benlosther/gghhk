#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""All-in-one core: config + UIDAI selectors + captcha OCR + Playwright flow.

One Flow == one browser context == one user's session. The Telegram layer calls
one method per user message and just forwards the returned Step back to the chat.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from playwright.async_api import Browser, BrowserContext, Page
from playwright.async_api import TimeoutError as PWTimeout

try:  # optional, but very handy locally
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover
    pass

log = logging.getLogger("engine")

LOGIN_URL = "https://myaadhaar.uidai.gov.in/"
DOWNLOAD_URL = "https://myaadhaar.uidai.gov.in/genricDownloadAadhaar"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Token + admin id bhej diye gaye hain. Env se override ho sakte hain (.env ya panel vars).
DEFAULT_BOT_TOKEN = "9163321592:AAGlIwQFC2YWZ682mglfouZoGBzU5j7si9U"
DEFAULT_ADMIN_IDS = "8693300983"


# ---------------------------------------------------------------------- config
def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "y", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, "")).strip())
    except (TypeError, ValueError):
        return default


def _id_set(name: str, default: str = "") -> set:
    raw = os.getenv(name, "") or default
    return {int(x) for x in re.split(r"[,\s]+", raw.strip()) if x.isdigit()}


@dataclass
class Config:
    # --- telegram -------------------------------------------------------
    bot_token: str = field(
        default_factory=lambda: os.getenv("BOT_TOKEN", "").strip() or DEFAULT_BOT_TOKEN
    )
    admin_ids: set = field(default_factory=lambda: _id_set("ADMIN_IDS", DEFAULT_ADMIN_IDS))
    allowed_ids: set = field(default_factory=lambda: _id_set("ALLOWED_IDS"))

    # --- browser --------------------------------------------------------
    headless: bool = field(default_factory=lambda: _bool("HEADLESS", True))
    chromium_path: str = field(default_factory=lambda: os.getenv("CHROMIUM_PATH", "").strip())
    proxy: str = field(default_factory=lambda: os.getenv("PROXY_URL", "").strip())
    auto_captcha: bool = field(default_factory=lambda: _bool("AUTO_CAPTCHA", False))
    nav_timeout: int = field(default_factory=lambda: _int("NAV_TIMEOUT_MS", 60_000))
    step_timeout: int = field(default_factory=lambda: _int("STEP_TIMEOUT_MS", 25_000))

    # --- flow -----------------------------------------------------------
    max_concurrent: int = field(default_factory=lambda: max(1, _int("MAX_CONCURRENT", 1)))
    flow_idle: int = field(default_factory=lambda: _int("FLOW_IDLE_SECONDS", 600))
    daily_quota: int = field(default_factory=lambda: _int("DAILY_QUOTA", 20))
    captcha_tries: int = field(default_factory=lambda: _int("CAPTCHA_TRIES", 3))

    # --- storage --------------------------------------------------------
    data_dir: str = field(default_factory=lambda: os.getenv("DATA_DIR", "data").strip() or "data")

    @property
    def files_dir(self) -> str:
        return os.path.join(self.data_dir, "files")

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admin_ids

    def is_allowed(self, user_id: int) -> bool:
        if not self.allowed_ids:  # empty list == everyone allowed
            return True
        return user_id in self.allowed_ids or self.is_admin(user_id)

    def ensure_dirs(self) -> None:
        os.makedirs(self.files_dir, exist_ok=True)


CFG = Config()


# ------------------------------------------------------------------- selectors
IDENTITY = [
    'input#uid',
    'input[name="uid"]',
    'input[formcontrolname="uid"]',
    'input[placeholder*="Aadhaar" i]',
    'input[placeholder*="VID" i]',
    'input[placeholder*="Enrol" i]',
    'input[placeholder*="Mobile" i]',
    'input[id*="aadhaar" i]',
    'input[id*="uid" i]',
    'form input[type="text"]',
    'input[type="text"]',
]

IDENTITY_TABS = {
    "aadhaar": [
        'button:has-text("Aadhaar Number")',
        'a:has-text("Aadhaar Number")',
        'li:has-text("Aadhaar Number")',
        'text=/aadhaar\\s*number/i',
    ],
    "mobile": [
        'button:has-text("Mobile Number")',
        'a:has-text("Mobile Number")',
        'li:has-text("Mobile Number")',
        'text=/mobile\\s*number/i',
        'text=/login with mobile/i',
    ],
    "vid": [
        'button:has-text("Virtual ID")',
        'a:has-text("Virtual ID")',
        'li:has-text("Virtual ID")',
        'text=/virtual\\s*id/i',
    ],
}

CAPTCHA_INPUT = [
    'input#captcha',
    'input[name="captcha"]',
    'input[formcontrolname="captcha"]',
    'input[placeholder*="aptcha" i]',
    'input[id*="captcha" i]',
    'input[formcontrolname*="aptcha" i]',
]

CAPTCHA_IMG = [
    'img#captchaImg',
    'img[src*="captcha"]',
    'img[id*="captcha" i]',
    'img[alt*="aptcha" i]',
    'canvas[id*="captcha" i]',
    '.captcha img',
    '#captchaImage',
]

CAPTCHA_REFRESH = [
    'a[title*="refresh" i]',
    'button[title*="refresh" i]',
    'i[class*="refresh"]',
    'img[alt*="refresh" i]',
    '#refreshCaptcha',
]

SEND_OTP = [
    'button:has-text("Send OTP")',
    'button:has-text("Get OTP")',
    'a:has-text("Send OTP")',
    '#sendOtp',
    'button[type="submit"]',
]

OTP_INPUT = [
    'input#otp',
    'input[name="otp"]',
    'input[formcontrolname="otp"]',
    'input[placeholder*="OTP" i]',
    'input[placeholder*="One Time" i]',
    'input[id*="otp" i]',
    'input[formcontrolname*="otp" i]',
]

VERIFY = [
    'button:has-text("Login")',
    'button:has-text("Verify")',
    'button:has-text("Submit")',
    'button:has-text("Continue")',
    'button[type="submit"]',
]

RESEND = [
    'button:has-text("Resend")',
    'a:has-text("Resend")',
    'text=/resend/i',
]

# dashboard entry points after a successful login
DOWNLOAD_AADHAAR_LINK = [
    'a:has-text("Download Aadhaar")',
    'button:has-text("Download Aadhaar")',
    'text=/download\\s*aadhaar/i',
    'a[href*="DownloadAadhaar" i]',
    'a[href*="genricDownloadAadhaar" i]',
]

DOWNLOAD_BTN = [
    'button:has-text("Download")',
    'a:has-text("Download")',
    'input[type="submit"][value*="Download" i]',
    'text=/download\\s*pdf/i',
]

CONSENT = [
    'button:has-text("I Agree")',
    'button:has-text("Accept")',
    'button:has-text("OK")',
    'a:has-text("I Agree")',
]

ERROR_TEXT = [
    '.error',
    '.invalid-feedback',
    'mat-error',
    '.toast-message',
    '.swal2-html-container',
    '[class*="error-message"]',
    '[class*="alert-danger"]',
    '[role="alert"]',
]

# texts that mean "captcha was wrong"
BAD_CAPTCHA_HINTS = ("captcha", "invalid", "incorrect", "wrong", "expired", "mismatch")


# ---------------------------------------------------------------- captcha OCR
_ocr = None
_ocr_tried = False


def _ocr_engine():
    global _ocr, _ocr_tried
    if _ocr_tried:
        return _ocr
    _ocr_tried = True
    try:
        import ddddocr  # type: ignore

        _ocr = ddddocr.DdddOcr(show_ad=False)
    except Exception as exc:  # not installed / model missing
        log.warning("ddddocr unavailable: %s", exc)
        _ocr = None
    return _ocr


def solve_captcha(image_bytes: bytes) -> Optional[str]:
    """Best-effort 6-character read of the captcha image, or None."""
    eng = _ocr_engine()
    if eng is None or not image_bytes:
        return None
    try:
        raw = eng.classification(image_bytes) or ""
        cleaned = re.sub(r"[^A-Za-z0-9]", "", raw)
        return cleaned[:6] if len(cleaned) >= 4 else None
    except Exception as exc:
        log.warning("captcha ocr failed: %s", exc)
        return None


# ---------------------------------------------------------------- primitives
class FlowError(Exception):
    """A step could not be completed; message is safe to show to the user."""


class Busy(FlowError):
    """Too many concurrent sessions."""


class BrowserUnavailable(FlowError):
    """The browser is not up yet (installing / host refused to run it)."""


@dataclass
class Step:
    """Result of a single browser action."""

    stage: str  # captcha | login_otp | download_captcha | download_otp | file | done | error
    text: str
    image: Optional[bytes] = None
    file: Optional[str] = None
    ok: bool = True

    @property
    def failed(self) -> bool:
        return not self.ok


async def first_visible(page: Page, sels, timeout_ms: int | None = None):
    """Return the first locator from `sels` that exists and is visible."""
    budget = (timeout_ms if timeout_ms is not None else CFG.step_timeout) / 1000.0
    deadline = time.time() + budget
    while time.time() < deadline:
        for sel in sels:
            try:
                loc = page.locator(sel).first
                if await loc.count() and await loc.is_visible():
                    return loc
            except Exception:
                continue
        await page.wait_for_timeout(250)
    raise FlowError("page par expected element nahi mila")


async def first_present(page: Page, sels, timeout_ms: int = 4000):
    """Like first_visible but tolerates hidden nodes (canvas/img posts)."""
    budget = timeout_ms / 1000.0
    deadline = time.time() + budget
    while time.time() < deadline:
        for sel in sels:
            try:
                loc = page.locator(sel).first
                if await loc.count():
                    return loc
            except Exception:
                continue
        await page.wait_for_timeout(200)
    return None


async def soft_click(loc) -> None:
    """Click that survives overlays / half-transparent buttons."""
    try:
        await loc.click(timeout=8000)
    except Exception:
        try:
            await loc.click(force=True, timeout=8000)
        except Exception:
            await loc.evaluate("el => el.click()")


async def fill(loc, value: str) -> None:
    try:
        await loc.fill(value)
    except Exception:
        await loc.click()
        await loc.type(value, delay=40)


async def page_png(page: Page) -> Optional[bytes]:
    try:
        return await page.screenshot(type="jpeg", quality=60, full_page=False)
    except Exception:
        return None


async def error_text(page: Page) -> str:
    for sel in ERROR_TEXT:
        try:
            loc = page.locator(sel).first
            if await loc.count() and await loc.is_visible():
                txt = (await loc.inner_text()).strip()
                if txt:
                    return txt[:300]
        except Exception:
            continue
    return ""


def digits_only(value: str) -> str:
    return "".join(ch for ch in (value or "") if ch.isdigit())


# ---------------------------------------------------------------------- flow
class Flow:
    def __init__(self, user_id: int, page: Page, ctx: BrowserContext):
        self.user_id = user_id
        self.page = page
        self.ctx = ctx
        self.identity: str = ""
        self.aadhaar: str = ""
        self.kind: str = "aadhaar"
        self.job_id: Optional[int] = None
        self.touched = time.time()
        self.captcha_tries = 0
        self.logged_in = False

    # -- helpers ----------------------------------------------------------
    def touch(self) -> None:
        self.touched = time.time()

    async def close(self) -> None:
        try:
            await self.ctx.close()
        except Exception:
            pass

    async def _settle(self, ms: int = 1200) -> None:
        try:
            await self.page.wait_for_load_state("networkidle", timeout=ms * 3)
        except Exception:
            pass
        await self.page.wait_for_timeout(ms)

    async def _dismiss_consent(self) -> None:
        loc = await first_present(self.page, CONSENT, 1500)
        if loc is not None:
            try:
                await soft_click(loc)
                await self.page.wait_for_timeout(400)
            except Exception:
                pass

    async def _captcha_shot(self) -> bytes:
        loc = await first_present(self.page, CAPTCHA_IMG, 8000)
        if loc is None:
            raise FlowError("captcha image page par nahi mili")
        try:
            return await loc.screenshot(type="png")
        except Exception as exc:
            raise FlowError(f"captcha screenshot fail: {exc}") from exc

    @staticmethod
    def _captcha_text(img: bytes, base: str) -> str:
        """Append an OCR suggestion when AUTO_CAPTCHA is on."""
        if not CFG.auto_captcha:
            return base
        guess = solve_captcha(img)
        return f"{base}\n\n🤖 Auto read: {guess} — galat ho to khud type karo" if guess else base

    async def _otp_box_ready(self) -> bool:
        loc = await first_present(self.page, OTP_INPUT, 6000)
        return loc is not None

    # -- step 1: open login page -----------------------------------------
    async def open_login(self) -> Step:
        self.touch()
        for attempt in (1, 2):
            try:
                await self.page.goto(LOGIN_URL, wait_until="domcontentloaded",
                                     timeout=CFG.nav_timeout)
                await self._settle(1500)
                await self._dismiss_consent()
                img = await self._captcha_shot()
                return Step("captcha", "Login page khul gaya. Captcha type karo.", image=img)
            except Exception as exc:
                if attempt == 2:
                    return Step("error", f"UIDAI page open nahi hua: {exc}",
                                image=await page_png(self.page), ok=False)
                await self.page.wait_for_timeout(2500)
        return Step("error", "UIDAI page open nahi hua.", ok=False)

    # -- step 2: identity + captcha --------------------------------------
    async def submit_identity(self, identity: str) -> Step:
        self.touch()
        raw = digits_only(identity)
        if len(raw) == 10:
            self.kind, self.identity = "mobile", raw
        elif len(raw) == 12:
            self.kind, self.identity = "aadhaar", raw
        elif len(raw) == 16:
            self.kind, self.identity = "vid", raw
        else:
            return Step("error", "Aadhaar 12 digit ya mobile 10 digit hona chahiye.", ok=False)

        tab = await first_present(self.page, IDENTITY_TABS[self.kind], 2500)
        if tab is not None:
            try:
                await soft_click(tab)
                await self.page.wait_for_timeout(600)
            except Exception:
                pass

        try:
            box = await first_visible(self.page, IDENTITY)
            await fill(box, self.identity)
        except FlowError:
            return Step("error", "Number ka input box nahi mila — page badal gaya lagta hai.",
                        image=await page_png(self.page), ok=False)

        try:
            img = await self._captcha_shot()
        except FlowError as exc:
            return Step("error", str(exc), image=await page_png(self.page), ok=False)

        return Step("captcha", self._captcha_text(
            img, "Captcha image dekho aur wahi type karke bhejo."), image=img)

    # -- step 3: captcha -> Send OTP -------------------------------------
    async def submit_captcha(self, text: str, stage: str = "captcha") -> Step:
        self.touch()
        value = "".join(ch for ch in (text or "") if ch.isalnum())[:8]
        if len(value) < 4:
            return Step("error", "Captcha chhota hai, poora type karo.", ok=False)

        try:
            box = await first_visible(self.page, CAPTCHA_INPUT)
            await fill(box, value)
        except FlowError:
            return Step("error", "Captcha box nahi mila.", image=await page_png(self.page), ok=False)

        try:
            btn = await first_visible(self.page, SEND_OTP, 8000)
            await soft_click(btn)
        except FlowError:
            return Step("error", "Send OTP button nahi mila.",
                        image=await page_png(self.page), ok=False)

        await self.page.wait_for_timeout(2500)
        err = await error_text(self.page)
        if await self._otp_box_ready():
            self.captcha_tries = 0
            if stage == "captcha":
                return Step("login_otp", "OTP bhej diya. Aadhaar par aaya 6-digit OTP bhejo.")
            return Step("download_otp", "OTP bhej diya. Download OTP bhejo.")

        # captcha was likely wrong -> hand back a fresh image
        self.captcha_tries += 1
        note = f"Captcha galat laga ({err})" if err else "OTP box nahi khula"
        try:
            img = await self._captcha_shot()
        except FlowError:
            img = await page_png(self.page)
        if self.captcha_tries >= CFG.captcha_tries:
            self.captcha_tries = 0
            return Step("captcha", f"{note}. Naya captcha try karo.", image=img, ok=False)
        return Step("captcha", f"{note}. Naya captcha type karo.", image=img, ok=False)

    # -- step 4: login OTP ------------------------------------------------
    async def submit_login_otp(self, otp: str) -> Step:
        self.touch()
        code = digits_only(otp)[:6]
        if len(code) != 6:
            return Step("error", "6-digit OTP chahiye.", ok=False)
        try:
            box = await first_visible(self.page, OTP_INPUT)
            await fill(box, code)
            btn = await first_visible(self.page, VERIFY, 8000)
            await soft_click(btn)
        except FlowError:
            return Step("error", "OTP submit nahi hua.",
                        image=await page_png(self.page), ok=False)

        await self.page.wait_for_timeout(3000)
        await self._settle(1200)
        err = await error_text(self.page)
        url = (self.page.url or "").lower()
        moved = "dashboard" in url or "home" in url or ("myaadhaar" in url and "login" not in url)
        if err and not moved:
            return Step("error", f"Login fail: {err}", ok=False)

        self.logged_in = True
        return Step("download_captcha", "Login ho gaya. Ab download ke liye captcha aayega.")

    # -- step 5: open the e-Aadhaar download page ------------------------
    async def open_download(self) -> Step:
        self.touch()
        try:
            await self.page.goto(DOWNLOAD_URL, wait_until="domcontentloaded",
                                 timeout=CFG.nav_timeout)
            await self._settle(1500)
        except Exception as exc:
            return Step("error", f"Download page nahi khula: {exc}",
                        image=await page_png(self.page), ok=False)

        if await first_present(self.page, CAPTCHA_IMG, 3000) is None:
            # maybe still on dashboard, hunt for the link
            link = await first_present(self.page, DOWNLOAD_AADHAAR_LINK, 5000)
            if link is not None:
                try:
                    await soft_click(link)
                    await self._settle(1500)
                except Exception:
                    pass

        if await first_present(self.page, CAPTCHA_IMG, 5000) is None:
            return Step("error", "Download page par captcha nahi mila.",
                        image=await page_png(self.page), ok=False)

        try:
            img = await self._captcha_shot()
        except FlowError as exc:
            return Step("error", str(exc), image=await page_png(self.page), ok=False)

        if self.aadhaar:
            box = await first_present(self.page, IDENTITY, 4000)
            if box is not None:
                try:
                    await fill(box, self.aadhaar)
                except Exception:
                    pass

        return Step("download_captcha", self._captcha_text(
            img, "Download page ready. Captcha type karo."), image=img)

    # -- step 6: download OTP -> PDF -------------------------------------
    async def submit_download_otp(self, otp: str) -> Step:
        self.touch()
        code = digits_only(otp)[:6]
        if len(code) != 6:
            return Step("error", "6-digit OTP chahiye.", ok=False)
        try:
            box = await first_visible(self.page, OTP_INPUT)
            await fill(box, code)
        except FlowError:
            return Step("error", "OTP box nahi mila.",
                        image=await page_png(self.page), ok=False)

        out_dir = Path(CFG.files_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"eaadhaar_{self.user_id}_{int(time.time())}.pdf"

        try:
            btn = await first_visible(self.page, DOWNLOAD_BTN, 8000)
        except FlowError:
            return Step("error", "Download button nahi mila.",
                        image=await page_png(self.page), ok=False)

        try:
            async with self.page.expect_download(timeout=120_000) as dl_info:
                await soft_click(btn)
            download = await dl_info.value
            await download.save_as(str(out))
        except (PWTimeout, Exception) as first_err:
            log.info("expect_download path failed (%s), trying popup fallback", first_err)
            try:
                async with self.page.context.expect_page(timeout=60_000) as pop:
                    await soft_click(btn)
                new_page = await pop.value
                try:
                    await new_page.wait_for_load_state(timeout=30_000)
                except Exception:
                    pass
                resp = await self.page.context.request.get(new_page.url)
                out.write_bytes(await resp.body())
                try:
                    await new_page.close()
                except Exception:
                    pass
            except Exception as exc:
                err = await error_text(self.page)
                return Step("error", f"PDF download fail: {err or exc}",
                            image=await page_png(self.page), ok=False)

        if not out.exists() or out.stat().st_size < 1024:
            return Step("error", "PDF khali aayi, dobara try karo.",
                        image=await page_png(self.page), ok=False)

        return Step("file", "e-Aadhaar PDF download ho gayi.", file=str(out))


# ------------------------------------------------------------------- manager
class FlowManager:
    """Owns the browser and the per-user sessions.

    start() never touches the network and never raises: the browser is brought
    up in a background task (downloading it on first run). The Telegram side
    stays online meanwhile, and a user request that arrives too early gets a
    BrowserUnavailable answer instead of the whole process dying.
    """

    def __init__(self, on_release=None) -> None:
        self._pw = None
        self._browser: Optional[Browser] = None
        self._flows: dict[int, Flow] = {}
        self._lock = asyncio.Lock()
        self._browser_lock = asyncio.Lock()
        self._janitor: Optional[asyncio.Task] = None
        self._warmup_task: Optional[asyncio.Task] = None
        self._on_release = on_release
        self.ready: bool = False
        self.error: str = ""
        self.browser_exe: str = ""
        self.bootstrap = None
        try:
            import bootstrap as bootstrap_mod

            self.bootstrap = bootstrap_mod
        except Exception:
            log.debug("bootstrap module not available", exc_info=True)

    # -- state ------------------------------------------------------------
    def info(self) -> dict:
        return {
            "ready": self.ready,
            "exe": self.browser_exe,
            "error": self.error,
            "connected": bool(self._browser is not None and self._browser.is_connected()),
        }

    # -- lifecycle --------------------------------------------------------
    async def start(self) -> None:
        if self._janitor is None:
            self._janitor = asyncio.create_task(self._reap())
        if self._warmup_task is None or self._warmup_task.done():
            self._warmup_task = asyncio.create_task(self._warmup())
        log.info("engine started - browser warms up in the background")

    async def _warmup(self) -> None:
        attempt = 0
        while True:
            ok = await self._ensure_browser()
            if ok:
                return
            attempt += 1
            delay = min(600, 15 * attempt)
            log.warning("browser not ready (%s) - retry in %ss",
                        self.error or "?", delay)
            await asyncio.sleep(delay)

    async def _ensure_browser(self) -> bool:
        async with self._browser_lock:
            if self._browser is not None and self._browser.is_connected():
                self.ready = True
                return True
            if self._browser is not None:
                try:
                    await self._browser.close()
                except Exception:
                    pass
                self._browser = None
            self.ready = False

            exe = CFG.chromium_path
            if self.bootstrap is not None:
                try:
                    res = await asyncio.to_thread(self.bootstrap.ensure)
                except Exception as exc:
                    log.exception("bootstrap crashed")
                    res = {"ok": False, "exe": exe, "missing": [str(exc)[:120]]}
                exe = res.get("exe") or exe
                if not res.get("ok") and not res.get("exe"):
                    self.error = "browser install failed: " + ", ".join(
                        str(x) for x in (res.get("missing") or ["unknown"])
                    )
                    return False

            try:
                if self._pw is None:
                    from playwright.async_api import async_playwright

                    self._pw = await async_playwright().start()
                self._browser = await self._launch(exe)
            except Exception as exc:
                first = (str(exc).splitlines() or [""])[0][:200]
                log.warning("browser launch failed: %s", first)
                self.error = f"browser launch failed: {first}"
                return False

            self.ready = True
            self.error = ""
            self.browser_exe = exe or ""
            log.info("browser up (headless=%s, concurrency=%s, exe=%s)",
                     CFG.headless, CFG.max_concurrent,
                     self.browser_exe or "playwright-default")
            return True

    async def _launch(self, exe: str = ""):
        launch_args = {
            "headless": CFG.headless,
            "args": [
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                "--disable-gpu",
                "--disable-background-networking",
                "--no-first-run",
                "--no-default-browser-check",
            ],
            "timeout": 60_000,
        }
        path = exe or CFG.chromium_path
        if path:
            launch_args["executable_path"] = path
        if CFG.proxy:
            launch_args["proxy"] = {"server": CFG.proxy}
        return await self._pw.chromium.launch(**launch_args)

    async def restart_browser(self) -> dict:
        """Close the current browser and bring a fresh one up (used by /browser)."""
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
        self.ready = False
        ok = await self._ensure_browser()
        return {"ok": ok, "exe": self.browser_exe, "error": self.error}

    async def stop(self) -> None:
        for task in (self._janitor, self._warmup_task):
            if task:
                task.cancel()
        for uid in list(self._flows):
            await self.release(uid, reason="shutdown")
        if self._browser:
            try:
                await self._browser.close()
            except Exception:
                pass
        if self._pw:
            try:
                await self._pw.stop()
            except Exception:
                pass
        self.ready = False

    async def acquire(self, user_id: int) -> Flow:
        async with self._lock:
            flow = self._flows.get(user_id)
            if flow is not None:
                flow.touch()
                return flow
            if len(self._flows) >= CFG.max_concurrent:
                raise Busy("Saare slots busy hain, thodi der baad try karo.")

            if self._browser is None or not self._browser.is_connected():
                ok = await self._ensure_browser()
                if not ok:
                    raise BrowserUnavailable(
                        "Browser abhi load ho raha hai (first time setup) — "
                        "1-2 minute baad dobara try karo."
                    )

            try:
                ctx = await self._browser.new_context(
                    accept_downloads=True,
                    viewport={"width": 1280, "height": 900},
                    user_agent=USER_AGENT,
                    locale="en-IN",
                    timezone_id="Asia/Kolkata",
                    ignore_https_errors=True,
                )
                page = await ctx.new_page()
            except Exception as exc:
                first = (str(exc).splitlines() or [""])[0][:200]
                log.warning("browser session failed: %s", first)
                self.ready = False
                try:
                    await self._browser.close()
                except Exception:
                    pass
                self._browser = None
                raise BrowserUnavailable(
                    "Browser restart ho raha hai — 30 second baad dobara try karo."
                ) from exc

            page.set_default_timeout(CFG.step_timeout)
            flow = Flow(user_id, page, ctx)
            self._flows[user_id] = flow
            return flow

    def get(self, user_id: int) -> Optional[Flow]:
        flow = self._flows.get(user_id)
        if flow:
            flow.touch()
        return flow

    def active_ids(self) -> list[int]:
        return list(self._flows.keys())

    async def release(self, user_id: int, reason: str = "done") -> None:
        flow = self._flows.pop(user_id, None)
        if flow:
            await flow.close()
        if self._on_release is not None:
            try:
                res = self._on_release(user_id, reason)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                log.exception("release hook failed")

    async def _reap(self) -> None:
        while True:
            await asyncio.sleep(30)
            now = time.time()
            for uid, flow in list(self._flows.items()):
                if now - flow.touched > CFG.flow_idle:
                    log.info("reaping idle flow for %s", uid)
                    await self.release(uid, reason="idle")
