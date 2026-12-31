import io
import re
import zipfile

import pytest
import requests

from vadana import connect, video
from vadana.slides import find_shared_videos, shown_names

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


def test_the_same_file_played_twice_is_one_video():
    def shown(folder, source):
        return (f"<documentDescriptor><fileSize><![CDATA[900]]></fileSize><originatingSco><![CDATA[{source}]]>"
                f"</originatingSco><registerContentUrl><![CDATA[/{folder}/]]></registerContentUrl>"
                "<theName><![CDATA[talk.mp4]]></theName><theType><![CDATA[mp4]]></theType></documentDescriptor>")
    xml = shown("pone", 7) + shown("ptwo", 7) + shown("pthree", 8)
    assert find_shared_videos(xml) == ["pone", "pthree"]
    assert shown_names(xml) == ["talk.mp4"]
    assert shown_names(xml.replace("talk", "  . ")) == []


def _shrink(monkeypatch, tmp_path, new_size, likeness):
    src, out = tmp_path / "a.mp4", tmp_path / "b.mp4"
    src.write_bytes(b"x" * 1000)

    class Encoder:
        stdout = ["out_time_us=5000000\n"]

        def __init__(self, cmd, **kw):
            out.write_bytes(b"x" * new_size)

        def wait(self):
            return 0
        poll = wait
    monkeypatch.setattr(video, "SHRINK_FROM", 10)
    monkeypatch.setattr(video.subprocess, "Popen", Encoder)
    monkeypatch.setattr(video, "audio_seconds", lambda p: 10.0)
    monkeypatch.setattr(video, "_ssim", lambda a, b, at: likeness)
    seen = []
    return video.shrink(str(src), str(out), seen.append) == str(out), seen


@pytest.mark.parametrize("size,likeness,taken", [(200, 0.998, True), (900, 0.998, False), (200, 0.95, False)])
def test_a_lighter_copy_is_used_only_when_it_is_faithful(monkeypatch, tmp_path, size, likeness, taken):
    assert _shrink(monkeypatch, tmp_path, size, likeness) == (taken, [0.5])
