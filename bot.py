#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""UIDAI e-Aadhaar Telegram bot — Telegram layer + sqlite + queue + PDF unlock.

Flow (one chat):
    /start -> Aadhaar number or mobile -> (queue) -> captcha image -> captcha text
           -> login OTP -> download captcha -> download OTP -> PDF in chat

Queue:
    * Ek time par CFG.max_concurrent requests (default 1) — ek complete, phir dusri.
    * Admin ki request sabse pehle (priority 0). Admin aaye to normal user ka
      chal raha session hata ke admin ko pehle diya jata hai.
"""

from __future__ import annotations

import asyncio
import heapq
import logging
import os
import re
import sqlite3
import time
from datetime import datetime
from typing import Any, Optional


def _ensure_deps() -> None:
    """Panel hosts sometimes start bot.py before pip ran — fix that here."""
    import subprocess
    import sys
    from pathlib import Path

    if os.getenv("ZAKA_DEPS_TRIED") == "1":
        return
    missing = []
    for mod in ("aiogram", "playwright", "pypdf"):
        try:
            __import__(mod)
        except Exception:
            missing.append(mod)
    if not missing:
        return

    req = Path(__file__).with_name("requirements.txt")
    if not req.exists():
        return

    os.environ["ZAKA_DEPS_TRIED"] = "1"
    print("[setup] missing python packages:", ", ".join(missing), flush=True)
    base = [
        sys.executable, "-m", "pip", "install", "--no-cache-dir",
        "--disable-pip-version-check", "-r", str(req),
    ]
    ok = subprocess.run(base).returncode == 0
    if not ok:
        ok = subprocess.run(base + ["--user"]).returncode == 0
    if ok:
        os.execv(sys.executable, [sys.executable, *sys.argv])


_ensure_deps()

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from engine import CFG, BrowserUnavailable, Busy, FlowManager, Step, digits_only

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logging.getLogger("aiogram.event").setLevel(logging.WARNING)
log = logging.getLogger("bot")

router = Router()
BOT: Optional[Bot] = None
DP: Optional[Dispatcher] = None
fm: Optional[FlowManager] = None
queue: Optional["QueueManager"] = None

OTP6 = re.compile(r"\b(\d{6})\b")
NON_DIGIT = re.compile(r"\D")

START_TEXT = (
    "👋 <b>e-Aadhaar download bot</b>\n\n"
    "UIDAI portal se seedha e-Aadhaar PDF nikalta hai — sab kuch yahin chat me.\n\n"
    "<b>Steps:</b>\n"
    "1️⃣ Aadhaar number (12 digit) ya registered mobile (10 digit) bhejo\n"
    "2️⃣ Captcha image aayega — jo dikh raha hai wahi type karo\n"
    "3️⃣ Aadhaar par aaya 6-digit login OTP bhejo\n"
    "4️⃣ Download OTP bhejo\n"
    "5️⃣ PDF yahin mil jayegi\n\n"
    "⚠️ OTP sirf aapke number par aata hai, bot use save nahi karta."
)

HELP_TEXT = (
    "<b>Commands</b>\n"
    "/start — naya kaam shuru karo\n"
    "/cancel — chalu kaam (ya queue) band karo\n"
    "/refresh — naya captcha mangvao\n"
    "/status — current step dekho\n"
    "/me — apna profile aur aaj ka usage\n"
    "/queue — queue me kaun hai (sabko dikhta hai)\n\n"
    "<b>Tips</b>\n"
    "• Captcha galat ho to bas dobara type karo, naya image aa jayega\n"
    "• Aadhaar ka OTP SMS forward bhi kar sakte ho — bot 6 digit khud nikal lega\n"
    "• PDF locked ho to password: naam ke pehle 4 letters CAPS + birth year (RAHU1990)\n"
    "• Ek time par ek hi request chalti hai — aap queue me ho to bas intezaar karo, "
    "bot khud captcha bhej dega"
)


# ---------------------------------------------------------------------- sqlite
_DB_PATH = os.path.join(CFG.data_dir, "bot.db")


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(_DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def db_init() -> None:
    os.makedirs(CFG.data_dir, exist_ok=True)
    with _conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                user_id    INTEGER PRIMARY KEY,
                username   TEXT,
                full_name  TEXT,
                joined_at  REAL,
                last_seen  REAL,
                jobs       INTEGER DEFAULT 0,
                banned     INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS jobs(
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER,
                identity   TEXT,
                status     TEXT,
                detail     TEXT,
                created    REAL,
                finished   REAL
            );
            CREATE INDEX IF NOT EXISTS idx_jobs_user ON jobs(user_id);
            """
        )


