"""Device-local durable intent and event journal, independent from online services."""

import json
import os
import sqlite3
import threading
import time
from pathlib import Path


class Store:
    def __init__(self, root):
        self.root = Path(root).absolute()
        if self.root.is_symlink():
            raise ValueError("应用数据目录不能是符号链接")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root = self.root.resolve()
        os.chmod(self.root, 0o700)
        self.lock = threading.RLock()
        filename = self.root / "local.sqlite3"
        if filename.is_symlink():
            raise ValueError("本地记录路径无效")
        self.db = sqlite3.connect(filename, check_same_thread=False)
        os.chmod(filename, 0o600)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise ValueError("本地记录版本不兼容，请使用更新的应用")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS grants (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, path TEXT NOT NULL,
                identity TEXT NOT NULL, permissions TEXT NOT NULL, revision INTEGER NOT NULL,
                active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, grant_id TEXT NOT NULL,
                state TEXT NOT NULL, action TEXT NOT NULL, created REAL NOT NULL,
                updated REAL NOT NULL, message TEXT NOT NULL DEFAULT '',
                cancelled INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(grant_id) REFERENCES grants(id));
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT NOT NULL,
                type TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL,
                FOREIGN KEY(operation_id) REFERENCES operations(id));
            CREATE TABLE IF NOT EXISTS outbox (
                proposal_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, payload TEXT NOT NULL);
            PRAGMA user_version=1;
        """)

    def one(self, sql, args=()):
        with self.lock:
            row = self.db.execute(sql, args).fetchone()
            return dict(row) if row else None

    def all(self, sql, args=()):
        with self.lock:
            return [dict(row) for row in self.db.execute(sql, args).fetchall()]

    def write(self, sql, args=()):
        with self.lock, self.db:
            self.db.execute(sql, args)

    def state(self, identifier, state, message="", action=None):
        with self.lock, self.db:
            if action is None:
                self.db.execute(
                    "UPDATE operations SET state=?, message=?, updated=? WHERE id=?",
                    (state, message, time.time(), identifier),
                )
            else:
                self.db.execute(
                    "UPDATE operations SET state=?, message=?, action=?, updated=? WHERE id=?",
                    (state, message, json.dumps(action), time.time(), identifier),
                )
            self.db.execute(
                "INSERT INTO events(operation_id,type,payload,created) VALUES(?,?,?,?)",
                (identifier, state, json.dumps({"message": message}), time.time()),
            )
