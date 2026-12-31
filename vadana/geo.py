from __future__ import annotations

import ipaddress
import os
import socket
from bisect import bisect_right
from functools import lru_cache

@lru_cache(maxsize=1)
def _blocks():
    path = os.path.join(os.path.dirname(__file__), "ir.zone")
    with open(path, encoding="ascii") as f:
        nets = [ipaddress.ip_network(line.strip()) for line in f if line.strip()]
    spans = sorted((int(n.network_address), int(n.broadcast_address)) for n in nets)
    return [a for a, _ in spans], [b for _, b in spans]

def ip_in_iran(ip: str) -> bool:
    starts, ends = _blocks()
    n = int(ipaddress.IPv4Address(ip))
    i = bisect_right(starts, n) - 1
    return i >= 0 and n <= ends[i]

def in_iran(host: str) -> bool:
    """True when the server behind this name is in Iran. A name that does not resolve
    from here is judged by its ending: some Iranian names only resolve inside."""
    try:
        found = {a[4][0] for a in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)}
        return any(ip_in_iran(ip) for ip in found)
    except (OSError, ValueError):
        return host.lower().endswith(".ir")
