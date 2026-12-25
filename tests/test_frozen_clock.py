from vadana.audio import repair_clock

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
