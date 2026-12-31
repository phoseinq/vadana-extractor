from __future__ import annotations

import io
import logging
import re
import html
import math
import zipfile
from dataclasses import dataclass, field

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat

from .ink import refine

NATIVE_W, NATIVE_H = 800, 600
SMALL_DOCS = ((362.8, 272.1), (453.5, 255.1))
LARGE_DOCS = ((960, 540), (841.9, 595.3), (595.3, 841.9), (612, 792), (1280, 720))
STROKE_WIDTH_MUL = 1.0
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
    r"C:\Windows\Fonts\consola.ttf",
    r"C:\Windows\Fonts\arial.ttf",
)

_MSG_RE = re.compile(r'<Message time="(\d+)"[^>]*>(.*?)</Message>', re.S)
_CHANGE_RE = re.compile(
    r"<code><!\[CDATA\[([a-z]+)\]\]></code>\s*"
    r"<name><!\[CDATA\[(\d+)\]\]></name>\s*"
    r"<newValue>(.*?)</newValue>",
    re.S,
)
_PAGE_RE = re.compile(r"<String><!\[CDATA\[set_WB_So_(\d+)\]\]>")
_PT_RE = re.compile(r"<x><!\[CDATA\[([^\]]*)\]\]></x>\s*<y><!\[CDATA\[([^\]]*)\]\]></y>")
_CURPAGE_RE = re.compile(r"<name><!\[CDATA\[currentPage\]\]></name>\s*<newValue><!\[CDATA\[(\d+)\]\]></newValue>")
_TPGNUM_RE = re.compile(r"tPgNum-(\d+)")
_REG_RE = re.compile(r"<soName><!\[CDATA\[[^\]]*?/(\d+)_(WB|pdfContent)\w*\]\]>")
_PTR_CHANGE_RE = re.compile(r"<name><!\[CDATA\[([^\]]+)\]\]></name>\s*<newValue><!\[CDATA\[([^\]]*)\]\]>")

@dataclass
class Shape:
    kind: str
    depth: int
    t: int
    pts: list = field(default_factory=list)
    color: tuple = (0, 0, 0)
    width: int = 2
    x: float = 0.0
    y: float = 0.0
    lines: list = field(default_factory=list)
    size: int = 21
    fill: tuple | None = None

@dataclass
class Whiteboard:
    final: dict
    events: list
    nav: list = field(default_factory=list)
    canvas: dict = field(default_factory=dict)
    docs: set = field(default_factory=set)
    shown: list = field(default_factory=list)

    def size(self, page) -> tuple[float, float]:
        key = page[0] if isinstance(page, tuple) else page
        return self.canvas.get(key, (NATIVE_W, NATIVE_H))

    def board_at(self, t_ms: int) -> int:
        """Board on screen at t_ms. A document opened just before its annotation layer
        counts as that layer, so the page and the strokes on it share one key."""
        i = max((i for i, (t, _) in enumerate(self.shown) if t <= t_ms), default=0)
        if not self.shown:
            return 0
        after = self.shown[i + 1][1] if i + 1 < len(self.shown) else None
        annotated = {p[0] for p in self.final}
        cur = self.shown[i][1]
        return after if cur not in annotated and after in annotated and after in self.docs else cur

    def add_document_nav(self, pdf_nav) -> None:
        """Merge the shared document's page flips into nav: they are denser than the
        board's own list and start before the first stroke."""
        flips = [(t, (self.board_at(t), p)) for t, p in pdf_nav]
        self.nav = sorted(self.nav + [f for f in flips if f[1][0] in self.docs], key=lambda e: e[0])
        if self.nav and self.nav[0][0] > 0:
            self.nav.insert(0, (0, self.nav[0][1]))

    @property
    def pages(self) -> list[int]:
        return sorted(p for p, shapes in self.final.items() if shapes)

    @property
    def has_ink(self) -> bool:
        """Anything drawn at any time, also when the board was wiped before the end."""
        return any(s is not None for _, _, _, s in self.events)

    @property
    def duration_ms(self) -> int:
        return max((t for t, *_ in self.events), default=0)

def _num(text: str, tag: str, default: float = 0.0) -> float:
    m = re.search(r"<" + tag + r"><!\[CDATA\[([^\]]*)\]\]></" + tag + r">", text)
    try:
        return float(m.group(1)) if m else default
    except ValueError:
        return default

