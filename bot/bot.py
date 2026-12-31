#!/usr/bin/env python3
import asyncio
import html
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import sys
import time
import traceback
import uuid
import zipfile
from urllib.parse import urlparse
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
from aiogram import Bot, Dispatcher, F, BaseMiddleware
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.filters import CommandStart
from aiogram.types import (
    CopyTextButton, Message, CallbackQuery, FSInputFile,
    InlineKeyboardMarkup, InlineKeyboardButton,
)

from bot import config, node_ca, db, panel, broadcast, subjects
from bot.lang import CURRENT_USER
from bot.skin import Skin, fa
from bot.nodes import NodeRegistry, should_offload, resolve_enabled
from bot.node_api import start_node_api
from bot.offload_bundle import build_job_bundle
from bot.reports import (PendingReports, RecentJobs, PackageKeeper,
                         accepts_as_report_text, format_report)
from vadana.connect import (parse_recording_url, ConnectClient, Recording,
                            is_valid_recording, resolve_room_recording,
                            resolves_public, check_package)
from vadana.slides import download_slides, category_of, find_shared_files, find_shared_videos, shown_names
from vadana import audio as audio_mod
from vadana import geo
from vadana import diagnose as diag_mod
from vadana import presentation as pres_mod
from vadana import video as video_mod
from vadana import whiteboard as wb_mod

os.makedirs(config.LOG_DIR, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    handlers=[
        RotatingFileHandler(os.path.join(config.LOG_DIR, "bot.log"),
                            maxBytes=2_000_000, backupCount=5, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("vadana.bot")

STORE_PATH = os.path.join(config.CACHE_DIR, "store.json")

def _store_load():
    try:
        with open(STORE_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    for k in ("video", "wb", "files", "video_day", "stats", "meta", "retry"):
        data.setdefault(k, {})
    return data

STORE = _store_load()

os.makedirs(config.CACHE_DIR, exist_ok=True)
db.init(os.path.join(config.CACHE_DIR, "users.db"))

def _store_save():
    os.makedirs(config.CACHE_DIR, exist_ok=True)
    tmp = STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(STORE, f, ensure_ascii=False)
    os.replace(tmp, STORE_PATH)

def _store_get(kind, rec_id):
    return STORE.get(kind, {}).get(rec_id)

def _store_put(kind, rec_id, val):
    STORE.setdefault(kind, {})[rec_id] = val
    _store_save()

LINK_RE = re.compile(r"https?://[\w.-]+\.[\w-]+(?::\d+)?/\S*")
BBB_RE = re.compile(r"/[0-9a-f]{40}-\d{13}|/playback/presentation/")

WELCOME = (
    "👋 سلام، خوش آمدید\n\n"
    "لینک ضبط کلاس را بفرستید تا پاورپوینت، وایت‌برد، ویدیو و جزوه آن را تحویل بگیرید.\n\n"
    "🔗 لینک را از کجا بیاورم؟\n"
    "۱. وارد سامانه دانشگاه شوید.\n"
    "۲. ضبط کلاس را باز کنید.\n"
    "۳. آدرس بالای مرورگر را کامل کپی کنید و اینجا بفرستید."
)
MENU = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="👤 پروفایل", callback_data="menu:profile"),
     InlineKeyboardButton(text="💬 پشتیبانی", callback_data="menu:support", style="success")],
    [InlineKeyboardButton(text="🌐 English", callback_data="menu:lang")],
])
CANCEL_KB = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="❌ لغو", callback_data="job_cancel", style="danger")]])
BACK_KB = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="menu:main")]])
RETRY_KB = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="🔄 تلاش مجدد", callback_data="job_retry", style="success")],
    [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="menu:main")]])

LAST_JOB: dict[int, dict] = {}

SYMPTOMS = [
    ("blank", "صفحه سفید است / اسلاید دیده نمی‌شود"),
    ("audio", "صدا ندارد یا قطع‌ووصل می‌شود"),
    ("short", "ویدیو از کلاس کوتاه‌تر است"),
    ("board", "نوشته‌های تخته ناقص است"),
    ("sync",  "صدا و تصویر هماهنگ نیست"),
    ("open",  "فایل اصلاً باز نمی‌شود"),
    ("other", "مورد دیگر"),
]

NEED_TEXT = ("مشکل را در یک پیام کوتاه بنویسید تا بررسی کنیم.")

SUPPORT_SYMPTOMS = [
    ("pay",   "مشکل در پرداخت یا اشتراک"),
    ("acc",   "مشکل در حساب یا ورود"),
    ("link",  "لینک کلاس پذیرفته نمی‌شود"),
    ("slow",  "ربات کند است یا خطا می‌دهد"),
    ("other", "مورد دیگر"),
]
OTHER = "مورد دیگر"

def _symptoms_for(rec_id):
    return SUPPORT_SYMPTOMS if rec_id == "support" else SYMPTOMS

def _symptom_kb(rec_id):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=lbl, callback_data=f"rsym:{code}:{rec_id}")]
        for code, lbl in _symptoms_for(rec_id)])

def _report_kb(rec_id):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❗ گزارش مشکل", callback_data=f"report:{rec_id}", style="danger")]])

SUPPORT_KB = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="❗ گزارش مشکل", callback_data="report:support", style="danger")],
    [InlineKeyboardButton(text="🔗 معرفی و سورس‌کد", url="https://pvboy.dev/blog/vadana-extractor")],
    [InlineKeyboardButton(text="⬅️ بازگشت", callback_data="menu:main")],
])

FT_LABEL = {"doc": "سند", "audio": "صدا", "video": "ویدیو", "image": "تصویر", "all": "فایل"}
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".m4v"}

class LinkProblem(Exception):
    """A link that cannot work, with the reason in the user's words."""

REFUSED = {
    "down": "⚠️ سرور دانشگاه جواب نمی‌دهد\n\nکمی بعد همین لینک را دوباره بفرستید.",
    "gone": "❌ این ضبط پیدا نشد\n\nیا از سرور دانشگاه پاک شده یا لینک ناقص کپی شده است.",
    "nodownload": ("🔒 دانشگاه دانلود این کلاس را بسته است\n\n"
                   "اگر موقع کپی لینک وارد سامانه نبودید، وارد شوید و لینک تازه را بفرستید."),
    "notconnect": "❌ این لینک ضبط Adobe Connect نیست\n\nلینک صفحه پخش کلاس را بفرستید.",
}

def _friendly_error(exc: Exception) -> str:
    """Map a job exception to a clear Persian message (session / timeout / disk / corrupt)."""
    if isinstance(exc, LinkProblem):
        return str(exc)
    s = str(exc).lower()
    if "too large" in s:
        return "❌ حجم این کلاس زیاد است و ربات نمی‌تواند آن را آماده کند."
    if "not a package" in s or "login" in s or "session" in s or "expired" in s or "401" in s or "403" in s:
        return ("🔑 لینک تازه لازم است\n\n"
                "این لینک منقضی شده یا بدون ورود کپی شده است. وارد سامانه دانشگاه شوید، همان کلاس را "
                "باز کنید و آدرس کامل بالای مرورگر را بفرستید.")
    if isinstance(exc, zipfile.BadZipFile):
        return "❌ فایل کلاس ناقص رسید\n\nچند لحظه بعد دوباره تلاش کنید."
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        return "❌ ربات الان جا ندارد\n\nکمی بعد دوباره تلاش کنید."
    if "timed out" in s or "timeout" in s or "connection" in s or "proxy" in s:
        return ("⚠️ ارتباط با سرور دانشگاه قطع شد\n\n"
                "چند لحظه صبر کنید و «تلاش مجدد» را بزنید.")
    return ("❌ مشکلی پیش آمد\n\nهمین لینک را دوباره بفرستید. اگر باز هم نشد، کلاس را در سامانه "
            "دانشگاه دوباره باز کنید و لینک تازه‌اش را بفرستید.")

def _is_transient(exc: Exception) -> bool:
    """True for faults a plain retry can fix (network blip / incomplete download),
    False for ones it can't (needs login, expired session, disk full)."""
    if isinstance(exc, zipfile.BadZipFile):
        return True
    if isinstance(exc, LinkProblem):
        return False
    s = str(exc).lower()
    if any(k in s for k in ("not a package", "login", "session", "expired", "401", "403")):
        return False
    return any(k in s for k in ("timed out", "timeout", "connection", "proxy",
                                "aborted", "disconnect", "reset"))

STAGE = {
    "parse": "🔎 در حال بررسی نوع ضبط…",
    "audio": "🎧 در حال جداسازی صدا…",
    "render": "📝 در حال ساخت وایت‌برد…",
    "encode": "🎬 در حال آماده‌سازی ویدیو…",
    "done": "✅ آماده",
}
STAGE_MEDIA = dict(STAGE, render="📊 در حال آماده‌سازی اسلایدها…")
L_FETCH = "📥 در حال دریافت کلاس…"
L_CLIP = "📥 در حال دریافت ویدیوی استاد…"
L_SHRINK = "🎬 در حال سبک کردن ویدیو…"
L_WB_RENDER = "📝 در حال آماده‌سازی صفحات وایت‌برد…"
L_PREP = "📄 در حال آماده‌سازی فایل‌ها…"

USER_MODE: dict[int, str] = {}
USER_FILETYPE: dict[int, str] = {}
ACTIVE_USERS: set[int] = set()
REPORTS = PendingReports()
RECENT_JOBS = RecentJobs()
PKGS = PackageKeeper(os.path.join(config.CACHE_DIR, "pkgs"))
ACTIVE_TASKS: dict[int, asyncio.Task] = {}
ACTIVE_STOP: dict[int, asyncio.Event] = {}
ACTIVE_STATUS: dict[int, Message] = {}
LAST_USED: dict[int, float] = {}
SLIDES_SEM = asyncio.Semaphore(config.MAX_CONCURRENT)
VIDEO_SEM = asyncio.Semaphore(config.MAX_VIDEO_CONCURRENT)
CLIP_SEM = asyncio.Semaphore(1)
REG = None
NODE_EVENTS: dict[str, asyncio.Event] = {}

_session = AiohttpSession(api=TelegramAPIServer.from_base(config.LOCAL_API_URL)) \
    if config.LOCAL_API_URL else None
bot = Bot(config.BOT_TOKEN, session=_session,
          default=DefaultBotProperties(allow_sending_without_reply=True))
def _is_english(uid) -> bool:
    return STORE.get("lang", {}).get(str(uid)) == "en"

bot.session.middleware(Skin(_is_english))
dp = Dispatcher()

_touched: dict[int, float] = {}

