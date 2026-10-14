"""LLM 回复缓存：按 (provider, system_prompt, user_prompt, max_tokens) 的哈希复用。

目的：重跑同一配置（改断言、改归因、重出报告）时零 LLM 调用。
注意：变体搜索里每个新变体的提示词都不同 → 必然 cache miss，
所以缓存对「最贵的迭代环节」收益有限（它省的是重跑与重判）。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def cache_key(provider: str, system_prompt: str, user_prompt: str,
              max_tokens: int | None = None) -> str:
    """缓存键。必须含 max_tokens——否则改了输出上限会取到陈旧回复。"""
    h = hashlib.sha256()
    for part in (provider, system_prompt, user_prompt, str(max_tokens)):
        h.update(str(part).encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


class ResponseCache:
    """简单的 JSON 文件缓存；读写失败一律降级为「无缓存」，不阻断评测。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._data: dict[str, str] = {}
        try:
            if self.path.exists():
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 —— 缓存坏了不该拖垮评测
            self._data = {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def put(self, key: str, value: str) -> None:
        self._data[key] = value

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
