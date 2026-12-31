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