class ThrottleMiddleware(BaseMiddleware):
    """Per-user flood guard. At most BURST updates per WINDOW seconds; anything over
    that is dropped before any handler runs — so one user can't pin the server or
    push the bot past Telegram's send limits (a dropped update sends nothing). The
    user is told once per window, then ignored until they ease off. Admins exempt."""
    WINDOW = 8.0
    BURST = 10

    def __init__(self):
        self._hits: dict[int, deque] = defaultdict(deque)
        self._warned: dict[int, float] = {}

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user:
            CURRENT_USER.set(user.id)
            t = time.monotonic()
            if t - _touched.get(user.id, 0) >= 60:
                _touched[user.id] = t
                try:
                    db.touch_user(user.id, user.username, user.full_name)
                except Exception:
                    pass
            try:
                blocked = user.id not in config.ADMINS and db.is_banned(user.id)
            except Exception:
                blocked = False
            if blocked:
                try:
                    if isinstance(event, CallbackQuery):
                        await event.answer("🚫 دسترسی شما مسدود شده است.", show_alert=True)
                    elif isinstance(event, Message):
                        await event.reply("🚫 دسترسی شما به این ربات مسدود شده است.")
                except Exception:
                    pass
                return
        if user and user.id not in config.ADMINS:
            now = time.monotonic()
            dq = self._hits[user.id]
            while dq and now - dq[0] > self.WINDOW:
                dq.popleft()
            if len(dq) >= self.BURST:
                if now - self._warned.get(user.id, 0) > self.WINDOW:
                    self._warned[user.id] = now
                    await self._warn(event)
                return
            dq.append(now)
        return await handler(event, data)

    @staticmethod
    async def _warn(event):
        try:
            if isinstance(event, CallbackQuery):
                await event.answer("⏳ کمی آرام‌تر؛ چند لحظه صبر کنید.")
            elif isinstance(event, Message):
                await event.reply("⏳ پیام‌های زیادی پشت‌هم فرستادید؛ چند لحظه صبر کنید.")
        except Exception:
            pass

_throttle = ThrottleMiddleware()
dp.message.outer_middleware(_throttle)
dp.callback_query.outer_middleware(_throttle)

def _fmt(s) -> str:
    s = max(0, int(s))
    return fa(f"{s // 60}:{s % 60:02d}")

def _bar(pct: float) -> str:
    pct = max(0, min(100, int(round(pct))))
    return "▰" * round(pct / 10) + "▱" * (10 - round(pct / 10)) + f"  {fa(pct)}٪"

def _stat(uid, key):
    d = STORE["stats"].setdefault(str(uid), {"files": 0, "wb": 0, "videos": 0})
    d[key] = d.get(key, 0) + 1
    _store_save()

def _jalali(gy, gm, gd):
    """Gregorian -> Jalali (Solar Hijri). Pure, no dependency."""
    gdm = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    g_y2 = gy - 1600
    days = 365 * g_y2 + (g_y2 + 3) // 4 - (g_y2 + 99) // 100 + (g_y2 + 399) // 400
    days += sum(gdm[:gm - 1]) + gd - 1
    if gm > 2 and ((gy % 4 == 0 and gy % 100 != 0) or gy % 400 == 0):
        days += 1
    days -= 79
    j_np = days // 12053
    days %= 12053
    jy = 979 + 33 * j_np + 4 * (days // 1461)
    days %= 1461
    if days >= 366:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm, jd = 1 + days // 31, 1 + days % 31
    else:
        jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return jy, jm, jd

def _today_fa() -> str:
    t = date.today()
    jy, jm, jd = _jalali(t.year, t.month, t.day)
    return f"{jy}/{jm:02d}/{jd:02d}"

def _hms_fa(sec) -> str:
    sec = int(sec or 0)
    h, mnt = sec // 3600, (sec % 3600) // 60
    return fa(f"{h} ساعت و {mnt} دقیقه" if h else f"{mnt} دقیقه")

def _meta_put(rec_id, **kw):
    m = STORE.setdefault("meta", {}).get(rec_id, {})
    m.update(kw)
    STORE["meta"][rec_id] = m
    _store_save()

def _keep_and_diagnose(rec_id, data):
    """Keep the package for later reproduction and analyse it (worker thread)."""
    try:
        PKGS.save(rec_id, data)
        return diag_mod.summarize(zipfile.ZipFile(io.BytesIO(data)))
    except Exception:
        log.warning("package keep/diagnose failed [rec=%s]\n%s", rec_id, traceback.format_exc())
        return None

async def _fetch_package(client, rec, progress) -> bytes:
    """Download the recording package; its analysis goes into meta so a later
    problem report explains itself without asking the user."""
    data = await asyncio.to_thread(client.download_package_bytes, rec.rec_id, progress)
    check_package(zipfile.ZipFile(io.BytesIO(data)))
    summary = await asyncio.to_thread(_keep_and_diagnose, rec.key, data)
    if summary:
        _meta_put(rec.key, diag=summary)
    return data

async def _open_package(client, rec, progress) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(await _fetch_package(client, rec, progress)))

async def _open_package_cached(client, rec, progress) -> zipfile.ZipFile:
    """Reuse the package already on disk (from the analyze step or an earlier
    request) instead of downloading it again; packages are immutable per id."""
    kept = PKGS.kept(rec.key)
    if kept:
        try:
            zf = await asyncio.to_thread(zipfile.ZipFile, kept)
            if progress:
                progress(1, 1)
            return zf
        except Exception:
            log.warning("cached package unreadable, refetching [rec=%s]", rec.key)
    return await _open_package(client, rec, progress)

_CHAT_RE = re.compile(r"CDATA\[sendMessage\w*\]\](?:(?!</Message>).)*?<text><!\[CDATA\[(.*?)\]\]>", re.S)

def _inside(zf, av_sec) -> list:
    """What a class with nothing to download still holds, one line each; [] when truly empty."""
    lines = []
    try:
        shown = shown_names(zf.read("mainstream.xml").decode("utf-8", "replace"))
        chat = sum(bool(re.sub(r"<[^>]*>|&nbsp;", "", t).strip()) for n in zf.namelist()
                   if re.fullmatch(r"ftchat\d+\.xml", n)
                   for t in _CHAT_RE.findall(zf.read(n).decode("utf-8", "replace")))
    except Exception:
        shown, chat = [], 0
    lines += [f"📎 {n[:80]}" for n in shown[:5]]
    if av_sec and av_sec >= 1:
        lines.append(f"🎧 صدا: {fa(int(av_sec))} ثانیه" if av_sec < 60 else f"🎧 صدا: {_hms_fa(av_sec)}")
    if chat:
        lines.append(f"💬 گفت‌وگو: {fa(chat)} پیام")
    return lines

def _capabilities(zf: zipfile.ZipFile) -> dict:
    d = diag_mod.diagnose(zf)
    pres = pres_mod.presentations_in_package(zf)
    try:
        main_xml = zf.read("mainstream.xml").decode("utf-8", "replace")
        shared, clips = find_shared_files(main_xml), find_shared_videos(main_xml)
    except Exception:
        shared, clips = [], []
    has_visual = d["code"] in ("wb_ok", "screenshare", "pdf_only") or bool(pres)
    has_audio = bool(d.get("av_sec")) or bool(d.get("flv"))
    return {
        "ppt": [p.name for p in pres],
        "wb": d["code"] == "wb_ok",
        "files": bool(shared),
        "clip": bool(clips),
        "names": sorted({name for _, name in shared} | {p.name for p in pres if p.name}),
        "video": bool(has_audio and (has_visual or not d["has_indexstream"])),
        "audio": bool(audio_mod.main_audio_segments(zf)),
        "title": (pres[0].name if pres else None),
        "class_sec": d.get("class_sec"),
        "inside": lambda: _inside(zf, d.get("av_sec")),
    }

_ROUTES: dict[str, tuple] = {}

def _proxy_for(host: str):
    """The route picked for this host by _pick_route; Iran by default."""
    return _ROUTES.get(host, (config.IRAN_PROXY,))[0]

def _pick_route(rec) -> bool:
    """Try the class on both routes at once, through Iran and direct, and keep the
    one that answers better; on a tie the one nearer to the server wins. IAU is
    always through Iran, so it skips the test (worker thread).
    False when the server answers on neither."""
    host = rec.host
    name = (urlparse(host).hostname or "").lower()
    if name.endswith(".ec.iau.ir") or not config.IRAN_PROXY or _ROUTES.get(host, (0, 0))[1] > time.time():
        return True
    near = geo.in_iran(name)
    ways = [config.IRAN_PROXY, None] if near else [None, config.IRAN_PROXY]
    with ThreadPoolExecutor(2) as pool:
        marks = list(pool.map(lambda w: ConnectClient(host, rec.token, proxy=w).answers(rec.rec_id), ways))
    log.info("route %s: in_iran=%s near=%s far=%s", name, near, *marks)
    if not any(marks):
        return False
    best = 0 if marks[0] >= marks[1] else 1
    if len(_ROUTES) > 500:
        _ROUTES.clear()
    _ROUTES[host] = (ways[best], time.time() + 900, marks[1 - best] > 1)
    return True

def _switch_route(host: str) -> bool:
    """The picked route broke mid-download: take the other one if it answered too."""
    way, until, other = _ROUTES.get(host, (None, 0, False))
    if other:
        _ROUTES[host] = (None if way else config.IRAN_PROXY, until, False)
        log.info("route %s switched", host)
    return other

async def _open_link(rec, uid, prog):
    """Open the package of a link; returns (rec, client, zip). A meeting-room link
    is swapped for the room's newest recording. Raises LinkProblem with the reason."""
    if not await asyncio.to_thread(resolves_public, urlparse(rec.host).hostname or ""):
        raise LinkProblem(REFUSED["notconnect"])
    if not PKGS.kept(rec.key) and not await asyncio.to_thread(_pick_route, rec):
        raise LinkProblem(REFUSED["down"])

    async def room():
        rid = await asyncio.to_thread(resolve_room_recording, rec, _proxy_for(rec.host))
        return Recording(host=rec.host, rec_id=rid, token=rec.token) if rid and rid != rec.rec_id else None

    async def fetch(x):
        client = ConnectClient(x.host, x.token, proxy=_proxy_for(x.host))
        zf = await _open_package_cached(client, x, lambda g, t: (
            _track_dl(uid, t), prog.set(L_FETCH, (g / t * 90) if t else 45)))
        return x, client, zf

    tried_room = bool(re.search(r"[A-Z]", rec.rec_id))
    if tried_room:
        rec = await room() or rec
    try:
        try:
            return await fetch(rec)
        except (requests.exceptions.RequestException, OSError):
            if not _switch_route(rec.host):
                raise
            return await fetch(rec)
    except RuntimeError as e:
        if "too large" in str(e):
            raise
        other = None if tried_room else await room()
        if other:
            return await fetch(other)
        try:
            why = await asyncio.to_thread(
                ConnectClient(rec.host, rec.token, proxy=_proxy_for(rec.host)).why_refused, rec.rec_id)
        except Exception:
            raise e
        if why in REFUSED:
            raise LinkProblem(REFUSED[why]) from e
        raise e

