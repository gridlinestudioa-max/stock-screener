"""A tiny JSON-file cache so re-running the screen doesn't re-download everything."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Optional


class DiskCache:
    def __init__(self, root, ttl_hours: float = 24.0, refresh: bool = False):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.ttl = ttl_hours * 3600
        self.refresh = refresh  # True = ignore everything already cached

    def _path(self, key: str) -> Path:
        return self.root / (re.sub(r"[^A-Za-z0-9_.-]", "_", key) + ".json")

    def get(self, key: str, ttl_hours: Optional[float] = None) -> Any:
        if self.refresh:
            return None
        ttl = self.ttl if ttl_hours is None else ttl_hours * 3600
        path = self._path(key)
        try:
            if time.time() - path.stat().st_mtime > ttl:
                return None
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def set(self, key: str, value: Any) -> None:
        path = self._path(key)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value), encoding="utf-8")
        tmp.replace(path)
