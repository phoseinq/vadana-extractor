from __future__ import annotations

import os
import time
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import urlparse

REPORT_TTL = 10 * 60

@dataclass
class PendingReport:
    rec_id: str
    at: float
    symptom: str = ""

class RecentJobs:
    """(uid, rec_id) -> facts about the job that delivered something to that user.
    In-memory and bounded (LRU); a report right after delivery is the normal case."""

    def __init__(self, cap: int = 5000):
        self.cap = cap
        self._d: OrderedDict = OrderedDict()

    def note(self, uid: int, rec_id: str, **kw) -> None:
        key = (uid, rec_id)
        info = self._d.pop(key, {})
        info.update(kw)
        self._d[key] = info
        while len(self._d) > self.cap:
            self._d.popitem(last=False)

    def get(self, uid: int, rec_id: str) -> dict:
        return dict(self._d.get((uid, rec_id), {}))

class PendingReports:
    def __init__(self, ttl: float = REPORT_TTL):
        self.ttl = ttl
        self._d: dict[int, PendingReport] = {}

    def start(self, uid: int, rec_id: str, now: float | None = None,
              symptom: str = "") -> None:
        self._d[uid] = PendingReport(rec_id, time.time() if now is None else now, symptom)

    def active(self, uid: int, now: float | None = None) -> bool:
        p = self._d.get(uid)
        if p is None:
            return False
        if (time.time() if now is None else now) - p.at > self.ttl:
            del self._d[uid]
            return False
        return True

    def take(self, uid: int, now: float | None = None) -> PendingReport | None:
        return self._d.pop(uid) if self.active(uid, now) else None

    def cancel(self, uid: int) -> None:
        self._d.pop(uid, None)

def accepts_as_report_text(text: str | None, link_re) -> bool:
    """A recording link is a new request, never a report description."""
    return not (text and link_re.search(text))

class PackageKeeper:
    """Keeps the newest recording packages on disk (size- and age-capped) so a
    reported recording can be re-diagnosed / re-rendered without the student's
    (short-lived) session link."""

    def __init__(self, root: str, cap_bytes: int = 2 * 1024 ** 3, max_age: float = 7 * 86400):
        self.root, self.cap, self.max_age = root, cap_bytes, max_age

    def path(self, rec_id: str) -> str:
        return os.path.join(self.root, f"{rec_id}.zip")

    def save(self, rec_id: str, data: bytes) -> str:
        os.makedirs(self.root, exist_ok=True)
        p = self.path(rec_id)
        tmp = p + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
        self.prune()
        return p

    def kept(self, rec_id: str) -> str | None:
        p = self.path(rec_id)
        return p if os.path.exists(p) else None

    def prune(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        try:
            files = [os.path.join(self.root, n) for n in os.listdir(self.root) if n.endswith(".zip")]
        except FileNotFoundError:
            return
        files.sort(key=os.path.getmtime, reverse=True)
        total = 0
        for p in files:
            total += os.path.getsize(p)
            if total > self.cap or now - os.path.getmtime(p) > self.max_age:
                try:
                    os.remove(p)
                except OSError:
                    pass

def _mb(n) -> str:
    return f"{n / 1024 / 1024:.1f}MB" if n else "—"

def _mins(sec) -> str:
    return f"{int(sec) // 60}m{int(sec) % 60:02d}s" if sec else "—"

def _dur_vs_class(meta: dict) -> str:
    """Output length, and the real class length when the package tells us."""
    out = _mins(meta.get("dur"))
    cls = (meta.get("diag") or {}).get("class_sec")
    if cls and meta.get("dur") and cls - meta["dur"] > 60:
        return f"{out} از {_mins(cls)} کلاس"
    return out

def format_report(who: str, uid: int, rec_id: str, summary: str,
                  job: dict, meta: dict, pkg: str | None, symptom: str = "") -> str:
    summary = (summary or "").strip()[:1000]
    if not summary or summary == "/skip":
        summary = "— (بدونِ توضیح)"
    host = urlparse(job.get("host") or "").hostname or "—"
    lines = [
        "🛑 گزارشِ مشکل",
        f"👤 {who}  ({uid})",
        f"🎬 ضبط: {rec_id}   🧩 {job.get('mode', '—')}   🌐 {host}",
        f"📤 {job.get('src', '—')} · 🛠 {job.get('builder', '—')} · 🎞 {job.get('out', '—')}"
        f" · ⏱ {_dur_vs_class(meta)} · 📦 {_mb(meta.get('size'))}",
    ]
    d = meta.get("diag")
    if d:
        lines.append(f"🔬 {d.get('code')}: {d.get('verdict')}")
        lines.append(f"   wb={d.get('wb_pages')}p/{d.get('wb_events')}ev · pdfnav={d.get('pdf_nav')}"
                     f" · index={d.get('index')} · streams={d.get('streams') or '-'}")
        lines.append(f"   pods={d.get('pods') or '-'} · types={d.get('types') or '-'}")
        cls, av = d.get("class_sec"), d.get("av_sec")
        if cls and av is not None and av < 0.8 * cls:
            lines.append(f"   ⚠️ منبعِ ناقص: فقط {_mins(av)} صدا در {_mins(cls)} کلاس ضبط شده")
    else:
        lines.append("🔬 تحلیلِ پکیج موجود نیست (ساخته‌شده قبل از این نسخه)")
    lines.append(f"🗂 پکیج: {pkg}" if pkg else "🗂 پکیج نگه داشته نشده")
    lines.append(f"🩺 نشانه: {symptom}" if symptom else "🩺 نشانه: — (انتخاب نشده)")
    lines.append(f"────────\n{summary}")
    return "\n".join(lines)
