"""复制 / 还原路径的存量正则体检（第 31 轮）。

clone 与快照还原是**复制已存数据**的写入路径，不过保存期校验。它们会把
加固前落库的存量炸弹再传播一份。这里做**静态体检**并打 `[SECURITY]` 日志：
- 不执行正则、不 spawn（复制存量数据不该因为一条旧规则就整单失败）；
- 运行时仍有 `regex_isolated` 的子进程硬超时兜底；
- 日志是为了"误杀/漏网都要响亮"，而不是阻断。
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.regex_guard import (
    RegexRejected,
    ensure_compilable_regex,
    ensure_safe_regex,
    scan_unsafe_regexes,
)

logger = logging.getLogger(__name__)

#: 可能携带用户正则的字段（与启动体检同口径）。
_SCAN_KEYS = (
    "match_headers", "match_query", "match_body", "match_path_params",
    "pre_steps", "post_steps", "capture_rules",
)


def warn_unsafe_copy(obj: Any, where: str) -> None:
    """扫描一个 example/api/operation 形状的对象，命中就打 warning。"""
    if isinstance(obj, dict):
        picked = {k: obj.get(k) for k in _SCAN_KEYS if k in obj}
    else:
        picked = {k: getattr(obj, k, None) for k in _SCAN_KEYS}
    bad = scan_unsafe_regexes(picked)
    # regex path 不是 dict 里的 `regex` 键，单独体检（clone 接口最容易带它）
    match_type = obj.get("match_type") if isinstance(obj, dict) else getattr(obj, "match_type", None)
    path = obj.get("path") if isinstance(obj, dict) else getattr(obj, "path", None)
    if isinstance(path, str) and path:
        if match_type == "regex":
            try:
                ensure_compilable_regex(path)
                ensure_safe_regex(path)
            except RegexRejected as e:
                bad.append(("path", path, str(e)))
        elif match_type == "template":
            # 第 31 轮 D1：template 的相邻参数（`{a}{b}`）会生成指数回溯正则，
            # 启动体检已覆盖（main.py），copy_guard 必须同口径。
            from app.schemas.api import validate_template_path

            try:
                validate_template_path(path)
            except ValueError as e:
                bad.append(("path", path, str(e)))
    if not bad:
        return
    preview = ", ".join(f"{path}: {pat[:40]}" for path, pat, _ in bad[:5])
    logger.warning(
        "[SECURITY] %s 携带 %d 条被安全闸标记的正则（运行时仍由子进程硬超时兜底；"
        "建议改写）：%s",
        where, len(bad), preview,
    )