def _ppt_access(client, zf) -> str:
    """Best answer over the class's presentations: "ok", "login" or "gone"."""
    found = {pres_mod.access(client, p.cid) for p in pres_mod.presentations_in_package(zf)}
    return next((s for s in ("ok", "login") if s in found), "gone")

def _video_allowed(uid) -> bool:
    return bool(config.ALLOW_VIDEO or uid in config.ADMINS)

def _caps_keyboard(rec_id: str, caps: dict, uid: int) -> InlineKeyboardMarkup:
    have = [("ppt", "📊 پاورپوینت", caps["ppt"]), ("wb", "📝 وایت‌برد", caps["wb"]),
            ("video", "🎬 ویدیو", caps["video"] and _video_allowed(uid)),
            ("clip", "🎬 ویدیوی استاد", caps["clip"]),
            ("files", "📄 جزوه و فایل‌ها", caps["files"])]
    btns = [InlineKeyboardButton(text=t, callback_data=f"act:{k}:{rec_id}",
                                 style="success" if k in ("ppt", "wb") else "primary")
            for k, t, ok in have if ok]
    if caps["audio"] and not (caps["video"] and _video_allowed(uid)):
        btns.append(InlineKeyboardButton(text="🎧 صدا", callback_data=f"act:audio:{rec_id}", style="primary"))
    return InlineKeyboardMarkup(inline_keyboard=[btns[i:i + 2] for i in range(0, len(btns), 2)])

def _caps_text(caps: dict, key: str) -> str:
    dur = f"🕓 {_hms_fa(caps['class_sec'])}\n" if caps.get("class_sec") else ""
    when = _when(key)
    return (f"🎓 {STORE['meta'].get(key, {}).get('name') or _clean_title(caps.get('title')) or 'کلاس'}\n"
            + (when + "\n" if when else "") + dur + "\nکدام را می‌خواهید؟")

def _clean_title(name) -> str:
    """A shown file's name as a class name; "" when nothing readable is left."""
    t = re.sub(r"\.pptx?$", "", (name or "").strip(), flags=re.I)
    t = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|.]+', " ", t)).strip()
    return t[:60] if len(re.sub(r"[\W_]", "", t)) >= 2 else ""

def _class_time(key):
    at = STORE["meta"].get(key, {}).get("at")
    return datetime.fromtimestamp(at, timezone(timedelta(hours=3, minutes=30))) if at else None

def _when(key) -> str:
    """The line saying when the class was held, when the server told us."""
    t = _class_time(key)
    if not t:
        return ""
    y, mo, d = _jalali(t.year, t.month, t.day)
    return fa(f"📅 {y}/{mo:02d}/{d:02d} · ساعت {t:%H:%M}")

def _file_name(key, kind, ext) -> str:
    """What a file we made is called on the user's phone: "Compiler - Whiteboard 1405-10-03.pdf"."""
    t = _class_time(key)
    day = "{}-{:02d}-{:02d}".format(*_jalali(t.year, t.month, t.day)) if t else ""
    name = _clean_title(STORE["meta"].get(key, {}).get("name"))
    label = f"{kind} {day}".strip() if (name or day) else f"{kind} {key}"
    return (f"{name} - {label}" if name else label) + ext

RECALL: dict[str, tuple] = {}

def _recall_put(rec):
    RECALL[rec.key] = (rec, time.time())
    if len(RECALL) > 600:
        for k in sorted(RECALL, key=lambda k: RECALL[k][1])[:100]:
            RECALL.pop(k, None)

def _retry_put(uid, chat_id, rec, mode, ftype):
    """Remember a failed job so the 🔄 button can re-run it — persisted, so it
    survives a bot restart (the user can still retry after one)."""
    STORE.setdefault("retry", {})[str(uid)] = {
        "chat": chat_id, "host": rec.host, "rec_id": rec.rec_id,
        "token": rec.token, "mode": mode, "ftype": ftype}
    _store_save()

def _retry_pop(uid):
    if STORE.get("retry", {}).pop(str(uid), None) is not None:
        _store_save()

def _learn_subject(key, pdfs=()) -> None:
    """Work out the course of a class once: from names, then from the given PDFs."""
    if db.class_subject(key):
        return
    title, files = db.class_files(key)
    names = [title, *files, *(os.path.basename(p) for p in pdfs)]
    got = subjects.subject_of(names, [subjects.pdf_text(p) for p in pdfs])
    if got:
        db.set_subject(key, *got)

def _learn_from_bundle(key, pkg_path) -> None:
    """The same for a job that goes to a node: its PDFs are in the bundle."""
    if db.class_subject(key):
        return
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(pkg_path) as z:
        _learn_subject(key, [z.extract(n, tmp) for n in z.namelist() if n.startswith("_pdfs/")])

def _tags(key) -> str:
    got = _db_try(db.class_subject, key)
    return subjects.tags(*got) if got else ""

def _caption(title, rec_id, *, with_dur=False) -> str:
    meta = STORE.get("meta", {}).get(rec_id, {})
    lines = [title]
    if meta.get("name"):
        lines.append(f"🎓 {meta['name']}")
    if _when(rec_id):
        lines.append(_when(rec_id))
    if with_dur and meta.get("dur"):
        lines.append(f"🕓 {_hms_fa(meta['dur'])}")
    if with_dur and _tags(rec_id):
        lines.append(_tags(rec_id))
    if with_dur and meta.get("chapters"):
        lines += _chapter_lines(meta["chapters"], 1000 - len("\n".join(lines)))
    return "\n".join(lines)

def _chapter_lines(chapters, room) -> list[str]:
    """Caption lines like "12:30 name"; Telegram makes the time a link into the video."""
    out = ["", "بخش‌های کلاس (روی زمان بزنید):"]
    used = sum(len(x) + 1 for x in out)
    for t, name in chapters:
        line = f"{wb_mod.clock(t)} {name}"
        if used + len(line) + 1 > room:
            break
        out.append(line)
        used += len(line) + 1
    return out if len(out) > 2 else []

def _video_chapters(path) -> list:
    """Chapters the renderer (here or on a node) left in the video's comment tag."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=comment",
                            "-of", "json", path], capture_output=True, text=True, encoding="utf-8", timeout=60)
        tag = json.loads(r.stdout)["format"]["tags"]["comment"]
        return [(int(t), " ".join(str(n).split())[:60]) for t, n in json.loads(tag)["chapters"]][:12]
    except Exception:
        return []

def _video_thumb(mp4_path, out_jpg):
    """First frame of the video as a Telegram thumbnail (<=320px). None on failure."""
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", mp4_path,
                        "-vf", "scale=320:-1", "-frames:v", "1", out_jpg],
                       check=True, timeout=60)
        return out_jpg if os.path.exists(out_jpg) else None
    except Exception:
        return None

def _video_shape(path) -> dict:
    """width, height and duration as sendVideo wants them; {} when unreadable."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height:format=duration", "-of", "json", path],
                           capture_output=True, text=True, timeout=60)
        info = json.loads(r.stdout)
        s = info["streams"][0]
        return {"width": int(s["width"]), "height": int(s["height"]),
                "duration": int(float(info["format"]["duration"]))}
    except Exception:
        return {}

def _cover(path, out_jpg):
    """First page of a PDF or frame of a video, or the picture itself, as a Telegram
    thumbnail; else None."""
    try:
        from PIL import Image
        ext = os.path.splitext(path)[1].lower()
        if ext in VIDEO_EXTS:
            return _video_thumb(path, out_jpg)
        if ext == ".pdf":
            import pymupdf
            with pymupdf.open(path) as doc:
                page = doc[0]
                zoom = 320 / max(page.rect.width, page.rect.height)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        elif ext in (".jpg", ".jpeg", ".png", ".webp"):
            im = Image.open(path).convert("RGB")
        else:
            return None
        im.thumbnail((320, 320))
        im.save(out_jpg, "JPEG", quality=85)
        return out_jpg
    except Exception:
        return None

VIDEO_ETA_SEC = 900

class _Prog:
    def __init__(self):
        self.label, self.pct = "در حال آماده‌سازی…", 0.0
        self.min_total = None
        self.queued = False

    def set(self, label, pct):
        self.label, self.pct, self.queued = label, pct, False

async def _poll(status: Message, prog: _Prog, stop: asyncio.Event):
    start, i, last = time.time(), 0, ""
    shown, last_el = None, 0.0
    while not stop.is_set():
        i += 1
        el = time.time() - start
        dt, last_el = el - last_el, el
        if prog.queued:
            txt = (f"🕓 در نوبت\n\n{prog.label}\n"
                   f"{_fmt(el)} گذشته")
            if txt != last:
                try:
                    await status.edit_text(txt, reply_markup=CANCEL_KB)
                    last = txt
                except Exception:
                    pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
            continue
        pct = prog.pct
        if pct >= 97:
            tail = "در حال اتمام…"
        elif el >= 10 and pct >= 15:
            rem = el * (100 - pct) / pct
            if prog.min_total:
                rem = max(rem, prog.min_total - el)
            shown = rem if shown is None else max(0.0, min(shown - dt, rem))
            tail = f"حدود {_fmt(shown)} مانده" if shown >= 1 else "در حال اتمام…"
        else:
            tail = "در حال آماده‌سازی…"
        txt = (f"{prog.label}\n\n{_bar(pct)}\n"
               f"{_fmt(el)} گذشته · {tail}")
        if txt != last:
            try:
                await status.edit_text(txt, reply_markup=CANCEL_KB)
                last = txt
            except Exception:
                pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            pass

def _video_limit(uid):
    """Per-user daily video cap; a `vlimit` override in the store wins over the global default."""
    return STORE.get("vlimit", {}).get(str(uid), config.MAX_VIDEO_PER_DAY)

def _video_used_today(uid):
    d = STORE["video_day"].get(str(uid))
    return d[1] if d and d[0] == date.today().isoformat() else 0

def _video_inc(uid):
    today = date.today().isoformat()
    d = STORE["video_day"].get(str(uid))
    STORE["video_day"][str(uid)] = [today, 1] if not d or d[0] != today else [today, d[1] + 1]
    _store_save()

def _full_link(rec) -> str:
    """The full recording link as the user sent it — with the session token if there
    was one — so the channel caption lets an admin re-open the exact class."""
    base = f"{rec.host}/{rec.rec_id}/"
    return f"{base}?session={rec.token}" if rec.token else base

_T0: dict[int, float] = {}

def _took(uid, where="") -> str:
    """Build time for the storage channel; people never see it."""
    return f"⏱ ساخت: {_fmt(time.time() - _T0.get(uid, time.time()))}" + (f" · {where}" if where else "")

