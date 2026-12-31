from __future__ import annotations

import os
import re
from urllib.parse import urlparse, parse_qs, unquote_plus, quote

from .connect import ConnectClient, read_member

_DOWNLOAD_RE = re.compile(r"<downloadUrl><!\[CDATA\[([^\]]+)\]\]></downloadUrl>")

def find_shared_files(mainstream_xml: str) -> list[tuple[str, str]]:
    """Return one (source_base, filename) per distinct filename, first-seen order.

    A downloadUrl looks like:
      /system/download?download-url=/_a7/<cid>/source/&name=<urlencoded name>
    The real file is served at <source_base><name>?download=true

    Dedup is by filename, not by the raw URL: Adobe Connect emits a fresh
    downloadUrl (different content-id base / query) every time the same file is
    shown in another pod or event, so keying on the URL let the same file
    through repeatedly — which made the bot download and send it N times.
    """
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for rel in _DOWNLOAD_RE.findall(mainstream_xml):
        q = parse_qs(urlparse(rel).query)
        base = q.get("download-url", [""])[0]
        name = unquote_plus(q.get("name", ["file.pdf"])[0])
        if base.startswith("/") and name not in seen:
            seen.add(name)
            out.append((base, name))
    return out

_DESCRIPTOR_RE = re.compile(r"<documentDescriptor>(.*?)</documentDescriptor>", re.S)
_FIELD_RE = re.compile(r"<(theType|theName|registerContentUrl|originatingSco|fileSize)><!\[CDATA\[([^\]]+)\]\]>")

def find_shared_videos(mainstream_xml: str) -> list[str]:
    """Content ids of the video files the presenter played in the class. They have no
    downloadUrl and are not in the package; their own folder holds them. Played again,
    the same file gets a new id, so the source and size tell it apart."""
    out: dict = {}
    for block in _DESCRIPTOR_RE.findall(mainstream_xml):
        d = dict(_FIELD_RE.findall(block))
        cid = d.get("registerContentUrl", "").strip("/")
        if d.get("theType") == "mp4" and re.fullmatch(r"[a-z0-9]+", cid) and cid not in out.values():
            source = d.get("originatingSco")
            out.setdefault((source, d.get("fileSize")) if source else cid, cid)
    return list(out.values())

def shown_names(mainstream_xml: str) -> list[str]:
    """Names of everything the presenter put on the screen, first shown first."""
    names = (dict(_FIELD_RE.findall(b)).get("theName", "").strip()
             for b in _DESCRIPTOR_RE.findall(mainstream_xml))
    return list(dict.fromkeys(n for n in names if len(re.sub(r"[\W_]", "", os.path.splitext(n)[0])) >= 2))

def _safe_name(name: str) -> str:
    """Filename safe to join onto an output dir — strips any directory part and
    leading dots so a crafted name can't escape via path traversal (e.g. '..')."""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[:*?"<>|]', "_", name).strip().lstrip(".")
    return name or "file"

CATEGORIES = {
    "doc": {".pdf", ".ppt", ".pptx", ".doc", ".docx", ".xls", ".xlsx", ".txt"},
    "audio": {".mp3", ".wav", ".m4a", ".ogg", ".aac"},
    "video": {".mp4", ".mkv", ".mov", ".avi", ".flv", ".webm"},
    "image": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"},
}

def category_of(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    for cat, exts in CATEGORIES.items():
        if ext in exts:
            return cat
    return "other"

MAX_FILE = 1900 * 1024 * 1024

def download_slides(client: ConnectClient, rec_id: str, out_dir: str, zf=None,
                    progress=None, exts=None) -> list[str]:
    """Download every shared file of one recording into out_dir (any type, with
    its real name/extension). Returns saved paths.

    exts: optional set of lowercase extensions to keep (e.g. {".pdf"}); None = all.
    progress(done, total) is called after each item (for a progress bar)."""
    zf = zf or client.open_package(rec_id)
    try:
        xml = read_member(zf, "mainstream.xml")
    except KeyError:
        if any(n.endswith(".flv") for n in zf.namelist()):
            return []
        raise RuntimeError("mainstream.xml missing from package (unexpected layout)")

    items = find_shared_files(xml)
    if not items:
        return []

    os.makedirs(out_dir, exist_ok=True)
    total = len(items)
    saved: list[str] = []
    for i, (base, name) in enumerate(items, 1):
        ext = os.path.splitext(name)[1].lower()
        if exts is not None and ext not in exts:
            if progress:
                progress(i, total)
            continue
        path = os.path.join(out_dir, _safe_name(name))
        with client.get(f"{base}{quote(name)}?download=true", timeout=(20, 180), stream=True) as r:
            ct = r.headers.get("content-type", "").lower()
            size = 0
            if r.status_code == 200 and "text/html" not in ct:
                with open(path, "wb") as f:
                    for chunk in r.iter_content(262144):
                        size += len(chunk)
                        if size > MAX_FILE:
                            break
                        f.write(chunk)
        if 0 < size <= MAX_FILE:
            saved.append(path)
        elif os.path.exists(path):
            os.remove(path)
        if progress:
            progress(i, total)
    return saved
