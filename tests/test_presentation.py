import io
import zipfile

from vadana.presentation import (access, 
    find_presentations,
    parse_js_object,
    presentations_in_package,
    render_slides,
    save_pdf,
)


def test_parse_js_object_basic():
    d = parse_js_object("{a: 1, b:'x', c:[1,2.5,'y'], d:{e: 3}}")
    assert d == {"a": 1, "b": "x", "c": [1, 2.5, "y"], "d": {"e": 3}}


def test_parse_js_object_trailing_comma_and_bare_words():
    d = parse_js_object("{dn_:'dy257', bl:3, cb:[0.5,0.5,0,0,10,20], empty:{},}")
    assert d["dn_"] == "dy257" and d["bl"] == 3
    assert d["cb"] == [0.5, 0.5, 0, 0, 10, 20]
    assert d["empty"] == {}


def test_parse_js_object_skips_leading_var():
    text = "var projectdata = {x: 1};"
    d = parse_js_object(text, text.index("{"))
    assert d == {"x": 1}


INDEX = """<Mode><Array>
 <documentDescriptor>
  <theName><![CDATA[Compiler.pptx]]></theName>
  <theType><![CDATA[producer-hybrid]]></theType>
  <theUrl><![CDATA[/_a7/pk4tyh4cbnqd/default/viewer.swf]]></theUrl>
  <time><![CDATA[776835]]></time>
 </documentDescriptor>
 <documentDescriptor>
  <theName><![CDATA[a photo.jpg]]></theName>
  <theType><![CDATA[image]]></theType>
  <theUrl><![CDATA[/_a7/pbbc6j61vto1/default/a.jpg]]></theUrl>
 </documentDescriptor>
 <documentDescriptor>
  <theName><![CDATA[Compiler.pptx]]></theName>
  <theType><![CDATA[producer-hybrid]]></theType>
  <theUrl><![CDATA[/_a7/pk4tyh4cbnqd/default/viewer.swf]]></theUrl>
  <time><![CDATA[900000]]></time>
 </documentDescriptor>
 <documentDescriptor>
  <theName><![CDATA[Slides2.ppt]]></theName>
  <theUrl><![CDATA[/_a7/pother2cid99/default/viewer.swf]]></theUrl>
  <time><![CDATA[1200000]]></time>
 </documentDescriptor>
</Array></Mode>"""


def test_find_presentations_dedup_and_order():
    pres = find_presentations(INDEX)
    assert [p.cid for p in pres] == ["pk4tyh4cbnqd", "pother2cid99"]
    assert pres[0].name == "Compiler.pptx" and pres[0].time_ms == 776835
    assert pres[1].time_ms == 1200000


def test_find_presentations_ignores_non_presentations():
    assert find_presentations("<a><theUrl><![CDATA[/_a7/x/default/a.jpg]]></theUrl></a>") == []


def _zip(members):
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as z:
        for n, data in members.items():
            z.writestr(n, data)
    bio.seek(0)
    return zipfile.ZipFile(bio)


def test_presentations_in_package_without_index():
    assert presentations_in_package(_zip({"cameraVoip_0.flv": b"x"})) == []


def test_presentations_in_package_reads_index():
    pres = presentations_in_package(_zip({"indexstream.xml": INDEX.encode()}))
    assert [p.cid for p in pres] == ["pk4tyh4cbnqd", "pother2cid99"]


class _FakeClient:
    """Serves a one-slide presentation: a white page with one red image."""

    def __init__(self):
        from PIL import Image
        bio = io.BytesIO()
        Image.new("RGB", (40, 30), (200, 10, 10)).save(bio, "PNG")
        self._png = bio.getvalue()
        self._proj = (
            "var projectdata = {dy7:{dn_:'dy7', de:1040, df:720, dj:'dyM',"
            " pxi_:[{ca:1, ip_:'pic.png'}], az:[{ba:'x1'}],"
            " x1:{ax:['n1']}, n1:{bw:[0,0,1040,720], bk:[{bl:3, ca:1, cb:[1,1,0,0,0,0]}]} },"
            " dyM:{} };"
        )
        self._viewer = '<presentation width="1040" height="720"><slide id="7"/></presentation>'

    def get(self, path, timeout=90):
        # exact paths, so a wrong base/prefix would fail the test (not silently blank)
        if path == "/cid/default/data/html/Project.js":
            body = self._proj.encode()
        elif path == "/cid/default/data/viewer.xml":
            body = self._viewer.encode()
        elif path == "/cid/default/data/resources/ha/pic.png":
            body = self._png
        else:
            body = b"<html>breeze_login</html>"
        return type("R", (), {"content": body})()


def test_render_slides_builds_image():
    slides = render_slides(_FakeClient(), "cid")
    assert len(slides) == 1
    assert slides[0].size == (2080, 1440)  # 1040x720 at scale 2
    # the red image should have been pasted (top-left pixel is red, not white)
    assert slides[0].getpixel((5, 5))[0] > 150


def test_render_slides_handles_login():
    class Login:
        def get(self, path, timeout=90):
            return type("R", (), {"content": b"<html>breeze_login</html>"})()
    assert render_slides(Login(), "cid") == []


def test_save_pdf_roundtrip(tmp_path):
    slides = render_slides(_FakeClient(), "cid")
    out = save_pdf(slides, str(tmp_path / "s.pdf"))
    import pymupdf
    assert pymupdf.open(out).page_count == 1


def test_render_slides_handles_not_found_page():
    page = b"<html><title>Not Found</title><script>if (x) { Function.prototype.bind = 1 }</script></html>"

    class Gone:
        def get(self, path, timeout=90):
            return type("R", (), {"content": page})()
    assert render_slides(Gone(), "cid") == []
    assert access(Gone(), "cid") == "gone"
    assert access(_FakeClient(), "cid") == "ok"