async def _archive(path, thumb=None, uid=None, link=None, name=None, took=None):
    """Upload a local file to the storage channel once; return (file_id, is_video).
    The thumbnail (first page/frame) is baked in here, so it rides along with the
    file_id on every later re-send — no need to re-attach it.

    When uid/link are given, the channel copy is captioned with who requested it
    (username + numeric id) and the recording link — for the admin's reference.
    Sent as plain text (no parse_mode), so user-controlled values can't inject."""
    name = name or os.path.basename(path)
    caption = html.escape(name)
    if uid is not None:
        try:
            ch = await bot.get_chat(uid)
            who = f"@{ch.username}" if ch.username else (ch.full_name or "—")
        except Exception:
            who = "—"
        caption = (f"{html.escape(name)}\n👤 {html.escape(who)}\n"
                   f"🆔 <code>{uid}</code> "
                   f"<a href=\"https://t.me/@id{uid}\">iOS</a>·"
                   f"<a href=\"tg://openmessage?user_id={uid}\">Android</a>")
        if link:
            caption += f"\n🔗 {html.escape(link)}"
        if took:
            caption += f"\n{html.escape(took)}"
    th = FSInputFile(thumb) if thumb and os.path.exists(thumb) else None
    if os.path.splitext(path)[1].lower() in VIDEO_EXTS:
        msg = await bot.send_video(config.STORAGE_CHANNEL, FSInputFile(path, filename=name), caption=caption,
                                   parse_mode="HTML", supports_streaming=True, thumbnail=th,
                                   **await asyncio.to_thread(_video_shape, path),
                                   request_timeout=1800)
        return msg.video.file_id, True
    msg = await bot.send_document(config.STORAGE_CHANNEL, FSInputFile(path, filename=name), caption=caption,
                                  parse_mode="HTML", thumbnail=th, request_timeout=1800)
    return msg.document.file_id, False

_LOOK = "2"

async def _fetch_back(fid, path):
    """Download a stored file. A self-hosted Bot API server in local mode leaves it on
    this disk, whatever its size; otherwise it comes from the cloud API, up to 20 MB."""
    try:
        got = (await bot.get_file(fid, request_timeout=900)).file_path or ""
    except Exception:
        got = ""
    if os.path.isabs(got) and os.path.exists(got):
        await asyncio.to_thread(shutil.move, got, path)
        return
    async with Bot(config.BOT_TOKEN).context() as cloud:
        await asyncio.wait_for(cloud.download(fid, destination=path), 60)

async def _refresh_look(rec, uid, fid, name) -> str:
    """Give a file from the old archive its cover and name: fetch it back from
    Telegram and store it again. Any trouble keeps the old one."""
    tmp = os.path.join(config.WORK_DIR, f"look_{uuid.uuid4().hex}")
    try:
        os.makedirs(tmp, exist_ok=True)
        path = os.path.join(tmp, "f" + os.path.splitext(name)[1].lower())
        await _fetch_back(fid, path)
        thumb = await asyncio.to_thread(_cover, path, os.path.join(tmp, "t.jpg"))
        return (await _archive(path, thumb, uid, _full_link(rec), name))[0]
    except Exception as e:
        log.info("old look kept [rec=%s]: %s", rec.key, type(e).__name__)
        return fid
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def _look_done(kind, key):
    STORE.setdefault("look", {})[f"{kind}:{key}"] = _LOOK

def _look_old(kind, key) -> bool:
    return STORE.get("look", {}).get(f"{kind}:{key}") != _LOOK

async def _send_fid(m, fid, is_video, caption, markup=None) -> bool:
    """Reply with a previously-stored Telegram file by its file_id (instant, no disk)."""
    try:
        if is_video:
            await m.reply_video(fid, caption=caption, supports_streaming=True, reply_markup=markup)
        else:
            await m.reply_document(fid, caption=caption, reply_markup=markup)
        return True
    except Exception:
        logging.error("send_fid failed [%s]:\n%s", fid, traceback.format_exc())
        return False

async def _finish(status, failed=0):
    """The files are the answer, so the progress message goes away; it stays only
    to say what could not be sent."""
    try:
        if failed:
            await status.edit_text(f"⚠️ {failed} فایل ارسال نشد؛ همان دکمه را دوباره بزنید.")
        else:
            await status.delete()
    except Exception:
        pass

async def _show(cb: CallbackQuery, text: str, markup=MENU):
    """Edit the menu message in place (keeping its buttons) instead of sending a new one."""
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except Exception as e:
        if "not modified" in str(e).lower():
            return
        try:
            await cb.message.answer(text, reply_markup=markup)
        except Exception:
            pass

panel.setup(dp, bot, db, STORE, _store_save, _video_used_today, _video_inc)
broadcast.setup(dp, bot)

@dp.message(CommandStart())
async def start(m: Message):
    USER_MODE.pop(m.from_user.id, None)
    await m.answer(WELCOME, reply_markup=MENU)

@dp.callback_query(F.data == "menu:profile")
async def profile(cb: CallbackQuery):
    uid = cb.from_user.id
    s = STORE["stats"].get(str(uid), {"files": 0, "wb": 0, "videos": 0})
    if uid in config.ADMINS:
        quota = "نامحدود"
    else:
        limit = _video_limit(uid)
        quota = fa(f"{max(0, limit - _video_used_today(uid))} از {limit}") + " مانده"
    name = " ".join((cb.from_user.full_name or "").split())[:40] or "پروفایل شما"
    await _show(cb,
                f"👤 {name}\n\n"
                f"🎬 ویدیوی امروز: {quota}\n"
                f"🔑 شناسه: {uid}\n\n"
                f"📥 تا الان گرفته‌اید:\n"
                f"📄 {fa(s['files'])} جزوه و فایل\n"
                f"📝 {fa(s['wb'])} وایت‌برد\n"
                f"🎬 {fa(s['videos'])} ویدیو",
                InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="📎 کپی شناسه", style="success",
                                          copy_text=CopyTextButton(text=str(uid)))],
                    *BACK_KB.inline_keyboard]))
    await cb.answer()

@dp.callback_query(F.data == "menu:lang")
async def switch_language(cb: CallbackQuery):
    """Persian <-> English; Persian is the default, so only English is stored."""
    langs = STORE.setdefault("lang", {})
    if langs.pop(str(cb.from_user.id), None) is None:
        langs[str(cb.from_user.id)] = "en"
    _store_save()
    await _show(cb, WELCOME, MENU)
    await cb.answer()

@dp.callback_query(F.data == "menu:support")
async def support(cb: CallbackQuery):
    await _show(cb, config.SUPPORT_TEXT or "💬 پشتیبانی\n\nاگر به مشکلی خوردید، دکمه زیر را بزنید.", SUPPORT_KB)
    await cb.answer()

@dp.callback_query(F.data == "job_cancel")
async def job_cancel(cb: CallbackQuery):
    uid = cb.from_user.id
    stop = ACTIVE_STOP.get(uid)
    if stop:
        stop.set()
    task = ACTIVE_TASKS.get(uid)
    if task and not task.done():
        task.cancel()
        try:
            await cb.message.edit_text("❌ لغو شد. هر وقت خواستید لینک بعدی را بفرستید.")
        except Exception:
            pass
        await cb.answer("لغو شد")
    else:
        await cb.answer("عملیاتی برای لغو وجود ندارد.")

@dp.callback_query(F.data == "job_retry")
async def job_retry(cb: CallbackQuery):
    uid = cb.from_user.id
    job = STORE.get("retry", {}).get(str(uid))
    if not job:
        await cb.answer("درخواستی برای تلاش مجدد نیست؛ لطفاً لینک را دوباره بفرستید.", show_alert=True)
        return
    if uid in ACTIVE_USERS:
        await cb.answer("یک کار شما در حال انجام است؛ کمی صبر کنید.")
        return
    rec = Recording(host=job["host"], rec_id=job["rec_id"], token=job.get("token", ""))
    USER_FILETYPE[uid] = job.get("ftype", "all")
    LAST_USED[uid] = time.time()
    await cb.answer("در حال تلاش مجدد…")
    ACTIVE_USERS.add(uid)
    link = _link_msg(cb.message)
    run = (_run_analyze(link, rec, uid) if job["mode"] == "analyze"
           else _run_job(link, rec, job["mode"], uid))
    ACTIVE_TASKS[uid] = asyncio.create_task(run)

@dp.callback_query(F.data == "menu:main")
async def back_main(cb: CallbackQuery):
    await _show(cb, WELCOME, MENU)
    await cb.answer()

@dp.callback_query(F.data.startswith("mode:"))
async def choose_mode(cb: CallbackQuery):
    uid, mode = cb.from_user.id, cb.data.split(":", 1)[1]
    if mode == "files":
        USER_MODE[uid] = "files"
        await _show(cb, "📄 دانلود اسلایدهای PDF انتخاب شد. لطفاً لینک ضبط را ارسال کنید.", BACK_KB)
        await cb.answer()
        return
    if mode == "video" and not (config.ALLOW_VIDEO or uid in config.ADMINS):
        await _show(cb, "🎬 ساخت ویدیو در حال حاضر غیرفعال است؛ لطفاً از «📂 دانلود فایل‌ها» استفاده کنید.", BACK_KB)
        await cb.answer()
        return
    USER_MODE[uid] = mode
    if mode == "wb":
        msg = ("📝 حالت دانلود وایت‌برد انتخاب شد. لطفاً لینک ضبط وایت‌بردی را ارسال کنید؛ "
               "نوشته‌های استاد به PDF تبدیل می‌شود.")
    else:
        left = _video_limit(uid) - _video_used_today(uid)
        msg = (f"🎬 حالت ساخت ویدیوی آرشیو انتخاب شد. لطفاً لینک ضبط را ارسال کنید.\n"
               f"⚠️ ساخت ویدیو چند دقیقه زمان می‌برد. سهمیه امروز شما: {left} از {_video_limit(uid)}.")
    await _show(cb, msg, BACK_KB)
    await cb.answer()

