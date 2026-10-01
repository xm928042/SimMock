"""静态资源引用提取与派生列同步（规格 §3.2、§2-D10/D12）。

## v1 只认**静态** `asset:<数字>`

`asset:${vars.bank.avatar_id}` 这类插值**不**计入引用，因此删除保护对它无效。
取静态是为了让删除保护成为**硬保证**：id 一旦可以被插值/算出来，删除时就没法
静态判定引用关系，保护会退化成「运行时才炸」。要按请求动态选图走「内联 ≤64KB
base64」那条路（规格 §6）。

## 提取口径：**任何位置都算引用**

`asset:<id>` 是否成立与它在 body 里的位置、与它在不在模板语法内部**完全无关**。
这不是偷懒而是安全方向：删除保护宁可多拦（误报一条 400，用户把那段文本改掉
即可），绝不可漏报（漏报 = 删掉正在被引用的资源，用户接口当场坏掉）。
所以正则**故意不加**「前面必须是行首/空白/引号」这类前置条件 ——
`xasset:12`、`<img src=asset:12>`、`{{ asset:12 }}` 都算引用。
给提取加上下文判断就是打开漏报口子。

用 `(?!\d)` 而不是 `\b` 收尾：`\b` 在 "asset:12" 与 "asset:12abc" 之间的行为
依赖前一字符是否词字符，不够显式。

## 派生列 `api_examples.asset_refs` 的同步策略

| 问题 | 答案 |
|---|---|
| 何时写 | **每次给 `response_body` 赋值时自动重推**（ORM 属性 `set` 事件） |
| 谁触发 | 构造器、`ex.response_body = …`、回滚的 `setattr`、回收站还原、`clone`/`clone_api`、端口导入 —— 一律自动 |
| 何时读 | 只在「反查谁引用了它」时读：`JSON_CONTAINS` 打这个小 JSON 列 |
| 空引用 | 存 `NULL`（不是 `[]`）：绝大多数模板没有引用，NULL 让这列在绝大多数行上是空的 |
| 与 body 不一致时谁说了算 | **body 是唯一真源**，但只在**写路径**同步 |

最后一行展开：不一致只可能来自绕过 ORM 的裸 SQL 改库，此时**以库里那一行为准**，
不在读路径重算。那句「不在读路径重算」的代价具体是：资源库列表每翻一页都要把
该项目所有模板的 response_body（每行可达 16MB）拉进 Python 跑一遍正则 ——
那正是 `asset_refs` 这一列要消灭的成本。

**后果要知道**：绕过 ORM 改库会让引用保护失准（漏拦）。所以那条唯一的绕过形态
（core bulk UPDATE）用源码级断言钉住，见下。

### 为什么用 ORM 事件而不是「每个写入点手写一行」

`response_body` 的写入点有 **7 处**（example 创建/更新/克隆、API 克隆、版本回滚、
端口导入、回收站还原），今后还会加。手写一行 `example.asset_refs = …` 的写法
每漏一处，就静默打开一个「删掉正在被引用的资源」的口子，而且症状极难查
（表现为运行时拿到坏图，不是保存时报错）。

属性 `set` 事件把这 7 处一次性全兜住：它只在**赋值**时触发，**加载与 refresh
都不触发**（实测过），所以读路径零开销。

⚠️ **唯一的绕过形态**：`update(ApiExample).values(response_body=…)` 这类
core bulk UPDATE 不触发属性事件。当前全仓没有这种写法，
`tests/test_asset_refs.py::TestSyncBypassTripwires` 用源码级断言钉住这条。

⚠️ **模块导入方向**：`models/example.py` 在文件末尾调 `install_asset_refs_listener()`，
所以本模块**不允许在模块级 import app.models**（否则成环）。需要模型的地方一律
在函数体内 import。
"""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

# 规格 §9 逐字文案。任务 8/9 保存 asset 格式模板时直接复用这一个常量。
ASSET_REF_ERROR_MSG = "资源格式下模板应为 asset:<资源ID>"

