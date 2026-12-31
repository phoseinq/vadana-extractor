import io
import re
import zipfile

import pytest
import requests

from vadana import connect
from vadana.slides import find_shared_videos

VIDEO = bytes(range(256)) * 4000


def _descriptor(kind, folder):
    return (f"<documentDescriptor><registerContentUrl><![CDATA[{folder}]]></registerContentUrl>"
            f"<theType><![CDATA[{kind}]]></theType></documentDescriptor>")


def test_only_played_videos_are_found_once():
    xml = (_descriptor("mp4", "/pabc1/") + _descriptor("mp4", "/pabc1/") + _descriptor("pdf2swf", "/pdoc/")
           + _descriptor("mp4", "/../x/") + _descriptor("mp4", "/pabc2/"))
    assert find_shared_videos(xml) == ["pabc1", "pabc2"]


class _Answer:
    def __init__(self, data, first, last, drop):
        self.status_code, self.body, self.drop = 206, data[first:last + 1], drop
        self.headers = {"content-range": f"bytes {first}-{last}/{len(data)}"}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, n):
        for i in range(0, len(self.body), 65536):
            if self.drop and i:
                raise requests.exceptions.ConnectionError("dropped")
            yield self.body[i:i + 65536]


def _client(monkeypatch, name="talk.mp4", drops=0):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, VIDEO)
    data, left = buf.getvalue(), [drops]

    def get(self, path, headers=None, **kw):
        first, last = map(int, re.findall(r"\d+", headers["Range"]))
        drop = last > first and left[0] > 0
        left[0] -= drop
        return _Answer(data, first, last, drop)
    monkeypatch.setattr(connect.ConnectClient, "get", get)
    monkeypatch.setattr(connect.time, "sleep", lambda s: None)
    monkeypatch.setattr(connect, "DISK_SPARE", 0)
    return connect.ConnectClient("https://x.example.com", "t")


def test_a_dropped_piece_goes_on_from_where_it_stopped(monkeypatch, tmp_path):
    out = tmp_path / "a.mp4"
    _client(monkeypatch, drops=5).download_shared_video("pabc1", str(out))
    assert out.read_bytes() == VIDEO and [p.name for p in tmp_path.iterdir()] == ["a.mp4"]


def test_a_folder_without_a_video_leaves_nothing_behind(monkeypatch, tmp_path):
    with pytest.raises(RuntimeError):
        _client(monkeypatch, name="talk.txt").download_shared_video("pabc1", str(tmp_path / "a.mp4"))
    assert not list(tmp_path.iterdir())


def test_cancel_stops_the_download(monkeypatch, tmp_path):
    def stop(got, total):
        raise RuntimeError("cancelled")
    with pytest.raises(RuntimeError, match="cancelled"):
        _client(monkeypatch).download_shared_video("pabc1", str(tmp_path / "a.mp4"), stop)
    assert not list(tmp_path.iterdir())


def test_too_big_is_refused_before_download(monkeypatch, tmp_path):
    c = _client(monkeypatch)
    monkeypatch.setattr(connect, "MAX_SHARED_VIDEO", 1000)
    with pytest.raises(RuntimeError, match="too large"):
        c.download_shared_video("pabc1", str(tmp_path / "a.mp4"))
