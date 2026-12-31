import io
import struct
import zipfile

import pytest

from bot import db
from vadana import audio, connect, whiteboard
from vadana.video import _laser_input


def _tag(kind, ts, body):
    head = bytes([kind]) + len(body).to_bytes(3, "big") + (ts & 0xFFFFFF).to_bytes(3, "big") + bytes([ts >> 24]) + b"\0\0\0"
    return head + body + struct.pack(">I", 11 + len(body))


def test_sound_only_drops_script_and_empty_packets():
    head = b"FLV\x01\x04\x00\x00\x00\x09\x00\x00\x00\x00"
    data = head + _tag(18, 0, b"onMetaData") + _tag(8, 5, b"") + _tag(8, 9, b"\x52abc")
    out = audio.sound_only(data)
    assert b"onMetaData" not in out and b"\x52abc" in out
    assert audio.sound_only(head + _tag(18, 0, b"x") + _tag(8, 5, b"")) == b""


def _cursor(t, x, y):
    return (f'<Message time="{t}" type="data"><String><![CDATA[handleRecordingCursorDataMessage]]></String>'
            f'<Object><x><![CDATA[{x}]]></x><y><![CDATA[{y}]]></y></Object></Message>')


def _package(xml):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ftcontent1.xml", xml)
    return zipfile.ZipFile(buf)


def test_cursor_track_hides_at_rest():
    xml = _cursor(0, 0, 0) + _cursor(1000, 50, 60) + _cursor(1500, 50, 60) + _cursor(90000, 70, 80)
    track = whiteboard.load_cursor(_package(xml))
    assert (1000, 50.0, 60.0, True) in track
    assert (21000, 50.0, 60.0, False) in track
    assert track[-1] == (110000, 70.0, 80.0, False)
    assert not track[0][3]


def test_laser_script_scales_to_the_frame(tmp_path):
    names = _laser_input(str(tmp_path), 0, [(11000, 50.0, 50.0, True)], 10.0, 60.0, (100, 100), 200, 100)
    line = (tmp_path / names[1]).read_text()
    r = 7
    assert line.startswith("1.000 ") and f"x {100 - 2 * r}," in line and f"y {50 - 2 * r};" in line
    assert _laser_input(str(tmp_path), 1, [], 10.0, 60.0, (100, 100), 200, 100) is None


class _Reply:
    status_code = 206

    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def iter_content(self, n):
        yield self.body


def test_download_parts_joins_and_checks(monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.xml", "hello" * 500)
    data = buf.getvalue()
    client = connect.ConnectClient("https://example.com", "")

    def get(path, headers=None, **kw):
        a, b = map(int, headers["Range"][6:].split("-"))
        return _Reply(data[a:b + 1])
    monkeypatch.setattr(client, "get", get)
    assert client._download_parts("/x", len(data)) == data
    monkeypatch.setattr(client, "get", lambda path, headers=None, **kw: _Reply(b"x"))
    assert client._download_parts("/x", len(data)) is None


def test_get_retries_a_hung_connection(monkeypatch):
    client = connect.ConnectClient("https://example.com", "")
    calls = []

    def flaky(url, timeout=None, **kw):
        calls.append(timeout)
        if len(calls) < 3:
            raise connect.requests.exceptions.ReadTimeout("handshake")
        return "ok"
    monkeypatch.setattr(client.session, "get", flaky)
    monkeypatch.setattr(connect.time, "sleep", lambda s: None)
    assert client.get("/", timeout=(20, 180)) == "ok"
    assert calls[0] == (connect.CONNECT_S, 180)
    with pytest.raises(connect.requests.exceptions.ReadTimeout):
        calls.clear()
        client.get("/", tries=2)


def test_link_log_and_classes(tmp_path):
    db.init(str(tmp_path / "t.db"))
    n = db.log_link(1, "https://x.ir/p1/?session=s")
    db.link_result(n, "ok p1")
    db.link_result(None, "ignored")
    assert db._conn.execute("SELECT url, result FROM link_log").fetchall() == [("https://x.ir/p1/?session=s", "ok p1")]
    db.put_class("p1", "h", "p1", "Physics", "18561", ["ch5.pdf"], 7)
    db.put_class("p1", "h", "p1")
    assert db._conn.execute("SELECT title, course, files FROM classes").fetchone() == ("Physics", "18561", '["ch5.pdf"]')
