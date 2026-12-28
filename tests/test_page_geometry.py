import io
import zipfile

import pytest

from vadana import ink, whiteboard as wb


def _msg(t, body):
    return f'<Message time="{t}" type="data">{body}</Message>'


def _reg(t, name):
    return _msg(t, "<String><![CDATA[__registerSo__]]></String>"
                   f"<soName><![CDATA[public/all/{name}]]></soName>")


def _shape(t, page, sid, x, y, w, h, kind="pencil", extra=""):
    pts = "".join(f"<Object><x><![CDATA[{i / 9}]]></x><y><![CDATA[{i / 9}]]></y></Object>" for i in range(10))
    return _msg(t, f"<String><![CDATA[set_WB_So_{page}]]></String><code><![CDATA[change]]></code>"
                   f"<name><![CDATA[{sid}]]></name><newValue><depth><![CDATA[1]]></depth>"
                   f"<height><![CDATA[{h}]]></height><pts>{pts}</pts><strokeWeight><![CDATA[2]]></strokeWeight>"
                   f"{extra}<type><![CDATA[{kind}]]></type><width><![CDATA[{w}]]></width>"
                   f"<x><![CDATA[{x}]]></x><y><![CDATA[{y}]]></y></newValue>")


def _package(*msgs):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ftcontent1.xml", "<root>" + "".join(msgs) + "</root>")
    return zipfile.ZipFile(buf)


def _board_and_slides():
    return _package(
        _reg(0, "4_WB8"), _shape(10, 0, 1, 10, 10, 700, 500),
        _reg(1000, "5_pdfContent8"), _reg(1100, "6_WB8"), _shape(1200, 0, 1, 5, 5, 350, 260))


def test_boards_with_the_same_page_number_stay_apart():
    b = wb.load_from_package(_board_and_slides())
    assert b.pages == [(4, 0), (6, 0)]
    assert b.docs >= {6} and 4 not in b.docs


def test_small_slide_strokes_fill_the_page():
    b = wb.load_from_package(_board_and_slides())
    assert b.size((4, 0)) == (800, 600)
    pts = next(iter(b.final[(6, 0)].values())).pts
    assert max(y for _, y in pts) > 550                     # 265 of 272 points high


@pytest.mark.parametrize("extent, page", [
    ((797, 598), (800, 600)), ((957, 536), (960, 540)), ((590, 830), (595.3, 841.9)), ((450, 250), (453.5, 255.1))])
def test_page_size_is_read_from_the_strokes(extent, page):
    assert wb.guess_page_size(extent, True) == page


def test_a_plain_board_is_never_shrunk_to_a_slide():
    assert wb.guess_page_size((360, 270), False) == (800, 600)


def test_strokes_past_the_old_canvas_are_kept():
    b = wb.load_from_package(_package(_reg(0, "6_WB8"), _shape(5, 0, 1, 20, 700, 500, 130)))
    im = wb.render_page(list(b.final[(6, 0)].values()), 1, size=b.size((6, 0)))
    assert im.size[1] == 600 and im.size[0] < 600
    assert im.convert("L").getextrema()[0] < 100


def test_pdf_page_size_wins_and_plain_board_stays_white(tmp_path):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    doc.new_page(width=720, height=540)
    doc.save(str(tmp_path / "s.pdf"))
    b = wb.load_from_package(_board_and_slides(), fit=False)
    pages = wb.attach_documents(b, [str(tmp_path / "s.pdf")])
    assert pages.get((4, 0)) is None
    assert pages.get((6, 0)).height == pages.height
    assert max(y for _, y in next(iter(b.final[(6, 0)].values())).pts) == pytest.approx(265 * 600 / 540, abs=3)


def test_document_flips_land_on_the_annotated_board():
    b = wb.load_from_package(_board_and_slides())
    b.nav = []
    b.add_document_nav([(1050, 0), (2000, 3)])
    assert b.nav == [(0, (6, 0)), (1050, (6, 0)), (2000, (6, 3))]


def test_lines_and_outlines_are_drawn():
    ends = "".join(f"<{k}><![CDATA[{v}]]></{k}>" for k, v in
                   (("basePercentX", 0), ("basePercentY", 0), ("headPercentX", 1), ("headPercentY", 1)))
    b = wb.load_from_package(_package(_reg(0, "4_WB8"), _shape(1, 0, 1, 100, 100, 200, 50, "line", ends),
                                      _shape(2, 0, 2, 400, 300, 80, 40, "ellipse"),
                                      _shape(3, 0, 3, 10, 10, 20, 20, "pen")))
    line, ellipse, pen = b.final[(4, 0)].values()
    assert line.pts == [(100, 100), (300, 150)]
    assert max(x for x, _ in ellipse.pts) == 480
    assert len(pen.pts) == 10


def test_ink_steadies_a_line_without_moving_it_more_than_a_step():
    np = pytest.importorskip("numpy")
    x = np.arange(0, 60, 1.0)
    true = x * 0.37
    out = np.array(ink.refine(list(zip(x, np.round(true)))))
    assert np.abs(out[:, 1] - np.round(true)).max() <= 1.0
    assert np.sqrt(((out[8:-8, 1] - out[8:-8, 0] * 0.37) ** 2).mean()) < 0.2     # 0.29 as stored


def test_ink_leaves_short_or_broken_strokes_alone():
    assert ink.refine([(0, 0), (1, 1)]) == [(0, 0), (1, 1)]
    bad = [(0, 0), (1, float("nan")), (2, 2), (3, 3)]
    assert ink.refine(bad) is bad


def _strokes(t, page, first, n):
    return [_shape(t + i, page, first + i, 20 + 30 * i, 40 + first, 25, 30) for i in range(n)]