# asset: + [1-9] 开头的一串数字。
# 首个数字限定 1-9：资源 id 自增从 1 开始，`asset:0` / `asset:007` 不是合法引用。
# 前面**不加**任何前置条件 —— 见模块 docstring「任何位置都算引用」。
#
# ⚠️ **「asset:1 不得被 asset:12 命中」靠的是 `\d*` 的贪婪，不是收尾守卫。**
# 别看它能吞掉全部数字就想当然地补一个 `(?!\d)`：那个断言**恒为真** ——
# `\d*` 贪婪已经把数字吃干净，后面必然不是数字，加不加结果完全一样
# （实测：去掉 `(?!\d)` 后 `asset:12` 仍抽出 [12]）。
# 真正承重的是 `\d*` 本身：写成 `(\d)` 就会让 "asset:12" 抽出 [1]。
# 同理别用 `\b`：它在 "asset:12" 与 "asset:12abc" 之间的行为依赖前一字符
# 是否词字符，不够显式。要改这个正则，先看 TestExtractAssetRefs。
_REF_RE = re.compile(r"asset:([1-9]\d*)")

# 整串严格解析（parse_asset_ref 用）：只允许前后空白，**必须整串就是一个引用**。
# 用 \A...\Z 而不是 ^...$：后者会让「必须整串」这件事依赖 `$` 的换行语义，
# 不够显式。\s* 已覆盖前后换行。
_STRICT_RE = re.compile(r"\A\s*asset:([1-9]\d*)\s*\Z")

_installed = False


def extract_asset_refs(body: str | None) -> list[int]:
    """从 body 文本抽出去重后的静态资源 id，保持出现顺序。

    任务 8/9 的运行时下发与预览端点**必须复用本函数**（规格 §6：不允许两处
    各写一遍解析）。纯函数：不碰 DB、不碰请求上下文，可直接单测。
    """
    if not body:
        return []
    out: list[int] = []
    seen: set[int] = set()
    for m in _REF_RE.finditer(body):
        i = int(m.group(1))
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def parse_asset_ref(body: str | None) -> int:
    """严格解析**整个** body 为单个资源引用；不合法抛 ValueError。

    文案取自规格 §9（`ASSET_REF_ERROR_MSG`）：`asset:12 后面还有字` 这类形态
    一律拒 —— asset 格式的 body 只能是 `asset:<资源ID>` 一个引用。
    """
    m = _STRICT_RE.match(body or "")
    if not m:
        raise ValueError(ASSET_REF_ERROR_MSG)
    return int(m.group(1))


# ---------------------------------------------------------------------------
# 派生列同步：ORM 属性事件
# ---------------------------------------------------------------------------


def install_asset_refs_listener() -> None:
    """给 `ApiExample.response_body` 挂 `set` 事件，每次赋值重推 asset_refs。

    由 `models/example.py` 在文件末尾调用（模型定义处是这条不变量的自然归属：
    「这个模型的这一列由谁维护」）。幂等：重复调用不叠监听器。
    """
    global _installed
    if _installed:
        return
    from sqlalchemy import event

    from app.models.example import ApiExample

    def _sync(target: Any, value: Any, oldvalue: Any, initiator: Any) -> None:
        # 普通属性赋值（InstrumentedAttribute 是数据描述符，走的就是它的
        # __set__，flush 时这次改动会被认出来）。不要用 object.__setattr__
        # 「绕过」什么 —— 那只会绕过 Python 层的普通路径，不绕过 flush。
        target.asset_refs = extract_asset_refs(value) or None

    event.listen(
        ApiExample.response_body, "set", _sync, retval=False, propagate=True
    )
    _installed = True


# ---------------------------------------------------------------------------
# 反查：谁引用了这个资源
# ---------------------------------------------------------------------------


