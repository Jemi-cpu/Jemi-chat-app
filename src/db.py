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
from typing import Dict, List, Optional, Tuple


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
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS friendships (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    requester_key TEXT NOT NULL,
                    recipient_key TEXT NOT NULL,
                    status        TEXT NOT NULL,
                    created_at    TEXT NOT NULL,
                    UNIQUE(requester_key, recipient_key)
                )
                """
            )
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS direct_messages (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    sender_key    TEXT NOT NULL,
                    recipient_key TEXT NOT NULL,
                    sender        TEXT NOT NULL,
                    recipient     TEXT NOT NULL,
                    content       TEXT NOT NULL,
                    timestamp     TEXT NOT NULL,
                    created_at    TEXT NOT NULL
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

    def _relation_status(self, me_key: str, other_key: str) -> str:
        """Internal helper (caller holds self.lock) returning friendship status."""
        row = self.conn.execute(
            """
            SELECT requester_key, recipient_key, status FROM friendships
            WHERE (requester_key = ? AND recipient_key = ?)
               OR (requester_key = ? AND recipient_key = ?)
            """,
            (me_key, other_key, other_key, me_key),
        ).fetchone()
        if not row:
            return "none"
        if row["status"] == "accepted":
            return "friends"
        return "pending_outgoing" if row["requester_key"] == me_key else "pending_incoming"

    def search_users(self, query: str, current_username: str, limit: int = 15) -> List[Dict[str, str]]:
        """Search registered users by username substring (case-insensitive SQL LIKE)."""
        me_key = current_username.lower()
        like_pat = f"%{query.strip().lower()}%"
        with self.lock:
            rows = self.conn.execute(
                """
                SELECT username_key, username FROM users
                WHERE username_key LIKE ? AND username_key != ?
                ORDER BY username ASC
                LIMIT ?
                """,
                (like_pat, me_key, limit),
            ).fetchall()
            return [
                {
                    "username": r["username"],
                    "status": self._relation_status(me_key, r["username_key"]),
                }
                for r in rows
            ]

    def send_friend_request(self, from_user: str, to_user: str) -> Tuple[bool, str]:
        """Send a friend request by username. Mutual pending requests auto-accept."""
        from_key = from_user.lower()
        to_key = to_user.strip().lower()
        if from_key == to_key:
            return False, "You cannot send a friend request to yourself."
        with self.lock:
            target = self.conn.execute(
                "SELECT username_key, username FROM users WHERE username_key = ?",
                (to_key,),
            ).fetchone()
            if not target:
                return False, f"User '{to_user}' was not found."
            canonical_target = target["username"]
            rel = self._relation_status(from_key, to_key)
            if rel == "friends":
                return False, f"You and {canonical_target} are already friends."
            if rel == "pending_outgoing":
                return False, f"Friend request to {canonical_target} is already pending."
            if rel == "pending_incoming":
                self.conn.execute(
                    """
                    UPDATE friendships SET status = 'accepted'
                    WHERE requester_key = ? AND recipient_key = ?
                    """,
                    (to_key, from_key),
                )
                self.conn.commit()
                return True, f"accepted_mutual:{canonical_target}"
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.conn.execute(
                """
                INSERT INTO friendships (requester_key, recipient_key, status, created_at)
                VALUES (?, ?, 'pending', ?)
                """,
                (from_key, to_key, now),
            )
            self.conn.commit()
            return True, f"sent:{canonical_target}"

    def respond_friend_request(self, recipient: str, requester: str, accept: bool) -> Tuple[bool, str]:
        """Accept or decline a pending incoming friend request."""
        rec_key = recipient.lower()
        req_key = requester.strip().lower()
        with self.lock:
            row = self.conn.execute(
                """
                SELECT u.username FROM friendships f
                JOIN users u ON u.username_key = f.requester_key
                WHERE f.requester_key = ? AND f.recipient_key = ? AND f.status = 'pending'
                """,
                (req_key, rec_key),
            ).fetchone()
            if not row:
                return False, f"No pending friend request from '{requester}'."
            canonical_req = row["username"]
            if accept:
                self.conn.execute(
                    """
                    UPDATE friendships SET status = 'accepted'
                    WHERE requester_key = ? AND recipient_key = ?
                    """,
                    (req_key, rec_key),
                )
            else:
                self.conn.execute(
                    """
                    DELETE FROM friendships
                    WHERE requester_key = ? AND recipient_key = ? AND status = 'pending'
                    """,
                    (req_key, rec_key),
                )
            self.conn.commit()
            return True, canonical_req

    def get_friends_and_requests(self, username: str) -> Dict[str, List[str]]:
        """Return accepted friends, incoming requests, and outgoing requests for a user."""
        key = username.lower()
        with self.lock:
            friends_rows = self.conn.execute(
                """
                SELECT u.username FROM friendships f
                JOIN users u ON u.username_key = CASE
                    WHEN f.requester_key = ? THEN f.recipient_key ELSE f.requester_key END
                WHERE (f.requester_key = ? OR f.recipient_key = ?) AND f.status = 'accepted'
                ORDER BY u.username ASC
                """,
                (key, key, key),
            ).fetchall()
            incoming_rows = self.conn.execute(
                """
                SELECT u.username FROM friendships f
                JOIN users u ON u.username_key = f.requester_key
                WHERE f.recipient_key = ? AND f.status = 'pending'
                ORDER BY f.id DESC
                """,
                (key,),
            ).fetchall()
            outgoing_rows = self.conn.execute(
                """
                SELECT u.username FROM friendships f
                JOIN users u ON u.username_key = f.recipient_key
                WHERE f.requester_key = ? AND f.status = 'pending'
                ORDER BY f.id DESC
                """,
                (key,),
            ).fetchall()
        return {
            "friends": [r["username"] for r in friends_rows],
            "incoming": [r["username"] for r in incoming_rows],
            "outgoing": [r["username"] for r in outgoing_rows],
        }

    def save_direct_message(self, sender: str, recipient: str, content: str, timestamp: str) -> None:
        """Persist a 1-to-1 direct message using SQL INSERT."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                """
                INSERT INTO direct_messages
                    (sender_key, recipient_key, sender, recipient, content, timestamp, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (sender.lower(), recipient.lower(), sender, recipient, content, timestamp, now),
            )
            self.conn.commit()

    def get_direct_messages(self, user_a: str, user_b: str, limit: int = 40) -> List[Dict[str, str]]:
        """Load the latest 1-to-1 conversation history between two users in chronological order."""
        ka, kb = user_a.lower(), user_b.lower()
        with self.lock:
            rows = self.conn.execute(
                """
                SELECT sender, recipient, content, timestamp
                FROM direct_messages
                WHERE (sender_key = ? AND recipient_key = ?)
                   OR (sender_key = ? AND recipient_key = ?)
                ORDER BY id DESC
                LIMIT ?
                """,
                (ka, kb, kb, ka, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def close(self) -> None:
        with self.lock:
            self.conn.close()
