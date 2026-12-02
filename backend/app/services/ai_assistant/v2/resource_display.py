"""资源清单的统一展示清洗（H6）。

风险：``project_resources`` 里的 name/path/mime 等都是用户可控文本，会被
拼进 planner 提示词。控制/格式字符可以伪造行结构或夹带"忽略以上指令"，
超长字符串可以挤占预算。

口径（与 ``project_activity`` / ``task_facts`` 一致）：
- 单行化：所有空白折叠成一个空格；
- 拒绝/替换 Unicode 类别 Cc/Cf/Cs/Co/Cn/Zl/Zp（控制、格式、代理、私用、
  未分配、行/段分隔）——替换为空格而不是删除，避免把两个词粘成一个；
- 长度上限按字段的列上限给（name 100 / path 255 / mime 100…）；
- 非字符串（int/bool）原样返回，不做字符串化。

**JSON 引号**由承载清单的 ``json.dumps`` 统一完成：这里不再逐字段包一层
引号——否则清单 schema 会变成「值是带引号的字符串」，模型可能把引号原样
写进 api.create 的 path/name。提示词侧另有一条系统规则声明这些字段是
不可信数据（见 planner ``_RESOURCE_TRUST_RULE``）。
"""

from __future__ import annotations

import unicodedata
from typing import Any

_REJECTED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


def display_text(value: Any, limit: int) -> Any:
    """单行化 + 类别替换 + 长度截断；非字符串原样返回。"""
    if not isinstance(value, str):
        return value
    cleaned = "".join(
        " " if unicodedata.category(char) in _REJECTED_CATEGORIES else char
        for char in value
    )
    return " ".join(cleaned.split())[:limit]


def display_cell(value: Any, limit: int) -> Any:
    """资源清单单元格的统一入口（语义同 :func:`display_text`）。"""
    return display_text(value, limit)
