from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass

_TOK = re.compile(
    r"\s*(?:(?P<p>[{}\[\],:])"
    r"|'(?P<s>(?:\\.|[^'\\])*)'"
    r'|"(?P<d>(?:\\.|[^"\\])*)"'
    r"|(?P<n>-?\d*\.?\d+(?:[eE][-+]?\d+)?)(?![\w.])"
    r"|(?P<w>[\w$]+))",
    re.S,
)

def parse_js_object(text: str, start: int = 0):
    """Parse one JavaScript object/array literal as pure data (nothing runs).

    Handles bare keys, single/double quotes, numbers, nesting and trailing
    commas — the shape Adobe Presenter emits in ``Project.js``. Raises
    ``ValueError`` on anything it can't tokenise."""
    stack: list = []
    key = None
    cur = None

    def put(v):
        nonlocal key
        if isinstance(cur, list):
            cur.append(v)
        elif key is None:
            key = v
        else:
            cur[str(key)] = v
            key = None

    i = start
    while True:
        m = _TOK.match(text, i)
        if not m:
            raise ValueError(f"bad token at {i}: {text[i:i + 40]!r}")
        i = m.end()
        p = m["p"]
        if p in ("{", "["):
            box: object = {} if p == "{" else []
            if cur is not None:
                put(box)
            stack.append((cur, key))
            cur, key = box, None
        elif p in ("}", "]"):
            done = cur
            if not stack:
                raise ValueError("unbalanced close")
            cur, key = stack.pop()
            if cur is None:
                return done
        elif p:
            continue
        elif m["s"] is not None:
            put(m["s"])
        elif m["d"] is not None:
            put(m["d"])
        elif m["n"] is not None:
            put(float(m["n"]) if ("." in m["n"] or "e" in m["n"].lower()) else int(m["n"]))
        else:
            put(m["w"])

_DOC_RE = re.compile(r"<documentDescriptor>(.*?)</documentDescriptor>", re.S)
_FIELD_RE = re.compile(r"<(\w+)><!\[CDATA\[(.*?)\]\]>", re.S)
_VIEWER_CID = re.compile(r"/_a\d+/(\w+)/[^<>]*viewer\.swf")

@dataclass
class Presentation:
    cid: str
    name: str
    time_ms: int

def find_presentations(index_xml: str) -> list[Presentation]:
    """Every distinct Presenter/PowerPoint shown in the class, first-seen order.

    A presentation document plays through ``viewer.swf``; its playback copy sits
    at ``/_a7/<cid>/default/``. Deduped by cid (Connect re-announces the same
    document whenever it is re-shown)."""
    out: list[Presentation] = []
    seen: set[str] = set()
    for i, block in enumerate(_DOC_RE.findall(index_xml)):
        f = dict(_FIELD_RE.findall(block))
        url = f.get("theUrl") or f.get("playbackFileName") or ""
        if "viewer.swf" not in url:
            continue
        m = _VIEWER_CID.search(url)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        try:
            t = int(f.get("time") or f.get("startTime") or 0)
        except ValueError:
            t = 0
        out.append(Presentation(cid=m.group(1), name=(f.get("theName") or "").strip() or "presentation", time_ms=t))
    return out

def presentations_in_package(zf: zipfile.ZipFile) -> list[Presentation]:
    try:
        xml = zf.read("indexstream.xml").decode("utf-8", "replace")
    except KeyError:
        return []
    return find_presentations(xml)

_RES = "resources/ha/"

def _layers(obj: dict):
    """Yield (fill, bbox, image_map) for every drawable in one slide/master."""
    imgs = {p["ca"]: p["ip_"] for p in (obj.get("pxi_") or []) if isinstance(p, dict) and "ca" in p}
    groups = (["bg_"] if "bg_" in obj else []) + [a["ba"] for a in (obj.get("az") or []) if isinstance(a, dict) and "ba" in a]
    for g in groups:
        grp = obj.get(g)
        if not isinstance(grp, dict):
            continue
        for shape_key in grp.get("ax") or []:
            shape = obj.get(shape_key)
            if not isinstance(shape, dict):
                continue
            box = shape.get("bw")
            for fill in shape.get("bk") or []:
                if isinstance(fill, dict) and box:
                    yield fill, box, imgs

def _is_login(b: bytes) -> bool:
    return b"breeze_login" in b[:4096] or b"loginPage" in b[:4096] or b"Connect Central Login" in b[:4096]

