from __future__ import annotations

import os
import re
import subprocess
import zipfile

VOICE_AF = os.environ.get(
    "AUDIO_DENOISE",
    "highpass=f=85,afftdn=nr=12:nf=-25,lowpass=f=8000,treble=g=-4:f=5500:w=0.7,"
    "agate=threshold=0.012:ratio=3:range=0.08:attack=5:release=120:detection=rms,"
    "dynaudnorm=f=300:g=11:m=6:t=0.02,acrossover=split=2600:order=4th[low][high];"
    "[high]acompressor=threshold=0.0224:ratio=8:attack=1:release=50:knee=2:detection=rms[soft];"
    "[low][soft]amix=inputs=2:normalize=0,volume=4dB,alimiter=limit=0.95:level=0")

def ffmpeg_available() -> bool:
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False

def _seg_key(name: str):
    nums = re.findall(r"\d+", name)
    return [int(n) for n in nums]

def main_audio_segments(zf: zipfile.ZipFile, min_bytes: int = 100_000) -> list[str]:
    """cameraVoip FLVs big enough to be the lecturer's stream, in playback order."""
    segs = [i.filename for i in zf.infolist()
            if i.filename.lower().startswith("cameravoip") and i.filename.lower().endswith(".flv")
            and i.file_size >= min_bytes]
    return sorted(segs, key=_seg_key)

_NELLY_RATE = {4: 16000, 5: 8000}
_FLV_RATE = (5512, 11025, 22050, 44100)

def _packet_ms(body) -> float:
    """Real play time of one Nellymoser packet (64-byte blocks of 256 samples); 0 = unknown."""
    if len(body) < 65:
        return 0.0
    fmt = body[0] >> 4
    if fmt not in (4, 5, 6):
        return 0.0
    rate = _NELLY_RATE.get(fmt) or _FLV_RATE[(body[0] >> 2) & 3]
    return (len(body) - 1) // 64 * 256_000 / rate

_REMOVED_RE = re.compile(
    r'<Message time="(\d+)"(?:(?!</Message>).)*?<!\[CDATA\[streamRemoved\]\]>'
    r'(?:(?!</Message>).)*?</Message>', re.S)
_ENTRY_RE = re.compile(
    r"<startTime><!\[CDATA\[(\d+)\]\]></startTime>.*?<streamName><!\[CDATA\[/?([^\]]+)\]\]>", re.S)

def stream_windows(zf: zipfile.ZipFile) -> dict[str, int]:
    """{stream name: ms it was live in the class}, for streams whose removal was logged."""
    try:
        xml = zf.read("indexstream.xml").decode("utf-8", "replace")
    except KeyError:
        return {}
    out = {}
    for msg in _REMOVED_RE.finditer(xml):
        for start, name in _ENTRY_RE.findall(msg.group(0)):
            out[name] = max(out.get(name, 0), int(msg.group(1)) - int(start))
    return out

def _undo_jump(data: bytes, tags: list, window_ms: int) -> bytes:
    """Pull back everything after a forward clock jump that overshoots the live window."""
    if window_ms <= 0 or len(tags) < 2:
        return data
    stamps = [ts for _, ts, _ in tags]
    excess = stamps[-1] - window_ms
    gap, at = max((b - a, i) for i, (a, b) in enumerate(zip(stamps, stamps[1:]), 1))
    if excess < 60_000 or gap < excess - 5000:
        return data
    excess = min(excess, gap)
    out = bytearray(data)
    for p, ts, _ in tags[at:]:
        t = max(stamps[at - 1], ts - excess)
        out[p + 4:p + 7] = (t & 0xFFFFFF).to_bytes(3, "big")
        out[p + 7] = t >> 24 & 0xFF
    return bytes(out)

def repair_clock(data: bytes, window_ms: int = 0) -> tuple[bytes, int, float]:
    """Re-stamp an FLV whose clock froze or jumped while it was being recorded.

    Connect sometimes writes every audio packet with the same timestamp, so ffmpeg
    drops the whole lecture as "0 seconds". The packets themselves are intact and
    their length gives the true time. Returns (data, lead_ms, audio_seconds);
    a healthy file comes back untouched with lead_ms 0 and audio_seconds 0.

    The clock can also leap hours ahead mid-lecture, which pushes the rest of the
    sound past the end of the class. window_ms (how long the stream was really live)
    exposes that; the leap is removed and lead_ms / audio_seconds stay 0.
    """
    if data[:3] != b"FLV":
        return data, 0, 0.0
    tags, pos = [], int.from_bytes(data[5:9], "big") + 4
    while pos + 11 <= len(data):
        size = int.from_bytes(data[pos + 1:pos + 4], "big")
        if pos + 11 + size > len(data):
            break
        ts = int.from_bytes(data[pos + 4:pos + 7], "big") | data[pos + 7] << 24
        ms = _packet_ms(data[pos + 11:pos + 11 + size]) if data[pos] == 8 else 0.0
        tags.append((pos, ts, ms))
        pos += 11 + size + 4
    voiced = [(ts, ms) for _, ts, ms in tags if ms]
    if not voiced:
        return data, 0, 0.0
    total = sum(ms for _, ms in voiced)
    if total < 1.5 * (voiced[-1][0] - voiced[0][0]) + 5000:
        return _undo_jump(data, [t for t in tags if t[2]], window_ms), 0, 0.0
    out, clock = bytearray(data), 0.0
    for p, ts, ms in tags:
        clock = max(clock, ts)
        t = int(clock)
        out[p + 4:p + 7] = (t & 0xFFFFFF).to_bytes(3, "big")
        out[p + 7] = t >> 24 & 0xFF
        clock += ms
    return bytes(out), voiced[0][0], total / 1000