def touch_user(user_id: int, username: Optional[str], full_name: str = "") -> None:
    now = time.time()
    with _conn() as c:
        c.execute(
            "INSERT INTO users(user_id, username, full_name, joined_at, last_seen) "
            "VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
            "username=excluded.username, full_name=excluded.full_name, last_seen=excluded.last_seen",
            (user_id, username or "", full_name, now, now),
        )


def is_banned(user_id: int) -> bool:
    with _conn() as c:
        row = c.execute("SELECT banned FROM users WHERE user_id=?", (user_id,)).fetchone()
    return bool(row and row["banned"])


def set_ban(user_id: int, banned: bool) -> None:
    with _conn() as c:
        c.execute("UPDATE users SET banned=? WHERE user_id=?", (1 if banned else 0, user_id))


def jobs_today(user_id: int) -> int:
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    with _conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE user_id=? AND created>=? AND status='done'",
            (user_id, midnight),
        ).fetchone()
    return int(row["n"]) if row else 0


def start_job(user_id: int, identity: str) -> int:
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO jobs(user_id, identity, status, created) VALUES(?,?,?,?)",
            (user_id, identity, "running", time.time()),
        )
        return int(cur.lastrowid)


def finish_job(job_id: int, status: str, detail: str = "") -> None:
    with _conn() as c:
        c.execute(
            "UPDATE jobs SET status=?, detail=?, finished=? WHERE id=?",
            (status, detail[:400], time.time(), job_id),
        )
        c.execute(
            "UPDATE users SET jobs = jobs + 1 WHERE user_id = "
            "(SELECT user_id FROM jobs WHERE id=?)",
            (job_id,),
        )


def stats() -> dict:
    with _conn() as c:
        users = c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        done = c.execute("SELECT COUNT(*) AS n FROM jobs WHERE status='done'").fetchone()["n"]
        fail = c.execute("SELECT COUNT(*) AS n FROM jobs WHERE status='failed'").fetchone()["n"]
        today = c.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE created>=?",
            (datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp(),),
        ).fetchone()["n"]
    return {"users": users, "done": done, "fail": fail, "today": today}


def recent_jobs(limit: int = 10) -> list[Any]:
    with _conn() as c:
        rows = c.execute(
            "SELECT id, user_id, identity, status, created FROM jobs "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return list(rows)


def all_user_ids() -> list[int]:
    with _conn() as c:
        rows = c.execute("SELECT user_id FROM users WHERE banned=0").fetchall()
    return [int(r["user_id"]) for r in rows]


# ------------------------------------------------------------------- pdfcrypt
try:
    from pypdf import PdfReader, PdfWriter
except Exception:  # pragma: no cover
    PdfReader = PdfWriter = None  # type: ignore


def pdf_is_encrypted(path: str) -> bool:
    if PdfReader is None:
        return False
    try:
        return bool(PdfReader(path).is_encrypted)
    except Exception as exc:
        log.warning("pdf probe failed: %s", exc)
        return False


def pdf_decrypt(path: str, password: str) -> Optional[str]:
    """Write an unlocked copy next to the original and return its path."""
    if PdfReader is None:
        return None
    try:
        reader = PdfReader(path)
        if not reader.is_encrypted:
            return path
        if reader.decrypt(password or "") == 0:
            return None
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        out = os.path.splitext(path)[0] + "_open.pdf"
        with open(out, "wb") as fh:
            writer.write(fh)
        return out
    except Exception as exc:
        log.warning("pdf decrypt failed: %s", exc)
        return None


# ---------------------------------------------------------------------- states
class St(StatesGroup):
    identity = State()
    queued = State()
    aadhaar_only = State()
    captcha = State()
    login_otp = State()
    download_captcha = State()
    download_otp = State()
    pdf_password = State()


STAGE_TO_STATE = {
    "captcha": St.captcha,
    "login_otp": St.login_otp,
    "download_captcha": St.download_captcha,
    "download_otp": St.download_otp,
}


# ------------------------------------------------------------------- helpers
def kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label, callback_data=data) for label, data in row]
            for row in rows
        ]
    )


def only_digits(text: str) -> str:
    return NON_DIGIT.sub("", text or "")


