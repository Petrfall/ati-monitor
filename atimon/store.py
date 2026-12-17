"""Память монитора: файл базы SQLite на диске.

Таблицы:
  tender — все тендеры, которые монитор видел, и как они выглядели в
           последний раз (чтобы заметить изменения);
  outbox — очередь сообщений. Сообщение сначала записывается сюда, и
           только потом отправляется. Запись тендера и запись сообщения
           сохраняются одним действием: либо обе, либо ни одной.
           Поэтому если программа упадёт, сообщение не потеряется, а
           после перезапуска не уйдёт второй раз;
  geo    — названия городов и регионов, чтобы не спрашивать биржу снова;
  meta   — служебное: был ли первый запуск, справочники биржи.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tender (
    id          INTEGER PRIMARY KEY,
    snapshot    TEXT NOT NULL,          -- JSON тендера с биржи
    first_seen  REAL NOT NULL,
    last_seen   REAL NOT NULL,
    baseline    INTEGER NOT NULL,       -- 1: был до первого запуска, не рассылался
    matched     INTEGER NOT NULL,       -- 1: прошёл отбор
    reason      TEXT,                   -- почему не прошёл
    gone        INTEGER NOT NULL DEFAULT 0  -- пропал из активных, итог сообщён
);
CREATE TABLE IF NOT EXISTS outbox (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tender_id  INTEGER NOT NULL,
    kind       TEXT NOT NULL,           -- new | change | gone
    text       TEXT NOT NULL,
    created    REAL NOT NULL,
    sent       REAL,
    attempts   INTEGER NOT NULL DEFAULT 0,
    error      TEXT
);
CREATE TABLE IF NOT EXISTS geo (
    kind TEXT NOT NULL, id INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (kind, id)
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


class Store:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    # --- meta -----------------------------------------------------------
    def get(self, k: str) -> str | None:
        r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r[0] if r else None

    def put(self, k: str, v: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, v))

    # --- tenders --------------------------------------------------------
    def known(self) -> dict[int, sqlite3.Row]:
        return {r["id"]: r for r in self.db.execute("SELECT * FROM tender")}

    def save(self, t: dict, *, baseline: bool, matched: bool,
             reason: str | None) -> None:
        now = time.time()
        self.db.execute(
            """INSERT INTO tender (id, snapshot, first_seen, last_seen,
                                   baseline, matched, reason)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET snapshot=excluded.snapshot,
                   last_seen=excluded.last_seen, matched=excluded.matched,
                   reason=excluded.reason, gone=0""",
            (t["id"], json.dumps(t, ensure_ascii=False), now, now,
             int(baseline), int(matched), reason))

    def touch(self, ids: list[int]) -> None:
        now = time.time()
        self.db.executemany("UPDATE tender SET last_seen=? WHERE id=?",
                            [(now, i) for i in ids])

    def mark_gone(self, tender_id: int, snapshot: dict | None) -> None:
        if snapshot is not None:
            self.db.execute("UPDATE tender SET gone=1, snapshot=? WHERE id=?",
                            (json.dumps(snapshot, ensure_ascii=False),
                             tender_id))
        else:
            self.db.execute("UPDATE tender SET gone=1 WHERE id=?",
                            (tender_id,))

    # --- outbox ---------------------------------------------------------
    def enqueue(self, tender_id: int, kind: str, text: str) -> None:
        self.db.execute(
            "INSERT INTO outbox (tender_id, kind, text, created) "
            "VALUES (?,?,?,?)", (tender_id, kind, text, time.time()))

    def pending(self) -> list[sqlite3.Row]:
        return list(self.db.execute(
            "SELECT * FROM outbox WHERE sent IS NULL ORDER BY id"))

    def sent(self, msg_id: int) -> None:
        self.db.execute("UPDATE outbox SET sent=?, error=NULL WHERE id=?",
                        (time.time(), msg_id))
        self.db.commit()

    def failed(self, msg_id: int, err: str) -> None:
        self.db.execute(
            "UPDATE outbox SET attempts=attempts+1, error=? WHERE id=?",
            (err[:500], msg_id))
        self.db.commit()

    # --- geo ------------------------------------------------------------
    def geo_get(self, kind: str, ids: set[int]) -> dict[int, dict]:
        if not ids:
            return {}
        q = ",".join("?" * len(ids))
        rows = self.db.execute(
            f"SELECT id, data FROM geo WHERE kind=? AND id IN ({q})",
            (kind, *ids))
        return {r[0]: json.loads(r[1]) for r in rows}

    def geo_put(self, kind: str, items: dict[int, dict]) -> None:
        self.db.executemany(
            "INSERT OR REPLACE INTO geo VALUES (?,?,?)",
            [(kind, i, json.dumps(d, ensure_ascii=False))
             for i, d in items.items()])

    def commit(self) -> None:
        self.db.commit()