def _color(dec) -> tuple:
    try:
        c = int(float(dec))
    except (TypeError, ValueError):
        return (0, 0, 0)
    return ((c >> 16) & 255, (c >> 8) & 255, c & 255)

def _figure(kind: str, nv: str, s: Shape, w: float, h: float) -> Shape:
    """A line, rectangle or ellipse as a plain outline, so it scales and draws like ink."""
    def at(fx, fy):
        return (s.x + fx * w, s.y + fy * h)

    s.width = max(1, min(30, int(_num(nv, "strokeWeight", 2))))
    s.color = _color(_num(nv, "strokeCol"))
    if kind == "line":
        base = at(_num(nv, "basePercentX"), _num(nv, "basePercentY"))
        head = at(_num(nv, "headPercentX", 1), _num(nv, "headPercentY", 1))
        s.pts = [base, head]
        if re.search(r"<arrows><!\[CDATA\[>", nv):
            back = math.atan2(base[1] - head[1], base[0] - head[0])
            for turn in (0.45, -0.45):
                s.pts += [(head[0] + 10 * math.cos(back + turn), head[1] + 10 * math.sin(back + turn)), head]
        return s
    if kind == "rectangle":
        s.pts = [at(0, 0), at(1, 0), at(1, 1), at(0, 1), at(0, 0)]
    else:
        turn = [2 * math.pi * i / 72 for i in range(73)]
        s.pts = [at(0.5 + 0.5 * math.cos(a), 0.5 + 0.5 * math.sin(a)) for a in turn]
    fill = _num(nv, "fillCol", -1)
    if 0 <= fill <= 0xFFFFFF:
        s.fill = _color(fill)
    return s

def _parse_shape(nv: str, t: int) -> Shape | None:
    tm = re.search(r"<type><!\[CDATA\[([^\]]*)\]\]>", nv)
    if not tm:
        return None
    kind = tm.group(1)
    no_pts = re.sub(r"<pts>.*?</pts>", "", nv, flags=re.S)
    bx, by = _num(no_pts, "x"), _num(no_pts, "y")
    bw, bh = _num(no_pts, "width"), _num(no_pts, "height")
    depth = int(_num(nv, "depth"))

    if kind in ("line", "rectangle", "ellipse"):
        return _figure(kind, nv, Shape("figure", depth, t, x=bx, y=by), bw, bh)
    if kind in ("pencil", "pen", "newpencil"):
        block = re.search(r"<pts>(.*?)</pts>", nv, re.S)
        rel = _PT_RE.findall(block.group(1)) if block else []
        pts = [(bx + float(rx) * bw, by + float(ry) * bh) for rx, ry in rel]
        sc = re.search(r"<strokeCol><!\[CDATA\[([^\]]*)\]\]>", nv)
        return Shape("pencil", depth, t, pts=pts,
                     color=_color(sc.group(1)) if sc else (0, 0, 0),
                     width=max(1, min(30, int(_num(nv, "strokeWeight", 2) * 1))))
    raw_m = (re.search(r"<htmlText><!\[CDATA\[(.*?)\]\]></htmlText>", nv, re.S)
             or re.search(r"<text><!\[CDATA\[(.*?)\]\]></text>", nv, re.S))
    raw = raw_m.group(1) if raw_m else ""
    lines = [html.unescape(re.sub(r"<[^>]+>", "", ln)).rstrip()
             for ln in re.split(r"</TEXTFORMAT>|</P>", raw)
             if re.sub(r"<[^>]+>", "", ln).strip()]
    cm = re.search(r'COLOR="#([0-9A-Fa-f]{6})"', raw)
    szm = re.search(r'SIZE="(\d+)"', raw)
    return Shape("text", depth, t, x=bx, y=by, lines=lines,
                 color=tuple(int(cm.group(1)[i:i + 2], 16) for i in (0, 2, 4)) if cm else (0, 0, 0),
                 size=int(szm.group(1)) if szm else 21)

def _merge(parts) -> Whiteboard:
    out = Whiteboard(final={}, events=[])
    for wb in parts:
        out.final.update({p: s for p, s in wb.final.items() if s})
        out.events += wb.events
        out.nav += wb.nav
        out.docs |= wb.docs
        out.shown += wb.shown
    for seq in (out.events, out.nav, out.shown):
        seq.sort(key=lambda e: e[0])
    return out