@dp.callback_query(F.data.startswith("aud:"))
async def send_audio_format(cb: CallbackQuery):
    uid = cb.from_user.id
    _, fmt, rec_id = cb.data.split(":", 2)
    src = os.path.join(config.CACHE_DIR, f"{rec_id}.m4a")
    if not os.path.exists(src):
        await cb.answer("فایل صوتی منقضی شد؛ لطفاً دوباره لینک را بفرستید.", show_alert=True)
        return
    await cb.answer("در حال آماده‌سازی…")
    try:
        await cb.message.edit_text(f"📤 در حال ارسال صدا ({fmt.upper()})…")
    except Exception:
        pass
    out = src
    if fmt == "mp3":
        out = os.path.join(config.CACHE_DIR, f"{rec_id}.mp3")
        if not os.path.exists(out):
            await asyncio.to_thread(subprocess.run,
                ["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-c:a", "libmp3lame", "-q:a", "3", out],
                check=True)
    _BYTES.setdefault(uid, {})["ul"] = os.path.getsize(out)
    ok = False
    try:
        await cb.message.answer_document(FSInputFile(out, filename=_file_name(rec_id, "Class audio", f".{fmt}")),
                                         caption=_caption("🎧 صدای کلاس", rec_id),
                                         reply_markup=_report_kb(rec_id))
        ok = True
    except Exception:
        logging.error("audio send failed:\n%s", traceback.format_exc())
    try:
        await cb.message.edit_text(f"✅ فایل صوتی ({fmt.upper()}) ارسال شد." if ok
                                   else "❌ ارسال فایل صوتی ناموفق بود؛ دوباره تلاش کنید.")
    except Exception:
        pass
    if ok:
        _stat(uid, "videos")

@dp.callback_query(F.data.startswith("report:"))
async def report_start(cb: CallbackQuery):
    await cb.message.answer("❗ گزارش مشکل\n\nمشکل کدام است؟",
                            reply_markup=_symptom_kb(cb.data.split(":", 1)[1]))
    await cb.answer()

@dp.callback_query(F.data.startswith("rsym:"))
async def report_symptom(cb: CallbackQuery):
    uid = cb.from_user.id
    _, code, rec_id = cb.data.split(":", 2)
    label = dict(_symptoms_for(rec_id)).get(code, code)
    REPORTS.start(uid, rec_id, symptom=label)
    try:
        await cb.message.edit_text(
            f"❗ {label}\n\n" + (
                NEED_TEXT if label == OTHER else
            "اگر توضیحی دارید در یک پیام بنویسید، وگرنه /skip را بزنید."))
    except Exception:
        pass
    if rec_id != "support" and _store_get("video", rec_id):
        await cb.message.answer(
            "می‌خواهید ویدیو همین حالا از نو ساخته شود؟",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                text="🔄 ساخت دوباره", callback_data=f"vrebuild:{rec_id}", style="success")]]))
    await cb.answer()

@dp.callback_query(F.data.startswith("vrebuild:"))
async def video_rebuild(cb: CallbackQuery):
    """Drop the archived video and build it again: a bad build used to be served
    from the archive for ever, with no way for anyone to get a fresh one."""
    uid = cb.from_user.id
    rec_id = cb.data.split(":", 1)[1]
    if uid in ACTIVE_USERS:
        await cb.answer("یک کار شما در حال انجام است؛ کمی صبر کنید.")
        return
    if STORE.get("video", {}).pop(rec_id, None) is not None:
        _store_save()
    job = LAST_JOB.get(uid)
    if not job or job.get("key") != rec_id:
        await cb.answer()
        try:
            await cb.message.edit_text("🗑 نسخه قبلی کنار گذاشته شد\n\n"
                                       "لینک کلاس را دوباره بفرستید تا از نو ساخته شود.")
        except Exception:
            pass
        return
    rec = Recording(host=job["host"], rec_id=job["rec_id"], token=job.get("token", ""))
    LAST_USED[uid] = time.time()
    await cb.answer("در حال ساخت دوباره…")
    ACTIVE_USERS.add(uid)
    ACTIVE_TASKS[uid] = asyncio.create_task(_run_job(cb.message, rec, "video", uid))

@dp.message(lambda m: m.from_user and REPORTS.active(m.from_user.id)
            and accepts_as_report_text(m.text, LINK_RE))
async def handle_report_text(m: Message):
    uid = m.from_user.id
    pending = REPORTS.take(uid)
    if pending is None:
        return await fallback(m)
    if pending.symptom == OTHER and (m.text or "").strip() in ("", "/skip"):
        REPORTS.start(uid, pending.rec_id, symptom=pending.symptom)
        return await m.reply(NEED_TEXT)
    u = m.from_user
    who = f"@{u.username}" if u.username else (u.full_name or "—")
    rec_id = pending.rec_id
    text = format_report(who, uid, rec_id, m.text or "", RECENT_JOBS.get(uid, rec_id),
                         STORE.get("meta", {}).get(rec_id, {}), PKGS.kept(rec_id),
                         pending.symptom)
    log.info("report: uid=%s rec=%s", uid, rec_id)
    try:
        if config.STORAGE_CHANNEL:
            await bot.send_message(config.STORAGE_CHANNEL, text)
    except Exception:
        logging.error("report forward failed:\n%s", traceback.format_exc())
    await m.reply("✅ گزارش شما رسید؛ بررسی می‌کنیم.")

WAITING: dict[int, deque] = {}
MAX_WAITING = 5

@dp.message(F.text.regexp(LINK_RE.pattern))
async def handle_link(m: Message):
    uid = m.from_user.id
    REPORTS.cancel(uid)
    link = LINK_RE.search(m.text).group(0)
    log_id = _db_try(db.log_link, uid, link)
    if BBB_RE.search(link):
        _db_try(db.link_result, log_id, "bigbluebutton")
        await m.reply("❌ این لینک برای BigBlueButton است\n\nربات فقط کلاس‌های Adobe Connect را می‌خواند.")
        return
    rec = parse_recording_url(link)
    if not is_valid_recording(rec):
        _db_try(db.link_result, log_id, "incomplete")
        await m.reply("❌ لینک کامل نیست\n\nضبط کلاس را باز کنید و آدرس بالای مرورگر را کامل کپی کنید.")
        return
    if uid in ACTIVE_USERS:
        q = WAITING.setdefault(uid, deque())
        if len(q) >= MAX_WAITING:
            _db_try(db.link_result, log_id, "queue full")
            await m.reply(f"⚠️ {fa(MAX_WAITING)} لینک در نوبت دارید؛ آماده که شدند بقیه را بفرستید.")
            return
        q.append((m, rec, log_id))
        await m.reply("🕓 لینک رسید؛ بعد از کار فعلی سراغش می‌روم.")
        return
    _start_link(m, rec, log_id, uid)

def _db_try(fn, *args, **kw):
    """The log is for us: trouble with it must not stop the user."""
    try:
        return fn(*args, **kw)
    except Exception as e:
        log.warning("link log failed: %s", type(e).__name__)

def _start_link(m, rec, log_id, uid):
    ACTIVE_USERS.add(uid)
    ACTIVE_TASKS[uid] = asyncio.create_task(_run_analyze(m, rec, uid, log_id))

def _next_link(uid):
    """A job of this user ended: read the next link they sent meanwhile."""
    q = WAITING.get(uid)
    if q:
        _start_link(*q.popleft(), uid)
    if not q:
        WAITING.pop(uid, None)

async def _run_analyze(m, rec, uid, log_id=None):
    """Read the class once, then show only the outputs it actually has."""
    try:
        status = await m.reply("🔎 در حال خواندن کلاس…")
    except BaseException:
        ACTIVE_USERS.discard(uid)
        ACTIVE_TASKS.pop(uid, None)
        WAITING.pop(uid, None)
        return
    ACTIVE_STATUS[uid] = status
    prog, stop = _Prog(), asyncio.Event()
    if SLIDES_SEM.locked():
        prog.queued = True
        prog.label = "یک کلاس دیگر در حال دریافت است؛ بعدش نوبت شماست."
    ACTIVE_STOP[uid] = stop
    poller = asyncio.create_task(_poll(status, prog, stop))
    try:
        await asyncio.sleep(max(0, config.USER_COOLDOWN - (time.time() - LAST_USED.get(uid, 0))))
        LAST_USED[uid] = time.time()
        async with SLIDES_SEM:
            prog.set(L_FETCH, 0)
            rec, client, zf = await _open_link(rec, uid, prog)
            prog.set("🔎 در حال بررسی محتوای کلاس…", 94)
            caps = await asyncio.to_thread(_capabilities, zf)
            meta = STORE["meta"].get(rec.key, {})
            if not (meta.get("name") or meta.get("at")):
                try:
                    info = await asyncio.to_thread(client.class_info, rec.rec_id)
                except Exception:
                    info = {}
                if caps["title"] and not info.get("name"):
                    info["name"] = _clean_title(caps["title"])
                info = {k: v for k, v in info.items() if v}
                if info:
                    _meta_put(rec.key, **info)
            if caps["ppt"]:
                try:
                    if await asyncio.to_thread(_ppt_access, client, zf) == "gone":
                        caps["ppt"] = []
                except Exception as e:
                    log.warning("ppt probe failed [rec=%s]: %s", rec.key, e)
        stop.set(); await poller
        _recall_put(rec)
        about = STORE["meta"].get(rec.key, {})
        _db_try(db.put_class, rec.key, rec.host, rec.rec_id, about.get("name", ""),
                about.get("course", ""), caps.get("names"), about.get("at"))
        _db_try(_learn_subject, rec.key)
        _db_try(db.link_result, log_id, "ok " + rec.key)
        kb = _caps_keyboard(rec.key, caps, uid)
        if not kb.inline_keyboard:
            inside = await asyncio.to_thread(caps["inside"])
            await status.edit_text("ℹ️ این کلاس چیزی برای دانلود ندارد."
                                   + ("\n\nدر این کلاس فقط این‌ها هست:\n" + "\n".join(inside) if inside else ""))
            return
        await status.edit_text(_caps_text(caps, rec.key), reply_markup=kb)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        stop.set()
        if isinstance(e, LinkProblem):
            log.info("link refused [host=%s rec=%s uid=%s]: %s", rec.host, rec.rec_id, uid, e)
        else:
            log.error("analyze failed [rec=%s uid=%s]\n%s", rec.key, uid, traceback.format_exc())
        _db_try(db.link_result, log_id, f"{type(e).__name__}: {e}" if isinstance(e, LinkProblem) else type(e).__name__)
        markup = None
        if _is_transient(e):
            _retry_put(uid, m.chat.id, rec, "analyze", "all")
            markup = RETRY_KB
        try:
            await status.edit_text(_friendly_error(e), reply_markup=markup)
        except Exception:
            pass
    finally:
        stop.set()
        if not poller.done():
            await poller
        ACTIVE_USERS.discard(uid)
        ACTIVE_TASKS.pop(uid, None)
        ACTIVE_STOP.pop(uid, None)
        ACTIVE_STATUS.pop(uid, None)
        _next_link(uid)

def _link_msg(m):
    """The user's link message that `m` replied to, so results reply to it too."""
    return m.reply_to_message or m

