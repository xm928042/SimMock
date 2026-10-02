"""分页 offset 的收敛（全仓唯一一份）。

## 为什么需要它：offset 越界不是「返回空集」，是 **1064 语法错**

SQLAlchemy 把 `.offset(n)` 里的 `n` 当 Python int **直接插进 SQL 文本**。于是
offset 越界时 MySQL 看到的不是一个越界的数，而是 `LIMIT 18446744073709551800, 200`
这样一行字面量 —— 解析 `LIMIT` 时报 **1064 You have an error in your SQL syntax**。

那个异常是 `ProgrammingError`，**不在** `IntegrityError` 里，所以任何
`except IntegrityError` 都接不住；而全仓只给 `AppError` 注册了全局 handler
（`app/errors.py`），于是它一路走到 ASGI 的兜底 = **500**。

触发它只需要一个 query 参数。实测（MySQL 8.0.44 / pymysql，本仓容器）：

| offset | 结果 |
|---|---|
| `0` | OK |
| `2**63 - 1`（有符号 BIGINT 上界） | **OK** |
| `2**64 - 1`（无符号 BIGINT 上界） | **OK** |
| `2**64` | `ProgrammingError 1064` |
| `-20` | `ProgrammingError 1064` |

⚠️ **`LIMIT` 的 offset 是无符号 BIGINT，不是有符号的。** 这一点很容易记反
（`LIMIT row_count` 在 8.0 里也仍是有符号，而 offset 不是），而记反的方向是
「安全」的 —— 会以为自己比真实上界更危险。真实上界是 `2**64-1 ≈ 1.8e19`。

所以**能炸的最小 `page`** 取决于 `page_size`：offset = `(page-1) * page_size`，
`page_size` 上限 200，于是要到 `page ≈ 9.2e16` 才越界。这仍然是一个 query
参数就能到达的值（任何已登录成员都能打），**「要很大的数」不等于「到不了」**。

## 两道防线，互不依赖

| 层 | 作用 | 摘掉它会怎样 |
|---|---|---|
| `Query(..., le=MAX_PAGE)` | 越界输入变成 **422**，用户拿到一句能懂的话 | 输入直达 SQL → 500 |
| `page_offset()` 夹逼 | 无论入参校验还在不在，**进 SQL 的 offset 一定有界** | 只剩第一道，那是「可能被摘掉的那一层」 |

下界也夹：负 offset 与越界一样是 1064（`LIMIT -20, 200` 不合法）。上界只夹
`Query(ge=1)` 是不够的 —— 那正是可能被摘掉的一层。

## 为什么是一份而不是每个 router 各写一个

「同一条规则散落多处必然分叉」在本仓已经付出过代价（`services/asset_refs.py`
的模块 docstring 把它写成了常驻提醒）。本仓有 7 个分页端点、5 个文件，
各自写一遍 `_offset()` 就是 7 个可以各自漂移的副本。

`MAX_PAGE = 1_000_000` 与 `MAX_OFFSET = 400_000_000` 的关系是**算出来的**：
`MAX_PAGE × 200 = 2e8 < 4e8`，所以**任何通过入参校验的请求都不会被夹** ——
夹逼只对「本来就不该到达」的输入生效，对合法输入零影响。
而 `4e8` 离真实上界 `1.8e19` 还有 **11 个数量级**。

⚠️ 本文件**只**管 offset 的收敛，不管 `limit`。`page_size` 的上界由每个端点
自己的 `Query(..., le=200)` 负责 —— 那是接口契约的一部分（前端 page-sizes 的
最大档就是 200），不该由这个模块替它们决定。
"""

from __future__ import annotations

# 页码上界。100 万页远超任何真实项目（`assets` 侧连配额都把项目钉在几百 MB 内）。
MAX_PAGE = 1_000_000

# offset 上界。= MAX_PAGE × 200（各端点 page_size 的最大档），
# 取 2 倍余量，保证「通过入参校验的请求一个都不会被夹」。
MAX_OFFSET = 400_000_000


def page_offset(page: int, page_size: int) -> int:
    """把 `(page, page_size)` 折成一个**两个方向都收敛**的 SQL offset。

    纯函数、可直接单测 —— 端到端用例观察不到「到底是被入参校验拦下的 422
    还是被这里夹住的」，那两层的可观测结果都是「一条正常响应」。

    参数不做类型/范围校验（那是 `Query` 的活）：这里只保证**发出去的值**
    落在 MySQL 吃得下的范围内。
    """
    return max(0, min((page - 1) * page_size, MAX_OFFSET))