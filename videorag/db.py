from __future__ import annotations

import atexit
import logging
import threading
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from videorag.config import ROOT, file_cameras, settings

log = logging.getLogger(__name__)

_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = ConnectionPool(
                    settings().database_url,
                    min_size=1,
                    max_size=max(4, settings().worker_threads + 2),
                    kwargs={"row_factory": dict_row, "autocommit": True},
                    open=True,
                )
                atexit.register(_close_pool)
    return _pool


def _close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close(timeout=2)
        _pool = None


@contextmanager
def conn() -> Iterator[psycopg.Connection]:
    with pool().connection() as c:
        yield c


def connect() -> psycopg.Connection:
    """A dedicated connection, for long-lived processes like the recorder."""
    return psycopg.connect(settings().database_url, row_factory=dict_row, autocommit=True)


def fetch_all(sql: str, params: Any = None) -> list[dict]:
    with conn() as c:
        return c.execute(sql, params).fetchall()


def fetch_one(sql: str, params: Any = None) -> dict | None:
    with conn() as c:
        return c.execute(sql, params).fetchone()


def execute(sql: str, params: Any = None) -> None:
    with conn() as c:
        c.execute(sql, params)


def migrate() -> list[str]:
    applied = []
    with connect() as c:
        c.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        done = {r["name"] for r in c.execute("SELECT name FROM schema_migrations").fetchall()}
        for f in sorted((ROOT / "sql").glob("*.sql")):
            if f.name in done:
                continue
            with c.transaction():
                c.execute(f.read_text())
                c.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
            applied.append(f.name)
    return applied


def sync_cameras() -> int:
    """Seed the cameras table from config/cameras.json once. After that the console manages cameras, so a camera
    removed there is not brought back by a restart."""
    with connect() as c:
        if c.execute("SELECT 1 FROM kv WHERE key = 'cameras:seeded'").fetchone():
            return 0
        cams = file_cameras()
        for cam in cams:
            c.execute(
                """INSERT INTO cameras (id, name, rtsp_url, timezone, enabled, config) VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO NOTHING""",
                (cam.id, cam.name, cam.rtsp_url, cam.timezone, cam.enabled, Jsonb(cam.recorder.__dict__)))
        c.execute("INSERT INTO kv (key, value) VALUES ('cameras:seeded', 'true') ON CONFLICT DO NOTHING")
    return len(cams)


__all__ = ["Jsonb", "conn", "connect", "execute", "fetch_all", "fetch_one", "migrate", "pool", "sync_cameras"]
