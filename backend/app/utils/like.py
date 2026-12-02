r"""用户输入进 SQL `LIKE` 前的转义（全仓唯一一份）。

## 为什么不能直接 `f"%{keyword}%"`

`%` 与 `_` 是 SQL `LIKE` 的**通配符**：`%` 匹配任意长、`_` 匹配任意一个字符。
用户把它们当普通字符输入，于是：

| 用户输入 | 未转义时的实际语义 | 用户以为 |
|---|---|---|
| `%` | `LIKE '%%%'` = **匹配全部行** | 「找名字里有 % 的」→ 结果列出一整页 |
| `_` | `LIKE '%_%'` = 匹配**任意非空** | 「找名字里有下划线的」→ 全项目都命中 |
| `a_b` | `a` + 任意 + `b` | 字面量 `a_b` → 混进 `axb`/`a-b`/`a1b` |

前两行是本仓实测过的形态（`tests/test_assets_api.py` 有对应用例）：搜索框里

## 转义规则

`like_pattern` 把三样东西各加一个转义符前缀：转义符自身、`%`、`_`。
**转义符自身也必须转**，否则用户输入 `\%` 时，先替 `%` 加转义符得到 `\\%`，
而 LIKE 引擎读成「字面反斜杠 + 通配 %」—— 转义反而被自己打开了。

所以 `.like(like_pattern(kw), escape=LIKE_ESCAPE)` 这一对要**成对出现**。

⚠️ 但这里的「必须」比它看起来的弱：**去掉 `escape=` 并不会让
转义失效**。本机 `sql_mode` 不含 `NO_BACKSLASH_ESCAPES`，MySQL 默认就把反斜杠当
LIKE 转义符 —— 两者等价，实测删掉 `escape=` 后 17 passed。它要真归零，得开
`NO_BACKSLASH_ESCAPES`（或换一个非 MySQL 后端）。

**真正的风险是反向的**：有人为了「看起来更安全」把 `LIKE_ESCAPE` 改成 `!` 之类
非反斜杠字符，那时才是真失效。所以 `escape=` 要保留并与 `LIKE_ESCAPE` 同步改
**本模块不能被当成可省略的工具函数**，两个 router 都得引用它而不是自己拼。

## 为什么是公共模块而不是每个 router 各写一份

「同一条规则散落多处必然分叉」在本仓已经付出过代价
（见 `services/asset_refs.py` 与 `utils/pagination.py` 的模块 docstring）。
`assets`（资源名）与 `bank`（变量名）是两个都在用户搜索框里出现的筛选，
一旦有人只改一处的转义表，另一处的 `%` 搜索就静默退化成「匹配全部」。
"""

from __future__ import annotations

# LIKE 的转义符。**必须与 `.like(..., escape=...)` 的实参一致** ——
# 两处各写一个字面量就等于「有一个字面量在骗你」。
LIKE_ESCAPE = "\\"


def like_pattern(keyword: str) -> str:
    """把用户输入包成一个**通配符已转义**的 `LIKE` 模式。

    前后补 `%` 表示「包含」（子串匹配）—— 与各端点的产品口径一致：
    资源库搜名字、全局变量搜变量名，都是「搜到名字里有这几个字的」。

    入参 `None` / 空串 / 全空白一律退化成 `'%%'`（匹配全部），与调用方
    「`if keyword:` 为假就不加这个条件」的写法等价 —— 两道闸门给出
    同一个答案，所以哪一道漏掉都不改变结果。
    """
    kw = (keyword or "").strip()
    for ch in (LIKE_ESCAPE, "%", "_"):
        kw = kw.replace(ch, LIKE_ESCAPE + ch)
    return f"%{kw}%"