def parse_boards(ftcontent_xml: str, pod: int = 0) -> Whiteboard:
    """Like parse(), but pages are (board id, page). One pod shows several boards and
    documents in turn and each numbers its pages from 0; the soName of the latest
    registration says which one the messages belong to."""
    final: dict = {}
    events: list = []
    nav: list = []
    shown: list = []
    docs: set = set()
    board, pdf = pod * 1000, None
    for t_str, body in _MSG_RE.findall(ftcontent_xml):
        t = int(t_str)
        if "__registerSo__" in body:
            reg = _REG_RE.search(body)
            if not reg:
                continue
            ident = pod * 1000 + int(reg.group(1))
            if reg.group(2) == "pdfContent":
                pdf = ident
                shown.append((t, ident))
                docs.add(ident)
            else:
                if ident != board:
                    if pdf is not None:
                        docs.add(ident)
                    pdf = None
                board = ident
                if not shown or shown[-1][1] != ident:
                    shown.append((t, ident))
            continue
        cp = _CURPAGE_RE.search(body)
        if cp:
            nav.append((t, (board, int(cp.group(1)))))
        pg = _PAGE_RE.search(body)
        if not pg:
            continue
        page = (board, int(pg.group(1)))
        shapes = final.setdefault(page, {})
        for code, sid, nv in _CHANGE_RE.findall(body):
            if code == "delete":
                shapes.pop(sid, None)
                events.append((t, page, sid, None))
            elif "<type>" in nv:
                shape = _parse_shape(nv, t)
                if shape:
                    shapes[sid] = shape
                    events.append((t, page, sid, shape))
    return Whiteboard(final=final, events=events, nav=nav, docs=docs, shown=shown)

def extents(wb: Whiteboard) -> dict:
    """Board id -> the largest x and y any stroke reaches, in stored units."""
    out: dict = {}
    for _, (board, _), _, s in wb.events:
        if s and s.pts:
            x, y = out.get(board, (0.0, 0.0))
            out[board] = (max(x, max(p[0] for p in s.pts)), max(y, max(p[1] for p in s.pts)))
    return out

def _fits(ext, size, slack: float = 1.02) -> bool:
    return ext[0] <= size[0] * slack and ext[1] <= size[1] * slack

def guess_page_size(ext, is_doc: bool) -> tuple[float, float]:
    """Page size a board was written on, judged by how far its strokes reach."""
    if _fits(ext, (NATIVE_W, NATIVE_H), 1.01):
        if is_doc:
            for size in SMALL_DOCS:
                if _fits(ext, size) and max(ext[0] / size[0], ext[1] / size[1]) > 0.75:
                    return size
        return (NATIVE_W, NATIVE_H)
    for size in LARGE_DOCS:
        if _fits(ext, size):
            return size
    return (max(ext[0] * 1.02, NATIVE_W), max(ext[1] * 1.02, NATIVE_H))

def fit_canvas(wb: Whiteboard, sizes: dict | None = None) -> Whiteboard:
    """Scale every board so its page is NATIVE_H high. sizes: board id -> known page size."""
    known, ext = sizes or {}, extents(wb)
    scale = {}
    for board in {p[0] for p in wb.final} | {p[0] for _, p in wb.nav} | set(known):
        w, h = known.get(board) or guess_page_size(ext.get(board, (0, 0)), board in wb.docs)
        scale[board] = NATIVE_H / h
        wb.canvas[board] = (w * NATIVE_H / h, NATIVE_H)
    for _, (board, _), _, s in wb.events:
        if s is None:
            continue
        k = scale.get(board, 1.0)
        s.pts = [(x * k, y * k) for x, y in (refine(s.pts) if s.kind == "pencil" else s.pts)]
        s.x, s.y, s.size, s.width = s.x * k, s.y * k, s.size * k, s.width * k
    return wb

def parse(ftcontent_xml: str) -> Whiteboard:
    final: dict = {}
    events: list = []
    nav: list = []
    for t_str, body in _MSG_RE.findall(ftcontent_xml):
        cp = _CURPAGE_RE.search(body)
        if cp:
            nav.append((int(t_str), int(cp.group(1))))
        pg = _PAGE_RE.search(body)
        if not pg:
            continue
        t = int(t_str)
        page = int(pg.group(1))
        final.setdefault(page, {})
        for code, sid, nv in _CHANGE_RE.findall(body):
            if code == "delete":
                final[page].pop(sid, None)
                events.append((t, page, sid, None))
                continue
            if "<type>" not in nv:
                continue
            shape = _parse_shape(nv, t)
            if shape:
                final[page][sid] = shape
                events.append((t, page, sid, shape))
    return Whiteboard(final=final, events=events, nav=nav)

