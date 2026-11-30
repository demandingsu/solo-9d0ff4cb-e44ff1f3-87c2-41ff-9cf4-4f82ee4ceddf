"""SQLite 连接管理与建表脚本。"""
from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator

SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS batches (
        id            INTEGER PRIMARY KEY,
        batch_no      TEXT NOT NULL UNIQUE,
        note          TEXT,
        state_version INTEGER NOT NULL DEFAULT 1,
        created_at    TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bodies (
        id          INTEGER PRIMARY KEY,
        batch_id    INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
        piece_no    TEXT NOT NULL,
        min_caliber REAL NOT NULL,
        max_caliber REAL NOT NULL,
        status      TEXT NOT NULL DEFAULT 'active',
        scrap_id    INTEGER,
        created_at  TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(batch_id, piece_no)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS lids (
        id        INTEGER PRIMARY KEY,
        batch_id  INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
        piece_no  TEXT NOT NULL,
        caliber   REAL NOT NULL,
        status    TEXT NOT NULL DEFAULT 'active',
        scrap_id  INTEGER,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(batch_id, piece_no)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS exclusions (
        id         INTEGER PRIMARY KEY,
        batch_id   INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
        body_id    INTEGER NOT NULL REFERENCES bodies(id) ON DELETE CASCADE,
        lid_id     INTEGER NOT NULL REFERENCES lids(id) ON DELETE CASCADE,
        attempt_id INTEGER,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(batch_id, body_id, lid_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS matched_sets (
        id         INTEGER PRIMARY KEY,
        batch_id   INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
        body_id    INTEGER NOT NULL UNIQUE REFERENCES bodies(id) ON DELETE CASCADE,
        lid_id     INTEGER NOT NULL UNIQUE REFERENCES lids(id) ON DELETE CASCADE,
        attempt_id INTEGER,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS attempts (
        id               INTEGER PRIMARY KEY,
        batch_id         INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
        body_piece_no    TEXT NOT NULL,
        lid_piece_no     TEXT NOT NULL,
        fit_ok           INTEGER NOT NULL,
        outcome          TEXT NOT NULL,
        reason_code      TEXT,
        reason           TEXT,
        expected_version INTEGER,
        observed_version INTEGER NOT NULL,
        max_sets_before  INTEGER,
        max_sets_if_done INTEGER,
        created_at       TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS scrap_records (
        id                      INTEGER PRIMARY KEY,
        batch_id                INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
        piece_kind              TEXT NOT NULL,
        piece_id                INTEGER NOT NULL,
        piece_no                TEXT NOT NULL,
        reference_attempt_id    INTEGER NOT NULL REFERENCES attempts(id),
        reference_body_piece_no TEXT NOT NULL,
        reference_lid_piece_no  TEXT NOT NULL,
        set_was_broken          INTEGER NOT NULL,
        broken_set_attempt_id   INTEGER,
        returned_piece_kind     TEXT,
        returned_piece_id       INTEGER,
        returned_piece_no       TEXT,
        state_version           INTEGER NOT NULL,
        created_at              TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
]


def get_db_path() -> str:
    return os.environ.get("TEAPOT_DB", "data/teapot.db")


def connect(db_path: str | None = None) -> sqlite3.Connection:
    """打开一个 SQLite 连接（每次请求一个），并打开 WAL 与外键。"""
    path = db_path or get_db_path()
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    # isolation_level=None：关闭隐式事务，由写操作显式 BEGIN IMMEDIATE 控制
    conn = sqlite3.connect(
        path, timeout=30, check_same_thread=False, isolation_level=None
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def init_db(conn: sqlite3.Connection) -> None:
    # autocommit 模式下 DDL 直接生效，无需显式事务
    for statement in SCHEMA_STATEMENTS:
        conn.execute(statement)
    # 兼容旧库：早期版本的 bodies/lids 没有报损状态列，补上并回填默认值
    for table in ("bodies", "lids"):
        cols = _table_columns(conn, table)
        if "status" not in cols:
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN status TEXT NOT NULL DEFAULT 'active'"
            )
        if "scrap_id" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN scrap_id INTEGER")


def get_conn() -> Iterator[sqlite3.Connection]:
    """FastAPI 依赖：请求级连接。

    autocommit 模式下普通 SELECT 不会持有长事务快照，每次读都能看到
    其他连接已提交的最新已入账状态；写操作则显式 BEGIN IMMEDIATE。
    """
    conn = connect()
    try:
        init_db(conn)
        yield conn
    finally:
        conn.close()