def _delete(t, page, sid):
    return _msg(t, f"<String><![CDATA[set_WB_So_{page}]]></String><code><![CDATA[delete]]></code>"
                   f"<name><![CDATA[{sid}]]></name><newValue></newValue>")


def test_a_wiped_board_gets_its_own_sheet():
    b = wb.load_from_package(_package(
        _reg(0, "4_WB8"), *_strokes(10, 0, 1, 18), *[_delete(60_000 + i, 0, 1 + i) for i in range(18)],
        *_strokes(90_000, 0, 200, 3)))
    assert [(p, len(s)) for p, s in wb.sheets(b)] == [((4, 0), 18), ((4, 0), 3)]


def test_resent_strokes_and_small_corrections_add_no_sheet():
    b = wb.load_from_package(_package(
        _reg(0, "4_WB8"), *_strokes(10, 0, 1, 18), *[_delete(60_000 + i, 0, 1 + i) for i in range(18)],
        *_strokes(60_100, 0, 1, 18), _delete(90_000, 0, 1), _delete(90_001, 0, 2)))
    assert len(wb.sheets(b)) == 1


def test_partial_refresh_matches_a_full_resize():
    np = pytest.importorskip("numpy")
    from PIL import Image, ImageDraw
    from vadana import video
    board = Image.new("RGB", (3200, 2400), "white")
    sheet = video._Sheet(board, 2560, 1440)
    sheet.frame(board)
    for i in range(6):
        s = wb.Shape("pencil", 1, 0, pts=[(40 + 120 * i, 50), (90 + 110 * i, 300 + 40 * i), (60 + 120 * i, 580)], width=2)
        wb.draw_shape(ImageDraw.Draw(board), s, 4, 3200, 2400)
        sheet.touch(video._ink_box(s, 4))
        got = sheet.frame(board)
    full = video._Sheet(board, 2560, 1440).frame(board)
    assert np.abs(np.asarray(got, int) - np.asarray(full, int)).max() <= 2


def test_still_pictures_are_repeated_for_seeking(tmp_path):
    from vadana import video
    out = tmp_path / "l.txt"
    video._concat_file([(0.0, "a.png"), (9.0, "b.png")], str(out), tail_seconds=1.0, still_seconds=2.0)
    text = out.read_text()
    assert text.count("a.png") == 5 and text.count("duration 1.800000") == 5


def _slides(tmp_path, pages=3):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=363, height=272)
        page.insert_text((20, 40), f"Lesson number {i + 1}", fontsize=20)
        page.insert_text((20, 80), "a smaller body line", fontsize=10)
    doc.save(str(tmp_path / "s.pdf"))
    return [str(tmp_path / "s.pdf")]


def test_printout_is_vector_keeps_the_slide_and_tells_the_time(tmp_path):
    fitz = pytest.importorskip("fitz")
    out = str(tmp_path / "wb.pdf")
    assert wb.make_pdf(_board_and_slides(), out, thumb_path=str(tmp_path / "t.jpg"), pdf_paths=_slides(tmp_path))
    doc = fitz.open(out)
    assert doc.page_count == 2 and not doc[0].get_images()
    assert "0:00" in doc[0].get_text() and "Lesson number 1" in doc[1].get_text()
    assert len(doc[1].get_drawings()) >= 2                    # the stroke and the footer
    assert (tmp_path / "t.jpg").stat().st_size > 0


def test_damaged_slide_falls_back_to_a_picture(tmp_path, monkeypatch):
    fitz = pytest.importorskip("fitz")
    monkeypatch.setattr(fitz.Page, "show_pdf_page", lambda *a, **k: 0)      # "worked", but drew nothing
    out = str(tmp_path / "wb.pdf")
    wb.make_pdf(_board_and_slides(), out, pdf_paths=_slides(tmp_path))
    assert fitz.open(out)[1].get_images()


def test_text_notes_survive_in_the_printout(tmp_path):
    fitz = pytest.importorskip("fitz")
    note = _msg(5, "<String><![CDATA[set_WB_So_0]]></String><code><![CDATA[change]]></code>"
                   "<name><![CDATA[9]]></name><newValue><depth><![CDATA[1]]></depth><htmlText><![CDATA["
                   '<P><FONT SIZE="16" COLOR="#000000">exam on Monday</FONT></P>]]></htmlText>'
                   "<type><![CDATA[text]]></type><x><![CDATA[35]]></x><y><![CDATA[274]]></y></newValue>")
    out = str(tmp_path / "wb.pdf")
    assert wb.make_pdf(_package(_reg(0, "4_WB8"), note), out)
    assert "exam on Monday" in fitz.open(out)[0].get_text().replace("\xa0", " ")


def test_chapters_name_slides_and_skip_flashes(tmp_path):
    nav = [(0, (0, 0)), (60_000, (0, 1)), (62_000, (0, 2)), (200_000, (7, 0))]
    marks = wb.chapters(nav, wb.pick_document(_slides(tmp_path), [(0, 2)]), 400_000)
    assert marks == [(0, "Lesson number 1"), (62_000, "Lesson number 3"), (200_000, "تخته 1")]


def test_chapters_stay_within_the_limit():
    nav = [(i * 30_000, (0, i)) for i in range(80)]
    assert len(wb.chapters(nav, wb.DocumentPages(), 80 * 30_000 + 600_000)) == 12


def test_the_new_pen_is_drawn_despite_its_tiny_alpha():
    b = wb.load_from_package(_package(
        _reg(0, "4_WB8"), _shape(1, 0, 1, 100, 100, 200, 150, "newpencil", "<alpha><![CDATA[0.040000]]></alpha>")))
    im = wb.render_page(list(b.final[(4, 0)].values()), 1)
    assert im.convert("L").getextrema()[0] < 100