def sound_only(data: bytes) -> bytes:
    """An FLV with nothing but its sound packets; b"" when it holds no sound.
    A microphone that stays quiet at first writes only status notes, and ffmpeg gives
    up looking for sound among them and refuses the whole mix."""
    if data[:3] != b"FLV":
        return b""
    pos = int.from_bytes(data[5:9], "big") + 4
    head, out = data[:pos], []
    while pos + 11 <= len(data):
        size = int.from_bytes(data[pos + 1:pos + 4], "big")
        end = pos + 11 + size + 4
        if data[pos] == 8 and size > 1:
            out.append(data[pos:end])
        pos = end
    return head + b"".join(out) if out else b""

def first_audio_ms(data: bytes) -> int:
    """Clock value of the first sound in an FLV; ffmpeg drops it, so the offset needs it."""
    pos = int.from_bytes(data[5:9], "big") + 4 if data[:3] == b"FLV" else len(data)
    while pos + 12 <= len(data):
        size = int.from_bytes(data[pos + 1:pos + 4], "big")
        if data[pos] == 8 and size > 1:
            return int.from_bytes(data[pos + 4:pos + 7], "big") | data[pos + 7] << 24
        pos += 11 + size + 4
    return 0

def _xml_total_seconds(zf, flv_names) -> float:
    """Total audio duration from the cameraVoip XML metadata (FLV ffprobe says N/A)."""
    total = 0.0
    for n in flv_names:
        try:
            d = zf.read(n.rsplit(".", 1)[0] + ".xml").decode("utf-8", "replace")
        except KeyError:
            continue
        m = re.search(r"onMetaData.*?<Number><!\[CDATA\[([\d.]+)\]\]>", d, re.S)
        if m:
            total += float(m.group(1))
    return total

def extract_audio(zf: zipfile.ZipFile, workdir: str, out_path: str, progress=None,
                  clean: bool = False) -> str | None:
    """Concatenate the main cameraVoip audio into out_path. progress(frac) 0..1.
    clean: for listening as it is; a video cleans the voice in its own last pass."""
    segs = main_audio_segments(zf)
    if not segs:
        return None
    os.makedirs(workdir, exist_ok=True)
    local, windows = [], stream_windows(zf)
    for s in segs:
        data = sound_only(repair_clock(zf.read(s), windows.get(s[:-4], 0))[0])
        if not data:
            continue
        p = os.path.join(workdir, os.path.basename(s))
        with open(p, "wb") as f:
            f.write(data)
        local.append(p)
    if not local:
        return None
    total = _xml_total_seconds(zf, segs)

    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if progress and total > 0:
        cmd += ["-progress", "pipe:1", "-nostats"]
    for p in local:
        cmd += ["-i", p]
    voice = VOICE_AF if clean else ""
    tail = "," + voice if voice else ""
    if len(local) == 1:
        cmd += ["-vn", *(["-af", voice] if voice else []), "-c:a", "aac", "-b:a", "96k", out_path]
    else:
        streams = "".join(f"[{i}:a]" for i in range(len(local)))
        cmd += ["-filter_complex", f"{streams}concat=n={len(local)}:v=0:a=1{tail}[a]",
                "-map", "[a]", "-c:a", "aac", "-b:a", "96k", out_path]

    if progress and total > 0:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        for line in proc.stdout:
            if line.startswith(("out_time_us=", "out_time_ms=")):
                try:
                    v = int(line.strip().split("=", 1)[1])
                    secs = v / (1e6 if "us=" in line else 1e3)
                    progress(max(0.0, min(1.0, secs / total)))
                except Exception:
                    pass
        proc.wait()
        if proc.returncode != 0:
            raise RuntimeError("ffmpeg audio failed")
    else:
        subprocess.run(cmd, check=True)
    return out_path

def duration_seconds(path: str) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", path],
        capture_output=True, text=True,
    ).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0
