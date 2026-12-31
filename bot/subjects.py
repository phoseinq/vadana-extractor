from __future__ import annotations

import re
import unicodedata

RULES = [
    ("کامپیوتر", "یادگیری عمیق", "یادگیریعمیق|deeplearning|کانولوشن|پرسپترون"),
    ("کامپیوتر", "یادگیری ماشین", "یادگیریماشین|machinelearning|machinlearning|supportvector|linearmodels|densityestimation|svm|neuralnetwork"),
    ("کامپیوتر", "رایانش تکاملی", "رایانشتکاملی|evolutionarycomput|memetic|mopso|moop"),
    ("کامپیوتر", "هوش مصنوعی", "هوشمصنوعی|artificialintel|ai_chapter|new_chapter_2"),
    ("کامپیوتر", "پردازش سیگنال", "digitalsignal|dspcourse|پردازشسیگنال"),
    ("کامپیوتر", "سیستم عامل", "سیستمعامل|سیستمهایعامل|operatingsystem|deadlock|aosonline"),
    ("کامپیوتر", "پایگاه داده", "پایگاهداده|database|sqlserver"),
    ("کامپیوتر", "طراحی کامپایلر", "کامپایلر|compiler"),
    ("کامپیوتر", "معماری کامپیوتر", "معماریکامپیوتر|computerarchitect"),
    ("کامپیوتر", "مدار منطقی", "مدارمنطقی|مدارهایمنطقی|digitaldesign|logiccircuit"),
    ("کامپیوتر", "ریزپردازنده", "میکروپروسسور|ریزپردازنده|میکروکنترل|atmega|keypad"),
    ("کامپیوتر", "مهندسی نرم‌افزار", "مهندسینرمافزار|designpattern|umlزبان|softwareengineer"),
    ("کامپیوتر", "برنامه‌نویسی وب", "javascript|برنامهنویسیوب|مهندسیاینترنت|مهندسیاينترنت|fundamentalsofinternet"),
    ("کامپیوتر", "شبکه", "شبکههایکامپیوتری|computernetwork"),
    ("کامپیوتر", "ساختمان داده", "ساختمانداده|طراحیالگوریتم|datastructure"),
    ("کامپیوتر", "کارگاه و کاربرد کامپیوتر", "کاربینی|کارگاهکامپیوتر|صنعتکامپیوتر|rfid|تحلیلگرداده"),
    ("کامپیوتر", "مبانی برنامه‌نویسی", "مبانیکامپیوتر|برنامهسازی|برنامهنویسی|ساختارهایتصمیم"),
    ("مهندسی", "مدارهای الکتریکی", "منبعولتاژ|مدارالکتریکی|مدارهایالکتریکی"),
    ("مهندسی", "هیدرولیک", "هیدرولیک|hydraulic|مکانیکسیالات"),
    ("مهندسی", "زمین‌شناسی", "زمینشناسی|کانیشناسی"),
    ("زیستی و پزشکی", "ایمنی‌شناسی", "ایمنیشناسی|ایمونولوژی|immunolog|epithelialbarrier"),
    ("زیستی و پزشکی", "میکروب‌شناسی", "میکروب|آنتیبیوتیک|استریل|disinfect|بیولیچینگ|فرآوریزیستی|تجزیهزیستی"),
    ("زیستی و پزشکی", "بیوشیمی", "بیوشیمی|آنزیم"),
    ("زیستی و پزشکی", "فیزیولوژی", "فیزیولوژی|physio|nervous|سیستمعصبی"),
    ("زیستی و پزشکی", "زیست‌شناسی", "زیستشناسی|biology"),
    ("مدیریت و حسابداری", "حسابداری", "حسابداری|accounting"),
    ("مدیریت و حسابداری", "تحقیق در عملیات", "تحقیقدرعملیات|operationsresearch"),
    ("مدیریت و حسابداری", "مدیریت", "مدیریتعملیات|سازمانومدیریت|اصولمدیریت|بازاریابی"),
    ("علوم انسانی", "مشاوره و روان‌شناسی", "مشاورهگروهی|رواندرمانی"),
    ("علوم انسانی", "روش تحقیق", "روشتحقیق|پارادایمهایتحقیق|علومرفتاری"),
    ("آمار", "آمار استنباطی", "آماراستنباطی|آزمونفرض"),
    ("آمار", "آمار و احتمال", "آمارواحتمال|احتمالات"),
    ("زبان و ادبیات", "فارسی عمومی", "فارسیعمومی|زبانفارسی"),
    ("زبان و ادبیات", "زبان انگلیسی", "vocabulary|reading|grammar"),
    ("فیزیک", "فیزیک پیش", "فیزیکپیش"),
    ("فیزیک", "فیزیک عمومی", "فیزیک|physics|بردارها|حرکتیکبعدی|حرکتدوبعدی|حرکتدورانی|گشتاور|اصطکاک|پایستگی|نیرووبرهم|نیروpdf"),
    ("شیمی", "شیمی", "شیمی|استوکیومتری|مدلاتمی|نانوذر|آلیاژ"),
    ("ریاضی", "ریاضی پیش", "ریاضیپیش"),
    ("ریاضی", "ریاضی عمومی ۲", "ریاضی2|ریاضیدو|ریاضیعمومی2|چندمتغیره|خمبسته|دومتغیره"),
    ("ریاضی", "ریاضی عمومی ۱", "ریاضی1|ریاضیعمومی|اعدادمختلط|مختلط1|انتگرال|پیوستگی"),
    ("ریاضی", "جبر خطی", "جبرخطی|jabrkhati|linearalgebra"),
    ("ریاضی", "ریاضیات گسسته", "توابعمولد|گراف۱|گراف1|نظریهگراف|ریاضیاتگسسته"),
    ("ریاضی", "معادلات و محاسبات عددی", "numericalode|محاسباتعددی|معادلاتدیفرانسیل"),
]
SPELL = str.maketrans(dict(zip("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩ىيكۀةأإآ", "01234567890123456789ییکههااا")))

def plain(t):
    """Letters and digits only, one spelling: "ریاضی‌ عمومی۱" -> "ریاضیعمومی1"."""
    t = unicodedata.normalize("NFKC", t or "").lower().translate(SPELL)
    return re.sub(r"[\W_]", "", t)

RULES = [(f, s, re.compile("|".join(plain(x) for x in w.split("|")))) for f, s, w in RULES]

def subject_of(names, texts):
    t = " ".join(plain(x) for x in names)
    for field, subject, words in RULES:
        if words.search(t):
            return field, subject
    t = " ".join(plain(x) for x in texts)
    hits = [(m.start(), i) for i, (_, _, words) in enumerate(RULES) if (m := words.search(t))]
    return RULES[min(hits)[1]][:2] if hits else None

def pdf_text(path) -> str:
    """First pages of a PDF as one line; "" for a scan or a broken file."""
    import pymupdf
    try:
        with pymupdf.open(path, filetype="pdf") as doc:
            text = " ".join(doc[i].get_text() for i in range(min(4, len(doc))))
        return re.sub(r"\s+", " ", text)[:1500]
    except Exception:
        return ""

def tags(field, subject) -> str:
    """"#ریاضی #ریاضی_عمومی_۱": the field, then the course when it says more."""
    names = dict.fromkeys(x for x in (field, subject) if x)
    return " ".join("#" + re.sub(r"[\s\u200c]+", "_", x) for x in names)
