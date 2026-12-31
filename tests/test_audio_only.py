import os
import tempfile

import pytest

pytest.importorskip("aiogram")

_TMP = tempfile.mkdtemp()
os.environ.setdefault("BOT_TOKEN", "1:test")
for _name in ("CACHE_DIR", "LOG_DIR", "WORK_DIR", "NODE_DIR"):
    os.environ.setdefault(_name, os.path.join(_TMP, _name.lower()))

from bot import bot as b  # noqa: E402
from bot import lang  # noqa: E402


def _buttons(**caps):
    base = {"ppt": [], "wb": False, "video": False, "files": False, "audio": False, "clip": False}
    kb = b._caps_keyboard("k", {**base, **caps}, 1)
    return [x.callback_data for row in kb.inline_keyboard for x in row]


@pytest.mark.parametrize("caps,want", [
    ({"audio": True}, ["act:audio:k"]),
    ({"audio": True, "files": True}, ["act:files:k", "act:audio:k"]),
    ({"audio": True, "video": True}, ["act:video:k"]),
    ({"audio": True, "clip": True}, ["act:clip:k", "act:audio:k"]),
    ({}, []),
])
def test_sound_is_offered_when_there_is_no_video(monkeypatch, caps, want):
    monkeypatch.setattr(b, "_video_allowed", lambda uid: True)
    assert _buttons(**caps) == want


def test_audio_length_in_english():
    assert lang.translate("⏱ طول صدا: ۲ دقیقه") == "⏱ Audio length: 2 min"
    assert lang.translate("⏱ طول صدا: ۱ ساعت و ۵ دقیقه") == "⏱ Audio length: 1 h 5 min"


def test_an_empty_class_tells_what_it_holds():
    import io
    import zipfile
    say = ('<Message time="1"><String><![CDATA[sendMessage6]]></String><Object><text><![CDATA[%s]]></text></Object></Message>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mainstream.xml", "<root/>")
        z.writestr("ftchat0.xml", say % "salam" + say % "  " + say % "bye")
    assert b._inside(zipfile.ZipFile(buf), 42.0) == ["🎧 صدا: ۴۲ ثانیه", "💬 گفت‌وگو: ۲ پیام"]
    with zipfile.ZipFile(buf := io.BytesIO(), "w") as z:
        z.writestr("mainstream.xml", "<root/>")
    assert b._inside(zipfile.ZipFile(buf), None) == []
    assert lang.translate("💬 گفت‌وگو: ۲ پیام") == "💬 Chat: 2 messages"
