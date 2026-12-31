from __future__ import annotations

import os
import re
import subprocess

from .audio import first_audio_ms, repair_clock, sound_only, stream_windows

_STREAM_RE = re.compile(
    r"<startTime><!\[CDATA\[(\d+)\]\]></startTime>\s*"
    r"<streamId><!\[CDATA\[[^\]]*\]\]></streamId>\s*"
    r"<streamName><!\[CDATA\[/([^\]]+)\]\]></streamName>\s*"
    r"<streamPublisherID><!\[CDATA\[([^\]]*)\]\]></streamPublisherID>\s*"
    r"<streamType><!\[CDATA\[([^\]]+)\]\]></streamType>",
    re.S,
)

def parse_streams(indexstream_xml: str) -> list[dict]:
    """Unique stream segments with their master start time (ms), name and type."""
    seen, out = set(), []
    for m in _STREAM_RE.finditer(indexstream_xml):
        name = m.group(2)
        if name in seen:
            continue
        seen.add(name)
        out.append({"start_ms": int(m.group(1)), "name": name,
                    "pub": m.group(3), "type": m.group(4)})
    return out

RATE = 22050

def _packets(data: bytes):
    """(clock, packet bytes) of every sound packet of a sound_only() FLV."""
    pos = int.from_bytes(data[5:9], "big") + 4
    while pos + 11 <= len(data):
        end = pos + 15 + int.from_bytes(data[pos + 1:pos + 4], "big")
        yield int.from_bytes(data[pos + 4:pos + 7], "big") | data[pos + 7] << 24, data[pos:end]
        pos = end

def _lanes(segments) -> list[list]:
    """Put segments that never sound together one after another in the same lane.
    A class has dozens of short microphone segments but two or three voices at once,
    and mixing dozens of full-length tracks is mostly mixing silence.
    segments: (start_ms, FLV bytes) -> lanes of [(start_ms, FLV bytes), ...]."""
    lanes = []
    for start, data in sorted(segments, key=lambda x: x[0]):
        clocks = [t for t, _ in _packets(data)]
        codec = data[int.from_bytes(data[5:9], "big") + 4 + 11]
        end = start + max(clocks) - clocks[0] + 1000
        for lane in lanes:
            if lane[1] == codec and lane[0] <= start:
                lane[0] = end
                lane[2].append((start, data))
                break
        else:
            lanes.append([end, codec, [(start, data)]])
    return [lane[2] for lane in lanes]

def _join(items) -> bytes:
    """One FLV holding a lane's segments, each at its own time in the class."""
    out = [items[0][1][:int.from_bytes(items[0][1][5:9], "big") + 4]]
    for start, data in items:
        first = None
        for t, packet in _packets(data):
            first = t if first is None else first
            ms = max(0, start + t - first)
            out.append(packet[:4] + (ms & 0xFFFFFF).to_bytes(3, "big") + bytes([ms >> 24 & 0xFF]) + packet[8:])
    return b"".join(out)

def build_master_audio(zf, streams, workdir, out_path, min_bytes=50_000) -> str | None:
    """Mix every cameraVoip segment onto one full-length track at its real offset."""
    os.makedirs(workdir, exist_ok=True)
    segments, windows = [], stream_windows(zf)
    for s in streams:
        if s["type"] != "cameraVoip":
            continue
        flv = s["name"] + ".flv"
        try:
            data = zf.read(flv)
        except KeyError:
            continue
        if len(data) < min_bytes:
            continue
        data = sound_only(repair_clock(data, windows.get(s["name"], 0))[0])
        if not data:
            continue
        segments.append((s["start_ms"] + first_audio_ms(data), data))
    if not segments:
        return None
    auds = []
    for i, lane in enumerate(_lanes(segments)):
        p = os.path.join(workdir, f"voice{i}.flv")
        with open(p, "wb") as f:
            f.write(_join(lane))
        auds.append((p, lane[0][0]))

    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for p, _ in auds:
        cmd += ["-i", p]
    parts, labels = [], []
    for i, (_, delay) in enumerate(auds):
        parts.append(f"[{i}:a]asetpts=PTS-STARTPTS,aresample={RATE}:async=1,adelay={delay}|{delay}[a{i}]")
        labels.append(f"[a{i}]")
    parts.append(f"{''.join(labels)}amix=inputs={len(auds)}:dropout_transition=0:normalize=0[a]")
    codec = (["-c:a", "flac", "-compression_level", "0"] if out_path.endswith(".flac")
             else ["-c:a", "aac", "-aac_coder", "fast", "-b:a", "64k"])
    cmd += ["-filter_complex", ";".join(parts), "-map", "[a]", *codec, out_path]
    subprocess.run(cmd, check=True)
    return out_path
