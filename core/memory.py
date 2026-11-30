import sqlite3
import json
import time
import uuid
from pathlib import Path
from typing import List, Dict, Any, Optional

DB_PATH = Path(__file__).parent.parent / "jerry_sessions.db"

class SessionMemory:
    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                starred INTEGER DEFAULT 0
            )
            """)
            conn.commit()
            try:
                cursor.execute("ALTER TABLE sessions ADD COLUMN starred INTEGER DEFAULT 0")
                conn.commit()
            except Exception:
                pass
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT,
                tool_calls TEXT,
                tool_call_id TEXT,
                name TEXT,
                timestamp REAL NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions (id) ON DELETE CASCADE
            )
            """)
            conn.commit()

            # Ensure default session exists
            cursor.execute("SELECT id FROM sessions WHERE id = 'default'")
            if not cursor.fetchone():
                now = time.time()
                cursor.execute(
                    "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    ("default", "General Assistant", now, now)
                )
                conn.commit()

    def create_session(self, title: str = "New Chat") -> str:
        session_id = str(uuid.uuid4())[:8]
        now = time.time()
        with self._get_conn() as conn:
            conn.execute(
                "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (session_id, title, now, now)
            )
            conn.commit()
        return session_id

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, title, created_at, updated_at, COALESCE(starred, 0) as starred FROM sessions ORDER BY updated_at DESC")
            rows = cursor.fetchall()
            return [dict(row) for row in rows]

    def toggle_star(self, session_id: str) -> bool:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT starred FROM sessions WHERE id = ?", (session_id,))
            row = cursor.fetchone()
            new_val = 0 if (row and row[0]) else 1
            cursor.execute("UPDATE sessions SET starred = ? WHERE id = ?", (new_val, session_id))
            conn.commit()
            return bool(new_val)

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, title, created_at, updated_at FROM sessions WHERE id = ?", (session_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def rename_session(self, session_id: str, new_title: str):
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (new_title, time.time(), session_id)
            )
            conn.commit()

    def delete_session(self, session_id: str) -> bool:
        if session_id == "default":
            # Don't delete default, just clear messages
            self.clear_session_messages("default")
            return False
        with self._get_conn() as conn:
            conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            conn.commit()
            return True

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str = "",
        tool_calls: Optional[List[Dict[str, Any]]] = None,
        tool_call_id: Optional[str] = None,
        name: Optional[str] = None
    ) -> int:
        now = time.time()
        # Redact any secrets or API keys before storing into persistent database
        try:
            from config import redact_secrets
            if content:
                content = redact_secrets(content)
        except Exception:
            pass

        tc_json = json.dumps(tool_calls) if tool_calls else None
        if tc_json:
            try:
                from config import redact_secrets
                tc_json = redact_secrets(tc_json)
            except Exception:
                pass

        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO messages (session_id, role, content, tool_calls, tool_call_id, name, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, role, content, tc_json, tool_call_id, name, now)
            )
            msg_id = cursor.lastrowid
            cursor.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
            conn.commit()
            return msg_id

    def get_messages(self, session_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id, session_id, role, content, tool_calls, tool_call_id, name, timestamp
                FROM (
                    SELECT id, session_id, role, content, tool_calls, tool_call_id, name, timestamp
                    FROM messages
                    WHERE session_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                ) sub
                ORDER BY id ASC
                """,
                (session_id, limit)
            )
            rows = cursor.fetchall()
            results = []
            for row in rows:
                item = dict(row)
                if item["tool_calls"]:
                    try:
                        item["tool_calls"] = json.loads(item["tool_calls"])
                    except Exception:
                        pass
                results.append(item)
            return results

    def clear_session_messages(self, session_id: str):
        with self._get_conn() as conn:
            conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (time.time(), session_id))
            conn.commit()

memory = SessionMemory()
