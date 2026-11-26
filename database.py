"""Async SQLite storage for BotCloner (stores metadata only, never raw bot tokens)."""

import time
from typing import Any, Dict, List, Optional

import aiosqlite

import config


async def init_db(db_path: Optional[str] = None) -> None:
    path = db_path or config.DB_PATH
    async with aiosqlite.connect(path) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                created_at REAL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS cloned_bots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                target_input TEXT NOT NULL,
                target_type TEXT NOT NULL,
                slug TEXT UNIQUE NOT NULL,
                project_dir TEXT NOT NULL,
                bot_username TEXT DEFAULT '',
                web_port INTEGER DEFAULT 0,
                pm2_name TEXT DEFAULT '',
                status TEXT DEFAULT 'ready',
                has_token INTEGER DEFAULT 0,
                menus_count INTEGER DEFAULT 0,
                created_at REAL
            )
            """
        )
        await db.commit()


async def upsert_user(
    user_id: int, first_name: str = "", username: str = "", db_path: Optional[str] = None
) -> None:
    path = db_path or config.DB_PATH
    async with aiosqlite.connect(path) as db:
        await db.execute(
            """
            INSERT INTO users (user_id, first_name, username, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                first_name = excluded.first_name,
                username = excluded.username
            """,
            (user_id, first_name, username, time.time()),
        )
        await db.commit()


async def create_clone_record(
    owner_id: int,
    target_input: str,
    target_type: str,
    slug: str,
    project_dir: str,
    web_port: int = 0,
    menus_count: int = 0,
    db_path: Optional[str] = None,
) -> int:
    path = db_path or config.DB_PATH
    async with aiosqlite.connect(path) as db:
        cur = await db.execute(
            """
            INSERT INTO cloned_bots (
                owner_id, target_input, target_type, slug, project_dir,
                web_port, pm2_name, status, has_token, menus_count, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ready', 0, ?, ?)
            """,
            (
                owner_id,
                target_input,
                target_type,
                slug,
                project_dir,
                web_port,
                f"clone-{slug}",
                menus_count,
                time.time(),
            ),
        )
        await db.commit()
        return cur.lastrowid


async def update_clone(clone_id: int, db_path: Optional[str] = None, **fields: Any) -> None:
    if not fields:
        return
    path = db_path or config.DB_PATH
    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [clone_id]
    async with aiosqlite.connect(path) as db:
        await db.execute(f"UPDATE cloned_bots SET {cols} WHERE id = ?", vals)
        await db.commit()


async def get_clone(clone_id: int, owner_id: Optional[int] = None, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    path = db_path or config.DB_PATH
    async with aiosqlite.connect(path) as db:
        db.row_factory = aiosqlite.Row
        if owner_id is not None:
            q = "SELECT * FROM cloned_bots WHERE id = ? AND owner_id = ?"
            params = (clone_id, owner_id)
        else:
            q = "SELECT * FROM cloned_bots WHERE id = ?"
            params = (clone_id,)
        async with db.execute(q, params) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_user_clones(owner_id: int, limit: int = 15, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    path = db_path or config.DB_PATH
    async with aiosqlite.connect(path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM cloned_bots WHERE owner_id = ? ORDER BY id DESC LIMIT ?",
            (owner_id, limit),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def find_running_clones_by_username(
    bot_username: str, exclude_id: int = 0, db_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    uname = (bot_username or "").strip().lstrip("@").lower()
    if not uname:
        return []
    path = db_path or config.DB_PATH
    async with aiosqlite.connect(path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM cloned_bots WHERE LOWER(bot_username) = ? AND status = 'running' AND id != ?",
            (uname, exclude_id),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def next_web_port(db_path: Optional[str] = None) -> int:
    path = db_path or config.DB_PATH
    async with aiosqlite.connect(path) as db:
        async with db.execute("SELECT COALESCE(MAX(web_port), 0) FROM cloned_bots") as cur:
            max_port = (await cur.fetchone())[0] or 0
    return max(config.BASE_WEB_PORT, int(max_port) + 1)
