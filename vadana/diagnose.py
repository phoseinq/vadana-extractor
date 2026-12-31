from __future__ import annotations

import re
import struct
import zipfile
from collections import Counter

from .audio import repair_clock, stream_windows
from . import timeline as tl
from . import whiteboard as wb_mod

_TYPE_RE = re.compile(r"<type><!\[CDATA\[([^\]]*)\]\]>")

def _flv_duration(zf: zipfile.ZipFile, name: str):
    """Seconds from the FLV onMetaData header, without decoding the stream."""
    try:
        head = zf.open(name).read(4096)
    except (KeyError, OSError):
        return None
    i = head.find(b"duration")
    if i < 0 or head[i + 8:i + 9] != b"\x00":
        return None
    try:
        return struct.unpack(">d", head[i + 9:i + 17])[0]
    except struct.error:
        return None

def durations(zf: zipfile.ZipFile) -> tuple:
    """(class length, seconds of mic/camera actually recorded) from the package itself."""
    longest = av = 0.0
    windows = stream_windows(zf)
    for n in zf.namelist():
        if not n.endswith(".flv"):
            continue
        d = _flv_duration(zf, n)
        if not d:
            continue
        window = windows.get(n[:-4], 0) / 1000
        if window and d > window + 60:
            d = window
        longest = max(longest, d)
        if n.startswith("cameraVoip"):
            av += (repair_clock(zf.read(n))[2] if d < 60 else 0.0) or d
    return (longest or None), (av or None)

def diagnose(zf: zipfile.ZipFile) -> dict:
    names = zf.namelist()
    has_index = "indexstream.xml" in names
    streams = tl.parse_streams(zf.read("indexstream.xml").decode("utf-8", "replace")) if has_index else []
    pods = {}
    for n in sorted(x for x in names if re.fullmatch(r"ftcontent\d+\.xml", x)):
        xml = zf.read(n).decode("utf-8", "replace")
        pods[n] = {
            "bytes": len(xml),
            "wb_messages": xml.count("set_WB_So"),
            "shape_types": dict(Counter(_TYPE_RE.findall(xml))),
            "current_page": xml.count("CDATA[currentPage]"),
        }
    wb = wb_mod.load_from_package(zf)
    boards = wb_mod.sheets(wb)
    stream_types = Counter(s["type"] for s in streams)
    pdf_nav = len(wb_mod.load_pdf_content(zf))
    if not has_index:
        verdict, code = "no indexstream.xml (new-style package): video can't render a board", "no_index"
    elif wb.has_ink:
        verdict, code = f"whiteboard found ({len(boards)} page(s)): board renders", "wb_ok"
    elif any(p["wb_messages"] for p in pods.values()):
        verdict, code = "set_WB_So present but no shape parsed: whiteboard FORMAT differs", "wb_format"
    elif stream_types.get("screenshare"):
        verdict, code = "no whiteboard; screen-share only", "screenshare"
    elif pdf_nav:
        verdict, code = "no whiteboard; shared document only (PDF pages)", "pdf_only"
    else:
        verdict, code = "no whiteboard / screen-share / document: slideshow or audio only", "nothing"
    class_sec, av_sec = durations(zf)
    return {
        "members": len(names),
        "class_sec": class_sec,
        "av_sec": av_sec,
        "flv": sum(n.endswith(".flv") for n in names),
        "has_indexstream": has_index,
        "has_mainstream": "mainstream.xml" in names,
        "stream_types": dict(stream_types),
        "pods": pods,
        "wb_pages": len(boards),
        "wb_events": len(wb.events),
        "pdf_nav": pdf_nav,
        "verdict": verdict,
        "code": code,
    }

def summarize(zf: zipfile.ZipFile) -> dict:
    """Compact, JSON-safe subset of diagnose() to store with each build."""
    d = diagnose(zf)
    return {
        "code": d["code"],
        "verdict": d["verdict"],
        "index": d["has_indexstream"],
        "streams": d["stream_types"],
        "pods": {n: p["wb_messages"] for n, p in d["pods"].items()},
        "types": dict(sum((Counter(p["shape_types"]) for p in d["pods"].values()), Counter())),
        "wb_pages": d["wb_pages"],
        "wb_events": d["wb_events"],
        "pdf_nav": d["pdf_nav"],
        "class_sec": d["class_sec"],
        "av_sec": d["av_sec"],
    }