def refs_contains(asset_id: int) -> Any:
    """`asset_refs` 里含 `asset_id` 的 SQL 谓词。

    ⚠️ **必须用 `JSON_CONTAINS`，不能用 `Column.contains()`**。实测（MySQL
    8.0.44 + SQLAlchemy 2.0.36）：`ApiExample.asset_refs.contains(12)` 编译出的是
    `asset_refs LIKE concat('%%', ?, '%%')`，于是 `[312]` / `[1234]` / `["12"]`
    全都命中 —— 「`asset:1` 不得误匹配 `asset:12`」那条铁律会在**查询层**被打破
    （纯函数层是对的，坏在 SQL 上）。通用 `sqlalchemy.JSON` 没有 MySQL 专用的
    `contains` 运算符覆写，所以必须显式调 `func.json_contains`。

    第二个参数必须是 **JSON 文本字符串**：MySQL 只接受 JSON 字符串或 JSON 类型，
    直接绑 Python int 会报 `3146 Invalid data type for JSON data in argument 2`。
    """
    from app.models.example import ApiExample

    return func.json_contains(ApiExample.asset_refs, json.dumps(int(asset_id)))


async def referencing_examples(
    session: AsyncSession, project_id: int, asset_id: int
) -> list[dict]:
    """哪些响应模板引用了这个资源。**只读 asset_refs 这个小 JSON 列，
    绝不碰 response_body**。

    走 `JSON_CONTAINS` 而不是 `LIKE '%asset:12%'`：`response_body` 是
    MEDIUMTEXT，每行可达 16MB，几百行就是 GB 级扫描（且 LIKE 还会误匹配，
    见 `refs_contains` 的注释）。

    排序固定为 `(Api.id, ApiExample.id)`：同一条 400 文案每次刷新都要一样，
    否则用户截图反馈对不上、也没法写稳定的回归测试。

    作用域只限 `project_id`：资源是项目级的，别的项目即便引用了这个 id
    （跨项目引用是非法的），删本项目的资源也不该被拦 —— 而把别的项目的
    模板名/路径写进报错文案就等于开了个跨项目存在性探测口。
    """
    from app.models.api import Api
    from app.models.example import ApiExample

    rows = (
        await session.execute(
            select(ApiExample.id, ApiExample.name, Api.path)
            .join(Api, Api.id == ApiExample.api_id)
            .where(
                Api.project_id == project_id,
                refs_contains(asset_id),
            )
            .order_by(Api.id, ApiExample.id)
        )
    ).all()
    return [
        {"id": r[0], "name": (r[1] or "默认响应"), "api_path": r[2]}
        for r in rows
    ]


async def ref_counts(
    session: AsyncSession, project_id: int, asset_ids: list[int]
) -> dict[int, int]:
    """一批资源各自的引用数（规格 §7 的列表「引用数」）。

    **一次查询**取回「本项目里引用了这批 id 中任意一个」的所有 asset_refs，
    在 Python 里累加。不用 N+1 的 per-id count，也不用
    `JSON_TABLE` / `JSON_OVERLAPS`（后者要 MySQL 8.0.17+，本项目只保证 8.0）。
    返回值对入参里的每个 id 都有一项（含 0），前端不必自己补默认。
    """
    from app.models.api import Api
    from app.models.example import ApiExample

    wanted = {int(i) for i in asset_ids}
    if not wanted:
        return {}
    counts = {i: 0 for i in wanted}
    rows = (
        await session.execute(
            select(ApiExample.asset_refs)
            .join(Api, Api.id == ApiExample.api_id)
            .where(
                Api.project_id == project_id,
                or_(*(refs_contains(i) for i in sorted(wanted))),
            )
        )
    ).scalars().all()
    for refs in rows:
        if not isinstance(refs, list):
            continue
        for i in refs:
            # isinstance 守卫不是防御性冗余：JSON_CONTAINS 是**递归**匹配
            # （`[[12]]` 也算命中 12），裸 SQL 改库能塞进任意 JSON。
            # 少了它，一个 list 元素会让 `i in wanted` 直接抛 TypeError → 500。
            if type(i) is int and i in wanted:
                counts[i] += 1
    return counts