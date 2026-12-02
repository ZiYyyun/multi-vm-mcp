"""Tool-call audit log with a strict metadata allowlist.

Audit records intentionally exclude tool arguments that may contain secrets
(command text, passwords, pasted text).  Only safe metadata is persisted.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ALLOWED_EXTRA = {
    "action",
    "action_type",
    "action_count",
    "command_length",
    "shell",
    "register",
    "confirm",
    "field",
    "submitted",
    "providers",
    "text_length",
    "snapshot_name",
    "format",
}


class AuditLog:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.path = state_dir / "audit.jsonl"
        self._lock = threading.Lock()

    def write(
        self,
        tool: str,
        *,
        vm: str | None,
        ok: bool,
        duration_ms: float,
        error_code: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        record: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "tool": tool,
            "vm": vm,
            "ok": ok,
            "duration_ms": round(duration_ms, 1),
        }
        if error_code:
            record["error_code"] = error_code
        if extra:
            for key, value in extra.items():
                if key in _ALLOWED_EXTRA:
                    record[key] = value
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def tail(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self._lock:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        records: list[dict[str, Any]] = []
        for line in lines[-max(1, min(limit, 500)) :]:
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records
