from __future__ import annotations

"""پیام همگانی: ریپلای روی پیام + /bc → تایید → ارسال و پین برای همهٔ کاربرها.

ponytail: sqlite خودش را باز می‌کند تا db.py دست‌نخورده بماند (حجم نوشتن ناچیز است، WAL).
"""

import asyncio
import os
import sqlite3
import time

from aiogram import F
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot import config

RATE = 0.08
_PENDING: dict[int, tuple[int, int]] = {}

def _db() -> sqlite3.Connection:
    c = sqlite3.connect(os.path.join(config.CACHE_DIR, "users.db"), timeout=10)
    c.execute("PRAGMA busy_timeout=8000")
    c.execute("""CREATE TABLE IF NOT EXISTS broadcasts(
                     batch INTEGER, uid INTEGER, msg_id INTEGER, ts INTEGER,
                     PRIMARY KEY(batch, uid))""")
    c.commit()
    return c

def setup(dp, bot) -> None:

    def _is_admin(uid: int) -> bool:
        return uid in config.ADMINS

    @dp.message(Command("bc"))
    async def cmd_bc(m: Message):
        if not _is_admin(m.from_user.id):
            return
        src = m.reply_to_message
        if not src:
            return await m.reply(
                "روی پیامی که می‌خواهی همگانی بشود ریپلای کن و <code>/bc</code> بزن.\n\n"
                "• <code>/bc_del</code> آخرین همگانی را برای همه پاک می‌کند\n"
                "• <code>/bc_list</code> فهرست همگانی‌های ارسال‌شده",
                parse_mode="HTML")
        _PENDING[m.from_user.id] = (src.chat.id, src.message_id)
        with _db() as c:
            n = c.execute("SELECT COUNT(*) FROM users WHERE banned=0").fetchone()[0]
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=f"📣 ارسال به {n} نفر", callback_data="bc:go"),
            InlineKeyboardButton(text="✖️ لغو", callback_data="bc:no")]])
        await m.reply(f"این پیام برای <b>{n}</b> کاربر ارسال و پین می‌شود. مطمئنی؟",
                      parse_mode="HTML", reply_markup=kb)

    @dp.callback_query(F.data == "bc:no")
    async def cb_bc_no(cb: CallbackQuery):
        _PENDING.pop(cb.from_user.id, None)
        await cb.message.edit_text("لغو شد.")
        await cb.answer()

    @dp.callback_query(F.data == "bc:go")
    async def cb_bc_go(cb: CallbackQuery):
        if not _is_admin(cb.from_user.id):
            return await cb.answer()
        src = _PENDING.pop(cb.from_user.id, None)
        if not src:
            return await cb.answer("منقضی شد؛ دوباره /bc بزن.", show_alert=True)
        await cb.answer()

        batch = int(time.time())
        con = _db()
        uids = [r[0] for r in con.execute("SELECT uid FROM users WHERE banned=0 ORDER BY uid")]
        sent_already = {r[0] for r in con.execute("SELECT uid FROM broadcasts WHERE batch=?", (batch,))}

        ok = blocked = failed = 0
        await cb.message.edit_text(f"📣 در حال ارسال… ۰/{len(uids)}")

        for i, uid in enumerate(uids, 1):
            if uid in sent_already:
                continue
            for attempt in (1, 2):
                try:
                    msg = await bot.copy_message(uid, src[0], src[1])
                    con.execute("INSERT OR IGNORE INTO broadcasts VALUES(?,?,?,?)",
                                (batch, uid, msg.message_id, int(time.time())))
                    con.commit()
                    ok += 1
                    try:
                        await bot.pin_chat_message(uid, msg.message_id, disable_notification=True)
                    except Exception:
                        pass
                    break
                except TelegramRetryAfter as e:
                    if attempt == 2:
                        failed += 1
                        break
                    await asyncio.sleep(e.retry_after + 1)
                except Exception as e:
                    if "blocked" in str(e).lower() or "chat not found" in str(e).lower():
                        blocked += 1
                    else:
                        failed += 1
                    break
            await asyncio.sleep(RATE)
            if i % 25 == 0:
                try:
                    await cb.message.edit_text(f"📣 در حال ارسال… {i}/{len(uids)} (موفق {ok})")
                except Exception:
                    pass
        con.close()
        await cb.message.edit_text(
            f"✅ همگانی تمام شد.\n\n"
            f"📨 ارسال‌شده: <b>{ok}</b>\n"
            f"🚫 بلاک‌کرده: {blocked}\n"
            f"⚠️ ناموفق: {failed}\n\n"
            f"🔖 شناسهٔ همگانی: <code>{batch}</code>\n"
            f"برای حذفِ همین همگانی از چت همه: <code>/bc_del {batch}</code>",
            parse_mode="HTML")

    @dp.message(Command("bc_list"))
    async def cmd_bc_list(m: Message):
        if not _is_admin(m.from_user.id):
            return
        with _db() as c:
            rows = c.execute(
                "SELECT batch, COUNT(*) FROM broadcasts GROUP BY batch ORDER BY batch DESC LIMIT 10"
            ).fetchall()
        if not rows:
            return await m.reply("هنوز همگانی‌ای فرستاده نشده.")
        out = ["🗂 <b>همگانی‌های اخیر</b>", ""]
        for batch, n in rows:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(batch))
            out.append(f"<code>{batch}</code> — {when} — {n} پیام")
        await m.reply("\n".join(out), parse_mode="HTML")

    @dp.message(Command("bc_del"))
    async def cmd_bc_del(m: Message):
        if not _is_admin(m.from_user.id):
            return
        parts = (m.text or "").split()
        con = _db()
        if len(parts) > 1 and parts[1].isdigit():
            batch = int(parts[1])
        else:
            row = con.execute("SELECT MAX(batch) FROM broadcasts").fetchone()
            batch = row[0] if row else None
        if not batch:
            con.close()
            return await m.reply("همگانی‌ای برای حذف پیدا نشد.")
        rows = con.execute("SELECT uid, msg_id FROM broadcasts WHERE batch=?", (batch,)).fetchall()
        status = await m.reply(f"🗑 در حال حذف {len(rows)} پیام…")
        gone = kept = 0
        for uid, mid in rows:
            try:
                await bot.delete_message(uid, mid)
                con.execute("DELETE FROM broadcasts WHERE batch=? AND uid=?", (batch, uid))
                gone += 1
            except Exception:
                kept += 1
            await asyncio.sleep(RATE)
        con.commit()
        con.close()
        await status.edit_text(f"🗑 حذف شد: <b>{gone}</b> · نشد: {kept}", parse_mode="HTML")

def _demo() -> None:
    """چک کوچک: جدول ساخته می‌شود و کلید اصلی جلوی ارسال تکراری را می‌گیرد."""
    import tempfile
    config.CACHE_DIR = tempfile.mkdtemp()
    c = _db()
    c.execute("CREATE TABLE IF NOT EXISTS users(uid INTEGER PRIMARY KEY, banned INTEGER DEFAULT 0)")
    c.executemany("INSERT INTO users(uid,banned) VALUES(?,?)", [(1, 0), (2, 0), (3, 1)])
    c.commit()
    uids = [r[0] for r in c.execute("SELECT uid FROM users WHERE banned=0 ORDER BY uid")]
    assert uids == [1, 2], uids
    for _ in range(2):
        for u in uids:
            c.execute("INSERT OR IGNORE INTO broadcasts VALUES(?,?,?,?)", (99, u, 500 + u, 0))
    c.commit()
    n = c.execute("SELECT COUNT(*) FROM broadcasts WHERE batch=99").fetchone()[0]
    assert n == 2, f"دوباره‌فرستادن باید رد شود، ولی {n} ردیف ثبت شد"
    print("demo ok: no duplicate sends, banned skipped")

if __name__ == "__main__":
    _demo()