@dp.callback_query(F.data.startswith("act:"))
async def act_pick(cb: CallbackQuery):
    uid = cb.from_user.id
    _, mode, rec_id = cb.data.split(":", 2)
    if uid in ACTIVE_USERS:
        await cb.answer("یک کار شما در حال انجام است؛ کمی صبر کنید.")
        return
    rc = RECALL.get(rec_id)
    if not rc:
        await cb.answer("این کلاس منقضی شد؛ لطفاً دوباره لینک را بفرستید.", show_alert=True)
        return
    rec = rc[0]
    await cb.answer("در حال آماده‌سازی…")
    LAST_USED[uid] = time.time()
    ACTIVE_USERS.add(uid)
    ACTIVE_TASKS[uid] = asyncio.create_task(_run_job(_link_msg(cb.message), rec, mode, uid))

_BYTES: dict[int, dict] = {}

def _track_dl(uid, t):
    if t and uid in _BYTES:
        _BYTES[uid]["dl"] = int(t)

async def _run_job(m, rec, mode, uid):
    ok = False
    _BYTES[uid] = {"dl": 0, "ul": 0}
    _T0[uid] = began = time.time()
    log.info("job start: uid=%s mode=%s rec=%s", uid, mode, rec.key)
    try:
        if rec.host not in _ROUTES:
            await asyncio.to_thread(_pick_route, rec)
        if re.search(r"[A-Z]", rec.rec_id):
            rid = await asyncio.to_thread(resolve_room_recording, rec, _proxy_for(rec.host))
            if rid and rid != rec.rec_id:
                log.info("room link resolved: %s -> %s", rec.key, rid)
                rec = Recording(host=rec.host, rec_id=rid, token=rec.token)
        RECENT_JOBS.note(uid, rec.key, mode=mode, host=rec.host, src="—", builder="—", out="—")
        LAST_JOB[uid] = {"host": rec.host, "rec_id": rec.rec_id, "key": rec.key,
                         "token": rec.token, "mode": mode}
        if mode == "video":
            await do_video(m, rec, uid)
        elif mode == "wb":
            await do_whiteboard(m, rec, uid)
        elif mode == "ppt":
            await do_ppt(m, rec, uid)
        elif mode == "audio":
            await do_audio(m, rec, uid)
        elif mode == "clip":
            await do_clip(m, rec, uid)
        else:
            await do_files(m, rec, USER_FILETYPE.get(uid, "all"), uid)
        ok = True
    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.error("job failed [rec=%s mode=%s uid=%s]\n%s",
                  rec.key, mode, uid, traceback.format_exc())
        markup = None
        if _is_transient(e):
            _retry_put(uid, m.chat.id, rec, mode, USER_FILETYPE.get(uid, "all"))
            markup = RETRY_KB
        text = _friendly_error(e)
        status = ACTIVE_STATUS.get(uid)
        try:
            if status:
                await status.edit_text(text, reply_markup=markup)
            else:
                await m.answer(text, reply_markup=markup)
        except Exception:
            try:
                await m.answer(text, reply_markup=markup)
            except Exception:
                pass
    finally:
        log.info("job done: uid=%s mode=%s rec=%s ok=%s", uid, mode, rec.key, ok)
        try:
            b = _BYTES.pop(uid, {})
            db.add_link(uid, rec.rec_id, rec.host, rec.token, mode, ok,
                        b.get("dl", 0), b.get("ul", 0), time.time() - began)
        except Exception:
            pass
        ACTIVE_USERS.discard(uid)
        ACTIVE_TASKS.pop(uid, None)
        ACTIVE_STOP.pop(uid, None)
        ACTIVE_STATUS.pop(uid, None)
        if ok:
            USER_MODE.pop(uid, None)
            _retry_pop(uid)
        _next_link(uid)

def _shared_files(zf) -> list:
    try:
        return find_shared_files(zf.read("mainstream.xml").decode("utf-8", "replace"))
    except Exception:
        return []

async def do_files(m, rec, ftype, uid):
    status = await m.reply("🔎 در حال بررسی…")
    ACTIVE_STATUS[uid] = status
    manifest = known = _store_get("files", rec.key)
    if manifest and time.time() - STORE.get("partial", {}).get(rec.key, time.time()) > 3600:
        manifest = None
    RECENT_JOBS.note(uid, rec.key, src="archive" if manifest is not None else "fresh",
                     builder="local")

    if manifest is None:
        prog, stop = _Prog(), asyncio.Event()
        if SLIDES_SEM.locked():
            prog.queued = True
            prog.label = "یک کلاس دیگر در حال دریافت است؛ بعدش نوبت شماست."
        ACTIVE_STOP[uid] = stop
        poller = asyncio.create_task(_poll(status, prog, stop))
        tmp = os.path.join(config.WORK_DIR, f"{rec.key}_{uid}_files")
        try:
            async with SLIDES_SEM:
                shutil.rmtree(tmp, ignore_errors=True)
                client = ConnectClient(rec.host, rec.token, proxy=_proxy_for(rec.host))
                _T0[uid] = time.time()
                prog.set(L_FETCH, 0)
                zf = await _open_package_cached(client, rec,
                                         lambda g, t: (_track_dl(uid, t), prog.set(L_FETCH, (g / t * 70) if t else 35)))
                prog.set(L_PREP, 75)
                saved = await asyncio.to_thread(download_slides, client, rec.rec_id, tmp, zf,
                                                lambda i, t: prog.set(L_PREP, 75 + i / t * 20))
                shared = len(await asyncio.to_thread(_shared_files, zf))
            stop.set(); await poller
            if not saved and not known:
                await status.edit_text(
                    "⚠️ فایل‌های این کلاس دانلود نشد\n\n"
                    "کلاس را دوباره باز کنید و لینک تازه‌اش را بفرستید. اگر باز هم نشد، فایل‌ها از سرور دانشگاه پاک شده‌اند."
                    if shared else
                    "ℹ️ این کلاس جزوه یا فایلی ندارد\n\n"
                    "اگر استاد روی تخته نوشته، «وایت‌برد» را بزنید.")
                return
            _BYTES.setdefault(uid, {})["ul"] = sum(os.path.getsize(p) for p in saved)
            manifest = []
            if len(saved) <= len(known or []):
                saved, manifest = [], list(known)
            allf = sorted(saved)
            took = _took(uid)
            for i, p in enumerate(allf, 1):
                await status.edit_text(f"📤 در حال آماده‌سازی فایل {fa(i)} از {fa(len(allf))}…")
                th = await asyncio.to_thread(_cover, p, os.path.join(tmp, "_cover.jpg"))
                fid, isv = await _archive(p, th, uid, _full_link(rec), took=took)
                manifest.append({"name": os.path.basename(p), "cat": category_of(p), "fid": fid, "v": isv})
            if len(manifest) < shared:
                STORE.setdefault("partial", {})[rec.key] = time.time()
            else:
                STORE.get("partial", {}).pop(rec.key, None)
            if saved:
                _look_done("files", rec.key)
            _store_put("files", rec.key, manifest)
        finally:
            stop.set()
            if not poller.done():
                await poller
            shutil.rmtree(tmp, ignore_errors=True)

    pick = manifest if ftype == "all" else [it for it in manifest if it["cat"] == ftype]
    seen, items = set(), []
    for it in pick:
        if it["name"] not in seen:
            seen.add(it["name"])
            items.append(it)
    if not items:
        label = "همه فایل‌ها" if ftype == "all" else FT_LABEL.get(ftype, "فایل")
        await status.edit_text(f"ℹ️ فایلی از نوع «{label}» در این جلسه پیدا نشد.\n"
                               "خروجی‌های دیگر را از همان دکمه‌ها بگیرید.")
        return
    await status.edit_text(f"📤 در حال ارسال {fa(len(items))} فایل…")
    if _look_old("files", rec.key):
        for it in items:
            if not it.get("v"):
                it["fid"] = await _refresh_look(rec, uid, it["fid"], it["name"])
        _look_done("files", rec.key)
        _store_save()
    n = len(items)
    sent = sum([await _send_fid(m, it["fid"], it.get("v", False),
                                _caption(fa(f"📄 جزوه {i} از {n}") if n > 1 else "📄 جزوه کلاس", rec.key),
                                markup=_report_kb(rec.key))
                for i, it in enumerate(items, 1)])
    RECENT_JOBS.note(uid, rec.key, out=f"files:{sent}/{len(items)}")
    for _ in range(sent):
        _stat(uid, "files")
    await _finish(status, len(items) - sent)

def _pptx_filename(names, key) -> str:
    """The presentation's own name, else one made from the class."""
    stem = _clean_title(names[0]) if names else ""
    return f"{stem}.pptx" if stem else _file_name(key, "PowerPoint", ".pptx")

async def do_ppt(m, rec, uid):
    status = await m.reply("🔎 در حال بررسی…")
    ACTIVE_STATUS[uid] = status

    fid = _store_get("ppt", rec.key)
    RECENT_JOBS.note(uid, rec.key, src="archive" if fid else "fresh", builder="local", out="pptx")
    if fid:
        await status.edit_text("📤 در حال ارسال…")
        if await _send_fid(m, fid, False, _caption("📊 پاورپوینت کلاس", rec.key),
                           markup=_report_kb(rec.key)):
            _stat(uid, "files")
            await _finish(status)
            return
        STORE.get("ppt", {}).pop(rec.key, None)
        _store_save()

    prog, stop = _Prog(), asyncio.Event()
    if SLIDES_SEM.locked():
        prog.queued = True
        prog.label = "یک کلاس دیگر در حال دریافت است؛ بعدش نوبت شماست."
    ACTIVE_STOP[uid] = stop
    poller = asyncio.create_task(_poll(status, prog, stop))
    work = os.path.join(config.WORK_DIR, f"{rec.key}_{uid}_ppt")
    L_SLIDES = "📊 در حال بازسازی اسلایدها…"
    try:
        async with SLIDES_SEM:
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work, exist_ok=True)
            client = ConnectClient(rec.host, rec.token, proxy=_proxy_for(rec.host))
            _T0[uid] = time.time()
            prog.set(L_FETCH, 0)
            zf = await _open_package_cached(client, rec,
                                            lambda g, t: (_track_dl(uid, t), prog.set(L_FETCH, (g / t * 25) if t else 12)))
            prog.set(L_SLIDES, 30)

            def build():
                slides, names = pres_mod.render_all(
                    client, zf, 2.0,
                    lambda d, t: prog.set(L_SLIDES, 30 + (d / t * 60 if t else 0)))
                if not slides:
                    return None
                out = os.path.join(work, _pptx_filename(names, rec.key))
                pres_mod.save_pptx(slides, out)
                cover = slides[0].convert("RGB")
                cover.thumbnail((320, 320))
                cover.save(os.path.join(work, "thumb.jpg"), "JPEG", quality=85)
                return out

            out = await asyncio.to_thread(build)
        stop.set(); await poller
        if not out:
            if await asyncio.to_thread(_ppt_access, client, zf) == "login":
                await status.edit_text("🔑 برای پاورپوینت لینک تازه لازم است\n\nوارد سامانه دانشگاه شوید، "
                                       "کلاس را دوباره باز کنید و لینک تازه را بفرستید.")
            else:
                await status.edit_text("ℹ️ پاورپوینت این کلاس روی سرور دانشگاه نیست\n\n"
                                       "خروجی‌های دیگر را از همان دکمه‌ها بگیرید.")
            return
        await status.edit_text("📤 در حال ارسال…")
        sz = os.path.getsize(out)
        _meta_put(rec.key, date=_today_fa(), size=sz)
        _BYTES.setdefault(uid, {})["ul"] = sz
        fid, _ = await _archive(out, os.path.join(work, "thumb.jpg"), uid, _full_link(rec), took=_took(uid))
        _store_put("ppt", rec.key, fid)
        sent = await _send_fid(m, fid, False, _caption("📊 پاورپوینت کلاس", rec.key),
                        markup=_report_kb(rec.key))
        _stat(uid, "files")
        await _finish(status, 0 if sent else 1)
    finally:
        stop.set()
        if not poller.done():
            await poller
        shutil.rmtree(work, ignore_errors=True)

