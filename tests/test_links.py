import io
import zipfile

import pytest

from vadana import connect as C
from vadana.connect import Recording, is_valid_recording, parse_recording_url


@pytest.mark.parametrize("url,rid,tok", [
    ("https://vadavc20.ec.iau.ir/lxpurjnjos74/?session=abc1", "lxpurjnjos74", "abc1"),
    ("https://vc.sbu.ac.ir/p1abc/?proto=true&session=x9", "p1abc", "x9"),
    ("https://a.example.com/p1abc/output/p1abc.zip?download=zip", "p1abc", ""),
    ("https://a.example.com/_a7/p1abc/?launcher=false", "p1abc", ""),
    ("https://a.example.com/system/login?domain=a&next=%2Fp1abc%2F%3Fsession%3Dzz1", "p1abc", "zz1"),
    ("https://a.example.com/system/get-player?urlPath=/p1abc/", "p1abc", ""),
    ("https://a.example.com:8443/math-1/).", "math-1", ""),
])
def test_parse(url, rid, tok):
    r = parse_recording_url(url)
    assert (r.rec_id, r.token) == (rid, tok) and is_valid_recording(r)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/p1/", "http://10.0.0.5/p1/", "http://localhost/p1/", "http://169.254.169.254/latest/",
    "http://a.example.com:22/p1/", "http://u@a.example.com/p1/", "https://a.example.com/", "http://[::1]/p1/"])
def test_rejects(url):
    assert not is_valid_recording(parse_recording_url(url))


def test_name_pointing_inside(monkeypatch):
    monkeypatch.setattr(C.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("127.0.0.1", 0))])
    assert not C.resolves_public("evil.example.com")


def test_redirect_inside_blocked():
    resp = type("R", (), {"url": "https://a.example.com/x/", "is_redirect": True, "headers": {"location": "http://127.0.0.1:8090/"}})()
    with pytest.raises(RuntimeError):
        C._SafeSession().get_redirect_target(resp)


def test_key_separates_hosts():
    a, b = (Recording(f"https://{h}.ac.ir", "math", "") for h in ("a", "b"))
    assert a.key != b.key and len("act:video:" + Recording("https://a.ir", "x" * 60, "").key) <= 64
    assert Recording("https://vadavc05.ec.iau.ir", "lwkrk7oh2bts", "").key == "lwkrk7oh2bts"


def test_bomb_refused(monkeypatch):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mainstream.xml", b"0" * 5000)
    monkeypatch.setattr(C, "MAX_XML", 1000)
    with pytest.raises(RuntimeError):
        C.check_package(zipfile.ZipFile(b))


def test_in_iran(monkeypatch):
    from vadana import geo
    def resolve(ip):
        monkeypatch.setattr(geo.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (ip, 0))])
    resolve("2.144.0.1")
    assert geo.in_iran("class.example.com")
    resolve("8.8.8.8")
    assert not geo.in_iran("class.example.ir")

    def dead(*a, **k):
        raise OSError
    monkeypatch.setattr(geo.socket, "getaddrinfo", dead)
    assert geo.in_iran("x.ac.ir") and not geo.in_iran("x.edu")


@pytest.mark.parametrize("title,info", [
    ("vdns1798711200c18561rm101_0", {"at": 1798711200, "course": "18561"}), ("جلسه 1", {"name": "جلسه 1"}),
    ("Adobe Connect Central Login", {}), ("Not Found", {})])
def test_class_info(monkeypatch, title, info):
    page = f"<html><title>\n {title} </title></html>".encode()

    class R:
        def iter_content(self, n): return iter([page])
        def __enter__(self): return self
        def __exit__(self, *a): pass
    c = C.ConnectClient("https://a.example.com", "")
    monkeypatch.setattr(c, "get", lambda *a, **k: R())
    assert c.class_info("x") == info
