"""数据存储：插件数据目录里的 SQLite（WAL 模式），所有读写都经过同一把锁。"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2
SEEN = """
CREATE TABLE seen (                 -- 在群里说过话的人，只有拿不到名单的平台会用到
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    username TEXT NOT NULL,
    avatar TEXT NOT NULL,
    day TEXT NOT NULL,              -- 最近一次说话的日期
    PRIMARY KEY (group_id, user_id)
) WITHOUT ROWID;
"""
SCHEMA = f"""
CREATE TABLE pairs (
    id INTEGER PRIMARY KEY,
    group_id TEXT NOT NULL,
    day TEXT NOT NULL,              -- 自然日 YYYY-MM-DD，换一天就算新的一轮
    user_a TEXT NOT NULL,           -- 主动的一方
    name_a TEXT NOT NULL,
    user_b TEXT NOT NULL,
    name_b TEXT NOT NULL,
    kind TEXT NOT NULL,             -- draw 抽取 / wish 许愿 / rob 强娶
    locked INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    CHECK (user_a <> user_b)
);
CREATE UNIQUE INDEX pairs_a ON pairs (group_id, day, user_a);
CREATE UNIQUE INDEX pairs_b ON pairs (group_id, day, user_b);
CREATE INDEX pairs_day ON pairs (day);

CREATE TABLE cooling (              -- 冷静期，两个 QQ 号按大小排好再存
    group_id TEXT NOT NULL,
    user_a TEXT NOT NULL,
    user_b TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (group_id, user_a, user_b)
) WITHOUT ROWID;

CREATE TABLE breakups (             -- 每天的分手次数
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    day TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (group_id, user_id, day)
) WITHOUT ROWID;

CREATE TABLE blocks (               -- 分手超限后的临时屏蔽
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (group_id, user_id)
) WITHOUT ROWID;

CREATE TABLE usage (                -- 许愿、强娶、锁定的当日次数
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    day TEXT NOT NULL,
    action TEXT NOT NULL,
    count INTEGER NOT NULL,
    last_at INTEGER NOT NULL,
    PRIMARY KEY (group_id, user_id, day, action)
) WITHOUT ROWID;

CREATE TABLE blacklist (            -- 群号为空表示所有群
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (group_id, user_id)
) WITHOUT ROWID;

