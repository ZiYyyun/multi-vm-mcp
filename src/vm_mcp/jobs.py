"""SQLite-backed persistence for guest command jobs and VM operations."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .config import ensure_state_dir
from .errors import ErrorCode, VMError
from .models import TaskKind, TaskRecord, TaskState


def _now() -> str:
    return datetime.now(UTC).isoformat()


class TaskStore:
    """A small task store using one long-lived SQLite connection.

    A single connection avoids repeated WAL setup on Windows, where creating the
    ``-wal`` sidecar can transiently fail while antivirus or another process is
    touching the state directory.  WAL is best-effort; the default journal mode
    is still correct.
    """

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = ensure_state_dir(state_dir)
        self.path = state_dir / "vm-mcp.db"
        self._lock = threading.RLock()
        self._conn = self._connect()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        try:
            connection = sqlite3.connect(
                self.path, timeout=30, check_same_thread=False
            )
        except sqlite3.Error as exc:
            raise VMError(
                ErrorCode.INTERNAL_ERROR,
                f"无法打开任务数据库: {self.path}: {exc}",
                remediation="检查状态目录的读写权限，或通过 server.state_dir 指定其他目录。",
            ) from exc
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=30000")
        try:
            connection.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            # WAL 在部分 Windows 文件系统/安全软件环境下可能不可用。
            pass
        return connection

    def _init_db(self) -> None:
        try:
            with self._lock, self._conn:
                self._conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tasks (
                        id TEXT PRIMARY KEY,
                        kind TEXT NOT NULL,
                        vm TEXT NOT NULL,
                        state TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        data TEXT NOT NULL
                    )
                    """
                )
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_vm ON tasks(vm)")
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state)")
        except sqlite3.Error as exc:
            raise VMError(
                ErrorCode.INTERNAL_ERROR,
                f"任务数据库不可写: {self.path}: {exc}",
                remediation=(
                    "检查状态目录权限，或在配置文件的 [server] 中把 state_dir "
                    "设置为当前用户可写的目录。"
                ),
            ) from exc

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    # ------------------------------------------------------------------ write
    def create(
        self,
        kind: TaskKind,
        vm: str,
        state: TaskState,
        data: dict[str, Any] | None = None,
    ) -> TaskRecord:
        task_id = uuid.uuid4().hex
        now = _now()
        payload = json.dumps(data or {}, ensure_ascii=False)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO tasks (id, kind, vm, state, created_at, updated_at, data) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (task_id, kind.value, vm, state.value, now, now, payload),
            )
        return TaskRecord(
            id=task_id,
            kind=kind,
            vm=vm,
            state=state,
            created_at=now,
            updated_at=now,
            data=data or {},
        )

    def update(
        self,
        task_id: str,
        *,
        state: TaskState | None = None,
        data: dict[str, Any] | None = None,
        merge: bool = True,
    ) -> TaskRecord:
        current = self.get(task_id)
        new_data = dict(current.data)
        if data:
            if merge:
                new_data.update(data)
            else:
                new_data = dict(data)
        new_state = state or current.state
        now = _now()
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE tasks SET state = ?, updated_at = ?, data = ? WHERE id = ?",
                (
                    new_state.value,
                    now,
                    json.dumps(new_data, ensure_ascii=False),
                    task_id,
                ),
            )
        return TaskRecord(
            id=task_id,
            kind=current.kind,
            vm=current.vm,
            state=new_state,
            created_at=current.created_at,
            updated_at=now,
            data=new_data,
        )

    # ------------------------------------------------------------------- read
    def get(self, task_id: str) -> TaskRecord:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
        if row is None:
            raise VMError(
                ErrorCode.JOB_NOT_FOUND,
                f"未找到任务 {task_id}",
                remediation="使用 guest_command 返回的 job_id，或 vm_action 返回的 operation_id。",
            )
        return self._row_to_record(row)

    def list(
        self,
        *,
        kind: TaskKind | None = None,
        vm: str | None = None,
        state: TaskState | None = None,
        limit: int = 50,
    ) -> list[TaskRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if kind:
            clauses.append("kind = ?")
            params.append(kind.value)
        if vm:
            clauses.append("vm = ?")
            params.append(vm)
        if state:
            clauses.append("state = ?")
            params.append(state.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 500)))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM tasks {where} ORDER BY created_at DESC LIMIT ?", params
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    # ---------------------------------------------------------------- startup
    def mark_incomplete_operations_unknown(self) -> int:
        """Power/snapshot operations cannot be re-attached after a restart."""

        now = _now()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, data FROM tasks WHERE kind = ? AND state IN (?, ?)",
                (
                    TaskKind.OPERATION.value,
                    TaskState.PENDING.value,
                    TaskState.RUNNING.value,
                ),
            ).fetchall()
            with self._conn:
                for row in rows:
                    data = json.loads(row["data"])
                    data["message"] = (
                        "MCP 服务重启，无法确认该操作最终结果；请先查询虚拟机当前状态，不要直接重复执行。"
                    )
                    self._conn.execute(
                        "UPDATE tasks SET state = ?, updated_at = ?, data = ? WHERE id = ?",
                        (
                            TaskState.UNKNOWN.value,
                            now,
                            json.dumps(data, ensure_ascii=False),
                            row["id"],
                        ),
                    )
        return len(rows)

    def cleanup(self, days: int = 7) -> int:
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "DELETE FROM tasks WHERE updated_at < ? AND state NOT IN (?, ?)",
                (cutoff, TaskState.PENDING.value, TaskState.RUNNING.value),
            )
        return cursor.rowcount

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            id=row["id"],
            kind=TaskKind(row["kind"]),
            vm=row["vm"],
            state=TaskState(row["state"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            data=json.loads(row["data"]),
        )