async def do_whiteboard(m, rec, uid):
    status = await m.reply("🔎 در حال بررسی…")
    ACTIVE_STATUS[uid] = status

    fid = _store_get("wb", rec.key)
    RECENT_JOBS.note(uid, rec.key, src="archive" if fid else "fresh", builder="local", out="pdf")
    if fid:
        await status.edit_text("📤 در حال ارسال…")
        if _look_old("wb", rec.key):
            fid = await _refresh_look(rec, uid, fid, _file_name(rec.key, "Whiteboard", ".pdf"))
            _look_done("wb", rec.key)
            _store_put("wb", rec.key, fid)
        if await _send_fid(m, fid, False, _caption("📝 وایت‌برد کلاس", rec.key),
                           markup=_report_kb(rec.key)):
            _stat(uid, "wb")
            await _finish(status)
            return
        STORE["wb"].pop(rec.key, None)
        _store_save()

    prog, stop = _Prog(), asyncio.Event()
    if SLIDES_SEM.locked():
        prog.queued = True
        prog.label = "یک کلاس دیگر در حال دریافت است؛ بعدش نوبت شماست."
    ACTIVE_STOP[uid] = stop
    poller = asyncio.create_task(_poll(status, prog, stop))
    work = os.path.join(config.WORK_DIR, f"{rec.key}_{uid}_wb")
    tmp = os.path.join(work, "wb.pdf")
    thumb = os.path.join(work, "thumb.jpg")
    try:
        async with SLIDES_SEM:
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work, exist_ok=True)
            client = ConnectClient(rec.host, rec.token, proxy=_proxy_for(rec.host))
            _T0[uid] = time.time()
            prog.set(L_FETCH, 0)
            zf = await _open_package_cached(client, rec,
                                     lambda g, t: (_track_dl(uid, t), prog.set(L_FETCH, (g / t * 72) if t else 35)))
            prog.set(L_WB_RENDER, 80)
            pdfs = await asyncio.to_thread(download_slides, client, rec.rec_id,
                                           os.path.join(work, "pdfs"), zf, None, {".pdf"})
            result = await asyncio.to_thread(wb_mod.make_pdf, zf, tmp, 6, thumb, pdfs or None)
        stop.set(); await poller
        if result is None:
            await status.edit_text("ℹ️ این کلاس وایت‌برد ندارد\n\n"
                                   "احتمالاً استاد اسلاید نشان داده؛ «جزوه و فایل‌ها» را بزنید.")
            return
        await status.edit_text("📤 در حال ارسال…")
        sz = os.path.getsize(tmp)
        _meta_put(rec.key, date=_today_fa(), size=sz)
        _BYTES.setdefault(uid, {})["ul"] = sz
        fid, _ = await _archive(tmp, thumb, uid, _full_link(rec),
                                _file_name(rec.key, "Whiteboard", ".pdf"), _took(uid))
        _look_done("wb", rec.key)
        _store_put("wb", rec.key, fid)
        sent = await _send_fid(m, fid, False, _caption("📝 وایت‌برد کلاس", rec.key),
                        markup=_report_kb(rec.key))
        _stat(uid, "wb")
        await _finish(status, 0 if sent else 1)
    finally:
        stop.set()
        if not poller.done():
            await poller
        shutil.rmtree(work, ignore_errors=True)

def _load_allowlist(reg):
    try:
        with open(os.path.join(config.NODE_DIR, "allowlist.json"), encoding="utf-8") as f:
            reg.load_allowlist(json.load(f))
    except FileNotFoundError:
        pass

def _read_node_mode():
    try:
        return open(os.path.join(config.NODE_DIR, "mode"), encoding="utf-8").read().strip().lower()
    except FileNotFoundError:
        return "auto"

def _allowlist_count():
    try:
        with open(os.path.join(config.NODE_DIR, "allowlist.json"), encoding="utf-8") as f:
            return len(json.load(f))
    except (FileNotFoundError, ValueError):
        return 0

def _node_should_run():
    return resolve_enabled(config.NODE_API_ENABLE, _read_node_mode(), _allowlist_count())

async def _offload_video(rec, prog, stop):
    """Download the recording package and hand the heavy build to a worker node.
    Returns the mp4 path the node produced, or None to fall back to a local render
    (node timed out, failed, or the user cancelled). Never raises through to the
    caller's local path."""
    job_id = f"{rec.key}-{uuid.uuid4().hex[:8]}"
    jobs_dir = os.path.join(config.NODE_DIR, "jobs")
    os.makedirs(jobs_dir, exist_ok=True)
    pkg_path = os.path.join(jobs_dir, f"{job_id}.zip")
    client = ConnectClient(rec.host, rec.token, proxy=_proxy_for(rec.host))
    prog.set(L_FETCH, 0)
    data = await _fetch_package(client, rec,
                                lambda g, t: prog.set(L_FETCH, (g / t * 25) if t else 12))
    await asyncio.to_thread(build_job_bundle, pkg_path, data, client, rec.rec_id)
    await asyncio.to_thread(_db_try, _learn_from_bundle, rec.key, pkg_path)
    ev = asyncio.Event()
    NODE_EVENTS[job_id] = ev
    REG.enqueue(job_id, pkg_path, rec.key)
    prog.set("🎬 در حال ساخت ویدیو…", 30)
    try:
        deadline = time.monotonic() + config.CLAIM_TTL
        seen = None
        while not ev.is_set() and not stop.is_set() and time.monotonic() < deadline:
            try:
                await asyncio.wait_for(ev.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
            p = REG.get_progress(job_id)
            if p and p != seen:
                seen, deadline = p, time.monotonic() + config.CLAIM_TTL
            if p:
                prog.set(STAGE.get(p[0], p[0]), 30 + min(p[1], 100) * 0.6)
        return REG.pop_result(job_id)
    finally:
        REG.drop(job_id)
        NODE_EVENTS.pop(job_id, None)
        try:
            os.remove(pkg_path)
        except OSError:
            pass

def _prune_audio(cap=10 * 1024 ** 3):
    """Keep the newest extracted audio, up to `cap` bytes."""
    files = [e for e in os.scandir(config.CACHE_DIR) if e.name.endswith((".m4a", ".mp3"))]
    total = 0
    for e in sorted(files, key=lambda e: e.stat().st_mtime, reverse=True):
        total += e.stat().st_size
        if total > cap:
            os.remove(e.path)

async def _offer_audio(status, rec, zf, work):
    """Pull the voice out once (it stays in the cache) and let the user pick the format."""
    os.makedirs(config.CACHE_DIR, exist_ok=True)
    cached = os.path.join(config.CACHE_DIR, f"{rec.key}.m4a")
    cached = await asyncio.to_thread(audio_mod.extract_audio, zf, work, cached, clean=True)
    if os.path.exists(cached_mp3 := os.path.join(config.CACHE_DIR, f"{rec.key}.mp3")):
        os.remove(cached_mp3)
    await asyncio.to_thread(_prune_audio)
    if not (cached and os.path.exists(cached)):
        await status.edit_text("ℹ️ این کلاس چیزی برای ارسال ندارد.")
        return
    secs = await asyncio.to_thread(audio_mod.duration_seconds, cached)
    await status.edit_text(
        f"🎧 این کلاس فقط صدا دارد\n⏱ طول صدا: {_hms_fa(max(60, secs))}\n\nبا کدام فرمت بفرستم؟",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🎧 M4A", callback_data=f"aud:m4a:{rec.key}"),
            InlineKeyboardButton(text="🎵 MP3", callback_data=f"aud:mp3:{rec.key}")]]))

def _fast_start(src, out) -> str:
    """The same video with its index first, so a phone can play it while it loads."""
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-map", "0:v:0", "-map", "0:a:0?",
                        "-c", "copy", "-movflags", "+faststart", out], check=True, timeout=900)
        os.remove(src)
        return out
    except Exception:
        return src

