r"""静态资源引用提取与派生列同步（规格 §3.2、§2-D10/D12）。

## v1 只认**静态** `asset:<数字>`

`asset:${vars.global.avatar_id}` 这类插值**不**计入引用，因此删除保护对它无效。
取静态是为了让删除判定**可以在删除那一刻做完**：id 一旦可以被插值/算出来，
删除时就没法静态判定引用关系，问题会从「删的时候说清」推迟到「运行时才炸」。
要按请求动态选图走「内联 ≤64KB base64」那条路（规格 §6）。

## 提取口径：**任何位置都算引用**

`asset:<id>` 是否成立与它在 body 里的位置、与它在不在模板语法内部**完全无关**。
这不是偷懒而是安全方向：删除保护宁可多拦（误报一条 400，用户把那段文本改掉
即可），绝不可漏报（漏报 = 删掉正在被引用的资源，用户接口当场坏掉）。
所以正则**故意不加**「前面必须是行首/空白/引号」这类前置条件
`xasset:12`、`<img src=asset:12>`、`{{ asset:12 }}` 都算引用。
给提取加上下文判断就是打开漏报口子。

（收尾**要**用 `(?!\d)`，**不要**用 `\b`：`\b` 在 "asset:12" 与 "asset:12abc"
之间的行为依赖前一字符是否词字符，不够显式。`(?!\d)` 的承重与否取决于量词：
量词无界（`\d*`）时它是恒真的冗余；量词有界（`\d{0,9}`）时它**承重**
去掉它会把 11 位串截成前 10 位当引用，语义从「不是引用」变成「引用了另一个
id」。**判断一个收尾守卫是不是恒真，先看量词有没有界**，别凭它当前的行为
下结论。正则旁的注释与 `TestExtractAssetRefs` 记着这条。）

## 派生列 `api_examples.asset_refs` 的同步策略

| 问题 | 答案 |
|---|---|
| 何时写 | **每次给 `response_body` 赋值时自动重推**（ORM 属性 `set` 事件） |
| 谁触发 | 构造器、`ex.response_body = …`、回滚/还原的 `setattr`、回收站还原、`clone`/`clone_api`、端口导入 —— 一律自动 |
| 何时读 | 只在「反查谁引用了它」时读：`JSON_CONTAINS` 打这个小 JSON 列 |
| 空引用 | 存 `NULL`（不是 `[]`）：绝大多数模板没有引用，NULL 让这列在绝大多数行上是空的 |
| 与 body 不一致时谁说了算 | **body 是唯一真源**，但只在**写路径**同步 |

最后一行展开：不一致来自两处 —— (1) 迁移 `0042` 加列前的**存量行**
（已由该迁移的 backfill 覆盖，见 `backfill_asset_refs`）；
(2) **绕过 ORM 的写库**。此时以库里那一行为准，**不在读路径重算**
读时重算意味着资源库列表每翻一页都要把该项目所有模板的 response_body
（每行可达 16MB）拉进 Python 跑正则，那正是这一列要消灭的成本。

**所以口径是「一致性由写路径维护」，不是「无条件保证」。** 绕过 ORM 写库会让
删除保护漏拦；`find_unreconciled_examples()` 可以把这类行查出来（见下）。

### 为什么用 ORM 事件而不是「每个写入点手写一行」

`response_body` 的写入点有 **8 处**，今后还会加：

| # | 位置 | 写法 |
|---|---|---|
| 1 | `routers/examples.py` `create_example` | 构造器 kwargs |
| 2 | `routers/examples.py` `update_example` | `setattr` 循环 |
| 3 | `routers/examples.py` `clone_example` | 构造器 kwargs |
| 4 | `routers/apis.py` `clone_api` | 构造器 kwargs |
| 5 | `services/example_versions.py` `rollback_to_version` | `setattr` |
| 6 | `routers/audit.py` `_restore_example`（update 分支） | `setattr` |
| 7 | `services/recycle.py` `restore_example_from_snapshot` | `ApiExample(**kwargs)` |
| 8 | `routers/port.py` 导入 | 构造器 kwargs |

手写一行 `example.asset_refs = …` 的写法每漏一处，就静默打开一个
「删掉正在被引用的资源」的口子，而且症状极难查（表现为运行时拿到坏图，
不是保存时报错）。属性 `set` 事件把这 8 处一次性全兜住：它只在**赋值**时触发，
**加载与 refresh 都不触发**（实测过），所以读路径零开销。

### ⚠️ 绕过形态：哪些守住了、哪些没守住（如实列出）

事件只覆盖**ORM 属性赋值**。以下写法都**不会**触发，已实测确认：

| 绕过形态 | 源码级断言能抓住吗 |
|---|---|
| `update(ApiExample).values(response_body=…)` | ✅ 能 |
| `update(ApiExample).values(**fields)`（字段来自 dict 变量） | ❌ **不能** |
| `session.query(ApiExample).update({ApiExample.response_body: …})` | ❌ **不能** |
| `session.bulk_update_mappings(ApiExample, [{...}])` | ❌ **不能** |
| `text("UPDATE simmock_api_examples SET response_body=…")` | ❌ **不能** |
| `insert(ApiExample)` / `ApiExample.__table__.insert()` | ❌ **不能** |

`TestSyncBypassTripwires` 的源码断言**只**覆盖第一行那一种字面形态。
所以它守的不是「没人绕过 ORM」，是「没人写 `.values(response_body=` 这一行
源码的形状」。**不要把它当成绕过路径的完整防线。**

真正的兜底是 `find_unreconciled_examples()` + 迁移 backfill：
前者能在运行期把绕过路径造成的不一致行查出来（用于自检/运维排查），
后者保证存量数据一开始就一致。

⚠️ **模块导入方向**：`models/example.py` 在文件末尾调 `install_asset_refs_listener()`，
所以本模块**不允许在模块级 import app.models**（否则成环）。需要模型的地方一律
在函数体内 import。
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any

from sqlalchemy import func, select
from app.services.asset_errors import AssetError
from sqlalchemy.ext.asyncio import AsyncSession

# 规格 §9 逐字文案。任务 8/9 保存 asset 格式模板时直接复用这一个常量。
ASSET_REF_ERROR_MSG = "资源格式下模板应为 asset:<资源ID>"
#: 同一句的英文同义体。**规格只钉中文**；英文只用于
#: `message_en` 出口（预览 500 / mock 500），`str(e)` 仍是上面那句。
ASSET_REF_ERROR_MSG_EN = "An asset-format template must be exactly one asset:<resource id> reference"

# `Asset.id` 是 MySQL INT（`simmock_schema.sql` 同一列型），上界 2**31-1。
# 位数上限（≤10 位）只防 CPython 的 4300 位转换上限；10 位数字里仍有
# 2147483648..9999999999 落在 INT 之外，必须再按数值上界过滤。
_MAX_ASSET_ID = 2_147_483_647

# asset: + [1-9] 开头的一串 **ASCII** 数字（**至多 10 位**）。两条边界缺一不可：
#   1. 位数 ≤10：`Asset.id` 是 INT，且 Python 3.11+ 对超长十进制串有转换上限；
#   2. 数值 ≤ `_MAX_ASSET_ID`：10 位数字里 2147483648..9999999999 仍越界。
# 首个数字限定 1-9：资源 id 自增从 1 开始，`asset:0` / `asset:007` 不是合法引用。
# 数字类写 `[0-9]` 而不是 `\d`：Python 的 `\d` 默认匹配 Unicode Nd（如 ٢），
# 前端 JS 的 `\d` 只匹配 ASCII；若这里放行，`asset:1٢` 会在后端被 int() 读成 12，
# 同一份正文两端判定不一致。收尾守卫仍用 `(?!\d)`（Unicode 感知），
# 这样 `asset:1٢` 既不会被截成 id=1，也不会被当成合法引用。
# 前面**不加**任何前置条件 —— 见模块 docstring「任何位置都算引用」。
#
# ⚠️ **量词有界，所以收尾守卫 `(?!\d)` 从冗余变成承重。**
# 这正是模块 docstring 那条一般规律：量词无界（`\d*`）时贪婪已经把数字吃干净，
# `(?!\d)` 恒真、删了没区别；量词有界（`\d{0,9}`）时若**没有** `(?!\d)`，
# `asset:` + 11 位会被截成前 10 位当引用 —— 语义从「不是引用」悄悄变成
# 「引用了另一个 id」（实测：去掉守卫后 `asset:`+11 个 9 抽出 10 个 9）。
# 反向也承重：`\b` 不能替代它（"asset:12abc" 的 `\b` 位置依赖前一字符）。
# 要改这个正则，先看 TestExtractAssetRefs 与 TestOverlongDigitRuns。
#
# **位数上界取 10，对齐真实列宽**：`Asset.id` 是 `Column(Integer)`，
# MySQL INT 最大 2147483647 = **10 位**（模型与 `simmock_schema.sql:432`
# 都是 INT，两处一致）。所以 11 位以上的 id 在库里**不可能存在**，
# 判「不是引用」是精确的而非保守近似。
# 曾用 19 位（BIGINT 语义）—— 那是把一个更宽的整数类型套在了 INT 列上，
# 会让 11~19 位本不该存在的串仍算引用（过拦）。两种取向都不漏报，
# 但对齐列宽的那份判据更贴近事实、边界用例也更好读。
#
# 数值上界在两条路径（`extract_asset_refs` 与 `parse_asset_ref`）都要生效，
# 否则「能被严格解析的引用一定被删除保护看见」这条方向性不变量会破。
_REF_RE = re.compile(r"asset:([1-9][0-9]{0,9})(?!\d)")

# 整串严格解析（parse_asset_ref 用）：只允许前后空白，**必须整串就是一个引用**。
# 用 \A...\Z 而不是 ^...$：后者会让「必须整串」这件事依赖 `$` 的换行语义，
# 不够显式。\s* 已覆盖前后换行。
#
# 这里**不再**写 `(?!\d)`：\Z 已经承同一个职务，且「整串」这个约束是它的本职
# —— 加一个在 \Z 之前必然为真的守卫只是冗余。宽松那条需要它，纯粹是因为
# 它不在尾部锚定。
_STRICT_RE = re.compile(r"\A\s*asset:([1-9][0-9]{0,9})\s*\Z")

_installed = False
# 重入哨兵。**单靠 `_installed` 是不够的**：`install()` 内部那句
# `from app.models.example import ApiExample` 会触发 `models/example.py` 末尾的
# `_install_refs()` 重入本函数 —— 此刻 `_installed` 若还没置位，内层会完整装一遍，
# 外层回来再装一遍，结果是两个监听器（每次赋值跑两遍正则）。
# 触发顺序实测可行：干净进程里先 `import app.services.asset_refs`（它不在模块级
# import models，所以此刻 models 还没加载）→ 再调 `install()`。
_installing = False


def extract_asset_refs(body: str | None) -> list[int]:
    """从 body 文本抽出去重后的静态资源 id，保持出现顺序。

    任务 8/9 的运行时下发与预览端点**必须复用本函数**（规格 §6：不允许两处
    各写一遍解析）。纯函数：不碰 DB、不碰请求上下文，可直接单测。

    ⚠️ **位数上限（10 位）是承重语义，不是防御性编程**：上界对齐
    `Asset.id` 的真实列宽（INT = 2147483647 = 10 位），超过它的数字串在库里
    不可能对应资源，判「不是引用」是对的。它同时是**不抛异常**的保证
    —— Python 3.11+ 对十进制串转 int 有 4300 位上限（`sys.set_int_max_str_digits`
    控制的 CVV-2020 缓解项），无界的 `int()` 遇到 5000 位会抛 `ValueError`。
    本函数被 ORM 的 `set` 事件调用，那条路径**不在任何 try/except 里**，
    于是异常直接冒到全局兜底 → **500**（`asset:` + 5KB body 即可稳定复现）。
    正则的长度上界就是那条 try/except —— 见 `_REF_RE` 旁的注释。
    """
    if not body:
        return []
    out: list[int] = []
    seen: set[int] = set()
    for m in _REF_RE.finditer(body):
        i = int(m.group(1))
        if i > _MAX_ASSET_ID:
            # 10 位但超出 INT 上界，库里不可能对应资源。
            continue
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
        raise AssetError(ASSET_REF_ERROR_MSG, ASSET_REF_ERROR_MSG_EN)
    # ⚠️ 这里的 `int()` **必须**落在正则已限长（≤10 位）的前提之下：无界输入
    # 会撞 Python 3.11+ 的 4300 位上限抛 `ValueError`，而本函数的 `ValueError`
    # 是**有契约的**（文案必须是规格 §9 逐字那句，`mock.py` 与 `assets.py`
    # 都靠它把失败翻成 400）。让内部异常冒充它，等于把 CPython 的实现细节
    # 当成用户文案回显出去 —— 实测过：漏掉上界时 5000 位 body 会让
    # `/raw` 返回「Exceeds the limit (4300 digits) ... set_int_max_str_digits」。
    value = int(m.group(1))
    # 10 位数字不都落进 MySQL INT：2147483648..9999999999 能通过
    # `_STRICT_RE`，却永远匹配不到 `Asset.id`。在解析真源这一层拒绝，
    # 保存期与 /mock 同口径；否则会落一条永远解析不到的 asset 引用。
    if value > _MAX_ASSET_ID:
        raise AssetError(ASSET_REF_ERROR_MSG, ASSET_REF_ERROR_MSG_EN)
    return value


# ---------------------------------------------------------------------------
# 派生列同步：ORM 属性事件
# ---------------------------------------------------------------------------


def install_asset_refs_listener() -> None:
    """给 `ApiExample.response_body` 挂 `set` 事件，每次赋值重推 asset_refs。

    由 `models/example.py` 在文件末尾调用（模型定义处是这条不变量的自然归属：
    「这个模型的这一列由谁维护」）。

    **幂等，且对「重入」也幂等**：重复调用、以及 `install()` 自身触发的
    `models/example` 导入引发的重入，都只装一个监听器。这两件事需要两个哨兵
    （`_installed` / `_installing`）—— 只用一个都会漏：只用 `_installed` 会在
    重入时叠成两个（实测 `LISTENERS: 2`），只用 `_installing` 则挡不住
    「先 import 完 models 再重复调用」。

    两条都不是理论问题：模型的 import 时机取决于调用方从哪儿开始 import，
    而本文件在模块级**故意**不 import models（否则成环），所以「先 import
    本模块」是完全正常的调用顺序。
    """
    global _installed, _installing
    if _installed or _installing:
        return
    _installing = True
    try:
        from sqlalchemy import event

        # ⚠️ 这一句 import 会触发 models/example.py 末尾的 _install_refs() 重入
        from app.models.example import ApiExample

        def _sync(target: Any, value: Any, oldvalue: Any, initiator: Any) -> None:
            # 普通属性赋值（InstrumentedAttribute 是数据描述符，走的就是它的
            # __set__，flush 时这次改动会被认出来）。不要用 object.__setattr__
            # 「绕过」什么 —— 那只会绕过 Python 层的普通路径，不绕过 flush。
            # 空引用写 Python `None`。模型那列声明了 `JSON(none_as_null=True)`，
            # 所以它会落成**真正的 SQL NULL** 而不是 JSON 字面量 `null`
            # —— 后者会让所有 `asset_refs IS NULL` 条件静默失效
            # （backfill 与自检都以它作条件）。别把 `none_as_null` 去掉。
            target.asset_refs = extract_asset_refs(value) or None

        event.listen(
            ApiExample.response_body, "set", _sync, retval=False, propagate=True
        )
        _installed = True
    finally:
        _installing = False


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


async def referencing_operations(
    session: AsyncSession, project_id: int, asset_id: int
) -> list[dict]:
    """哪些**接口请求操作**把这个资源当作请求体（0047）。

    只认一种用法：``form-data`` 里 ``type='file'`` 行的 ``asset_id``。
    （``binary`` 格式在 0048 被整块去掉，原先的 ``http_body_asset_id`` 列也随之删除。）

    ## 为什么在 Python 里逐行扫，而不用 ``JSON_CONTAINS``

    ``referencing_examples`` 打的是 ``api_examples.asset_refs`` 这个**派生小
    JSON 列**（有 JSON_CONTAINS 可用）。操作表没有这样的派生列，而
    ``http_form_data`` 是**行内嵌套**（要匹配 ``rows[].asset_id``），
    ``JSON_CONTAINS`` 只能判「顶层数组里有没有这个值」，判不了嵌套字段。

    另一条：``JSON_CONTAINS`` 是 **MySQL 专有函数**（sqlite 3.45 直接
    ``no such function``，实测）。这条守卫刻意不押在 SQL 函数上：一个项目的
    操作数是几百量级（不是模板表那个量级），Python 里扫的代价可忽略，换来的是
    SQL 层怎么变都不影响这条防线。

    ## 为什么删/转外链必须拦

    ``convert-to-url`` 会清空 ``content_b64``。放行的后果不是「多一个孤儿
    资源」，而是那个操作在运行期**静默发一个空 body** —— 用户从「转了个外链」
    到「某个接口的请求体空了」之间没有任何线索。与响应引用同一条理由：
    宁可多拦一条 400，不可漏报。

    作用域只限 ``project_id``（资源是项目级的），返回的操作名只可能是本项目的。

    排序固定为 ``BankOperation.id``：同一条 400 文案每次刷新都要一样，否则用户
    截图反馈对不上、也没法写稳定的回归测试（与 ``referencing_examples`` 同理由）。
    """
    from app.models.bank_operation import BankOperation

    rows = (
        await session.execute(
            select(
                BankOperation.id, BankOperation.name, BankOperation.http_form_data,
            ).where(
                BankOperation.project_id == project_id
            ).order_by(BankOperation.id)
        )
    ).all()
    wanted = int(asset_id)
    hits: list[dict] = []
    for op_id, name, form_data in rows:
        if _operation_uses_asset(SimpleNamespace(http_form_data=form_data), wanted):
            hits.append({"id": op_id, "name": name or f"操作 {op_id}"})
    return hits


def _operation_uses_asset(op: Any, asset_id: int) -> bool:
    """这个操作有没有把 asset_id 当请求体。

    只认一种写法：``http_form_data`` 里 ``type='file'`` 行的 ``asset_id``。
    刻意**不做**模糊匹配 —— 在 JSON 文本里搜 ``"asset_id": 12`` 之类的串会把
    ``value`` 里恰好写着这个数字的文本行也算成引用（误拦），而误拦的代价是用户
    删不掉自己的资源。

    读列用 ``getattr`` 兜底：调用方可能传 op-like 替身（测试替身没有这些属性）。
    """
    for row in getattr(op, "http_form_data", None) or []:
        if isinstance(row, dict) and row.get("type") == "file" \
                and row.get("asset_id") == asset_id:
            return True
    return False


async def ref_counts(
    session: AsyncSession, project_id: int, asset_ids: list[int]
) -> dict[int, int]:
    """一批资源各自的引用数（规格 §7 的列表「引用数」）。

    **语义 = 引用它的模板数**，不是引用出现次数：一个模板里 `asset:5` 写 3 次
    仍然只计 1。所以它是「有几份响应在用它」，字段名表达不了这层，调用方
    的文案要说「N 处引用」而不是「N 次引用」。

    **一次查询搞定**：把 N 个 `SUM(JSON_CONTAINS(asset_refs, '<id>'))` 聚合成
    一行。不走 N+1 的 per-id count，也不用 `JSON_TABLE`/`JSON_OVERLAPS`
    （后者要 MySQL 8.0.17+，本项目只保证 8.0）。

    **为什么不用「WHERE (jc1 OR jc2 …) 拉回行再在 Python 里数」**（我第一版
    的写法）：那样 `ref_counts` 会和 `referencing_examples` 对同一份脏数据
    给出**不一致**的答案 —— `[[12]]` 这种嵌套数组被 SQL 递归命中（删除被拦），
    但 Python 侧「顶层是不是这个 id」判 false（列表显示 0 处引用）。
    用户会看到「0 处引用」却又删不掉，自相矛盾。现在改成直接复用同一个
    `JSON_CONTAINS` 谓词做聚合，两个出口对任何数据（含脏数据）都给同一答案。
    代价是 `WHERE OR` 的短路没了 —— 但 `asset_refs` 没有索引，两条路都是
    全表扫这个小列，差别可忽略。

    返回值对入参里的每个 id 都有一项（含 0），前端不必自己补默认。
    """
    from app.models.api import Api
    from app.models.example import ApiExample

    wanted = sorted({int(i) for i in asset_ids})
    if not wanted:
        return {}
    cols = [
        func.coalesce(
            func.sum(func.json_contains(ApiExample.asset_refs, json.dumps(i))),
            0,
        ).label(f"c{i}")
        for i in wanted
    ]
    row = (
        await session.execute(
            select(*cols)
            .select_from(ApiExample)
            .join(Api, Api.id == ApiExample.api_id)
            .where(Api.project_id == project_id)
        )
    ).one()
    return {i: int(getattr(row, f"c{i}") or 0) for i in wanted}


async def find_unreconciled_examples(
    session: AsyncSession, project_id: int, limit: int = 50
) -> list[dict]:
    """找出「派生列与 body 不一致」的模板 —— 运维/自检用（规格 §3.2 的兜底）。

    两个方向都查，判定闭合：

    | 方向 | SQL 粗筛 | Python 精确判 | 典型来源 |
    |---|---|---|---|
    | 漏了 | `asset_refs IS NULL` + body `LIKE '%asset:%'` | 有引用 | 0042 加列前的存量行 |
    | 脏值残留 | `asset_refs IS NOT NULL` + body 无 `%asset:%` | 无引用 | 绕过 ORM 的写库 |

    **SQL 只做粗筛，判定在 Python**：粗筛用 `LIKE '%asset:%'`（任何方言都有，
    且能把候选缩得很小），精确判用 `extract_asset_refs` —— 也就是派生列用的
    同一个函数。不在 SQL 里用 `REGEXP` 精确判，是因为 MySQL 的 `REGEXP` 默认
    跟 collation 走**大小写不敏感**，`Asset:12` 会被判成有引用，而提取函数明确
    只认小写 —— 于是 `asset_refs IS NULL` + body 为 `Asset:12` 的行会被误报成
    不一致。自检工具误报比少报更费人信任，所以宁可多拉一点行进 Python。

    **它不是完整性证明**：绕过 ORM 的写库若把 `asset_refs` 更新成一个非 NULL
    的**错误**值、而 body 里恰好也含引用，本函数查不出来（那是「值错」，不是
    「值空/值冗余」）。

    为什么放服务层而不是读路径顺手查：读路径太热（资源库列表每翻一页都走），
    而这是**低频排查动作**。调用方：管理端自检页、运维脚本。
    """
    from app.models.api import Api
    from app.models.example import ApiExample

    async def _probe(cond) -> list[tuple]:
        return (
            await session.execute(
                select(ApiExample.id, ApiExample.name, Api.path,
                       ApiExample.response_body, ApiExample.asset_refs)
                .join(Api, Api.id == ApiExample.api_id)
                .where(Api.project_id == project_id, cond)
                .order_by(Api.id, ApiExample.id)
                .limit(limit)
            )
        ).all()

    missing = await _probe(
        ApiExample.asset_refs.is_(None)
        & ApiExample.response_body.like("%asset:%")
    )
    stale = await _probe(
        ApiExample.asset_refs.isnot(None)
        & (ApiExample.response_body.is_(None)
           | ApiExample.response_body.notlike("%asset:%"))
    )
    out: list[dict] = []
    for rows, reason in ((missing, "missing"), (stale, "stale")):
        for r in rows:
            # 精确判用派生列自己的函数，别在 SQL 里另写一套规则
            if bool(extract_asset_refs(r[3])) != (reason == "missing"):
                continue
            out.append({
                "id": r[0], "name": (r[1] or "默认响应"), "api_path": r[2],
                "asset_refs": r[4], "reason": reason,
            })
    return out[:limit]