def _is_project(b: bytes) -> bool:
    """False for a login page or Connect's 404 page (HTML, not the project script)."""
    return not b.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<") and b"{" in b[:4000]

def access(client, cid: str) -> str:
    """Can the playback copy be read now? "ok", "login" (needs a live session) or "gone"."""
    body = client.get(f"/{cid}/default/data/html/Project.js", timeout=30).content
    if _is_project(body):
        return "ok"
    return "login" if _is_login(body) else "gone"

def render_slides(client, cid: str, scale: float = 2.0, fetch=None, workers: int = 8):
    """Paint every slide of one presentation to a list of PIL images.

    client: a vadana ConnectClient (carries host + session + proxy).
    fetch:  optional callable(done, total) progress hook.
    workers: parallel image downloads (the pictures are many and small).
    Returns [] if the playback copy is gone or needs a login we don't have."""
    from concurrent.futures import ThreadPoolExecutor

    from PIL import Image

    base = f"/{cid}/default/data/"

    def get(path: str) -> bytes:
        return client.get(base + path, timeout=90).content

    proj = get("html/Project.js")
    if not _is_project(proj):
        return []
    text = proj.decode("utf-8", "replace")
    data = parse_js_object(text, text.index("{"))
    if not isinstance(data, dict):
        return []
    viewer = get("viewer.xml").decode("utf-8", "replace")
    order = re.findall(r'<slide id="(\d+)"', viewer)
    dim = re.search(r'width="(\d+)" height="(\d+)"', viewer)
    pw, ph = (int(dim.group(1)), int(dim.group(2))) if dim else (1040, 720)

    wanted = sorted({p["ip_"] for o in data.values() if isinstance(o, dict)
                     for p in (o.get("pxi_") or []) if isinstance(p, dict) and "ip_" in p})
    cache: dict[str, bytes | None] = {}
    total = len(wanted) + len(order)

    def _one(name: str):
        b = get(_RES + name)
        return name, (b if b[:2] in (b"\x89P", b"\xff\xd8") else None)

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for name, body in pool.map(_one, wanted):
            cache[name] = body
            done += 1
            if fetch:
                fetch(done, total)

    def paint(sid: str):
        obj = data.get("dy" + sid)
        if not isinstance(obj, dict):
            return None
        w = int(obj.get("de", pw) * scale)
        h = int(obj.get("df", ph) * scale)
        page = Image.new("RGB", (max(1, w), max(1, h)), "white")
        for src in (data.get(obj.get("dj")), obj):
            if not isinstance(src, dict):
                continue
            for fill, box, imgs in _layers(src):
                try:
                    kind = fill.get("bl")
                    if kind == 1 and "bf" in fill:
                        col = tuple(int(float(x)) for x in fill["bf"].split(",")[:3])
                        page.paste(col, [int(round(v * scale)) for v in box])
                    elif kind == 3 and fill.get("ca") in imgs and cache.get(imgs[fill["ca"]]):
                        g = Image.open(io.BytesIO(cache[imgs[fill["ca"]]])).convert("RGBA")
                        sx, sy, _r1, _r2, x, y = fill["cb"]
                        g = g.resize((max(1, round(g.width * sx * scale)), max(1, round(g.height * sy * scale)))).convert("RGBA")
                        page.paste(g, (round(x * scale), round(y * scale)), g)
                except Exception:
                    continue
        return page

    slides = []
    for n, sid in enumerate(order, 1):
        pg = paint(sid)
        if pg is not None:
            slides.append(pg)
        if fetch:
            fetch(len(wanted) + n, total)
    return slides

def render_all(client, zf: zipfile.ZipFile, scale: float = 2.0, fetch=None):
    """All presentations of a class, concatenated in the order they were shown.

    Returns (slides, names). ``names`` lists the file name of each presentation
    that yielded slides (for the caption)."""
    slides = []
    names: list[str] = []
    for pres in presentations_in_package(zf):
        got = render_slides(client, pres.cid, scale, fetch)
        if got:
            slides.extend(got)
            names.append(pres.name)
    return slides, names

def save_pptx(slides, path: str) -> str:
    """Write the slides to a .pptx, one full-slide picture per slide."""
    from pptx import Presentation as _Pptx
    from pptx.util import Emu

    if not slides:
        raise ValueError("no slides to write")
    w, h = slides[0].size
    prs = _Pptx()
    prs.slide_width = Emu(int(w * 9525))
    prs.slide_height = Emu(int(h * 9525))
    blank = prs.slide_layouts[6]
    for img in slides:
        slide = prs.slides.add_slide(blank)
        bio = io.BytesIO()
        img.convert("RGB").save(bio, "JPEG", quality=82)
        bio.seek(0)
        slide.shapes.add_picture(bio, 0, 0, width=prs.slide_width, height=prs.slide_height)
    prs.save(path)
    return path

def save_pdf(slides, path: str) -> str:
    """Write the slides to a PDF, one picture per page."""
    import pymupdf

    if not slides:
        raise ValueError("no slides to write")
    doc = pymupdf.open()
    for img in slides:
        bio = io.BytesIO()
        img.convert("RGB").save(bio, "JPEG", quality=82)
        page = doc.new_page(width=img.width, height=img.height)
        page.insert_image(pymupdf.Rect(0, 0, img.width, img.height), stream=bio.getvalue())
    doc.save(path, deflate=True)
    doc.close()
    return path
