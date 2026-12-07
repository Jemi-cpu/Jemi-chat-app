"""
CSC 423 - PeerWire Embedded SQL Database (SQLite3)
================================================
Uses Python's built-in `sqlite3` module to execute real SQL queries against
a serverless single-file database (`data/peerwire.db`), requiring zero external
database server setup.

Tables:
  1. users    - Registered usernames and salted PBKDF2-HMAC-SHA256 password hashes.
  2. messages - Public room message history for #general, #study-group, etc.
"""

import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Dict, List, Optional


class PeerWireDB:
    """Thread-safe SQLite database wrapper for users and room messages."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self.lock = threading.RLock()
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self.lock:
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    username_key TEXT PRIMARY KEY,
                    username     TEXT NOT NULL,
                    salt_hex     TEXT NOT NULL,
                    hash_hex     TEXT NOT NULL,
                    created_at   TEXT NOT NULL
                )
                """
            )
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    room       TEXT NOT NULL,
                    sender     TEXT NOT NULL,
                    content    TEXT NOT NULL,
                    timestamp  TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            self.conn.commit()

    def get_user(self, username: str) -> Optional[Dict[str, str]]:
        """Fetch an account row by case-insensitive username using SQL SELECT."""
        with self.lock:
            row = self.conn.execute(
                "SELECT username_key, username, salt_hex, hash_hex FROM users WHERE username_key = ?",
                (username.lower(),),
            ).fetchone()
        return dict(row) if row else None

    def create_user(self, username: str, salt_hex: str, hash_hex: str) -> bool:
        """Insert a new user account using SQL INSERT. Returns False if it already exists."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.lock:
            try:
                self.conn.execute(
                    """
                    INSERT INTO users (username_key, username, salt_hex, hash_hex, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (username.lower(), username, salt_hex, hash_hex, now),
                )
                self.conn.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def save_message(self, room: str, sender: str, content: str, timestamp: str) -> None:
        """Persist a public room message using SQL INSERT."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                """
                INSERT INTO messages (room, sender, content, timestamp, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (room, sender, content, timestamp, now),
            )
            self.conn.commit()

    def get_recent_messages(self, room: str, limit: int = 25) -> List[Dict[str, str]]:
        """Load the latest `limit` messages for a room in chronological order."""
        with self.lock:
            rows = self.conn.execute(
                """
                SELECT sender, content, timestamp
                FROM messages
                WHERE room = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (room, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def close(self) -> None:
        with self.lock:
            self.conn.close()