async def do_clip(m, rec, uid):
    """The video files the presenter played in the class, as they were uploaded."""
    status = await m.reply("🔎 در حال بررسی…")
    ACTIVE_STATUS[uid] = status
    title = _caption("🎬 ویدیویی که استاد پخش کرده", rec.key)
    ready = dict(_store_get("clip", rec.key) or {})
    prog, stop = _Prog(), asyncio.Event()
    if CLIP_SEM.locked():
        prog.queued = True
        prog.label = "یک ویدیوی دیگر در حال دریافت است؛ بعدش نوبت شماست."
    ACTIVE_STOP[uid] = stop
    poller = asyncio.create_task(_poll(status, prog, stop))
    work = os.path.join(config.WORK_DIR, f"{rec.key}_{uid}_clip")
    RECENT_JOBS.note(uid, rec.key, src="archive" if ready else "fresh", builder="local", out="clip")
    failed = 0
    try:
        client = ConnectClient(rec.host, rec.token, proxy=_proxy_for(rec.host))
        zf = await _open_package_cached(client, rec, lambda g, t: None)
        clips = await asyncio.to_thread(
            lambda: find_shared_videos(zf.read("mainstream.xml").decode("utf-8", "replace")))
        for i, cid in enumerate(clips):
            if cid in ready:
                continue
            async with CLIP_SEM:
                if stop.is_set():
                    return
                shutil.rmtree(work, ignore_errors=True)
                os.makedirs(work, exist_ok=True)
                _T0[uid] = time.time()

                def step(got, total, at=i):
                    if stop.is_set():
                        raise RuntimeError("cancelled")
                    _track_dl(uid, got)
                    prog.set(L_CLIP, (at + got / total * 0.6) / len(clips) * 100)

                def lighter(done, at=i):
                    if stop.is_set():
                        raise RuntimeError("cancelled")
                    prog.set(L_SHRINK, (at + 0.6 + done * 0.3) / len(clips) * 100)
                try:
                    path = await asyncio.to_thread(client.download_shared_video, cid,
                                                   os.path.join(work, "in.mp4"), step)
                    small = await asyncio.to_thread(video_mod.shrink, path, os.path.join(work, "small.mp4"), lighter)
                    prog.set("📤 در حال ارسال…", (i + 0.92) / len(clips) * 100)
                    if small == path:
                        small = await asyncio.to_thread(_fast_start, path, os.path.join(work, "clip.mp4"))
                    path = small
                    thumb = await asyncio.to_thread(_video_thumb, path, os.path.join(work, "t.jpg"))
                    _BYTES.setdefault(uid, {})["ul"] = os.path.getsize(path)
                    name = _file_name(rec.key, "Shared video" + (f" {i + 1}" if len(clips) > 1 else ""), ".mp4")
                    ready[cid], _ = await _archive(path, thumb, uid, _full_link(rec), name,
                                                   " · ".join(x for x in (_took(uid), _tags(rec.key)) if x))
                    _store_put("clip", rec.key, ready)
                except Exception as e:
                    if stop.is_set():
                        return
                    if _is_transient(e) and len(clips) == 1:
                        raise
                    log.warning("shared video failed [rec=%s]: %s %s", rec.key, type(e).__name__, e)
                    failed += 1
        stop.set(); await poller
        if not ready:
            await status.edit_text("⚠️ ویدیوی استاد دانلود نشد\n\n"
                                   "کلاس را دوباره باز کنید و لینک تازه‌اش را بفرستید. اگر باز هم نشد، ویدیو از سرور دانشگاه پاک شده یا خیلی بزرگ است.")
            return
        for cid in clips:
            if cid in ready and not await _send_fid(m, ready[cid], True, title, markup=_report_kb(rec.key)):
                failed += 1
        _stat(uid, "videos")
        await _finish(status, failed)
    finally:
        stop.set()
        if not poller.done():
            await poller
        shutil.rmtree(work, ignore_errors=True)

async def do_audio(m, rec, uid):
    status = await m.reply("🔎 در حال بررسی…")
    ACTIVE_STATUS[uid] = status
    prog, stop = _Prog(), asyncio.Event()
    if SLIDES_SEM.locked():
        prog.queued = True
        prog.label = "یک کلاس دیگر در حال دریافت است؛ بعدش نوبت شماست."
    ACTIVE_STOP[uid] = stop
    poller = asyncio.create_task(_poll(status, prog, stop))
    work = os.path.join(config.WORK_DIR, f"{rec.key}_{uid}_audio")
    RECENT_JOBS.note(uid, rec.key, src="fresh", builder="local", out="audio-only")
    try:
        async with SLIDES_SEM:
            shutil.rmtree(work, ignore_errors=True)
            client = ConnectClient(rec.host, rec.token, proxy=_proxy_for(rec.host))
            prog.set(L_FETCH, 0)
            zf = await _open_package_cached(client, rec,
                                     lambda g, t: (_track_dl(uid, t), prog.set(L_FETCH, (g / t * 60) if t else 30)))
            prog.set(STAGE["audio"], 65)
            stop.set(); await poller
            await _offer_audio(status, rec, zf, work)
    finally:
        stop.set()
        if not poller.done():
            await poller
        shutil.rmtree(work, ignore_errors=True)

async def do_video(m, rec, uid):
    status = await m.reply("🔎 در حال بررسی…")
    ACTIVE_STATUS[uid] = status

    fid = _store_get("video", rec.key)
    if fid:
        meta = STORE.get("meta", {}).get(rec.key, {})
        RECENT_JOBS.note(uid, rec.key, src="archive",
                         builder=meta.get("vbuilder", "—"), out=meta.get("vout", "—"))
        await status.edit_text("📤 در حال ارسال…")
        if _look_old("video", rec.key):
            fresh = await _refresh_look(rec, uid, fid, _file_name(rec.key, "Class video", ".mp4"))
            if fresh != fid:
                fid = fresh
                _look_done("video", rec.key)
                _store_put("video", rec.key, fid)
        if await _send_fid(m, fid, True, _caption("🎬 ویدیوی کلاس", rec.key, with_dur=True),
                           markup=_report_kb(rec.key)):
            await _finish(status)
            return
        STORE["video"].pop(rec.key, None)
        _store_save()

    if uid not in config.ADMINS and _video_used_today(uid) >= _video_limit(uid):
        await status.edit_text(f"🚫 سهمیه ویدیوی امروز تمام شد\n\nروزی {fa(_video_limit(uid))} ویدیو می‌توانید بسازید. "
                               "فردا دوباره بفرستید؛ ویدیوهایی که قبلاً ساخته شده‌اند از سهمیه کم نمی‌کنند.")
        return

    prog, stop = _Prog(), asyncio.Event()
    prog.min_total = VIDEO_ETA_SEC
    ACTIVE_STOP[uid] = stop
    poller = asyncio.create_task(_poll(status, prog, stop))
    work = os.path.join(config.WORK_DIR, f"{rec.key}_{uid}_video")
    tmp_out = os.path.join(work, "out.mp4")
    thumb = os.path.join(work, "thumb.jpg")
    node_mp4, result, zf = None, None, None
    vout = "full"
    RECENT_JOBS.note(uid, rec.key, src="fresh")
    try:
        if REG is not None and should_offload(VIDEO_SEM.locked(), REG):
            node_mp4 = await _offload_video(rec, prog, stop)
        if node_mp4:
            tmp_out = result = node_mp4
            vout = "video(node)"
        elif not stop.is_set():
            if VIDEO_SEM.locked():
                prog.queued = True
                prog.label = "یک ویدیوی دیگر در حال ساخت است؛ بعدش نوبت شماست."
            async with VIDEO_SEM:
                shutil.rmtree(work, ignore_errors=True)
                os.makedirs(work, exist_ok=True)
                client = ConnectClient(rec.host, rec.token, proxy=_proxy_for(rec.host))
                _T0[uid] = time.time()
                prog.set(L_FETCH, 0)
                zf = await _open_package_cached(client, rec,
                                         lambda g, t: (_track_dl(uid, t), prog.set(L_FETCH, (g / t * 30) if t else 15)))
                prog.set(STAGE["parse"], 32)
                sl = os.path.join(work, "pdfs")
                pdfs = await asyncio.to_thread(download_slides, client, rec.rec_id, sl, zf, None, {".pdf"})
                await asyncio.to_thread(_db_try, _learn_subject, rec.key, pdfs or ())
                result = await asyncio.to_thread(video_mod.make_full_video, zf, work, tmp_out, 2, 4.0,
                                                 lambda s, p: prog.set(STAGE.get(s, s), 32 + p * 0.6),
                                                 pdfs or None)
                if result is None and pdfs:
                    vout = "slideshow"
                    result = await asyncio.to_thread(video_mod.make_media_video, zf, work, tmp_out, pdfs, 2,
                                                     lambda s, p: prog.set(STAGE_MEDIA.get(s, s), 52 + p * 0.45))
        RECENT_JOBS.note(uid, rec.key, builder="node" if node_mp4 else "local", out=vout)
        stop.set(); await poller
        if result is None:
            if zf is None:
                return
            RECENT_JOBS.note(uid, rec.key, out="audio-only")
            await _offer_audio(status, rec, zf, work)
            return
        if not os.path.exists(tmp_out):
            return
        await status.edit_text("📤 در حال ارسال…")
        os.makedirs(work, exist_ok=True)
        dur = await asyncio.to_thread(audio_mod.duration_seconds, tmp_out)
        sz = os.path.getsize(tmp_out)
        _meta_put(rec.key, date=_today_fa(), size=sz, dur=dur,
                  chapters=await asyncio.to_thread(_video_chapters, tmp_out),
                  vout=vout, vbuilder="node" if node_mp4 else "local")
        _BYTES.setdefault(uid, {})["ul"] = sz
        th = await asyncio.to_thread(_video_thumb, tmp_out, thumb)
        fid, _ = await _archive(tmp_out, th, uid, _full_link(rec),
                                _file_name(rec.key, "Class video", ".mp4"),
                                " · ".join(x for x in (_took(uid, "نود" if node_mp4 else "سرور"), _tags(rec.key)) if x))
        _look_done("video", rec.key)
        _store_put("video", rec.key, fid)
        if uid not in config.ADMINS:
            _video_inc(uid)
        sent = await _send_fid(m, fid, True, _caption("🎬 ویدیوی کلاس", rec.key, with_dur=True),
                        markup=_report_kb(rec.key))
        _stat(uid, "videos")
        await _finish(status, 0 if sent else 1)
    finally:
        stop.set()
        if not poller.done():
            await poller
        shutil.rmtree(work, ignore_errors=True)
        if node_mp4:
            try:
                os.remove(node_mp4)
            except OSError:
                pass

@dp.message()
async def fallback(m: Message):
    await m.answer("🔗 لینک ضبط کلاس را بفرستید.",
                   reply_markup=MENU)

async def main():
    global REG
    shutil.rmtree(config.WORK_DIR, ignore_errors=True)
    shutil.rmtree(os.path.join(config.NODE_DIR, "jobs"), ignore_errors=True)
    if _node_should_run():
        try:
            REG = NodeRegistry(config.HEARTBEAT_TTL, config.CLAIM_TTL)
            node_ca.create_ca(config.NODE_DIR)
            if not os.path.exists(os.path.join(config.NODE_DIR, "server.crt")):
                node_ca.issue_cert(config.NODE_DIR, "master", server=True, out_prefix="server")
            _load_allowlist(REG)

            async def on_result(jid, _path):
                ev = NODE_EVENTS.get(jid)
                if ev:
                    ev.set()

            async def on_fail(jid, reason):
                log.info("node job failed: %s (%s)", jid, reason)
                ev = NODE_EVENTS.get(jid)
                if ev:
                    ev.set()

            await start_node_api(REG, config.NODE_DIR, config.NODE_API_HOST,
                                 config.NODE_API_PORT, on_result, on_fail)
            log.info("node API listening on %s:%s", config.NODE_API_HOST, config.NODE_API_PORT)

            async def _snapshot():
                while True:
                    await asyncio.sleep(5)
                    try:
                        with open(os.path.join(config.NODE_DIR, "status.json"), "w", encoding="utf-8") as f:
                            json.dump({"nodes": REG.nodes(), "mode": _read_node_mode()}, f)
                    except Exception:
                        pass

            asyncio.create_task(_snapshot())
        except Exception:
            log.error("node API failed to start; running local-only:\n%s", traceback.format_exc())
            REG = None
    print("bot running...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
