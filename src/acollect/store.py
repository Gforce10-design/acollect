"""보관: 응답과 같은 단일 정리 함수(netguard.sanitize_payload)를 거친 값만 저장한다. 원시 응답은 저장하지 않는다."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import netguard

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,            -- read | find | data | feed | crawl
  source TEXT NOT NULL,          -- 정제된 출처 URL(#fragment 제거) 또는 검색 질의
  fetched_at TEXT NOT NULL,      -- UTC ISO 시각
  engine TEXT NOT NULL,          -- 실제로 성공한 부품
  status TEXT NOT NULL,          -- 다른 곳 찾음(…) | 확인된 차이 없음(…) | 일부 | 미확인 | 결과 n건 | 차단 | 원천 오류 | 도구 오류 | 결과 없음
  content_sha256 TEXT,
  md_path TEXT,
  title TEXT,
  meta_json TEXT
);
CREATE INDEX IF NOT EXISTS items_source ON items(source);
CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(source, title, body);
CREATE TABLE IF NOT EXISTS feed_seen (    -- 이미 알린 피드 글. first_seen은 알린 시각
  feed TEXT NOT NULL, guid TEXT NOT NULL, first_seen TEXT NOT NULL, PRIMARY KEY(feed, guid)
);
CREATE TABLE IF NOT EXISTS feed_checked ( -- 피드마다 마지막으로 읽기에 성공한 시각
  feed TEXT PRIMARY KEY, at TEXT NOT NULL
);
"""


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        (self.root / "md").mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "meta.sqlite")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def _write_md(self, digest: str, data: bytes) -> str:
        path = self.root / "md" / digest[:2] / f"{digest}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(data)
        return str(path)

    def save(self, *, kind: str, source: str, engine: str, status: str,
             text: str | list | dict | None = None, title: str | None = None,
             meta: dict | None = None) -> dict:
        """원시 응답 바이트는 저장하지 않는다. source·title·meta 모두 단일 sanitize_payload를 거친다."""
        at = now_utc()
        clean_src = netguard.sanitize_payload({"source": source}, preserve_keys=frozenset())["source"]
        clean_title = netguard.sanitize_payload(title, preserve_keys=frozenset()) if title is not None else None
        clean_meta = netguard.sanitize_payload(meta or {}, preserve_keys=frozenset({"markdown"}))
        # read와 crawl의 공개 페이지 본문(text)은 정책상 유지하고, 목록/사전(find 결과 등)은 객체 상태로 정리한 뒤 JSON 직렬화한다.
        if kind in ("read", "crawl") or text is None:
            stored_text = text
        elif isinstance(text, (list, dict)):
            stored_text = json.dumps(netguard.sanitize_payload(text, preserve_keys=frozenset()), ensure_ascii=False)
        else:
            stored_text = netguard.sanitize_payload(text, preserve_keys=frozenset())
        body_bytes = (stored_text or "").encode("utf-8")
        digest = hashlib.sha256(body_bytes).hexdigest()
        md_path = self._write_md(digest, body_bytes) if stored_text is not None else None
        cur = self.db.execute(
            "INSERT INTO items(kind,source,fetched_at,engine,status,content_sha256,md_path,title,meta_json)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (kind, clean_src, at, engine, status, digest, md_path, clean_title,
             json.dumps(clean_meta, ensure_ascii=False)),
        )
        if stored_text:
            self.db.execute("INSERT INTO items_fts(rowid,source,title,body) VALUES(?,?,?,?)",
                            (cur.lastrowid, clean_src, clean_title or "", stored_text))
        self.db.commit()
        return {"id": cur.lastrowid, "source": clean_src, "fetched_at": at, "engine": engine,
                "status": status, "content_sha256": digest, "md_path": md_path}

    def feed_known(self, feed: str, guids: list[str]) -> set[str]:
        return {g for g in guids if self.db.execute("SELECT 1 FROM feed_seen WHERE feed=? AND guid=?", (feed, g)).fetchone()}

    def feed_checks(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT feed, at FROM feed_checked"))

    def feed_mark(self, feed: str, guids: list[str], at: str, checked: dict[str, str]) -> set[str]:
        """처음 알리는 글만 돌려준다. 확정(commit)은 부르는 쪽이 보관까지 마친 뒤에 한다."""
        new = {g for g in guids
               if self.db.execute("INSERT OR IGNORE INTO feed_seen(feed,guid,first_seen) VALUES(?,?,?)", (feed, g, at)).rowcount}
        self.db.executemany("INSERT INTO feed_checked(feed,at) VALUES(?,?)"
                            " ON CONFLICT(feed) DO UPDATE SET at=max(at,excluded.at)", checked.items())
        return new

    def search(self, query: str, limit: int = 20) -> list[dict]:
        rows = self.db.execute(
            "SELECT i.id,i.source,i.fetched_at,i.title,i.status FROM items_fts f JOIN items i ON i.id=f.rowid"
            " WHERE items_fts MATCH ? LIMIT ?", (query, limit)).fetchall()
        return [dict(zip(("id", "source", "fetched_at", "title", "status"), r)) for r in rows]
