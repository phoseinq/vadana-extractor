from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None

def init(path: str) -> None:
    global _conn
    fresh = not os.path.exists(path)
    _conn = sqlite3.connect(path, check_same_thread=False)
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.execute("PRAGMA busy_timeout=4000")
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            uid       INTEGER PRIMARY KEY,
            username  TEXT,
            name      TEXT,
            first_ts  INTEGER,
            last_ts   INTEGER,
            banned    INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS links(
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            uid     INTEGER,
            rec_id  TEXT,
            host    TEXT,
            token   TEXT,
            mode    TEXT,
            ok      INTEGER,
            ts      INTEGER);
        CREATE INDEX IF NOT EXISTS links_uid_ts ON links(uid, ts);
        CREATE TABLE IF NOT EXISTS link_log(
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            uid     INTEGER,
            url     TEXT,
            result  TEXT,
            ts      INTEGER);
        CREATE TABLE IF NOT EXISTS classes(
            key     TEXT PRIMARY KEY,
            host    TEXT,
            rec_id  TEXT,
            title   TEXT,
            course  TEXT,
            files   TEXT,
            at      INTEGER,
            ts      INTEGER);
    """)
    cols = [r[1] for r in _conn.execute("PRAGMA table_info(links)").fetchall()]
    for col in ("dl_bytes", "ul_bytes", "secs"):
        if col not in cols:
            _conn.execute(f"ALTER TABLE links ADD COLUMN {col} INTEGER DEFAULT 0")
    have = [r[1] for r in _conn.execute("PRAGMA table_info(classes)").fetchall()]
    for col in ("field", "subject", "why"):
        if col not in have:
            _conn.execute(f"ALTER TABLE classes ADD COLUMN {col} TEXT")
    _conn.commit()
    if fresh:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

def touch_user(uid: int, username: str | None, name: str | None) -> None:
    """Record/refresh a user on every interaction (keeps username/name current)."""
    now = int(time.time())
    with _lock:
        _conn.execute(
            "INSERT INTO users(uid,username,name,first_ts,last_ts) VALUES(?,?,?,?,?) "
            "ON CONFLICT(uid) DO UPDATE SET username=excluded.username, "
            "name=excluded.name, last_ts=excluded.last_ts",
            (uid, username or "", name or "", now, now))
        _conn.commit()

def add_link(uid: int, rec_id: str, host: str, token: str | None, mode: str, ok: bool,
             dl_bytes: int = 0, ul_bytes: int = 0, secs: float = 0) -> None:
    with _lock:
        _conn.execute(
            "INSERT INTO links(uid,rec_id,host,token,mode,ok,ts,dl_bytes,ul_bytes,secs) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uid, rec_id, host or "", token or "", mode, 1 if ok else 0, int(time.time()),
             int(dl_bytes or 0), int(ul_bytes or 0), int(secs or 0)))
        _conn.commit()

def log_link(uid: int, url: str) -> int:
    """Every link as it was sent, session included, for testing later; admins only."""
    with _lock:
        cur = _conn.execute("INSERT INTO link_log(uid,url,result,ts) VALUES(?,?,?,?)",
                            (uid, url, "", int(time.time())))
        _conn.commit()
        return cur.lastrowid

def link_result(log_id: int | None, result: str) -> None:
    if log_id:
        with _lock:
            _conn.execute("UPDATE link_log SET result=? WHERE id=?", (result[:300], log_id))
            _conn.commit()

def put_class(key: str, host: str, rec_id: str, title: str = "", course: str = "",
              files: list | None = None, at: int | None = None) -> None:
    """What a class is about, as far as its title and file names tell; keeps older facts."""
    with _lock:
        _conn.execute(
            "INSERT INTO classes(key,host,rec_id,title,course,files,at,ts) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
            "title=COALESCE(NULLIF(excluded.title,''),title), "
            "course=COALESCE(NULLIF(excluded.course,''),course), "
            "files=CASE WHEN excluded.files='[]' THEN files ELSE excluded.files END, "
            "at=COALESCE(excluded.at,at), ts=excluded.ts",
            (key, host, rec_id, title or "", course or "",
             json.dumps(files or [], ensure_ascii=False), at, int(time.time())))
        _conn.commit()

def class_subject(key: str) -> tuple[str, str] | None:
    """(field, subject) of a class; else that of the other sessions of its course code."""
    with _lock:
        r = _conn.execute("SELECT field,subject,course FROM classes WHERE key=?", (key,)).fetchone()
        if r and not r[1] and r[2]:
            same = _conn.execute("SELECT DISTINCT field,subject FROM classes WHERE course=? "
                                 "AND subject<>''", (r[2],)).fetchall()
            r = same[0] if len(same) == 1 else None
    return (r[0], r[1]) if r and r[1] else None

def class_files(key: str) -> tuple[str, list]:
    with _lock:
        r = _conn.execute("SELECT title,files FROM classes WHERE key=?", (key,)).fetchone()
    return (r[0] or "", json.loads(r[1] or "[]")) if r else ("", [])

def set_subject(key: str, field: str, subject: str) -> None:
    with _lock:
        _conn.execute("UPDATE classes SET field=?, subject=?, why='files' "
                      "WHERE key=? AND COALESCE(subject,'')=''", (field, subject, key))
        _conn.commit()

def set_ban(uid: int, banned: bool) -> None:
    now = int(time.time())
    with _lock:
        _conn.execute(
            "INSERT INTO users(uid,first_ts,last_ts,banned) VALUES(?,?,?,?) "
            "ON CONFLICT(uid) DO UPDATE SET banned=excluded.banned",
            (uid, now, now, 1 if banned else 0))
        _conn.commit()

def is_banned(uid: int) -> bool:
    with _lock:
        r = _conn.execute("SELECT banned FROM users WHERE uid=?", (uid,)).fetchone()
    return bool(r and r[0])

def get_user(uid: int) -> dict | None:
    with _lock:
        r = _conn.execute(
            "SELECT uid,username,name,first_ts,last_ts,banned FROM users WHERE uid=?",
            (uid,)).fetchone()
        cnt = _conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(ok),0), COALESCE(SUM(dl_bytes),0), "
            "COALESCE(SUM(ul_bytes),0) FROM links WHERE uid=?", (uid,)).fetchone()
    if not r:
        return None
    return {"uid": r[0], "username": r[1], "name": r[2], "first_ts": r[3],
            "last_ts": r[4], "banned": bool(r[5]), "links": cnt[0], "ok": cnt[1],
            "dl": cnt[2], "ul": cnt[3]}

def recent_links(uid: int, n: int = 5) -> list[dict]:
    with _lock:
        rows = _conn.execute(
            "SELECT rec_id,host,token,mode,ok,ts FROM links WHERE uid=? ORDER BY ts DESC LIMIT ?",
            (uid, n)).fetchall()
    return [{"rec_id": x[0], "host": x[1], "token": x[2], "mode": x[3],
             "ok": bool(x[4]), "ts": x[5]} for x in rows]

def search_users(q: str, n: int = 12) -> list[dict]:
    """Match by numeric id prefix, or @username / name substring (case-insensitive)."""
    q = (q or "").strip().lstrip("@")
    with _lock:
        if q.isdigit():
            rows = _conn.execute(
                "SELECT uid,username,name,banned FROM users WHERE CAST(uid AS TEXT) LIKE ? "
                "ORDER BY last_ts DESC LIMIT ?", (q + "%", n)).fetchall()
        elif q:
            like = "%" + q + "%"
            rows = _conn.execute(
                "SELECT uid,username,name,banned FROM users WHERE username LIKE ? OR name LIKE ? "
                "ORDER BY last_ts DESC LIMIT ?", (like, like, n)).fetchall()
        else:
            rows = _conn.execute(
                "SELECT uid,username,name,banned FROM users ORDER BY last_ts DESC LIMIT ?",
                (n,)).fetchall()
    return [{"uid": x[0], "username": x[1], "name": x[2], "banned": bool(x[3])} for x in rows]

def stats() -> dict:
    with _lock:
        u = _conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        b = _conn.execute("SELECT COUNT(*) FROM users WHERE banned=1").fetchone()[0]
        r = _conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(ok),0), COALESCE(SUM(dl_bytes),0), "
            "COALESCE(SUM(ul_bytes),0) FROM links").fetchone()
        modes = dict(_conn.execute("SELECT mode, COUNT(*) FROM links GROUP BY mode").fetchall())
    return {"users": u, "banned": b, "links": r[0], "ok": r[1], "fail": r[0] - r[1],
            "dl": r[2], "ul": r[3], "modes": modes}

def _demo() -> None:
    import tempfile
    p = os.path.join(tempfile.mkdtemp(), "t.db")
    init(p)
    touch_user(7, "swan", "🦢")
    add_link(7, "lk9l06g01mos", "https://vadavc30.ec.iau.ir", "abc123", "video", False)
    add_link(7, "l92cnur34luk", "https://vadavc30.ec.iau.ir", "xy", "video", True,
             dl_bytes=120_000_000, ul_bytes=70_000_000)
    u = get_user(7)
    assert u["uid"] == 7 and u["username"] == "swan" and u["links"] == 2 and u["ok"] == 1, u
    assert u["dl"] == 120_000_000 and u["ul"] == 70_000_000, u
    s = stats()
    assert s["users"] == 1 and s["links"] == 2 and s["ok"] == 1 and s["fail"] == 1, s
    assert s["dl"] == 120_000_000 and s["ul"] == 70_000_000 and s["modes"]["video"] == 2, s
    assert recent_links(7)[0]["rec_id"] == "l92cnur34luk"
    assert search_users("swan")[0]["uid"] == 7
    assert search_users("7")[0]["uid"] == 7
    n = log_link(7, "https://x.ir/pabc/?session=s1")
    link_result(n, "ok")
    assert _conn.execute("SELECT url,result FROM link_log").fetchall() == [("https://x.ir/pabc/?session=s1", "ok")]
    put_class("k", "h", "k", "Compiler", "12", ["a.pdf"], 5)
    put_class("k", "h", "k")
    assert _conn.execute("SELECT title,course,files,at FROM classes").fetchone() == ("Compiler", "12", '["a.pdf"]', 5)
    set_ban(7, True)
    assert is_banned(7) is True
    set_ban(7, False)
    assert is_banned(7) is False
    print("db ok:", stats())

if __name__ == "__main__":
    _demo()
