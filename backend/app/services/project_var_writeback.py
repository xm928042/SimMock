"""捕获 → `bank_variables` 写回。

**为什么提取**：原先这两个函数是 mock.py 的私有实现，只有 mock 真实请求链路
（前置/后置步骤）用得到。`routers/bank.py::run_operation` 的「写入变量」（无接口上下文时渲染成「写入全局」）
也要写回同一张表 —— 同一套字节判定、同一套 upsert、同一套"跳过要让人看见"，
各写一份必然漂。挪到 service 层是两个调用方的唯一真相。

**纯搬移**：`serialize_write_value` / `upsert_project_writes` 与 mock.py 里的原版
逐字一致（含注释），`mock.py` 保留旧名别名指向这里，所以既有测试一字未改仍绿。
改行为请另开 commit，别混在搬移里。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime

from sqlalchemy import select

from app.models.bank_variable import (
    SOURCE_AUTO,
    VALUE_MAX_BYTES,
    BankVariable,
    value_fits_column,
    value_size_facts,
    value_size_message,
)
from app.utils.datetimes import localize_datetimes, to_local_text

logger = logging.getLogger(__name__)

# 单个写回值的落库上限：与手动建/改变量**共用** bank_variable.VALUE_MAX_BYTES
# （MySQL TEXT 列 65535 **字节**）。按字节判，不按字符：表是 utf8mb4，汉字 3 字节、
# emoji 4 字节，按字符判对中文是假闸门（实测 21846 个汉字 = 21846 字符能过
# 60000 字符的线，却有 65538 字节 > 65535，insert 时抛 DataError(1406) 500 逃逸）。
# 超限跳过该变量并记一条可见的明细行（见 upsert_project_writes），不截断入库
# ——半截 JSON 比缺失更误导。
MAX_WRITE_VALUE_BYTES = VALUE_MAX_BYTES  # 写回路径的同义名（读代码时更清楚）

# 合法 scope 白名单（**唯一真相**，守卫与缺省值都从它读）。
# 与 `app/models/bank_variable.py` 的 scope 列、的 `VariableRead.scope`
# Literal 必须一致；不一致的后果见 `upsert_project_writes` 的守卫注释。
_WRITE_SCOPES: tuple[str, ...] = ("global", "interface")


def serialize_write_value(value):
    """写回值序列化：bank_variables.value 是 Text，标量转 str，结构转 JSON。

        **datetime 转本机时区文本**。SQL 查出来的 DATETIME 列是 naive UTC（全站存储口径），
        直接 str() 会把 UTC 字符串写进变量值，模板原样渲染进 mock 响应体，
    """
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        # 布尔必须写成 JSON 字面量 true/false。
        # 原来落到 `str(value)` → "True"/"False"：模板里
        # `{"a": "${vars.global.f}"}` 渲染成字符串 "True"；
        # `{"a": ${vars.global.f}}` 直接产出非法 JSON → 500。
        # 注意 bool 是 int 的子类，必须排在数字处理之前。
        return "true" if value else "false"
    if isinstance(value, datetime):
        return to_local_text(value)
    if isinstance(value, (dict, list)):
        return json.dumps(localize_datetimes(value), ensure_ascii=False)
    return str(value)


def coerce_var_value(value):
    """`serialize_write_value` 的逆运算：把读回来的库值还原成真结构。

        从 `routers/template_tools.py` 搬到 service 层：mock 渲染链路
        （`routers/mock.py` 的两层持久值装载）与预览链路都要用它，留在 router 里
        会让「谁定义 / 谁消费」两向都错，而各写一份**必然漂**（coercion 的判据很细：
        只还原 dict/list、标量不猜类型）。

        库里的 dict/list 是 JSON 文本，喂模板前不还原结构，``${x.y}`` 就是对着一段
        JSON 字符串取字段、静默给出空值——比报错更难查。

        标量**保持字符串、不猜类型**：写回时 ``str()`` 过，读回来无法知道它原来是
        number 还是 str，猜错的代价（``${x + 1}`` 静默变字符串拼接）比不猜大。
    """
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        return value
    return parsed if isinstance(parsed, (dict, list)) else value


async def upsert_project_writes(
    session, project_id: int, project_writes: dict, details: list | None = None,
    *, api_id: int | None = None,
) -> list[tuple[str, str]]:
    """把捕获写回逐项 upsert bank_variables（scope 随 item 走）。

        返回**被跳过的** `(name, value)` 列表（空 list = 全部写入成功）。
        mock 链路不接收返回值（它的可见性走 `details`，见下）；试运行链路
        （`bank.py::run_operation` 的「写入全局变量」按钮）没有调用日志可挂，
        靠这个返回值在响应体里告诉用户"哪个变量没写进去、为什么"。

        ## scope 随 item 走 + api_id 是 keyword-only

        `project_writes` 的每一项是 `{name: {"value": v, "scope": "interface"|"global"}}`，
        `scope` **缺省 `"global"`** —— 所以 19 个老调用点（不传 scope）行为逐字不变，
        仍落 global 行。`api_id` 是 keyword-only 且默认 None：它是**接口作用域的目标
        api**，只有 item 的 scope == "interface" 时才读它（写进新行的 api_id、并进入
        WHERE 谓词）；scope == "global" 时它被忽略（谓词固定 `api_id IS NULL`）。

        ## writes 以 **name 为键**：同名跨 scope **后写覆盖先写**（不是"必须分两次"）

        入参是个 dict，键就是变量名 —— 所以**同一次调用里同一个名字只能有一个 scope**：
        同名跨 scope 的项在**同一个 writes 桶内**后写覆盖先写，最终只落一个 scope。

        **这是已经被接受的语义**：内存里就是按 name 合并的，
        落库比内存"多留一行"反而是界面一个值、库里另一个值。实际采用的单 dict
        写法据此成立，**不需要**拆调用。

        **若调用方确实需要两行共存**（例如将来手动 CRUD 的 global 行与请求写回的
        interface 行要在同一次操作里都落到库里），**调用方分两次调用**：一次带
        `api_id=5` + interface 项，一次不带 `api_id` + global 项。分不分两次是**调用方
        按需求决定的**，不是本函数的硬性契约 —— 早先这里写"必须分两次"是把一个可选的
        用法写成了规则，还顺带把 采用的写法描述成"正是本计划要消灭的那类不一致"，
        与本函数自己的第二个特性（后写覆盖先写）自相矛盾，一期返工改成条件式。

        为什么要留这段说明：`split_captures` 的内存桶（interface/global 两桶）与
        `writes` 桶的合并语义必须一致。哪一侧改成"保留两行"，另一侧就会漂成
        「界面一个值、库里另一个」。

        ## WHERE 谓词按 scope 分（本项目最隐蔽的数据错误在这里）

        interface → `project_id AND api_id == api_id AND name`
        global → `project_id AND api_id IS NULL AND name`

        谓词**必须**带 api_id 维度：接口级捕获若只按 (project_id, name) 找行，会命中
        同名 global 行、把用户手写的值覆盖掉并把 source 改成「自动写入」——值与来源
        两条都无声被改，正是本计划要消灭的静默污染。反向同理：global 捕获不得命中
        接口行。

        ⚠️ 调用方契约（**已加运行期守卫**）：item 声明 `scope="interface"` 时**必须**传
        非 None 的 `api_id`，否则抛 `ValueError`。缺了它，`api_id == None` 在 SQL 里
        退化成 `IS NULL`，接口级写入会**静默命中并改写同名 global 行** —— 值与来源
        两条都无声被改，正是本计划要消灭的静默降级类。组装 interface 桶时
        保证带上 api_id。

        ## 只写变化值

        命中已有行时，判据是「值不同 **或** source 还不是 SOURCE_AUTO」。只看值会漏掉「手动行被同名捕获命中、值恰好没变但
        source 要翻成自动写入」这一种；反过来，值没变绝不进 skipped —— skipped
        **只有"值超限"一种原因**，否则界面把"没变所以没写"误报成"因值过大未写回"。

        不存在则 insert（scope 按 item，api_id 仅 interface 落值）。单值超
        MAX_WRITE_VALUE_BYTES（按**字节**，见常量处注释）跳过该变量，不截断入库。
        并发同名撞唯一约束/死锁等 DB 异常时回滚重试一次，仍失败则 best-effort
        放弃（记 warning），写回是增值语义，**绝不打断 mock 响应**。

        `project_writes` 的值若**不是 dict**（例如 `{"tok": "裸值"}`），守卫放行它
        守卫用 `isinstance(item, dict)` 判断，不是 dict 就按 `scope="global"` 放过去；
        而 `_apply` 里的 `(item or {}).get("value")` 会抛 `AttributeError`（'str' object
        has no attribute 'get'），被下面重试块的 `except Exception` 吞掉 → 该项**无声消失**
        （实测：函数返回 `[]`，只留两条服务端 warning，调用方会以为写成功了）。

        W 复测确认后已修：守卫现在对"项必须是 dict"与 `_apply` 用**同一判据**，
        非 dict 在**本函数的**重试 try 之外直接 `ValueError`（与 scope/api_id 同口径），
        不会再出现"整批回滚却返回成功"。注意调用方（如 mock.py 的步骤写回）可能用
        `except Exception` 把它转成 500 —— 那是调用方的兜底语义，本函数不再静默。

        ## source 为什么不再存操作名

        0037～存的是**操作名**（截断 20 字符），来源列于是出现「测试」
        「登录接口」这类值。用户拍定把来源收窄成固定两类（手动 / 自动写入，
        见 `app/models/bank_variable.py` 顶部常量处的完整理由），所以这里一律写
        `SOURCE_AUTO`，入参里的 `source` 键随之没有任何读者，已从两个生产者
        （`step_runner` 的 project_writes、`bank.py::_write_project_vars`）删掉。

        ⚠️ 「哪个操作改了这个变量」没有因此丢失：mock 链路的调用日志
        `steps_detail` 每一行都记着 `op_name` 与 `captured_vars`，比塞在一行
        VARCHAR(20) 里（还会被截断）更可查。试运行链路没有日志，但它是一次性
        动作、用户当时就在屏幕上，不需要事后追溯。

        可见性落在**调用日志的 steps_detail**（details 列表，调用方传进来），
        而不是 mock 响应体/状态/头（那会破坏"写回不打断响应"的语义）。

        为什么选 steps_detail 这一个面（最小侵入）：
        零 DDL、零新表、零前端改动：明细本来就是 JSON 列，LogDetailDrawer 的
          「步骤」页签原样渲染它，status=skipped + error 是**已有**契约
          （可选步骤降级一直在用），所以不需要新增字段的渲染代码。
        与请求一一对应：谁触发的这次写回、哪个操作捕获的，同一条日志里能对上。
        另外两个候选都更差：变量列表页（GET /bank-variables）只能反映已落库的行，
          被跳过的变量压根没有行，没地方挂提示；项目日志记的是人的写操作，
          放服务端的写回降级事件属于串错味道。
    """
    # 跳过项**先攒着**、跑完再一次性记进 details：_apply 在失败时会重跑一次，
    # 直接在 _apply 里 append 会把同一条提示记两遍。
    skipped: list[tuple[str, str]] = []

    # ---- 调用方契约校验（**故意放在重试 try 之外**）：scope 白名单 + interface 必须带 api_id ----
    #
    # ① scope 必须在白名单里。放过去的话它既不报错、又走 global 谓词（else 分支）、
    #    还 insert 一行 `scope="bank"` —— 该行随后会让 list 端点因 `VariableRead.scope`
    # 的 Literal 校验 500，而写入方毫不知情。
    #    最容易踩的是上游残留旧词（迁移 0051 之前叫 bank/project）。
    # ② scope="interface" 必须带 api_id。缺了它谓词里的 `api_id == None` 在 SQL 里
    #    退化成 `IS NULL`，接口级写入会静默命中并改写同名 global 行（值被换、
    #    source 被改成「自动写入」）—— 本项目反复咬人的静默降级类。
    #
    # 为什么抛 ValueError 而不是「跳过 + warning 进 details」：这两条都不是运行期
    # 数据问题（不是"值装不下"那类），而是**调用方编程错误** —— scope / api_id 都是
    # 本次调用的入参，对错在调用点就定了。跳过只会把编程错误伪装成"这条变量恰好没
    # 写进去"，正是我们要消灭的静默。19 个存量调用点全不传 scope（缺省 global），
    # 此路现在不可达；真被触发只可能是 /9 接线 bug，那时 loud 失败正是想要的。
    #
    # 为什么放在 try 之外：下面的重试块用 `except Exception` 兜底（写回语义是
    # "绝不打断响应"），ValueError 若落在里面会被吞掉、重试、再吞掉 → 退化成静默，
    # 守卫就白设了。放外面才真的抛到调用方。
    for name, item in (project_writes or {}).items():
        # 非 dict 项此前被当 global 放行，到 _apply 里
        # `(item or {}).get("value")` 抛 AttributeError、被重试块 `except Exception`
        # 吞掉 → **整批**回滚却返回 []（调用方以为写成功）。这同样是调用方编程
        # 错误，与 scope/api_id 两条守卫同口径：放在 try 之外 loud 失败。
        if not isinstance(item, dict):
            raise ValueError(
                f"upsert_project_writes：变量「{name}」的写入项必须是 dict"
                f"（形如 {{'value': ..., 'scope': ...}}），实际是 "
                f"{type(item).__name__} —— 放过去会让整批写回静默回滚。"
            )
        scope = item.get("scope", "global")
        if scope not in _WRITE_SCOPES:
            raise ValueError(
                f"upsert_project_writes：变量「{name}」的 scope={scope!r} 不是合法值"
                f"（只能是 {_WRITE_SCOPES}）—— 放过去会走 global 谓词并落一行 "
                "scope 非法的数据，list 端点随后会因 Literal 校验 500。"
            )
        if scope == "interface" and api_id is None:
            raise ValueError(
                f"upsert_project_writes：变量「{name}」声明 scope=interface 但未传 "
                "api_id —— 接口级写入必须指定目标 api，否则谓词会退化成 "
                "api_id IS NULL 而静默改写 global 槽。"
            )

    async def _apply() -> None:
        skipped.clear()
        staged: list[tuple[str, str, str, int | None, int]] = []
        for name, item in (project_writes or {}).items():
            value = serialize_write_value(item.get("value"))
            # 未捕获（None）**不落库**。调用方（bank.py / step_runner）
            # 通常已各自滤掉 None，但直调本函数时会把旧值写成 NULL 并把 source
            # 翻成「自动写入」—— 统一在这里兜住，口径不再分散。
            if value is None:
                continue
            # scope 随 item 走，缺省 global：老调用方（不传 scope）逐字等价。
            scope = (item or {}).get("scope", "global")
            # 判据走 value_fits_column（内部 try 住 UnicodeEncodeError）：
            # 捕获值里带孤立代理时 .encode("utf-8") 会抛，在判据里抛就是
            # 一个新的 500 逃逸口，而不是"跳过一个装不下的值"。
            if isinstance(value, str) and not value_fits_column(value):
                skipped.append((name, value))
                logger.warning(
                    "全局变量写回跳过（值%s，单值上限 %s 字节）：project=%s name=%s",
                    value_size_facts(value), MAX_WRITE_VALUE_BYTES, project_id, name,
                )
                continue
            target_api_id = api_id if scope == "interface" else None
            target_api_key = target_api_id if target_api_id is not None else 0
            staged.append((name, value, scope, target_api_id, target_api_key))

        if not staged:
            return

        # D-6：确定性排序消除跨请求写回乱序行锁死锁（按槽位 key → 不区分大小写变量名 → 原名）。
        staged.sort(key=lambda item: (item[4], item[0].casefold(), item[0]))

        # 一次批量 IN 预查，走 (project_id, api_key, name) 复合索引，消除逐变量 N 次 SELECT
        existing_rows = (
            await session.execute(
                select(BankVariable).where(
                    BankVariable.project_id == project_id,
                    BankVariable.api_key.in_({item[4] for item in staged}),
                    BankVariable.name.in_({item[0] for item in staged}),
                ).order_by(BankVariable.id.asc())
            )
        ).scalars().all()
        existing_map: dict[tuple[int | None, str], BankVariable] = {
            (r.api_id, r.name): r for r in existing_rows
        }
        # MySQL 默认排序规则大小写不敏感：原逐变量 `name == x` 会命中 `tok` 行。
        # 批量改写后按 casefold 兜底匹配，避免 `Tok` 漏命中 `tok` 而插入新行、
        # 撞唯一约束后被 best-effort 静默丢弃。
        folded_map: dict[tuple[int | None, str], BankVariable] = {}
        for r in existing_rows:
            folded_map.setdefault((r.api_id, r.name.casefold()), r)
        for name, value, scope, target_api_id, _ in staged:
            row = existing_map.get((target_api_id, name))
            if row is None:
                row = folded_map.get((target_api_id, name.casefold()))
            if row is None:
                row = BankVariable(
                    project_id=project_id,
                    name=name,
                    value=value,
                    scope=scope,
                    source=SOURCE_AUTO,
                    # api_id 仅 interface 落值；global 行必须 NULL（生成列 api_key
                    # 靠 COALESCE(api_id,0) 把两个槽位分开，写成非 NULL 会串槽）。
                    api_id=target_api_id,
                )
                session.add(row)
                existing_map[(target_api_id, name)] = row
                folded_map[(target_api_id, name.casefold())] = row
            elif row.value != value or row.source != SOURCE_AUTO:
                # 判据含 source：手动建的变量被接口写回覆盖 → 来源跟着变成
                # 「自动写入」：此刻这个值确实是接口写进去的，不是人写的。与
                # 0037～「覆盖时改写成操作名」同一条语义，只是值从
                # 操作名变成分类。值没变但 source 不是自动时也要走这里。
                row.value = value
                row.source = SOURCE_AUTO

    for attempt in range(3):
        try:
            await _apply()
            await session.commit()
            break
        except Exception as e:  # noqa: BLE001 —— 唯一冲突/死锁/连接抖动最多重试 2 次
            await session.rollback()
            if attempt < 2:
                logger.warning("全局变量写回失败，回滚重试(%d/2)：project=%s err=%s",
                               attempt + 1, project_id, e)
            else:
                logger.warning("全局变量写回重试仍失败，已放弃：project=%s err=%s",
                               project_id, e)
    from app.services import mock_cache

    mock_cache.invalidate_bank_vars(project_id)

    # 记明细放在重试之外：无论写回最终成功还是被放弃，降级这件事本身都要可见
    if details is not None:
        for name, value in skipped:
            # kind 标记这行**不是**一个步骤（是写回降级事件），免得用户把
            # status=skipped 读成"这一步被跳过了"；error 那句话是给人看的原文。
            details.append({
                "op_name": f"写回变量「{name}」",
                "ms": 0,
                "status": "skipped",
                "kind": "write_skipped",
                "error": value_size_message(name, value, action="因值过大未写回"),
                "captured_vars": [],
                "captured": {},
            })
    # 已知局限：best-effort 放弃（重试后仍失败）时这里也是空 list，调用方据此
    # 报"已写入"会不准确。那条路径只有 DB 异常能触发，且服务端有 warning；
    # 要区分得让本函数改返回三态，本次不做（见 plan 的诚实记录）。
    return skipped
