"""上游响应快照服务。

职责只有五件事，全部围绕「A 的响应怎么留给 B 用」：

1. **会话归一**：请求头 `X-Mock-Session` → `session_key`（空串 = 未带会话）。
2. **引用扫描**：从模板文本（`${upstream.api[12].body.x}`）与步骤 SQL
   （`:upstream.api.12.body.x`）里抠出 (kind, id)，只加载被引用到的快照。
3. **加载**：按 (project, session, id) 取 TTL 内**最近一次**成功响应。
4. **记录**：把本次成功响应 upsert 进 `simmock_upstream_snapshots`（截断 32KB），
   并按项目节流清理过期行。
5. **可观测性**：响应头 `X-Mock-Upstream` 与调用日志 `upstream_refs` 的格式化。

⚠️ 安全边界（改这里前先读）：
这是**免认证 mock 端点**的热路径。所有 DB 操作都必须由调用方包 best-effort
  （记录失败只 warning，绝不影响响应）；body 必须截断；清理必须节流。
`session_key` **不是鉴权**，只是关联键。跨项目隔离靠 `project_id` 谓词；
  响应头与日志里**不回显** session_key（日志是项目成员可见的，别外泄别人的会话）。
扫描只认**字面量数字 id**（上限 10 位，防超长 int 解析）：动态 id 不加载，
  模板侧会得到 Undefined（可 `default()` 兜底），SQL 侧会 400 点名。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import I18nValueError
from app.models.bank_operation import BankOperation
from app.models.upstream_snapshot import UpstreamSnapshot

logger = logging.getLogger(__name__)

#: 会话头（HTTP 头名大小写不敏感，内部统一小写比较）
SESSION_HEADER = "x-mock-session"
#: 会话 key 的合法形态：1–64 个 ASCII 可见字符（URL 安全、可放进日志/头）
_SESSION_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")

#: 快照存活时长：超过这个时间的行读取时忽略、写入时清理
SNAPSHOT_TTL = timedelta(minutes=30)
#: 单条快照 body 的 UTF-8 字节上限（截断，不加截断标记 —— 加了 JSON 就解析不了）
MAX_BODY_BYTES = 32 * 1024
#: 同一项目两次清理之间的最小间隔（免认证端点，不能每次请求都 DELETE）
_CLEANUP_INTERVAL_S = 60.0
#: 每个项目保留的最大快照行数（防免认证端点被大量 session 值刷爆库；超限淘汰最旧）
MAX_ROWS_PER_PROJECT = 5000
#: 响应头引用扫描的上限（与 mock.py 的 `_MAX_RESPONSE_HEADERS` /
#: `_HEADER_VALUE_MAX_CHARS` 同量级；服务层不 import mock 以避免循环依赖）。
#: 没有这三条上限时，1000 个 1KB 病态头实测 17.5s 冻结事件循环。
MAX_HEADER_SCAN_COUNT = 64
MAX_HEADER_SCAN_VALUE_CHARS = 64 * 1024
#: 响应头引用扫描的**总工作量**预算，与 mock.py 的 `_HEADER_SCAN_WORK_BUDGET`
#: 对齐（4M）。低于渲染侧预算时会出现"扫描被截断没加载、渲染侧仍求值" →
#: 响应头回退字面量。服务层不 import mock 避免循环依赖。
MAX_HEADER_SCAN_WORK = 4_000_000
#: 响应头扫描的 wall-clock 预算：工作量预算（4M）在病态头上可烧 300ms+
#: ；到点停止扫描后续头，优先保证事件循环不被冻住。
#: 极端病态头下可能出现"扫描截断未加载、渲染仍求值"的头回退字面量（P3）。
MAX_HEADER_SCAN_TIME_S = 0.03
#: 单个响应头值的扫描工作量上限（≈20ms）：防止一个 64KB 病态头把 4M 总预算
#: 吃光、后面的真引用被饿死。
MAX_HEADER_SCAN_PER_VALUE_WORK = 200_000
#: 正文模板扫描的 wall-clock 预算：0.87MB/3 万引用实测 123ms、0.95MB 病态
#: 文本 192ms；到点停止扫描，剩余引用按缺失处理。
MAX_TEMPLATE_SCAN_TIME_S = 0.2
#: 单次占位符扫描的工作量上限（≈40ms）：`scan_placeholders_ex_work` 一次调用
#: 无法被 deadline 抢占，1M work 实测 ~200ms。
MAX_TEMPLATE_SCAN_PER_CALL_WORK = 200_000
#: 保存时扫描预算（full）：允许的输入上限 1MB，给足工作量避免截断丢引用；
#: 主保存路径已放到线程（asyncio.to_thread），不会占事件循环。
MAX_SAVE_SCAN_WORK = 2_000_000_000
#: 步骤 SQL 扫描长度上限（1MB SQL 词法实测 88ms；正常步骤 SQL 远小于 256KB）。
MAX_SQL_SCAN_CHARS = 64 * 1024
#: 单次请求最多加载多少个不同引用。模板由项目成员编写，但 mock 端点**免认证**：
#: 一个引用 1000 个 api 的模板会让每次请求加载 1000×32KB≈32MB 并 pickle 进渲染
#: 子进程，构成内存放大。超过上限按 (kind,id) 排序取前 N 个并 warning ——
#: 正常模板远小于此；被截掉的引用是 Undefined（可 default 兜底），不是 500。
MAX_REFS_PER_REQUEST = 64
_last_cleanup: dict[int, float] = {}
#: 非法 session 头的 warning 节流（防止匿名调用方刷日志）
_bad_session_warn_at = [0.0]
#: 引用数超限 warning 的节流
_refs_warn_at = [0.0]
#: 单次引用扫描的最大字符数。模板上限 8MB（template_max_body_mb），但扫描在
#: **父进程事件循环**里同步跑：16MB 病态模板实测 277ms，并发几个就
#: 冻住服务。1MB 已远大于正常模板；超限只扫前 1MB + warning（后面的引用按缺失
#: 处理，Undefined 可 default 兜底）。
MAX_SCAN_CHARS = 1_000_000
#: 占位符扫描的**工作量**上限（不是长度上限）。引擎的 scan_placeholders_ex 按
#: "字符比较次数"计预算；调用方若按 `64*len` 放大，病态模板 100KB 实测 505ms、
#: 1MB 4446ms。固定 1M 让最坏情况回到毫秒级；
#: 超出即 truncated（后面的引用按缺失处理，有 warning）。
MAX_SCAN_WORK = 1_000_000
#: JSON 模板遍历的节点预算。≤1MB 的 JSON 最多约 50 万节点（`["x",...]` 每项
#: 至少 4 字节），2M 等于对合法输入不设限；保留它只是防御异常结构。
#: 旧值 200k 会把 600KB/20 万节点 JSON 末尾的引用静默丢掉 → 渲染侧 500
#: ，所以必须远高于 1MB 文本的可能节点数。
MAX_JSON_NODES = 2_000_000
#: 单次清理最多删多少行（过期删除与上限淘汰都按这个批次；剩余下一分钟继续）。
CLEANUP_BATCH = 2000
#: 单次清理的时间预算：在预算内循环批删直到 ≤cap；超时留到下一分钟。
#: 120ms 预算约删 8k 行/次（2 万行需 2-3 次；单次可能略超预算，批次粒度）；同时保证单请求延迟有界。
CLEANUP_TIME_BUDGET_S = 0.12
#: 清理失败后的重试间隔（比正常 60s 短，但不至于每个请求都重试刷日志）。
CLEANUP_RETRY_AFTER_S = 5.0
_scan_warn_at = [0.0]
#: 扫描结果 LRU 缓存（键 = (len, hash(text))）：同一模板/头/SQL 在保存后会被
#: 反复请求，缓存把冷启动的一次性成本摊掉（单 worker 部署保存即预热）。
_REF_CACHE_MAX = 512
_ref_cache: "OrderedDict[tuple[str, int, int], frozenset[tuple[str, int]]]" = OrderedDict()


def _cache_get(key: tuple[str, int, int]):
    hit = _ref_cache.get(key)
    if hit is not None:
        _ref_cache.move_to_end(key)
    return hit


def _cache_put(key: tuple[str, int, int], refs: set[tuple[str, int]]) -> None:
    _ref_cache[key] = frozenset(refs)
    _ref_cache.move_to_end(key)
    while len(_ref_cache) > _REF_CACHE_MAX:
        _ref_cache.popitem(last=False)

# 模板引用：upstream.api[12] / upstream.api.12 / upstream.example[9] / upstream.example.9
# 只认字面量 id（最多 10 位数字）：动态 id 无法在渲染前加载，文档已写明不支持。
_TEMPLATE_REF_RE = re.compile(
    # 末尾的 (?![0-9]) 是**承重**的：没有它，`upstream.api.12345678901`（11 位）
    # 会被截成前 10 位 `1234567890` —— 于是"引用一个不存在的 id"变成"借用另一个
    # id 的快照"，静默错值（测试工程师实测抓到的缺陷）。方括号形态虽然自带 `]`
    # 边界，也一并加上，保持两种写法口径一致。
    #
    # 第三种形态 `upstream['api'][12]`：运行期
    # `_UpstreamMap` 是 dict，本来就取得到；但**扫描**不认它 → 不加载 → 静默
    # 退化成兜底值。所以这里一并认，三种写法加载口径一致。
    r"upstream\s*(?:\.\s*(api|example)\s*"
    r"(?:\[\s*([1-9]\d{0,9})\s*\]|\.\s*([1-9]\d{0,9})(?![0-9]))"
    r"|\[\s*['\"](api|example)['\"]\s*\]\s*\[\s*([1-9]\d{0,9})\s*\])"
)
# SQL 绑定引用：:upstream.api.12... / :upstream.example.9...
# 同 `_TEMPLATE_REF_RE`：`(?![0-9])` 防止 11 位 id 被截成前 10 位（否则
# collect_step_refs 会去加载一个错误 id 的快照，绑定阶段再因"id 对不上"400，
# 归因指向错误的方向）。
_SQL_REF_RE = re.compile(r":upstream\.(api|example)\.([1-9]\d{0,9})(?![0-9])")
# ---------------------------------------------------------------------------
# 1. 会话归一
# ---------------------------------------------------------------------------
def normalize_session(headers: dict[str, Any] | None) -> str:
    """从请求头取 `X-Mock-Session`，返回合法值或空串。

    非法值（超长/含空白/含非 ASCII）**按没传处理**，不让一个拼错的头把 mock
    响应打成 400 —— 它只是关联键，不是必填参数。warning 做 60s 节流：这是
    免认证端点，一条脏头不能让日志被刷爆。
    """
    if not headers:
        return ""
    raw: Any = None
    for k, v in headers.items():
        if str(k).lower() == SESSION_HEADER:
            raw = v
            break
    if raw is None:
        return ""
    value = str(raw)
    # 不 strip：手册承诺"只允许 [A-Za-z0-9._:-]，含空格按非法处理"。strip 后接受
    # 会让 " ABC " 与 "ABC" 静默合并。
    if value != value.strip():
        value = ""
    if _SESSION_RE.match(value):
        return value
    now = time.monotonic()
    if now - _bad_session_warn_at[0] >= 60.0:
        _bad_session_warn_at[0] = now
        logger.warning(
            "忽略非法的 %s 请求头（只接受 1–64 个 [A-Za-z0-9._:-]）：长度=%d",
            SESSION_HEADER, len(value),
        )
    return ""


# ---------------------------------------------------------------------------
# 2. 引用扫描
# ---------------------------------------------------------------------------
def _bounded_scan_text(text: str) -> str:
    """扫描前按 `MAX_SCAN_CHARS` 截断（防病态模板在事件循环里烧 GIL）。"""
    if len(text) <= MAX_SCAN_CHARS:
        return text
    now = time.monotonic()
    if now - _scan_warn_at[0] >= 60.0:
        _scan_warn_at[0] = now
        logger.warning(
            "模板长度 %d 超过引用扫描上限 %d，只扫描前 %d 字符（其余引用按缺失处理）",
            len(text), MAX_SCAN_CHARS, MAX_SCAN_CHARS,
        )
    return text[:MAX_SCAN_CHARS]


def refs_from_text(text: Any) -> set[tuple[str, int]]:
    """从**一段文本**里抠出 `upstream.(api|example).<id>` 引用（低层入口）。

        ⚠️ 这是"整段文本都当表达式"的低层扫描：`refs_from_template` /
        `refs_from_any` 才是有语义的入口（只扫 `${...}` 与 `$` 指令值）。
        直接对整段模板用它会把**字面量文本**里的 `upstream.api[12]` 也当成引用
        ，mock.py 已改用 `refs_from_template`。
    """
    if not isinstance(text, str) or not text:
        return set()
    text = _bounded_scan_text(text)
    # 早退：绝大多数模板没有 upstream 引用。MEDIUMTEXT 上限 16MB，直接跑
    # 正则实测 6ms/请求；子串判断是 O(n) 但常数极小，先把常态成本
    # 压到接近零。注意不能因此漏掉 `upstream['api']` 形态——它们都含 "upstream"。
    if "upstream" not in text:
        return set()
    refs: set[tuple[str, int]] = set()
    for m in _TEMPLATE_REF_RE.finditer(text):
        kind = m.group(1) or m.group(4)
        raw = m.group(2) or m.group(3) or m.group(5)
        try:
            refs.add((kind, int(raw)))
        except (TypeError, ValueError):  # pragma: no cover —— 正则已限数字
            continue
    return refs


def refs_from_placeholders(
    text: Any, *, budget: list[int] | None = None, max_work: int | None = None,
    deadline: float | None = None, full: bool = False,
    report: list[bool] | None = None,
) -> set[tuple[str, int]]:
    """只扫 `${...}` 占位符**内部**的表达式（字面量文本不算）。

        响应头 value、以及模板里的字符串字面量都该走这个入口。
        `budget` 是**跨多次调用共享**的工作量计数器（列表里一个 int）：
        `refs_from_template` / `refs_from_any` 会给整次请求一个总预算，避免
        "每个字符串各 1M 工作量"叠加。
    """
    if not isinstance(text, str) or not text or "upstream" not in text:
        return set()
    # 没有 `${` 的纯文本不可能含可求值引用：提前返回，别让它消耗共享预算
    # （否则 20 个 64KB 的 "upstream " 字面量头就能把后面的真引用饿死，
    # 实测）。`$${` 也含 `${`，仍进扫描（转义由引擎处理）。
    if "${" not in text:
        return set()
    if budget is None:
        budget = [MAX_SCAN_WORK]
    if budget[0] <= 0:
        return set()
    if deadline is not None and time.monotonic() >= deadline:
        return set()
    if not full:
        text = _bounded_scan_text(text)
    from app.template.engine import scan_placeholders_ex_work

    # full（保存）用引擎的线性默认预算（32n / 8M 封顶）：2B 的 max_work 会
    # 让未闭合 `${` 的重扫接近无界。
    _limit = None if full else min(
        budget[0], MAX_SCAN_WORK,
        max_work or MAX_TEMPLATE_SCAN_PER_CALL_WORK,
    )
    spans, truncated, work = scan_placeholders_ex_work(text, max_work=_limit)
    if truncated and report is not None:
        report.append(True)
    budget[0] -= max(int(work), 1)
    if truncated or budget[0] <= 0:
        # 预算耗尽：后面可能还有引用。按"没扫到"处理（缺失 → Undefined），
        # 但留一条 warning，避免"引用莫名不生效"无法排障（60s 节流防刷日志）。
        now = time.monotonic()
        if now - _scan_warn_at[0] >= 60.0:
            _scan_warn_at[0] = now
            logger.warning(
                "上游引用扫描预算耗尽（引用可能漏加载）：len=%d truncated=%s",
                len(text), truncated,
            )
    refs: set[tuple[str, int]] = set()
    for _start, _end, expr in spans:
        if expr:
            # 表达式里的字符串字面量不是引用（`default(..., 'upstream.api[99]')`）
            refs |= refs_from_text(_strip_string_literals(expr))
    return refs


_STR_LITERAL_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
#: 下标形态 `upstream['api']` / `upstream["example"]` 里的 key 是**命名空间**，
#: 不能当普通字符串字面量剥掉（否则转义双引号形态会漏扫）。
_NS_LITERAL = frozenset({"'api'", '"api"', "'example'", '"example"'})


def _strip_string_literals(expr: str) -> str:
    """把表达式里的普通字符串字面量替换成空串（扫描引用前的去噪）。

    保留 `['api']` / `["example"]` 这类命名空间 key。
    """
    def _repl(m: re.Match) -> str:
        return m.group(0) if m.group(0) in _NS_LITERAL else "''"

    return _STR_LITERAL_RE.sub(_repl, expr or "")


def _refs_from_json_node(
    node: Any, *, _depth: int = 0, budget: list[int] | None = None,
    nodes: list[int] | None = None, deadline: float | None = None,
    full: bool = False, report: list[bool] | None = None,
) -> set[tuple[str, int]]:
    """递归扫描已解析 JSON 模板里的引用。

        规则：
        `$if` 的值是**裸表达式** → 整段扫；
        `$set` 的值是 `{变量: 表达式}` 映射 → 字符串值按模板扫 `${...}`
          （裸串在引擎里是字面量，不整段扫）；
        其它 `$` 指令（`$then`/`$else`/`$raw`/`$switch` 的分支）是**模板内容** →
          只扫其中的 `${...}` 占位符，不能把裸字面量文本当引用（旧实现把 `$then`
          里的普通字符串整段扫，导致误加载/误发 `X-Mock-Upstream`）；
        普通字符串字面量 → 只扫 `${...}`。

        ⚠️ 走 JSON 树而不是在原始文本上跑正则，还顺带解决了 JSON 转义：
        `{"v":"${upstream[\"api\"][1].body.x}"}` 解析后是正常的双引号，
        旧实现在原始文本上匹配不到 `\"` 形态 → 漏加载 → 500。
    """
    if _depth > 100:  # 与 json_ast._MAX_NEST_DEPTH 对齐
        return set()
    if budget is None:
        budget = [MAX_SCAN_WORK]
    if nodes is None:
        nodes = [MAX_JSON_NODES]
    if budget[0] <= 0:
        return set()
    if deadline is not None and time.monotonic() >= deadline:
        return set()
    if nodes[0] <= 0:
        now = time.monotonic()
        if now - _scan_warn_at[0] >= 60.0:
            _scan_warn_at[0] = now
            logger.warning("上游引用扫描节点预算耗尽（引用可能漏加载）")
        return set()
    nodes[0] -= 1
    if isinstance(node, dict):
        if "$raw" in node:
            # 引擎 `_eval_object` 遇 `$raw` 立即返回、**丢弃同对象所有兄弟键**；
            # 扫描侧只跳过 `$raw` 自己的值不够，兄弟键仍是"不会渲染的内容"，
            # 会把假引用算进去、挤占 64 上限。
            return set()
        out: set[tuple[str, int]] = set()
        for k, v in node.items():
            if k == "$if" and isinstance(v, str):
                # 条件里可能有字符串字面量（`== 'upstream.api[1]'`），先剥掉再扫，
                # 否则字面量会被误当引用。
                out |= refs_from_text(_strip_string_literals(v))
            elif k == "$set" and isinstance(v, dict):
                for item in v.values():
                    if isinstance(item, str):
                        # `$set` 的值是模板/表达式：只认 `${...}`。裸串在引擎里
                        # 就是字面量，整段扫会误加载。
                        out |= refs_from_placeholders(
                            item, budget=budget, deadline=deadline,
                            full=full, report=report,
                        )
                    else:
                        out |= _refs_from_json_node(
                            item, _depth=_depth + 1, budget=budget,
                            nodes=nodes, deadline=deadline, full=full,
                            report=report,
                        )
            else:
                out |= _refs_from_json_node(
                    v, _depth=_depth + 1, budget=budget, nodes=nodes,
                    deadline=deadline, full=full, report=report,
                )
        return out
    if isinstance(node, list):
        out = set()
        for item in node:
            if isinstance(item, str):
                # 内联快路径：20 万个 "x" 这种无 upstream 的字符串不必进函数
                if "upstream" in item:
                    out |= refs_from_placeholders(
                        item, budget=budget, deadline=deadline,
                        full=full, report=report,
                    )
                continue
            out |= _refs_from_json_node(
                item, _depth=_depth + 1, budget=budget, nodes=nodes,
                deadline=deadline, full=full, report=report,
            )
        return out
    if isinstance(node, str):
        # 大量无 upstream 的字符串（如 20 万个 "x"）不要逐个进扫描函数
        if "upstream" not in node:
            return set()
        return refs_from_placeholders(
            node, budget=budget, deadline=deadline, full=full,
            report=report,
        )
    return set()


def refs_from_template(
    text: Any, *, full: bool = False, report: list[bool] | None = None,
) -> set[tuple[str, int]]:
    """模板正文的引用扫描：`${...}` 占位符 + `$` 指令里的裸表达式。

        这就是 mock.py 该用的入口。

        合法 JSON：走 JSON 树（转义引号、`$then` 字面量、`$if` 裸表达式都能正确处理）；
        非 JSON / 坏 JSON：退回"只扫 `${...}` 占位符"（文本模式本就不支持指令）。
        超过 `MAX_SCAN_CHARS` 的模板只扫前 1MB：`$` 指令的裸引用在超限后不加载
          （手册已写明这条限制）。
    """
    if not isinstance(text, str) or not text or "upstream" not in text:
        return set()
    # 引用只可能出现在 `${...}` 或 `$if/$set` 裸表达式里，二者都含 `$`。
    # 0.82MB 合法 JSON 只在字段名里出现 upstream（现实形态）时直接早退，
    # 否则每次请求白花 23ms 解析+遍历。
    if "$" not in text and "\\u0024" not in text:
        return set()
    # 键带扫描类型：同一段文本既可能是模板也可能是 SQL，缓存不能串味。
    cache_key = ("tpl", len(text), hash(text))
    if not full:
        cached = _cache_get(cache_key)
        if cached is not None:
            return set(cached)
    budget = [MAX_SAVE_SCAN_WORK if full else MAX_SCAN_WORK]
    deadline = None if full else (time.monotonic() + MAX_TEMPLATE_SCAN_TIME_S)
    if not full and len(text) > MAX_SCAN_CHARS:
        # 大模板**不解析**：3M 节点的 15MB 合法 JSON 实测 json.loads+遍历
        # 1035ms。只扫前 1MB 的 `${...}`；`$if/$switch/$set`
        # 的裸引用在超限模板里不加载（手册已写明）。
        refs = refs_from_placeholders(
            _bounded_scan_text(text) if not full else text,
            budget=budget, deadline=deadline,
            max_work=MAX_SAVE_SCAN_WORK if full else MAX_TEMPLATE_SCAN_PER_CALL_WORK,
            full=full, report=report,
        )
        if not full and budget[0] > 0 and time.monotonic() < deadline:
            _cache_put(cache_key, refs)
        return refs
    try:
        doc = json.loads(text)
    except Exception:  # noqa: BLE001 —— 非 JSON/坏 JSON：只有占位符路径
        return refs_from_placeholders(
            text, budget=budget, deadline=deadline, full=full, report=report,
        )
    refs = _refs_from_json_node(
        doc, budget=budget,
        nodes=[10_000_000 if full else MAX_JSON_NODES],
        deadline=deadline, full=full, report=report,
    )
    if not full and budget[0] > 0 and time.monotonic() < deadline:
        _cache_put(cache_key, refs)
    return refs


def refs_from_sql(sql: Any, *, full: bool = False) -> set[tuple[str, int]]:
    """从步骤 SQL 里抠出 `:upstream.(api|example).<id>` 引用（字面量/注释不算）。

        复用 step_runner 的 `_lex_sql` 代码区段：SQL 字符串字面量/注释里写
        `':upstream.api.9.body.x'` 不该加载快照。
    """
    if not isinstance(sql, str) or not sql:
        return set()
    # 早退：绝大多数步骤 SQL 没有 upstream 字样，没必要跑词法（1MB SQL 实测
    if "upstream" not in sql:
        return set()
    # 只有 `:upstream.` 才是绑定占位；先截断再判（16MB 原文子串检查都贵）。
    if not full:
        sql = sql[:MAX_SQL_SCAN_CHARS]
    if ":upstream." not in sql:
        return set()
    # ⚠️ 不做任何"剥注释"文本早退：那会引入第二套词法，与 step_runner._lex_sql
    # 的 MySQL 规则不一致（MySQL 的 `--` 后必须有空白，`SELECT 1--2` 是代码
    # 不是注释）→ 真引用被误剥、快照未加载、步骤 500。64KB 词法 ~5-8ms/op，
    # 且引用在保存时才算一次（0054），成本可接受。
    cache_key = ("sql", len(sql), hash(sql))
    if not full:
        cached = _cache_get(cache_key)
        if cached is not None:
            return set(cached)
    try:
        from app.services.step_runner import _lex_sql

        # 数据源方言未知（保存事件里没有 datasource 上下文）：取 MySQL + PG
        # 两种词法的代码区段**并集**。多加载无害；只取一种会把另一种方言的
        # 合法代码当注释漏掉。
        spans = (
            _lex_sql(sql, "mysql").code_spans
            + _lex_sql(sql, "postgres").code_spans
        )
    except Exception:  # noqa: BLE001 —— 词法失败退回整段扫（fail-open 仅多加载）
        spans = [(0, len(sql))]
    out: set[tuple[str, int]] = set()
    for start, end in spans:
        for m in _SQL_REF_RE.finditer(sql, start, end):
            out.add((m.group(1), int(m.group(2))))
    if not full:
        _cache_put(cache_key, out)
    return out


def refs_from_any(
    value: Any, *, _depth: int = 0, _budget: list[int] | None = None,
    _deadline: float | None = None, full: bool = False,
    report: list[bool] | None = None,
) -> set[tuple[str, int]]:
    """扫描响应头表里的 upstream 引用（只扫 `${...}`，且有硬上限）。

        ⚠️ 三条上限都是**安全边界**：
        条数 ≤ `MAX_HEADER_SCAN_COUNT`（渲染侧也只处理前 64 条）；
        单值长度 ≤ `MAX_HEADER_SCAN_VALUE_CHARS`（渲染前同样会丢弃超长值）；
        全部头共享一个 `MAX_SCAN_WORK` 工作量预算（跨头总预算，防"每个头各
          1M 工作量"叠加成 17s）。
        没有它们时，`response_headers` 是 JSON 列、保存侧无长度校验，项目成员可写
        1000 个病态头，让每个**免认证** mock 请求在事件循环里烧十几秒。
    """
    if _budget is None:
        _budget = [MAX_SAVE_SCAN_WORK if full else MAX_HEADER_SCAN_WORK]
    # deadline 只算一次并下传：原来每次递归重算，list/tuple 分支又完全不查，
    # 一个 list 值可绕过 30ms 预算扫到 4M 耗尽。
    if _deadline is None and not full:
        _deadline = time.monotonic() + MAX_HEADER_SCAN_TIME_S
    deadline = _deadline if _deadline is not None else float("inf")
    if _depth > 4:  # 响应头是扁平 dict；嵌套只做有限深度防御
        return set()
    if isinstance(value, str):
        # 小值（常规响应头）扫描成本极低，不因 30ms 预算在负载下被饿掉；
        # 只有大值才受 wall-clock 约束。
        if _budget[0] <= 0 or (
            len(value) > 4096 and time.monotonic() >= deadline
        ):
            return set()
        return refs_from_placeholders(
            value, budget=_budget,
            max_work=MAX_SAVE_SCAN_WORK if full else MAX_HEADER_SCAN_PER_VALUE_WORK,
            full=full, report=report,
        )
    if isinstance(value, dict):
        out: set[tuple[str, int]] = set()
        # 头对象形态 {"value": ..., "enabled": ...}：渲染只用 value，
        # 其它键（备注等）里的引用不算。
        items = (
            [("value", value.get("value"))] if "value" in value
            else list(value.items())
        )
        for i, (_k, v) in enumerate(items):
            if i >= MAX_HEADER_SCAN_COUNT or _budget[0] <= 0:
                break
            if isinstance(v, dict) and v.get("enabled") is False:
                # 渲染侧 `_header_render_plan` 会直接跳过 disabled 头（0 工作量）；
                # 扫描侧不跳会白吃预算，把后面的真引用饿死。
                continue
            if isinstance(v, str) and len(v) > MAX_HEADER_SCAN_VALUE_CHARS:
                # 渲染前 `_header_render_plan` 也会因超长丢弃它，不必为它付扫描成本
                continue
            # 大值超时只跳过它自己（continue），不能 break：否则后面的短头
            # （真实引用通常很短）会被一起丢掉，列表头测试实测 refs 变空。
            if (
                isinstance(v, str)
                and len(v) > 4096
                and time.monotonic() >= deadline
            ):
                continue
            out |= refs_from_any(
                v, _depth=_depth + 1, _budget=_budget,
                _deadline=_deadline, full=full, report=report,
            )
        return out
    if isinstance(value, (list, tuple)):
        # 渲染侧对非 str 头值是 `str(v)` 后渲染；扫描侧也按同一形态处理：
        # 先按元素长度闸（避免 10MB 列表直接 str），再当一段模板扫。
        total = 0
        for item in value:
            total += (len(item) + 2) if isinstance(item, str) else 34
            if total > MAX_HEADER_SCAN_VALUE_CHARS:
                return set()
        if total > 4096 and (
            time.monotonic() >= deadline or _budget[0] <= 0
        ):
            return set()
        text = str(value)
        if len(text) > MAX_HEADER_SCAN_VALUE_CHARS:
            text = text[:MAX_HEADER_SCAN_VALUE_CHARS]
        return refs_from_placeholders(
            text, budget=_budget,
            max_work=MAX_SAVE_SCAN_WORK if full else MAX_HEADER_SCAN_PER_VALUE_WORK,
            full=full, report=report,
        )
    return set()


def refs_for_save_template(
    body: Any, headers: Any, *, strict: bool = False,
    report: list[bool] | None = None,
) -> set[tuple[str, int]]:
    """保存时扫描（线性预算）。strict=True 时截断抛错，禁止落库残缺引用。

        `report` 可选：调用方传入列表时，扫描被预算截断会 append True。
        非 strict 的复制/还原路径据此写 NULL（运行时再回退），而不是把残缺
        引用写进列后永久不再回退。
    """
    out = report if report is not None else []
    refs = refs_from_template(body, full=True, report=out) | refs_from_any(
        headers, full=True, report=out,
    )
    if strict and out:
        # I18nValueError：中文原文给知识库与中文界面，i18n_key 给英文界面
        raise I18nValueError(
            "errors.template.scanTruncatedRefs",
            "模板包含过多未闭合的 ${ 占位符，无法完整计算上游引用；"
            "请检查并修复模板后重试",
        )
    return refs


def refs_for_save_sql(sql: Any) -> set[tuple[str, int]]:
    """保存时扫描步骤 SQL（full）。SQL 走词法、不截断，不存在“扫描不全”
    的截断态，因此没有 strict 开关；引用要么完整算出，要么为空。"""
    return refs_from_sql(sql, full=True)


def refs_from_column(value: Any) -> set[tuple[str, int]]:
    """JSON 列值 → {(kind,id)}（模型层实现，服务层转发避免循环导入）。"""
    from app.models.upstream_snapshot import refs_from_column as _impl

    return _impl(value)


def refs_to_column(refs: Any) -> list[dict]:
    """{(kind,id)} → JSON 列值。"""
    from app.models.upstream_snapshot import refs_to_column as _impl

    return _impl(refs)


async def collect_step_refs(
    session: AsyncSession, project_id: int, cfgs: Iterable[Any],
) -> set[tuple[str, int]]:
    """返回前置/后置步骤引用到的上游快照（读 0054 保存时算好的列）。

    运行时**不再扫描 SQL**：扫描在保存时由 ORM 事件完成（每请求扫描是免认证
    热路径上最大的 CPU 放大源）。0054 之前的存量行 `upstream_refs` 为 NULL，
    此时才回退扫描一次（best-effort 回写列）。
    """
    op_ids: list[int] = []
    for cfg in cfgs:
        for step in cfg or []:
            if isinstance(step, dict):
                op_id = step.get("op_id")
                if isinstance(op_id, int) and op_id not in op_ids:
                    op_ids.append(op_id)
    if not op_ids:
        return set()
    rows = (
        await session.execute(
            select(BankOperation.id, BankOperation.upstream_refs).where(
                BankOperation.id.in_(op_ids),
                BankOperation.project_id == project_id,
            )
        )
    ).all()
    refs: set[tuple[str, int]] = set()
    legacy_ids: list[int] = []
    for op_id, stored in rows:
        if stored is None:
            legacy_ids.append(op_id)
        else:
            refs |= refs_from_column(stored)
    if legacy_ids:
        legacy = (
            await session.execute(
                select(BankOperation.id, BankOperation.sql_text).where(
                    BankOperation.id.in_(legacy_ids)
                )
            )
        ).all()
        for op_id, sql_text in legacy:
            # legacy 行必须全量扫描（截断结果回写会让运行时永久漏引用）；
            # 放线程避免大 SQL 阻塞事件循环。
            found = await asyncio.to_thread(refs_for_save_sql, sql_text)
            refs |= found
            try:
                await session.execute(
                    BankOperation.__table__.update()
                    .where(
                        BankOperation.id == op_id,
                        # 并发保存可能已算好列，不能覆盖；JSON null 也要匹配
                        or_(
                            BankOperation.upstream_refs.is_(None),
                            func.json_type(BankOperation.upstream_refs) == "NULL",
                        ),
                    )
                    .values(upstream_refs=refs_to_column(found))
                )
            except Exception:  # noqa: BLE001
                pass
    return refs


# ---------------------------------------------------------------------------
# 3. 加载
# ---------------------------------------------------------------------------
def _parse_body(text: str | None) -> Any:
    """快照 body 文本 → 模板可见的值：JSON 可解析给对象，否则给原文。

    NULL（A 返回空 body / 204）**归一成空串**而不是 None：Jinja 文本模式会把
    None 渲染成字面量 `"None"` 进响应体（测试工程师实测），空串才是"没有 body"
    的正确形态；JSON 模式下 `""` 也不会是误导性的 null。
    """
    if text is None:
        return ""
    try:
        parsed = json.loads(text)
    except Exception:  # noqa: BLE001 —— 非 JSON 响应体是合法形态，原文返回
        return text
    # JSON 字面量 `null`（A 的 body 就是 null）同样归一成空串：否则模板里
    # `${upstream.api[12].body}` 会渲染出字面量 "None"（与 NULL 列同一个坑）。
    return "" if parsed is None else parsed


def _snapshot_dict(row: UpstreamSnapshot) -> dict[str, Any]:
    updated = row.updated_at
    if updated is not None and updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return {
        "status": row.status_code,
        "body": _parse_body(row.body),
        "api_id": row.api_id,
        "example_id": row.example_id,
        "snapshot_id": row.id,
        "at": updated.isoformat() if updated is not None else None,
    }


async def load_snapshots(
    session: AsyncSession,
    project_id: int,
    session_key: str,
    refs: Iterable[tuple[str, int]],
) -> dict[str, dict[int, dict[str, Any]]]:
    """按引用加载 TTL 内的快照。

    返回 `{"api": {12: {...}}, "example": {9: {...}}}`（id 为 int key）。
    - 带 session：只读该 session 的行（严格隔离，不回落）；
    - 不带 session：读项目内**最近一次**（可跨会话），用于"先估计最近一次 A"。
    - 同一 id 多行时取 `updated_at` 最新的一行。
    """
    refs = set(refs)
    if len(refs) > MAX_REFS_PER_REQUEST:
        kept = sorted(refs, key=lambda x: (x[0], x[1]))[:MAX_REFS_PER_REQUEST]
        now = time.monotonic()
        if now - _refs_warn_at[0] >= 60.0:
            _refs_warn_at[0] = now
            logger.warning(
                "单次请求上游引用 %d 个超过上限 %d，只加载前 %d 个（其余按缺失处理）",
                len(refs), MAX_REFS_PER_REQUEST, MAX_REFS_PER_REQUEST,
            )
        refs = set(kept)
    cutoff = datetime.now(timezone.utc) - SNAPSHOT_TTL
    out: dict[str, dict[int, dict[str, Any]]] = {"api": {}, "example": {}}
    for kind in ("api", "example"):
        ids = sorted({i for k, i in refs if k == kind})
        if not ids:
            continue
        column = (
            UpstreamSnapshot.api_id if kind == "api"
            else UpstreamSnapshot.example_id
        )
        for ref_id in ids:
            # ⚠️ **每个 id 单独 LIMIT 1**，不能 `IN (...) + ORDER BY` 再 Python 去重：
            # 同一个 api 可能有上千个 session 各一行（session 由调用方控制），
            # 那样一次请求会拉回全量行 —— 实测 5000 行峰值 165MB / 1s
            # 。`IN` + 窗口函数在 MySQL 5.7 不可用（schema 声明
            # 兼容 5.7.8+），所以用 N 次 LIMIT 1；N ≤ 64，每次走
            # (project_id, [session_key,] api_id, updated_at) 索引的 range+limit。
            stmt = select(UpstreamSnapshot).where(
                UpstreamSnapshot.project_id == project_id,
                column == ref_id,
                UpstreamSnapshot.updated_at >= cutoff,
            )
            if session_key:
                stmt = stmt.where(UpstreamSnapshot.session_key == session_key)
            # id DESC 只是确定性 tiebreaker；"最近一次"的真正保证来自 updated_at
            # 的 DATETIME(6) 微秒精度。
            stmt = stmt.order_by(
                UpstreamSnapshot.updated_at.desc(), UpstreamSnapshot.id.desc()
            ).limit(1)
            row = (await session.execute(stmt)).scalars().first()
            if row is not None:
                out[kind][ref_id] = _snapshot_dict(row)
    return out


# ---------------------------------------------------------------------------
# 4. 记录
# ---------------------------------------------------------------------------
def _truncate_bytes(text: str | None, limit: int = MAX_BODY_BYTES) -> str | None:
    if text is None:
        return None
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return text
    return encoded[:limit].decode("utf-8", errors="ignore")


def snapshot_recording_enabled() -> bool:
    """是否允许写入上游响应快照（默认开启，可按部署关闭以降低 DB 写入）。"""
    return os.environ.get("SIMMOCK_UPSTREAM_SNAPSHOT_RECORD", "1").strip().lower() not in {
        "0", "false", "no", "off",
    }


async def _maybe_cleanup(session: AsyncSession, project_id: int) -> bool:
    """按项目节流清理（过期行 + 行数上限），失败只 warning。返回是否实际执行了清理。

    节流字典是**每进程**独立的；多 worker 部署下每进程每分钟各清理一次，
    但 DELETE 走 `(project_id, updated_at)` 索引，成本可控。
    """
    now = time.monotonic()
    if now - _last_cleanup.get(project_id, 0.0) < _CLEANUP_INTERVAL_S:
        return False
    # 字典上限：项目数有限，但防长期运行后无界增长
    if len(_last_cleanup) > 4096:
        _last_cleanup.clear()
    _last_cleanup[project_id] = now
    # 清理的 DELETE 可能等 InnoDB 行锁（默认 50s），而它发生在响应 return 之前。
    # 临时把本连接的锁等待压到 1s，finally 恢复；非 MySQL 跳过（应用存储只支持
    # MySQL，这里防御替身/测试）。
    is_mysql = getattr(getattr(session.bind, "dialect", None), "name", "") == "mysql"
    orig_lock_wait: int | None = None
    if is_mysql:
        try:
            orig_lock_wait = int((await session.execute(
                text("SELECT @@SESSION.innodb_lock_wait_timeout")
            )).scalar_one())
            await session.execute(text("SET SESSION innodb_lock_wait_timeout=1"))
        except Exception:  # noqa: BLE001
            is_mysql = False
    try:
        await cleanup_expired(session, project_id)
    except Exception as e:  # noqa: BLE001 —— 清理失败不能影响快照写入/响应
        # 失败后 5s 再重试（不是每请求重试——持久失败时会在免认证路径刷日志，
        # 也不是再等 60s——死锁/锁超时后 cap 被推迟一分钟）。
        _last_cleanup[project_id] = (
            now - _CLEANUP_INTERVAL_S + CLEANUP_RETRY_AFTER_S
        )
        logger.warning(
            "上游快照清理失败（忽略）：project=%s %s: %.200s",
            project_id, type(e).__name__, e,
        )
    finally:
        if is_mysql:
            timeout_val = str(orig_lock_wait if orig_lock_wait is not None else 50)

            async def _restore_timeout() -> None:
                try:
                    await session.execute(text(
                        "SET SESSION innodb_lock_wait_timeout=" + timeout_val
                    ))
                except Exception:  # noqa: BLE001
                    pass

            restore_task = asyncio.ensure_future(_restore_timeout())
            try:
                await asyncio.shield(restore_task)
            except asyncio.CancelledError:
                try:
                    await restore_task
                except Exception:  # noqa: BLE001
                    pass
                raise
    return True


async def cleanup_expired(session: AsyncSession, project_id: int) -> int:
    """删除过期快照 + 把项目行数压到 `MAX_ROWS_PER_PROJECT` 以内。

        在 `CLEANUP_TIME_BUDGET_S` 预算内**循环批删**（每批 `CLEANUP_BATCH`）：
        只做一批会让"持续流入 > 2000 行/分钟"时 cap 永不收敛；循环直到 ≤cap 或预算用尽，2 万行一次 ~108ms。
        预算用尽时剩余留到下一分钟（单请求延迟有界）。
        返回删除行数。行数上限是**免认证端点**的兜底：session_key 由调用方控制。
    """
    deadline = time.monotonic() + CLEANUP_TIME_BUDGET_S
    cutoff = datetime.now(timezone.utc) - SNAPSHOT_TTL
    deleted = 0

    # 1) 过期行：分批删，直到删完或预算用尽
    while time.monotonic() < deadline:
        expired_ids = (
            await session.execute(
                select(UpstreamSnapshot.id)
                .where(
                    UpstreamSnapshot.project_id == project_id,
                    UpstreamSnapshot.updated_at < cutoff,
                )
                .order_by(
                    UpstreamSnapshot.updated_at.asc(),
                    UpstreamSnapshot.id.asc(),
                )
                .limit(CLEANUP_BATCH)
            )
        ).scalars().all()
        if not expired_ids:
            break
        result = await session.execute(
            delete(UpstreamSnapshot)
            .where(
                UpstreamSnapshot.id.in_(expired_ids),
                # 竞态防护：SELECT 与 DELETE 之间被 upsert 刷新的
                # 行 updated_at 会 >= cutoff，不能被当过期删掉。
                UpstreamSnapshot.updated_at < cutoff,
            )
            .execution_options(synchronize_session=False)
        )
        affected = int(result.rowcount or 0)
        deleted += affected
        if affected == 0 or len(expired_ids) < CLEANUP_BATCH:
            break  # 行被并发刷新/删除 → 本轮无进展，别自旋烧预算

    # 2) 行数上限：循环淘汰最旧，直到 ≤cap 或预算用尽
    while time.monotonic() < deadline:
        total = (
            await session.execute(
                select(func.count()).select_from(UpstreamSnapshot).where(
                    UpstreamSnapshot.project_id == project_id
                )
            )
        ).scalar_one()
        overflow = int(total) - MAX_ROWS_PER_PROJECT
        if overflow <= 0:
            break
        take = min(overflow, CLEANUP_BATCH)
        oldest_rows = (
            await session.execute(
                select(UpstreamSnapshot.id, UpstreamSnapshot.updated_at)
                .where(UpstreamSnapshot.project_id == project_id)
                .order_by(
                    UpstreamSnapshot.updated_at.asc(),
                    UpstreamSnapshot.id.asc(),
                )
                .limit(take)
            )
        ).all()
        if not oldest_rows:
            break
        oldest_ids = [row[0] for row in oldest_rows]
        max_ts = max(row[1] for row in oldest_rows)
        result = await session.execute(
            delete(UpstreamSnapshot)
            .where(
                UpstreamSnapshot.id.in_(oldest_ids),
                # 竞态防护：被 upsert 刷新的行 updated_at 更大，
                # 不能被这轮淘汰误删。
                UpstreamSnapshot.updated_at <= max_ts,
            )
            .execution_options(synchronize_session=False)
        )
        affected = int(result.rowcount or 0)  # 并发清理时可能已被删，别虚报
        deleted += affected
        if affected == 0 or len(oldest_rows) < take:
            break  # 选中行被刷新（updated_at 变大）→ 本轮无进展，退出防自旋
    return deleted


#: MySQL 可重试错误码：1213 死锁 / 1205 锁等待超时。并发 upsert 与清理 DELETE
#: 争锁时可能出现；重试 2 次带退避，失败仍由调用方 best-effort 吞掉。
_RETRYABLE_MYSQL_CODES = (1213, 1205)


def _is_retryable_db_error(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", None)
    args = getattr(orig, "args", ())
    if args and isinstance(args[0], int) and args[0] in _RETRYABLE_MYSQL_CODES:
        return True
    text = str(orig or exc)
    return "Deadlock found" in text or "Lock wait timeout" in text


async def record_snapshot(
    session: AsyncSession,
    *,
    project_id: int,
    session_key: str,
    api_id: int,
    example_id: int,
    status_code: int,
    body_text: str | None,
    return_snapshot: bool = True,
) -> dict[str, Any] | None:
    """upsert 一条快照并返回模板可见形态（与 `load_snapshots` 同构）。

        ## 并发语义

        首版是「select → insert/update，撞唯一键再 rollback 重试」。并发首写时，
        后到的请求会走 IntegrityError 分支 `session.rollback()` —— 而 rollback 会
        **expire 调用方 session 里已加载的全部 ORM 对象**（expire_on_commit=False
        救不了 rollback）。mock 链路随后访问 `example.status_code` 等属性就在
        greenlet 外触发懒加载 → `MissingGreenlet` → 200 变 500。

        现在改成 MySQL 原生 `INSERT ... ON DUPLICATE KEY UPDATE`：一条语句原子
        完成 upsert，**正常路径不产生 IntegrityError、不 rollback**。调用方因此
        不需要为并发做任何补偿。

        ⚠️ 仍然自己 `commit()`：快照必须对**其它请求**可见（B 读 A），不能等
        调用方事务结束。调用方必须保证此时没有别的未提交写入（mock 链路满足：
        前置/后置的变量写回各自 commit 过）。失败仍由调用方 best-effort 包裹。
    """
    body = _truncate_bytes(body_text)
    now = datetime.now(timezone.utc)
    where = (
        UpstreamSnapshot.project_id == project_id,
        UpstreamSnapshot.session_key == session_key,
        UpstreamSnapshot.api_id == api_id,
        UpstreamSnapshot.example_id == example_id,
    )
    dialect = session.bind.dialect.name if session.bind is not None else "mysql"
    if dialect == "mysql":
        stmt = mysql_insert(UpstreamSnapshot).values(
            project_id=project_id,
            session_key=session_key,
            api_id=api_id,
            example_id=example_id,
            status_code=status_code,
            body=body,
            updated_at=now,
        )
        stmt = stmt.on_duplicate_key_update(
            status_code=status_code,
            body=body,
            updated_at=now,
        )
    else:  # pragma: no cover —— 应用自身存储只支持 MySQL（config 层拒绝其它方言）
        stmt = None
    for attempt in range(3):
        try:
            if stmt is not None:
                await session.execute(stmt)
            else:
                row = (
                    await session.execute(select(UpstreamSnapshot).where(*where))
                ).scalar_one_or_none()
                if row is None:
                    session.add(UpstreamSnapshot(
                        project_id=project_id, session_key=session_key,
                        api_id=api_id, example_id=example_id,
                        status_code=status_code, body=body, updated_at=now,
                    ))
                else:
                    row.status_code = status_code
                    row.body = body
                    row.updated_at = now
            await session.commit()
            break
        except Exception as e:  # noqa: BLE001
            if attempt < 2 and _is_retryable_db_error(e):
                try:
                    await session.rollback()
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(0.02 * (attempt + 1))
                continue
            raise
    snapshot: dict[str, Any] | None = None
    if return_snapshot:
        # 读回快照 id（upsert 更新分支拿不到 lastrowid，按需 select 一次）
        row = (
            await session.execute(select(UpstreamSnapshot).where(*where))
        ).scalar_one_or_none()
        snapshot = (
            _snapshot_dict(row) if row is not None
            else {
                "status": status_code, "body": _parse_body(body),
                "api_id": api_id, "example_id": example_id,
                "snapshot_id": None, "at": now.isoformat(),
            }
        )
    # 清理放最后且**独立事务**：后台调度器运行中由定时任务统一清理，不再拖累 mock 热路径；
    # 调度器未启（如单测直接调用）保留内联节流清理兜底。
    from app.services import scheduler as _scheduler

    if not _scheduler.is_upstream_cleanup_running():
        did_cleanup = await _maybe_cleanup(session, project_id)
        if did_cleanup:
            try:
                await session.commit()
            except Exception as e:  # noqa: BLE001 —— 清理提交失败不影响已写入的快照
                logger.warning(
                    "上游快照清理提交失败（忽略）：project=%s %s: %.200s",
                    project_id, type(e).__name__, e,
                )
                try:
                    await session.rollback()
                except Exception:  # noqa: BLE001
                    pass
    return snapshot


UPSTREAM_CLEANUP_LOCK_NAME = "upstream_snapshot_cleanup"


async def cleanup_all_projects(
    *, lock_name: str | None = None
) -> dict[str, Any]:
    """后台跨项目清理过期/超限上游快照（MySQL GET_LOCK 互斥，逐项目提交）。"""
    from app.db import SessionLocal
    from app.services.db_lock_name import derive_lock_name, mysql_named_lock

    resolved_lock = lock_name or derive_lock_name(UPSTREAM_CLEANUP_LOCK_NAME)
    result: dict[str, Any] = {
        "locked": False,
        "projects": 0,
        "deleted": 0,
        "errors": 0,
    }
    async with mysql_named_lock(resolved_lock) as got:
        if not got:
            result["locked"] = True
            return result
        async with SessionLocal() as session:
            pids = list(
                (
                    await session.execute(
                        select(UpstreamSnapshot.project_id)
                        .distinct()
                        .order_by(UpstreamSnapshot.project_id.asc())
                    )
                )
                .scalars()
                .all()
            )
            for pid in pids:
                result["projects"] += 1
                try:
                    deleted = await cleanup_expired(session, int(pid))
                    await session.commit()
                    result["deleted"] += deleted
                except Exception as e:  # noqa: BLE001 —— 单项目清理失败不阻塞其他项目
                    result["errors"] += 1
                    logger.warning(
                        "后台清理上游快照失败（忽略）：project=%s %s: %.200s",
                        pid, type(e).__name__, e,
                    )
                    try:
                        await session.rollback()
                    except Exception:  # noqa: BLE001
                        pass
                await asyncio.sleep(0)
    return result


# ---------------------------------------------------------------------------
# 5. 可观测性
# ---------------------------------------------------------------------------
def format_refs_header(loaded: dict[str, dict[int, dict[str, Any]]] | None) -> str | None:
    """`X-Mock-Upstream` 头值：`api:12#5,example:9#5`；无引用返回 None。

    ⚠️ 刻意**不含 session_key**：B 没带 session 时会读到别人会话里的 A，
    把那个 key 回显给 B 的调用方就是跨会话信息泄露。
    """
    if not loaded:
        return None
    parts: list[str] = []
    for kind in ("api", "example"):
        for ref_id in sorted(loaded.get(kind, {})):
            snap = loaded[kind][ref_id]
            snap_id = snap.get("snapshot_id")
            if snap_id is None:
                continue  # 防御：绝不发 `api:12#None`
            parts.append(f"{kind}:{ref_id}#{snap_id}")
    return ",".join(parts) or None


def refs_meta(
    loaded: dict[str, dict[int, dict[str, Any]]] | None,
) -> list[dict[str, Any]] | None:
    """调用日志 `upstream_refs` 列的值：只记引用关系（不含 session_key/body）。"""
    if not loaded:
        return None
    out: list[dict[str, Any]] = []
    for kind in ("api", "example"):
        for ref_id in sorted(loaded.get(kind, {})):
            snap = loaded[kind][ref_id]
            out.append({
                "kind": kind,
                "id": ref_id,
                "snapshot_id": snap.get("snapshot_id"),
                "at": snap.get("at"),
            })
    return out or None
