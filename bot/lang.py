from __future__ import annotations

import re
from contextvars import ContextVar
from datetime import date, timedelta
from functools import lru_cache

CURRENT_USER: ContextVar[int | None] = ContextVar("vadana_user", default=None)

_LATIN = str.maketrans("۰۱۲۳۴۵۶۷۸۹٫", "0123456789.")

TEXTS = {
    "👋 سلام، خوش آمدید": "👋 Hi, welcome",
    "لینک ضبط کلاس را بفرستید تا پاورپوینت، وایت‌برد، ویدیو و جزوه آن را تحویل بگیرید.":
        "Send a class recording link and get its PowerPoint, whiteboard, video and handouts.",
    "🔗 لینک را از کجا بیاورم؟": "🔗 Where do I find the link?",
    "۱. وارد سامانه دانشگاه شوید.": "1. Log in to your university's portal.",
    "۲. ضبط کلاس را باز کنید.": "2. Open the class recording.",
    "۳. آدرس بالای مرورگر را کامل کپی کنید و اینجا بفرستید.": "3. Copy the full address from the browser and send it here.",
    "🔗 لینک ضبط کلاس را بفرستید.": "🔗 Send the class recording link.",
    "👤 پروفایل": "👤 Profile", "💬 پشتیبانی": "💬 Support", "❌ لغو": "❌ Cancel",
    "⬅️ بازگشت": "⬅️ Back", "🔄 تلاش مجدد": "🔄 Try again", "🌐 English": "🌐 فارسی",
    "پروفایل شما": "Your profile", "👤 پروفایل شما": "👤 Your profile", "نامحدود": "unlimited",
    "{n} از {n} مانده": "{n} of {n} left",
    "🎬 ویدیوی امروز: {x}": "🎬 Videos today: {x}", "🔑 شناسه: {n}": "🔑 ID: {n}",
    "📥 تا الان گرفته‌اید:": "📥 Received so far:",
    "📄 {n} جزوه و فایل": "📄 Handouts and files: {n}", "📝 {n} وایت‌برد": "📝 Whiteboards: {n}",
    "🎬 {n} ویدیو": "🎬 Videos: {n}", "📎 کپی شناسه": "📎 Copy ID",
    "این ربات پاورپوینت، وایت‌برد، ویدیو و جزوه کلاس‌های Adobe Connect را از ضبط آن‌ها درمی‌آورد.":
        "This bot extracts the PowerPoint, whiteboard, video and handouts from Adobe Connect class recordings.",
    "مشکلی هست؟ «گزارش مشکل» را بزنید تا بررسی کنیم.": "Something wrong? Tap “Report a problem” and we'll look into it.",
    "اگر به مشکلی خوردید، دکمه زیر را بزنید.": "If something goes wrong, tap the button below.",
    "🔗 معرفی و سورس‌کد": "🔗 About and source code",
    "🎓 کلاس": "🎓 Class", "کدام را می‌خواهید؟": "Which one do you want?",
    "📊 پاورپوینت": "📊 PowerPoint", "📝 وایت‌برد": "📝 Whiteboard", "🎬 ویدیو": "🎬 Video",
    "📄 جزوه و فایل‌ها": "📄 Handouts, files",
    "📊 پاورپوینت کلاس": "📊 Class PowerPoint", "📝 وایت‌برد کلاس": "📝 Class whiteboard",
    "🎬 ویدیوی کلاس": "🎬 Class video", "🎧 صدای کلاس": "🎧 Class audio",
    "🕓 {n} ساعت و {n} دقیقه": "🕓 {n} h {n} min", "🕓 {n} دقیقه": "🕓 {n} min",
    "📦 {n} مگابایت": "📦 {n} MB", "بخش‌های کلاس (روی زمان بزنید):": "Class sections (tap a time):",
    "{x}  {n}٪": "{x}  {n}%", "{n} گذشته": "{n} elapsed", "{n} گذشته · {x}": "{n} elapsed · {x}",
    "حدود {n} مانده": "about {n} left", "در حال اتمام…": "finishing…", "در حال آماده‌سازی…": "Preparing…",
    "🕓 در نوبت": "🕓 In queue",
    "یک کلاس دیگر در حال دریافت است؛ بعدش نوبت شماست.": "Another class is downloading; you're next.",
    "یک ویدیوی دیگر در حال ساخت است؛ بعدش نوبت شماست.": "Another video is being made; you're next.",
    "🔎 در حال خواندن کلاس…": "🔎 Reading the class…", "🔎 در حال بررسی…": "🔎 Checking…",
    "🔎 در حال بررسی محتوای کلاس…": "🔎 Checking what the class has…",
    "🔎 در حال بررسی نوع ضبط…": "🔎 Checking the recording…",
    "🎧 در حال جداسازی صدا…": "🎧 Extracting the audio…", "📝 در حال ساخت وایت‌برد…": "📝 Drawing the whiteboard…",
    "🎬 در حال آماده‌سازی ویدیو…": "🎬 Preparing the video…", "🎬 در حال ساخت ویدیو…": "🎬 Making the video…",
    "✅ آماده": "✅ Ready", "📊 در حال آماده‌سازی اسلایدها…": "📊 Preparing the slides…",
    "📊 در حال بازسازی اسلایدها…": "📊 Rebuilding the slides…", "📥 در حال دریافت کلاس…": "📥 Downloading the class…",
    "📝 در حال آماده‌سازی صفحات وایت‌برد…": "📝 Preparing the whiteboard pages…",
    "📄 در حال آماده‌سازی فایل‌ها…": "📄 Preparing the files…",
    "📤 در حال آماده‌سازی فایل {n} از {n}…": "📤 Preparing file {n} of {n}…",
    "📤 در حال ارسال {n} فایل…": "📤 Sending {n} files…", "📤 در حال ارسال…": "📤 Sending…",
    "📤 در حال ارسال صدا ({x})…": "📤 Sending the audio ({x})…",
    "✅ فایل صوتی ({x}) ارسال شد.": "✅ Audio ({x}) sent.",
    "❌ ارسال فایل صوتی ناموفق بود؛ دوباره تلاش کنید.": "❌ The audio could not be sent; please try again.",
    "لغو شد": "Cancelled", "عملیاتی برای لغو وجود ندارد.": "There is nothing to cancel.",
    "❌ لغو شد. هر وقت خواستید لینک بعدی را بفرستید.": "❌ Cancelled. Send the next link whenever you like.",
    "درخواستی برای تلاش مجدد نیست؛ لطفاً لینک را دوباره بفرستید.": "Nothing to retry; please send the link again.",
    "یک کار شما در حال انجام است؛ کمی صبر کنید.": "One of your requests is still running; please wait.",
    "در حال تلاش مجدد…": "Trying again…", "در حال ساخت دوباره…": "Making it again…",
    "فایل صوتی منقضی شد؛ لطفاً دوباره لینک را بفرستید.": "The audio has expired; please send the link again.",
    "این کلاس منقضی شد؛ لطفاً دوباره لینک را بفرستید.": "This class has expired; please send the link again.",
    "🚫 دسترسی شما مسدود شده است.": "🚫 Your access is blocked.",
    "🚫 دسترسی شما به این ربات مسدود شده است.": "🚫 Your access to this bot is blocked.",
    "⏳ کمی آرام‌تر؛ چند لحظه صبر کنید.": "⏳ Slow down a little; wait a few seconds.",
    "⏳ پیام‌های زیادی پشت‌هم فرستادید؛ چند لحظه صبر کنید.": "⏳ Too many messages at once; wait a few seconds.",
    "🕓 لینک رسید؛ بعد از کار فعلی سراغش می‌روم.": "🕓 Got the link; I'll read it after the current one.",
    "⚠️ {n} لینک در نوبت دارید؛ آماده که شدند بقیه را بفرستید.": "⚠️ You have {n} links in the queue; send the rest once they're done.",
    "❌ این لینک برای BigBlueButton است": "❌ This is a BigBlueButton link",
    "ربات فقط کلاس‌های Adobe Connect را می‌خواند.": "The bot only reads Adobe Connect classes.",
    "❌ لینک کامل نیست": "❌ The link is incomplete",
    "ضبط کلاس را باز کنید و آدرس بالای مرورگر را کامل کپی کنید.": "Open the class recording and copy the full address from the browser.",
    "⚠️ سرور دانشگاه جواب نمی‌دهد": "⚠️ The university's server isn't responding",
    "کمی بعد همین لینک را دوباره بفرستید.": "Send the same link again in a little while.",
    "❌ این ضبط پیدا نشد": "❌ Recording not found",
    "یا از سرور دانشگاه پاک شده یا لینک ناقص کپی شده است.": "It was removed from the university's server, or the link was cut short.",
    "🔒 دانشگاه دانلود این کلاس را بسته است": "🔒 The university has closed downloads for this class",
    "اگر موقع کپی لینک وارد سامانه نبودید، وارد شوید و لینک تازه را بفرستید.":
        "If you weren't logged in when you copied the link, log in and send a fresh one.",
    "❌ این لینک ضبط Adobe Connect نیست": "❌ This isn't an Adobe Connect recording",
    "لینک صفحه پخش کلاس را بفرستید.": "Send the link of the page where the class plays.",
    "🔑 لینک تازه لازم است": "🔑 A fresh link is needed",
    "این لینک منقضی شده یا بدون ورود کپی شده است. وارد سامانه دانشگاه شوید، همان کلاس را باز کنید و آدرس کامل بالای مرورگر را بفرستید.":
        "This link has expired or was copied without logging in. Log in to your university's portal, open the same class and send the full address from the browser.",
    "🔑 برای پاورپوینت لینک تازه لازم است": "🔑 The PowerPoint needs a fresh link",
    "وارد سامانه دانشگاه شوید، کلاس را دوباره باز کنید و لینک تازه را بفرستید.":
        "Log in to your university's portal, open the class again and send the new link.",
    "❌ حجم این کلاس زیاد است و ربات نمی‌تواند آن را آماده کند.": "❌ This class is too large for the bot.",
    "❌ فایل کلاس ناقص رسید": "❌ The class file arrived incomplete",
    "چند لحظه بعد دوباره تلاش کنید.": "Try again in a moment.",
    "❌ ربات الان جا ندارد": "❌ The bot is out of space right now", "کمی بعد دوباره تلاش کنید.": "Try again a little later.",
    "⚠️ ارتباط با سرور دانشگاه قطع شد": "⚠️ Lost the connection to the university's server",
    "چند لحظه صبر کنید و «تلاش مجدد» را بزنید.": "Wait a moment and tap “Try again”.",
    "❌ مشکلی پیش آمد": "❌ Something went wrong",
    "همین لینک را دوباره بفرستید. اگر باز هم نشد، کلاس را در سامانه دانشگاه دوباره باز کنید و لینک تازه‌اش را بفرستید.":
        "Send the same link again. If it still fails, reopen the class in your university's portal and send the new link.",
    "⚠️ {n} فایل ارسال نشد؛ همان دکمه را دوباره بزنید.": "⚠️ Files not sent: {n}. Tap the same button again.",
    "ℹ️ این کلاس چیزی برای دانلود ندارد.": "ℹ️ This class has nothing to download.",
    "در این کلاس فقط این‌ها هست:": "This class only holds:",
    "🎧 صدا: {n} ثانیه": "🎧 Audio: {n} s", "🎧 صدا: {n} دقیقه": "🎧 Audio: {n} min",
    "🎧 صدا: {n} ساعت و {n} دقیقه": "🎧 Audio: {n} h {n} min",
    "💬 گفت‌وگو: {n} پیام": "💬 Chat: {n} messages",
    "🎬 در حال سبک کردن ویدیو…": "🎬 Making the video lighter…",
    "🎬 ویدیوی استاد": "🎬 Teacher's video", "🎬 ویدیویی که استاد پخش کرده": "🎬 Video played in the class",
    "📥 در حال دریافت ویدیوی استاد…": "📥 Downloading the teacher's video…",
    "یک ویدیوی دیگر در حال دریافت است؛ بعدش نوبت شماست.": "Another video is downloading; you are next.",
    "⚠️ ویدیوی استاد دانلود نشد": "⚠️ The teacher's video could not be downloaded",
    "کلاس را دوباره باز کنید و لینک تازه‌اش را بفرستید. اگر باز هم نشد، ویدیو از سرور دانشگاه پاک شده یا خیلی بزرگ است.":
        "Reopen the class and send its new link. If it still fails, the video was removed from the university's server or is too big.",
    "🎧 صدا": "🎧 Audio", "⏱ طول صدا: {n} دقیقه": "⏱ Audio length: {n} min",
    "⏱ طول صدا: {n} ساعت و {n} دقیقه": "⏱ Audio length: {n} h {n} min",
    "ℹ️ این کلاس چیزی برای ارسال ندارد.": "ℹ️ This class has nothing to send.",
    "ℹ️ این کلاس جزوه یا فایلی ندارد": "ℹ️ This class has no handouts or files",
    "⚠️ فایل‌های این کلاس دانلود نشد": "⚠️ This class's files could not be downloaded",
    "کلاس را دوباره باز کنید و لینک تازه‌اش را بفرستید. اگر باز هم نشد، فایل‌ها از سرور دانشگاه پاک شده‌اند.":
        "Open the class again and send its new link. If that fails too, the files are gone from the university's server.",
    "📄 جزوه کلاس": "📄 Class handout", "📄 جزوه {n} از {n}": "📄 Handout {n} of {n}",
    "اگر استاد روی تخته نوشته، «وایت‌برد» را بزنید.": "If the teacher wrote on the board, tap “Whiteboard”.",
    "ℹ️ این کلاس وایت‌برد ندارد": "ℹ️ This class has no whiteboard",
    "احتمالاً استاد اسلاید نشان داده؛ «جزوه و فایل‌ها» را بزنید.": "The teacher probably showed slides; tap “Handouts, files”.",
    "ℹ️ پاورپوینت این کلاس روی سرور دانشگاه نیست": "ℹ️ This class's PowerPoint isn't on the university's server",
    "خروجی‌های دیگر را از همان دکمه‌ها بگیرید.": "Use the same buttons for the other outputs.",
    "ℹ️ فایلی از نوع «{x}» در این جلسه پیدا نشد.": "ℹ️ No “{x}” in this class.",
    "سند": "document", "صدا": "audio", "ویدیو": "video", "تصویر": "image", "فایل": "file", "همه فایل‌ها": "files",
    "🎧 این کلاس فقط صدا دارد": "🎧 This class only has audio", "با کدام فرمت بفرستم؟": "Which format do you want?",
    "🚫 سهمیه ویدیوی امروز تمام شد": "🚫 You've used today's videos",
    "روزی {n} ویدیو می‌توانید بسازید. فردا دوباره بفرستید؛ ویدیوهایی که قبلاً ساخته شده‌اند از سهمیه کم نمی‌کنند.":
        "The daily limit is {n}. Send it again tomorrow; videos that were already made don't count.",
    "❗ گزارش مشکل": "❗ Report a problem", "مشکل کدام است؟": "What's the problem?",
    "صفحه سفید است / اسلاید دیده نمی‌شود": "Blank page / slides don't show",
    "صدا ندارد یا قطع‌ووصل می‌شود": "No sound, or it cuts out", "ویدیو از کلاس کوتاه‌تر است": "Video is shorter than the class",
    "نوشته‌های تخته ناقص است": "Board writing is incomplete", "صدا و تصویر هماهنگ نیست": "Sound and picture out of sync",
    "فایل اصلاً باز نمی‌شود": "The file won't open", "مورد دیگر": "Something else",
    "مشکل در پرداخت یا اشتراک": "Payment or subscription", "مشکل در حساب یا ورود": "Account or login",
    "لینک کلاس پذیرفته نمی‌شود": "Class link isn't accepted", "ربات کند است یا خطا می‌دهد": "Bot is slow or shows errors",
    "❗ {x}": "❗ {x}",
    "مشکل را در یک پیام کوتاه بنویسید تا بررسی کنیم.": "Describe the problem in one short message and we'll look into it.",
    "اگر توضیحی دارید در یک پیام بنویسید، وگرنه /skip را بزنید.": "Add details in one message, or tap /skip.",
    "✅ گزارش شما رسید؛ بررسی می‌کنیم.": "✅ Got your report; we'll look into it.",
    "می‌خواهید ویدیو همین حالا از نو ساخته شود؟": "Make the video again right now?", "🔄 ساخت دوباره": "🔄 Make again",
    "🗑 نسخه قبلی کنار گذاشته شد": "🗑 The old version was dropped",
    "لینک کلاس را دوباره بفرستید تا از نو ساخته شود.": "Send the class link again to make a new one.",
    "📄 دانلود اسلایدهای PDF انتخاب شد. لطفاً لینک ضبط را ارسال کنید.": "🔗 Send the class recording link.",
    "🎬 ساخت ویدیو در حال حاضر غیرفعال است؛ لطفاً از «📂 دانلود فایل‌ها» استفاده کنید.": "🎬 Making videos is off right now.",
    "📝 حالت دانلود وایت‌برد انتخاب شد. لطفاً لینک ضبط وایت‌بردی را ارسال کنید؛ نوشته‌های استاد به PDF تبدیل می‌شود.":
        "🔗 Send the class recording link.",
    "🎬 حالت ساخت ویدیوی آرشیو انتخاب شد. لطفاً لینک ضبط را ارسال کنید.": "🔗 Send the class recording link.",
    "⚠️ ساخت ویدیو چند دقیقه زمان می‌برد. سهمیه امروز شما: {n} از {n}.": "⚠️ A video takes a few minutes. Left today: {n} of {n}.",
}

