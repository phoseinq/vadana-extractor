from __future__ import annotations

import hashlib
import html
import io
import ipaddress
import os
import re
import shutil
import socket
import threading
import time
import zipfile
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse, parse_qs

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

_DOMAIN_RE = re.compile(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")

def _public_host(host: str) -> bool:
    """True only for a routable public domain or IP. Blocks localhost and private /
    reserved / loopback / link-local ranges, so a crafted link can never make the
    server reach internal services (SSRF)."""
    if not host or host.lower() == "localhost" or host.endswith((".local", ".internal", ".lan")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return bool(_DOMAIN_RE.fullmatch(host))

_PORTS = {None, 80, 443, 8080, 8443}
MAX_PACKAGE = 900 * 1024 * 1024
MAX_UNPACKED = 6 * 1024 ** 3
CONNECT_S = 5
PARTS, PARALLEL_FROM = 4, 6 * 1024 * 1024
VIDEO_PARTS = 8
MAX_SHARED_VIDEO = 1900 * 1024 * 1024
DISK_SPARE = 1024 ** 3
MAX_XML = 300 * 1024 * 1024

def resolves_public(host: str) -> bool:
    """False when a public-looking name points at an internal address (SSRF).
    A name we cannot resolve here passes: Iran-only names go through the proxy."""
    if not _public_host(host):
        return False
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return True
    return all(ipaddress.ip_address(a[4][0].split("%")[0]).is_global for a in found)

class _SafeSession(requests.Session):
    """Follows redirects only to public addresses."""

    def get_redirect_target(self, resp):
        url = super().get_redirect_target(resp)
        if url:
            u = urlparse(urljoin(resp.url, url))
            if u.scheme not in ("http", "https") or not resolves_public(u.hostname or ""):
                raise RuntimeError("redirect to a non-public address blocked")
        return url

def check_package(zf: zipfile.ZipFile) -> zipfile.ZipFile:
    """Refuse a package that would unpack to something absurd (zip bomb)."""
    infos = zf.infolist()
    if (sum(i.file_size for i in infos) > MAX_UNPACKED
            or any(i.file_size > MAX_XML for i in infos if i.filename.lower().endswith(".xml"))):
        raise RuntimeError("package too large")
    return zf

def is_valid_recording(rec: "Recording") -> bool:
    """The input filter for every entry point (bot, API, CLIs). Accepts any Adobe
    Connect host — it isn't tied to IAU/Vadana — but the host must be a *public*
    domain/IP (never an internal address: SSRF), and the recording id and session
    token must be alphanumeric (no path-traversal or URL/header tricks)."""
    u = urlparse(rec.host or "")
    if u.scheme not in ("http", "https"):
        return False
    try:
        port_ok = u.port in _PORTS
    except ValueError:
        return False
    return bool(
        port_ok and not u.username
        and _public_host(u.hostname or "")
        and re.fullmatch(r"[A-Za-z0-9_-]+", rec.rec_id or "")
        and re.fullmatch(r"[A-Za-z0-9_-]*", rec.token or "")
    )

@dataclass
class Recording:
    """A recording identified by host, id and the session token from its URL."""
    host: str
    rec_id: str
    token: str

    @property
    def base_url(self) -> str:
        return f"{self.host}/{self.rec_id}/"

    @property
    def key(self) -> str:
        """Identity for caches and buttons. IAU ids are unique across its servers;
        elsewhere two hosts can use the same id, so the host is part of the key."""
        name = (urlparse(self.host).hostname or "").lower()
        if name.endswith(".ec.iau.ir"):
            return self.rec_id
        return f"{self.rec_id[:24]}-{hashlib.sha1(f'{name}/{self.rec_id}'.encode()).hexdigest()[:10]}"

def _path_id(path: str) -> str:
    """The recording id of a Connect path: /<id>/, /<id>/output/..., /_a7/<id>/..."""
    segs = [p for p in path.split("/") if p and not re.fullmatch(r"_a\d+", p)]
    if len(segs) > 1 and segs[1] not in ("output", "default", "source"):
        return ""
    return segs[0] if segs else ""

def parse_recording_url(url: str) -> Recording:
    """Accepts a full recording URL (preferably still carrying ?session=...), also a
    login or player page that carries the recording in next= / urlPath=."""
    u = urlparse(url.rstrip(".,;،)]}>»\"'"))
    host = f"{u.scheme}://{u.netloc}" if u.scheme else "https://" + url.split("/")[0]
    q = parse_qs(u.query)
    token = q.get("session", [""])[0]
    path = u.path
    if path.startswith("/system/"):
        inner = urlparse((q.get("next") or q.get("urlPath") or [""])[0])
        path = inner.path
        token = token or parse_qs(inner.query).get("session", [""])[0]
    return Recording(host=host, rec_id=_path_id(path), token=token)

_EVENT_SCO_RE = re.compile(r"eventSco\s*=\s*['\"](\d+)['\"]")

def pick_newest_archive_path(sco_contents_xml: str) -> str | None:
    """From a sco-contents (filter-icon=archive) response, the url-path id of the
    newest recording (highest sco-id), or None when the room has no recordings."""
    best = None
    for m in re.finditer(r"<sco[\s>][^>]*sco-id=\"(\d+)\"(.*?)</sco>", sco_contents_xml, re.S):
        up = re.search(r"<url-path>/([^<>/]+)/</url-path>", m.group(2))
        if up:
            sid = int(m.group(1))
            if best is None or sid > best[0]:
                best = (sid, up.group(1))
    return best[1] if best else None

def resolve_room_recording(rec: Recording, proxy: str | None = None) -> str | None:
    """Some links (IAU summer-term) point at the meeting *room* — an uppercase
    urlPath like /VDNS.../ whose offline zip is just room state, not a recording.
    Read the room page's eventSco and ask the server for the room's newest archive
    child; returns that recording's url-path id, or None if this isn't a room."""
    c = ConnectClient(rec.host, rec.token, proxy=proxy)
    try:
        page = c.get(f"/{rec.rec_id}/?proto=true", timeout=60).text
        m = _EVENT_SCO_RE.search(page)
        if not m:
            return None
        xml = c.get(f"/api/xml?action=sco-contents&sco-id={m.group(1)}&filter-icon=archive",
                    timeout=60).text
        return pick_newest_archive_path(xml)
    except Exception:
        return None

class ConnectClient:
    """Thin authenticated HTTP client for one Adobe Connect host."""

    def __init__(self, host: str, token: str, proxy: str | None = None):
        """proxy: optional HTTP/SOCKS proxy for reaching the (Iran-only) server,
        e.g. "socks5://user:pass@1.2.3.4:1080" or "http://1.2.3.4:8080".
        Used when the bot runs abroad and must route Vadana traffic via Iran."""
        self.host = host.rstrip("/")
        self.token = token
        s = _SafeSession()
        s.verify = False
        s.cookies.set("BREEZESESSION", token)
        s.headers.update({"User-Agent": "Mozilla/5.0"})
        if proxy:
            s.proxies.update({"http": proxy, "https": proxy})
        self.session = s

    def _full(self, path: str) -> str:
        u = f"{self.host}{path if path.startswith('/') else '/' + path}"
        if not self.token:
            return u
        return f"{u}{'&' if '?' in u else '?'}session={self.token}"

    def get(self, path: str, timeout=180, tries: int = 6, **kw) -> requests.Response:
        """GET that does not wait on a dead connection. From abroad about one TLS
        handshake in four hangs for ever while a good one takes under a second, so
        connecting gets CONNECT_S and is tried again; a slow answer is left alone."""
        read = timeout[1] if isinstance(timeout, tuple) else timeout
        for i in range(tries):
            began = time.monotonic()
            try:
                return self.session.get(self._full(path), timeout=(CONNECT_S, read), **kw)
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
                if i + 1 >= tries or time.monotonic() - began >= read:
                    raise
                time.sleep(0.3)

    _RETRY = (requests.exceptions.ConnectionError, requests.exceptions.Timeout,
              requests.exceptions.ChunkedEncodingError, urllib3.exceptions.ProtocolError)

    def _download_parts(self, path: str, total: int, progress=None) -> bytes | None:
        """The file in PARTS pieces at once: one connection from Iran is much slower
        than the line. None when anything is off; the caller then takes it in one go."""
        step = -(-total // PARTS)
        got = [0] * PARTS

        def part(i):
            first, last = i * step, min(total, (i + 1) * step) - 1
            out = bytearray()
            with self.get(path, timeout=(20, 60), stream=True,
                          headers={"Range": f"bytes={first}-{last}"}) as r:
                if r.status_code != 206:
                    raise RuntimeError("no ranges")
                for chunk in r.iter_content(65536):
                    out += chunk
                    got[i] = len(out)
                    if len(out) > last - first + 1:
                        raise RuntimeError("wrong range")
                    if progress:
                        progress(min(sum(got), total), total)
            if len(out) != last - first + 1:
                raise RuntimeError("short range")
            return bytes(out)

        try:
            with ThreadPoolExecutor(PARTS) as pool:
                data = b"".join(pool.map(part, range(PARTS)))
        except Exception:
            return None
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                return data if zf.testzip() is None else None
        except Exception:
            return None

    def download_shared_video(self, content_id: str, out_path: str, progress=None) -> str:
        """The video a presenter played: its folder comes as a zip, too big for memory.
        progress(downloaded, total) may raise to stop the download."""
        path = f"/{content_id}/output/{content_id}.zip?download=zip"
        with self.get(path, timeout=(20, 180), stream=True, headers={"Range": "bytes=0-0"}) as r:
            size = re.search(r"/(\d+)$", r.headers.get("content-range", ""))
            if r.status_code != 206 or not size:
                raise RuntimeError("shared video is not available")
        total = int(size[1])
        if total > MAX_SHARED_VIDEO:
            raise RuntimeError("shared video too large")
        if shutil.disk_usage(os.path.dirname(os.path.abspath(out_path))).free < 2 * total + DISK_SPARE:
            raise RuntimeError("no room for the shared video")
        packed = out_path + ".zip"
        got, stopped, step = {}, threading.Event(), -(-total // VIDEO_PARTS)

        def piece(first):
            size, idle = min(total - first, step), 0
            got[first] = 0
            while got[first] < size and not stopped.is_set():
                before = got[first]
                try:
                    with self.get(path, timeout=(20, 120), stream=True, headers={
                            "Range": f"bytes={first + before}-{first + size - 1}"}) as r, open(packed, "r+b") as f:
                        if r.status_code != 206:
                            raise RuntimeError("shared video is not available")
                        f.seek(first + before)
                        for chunk in r.iter_content(262144):
                            if stopped.is_set():
                                return
                            if got[first] + len(chunk) > size:
                                raise RuntimeError("wrong range")
                            f.write(chunk)
                            got[first] += len(chunk)
                except self._RETRY:
                    pass
                idle = idle + 1 if got[first] == before else 0
                if idle == 4:
                    raise requests.exceptions.ConnectionError("shared video stopped coming")
                if got[first] < size:
                    time.sleep(2)

        try:
            with open(packed, "wb") as f:
                f.truncate(total)
            with ThreadPoolExecutor(VIDEO_PARTS) as pool:
                jobs = [pool.submit(piece, i) for i in range(0, total, step)]
                try:
                    while True:
                        done, waiting = wait(jobs, timeout=1, return_when=FIRST_EXCEPTION)
                        for j in done:
                            j.result()
                        if progress:
                            progress(sum(list(got.values())), total)
                        if not waiting:
                            break
                except BaseException:
                    stopped.set()
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise
            with zipfile.ZipFile(packed) as zf:
                names = [i for i in zf.infolist() if i.filename.lower().endswith(".mp4")]
                if not names:
                    raise RuntimeError("no video in the shared folder")
                best = max(names, key=lambda i: i.file_size)
                if best.file_size > MAX_SHARED_VIDEO:
                    raise RuntimeError("shared video too large")
                with zf.open(best) as src, open(out_path, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
        finally:
            if os.path.exists(packed):
                os.remove(packed)
        return out_path

    def download_package_bytes(self, rec_id: str, progress=None, attempts: int = 3) -> bytes:
        """The offline recording ZIP: /<id>/output/<id>.zip?download=zip

        progress(downloaded_bytes, total_bytes) is called while streaming.
        Retries up to `attempts` times on a dropped connection (the Iran backhaul
        blips), backing off a little longer each time."""
        path = f"/{rec_id}/output/{rec_id}.zip?download=zip"
        for i in range(attempts):
            try:
                r = self.get(path, timeout=(20, 180), stream=True)
                if r.status_code != 200:
                    raise RuntimeError(f"could not download package (HTTP {r.status_code}). Session expired?")
                total = int(r.headers.get("content-length", 0))
                if total > MAX_PACKAGE:
                    raise RuntimeError("package too large")
                if (total >= PARALLEL_FROM and r.headers.get("accept-ranges") == "bytes"
                        and "content-encoding" not in r.headers):
                    r.close()
                    data = self._download_parts(path, total, progress)
                    if data:
                        return data
                    r = self.get(path, timeout=(20, 180), stream=True)
                buf = io.BytesIO()
                got = 0
                for chunk in r.iter_content(65536):
                    if not chunk:
                        continue
                    buf.write(chunk)
                    got += len(chunk)
                    if got > MAX_PACKAGE:
                        raise RuntimeError("package too large")
                    if progress:
                        progress(got, total)
                data = buf.getvalue()
                if data[:2] != b"PK":
                    raise RuntimeError("not a package (session expired or login page returned).")
                return data
            except self._RETRY:
                if i + 1 >= attempts:
                    raise
                time.sleep(2 * (i + 1))

    def answers(self, rec_id: str) -> int:
        """How well the server answers on this client's route: 3 the package itself,
        2 a normal page, 1 a refusal (403, 5xx), 0 nothing at all."""
        try:
            r = self.get(f"/{rec_id}/output/{rec_id}.zip?download=zip", timeout=(6, 10), stream=True)
        except Exception:
            try:
                r = self.get("/", timeout=(5, 6), stream=True)
            except Exception:
                return 0
        with r:
            if r.status_code == 403 or r.status_code >= 500:
                return 1
            kind = r.headers.get("content-type", "").lower()
            return 3 if r.status_code == 200 and "html" not in kind and "xml" not in kind else 2

    def class_info(self, rec_id: str) -> dict:
        """{"name": ..., "at": ..., "course": <code>} from the title of the class page, as far as known.
        IAU titles are "vdns<start time>c<course>rm<room>_<n>": a time, not a name."""
        r = self.get(f"/{rec_id}/?proto=true", timeout=20, stream=True)
        with r:
            page = next(r.iter_content(60000), b"").decode("utf-8", "replace")
        m = re.search(r"<title>\s*(.*?)\s*</title>", page, re.S | re.I)
        title = re.sub(r"\s+", " ", html.unescape(m.group(1))).strip() if m else ""
        t = re.match(r"vdns(\d{10})c(\d+)", title)
        if t:
            return {"at": int(t.group(1)), "course": t.group(2)}
        if not title or re.search(r"adobe connect|not found|not authorized|login|error|\b50\d\b", title, re.I):
            return {}
        return {"name": title[:60]}

    def why_refused(self, rec_id: str) -> str:
        """After a refused download: "login", "gone", "nodownload" (the class opens
        but its download is closed) or "notconnect"."""
        r = self.get(f"/{rec_id}/", timeout=30, stream=True)
        body = next(r.iter_content(60000), b"")
        r.close()
        text = body.decode("utf-8", "replace")
        m = re.search(r"<title>\s*(.*?)\s*</title>", text, re.S | re.I)
        title = (m.group(1) if m else "").lower()
        if not re.search(r"breeze|adobe connect|/common/scripts/", text, re.I):
            return "notconnect"
        if "not found" in title:
            return "gone"
        if "login" in title or "not authorized" in title or "loginPage" in text:
            return "login"
        return "nodownload"

    def open_package(self, rec_id: str, progress=None) -> zipfile.ZipFile:
        return zipfile.ZipFile(io.BytesIO(self.download_package_bytes(rec_id, progress)))

def read_member(zf: zipfile.ZipFile, name: str, encoding: str | None = "utf-8"):
    """Read one file from the package; text by default, bytes if encoding=None."""
    data = zf.read(name)
    return data.decode(encoding, "replace") if encoding else data
