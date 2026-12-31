import io
import zipfile

import pytest

from vadana import audio, video


def _package(names):
    body = bytes([0x52]) + bytes(64)
    tag = bytes([8]) + len(body).to_bytes(3, "big") + bytes(7) + body + (len(body) + 11).to_bytes(4, "big")
    flv = b"FLV\x01\x04" + (9).to_bytes(4, "big") + bytes(4) + tag * 1500
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in names:
            z.writestr(n, flv)
    return zipfile.ZipFile(buf)


@pytest.mark.parametrize("names", [["cameraVoip_0_1.flv"], ["cameraVoip_0_1.flv", "cameraVoip_0_2.flv"]])
@pytest.mark.parametrize("clean", [True, False])
def test_only_a_listening_copy_is_cleaned(monkeypatch, tmp_path, names, clean):
    seen = []
    monkeypatch.setattr(audio.subprocess, "run", lambda cmd, **k: seen.append(cmd))
    audio.extract_audio(_package(names), str(tmp_path), str(tmp_path / "a.m4a"), clean=clean)
    assert any(audio.VOICE_AF in part for part in seen[0]) is clean


def test_video_uses_the_same_voice_filter():
    assert video.DENOISE_AF == audio.VOICE_AF