def _font(size: int) -> ImageFont.FreeTypeFont:
    for p in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(p, max(8, size))
        except OSError:
            continue
    return ImageFont.load_default()

def _clamp(v: float, hi: int, scale: int):
    """Pixel position; off-page points stay off-page so the canvas crops them cleanly."""
    if not math.isfinite(v):
        return None
    return int(max(-hi, min(2 * hi, v * scale)))

def _smooth(pts, steps: int = 6):
    """Catmull-Rom spline through pts -> a denser, smoother polyline so sparse
    handwriting samples read as curves instead of straight angular segments."""
    if len(pts) < 3:
        return pts
    out = [pts[0]]
    for i in range(len(pts) - 1):
        p0 = pts[i - 1] if i else pts[0]
        p1, p2 = pts[i], pts[i + 1]
        p3 = pts[i + 2] if i + 2 < len(pts) else pts[-1]
        for j in range(1, steps + 1):
            t = j / steps
            t2, t3 = t * t, t * t * t
            x = 0.5 * (2*p1[0] + (p2[0]-p0[0])*t + (2*p0[0]-5*p1[0]+4*p2[0]-p3[0])*t2 + (3*p1[0]-p0[0]-3*p2[0]+p3[0])*t3)
            y = 0.5 * (2*p1[1] + (p2[1]-p0[1])*t + (2*p0[1]-5*p1[1]+4*p2[1]-p3[1])*t2 + (3*p1[1]-p0[1]-3*p2[1]+p3[1])*t3)
            out.append((round(x), round(y)))
    return out

