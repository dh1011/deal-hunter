"""SQLite storage for watches, price history and seen feed items."""

import os
import sqlite3
import time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS watches (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL CHECK (kind IN ('page', 'feed')),
    name          TEXT NOT NULL,
    url           TEXT NOT NULL,
    target_price  REAL NOT NULL,
    keywords      TEXT NOT NULL DEFAULT '',
    selector      TEXT NOT NULL DEFAULT '',
    currency      TEXT NOT NULL DEFAULT '$',
    active        INTEGER NOT NULL DEFAULT 1,
    last_price    REAL,
    last_method   TEXT,
    last_checked  REAL,
    last_error    TEXT,
    alerted_price REAL,
    created_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS price_history (
    watch_id   INTEGER NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
    price      REAL NOT NULL,
    checked_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_history ON price_history (watch_id, checked_at);
CREATE TABLE IF NOT EXISTS alerts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id   INTEGER,
    title      TEXT NOT NULL,
    url        TEXT NOT NULL,
    price      REAL NOT NULL,
    target     REAL NOT NULL,
    currency   TEXT NOT NULL DEFAULT '$',
    verdict    TEXT NOT NULL DEFAULT '',
    delivered  TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chat (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    role       TEXT NOT NULL,
    text       TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS feed_judged (
    watch_id INTEGER NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
    guid     TEXT NOT NULL,
    relevant INTEGER NOT NULL,
    price    REAL,
    PRIMARY KEY (watch_id, guid)
);
CREATE TABLE IF NOT EXISTS feed_seen (
    watch_id INTEGER NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
    guid     TEXT NOT NULL,
    PRIMARY KEY (watch_id, guid)
);
"""


def _path() -> str:
    return os.environ.get("DB_PATH", "data/deals.db")


@contextmanager
def connect():
    path = _path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init() -> None:
    with connect() as c:
        c.execute("PRAGMA journal_mode = WAL")
        c.executescript(SCHEMA)


def add_watch(kind, name, url, target_price, keywords="", selector="", currency="$") -> int:
    with connect() as c:
        cur = c.execute(
            "INSERT INTO watches (kind, name, url, target_price, keywords, selector, currency, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, name, url, float(target_price), keywords, selector, currency or "$", time.time()),
        )
        return cur.lastrowid


def list_watches(active_only=False) -> list[dict]:
    q = "SELECT * FROM watches" + (" WHERE active = 1" if active_only else "") + " ORDER BY id"
    with connect() as c:
        return [dict(r) for r in c.execute(q)]


def get_watch(watch_id: int) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT * FROM watches WHERE id = ?", (watch_id,)).fetchone()
        return dict(row) if row else None


def delete_watch(watch_id: int) -> bool:
    with connect() as c:
        return c.execute("DELETE FROM watches WHERE id = ?", (watch_id,)).rowcount > 0


UPDATABLE = {"name", "target_price", "keywords", "selector", "currency", "active", "last_price",
             "last_method", "last_checked", "last_error", "alerted_price"}


def update_watch(watch_id: int, **fields) -> None:
    bad = set(fields) - UPDATABLE
    if bad:
        raise ValueError(f"cannot update {bad}")
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE watches SET {cols} WHERE id = ?", (*fields.values(), watch_id))


def add_history(watch_id: int, price: float) -> None:
    with connect() as c:
        c.execute("INSERT INTO price_history VALUES (?, ?, ?)", (watch_id, price, time.time()))


def history(watch_id: int, limit=60) -> list[dict]:
    with connect() as c:
        rows = c.execute(
            "SELECT price, checked_at FROM price_history WHERE watch_id = ?"
            " ORDER BY checked_at DESC LIMIT ?", (watch_id, limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


def max_price(watch_id: int) -> float | None:
    with connect() as c:
        row = c.execute("SELECT MAX(price) FROM price_history WHERE watch_id = ?", (watch_id,)).fetchone()
        return row[0]


def unseen_guids(watch_id: int, guids: list[str]) -> set[str]:
    with connect() as c:
        seen = {r[0] for r in c.execute("SELECT guid FROM feed_seen WHERE watch_id = ?", (watch_id,))}
    return set(guids) - seen


def mark_seen(watch_id: int, guids) -> None:
    with connect() as c:
        c.executemany("INSERT OR IGNORE INTO feed_seen VALUES (?, ?)", [(watch_id, g) for g in guids])


def add_alert(watch_id, title, url, price, target, currency, verdict, delivered) -> None:
    with connect() as c:
        c.execute("INSERT INTO alerts (watch_id, title, url, price, target, currency, verdict, delivered, created_at)"
                  " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (watch_id, title, url, price, target, currency, verdict, delivered, time.time()))


def recent_alerts(limit=10) -> list[dict]:
    with connect() as c:
        return [dict(r) for r in c.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))]


def add_chat(role: str, text: str) -> None:
    with connect() as c:
        c.execute("INSERT INTO chat (role, text, created_at) VALUES (?, ?, ?)", (role, text, time.time()))


def recent_chat(limit=8) -> list[dict]:
    with connect() as c:
        rows = c.execute("SELECT * FROM chat ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in reversed(rows)]


def judged(watch_id: int) -> dict[str, tuple[bool, float | None]]:
    with connect() as c:
        return {r[0]: (bool(r[1]), r[2]) for r in
                c.execute("SELECT guid, relevant, price FROM feed_judged WHERE watch_id = ?", (watch_id,))}


def save_judged(watch_id: int, rows) -> None:
    with connect() as c:
        c.executemany("INSERT OR REPLACE INTO feed_judged VALUES (?, ?, ?, ?)",
                      [(watch_id, g, int(rel), price) for g, rel, price in rows])
