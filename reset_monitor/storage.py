"""本机配置和持久化。数据库仅由服务事件循环访问。"""

import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

LOG_FILE = "monitor.log"
LOG_BACKUPS = 3
POST_LIMIT = 150
# 仅为已核验的重置及重置卡建立部分索引，保留期很长时也无需逐帖扫描。
RESET_FILTER = "verified=1 AND json_extract(analysis, '$.kind') IN ('completed','banked')"


def home() -> Path:
    path = Path(os.environ.get("RESET_MONITOR_HOME", "~/.codex-reset-monitor")).expanduser().resolve()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def now() -> int:
    return int(time.time())


class ApiConnection(BaseModel):
    """模型列表查询和正式保存共用地址校验与密钥复用规则。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    base_url: str
    api_key: str = Field(default="", max_length=1024)

    @field_validator("base_url")
    @classmethod
    def check_url(cls, url: str) -> str:
        parts = urlsplit(url)
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if (
            not parts.hostname
            or parts.username
            or parts.query
            or parts.fragment
            or not (parts.scheme == "https" or local and parts.scheme == "http")
        ):
            raise ValueError("请使用 HTTPS 地址或本机 HTTP 地址")
        return url.rstrip("/")

    def resolve_key(self, saved: "ApiConnection") -> str:
        # 比较完整地址（含路径），防止旧密钥随地址切换而泄露。
        return self.api_key or (saved.api_key if self.base_url == saved.base_url else "")


class Settings(ApiConnection):
    """空密钥表示沿用已有值，接口从不回显明文。"""

    base_url: str = "https://api.openai.com/v1"
    # 接口仍使用整秒，旧页面提交的 interval 仅控制 Tibo 时间线。
    feed_interval: int = Field(
        default=60, ge=60, le=3600, validation_alias=AliasChoices("feed_interval", "interval")
    )
    history_interval: int = Field(default=600, ge=300, le=3600)
    quota_interval: int = Field(default=300, ge=60, le=3600)
    # 按发帖时间计算保留期，0 表示永久保留。
    retention_days: int = Field(default=30, ge=0, strict=True)
    provider: Literal["codex", "api", "off"] = "codex"
    codex_model: str = Field(default="", max_length=100, pattern=r"^[\w./:-]*$")
    api_model: str = Field(default="gpt-5-mini", min_length=1, max_length=100)
    x_token: str = Field(default="", max_length=1024)
    x_enabled: bool = False
    notifications: bool = True
    quota: bool = True

    def public(self) -> dict:
        return {
            **self.model_dump(exclude={"api_key", "x_token"}),
            "has_api_key": bool(self.api_key),
            "has_x_token": bool(self.x_token),
        }


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS posts (
                id TEXT PRIMARY KEY, at INTEGER NOT NULL, text TEXT NOT NULL,
                source TEXT NOT NULL, parent TEXT, verified INTEGER DEFAULT 0,
                analysis TEXT, retry INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
                notify INTEGER DEFAULT 0, checked INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS recent ON posts(at DESC);
        """)
        self.db.execute(
            f"CREATE INDEX IF NOT EXISTS resets ON posts(at DESC,id DESC) WHERE {RESET_FILTER}"
        )
        # 旧默认值升级为新的三个周期。保留自定义周期，不自动加快已启用的付费查询。
        saved = self.get("settings", {})
        if "interval" in saved:
            old = saved.pop("interval")
            if old != 120 or saved.get("x_enabled"):
                saved.setdefault("feed_interval", old)
            self.put("settings", Settings.model_validate(saved).model_dump())

    def get(self, name, default=None):
        row = self.db.execute("SELECT value FROM state WHERE name=?", (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, name, value):
        with self.db:
            self._write(name, value)

    def _write(self, name, value):
        # 由调用方提交事务，允许归档和删除帖子一起成功或回滚。
        self.db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (name, json.dumps(value)))

    @property
    def settings(self):
        return Settings.model_validate(self.get("settings", {}))

    def stats(self):
        """统计完整帖子数和当前文件大小，包括 SQLite 辅助文件和轮转日志。"""

        def size(path):
            try:
                return path.stat().st_size
            except FileNotFoundError:
                return 0

        logs = [LOG_FILE, *(f"{LOG_FILE}.{i}" for i in range(1, LOG_BACKUPS + 1))]
        return {
            "post_count": self.db.execute("SELECT count(*) FROM posts").fetchone()[0],
            "database_bytes": sum(size(Path(f"{self.path}{suffix}")) for suffix in ("", "-wal", "-shm")),
            "log_bytes": sum(size(self.path.parent / name) for name in logs),
            "last_cleanup": self.get("last_cleanup"),
        }

    def prune(self, clock, cutoff, archive):
        # 记录清理过的时间范围，调长保留期后也不重复下载和分析已删除的旧帖。
        with self.db:
            self._write("archived_resets", archive)
            removed = self.db.execute("DELETE FROM posts WHERE at < ?", (cutoff,)).rowcount
            if removed:
                self._write("pruned_before", max(cutoff, self.get("pruned_before", 0)))
            self._write("last_cleanup", clock)
        return removed

    def reclaim_space(self, clock):
        # 小块空闲页优先留给 SQLite 复用。有明显碎片时最多每周整理一次。
        free = self.db.execute("PRAGMA freelist_count").fetchone()[0]
        pages = self.db.execute("PRAGMA page_count").fetchone()[0]
        page_size = self.db.execute("PRAGMA page_size").fetchone()[0]
        if (
            free * page_size >= 1024 * 1024
            and free * 4 >= pages
            and clock - self.get("last_vacuum", 0) >= 7 * 86400
        ):
            self.db.execute("VACUUM")
            self.put("last_vacuum", clock)
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def insert(self, post: dict, notify=False):
        # 先落库再请求模型。多个采集渠道发现同一帖子只建立一条任务。
        existing = self.posts("id=?", (post["id"],), 1)
        if existing:
            old = existing[0]
            text, source = old["text"], old["source"]
            incoming = post["text"]

            # oEmbed 对长文只给出带省略号的开头。仅在前缀一致时保留较完整的正文。
            def prefix(short, long):
                def clean(s):
                    return re.sub(r"https://t\.co/\w+|\s+", "", s)

                return (
                    short.endswith("…")
                    and len(short) >= 80
                    and clean(long).startswith(clean(short[:-1]))
                )

            if (
                post["source"] == "X API"
                or old["source"] != "X API"
                and (
                    prefix(text, incoming)
                    or post["verified"]
                    and not old["verified"]
                    and not prefix(incoming, text)
                )
            ):
                text, source = incoming, post["source"]
            parent = old["parent"] or post.get("parent")
            verified = old["verified"] or post["verified"]
            if (text, parent, verified, source) != (
                old["text"],
                old["parent"],
                old["verified"],
                old["source"],
            ):
                with self.db:
                    self.db.execute(
                        """UPDATE posts SET source=?,parent=?,verified=?,
                        analysis=CASE WHEN text=? THEN analysis ELSE NULL END,text=? WHERE id=?""",
                        (source, parent, verified, text, text, post["id"]),
                    )
            return
        with self.db:
            self.db.execute(
                """
                INSERT INTO posts(id, at, text, source, parent, verified, notify)
                VALUES (:id, :at, :text, :source, :parent, :verified, :notify)
            """,
                {"parent": None, "verified": False, **post, "notify": notify},
            )

    def reset_candidates(self, before=None):
        # 只取统计所需的字段，按与帖子列表相同的顺序衔接，避免同一秒发帖造成遗漏。
        query = f"SELECT id,at,json_extract(analysis, '$.kind') AS kind FROM posts WHERE {RESET_FILTER}"
        args = ()
        if before:
            query += " AND (at,id) < (?,?)"
            args = (before["at"], before["id"])
        rows = self.db.execute(query + " ORDER BY at DESC,id DESC", args)
        return [
            {"id": row["id"], "at": row["at"], "verified": True, "analysis": {"kind": row["kind"]}}
            for row in rows
        ]

    def posts(self, where="1", args=(), limit=POST_LIMIT):
        # 条件由服务内部固定查询提供，动态参数一律绑定。
        rows = self.db.execute(
            f"SELECT * FROM posts WHERE {where} ORDER BY at DESC,id DESC LIMIT ?", (*args, limit)
        )
        return [dict(row) | {"analysis": json.loads(row["analysis"] or "null")} for row in rows]

    def done(self, ident, result):
        with self.db:
            self.db.execute(
                "UPDATE posts SET analysis=?,retry=0 WHERE id=?",
                (json.dumps(result, ensure_ascii=False), ident),
            )

    def retry(self, ids):
        # 服务不可用时逐步退避，避免循环消耗额度。
        with self.db:
            self.db.executemany(
                """
                UPDATE posts SET attempts=attempts+1, retry=?+min(3600,120*(1<<min(attempts,5)))
                WHERE id=?
            """,
                [(now(), ident) for ident in ids],
            )
