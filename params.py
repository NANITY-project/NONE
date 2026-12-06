"""Single source of truth for design numbers, with read tracking.

Every generator and check reads values through ParamStore.get(). The store
records which params each check touched, so changing a param can re-run only
the checks that depend on it.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class ParamStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._data: dict[str, Any] = {}
        if self.path.exists():
            self._data = json.loads(self.path.read_text())
        self._reads: set[str] | None = None

    # -- access -----------------------------------------------------------
    def get(self, name: str) -> Any:
        if self._reads is not None:
            self._reads.add(name)
        node: Any = self._data
        for part in name.split("."):
            node = node[part]
        return node

    def has(self, name: str) -> bool:
        try:
            node: Any = self._data
            for part in name.split("."):
                node = node[part]
            return True
        except (KeyError, TypeError):
            return False

    def set(self, name: str, value: Any) -> bool:
        """Set a param. Returns True if the value changed."""
        parts = name.split(".")
        node = self._data
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        changed = node.get(parts[-1]) != value
        node[parts[-1]] = value
        self.save()
        return changed

    def reload(self) -> bool:
        """Re-read params.json after a tool wrote to it. False if the file is not valid JSON
        (the last good in-memory copy is kept, so one bad edit cannot wipe the store)."""
        if not self.path.exists():
            return True
        try:
            data = json.loads(self.path.read_text())
        except json.JSONDecodeError:
            return False
        if isinstance(data, dict):
            self._data = data
        return isinstance(data, dict)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._data, indent=2, sort_keys=True))

    def all(self) -> dict[str, Any]:
        return json.loads(json.dumps(self._data))

    # -- tracking ---------------------------------------------------------
    def begin(self) -> None:
        self._reads = set()

    def end(self) -> set[str]:
        reads, self._reads = (self._reads or set()), None
        return reads