def draw_shape(dr: ImageDraw.ImageDraw, s: Shape, scale: int, W: int, H: int) -> None:
    """Draw a single shape onto an existing canvas (used by both still and video)."""
    if s.kind in ("pencil", "figure") and s.pts:
        pts = []
        for nx, ny in s.pts:
            cx, cy = _clamp(nx, W, scale), _clamp(ny, H, scale)
            if cx is None or cy is None:
                continue
            if not pts or pts[-1] != (cx, cy):
                pts.append((cx, cy))
        w = max(2, int(round(s.width * scale * STROKE_WIDTH_MUL)))
        r = max(1, w // 2)
        if s.fill is not None and len(pts) > 2:
            dr.polygon(pts, fill=s.fill)
        if len(pts) == 1:
            x, y = pts[0]
            dr.ellipse([x - r, y - r, x + r, y + r], fill=s.color)
        else:
            dr.line(_smooth(pts) if s.kind == "pencil" else pts, fill=s.color, width=w, joint="curve")
            for x, y in (pts[0], pts[-1]):
                dr.ellipse([x - r, y - r, x + r, y + r], fill=s.color)
    elif s.kind == "text":
        x0, y0 = _clamp(s.x, W, scale), _clamp(s.y, H, scale)
        if x0 is None or y0 is None:
            return
        fnt = _font(int(s.size * scale * 1.05))
        lh = int(s.size * scale * 1.3)
        y = y0
        for ln in s.lines:
            try:
                dr.text((x0, y), ln, fill=s.color, font=fnt)
            except Exception:
                pass
            y += lh

def render_page(shapes, scale: int = 2, label: str | None = None, ss: int = 2,
                bg: Image.Image | None = None, size=(NATIVE_W, NATIVE_H)) -> Image.Image:
    """Render one page. Supersampled (ss x) then downscaled -> anti-aliased strokes.
    bg: the shared-PDF page image to draw the strokes over (the professor annotated
    it); None -> a white board."""
    W, H = round(size[0] * scale), round(size[1] * scale)
    if bg is not None:
        im = bg.convert("RGB").resize((W * ss, H * ss), Image.LANCZOS)
    else:
        im = Image.new("RGB", (W * ss, H * ss), "white")
    dr = ImageDraw.Draw(im)
    for s in sorted(shapes, key=lambda s: s.depth):
        draw_shape(dr, s, scale * ss, W * ss, H * ss)
    if ss != 1:
        im = im.resize((W, H), Image.LANCZOS)
    if label:
        ImageDraw.Draw(im).text((8, 8), label, fill=(210, 210, 210), font=_font(20))
    return im

WIPE_STROKES = 15
WIPE_GAP_MS = 10_000

def _ink_key(s: Shape):
    ends = (s.pts[0], s.pts[-1]) if s.pts else ((s.x, s.y),)
    return (s.kind, len(s.pts), tuple(s.lines), tuple((round(x), round(y)) for x, y in ends))

def sheets(wb: Whiteboard) -> list[tuple]:
    """[(page key, shapes)] for a printout: every page as it ended, plus the state of a
    page just before the professor wiped it to write something new. Connect also deletes
    and re-sends strokes on page flips, so a state only counts when it holds ink that no
    later sheet of that page shows."""
    live: dict = {}
    before: dict = {}
    last_cut: dict = {}
    for t, page, sid, shape in wb.events:
        now = live.setdefault(page, {})
        if shape is not None:
            now[sid] = shape
        elif sid in now:
            if t - last_cut.get(page, -WIPE_GAP_MS - 1) > WIPE_GAP_MS:
                before.setdefault(page, []).append(list(now.values()))
            last_cut[page] = t
            del now[sid]
    out = []
    for page in sorted(set(wb.pages) | set(before)):
        final = list(wb.final.get(page, {}).values())
        kept = [final] if final else []
        known = {_ink_key(s) for s in final}
        for state in reversed(before.get(page, [])):
            keys = {_ink_key(s) for s in state}
            if len(keys - known) >= WIPE_STROKES:
                kept.append(state)
                known |= keys
        out += [(page, shapes) for shapes in reversed(kept)]
    return out

def iter_final_pages(wb: Whiteboard, scale: int = 2, backgrounds=None, ss: int = 2):
    """Final pages one at a time: a single page can take 50 MB."""
    backgrounds = {} if backgrounds is None else backgrounds
    return (render_page(shapes, scale, f"page {i + 1}", ss=ss, bg=backgrounds.get(p),
                        size=wb.size(p))
            for i, (p, shapes) in enumerate(sheets(wb)))

def render_final_pages(wb: Whiteboard, scale: int = 2, backgrounds=None, ss: int = 2) -> list[Image.Image]:
    return list(iter_final_pages(wb, scale, backgrounds, ss))

def pdf_backgrounds(pdf_paths, page_keys) -> dict:
    """Map whiteboard page keys 1:1 onto the pages of whichever shared PDF has the
    same page count (the document the professor annotated). {} if none matches, so
    the caller falls back to a white board.

    ponytail: 1:1 page-count match only. A lecture that flips between several PDFs
    or annotates a subset would need the share-pod page-change events — add that if
    it actually comes up."""
    if not pdf_paths or not page_keys:
        return {}
    try:
        import fitz
    except ImportError:
        return {}
    def _render(doc, i):
        pix = doc[i].get_pixmap(matrix=fitz.Matrix(2, 2))
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    nums = [k[1] if isinstance(k, tuple) else k for k in page_keys]
    for p in pdf_paths:
        try:
            doc = fitz.open(p)
        except Exception:
            continue
        try:
            n = doc.page_count
            if all(0 <= num < n for num in nums):
                return {key: _render(doc, num) for key, num in zip(page_keys, nums)}
            if n == len(page_keys):
                return {key: _render(doc, i) for i, key in enumerate(page_keys)}
        finally:
            doc.close()
    return {}

class DocumentPages:
    """{(board, page): PDF page image}, rendered on request so a long document does not
    sit in memory. Rendered at the height the video needs, so its text stays sharp."""

    def __init__(self, height: int = NATIVE_H * 4):
        self.docs: dict = {}
        self.height = height

    def __len__(self):
        return len(self.docs)

    def get(self, key, default=None):
        doc = self.docs.get(key[0])
        if doc is None or not 0 <= key[1] < doc.page_count:
            return default
        import fitz
        page = doc[key[1]]
        zoom = self.height / page.rect.height
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

def attach_documents(wb: Whiteboard, pdf_paths, extra_pages=()) -> DocumentPages:
    """Find the shared PDF behind each annotated board, scale the strokes to its real page
    size, and return the page images. Boards with no matching PDF stay white.

    ponytail: several PDFs can fit one board (same slide size, enough pages); the one with
    the fewest spare pages wins. Matching by file name would need the share-pod metadata."""
    ext, sizes, backgrounds = extents(wb), {}, DocumentPages()
    keys = {page for page, _ in sheets(wb)} | set(extra_pages)
    try:
        import fitz
    except ImportError:
        pdf_paths = None
    docs = []
    for path in dict.fromkeys(pdf_paths or []):
        try:
            docs.append(fitz.open(path))
        except Exception:
            continue
    for board in {b for b, _ in keys} & wb.docs:
        nums = sorted(n for b, n in keys if b == board)
        fits = [d for d in docs if nums[-1] < d.page_count
                and _fits(ext.get(board, (0, 0)), (d[nums[-1]].rect.width, d[nums[-1]].rect.height))]
        if not fits:
            continue
        doc = min(fits, key=lambda d: d.page_count)
        rect = doc[nums[-1]].rect
        sizes[board] = (rect.width, rect.height)
        backgrounds.docs[board] = doc
    fit_canvas(wb, sizes)
    return backgrounds

def save_pdf(images, path: str) -> None:
    """PDF without relying on Pillow's JPEG codec (uses img2pdf over PNG bytes)."""
    import img2pdf
    png_bytes = []
    for im in images:
        buf = io.BytesIO()
        im.save(buf, "PNG")
        png_bytes.append(buf.getvalue())
    with open(path, "wb") as f:
        f.write(img2pdf.convert(png_bytes))

def load_from_package(zf: zipfile.ZipFile, fit: bool = True) -> Whiteboard:
    """Scan every ftcontent<N>.xml pod and merge their whiteboard content — a
    recording's whiteboard may live in ftcontent3 (not ftcontent1). fit=False keeps the
    stored units, for attach_documents() to scale once the PDFs are known."""
    fts = sorted(n for n in zf.namelist() if re.fullmatch(r"ftcontent\d+\.xml", n))
    parts = []
    for pod, name in enumerate(fts):
        xml = zf.read(name).decode("utf-8", "replace")
        if "set_WB_So" in xml:
            parts.append(parse_boards(xml, pod))
    wb = _merge(parts)
    return fit_canvas(wb) if fit else wb

def load_pdf_content(zf: zipfile.ZipFile) -> list[tuple[int, int]]:
    """Page-show timeline for an Adobe "Share PDF" pod (setPdfContentSo events):
    [(time_ms, page_index0), ...] — the 0-based PDF page anchored at the top of the
    viewport (`tPgNum`) over time. Empty if the recording has no shared-PDF pod.
    Lets the video show a shared document, not just whiteboard/screen-share."""
    nav: list[tuple[int, int]] = []
    for name in sorted(n for n in zf.namelist() if re.fullmatch(r"ftcontent\d+\.xml", n)):
        xml = zf.read(name).decode("utf-8", "replace")
        if "pdfContent" not in xml:
            continue
        for t_str, body in _MSG_RE.findall(xml):
            m = _TPGNUM_RE.search(body)
            if m:
                nav.append((int(t_str), int(m.group(1))))
    nav.sort()
    return nav

def load_pointer(zf: zipfile.ZipFile) -> list[tuple[int, float, float, bool]]:
    """Laser-pointer track for a Share pod (setPointerSo): [(time_ms, x, y, visible)]
    with x,y as 0-100 percent of the shared page. The presenter's pointer, rendered
    as a moving dot over the document."""
    out: list[tuple[int, float, float, bool]] = []
    x = y = 50.0
    vis = False
    for name in sorted(n for n in zf.namelist() if re.fullmatch(r"ftcontent\d+\.xml", n)):
        xml = zf.read(name).decode("utf-8", "replace")
        if "setPointerSo" not in xml:
            continue
        for t_str, body in _MSG_RE.findall(xml):
            if "setPointerSo" not in body:
                continue
            touched = False
            for nm, nv in _PTR_CHANGE_RE.findall(body):
                try:
                    if nm == "x" and nv:
                        x, touched = float(nv), True
                    elif nm == "y" and nv:
                        y, touched = float(nv), True
                    elif nm == "visible":
                        vis, touched = (nv == "true"), True
                except ValueError:
                    pass
            if touched:
                out.append((int(t_str), x, y, vis))
    out.sort()
    return out

_CURSOR_RE = re.compile(r"<(x|y)><!\[CDATA\[([\d.-]+)\]\]></\1>")
CURSOR_REST_MS = 20_000

def load_cursor(zf: zipfile.ZipFile) -> list[tuple[int, float, float, bool]]:
    """Pointer track of the screen shares: [(time_ms, x, y, visible)] in pixels of the
    shared picture. Connect keeps the pointer out of the picture and sends it on its
    own, twice a second while it moves and every 10 s while it rests."""
    seen: list[tuple[int, float, float]] = []
    for name in sorted(n for n in zf.namelist() if re.fullmatch(r"ftcontent\d+\.xml", n)):
        xml = zf.read(name).decode("utf-8", "replace")
        if "handleRecordingCursorDataMessage" not in xml:
            continue
        for t_str, body in _MSG_RE.findall(xml):
            if "handleRecordingCursorDataMessage" in body:
                at = dict(_CURSOR_RE.findall(body))
                if "x" in at and "y" in at:
                    seen.append((int(t_str), float(at["x"]), float(at["y"])))
    seen.sort(key=lambda e: e[0])
    out: list[tuple[int, float, float, bool]] = []
    for t, x, y in seen:
        if out and (out[-1][1], out[-1][2]) == (x, y):
            continue
        if out and t - out[-1][0] > CURSOR_REST_MS:
            out.append((out[-1][0] + CURSOR_REST_MS, out[-1][1], out[-1][2], False))
        out.append((t, x, y, (x, y) != (0.0, 0.0)))
    if out:
        out.append((out[-1][0] + CURSOR_REST_MS, out[-1][1], out[-1][2], False))
    return out

FOOTER = 16

def clock(ms) -> str:
    s = max(0, int(ms // 1000))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"

def _first_drawn(wb: Whiteboard) -> dict:
    """(page, ink key) -> when it was first drawn; Connect re-sends old ink later on."""
    first: dict = {}
    for t, page, _, s in wb.events:
        if s is not None:
            first.setdefault((page, _ink_key(s)), t)
    return first

def _place_document(page, rect, doc, number: int) -> None:
    """Put a PDF page under the ink, as vectors when that really works. Some lecture PDFs
    are damaged: copying them raises, or silently leaves the page empty."""
    import fitz
    small = fitz.Matrix(0.25, 0.25)
    try:
        page.show_pdf_page(rect, doc, number)
        src = doc[number]
        want = src.get_pixmap(matrix=small, alpha=False)
        got = page.get_pixmap(matrix=fitz.Matrix(want.width / rect.width, want.height / rect.height),
                              clip=rect, alpha=False)
        a = Image.frombytes("RGB", (want.width, want.height), want.samples).convert("L")
        b = Image.frombytes("RGB", (got.width, got.height), got.samples).convert("L").resize(a.size)
        ink = 255 - ImageStat.Stat(a).mean[0]
        if ImageStat.Stat(ImageChops.difference(a, b)).mean[0] <= 0.25 * ink + 0.05:
            return
    except Exception:
        pass
    pix = doc[number].get_pixmap(dpi=200, alpha=False)
    page.draw_rect(rect, color=None, fill=(1, 1, 1))
    page.insert_image(rect, stream=pix.tobytes("jpeg", jpg_quality=88))

def _ink_vectors(page, s: Shape) -> None:
    import fitz
    color = tuple(v / 255 for v in s.color)
    if s.kind == "text":
        text = "<br>".join(html.escape(ln) for ln in s.lines)
        if text:
            box = fitz.Rect(s.x, s.y, page.rect.width, s.y + s.size * 1.5 * len(s.lines) + s.size)
            page.insert_htmlbox(box, f'<div style="font-size:{s.size}px;color:rgb{s.color}">{text}</div>')
        return
    pts = []
    for x, y in s.pts:
        if math.isfinite(x) and math.isfinite(y) and (not pts or pts[-1] != (x, y)):
            pts.append((x, y))
    pts = [fitz.Point(*p) for p in pts]
    if not pts:
        return
    shape = page.new_shape()
    if len(pts) == 1:
        shape.draw_circle(pts[0], s.width / 2)
        shape.finish(color=None, fill=color)
    else:
        if s.kind == "figure" or len(pts) == 2:
            shape.draw_polyline(pts)
        else:
            for i in range(len(pts) - 1):
                before, after = pts[max(0, i - 1)], pts[min(len(pts) - 1, i + 2)]
                shape.draw_bezier(pts[i], pts[i] + (pts[i + 1] - before) / 6,
                                  pts[i + 1] - (after - pts[i]) / 6, pts[i + 1])
        fill = tuple(v / 255 for v in s.fill) if s.fill is not None else None
        shape.finish(color=color, fill=fill, width=s.width, lineCap=1, lineJoin=1, closePath=False)
    shape.commit()

def save_vector_pdf(wb: Whiteboard, documents: DocumentPages, path: str) -> None:
    """The printout as real curves: sharp at any zoom and a fraction of the raster size.
    Under each page stands the time it was written, to find that moment in the video."""
    import fitz
    out, first = fitz.open(), _first_drawn(wb)
    for key, shapes in sheets(wb):
        w, h = wb.size(key)
        page = out.new_page(width=w, height=h + FOOTER)
        doc = documents.docs.get(key[0])
        if doc is not None and 0 <= key[1] < doc.page_count:
            _place_document(page, fitz.Rect(0, 0, w, h), doc, key[1])
        for s in sorted(shapes, key=lambda s: s.depth):
            _ink_vectors(page, s)
        times = [first[k] for k in ((key, _ink_key(s)) for s in shapes) if k in first]
        page.draw_rect(fitz.Rect(0, h, w, h + FOOTER), color=None, fill=(1, 1, 1))
        if times:
            a, b = clock(min(times)), clock(max(times))
            page.insert_text((8, h + 11), a if a == b else f"{a} - {b}", fontsize=9, color=(0.35, 0.35, 0.35))
    out.save(path, deflate=True, garbage=3)

def pick_document(pdf_paths, nav) -> DocumentPages:
    """The PDF a page-flip list belongs to (the shortest one long enough), as board 0."""
    out = DocumentPages()
    try:
        import fitz
    except ImportError:
        return out
    last = max((p for _, p in nav), default=0)
    docs = []
    for path in dict.fromkeys(pdf_paths or []):
        try:
            docs.append(fitz.open(path))
        except Exception:
            continue
    fits = [d for d in docs if d.page_count > last]
    if fits:
        out.docs[0] = min(fits, key=lambda d: d.page_count)
    return out

def _title(doc, number: int) -> str:
    """Biggest line in the upper half of a slide, as its name."""
    best, size = "", 0.0
    page = doc[number]
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = " ".join("".join(sp["text"] for sp in line["spans"]).split())
            big = max(sp["size"] for sp in line["spans"])
            if len(text) > 3 and line["bbox"][1] < page.rect.height / 2 and big > size + 0.5:
                best, size = text, big
    if any(ord(ch) < 32 or 0xE000 <= ord(ch) <= 0xF8FF or ch == "\ufffd" for ch in best):
        return ""
    return best if len(best) <= 40 else best[:39].rstrip() + "…"

def chapters(nav, documents, end_ms: int, limit: int = 12) -> list[tuple[int, str]]:
    """[(time_ms, name)] for the pages that stayed on screen, at most `limit` of them."""
    steps = [e for i, e in enumerate(nav) if i == 0 or nav[i - 1][1] != e[1]]
    kept: list = []
    for i, (t, page) in enumerate(steps):
        stay = (steps[i + 1][0] if i + 1 < len(steps) else end_ms) - t
        if stay < 20_000:
            continue
        if kept and kept[-1][1] == page:
            kept[-1][2] += stay
        else:
            kept.append([t, page, stay])
    kept = [k[:2] for k in sorted(sorted(kept, key=lambda k: -k[2])[:limit], key=lambda k: k[0])]
    boards: list = []
    out = []
    for t, page in kept:
        doc = documents.docs.get(page[0])
        if doc is not None and 0 <= page[1] < doc.page_count:
            name = _title(doc, page[1]) or f"صفحه {page[1] + 1}"
        else:
            if page not in boards:
                boards.append(page)
            name = f"تخته {boards.index(page) + 1}"
        out.append((int(t), name))
    return out if len(out) > 1 else []

def make_pdf(zf: zipfile.ZipFile, out_path: str, scale: int = 6,
             thumb_path: str | None = None, pdf_paths=None) -> str | None:
    """Print the whiteboard's pages to a PDF of real curves (raster at `scale` if that fails).
    None if no whiteboard content. If thumb_path is given, the first page is also written
    there as a small JPEG (Telegram thumbnail: <=320px). pdf_paths: shared PDFs to use as
    page backgrounds when the professor annotated a document."""
    wb = load_from_package(zf, fit=False)
    if not sheets(wb):
        return None
    documents = attach_documents(wb, pdf_paths)
    if thumb_path:
        th = next(iter_final_pages(wb, 1, documents)).convert("RGB")
        th.thumbnail((320, 320))
        th.save(thumb_path, "JPEG", quality=80)
    try:
        save_vector_pdf(wb, documents, out_path)
    except Exception:
        logging.exception("vector PDF failed; falling back to page images")
        save_pdf(iter_final_pages(wb, scale, documents), out_path)
    return out_path