def pick_otp(text: str) -> str:
    """Accept a bare OTP or a whole forwarded SMS."""
    match = OTP6.search(text or "")
    return match.group(1) if match else only_digits(text)[:6]


def check_user(user) -> tuple[bool, str]:
    """Return (allowed, reason). Works for both Message and CallbackQuery users."""
    touch_user(user.id, user.username, user.full_name)
    if not CFG.is_allowed(user.id) or is_banned(user.id):
        return False, "Aap is bot ko use nahi kar sakte."
    if not CFG.is_admin(user.id) and jobs_today(user.id) >= CFG.daily_quota:
        return False, f"Aaj ki limit ({CFG.daily_quota}) poori ho gayi. Kal phir try karo."
    return True, ""


async def blocked(message: Message) -> bool:
    if message.from_user is None:
        return True
    ok, reason = check_user(message.from_user)
    if not ok:
        await message.answer(reason)
    return not ok


# --------------------------------------------------------------------- queue
class QueueManager:
    """Priority FIFO: admin first, then arrival order; one flow at a time."""

    def __init__(self, manager: FlowManager) -> None:
        self.fm = manager
        self._heap: list[tuple[int, int, int]] = []
        self._items: dict[int, dict] = {}
        self._active: set[int] = set()
        self._seq = 0
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._task: Optional[asyncio.Task] = None

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        self._task = asyncio.create_task(self._worker())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    # -- introspection ----------------------------------------------------
    def active_count(self) -> int:
        return len(self._active)

    def waiting(self) -> list[dict]:
        return sorted(self._items.values(), key=lambda it: (it["priority"], it["seq"]))

    def position(self, user_id: int) -> int:
        for idx, item in enumerate(self.waiting(), start=1):
            if item["user_id"] == user_id:
                return idx
        return 0

    def is_active(self, user_id: int) -> bool:
        return user_id in self._active

    # -- enqueue / cancel -------------------------------------------------
    async def enqueue(self, message: Message, state: FSMContext, identity: str,
                      is_admin: bool) -> int:
        uid = message.from_user.id
        priority = 0 if is_admin else 1

        # admin aaye aur slot bhara ho to normal user ka session hata do
        if is_admin:
            for auid in list(self._active):
                if not CFG.is_admin(auid):
                    await self.fm.release(auid, reason="preempt")
                    await clear_state(auid)

        async with self._lock:
            existing = self._items.get(uid)
            if existing is not None:
                existing["message"] = message
                existing["state"] = state
                existing["identity"] = identity
                return self.position(uid)
            self._seq += 1
            item = {
                "user_id": uid,
                "message": message,
                "state": state,
                "identity": identity,
                "priority": priority,
                "seq": self._seq,
            }
            self._items[uid] = item
            heapq.heappush(self._heap, (priority, self._seq, uid))
            self._wake.set()
            return self.position(uid)

    async def cancel(self, user_id: int) -> bool:
        async with self._lock:
            return self._items.pop(user_id, None) is not None

    # -- flow release hook ------------------------------------------------
    async def on_flow_release(self, user_id: int, reason: str = "done") -> None:
        self._active.discard(user_id)
        self._wake.set()
        if reason == "idle":
            try:
                await notify(user_id, "⏱️ Session timeout ho gaya (koi reply nahi aaya).\n"
                                      "/start se dobara shuru karo.")
            except Exception:
                pass
        elif reason == "preempt":
            try:
                await notify(user_id, "⚡ Admin ki request pehle chal rahi hai — aapka session "
                                      "band hua. Thodi der baad /start se dobara try karo.")
            except Exception:
                pass

    # -- worker -----------------------------------------------------------
    async def _worker(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            while True:
                async with self._lock:
                    if len(self._active) >= CFG.max_concurrent or not self._heap:
                        break
                    _prio, seq, uid = heapq.heappop(self._heap)
                    item = self._items.get(uid)
                    if item is None or item["seq"] != seq:
                        continue
                    self._items.pop(uid, None)
                    self._active.add(uid)
                asyncio.create_task(self._run(item))
            await asyncio.sleep(0)

    async def _run(self, item: dict) -> None:
        uid = item["user_id"]
        message: Message = item["message"]
        state: FSMContext = item["state"]
        identity = item["identity"]
        try:
            flow = await fm.acquire(uid)
            if not flow.job_id:
                flow.job_id = start_job(uid, identity)
            step = await flow.open_login()
            if step.failed:
                await deliver(message, state, step)
                return
            step = await flow.submit_identity(identity)
            await deliver(message, state, step)
        except Busy as exc:
            self._active.discard(uid)
            await notify(uid, f"🚦 {exc}")
            await self.enqueue(message, state, identity, CFG.is_admin(uid))
        except BrowserUnavailable as exc:
            self._active.discard(uid)
            log.info("browser unavailable for %s: %s", uid, exc)
            try:
                await fm.release(uid, reason="error")
            except Exception:
                pass
            try:
                await state.set_state(St.identity)
            except Exception:
                pass
            try:
                await notify(uid, f"⏳ {exc}\n\nSetup finish hote hi number dobara bhej do.")
            except Exception:
                pass
        except Exception as exc:  # noqa: BLE001
            log.exception("queue job failed for %s", uid)
            try:
                await notify(uid, "❌ Kuch galat ho gaya. Dobara /start karo.")
            except Exception:
                pass
            flow = fm.get(uid)
            if flow and flow.job_id:
                finish_job(flow.job_id, "failed", str(exc))
            await fm.release(uid, reason="error")
            try:
                await state.clear()
            except Exception:
                pass


async def notify(user_id: int, text: str) -> None:
    if BOT is not None:
        await BOT.send_message(user_id, text)


async def clear_state(user_id: int) -> None:
    if DP is not None and BOT is not None:
        try:
            ctx = DP.fsm.get_context(BOT, chat_id=user_id, user_id=user_id)
            await ctx.clear()
        except Exception:
            pass


# --------------------------------------------------------------- delivery
async def deliver(message: Message, state: FSMContext, step: Step) -> None:
    """Push one engine step back into the chat and move the FSM forward."""
    user_id = message.from_user.id

    if step.stage == "file" and step.file:
        await finish_pdf(message, state, step.file)
        return

    markup = None
    if step.stage in ("captcha", "download_captcha"):
        markup = kb([("🔄 Naya captcha", "refresh"), ("❌ Cancel", "cancel")])

    if step.image:
        await message.answer_photo(
            BufferedInputFile(step.image, filename="captcha.png"),
            caption=step.text,
            reply_markup=markup,
        )
    else:
        await message.answer(step.text, reply_markup=markup)

    target = STAGE_TO_STATE.get(step.stage)
    if target is not None:
        await state.set_state(target)
    elif step.stage == "error":
        flow = fm.get(user_id)
        if flow and flow.job_id:
            finish_job(flow.job_id, "failed", step.text)
            flow.job_id = None
        await fm.release(user_id, reason="error")
        await state.clear()


async def finish_pdf(message: Message, state: FSMContext, path: str) -> None:
    user_id = message.from_user.id
    flow = fm.get(user_id)

    if pdf_is_encrypted(path):
        await state.set_state(St.pdf_password)
        await state.update_data(pdf_path=path)
        await message.answer(
            "🔐 PDF password-protected hai.\n\n"
            "Password bhejo — <b>naam ke pehle 4 letters (CAPS) + birth year</b>\n"
            "jaise: <code>RAHU1990</code>\n\n"
            "Ya /skip bhejo, locked PDF jaisi hai waisi hi mil jayegi."
        )
        return

    await upload(message, path)
    if flow and flow.job_id:
        finish_job(flow.job_id, "done", "delivered")
    await fm.release(user_id, reason="done")
    await state.clear()


async def upload(message: Message, path: str, caption: str = "✅ Ye rahi aapki e-Aadhaar") -> None:
    try:
        with open(path, "rb") as fh:
            payload = fh.read()
    except OSError as exc:
        await message.answer(f"File padhne me dikkat aayi: {exc}")
        return
    name = os.path.basename(path)
    await message.answer_document(
        BufferedInputFile(payload, filename=name), caption=caption
    )
    try:
        os.unlink(path)
    except OSError:
        pass


def build_caption(aadhaar: str) -> str:
    tail = aadhaar[-4:] if aadhaar else ""
    return f"✅ e-Aadhaar ready (XXXX XXXX {tail})" if tail else "✅ e-Aadhaar ready"


# ------------------------------------------------------------------ commands
@router.message(CommandStart())
async def on_start(message: Message, state: FSMContext) -> None:
    uid = message.from_user.id
    await queue.cancel(uid)
    await state.clear()
    await fm.release(uid, reason="restart")
    user = message.from_user
    touch_user(user.id, user.username, user.full_name)
    await message.answer(
        START_TEXT,
        reply_markup=kb([("📄 e-Aadhaar download", "go")], [("ℹ️ Help", "help")]),
    )


@router.message(Command("help"))
async def on_help(message: Message) -> None:
    await message.answer(HELP_TEXT)


@router.message(Command("cancel"))
async def on_cancel(message: Message, state: FSMContext) -> None:
    uid = message.from_user.id
    await queue.cancel(uid)
    await state.clear()
    await fm.release(uid, reason="cancel")
    await message.answer("Cancel ho gaya. Naya kaam shuru karna ho to /start bhejo.")


@router.message(Command("me"))
async def on_me(message: Message) -> None:
    user = message.from_user
    touch_user(user.id, user.username, user.full_name)
    used = jobs_today(user.id)
    await message.answer(
        f"🆔 ID: <code>{user.id}</code>\n"
        f"👤 {user.full_name}\n"
        f"📊 Aaj ke downloads: {used}/{CFG.daily_quota}"
    )


@router.message(Command("status"))
async def on_status(message: Message, state: FSMContext) -> None:
    uid = message.from_user.id
    current = await state.get_state()
    flow = fm.get(uid)
    parts = [f"State: {current or 'idle'}"]
    if flow:
        parts.append(f"Login: {'done' if flow.logged_in else 'pending'}")
        if flow.identity:
            parts.append(f"Identity: {flow.identity}")
    else:
        parts.append("Koi active session nahi.")
    pos = queue.position(uid)
    if pos:
        parts.append(f"Queue position: {pos}")
    await message.answer("\n".join(parts))


@router.message(Command("queue"))
async def on_queue(message: Message) -> None:
    active = queue.active_count()
    wait = queue.waiting()
    lines = [f"🚦 <b>Queue</b> — active: {active}/{CFG.max_concurrent}"]
    if not wait:
        lines.append("Queue khali hai.")
    else:
        for idx, item in enumerate(wait, start=1):
            tag = "⭐ admin" if item["priority"] == 0 else ""
            lines.append(f"{idx}. <code>{item['user_id']}</code> {tag}".strip())
    await message.answer("\n".join(lines))


# admin shortcut: /otp <mobile|aadhaar> — direct admin-priority queue
@router.message(Command("otp"))
async def on_otp_cmd(message: Message, state: FSMContext) -> None:
    if not CFG.is_admin(message.from_user.id):
        return
    raw = only_digits((message.text or "").partition(" ")[2])
    if len(raw) not in (10, 12, 16):
        await message.answer("Use: /otp 7282838211")
        return
    await state.clear()
    await enqueue_identity(message, state, raw)


@router.message(Command("refresh"))
async def on_refresh(message: Message, state: FSMContext) -> None:
    flow = fm.get(message.from_user.id)
    current = await state.get_state()
    if flow is None or current not in (St.captcha.state, St.download_captcha.state):
        await message.answer("Abhi captcha step par nahi ho. /start se shuru karo.")
        return
    step = (
        await flow.open_download()
        if current == St.download_captcha.state
        else await flow.open_login()
    )
    if current == St.captcha.state and flow.identity:
        step = await flow.submit_identity(flow.identity)
    await deliver(message, state, step)


@router.callback_query(F.data == "help")
async def cb_help(call: CallbackQuery) -> None:
    await call.message.answer(HELP_TEXT)
    await call.answer()


@router.callback_query(F.data == "cancel")
async def cb_cancel(call: CallbackQuery, state: FSMContext) -> None:
    uid = call.from_user.id
    await queue.cancel(uid)
    await state.clear()
    await fm.release(uid, reason="cancel")
    await call.message.answer("Cancel ho gaya.")
    await call.answer()


@router.callback_query(F.data == "go")
async def cb_go(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    ok, reason = check_user(call.from_user)
    if not ok:
        await call.message.answer(reason)
        return
    uid = call.from_user.id
    await state.set_state(St.identity)
    await call.message.answer(
        "📱 <b>Aadhaar number</b> (12 digit) ya <b>registered mobile</b> (10 digit) bhejo:\n\n"
        "Cancel karne ke liye /cancel"
    )


# ------------------------------------------------------------------ flow steps
async def enqueue_identity(message: Message, state: FSMContext, raw: str) -> None:
    uid = message.from_user.id
    is_admin = CFG.is_admin(uid)

    # purana session/queue entry hata do
    if fm.get(uid) is not None:
        await fm.release(uid, reason="restart")
    await queue.cancel(uid)

    await state.set_state(St.queued)
    pos = await queue.enqueue(message, state, raw, is_admin)

    ahead = pos - 1 + queue.active_count()
    if ahead > 0:
        prio_note = " (admin priority)" if is_admin else ""
        await message.answer(
            f"⏳ Queue me lag gaya{prio_note} — aapse pehle {ahead} request chal rahi hai.\n"
            "Baari aate hi captcha bhej dunga. Intezaar karo, /cancel se nikal sakte ho."
        )


@router.message(StateFilter(St.identity), F.text)
async def on_identity(message: Message, state: FSMContext) -> None:
    if await blocked(message):
        return
    raw = only_digits(message.text)
    if len(raw) not in (10, 12, 16):
        await message.answer("❌ 12-digit Aadhaar ya 10-digit mobile bhejo.")
        return
    await message.answer("⏳ UIDAI page khol raha hoon, 10-20 second lagenge...")
    await enqueue_identity(message, state, raw)


@router.message(StateFilter(St.queued), F.text)
async def on_queued(message: Message, state: FSMContext) -> None:
    uid = message.from_user.id
    pos = queue.position(uid)
    if pos:
        await message.answer(
            f"⏳ Aap queue me ho — position {pos}.\n"
            "Baari aate hi captcha aa jayega. /cancel se queue se nikal sakte ho."
        )
    else:
        await state.clear()
        await message.answer("Session restart ho gaya. /start ya number bhejo.")


@router.message(StateFilter(St.captcha), F.text)
async def on_captcha(message: Message, state: FSMContext) -> None:
    flow = fm.get(message.from_user.id)
    if flow is None:
        await message.answer("Session expire ho gaya. /start se dobara shuru karo.")
        await state.clear()
        return
    step = await flow.submit_captcha(message.text, stage="captcha")
    await deliver(message, state, step)


@router.message(StateFilter(St.login_otp), F.text)
async def on_login_otp(message: Message, state: FSMContext) -> None:
    user_id = message.from_user.id
    flow = fm.get(user_id)
    if flow is None:
        await message.answer("Session expire ho gaya. /start se dobara shuru karo.")
        await state.clear()
        return

    step = await flow.submit_login_otp(pick_otp(message.text))
    if step.failed:
        await deliver(message, state, step)
        return

    await message.answer("✅ Login ho gaya. Download page khol raha hoon...")

    if not flow.aadhaar:
        await state.set_state(St.aadhaar_only)
        await message.answer("📄 Download ke liye Aadhaar number (12 digit) bhejo:")
        return

    step = await flow.open_download()
    await deliver(message, state, step)


@router.message(StateFilter(St.aadhaar_only), F.text)
async def on_aadhaar_only(message: Message, state: FSMContext) -> None:
    flow = fm.get(message.from_user.id)
    if flow is None:
        await message.answer("Session expire ho gaya. /start se dobara shuru karo.")
        await state.clear()
        return
    raw = only_digits(message.text)
    if len(raw) not in (12, 16):
        await message.answer("❌ 12-digit Aadhaar number bhejo.")
        return
    flow.aadhaar = raw
    step = await flow.open_download()
    await deliver(message, state, step)


@router.message(StateFilter(St.download_captcha), F.text)
async def on_download_captcha(message: Message, state: FSMContext) -> None:
    flow = fm.get(message.from_user.id)
    if flow is None:
        await message.answer("Session expire ho gaya. /start se dobara shuru karo.")
        await state.clear()
        return
    step = await flow.submit_captcha(message.text, stage="download_captcha")
    await deliver(message, state, step)


@router.message(StateFilter(St.download_otp), F.text)
async def on_download_otp(message: Message, state: FSMContext) -> None:
    flow = fm.get(message.from_user.id)
    if flow is None:
        await message.answer("Session expire ho gaya. /start se dobara shuru karo.")
        await state.clear()
        return
    await message.answer("⏳ PDF nikal raha hoon...")
    step = await flow.submit_download_otp(pick_otp(message.text))
    if step.stage == "file" and step.file:
        aadhaar = flow.aadhaar or flow.identity
        await finish_pdf_with_caption(message, state, step.file, build_caption(aadhaar))
        return
    await deliver(message, state, step)


async def finish_pdf_with_caption(
    message: Message, state: FSMContext, path: str, caption: str
) -> None:
    user_id = message.from_user.id
    flow = fm.get(user_id)

    if pdf_is_encrypted(path):
        await state.set_state(St.pdf_password)
        await state.update_data(pdf_path=path, caption=caption)
        await message.answer(
            "🔐 PDF locked hai.\n\n"
            "Password bhejo — naam ke pehle 4 letters (CAPS) + birth year, jaise "
            "<code>RAHU1990</code>\n"
            "Ya /skip bhejo."
        )
        return

    await upload(message, path, caption)
    if flow and flow.job_id:
        finish_job(flow.job_id, "done", "delivered")
    await fm.release(user_id, reason="done")
    await state.clear()


@router.message(StateFilter(St.pdf_password), Command("skip"))
async def on_skip_password(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    path = data.get("pdf_path")
    caption = data.get("caption", "✅ e-Aadhaar (locked)")
    if path and os.path.exists(path):
        await upload(message, path, caption + " — password ke bina")
    flow = fm.get(message.from_user.id)
    if flow and flow.job_id:
        finish_job(flow.job_id, "done", "delivered_locked")
    await fm.release(message.from_user.id, reason="done")
    await state.clear()


@router.message(StateFilter(St.pdf_password), F.text)
async def on_pdf_password(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    path = data.get("pdf_path")
    caption = data.get("caption", "✅ Ye rahi aapki e-Aadhaar")
    if not path or not os.path.exists(path):
        await message.answer("PDF file nahi mili, dobara download karo. /start")
        await state.clear()
        return

    unlocked = pdf_decrypt(path, message.text.strip())
    if not unlocked:
        await message.answer("❌ Password galat laga. Dobara try karo ya /skip bhejo.")
        return

    await upload(message, unlocked, caption)
    flow = fm.get(message.from_user.id)
    if flow and flow.job_id:
        finish_job(flow.job_id, "done", "delivered_unlocked")
    await fm.release(message.from_user.id, reason="done")
    await state.clear()


# ------------------------------------------------------------------ admin
def admin_only(user_id: int) -> bool:
    return CFG.is_admin(user_id)


@router.message(Command("stats"))
async def on_stats(message: Message) -> None:
    if not admin_only(message.from_user.id):
        return
    s = stats()
    await message.answer(
        "📊 <b>Stats</b>\n"
        f"Users: {s['users']}\n"
        f"Done: {s['done']}\n"
        f"Failed: {s['fail']}\n"
        f"Today: {s['today']}\n"
        f"Active sessions: {queue.active_count()}/{CFG.max_concurrent}\n"
        f"Queue: {len(queue.waiting())}"
    )


@router.message(Command("jobs"))
async def on_jobs(message: Message) -> None:
    if not admin_only(message.from_user.id):
        return
    rows = recent_jobs(10)
    if not rows:
        await message.answer("Abhi koi job nahi.")
        return
    lines = ["<b>Last jobs</b>"]
    for row in rows:
        lines.append(f"#{row['id']} · {row['user_id']} · {row['identity']} · {row['status']}")
    await message.answer("\n".join(lines))


@router.message(Command("browser"))
async def on_browser(message: Message) -> None:
    """Admin: check browser state, or force a fresh setup attempt."""
    if not admin_only(message.from_user.id):
        return
    info = fm.info()
    if info["ready"] and info["connected"]:
        await message.answer("✅ Browser ready.\n<code>" + (info["exe"] or "playwright-default") + "</code>")
        return
    await message.answer("🔧 Browser setup chal raha hai, ek second...")
    res = await fm.restart_browser()
    if res["ok"]:
        await message.answer("✅ Browser ready ho gaya.\n<code>" + (res["exe"] or "playwright-default") + "</code>")
    else:
        await message.answer("❌ Browser abhi ready nahi: " + (res["error"] or "unknown")[:400])


@router.message(Command("diag"))
async def on_diag(message: Message) -> None:
    """Admin: python/playwright/disk snapshot, handy on a panel host."""
    if not admin_only(message.from_user.id):
        return
    import platform
    import shutil
    from importlib import metadata

    info = fm.info()
    try:
        du = shutil.disk_usage(os.path.expanduser("~"))
        disk = f"{du.free / 1048576:.0f} MB free / {du.total / 1048576:.0f} MB"
    except Exception:
        disk = "?"
    try:
        pwv = metadata.version("playwright")
    except Exception:
        pwv = "missing"
    lines = [
        "🩺 <b>Diagnostics</b>",
        f"python: {platform.python_version()}",
        f"playwright: {pwv}",
        f"browser ready: {info['ready']} · connected: {info['connected']}",
        f"browser exe: <code>{info['exe'] or 'playwright-default'}</code>",
        f"home disk: {disk}",
        f"last error: {info['error'] or '-'}",
    ]
    await message.answer("\n".join(lines))


@router.message(Command("ban"))
async def on_ban(message: Message) -> None:
    if not admin_only(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await message.answer("Use: /ban &lt;user_id&gt;")
        return
    set_ban(int(parts[1]), True)
    await fm.release(int(parts[1]), reason="ban")
    await queue.cancel(int(parts[1]))
    await message.answer("Ban ho gaya.")


@router.message(Command("unban"))
async def on_unban(message: Message) -> None:
    if not admin_only(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await message.answer("Use: /unban &lt;user_id&gt;")
        return
    set_ban(int(parts[1]), False)
    await message.answer("Unban ho gaya.")


@router.message(Command("broadcast"))
async def on_broadcast(message: Message) -> None:
    if not admin_only(message.from_user.id):
        return
    text = (message.text or "").partition(" ")[2].strip()
    if not text:
        await message.answer("Use: /broadcast <message>")
        return
    sent = failed = 0
    for uid in all_user_ids():
        try:
            await message.bot.send_message(uid, text)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)
    await message.answer(f"Broadcast: {sent} sent, {failed} failed.")


# ------------------------------------------------------------------ fallback
@router.message()
async def on_other(message: Message) -> None:
    await message.answer(
        "Samajh nahi aaya. /start se naya download shuru karo, ya /help dekho."
    )


# ------------------------------------------------------------------ bootstrap
async def _boot_notice() -> None:
    """Tell admins once when the browser is still setting itself up."""
    await asyncio.sleep(20)
    if fm is None or fm.ready:
        return
    for aid in sorted(CFG.admin_ids):
        try:
            await BOT.send_message(
                aid,
                "⏳ Browser background me setup ho raha hai (first boot 1-3 min).\n"
                "Ready hone par /browser se check kar sakte ho.",
            )
        except Exception:
            pass


async def main() -> None:
    global fm, queue, BOT, DP

    if not CFG.bot_token:
        raise SystemExit("BOT_TOKEN missing — bot.py me daalo ya env set karo.")

    CFG.ensure_dirs()
    db_init()

    BOT = Bot(CFG.bot_token)
    DP = Dispatcher(storage=MemoryStorage())

    def _on_release(uid: int, reason: str):
        return queue.on_flow_release(uid, reason) if queue else None

    fm = FlowManager(on_release=_on_release)
    try:
        await fm.start()
    except Exception:
        # the bot must never die because the browser is not ready yet
        log.exception("engine start failed - bot keeps running")

    queue = QueueManager(fm)
    queue.start()

    DP.include_router(router)

    try:
        await BOT.delete_webhook(drop_pending_updates=True)
    except Exception:
        log.exception("delete_webhook failed - continuing")

    log.info("polling started (admin ids: %s)", sorted(CFG.admin_ids))
    asyncio.create_task(_boot_notice())

    try:
        while True:
            try:
                await DP.start_polling(BOT)
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # network blip / token already used elsewhere: stay alive, retry
                first = (str(exc).splitlines() or [""])[0][:200]
                log.error("polling stopped (%s) - retrying in 15s", first)
                await asyncio.sleep(15)
    finally:
        queue.stop()
        await fm.stop()
        await BOT.session.close()


def run_forever() -> None:
    """Supervisor loop: the process must never exit on a panel host.

    Wispbyte marks the server offline (and stops auto-restarting) as soon as
    the python process ends - even when it exits with code 0. So if polling
    stops or main() raises, we log it and start again instead of dying.
    """
    import traceback

    attempt = 0
    while True:
        attempt += 1
        try:
            asyncio.run(main())
            # start_polling returned normally -> treat it as a stop and restart
            print("[bot] polling stopped - restarting", flush=True)
        except KeyboardInterrupt:
            return
        except SystemExit as exc:
            code = exc.code
            if code not in (0, None):
                print(f"[bot] stopped: {code}", flush=True)
        except BaseException:
            traceback.print_exc()
        delay = min(60, 5 * attempt)
        print(f"[bot] restarting in {delay}s", flush=True)
        time.sleep(delay)


if __name__ == "__main__":
    run_forever()
