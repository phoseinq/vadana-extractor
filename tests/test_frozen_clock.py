import io
import zipfile

from vadana.audio import repair_clock, stream_windows

PACKET_MS = 8 * 256_000 / 22050

def _flv(stamps):
    out = bytearray(b"FLV\x01\x04\x00\x00\x00\x09\x00\x00\x00\x00")
    for ts in stamps:
        body = b"\x6a" + bytes(512)
        out += b"\x08" + len(body).to_bytes(3, "big") + (ts & 0xFFFFFF).to_bytes(3, "big")
        out += bytes([ts >> 24]) + bytes(3) + body + (11 + len(body)).to_bytes(4, "big")
    return bytes(out)

def _stamps(data):
    pos, out = 13, []
    while pos < len(data):
        out.append(int.from_bytes(data[pos + 4:pos + 7], "big") | data[pos + 7] << 24)
        pos += 11 + int.from_bytes(data[pos + 1:pos + 4], "big") + 4
    return out

def test_frozen_clock_is_rebuilt_from_packet_length():
    data, lead, seconds = repair_clock(_flv([2494] * 1000))
    stamps = _stamps(data)
    assert lead == 2494
    assert abs(seconds - 1000 * PACKET_MS / 1000) < 0.01
    assert stamps[0] == 2494
    assert abs(stamps[-1] - (2494 + 999 * PACKET_MS)) < 2

def test_healthy_clock_is_untouched():
    data = _flv([int(i * PACKET_MS) for i in range(1000)])
    assert repair_clock(data) == (data, 0, 0.0)

def test_silent_gaps_are_not_mistaken_for_a_frozen_clock():
    data = _flv([int(i * PACKET_MS) + (60_000 if i > 500 else 0) for i in range(1000)])
    assert repair_clock(data) == (data, 0, 0.0)

def test_non_flv_is_untouched():
    assert repair_clock(b"junk") == (b"junk", 0, 0.0)


JUMP = 44_985_908


def _jumped():
    return _flv([int(i * PACKET_MS) + (JUMP if i > 500 else 0) for i in range(1000)])


def test_clock_jump_past_the_live_window_is_removed():
    # the last packets may land slightly after the logged removal
    data, lead, seconds = repair_clock(_jumped(), int(1000 * PACKET_MS) - 15)
    stamps = _stamps(data)
    assert (lead, seconds) == (0, 0.0)
    assert stamps == sorted(stamps)
    assert abs(stamps[-1] - 999 * PACKET_MS) < 200


def test_real_silence_inside_the_window_is_kept():
    data = _flv([int(i * PACKET_MS) + (600_000 if i > 500 else 0) for i in range(1000)])
    assert repair_clock(data, int(1000 * PACKET_MS) + 600_000) == (data, 0, 0.0)


def test_jump_without_a_known_window_is_untouched():
    data = _jumped()
    assert repair_clock(data) == (data, 0, 0.0)


def test_stream_windows_reads_the_removal_time():
    entry = ("<startTime><![CDATA[1000]]></startTime><streamId><![CDATA[c]]></streamId>"
             "<streamName><![CDATA[/cameraVoip_1_4]]></streamName>")
    xml = "".join(f'<Message time="{t}" type="data"><String><![CDATA[{m}]]></String>{entry}</Message>'
                  for t, m in ((1003, "streamAdded"), (91_000, "streamRemoved")))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("indexstream.xml", xml)
    with zipfile.ZipFile(buf) as z:
        assert stream_windows(z) == {"cameraVoip_1_4": 90_000}


def test_a_pause_inside_a_stream_stays_in_the_track(tmp_path):
    import shutil
    import subprocess
    import pytest
    from vadana import timeline
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    data = _flv([int(i * PACKET_MS) + (20_000 if i >= 300 else 0) for i in range(600)])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("cameraVoip_0_1.flv", data)
    out = str(tmp_path / "m.flac")
    with zipfile.ZipFile(buf) as z:
        timeline.build_master_audio(z, [{"type": "cameraVoip", "name": "cameraVoip_0_1", "start_ms": 1000}],
                                    str(tmp_path), out)
    secs = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out],
                                capture_output=True, text=True).stdout)
    assert abs(secs - (1 + 20 + 600 * PACKET_MS / 1000)) < 0.5
