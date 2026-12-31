from __future__ import annotations

import html
import logging
import re

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery
from aiogram.types import InlineKeyboardMarkup

from bot.lang import CURRENT_USER, en, translate

log = logging.getLogger("vadana.bot")

ICONS = {
    "📊": "5931472654660800739", "📝": "5879841310902324730", "🎬": "5775981206319402773",
    "📄": "5956561916573782596", "📎": "5877495434124988415", "🔗": "5877465816030515018",
    "📥": "5877307202888273539", "📤": "5877540355187937244", "🔄": "5877410604225924969",
    "🕓": "5776213190387961618", "❗": "5879813604068298387", "🔎": "5874960879434338403",
    "🎧": "6007938409857815902", "🎵": "5891249688933305846", "🎓": "5992157823838984339",
    "👤": "5879770735999717115", "💬": "5884510167986343350", "🚫": "5872829476143894491",
    "ℹ": "5879785854284599288", "🔒": "5879895758202735862", "🔑": "6005570495603282482",
    "📅": "5967412305338568701", "📦": "5924720918826848520", "✅": "5776375003280838798",
    "❌": "5778527486270770928", "⚠": "5881702736843511327", "👋": "5994750571041525522",
    "🗑": "5879896690210639947", "⬅": "5877629862306385808", "🌐": "5879585266426973039",
}
_EMOJI = re.compile("(" + "|".join(ICONS) + ")\ufe0f?")
_FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")

def fa(x) -> str:
    """Persian digits, so numbers read in order inside a Persian line."""
    return str(x).translate(_FA)

def icons(markup: str) -> str:
    """Known emoji -> premium icons, leaving tags and code untouched."""
    out, code = [], 0
    for part in re.split(r"(<[^>]*>)", markup):
        if part.startswith("<"):
            code += part in ("<code>", "<pre>")
            code -= part in ("</code>", "</pre>")
        elif not code:
            part = _EMOJI.sub(lambda m: f'<tg-emoji emoji-id="{ICONS[m[1]]}">{m[0]}</tg-emoji>', part)
        out.append(part)
    return "".join(out)

RLM, LRM = "\u200f", "\u200e"
_CLOCK = re.compile(r"[0-9]+:[0-9]{2}")

def style(text: str, mark: str = RLM) -> str:
    """Plain handler text -> the bot's HTML."""
    lines, out = text.split("\n"), []
    for i, line in enumerate(lines):
        body = re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(line, quote=False))
        if i == 0 and len(lines) > 1:
            body = f"<b>{body}</b>"
        out.append(mark + body if line and not _CLOCK.match(line) else body)
    return icons("\n".join(out))

def buttons(kb: InlineKeyboardMarkup, english: bool = False) -> InlineKeyboardMarkup:
    """The emoji a label starts with becomes the button's icon; a button without a
    colour of its own is blue (green = the main thing to press, red = stop/problem)."""
    rows = []
    for row in kb.inline_keyboard:
        new = []
        for b in row:
            up = {} if b.style else {"style": "primary"}
            text = en(b.text) if english else b.text
            if text != b.text:
                up["text"] = text
            m = _EMOJI.match(text)
            rest = text[m.end():].strip() if m else ""
            if rest and not b.icon_custom_emoji_id:
                up |= {"text": rest, "icon_custom_emoji_id": ICONS[m[1]]}
            new.append(b.model_copy(update=up))
        rows.append(new)
    return InlineKeyboardMarkup(inline_keyboard=rows)

class Skin(BaseRequestMiddleware):
    """Styles what goes to a person, in their language; the storage channel stays
    as it is. is_english: user id -> bool."""

    def __init__(self, is_english=lambda uid: False):
        self.is_english = is_english

    async def __call__(self, make_request, bot, method):
        styled = self._dress(method)
        if styled is None:
            return await make_request(bot, method)
        try:
            return await make_request(bot, styled)
        except TelegramBadRequest as e:
            if not re.search(r"entit|emoji|parse|button|icon|too long", str(e), re.I):
                raise
            log.warning("skin refused, sent plain: %s", e)
            return await make_request(bot, method)

    def _dress(self, method):
        if isinstance(method, AnswerCallbackQuery):
            if method.text and self.is_english(CURRENT_USER.get()):
                return method.model_copy(update={"text": translate(method.text)})
            return None
        chat = getattr(method, "chat_id", None)
        if not isinstance(chat, int) or chat < 0:
            return None
        english = self.is_english(chat)
        up = {}
        for field, ents in (("text", "entities"), ("caption", "caption_entities")):
            val = getattr(method, field, None)
            if not isinstance(val, str) or getattr(method, ents, None):
                continue
            mode = getattr(method, "parse_mode", None)
            if mode == "HTML":
                up[field] = icons(val)
            elif not isinstance(mode, str):
                up[field] = style(translate(val), LRM) if english else style(val)
                up["parse_mode"] = "HTML"
        kb = getattr(method, "reply_markup", None)
        if isinstance(kb, InlineKeyboardMarkup):
            up["reply_markup"] = buttons(kb, english)
        return method.model_copy(update=up) if up else None
