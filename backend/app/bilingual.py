"""用户可见错误的「中英双列」基元（2026-10-30 审计 P0-1/P0-2/P0-3）。

## 为什么是独立模块
三处都要用它，但都不能拖重依赖：
- `app/template/functions/*`（渲染子进程里跑，不能因为 import 带进 web 框架）
- `app/services/*`（asset 链）
- `app/schemas/*`（pydantic 校验器，被路由层 import）

所以这里**零 import**（除了 `re`）。

## 契约（与 `TemplateRenderError.message_en` 完全一致）
- `str(e)` 永远是中文 —— 它是 `knowledge_for_error()` 的归因判据，也是旧调用方
  唯一能读到的东西。
- `.en` 是英文同义句；空串 = 没提供，消费方回落中文。
- `en_of()` 是取英文的半的**唯一**入口：有 `.en` 用 `.en`，异常本身是英文就用
  原文，都不是就给调用方给的通用英文。**绝不**把中文原文塞进英文位。
"""

from __future__ import annotations

import re

_CJK_ANY = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


class BilingualValueError(ValueError):
    """`str(e)` 中文 + `.en` 英文的 `ValueError`。"""

    def __init__(self, message: str, en: str = "") -> None:
        super().__init__(message)
        self.en = en


def en_of(exc: BaseException, fallback: str) -> str:
    """取异常的英文半；绝不把中文原文塞进英文句。

    1. `exc.en`（本模块的 `BilingualValueError` 家族）
    2. 异常文本本身不含汉字（jinja2 / jsonpath_ng 等第三方英文异常）
    3. 都没有 → `fallback`（一句**通用英文**，丢细节也不混杂语言）
    """
    en = getattr(exc, "en", "")
    if isinstance(en, str) and en.strip() and not _CJK_ANY.search(en):
        return en
    text = str(exc) or ""
    if text.strip() and not _CJK_ANY.search(text):
        return text
    return fallback