_SLOT = {"{n}": r"([0-9۰-۹:٫.]+)", "{x}": r"(.+)"}

def _compile(fa: str):
    return re.compile("".join(_SLOT.get(p, re.escape(p)) for p in re.split(r"(\{[nx]\})", fa)))

_PATTERNS = [(_compile(fa), en) for fa, en in
             sorted(TEXTS.items(), key=lambda kv: (kv[0].count("{x}"), -len(kv[0]))) if "{" in fa]
_DATE = re.compile(r"📅 ([۰-۹]{4})/([۰-۹]{2})/([۰-۹]{2})(?: · ساعت ([۰-۹:]+))?")

@lru_cache(maxsize=256)
def _gregorian(jy: int, jm: int, jd: int) -> date:
    days = (31 * (jm - 1) if jm <= 7 else 186 + 30 * (jm - 7)) + jd - 1
    leaps = {1, 5, 9, 13, 17, 22, 26, 30}
    before = sum(1 for y in range(1300, jy) if y % 33 in leaps)
    return date(1921, 3, 21) + timedelta(days=365 * (jy - 1300) + before + days)

def en(line: str) -> str:
    """One Persian line in English; an unknown line comes back unchanged."""
    if line in TEXTS:
        return TEXTS[line]
    m = _DATE.fullmatch(line)
    if m:
        d = _gregorian(*(int(g.translate(_LATIN)) for g in m.groups()[:3]))
        at = f", {m[4].translate(_LATIN)}" if m[4] else ""
        return f"📅 {d.day} {d:%b %Y}{at}"
    for pat, out in _PATTERNS:
        m = pat.fullmatch(line)
        if m:
            vals = iter(m.groups())
            return re.sub(r"\{([nx])\}", lambda s: (next(vals).translate(_LATIN) if s[1] == "n"
                                                    else en(next(vals))), out)
    return line

def translate(text: str) -> str:
    return "\n".join(en(x) for x in text.split("\n"))
