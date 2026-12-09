from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Set

from config import Config


class StateStorage:
    """SQLite-хранилище: обработанные сообщения, динамические настройки админки и статистика."""

    def __init__(self, db_path: Path, cfg: Config | None = None) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        if cfg is not None:
            self.seed_settings_from_config(cfg)

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS processed_items (
                    item_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    sender TEXT,
                    media_url TEXT,
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

    # ---------- Processed items ----------

    def is_processed(self, item_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "SELECT 1 FROM processed_items WHERE item_id = ? LIMIT 1",
                (item_id,),
            )
            return cur.fetchone() is not None

    def mark_processed(
        self,
        item_id: str,
        source: str,
        sender: str = "",
        media_url: str = "",
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO processed_items
                    (item_id, source, sender, media_url, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (item_id, source, sender, media_url, time.time()),
            )

    def count_processed(self, source: str | None = None) -> int:
        with self._lock:
            if source:
                cur = self._conn.execute(
                    "SELECT COUNT(*) FROM processed_items WHERE source = ?",
                    (source,),
                )
            else:
                cur = self._conn.execute(
                    "SELECT COUNT(*) FROM processed_items WHERE source NOT IN ('ig_seed', 'ig_self', 'ig_skipped')"
                )
            row = cur.fetchone()
            return int(row[0]) if row else 0

    def get_recent_items(self, limit: int = 10) -> List[Dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(
                """
                SELECT item_id, source, sender, media_url, created_at
                FROM processed_items
                WHERE source NOT IN ('ig_seed', 'ig_self', 'ig_skipped')
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            )
            rows = []
            for r in cur.fetchall():
                ts = datetime.fromtimestamp(float(r["created_at"])).strftime("%d.%m %H:%M")
                rows.append(
                    {
                        "item_id": r["item_id"],
                        "source": r["source"],
                        "sender": r["sender"] or "—",
                        "media_url": r["media_url"] or "",
                        "time_str": ts,
                    }
                )
            return rows

    # ---------- Meta ----------

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            cur = self._conn.execute("SELECT value FROM meta WHERE key = ? LIMIT 1", (key,))
            row = cur.fetchone()
            return str(row[0]) if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                (key, value),
            )

    # ---------- Dynamic runtime settings (Admin Panel) ----------

    def seed_settings_from_config(self, cfg: Config) -> None:
        defaults: Dict[str, Any] = {
            "ig_paused": False,
            "ig_download_reels": cfg.ig_download_reels,
            "ig_download_photos": cfg.ig_download_photos,
            "ig_download_albums": cfg.ig_download_albums,
            "ig_poll_min_seconds": cfg.ig_poll_min_seconds,
            "ig_poll_max_seconds": cfg.ig_poll_max_seconds,
            "link_enable_instagram": cfg.link_enable_instagram,
            "link_enable_yt_shorts": cfg.link_enable_yt_shorts,
            "link_enable_yt_video": cfg.link_enable_yt_video,
            "ytdlp_max_height": cfg.ytdlp_max_height,
            "log_show_sender": cfg.log_show_sender,
            "log_show_link": cfg.log_show_link,
            "log_show_size": cfg.log_show_size,
            "tg_large_file_mode": cfg.tg_large_file_mode,
            "extra_admin_ids": [],
        }
        with self._lock, self._conn:
            for key, value in defaults.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, json.dumps(value)),
                )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            cur = self._conn.execute("SELECT value FROM settings WHERE key = ? LIMIT 1", (key,))
            row = cur.fetchone()
            if row is None:
                return default
            try:
                return json.loads(row[0])
            except Exception:
                return default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (key, json.dumps(value)),
            )

    def toggle_setting(self, key: str) -> bool:
        current = bool(self.get_setting(key, False))
        new_val = not current
        self.set_setting(key, new_val)
        return new_val

    def get_all_admin_ids(self, cfg: Config) -> Set[int]:
        extra = self.get_setting("extra_admin_ids", []) or []
        return set(cfg.tg_admin_ids) | {int(x) for x in extra}

    def add_admin_id(self, user_id: int) -> None:
        extra = set(int(x) for x in (self.get_setting("extra_admin_ids", []) or []))
        extra.add(int(user_id))
        self.set_setting("extra_admin_ids", sorted(extra))

    def remove_admin_id(self, user_id: int) -> None:
        extra = set(int(x) for x in (self.get_setting("extra_admin_ids", []) or []))
        extra.discard(int(user_id))
        self.set_setting("extra_admin_ids", sorted(extra))

    def close(self) -> None:
        with self._lock:
            self._conn.close()