CREATE TABLE groups (
    group_id TEXT PRIMARY KEY,
    name TEXT NOT NULL
) WITHOUT ROWID;
{SEEN}"""
# 面板「重置」里能选的内容；{today} 之外的都整表处理
RESETS = {
    "pairs": ("DELETE FROM pairs WHERE day = :today",),
    "history": ("DELETE FROM pairs WHERE day <> :today",),
    "cooling": ("DELETE FROM cooling WHERE 1",),
    "breakups": ("DELETE FROM breakups WHERE 1", "DELETE FROM blocks WHERE 1"),
    "usage": ("DELETE FROM usage WHERE 1",),
}


class StorageClosed(RuntimeError):
    """插件正在重载或已经停用。"""


@dataclass(frozen=True)
class Member:
    id: str
    name: str
    username: str = ""  # 下面两项只在读名单时用，不随配对保存
    avatar: str = ""


@dataclass(frozen=True)
class Pair:
    group_id: str
    day: str
    a: Member
    b: Member
    kind: str
    locked: bool
    created_at: int
    id: int = 0

    def partner(self, user_id: str) -> Member:
        return self.b if self.a.id == user_id else self.a

    def own(self, user_id: str) -> Member:
        return self.a if self.a.id == user_id else self.b


class Storage:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None

    def open(self) -> None:
        with self._lock:
            if self._db is not None:
                return
            self._path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None, timeout=10)
            try:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA journal_mode = WAL")
                db.execute("PRAGMA synchronous = NORMAL")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version > SCHEMA_VERSION:
                    raise RuntimeError(f"wife.db 来自更新的插件版本（结构 {version}），请升级插件")
                if version == 0:
                    db.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
                elif version == 1:
                    db.executescript(f"BEGIN; {SEEN} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
            except BaseException:
                db.close()
                raise
            self._db = db

    def close(self) -> None:
        """等正在进行的读写结束后关闭，重复调用没有影响。"""
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """一组读写要么全部生效，要么全部撤销；期间别的线程都在外面等。"""
        with self._lock:
            self._execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._execute("ROLLBACK")
                raise
            self._execute("COMMIT")

    def _execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        if self._db is None:
            raise StorageClosed("插件正在重载，请稍后再试")
        return self._db.execute(sql, params)

    def _all(self, sql: str, params: Any = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._execute(sql, params).fetchall()

    def _value(self, sql: str, params: Any = ()) -> Any:
        rows = self._all(sql, params)
        return rows[0][0] if rows else None

    def _write(self, sql: str, params: Any = ()) -> int:
        with self._lock:
            return self._execute(sql, params).rowcount

    # ---------- 配对 ----------

    def pair_of(self, group_id: str, day: str, user_id: str) -> Pair | None:
        rows = self._all(
            "SELECT * FROM pairs WHERE group_id = ? AND day = ? AND ? IN (user_a, user_b)", (group_id, day, user_id)
        )
        return _pair(rows[0]) if rows else None

    def pairs_in(self, group_id: str, day: str) -> list[Pair]:
        sql = "SELECT * FROM pairs WHERE group_id = ? AND day = ? ORDER BY created_at, id"
        return [_pair(row) for row in self._all(sql, (group_id, day))]

    def paired_users(self, group_id: str, day: str) -> set[str]:
        rows = self._all("SELECT user_a, user_b FROM pairs WHERE group_id = ? AND day = ?", (group_id, day))
        return {user for row in rows for user in row}

    def add_pair(self, pair: Pair) -> None:
        self._write(
            "INSERT INTO pairs (group_id, day, user_a, name_a, user_b, name_b, kind, locked, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (pair.group_id, pair.day, pair.a.id, pair.a.name, pair.b.id, pair.b.name, pair.kind, pair.locked,
             pair.created_at),
        )  # fmt: skip

    def remove_pair(self, pair_id: int) -> None:
        self._write("DELETE FROM pairs WHERE id = ?", (pair_id,))

    def lock_pair(self, pair_id: int) -> None:
        self._write("UPDATE pairs SET locked = 1 WHERE id = ?", (pair_id,))

    # ---------- 冷静期、分手与屏蔽 ----------
    # 群号为空的记录来自旧数据，对所有群都有效

    def cooling_until(self, group_id: str, one: str, other: str, now: int) -> int | None:
        return self._value(
            "SELECT MAX(expires_at) FROM cooling WHERE group_id IN (?, '') AND user_a = ? AND user_b = ?"
            " AND expires_at > ?",
            (group_id, *sorted((one, other)), now),
        )

    def cooling_with(self, group_id: str, user_id: str, now: int) -> set[str]:
        rows = self._all(
            "SELECT user_a, user_b FROM cooling WHERE group_id IN (?, '') AND ? IN (user_a, user_b) AND expires_at > ?",
            (group_id, user_id, now),
        )
        return {user for row in rows for user in row} - {user_id}

    def add_cooling(self, group_id: str, one: str, other: str, expires_at: int) -> None:
        self._write("INSERT OR REPLACE INTO cooling VALUES (?, ?, ?, ?)", (group_id, *sorted((one, other)), expires_at))

    def breakup_count(self, group_id: str, user_id: str, day: str) -> int:
        return self._value(
            "SELECT COALESCE(SUM(count), 0) FROM breakups WHERE group_id IN (?, '') AND user_id = ? AND day = ?",
            (group_id, user_id, day),
        )

    def add_breakups(self, group_id: str, user_id: str, day: str, count: int = 1) -> None:
        self._write(
            "INSERT INTO breakups VALUES (?, ?, ?, ?)"
            " ON CONFLICT (group_id, user_id, day) DO UPDATE SET count = count + excluded.count",
            (group_id, user_id, day, count),
        )

    def blocked_until(self, group_id: str, user_id: str, now: int) -> int | None:
        return self._value(
            "SELECT MAX(expires_at) FROM blocks WHERE group_id IN (?, '') AND user_id = ? AND expires_at > ?",
            (group_id, user_id, now),
        )

    def add_block(self, group_id: str, user_id: str, expires_at: int) -> None:
        self._write("INSERT OR REPLACE INTO blocks VALUES (?, ?, ?)", (group_id, user_id, expires_at))

    # ---------- 当日次数 ----------

    def used(self, group_id: str, user_id: str, day: str, action: str) -> int:
        sql = "SELECT count FROM usage WHERE group_id = ? AND user_id = ? AND day = ? AND action = ?"
        return self._value(sql, (group_id, user_id, day, action)) or 0

    def last_used(self, group_id: str, user_id: str, action: str) -> int:
        """最近一次的时间，不分哪一天，零点前后的冷却才接得上。"""
        sql = "SELECT MAX(last_at) FROM usage WHERE group_id = ? AND user_id = ? AND action = ?"
        return self._value(sql, (group_id, user_id, action)) or 0

    def use(self, group_id: str, user_id: str, day: str, action: str, now: int) -> None:
        self._write(
            "INSERT INTO usage VALUES (?, ?, ?, ?, 1, ?)"
            " ON CONFLICT (group_id, user_id, day, action) DO UPDATE SET count = count + 1, last_at = excluded.last_at",
            (group_id, user_id, day, action, now),
        )

    # ---------- 黑名单与群名 ----------

    def blacklist(self) -> list[tuple[str, str, int]]:
        return [tuple(row) for row in self._all("SELECT * FROM blacklist ORDER BY created_at DESC, user_id")]

    def blacklisted(self, group_id: str) -> set[str]:
        return {row[0] for row in self._all("SELECT user_id FROM blacklist WHERE group_id IN (?, '')", (group_id,))}

    def add_blacklist(self, group_id: str, user_id: str, now: int) -> bool:
        return self._write("INSERT OR IGNORE INTO blacklist VALUES (?, ?, ?)", (group_id, user_id, now)) > 0

    def remove_blacklist(self, group_id: str, user_id: str) -> bool:
        return self._write("DELETE FROM blacklist WHERE group_id = ? AND user_id = ?", (group_id, user_id)) > 0

    def name_group(self, group_id: str, name: str) -> None:
        self._write(
            "INSERT INTO groups VALUES (?, ?) ON CONFLICT (group_id) DO UPDATE SET name = excluded.name"
            " WHERE name <> excluded.name",
            (group_id, name),
        )

    # ---------- 说过话的人 ----------

    def see(self, group_id: str, member: Member, day: str) -> None:
        self._write(
            "INSERT OR REPLACE INTO seen VALUES (?, ?, ?, ?, ?, ?)",
            (group_id, member.id, member.name, member.username, member.avatar, day),
        )

    def seen(self, group_id: str) -> list[Member]:
        sql = "SELECT user_id, name, username, avatar FROM seen WHERE group_id = ?"
        return [Member(*row) for row in self._all(sql, (group_id,))]

    # ---------- 清理与重置 ----------

    def clean(self, now: int, keep_usage_from: str, keep_seen_from: str) -> None:
        """删掉已经失效的冷静期、屏蔽和往日次数；配对和分手记录留着给面板统计。"""
        with self.transaction():
            self._execute("DELETE FROM cooling WHERE expires_at <= ?", (now,))
            self._execute("DELETE FROM blocks WHERE expires_at <= ?", (now,))
            self._execute("DELETE FROM usage WHERE day < ?", (keep_usage_from,))
            self._execute("DELETE FROM seen WHERE day < ?", (keep_seen_from,))

    def reset(self, scopes: list[str], group_id: str | None, today: str) -> int:
        """group_id 为 None 时处理所有群。返回删掉的记录数。"""
        removed = 0
        with self.transaction():
            for scope in scopes:
                for sql in RESETS[scope]:
                    if group_id is not None:
                        sql += " AND group_id = :group"
                    params = {"today": today, "group": group_id}
                    removed += self._execute(sql, {k: v for k, v in params.items() if f":{k}" in sql}).rowcount
        return removed

    # ---------- 面板 ----------

    def overview(self, today: str, now: int) -> dict[str, int]:
        row = self._all(
            """SELECT
                (SELECT COUNT(*) FROM pairs WHERE day = :today) AS pairs,
                (SELECT COUNT(DISTINCT group_id) FROM pairs WHERE day = :today) AS groups,
                (SELECT COUNT(*) FROM pairs WHERE day = :today AND kind = 'wish') AS wishes,
                (SELECT COUNT(*) FROM pairs WHERE day = :today AND kind = 'rob') AS robs,
                (SELECT COUNT(*) FROM pairs WHERE day = :today AND locked = 1) AS locked,
                (SELECT COALESCE(SUM(count), 0) FROM breakups WHERE day = :today) AS breakups,
                (SELECT COUNT(*) FROM cooling WHERE expires_at > :now) AS cooling,
                (SELECT COUNT(*) FROM blocks WHERE expires_at > :now) AS blocks,
                (SELECT COUNT(*) FROM pairs) AS all_pairs,
                (SELECT COALESCE(SUM(count), 0) FROM breakups) AS all_breakups""",
            {"today": today, "now": now},
        )[0]
        return dict(row)

    def group_stats(self, today: str, now: int) -> list[dict[str, Any]]:
        """所有有过记录的群，今天热闹的排前面。"""
        rows = self._all(
            """WITH seen AS (
                SELECT group_id FROM pairs UNION SELECT group_id FROM cooling UNION SELECT group_id FROM breakups
                UNION SELECT group_id FROM blocks UNION SELECT group_id FROM usage UNION SELECT group_id FROM blacklist
                UNION SELECT group_id FROM groups
            )
            SELECT seen.group_id AS id, COALESCE(groups.name, '') AS name,
                (SELECT COUNT(*) FROM pairs p WHERE p.group_id = seen.group_id AND day = :today) AS today,
                (SELECT COUNT(*) FROM pairs p WHERE p.group_id = seen.group_id) AS total,
                (SELECT COALESCE(SUM(count), 0) FROM breakups b WHERE b.group_id = seen.group_id AND day = :today)
                    AS breakups,
                (SELECT COUNT(*) FROM cooling c WHERE c.group_id = seen.group_id AND expires_at > :now) AS cooling,
                (SELECT MAX(day) FROM pairs p WHERE p.group_id = seen.group_id) AS last_day
            FROM seen LEFT JOIN groups USING (group_id)
            WHERE seen.group_id <> ''
            ORDER BY today DESC, last_day DESC, id""",
            {"today": today, "now": now},
        )
        return [dict(row) for row in rows]

    def days(self) -> list[str]:
        return [row[0] for row in self._all("SELECT DISTINCT day FROM pairs ORDER BY day DESC")]

    def search_pairs(
        self, day: str, group_id: str, query: str, page: int, size: int
    ) -> tuple[list[tuple[Pair, str]], int]:
        where, params = "day = ?", [day]
        if group_id:
            where += " AND group_id = ?"
            params.append(group_id)
        if query:
            fields = ("user_a", "name_a", "user_b", "name_b", "group_id")
            where += f" AND ({' OR '.join(f'instr(lower(pairs.{field}), ?)' for field in fields)})"
            params += [query.lower()] * len(fields)
        total = self._value(f"SELECT COUNT(*) FROM pairs WHERE {where}", params)
        rows = self._all(
            f"SELECT *, (SELECT name FROM groups g WHERE g.group_id = pairs.group_id) AS group_name"
            f" FROM pairs WHERE {where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            [*params, size, (page - 1) * size],
        )
        return [(_pair(row), row["group_name"] or "") for row in rows], total


def _pair(row: sqlite3.Row) -> Pair:
    return Pair(
        row["group_id"],
        row["day"],
        Member(row["user_a"], row["name_a"]),
        Member(row["user_b"], row["name_b"]),
        row["kind"],
        bool(row["locked"]),
        row["created_at"],
        row["id"],
    )
