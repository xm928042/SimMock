"""上游响应快照服务（2026-10-21）。

职责只有五件事，全部围绕「A 的响应怎么留给 B 用」：

1. **会话归一**：请求头 `X-Mock-Session` → `session_key`（空串 = 未带会话）。
2. **引用扫描**：从模板文本（`${upstream.api[12].body.x}`）与步骤 SQL
   （`:upstream.api.12.body.x`）里抠出 (kind, id)，只加载被引用到的快照。
3. **加载**：按 (project, session, id) 取 TTL 内**最近一次**成功响应。
4. **记录**：把本次成功响应 upsert 进 `mockplat_upstream_snapshots`（截断 32KB），
   并按项目节流清理过期行。
5. **可观测性**：响应头 `X-Mock-Upstream` 与调用日志 `upstream_refs` 的格式化。

设计真源：docs/superpowers/specs/2026-10-21-upstream-response-reference-design.md

⚠️ 安全边界（改这里前先读）：
- 这是**免认证 mock 端点**的热路径。所有 DB 操作都必须由调用方包 best-effort
  （记录失败只 warning，绝不影响响应）；body 必须截断；清理必须节流。
- `session_key` **不是鉴权**，只是关联键。跨项目隔离靠 `project_id` 谓词；
  响应头与日志里**不回显** session_key（日志是项目成员可见的，别外泄别人的会话）。
- 扫描只认**字面量数字 id**（上限 10 位，防超长 int 解析）：动态 id 不加载，
  模板侧会得到 Undefined（可 `default()` 兜底），SQL 侧会 400 点名。
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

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
_last_cleanup: dict[int, float] = {}
#: 非法 session 头的 warning 节流（防止匿名调用方刷日志）
_bad_session_warn_at = [0.0]

# 模板引用：upstream.api[12] / upstream.api.12 / upstream.example[9] / upstream.example.9
# 只认字面量 id（最多 10 位数字）：动态 id 无法在渲染前加载，文档已写明不支持。
_TEMPLATE_REF_RE = re.compile(
    # 末尾的 (?![0-9]) 是**承重**的：没有它，`upstream.api.12345678901`（11 位）
    # 会被截成前 10 位 `1234567890` —— 于是"引用一个不存在的 id"变成"借用另一个
    # id 的快照"，静默错值（测试工程师实测抓到的缺陷）。方括号形态虽然自带 `]`
    # 边界，也一并加上，保持两种写法口径一致。
    #
    # 第三种形态 `upstream['api'][12]`（Python 下标直觉，审计 A-2）：运行期
    # `_UpstreamMap` 是 dict，本来就取得到；但**扫描**不认它 → 不加载 → 静默
    # 退化成兜底值。所以这里一并认，三种写法加载口径一致。
    r"upstream\s*(?:\.\s*(api|example)\s*"
    r"(?:\[\s*(\d{1,10})\s*\]|\.\s*(\d{1,10})(?![0-9]))"
    r"|\[\s*['\"](api|example)['\"]\s*\]\s*\[\s*(\d{1,10})\s*\])"
)
# SQL 绑定引用：:upstream.api.12... / :upstream.example.9...
# 同 `_TEMPLATE_REF_RE`：`(?![0-9])` 防止 11 位 id 被截成前 10 位（否则
# collect_step_refs 会去加载一个错误 id 的快照，绑定阶段再因"id 对不上"400，
# 归因指向错误的方向）。
_SQL_REF_RE = re.compile(r":upstream\.(api|example)\.(\d{1,10})(?![0-9])")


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
    value = str(raw).strip()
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
def refs_from_text(text: Any) -> set[tuple[str, int]]:
    """从模板文本里抠出 `upstream.(api|example).<id>` 引用（去重）。"""
    if not isinstance(text, str) or not text:
        return set()
    # 早退：绝大多数模板没有 upstream 引用。MEDIUMTEXT 上限 16MB，直接跑
    # 正则实测 6ms/请求（审计 A-7）；子串判断是 O(n) 但常数极小，先把常态成本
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


def refs_from_sql(sql: Any) -> set[tuple[str, int]]:
    """从步骤 SQL 里抠出 `:upstream.(api|example).<id>` 引用。"""
    if not isinstance(sql, str) or not sql:
        return set()
    return {(m.group(1), int(m.group(2))) for m in _SQL_REF_RE.finditer(sql)}


def refs_from_any(value: Any, *, _depth: int = 0) -> set[tuple[str, int]]:
    """递归扫描 dict/list 里的字符串（响应头模板等），返回 upstream 引用。"""
    if _depth > 8:  # 防御脏结构；正常模板/头表深度远小于此
        return set()
    if isinstance(value, str):
        return refs_from_text(value)
    if isinstance(value, dict):
        out: set[tuple[str, int]] = set()
        for k, v in value.items():
            out |= refs_from_text(k) | refs_from_any(v, _depth=_depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        out = set()
        for item in value:
            out |= refs_from_any(item, _depth=_depth + 1)
        return out
    return set()


async def collect_step_refs(
    session: AsyncSession, project_id: int, cfgs: Iterable[Any],
) -> set[tuple[str, int]]:
    """扫描前置/后置步骤引用的操作 SQL，返回其中的 upstream 引用。

    单独查一次 BankOperation：mock.py 的执行器内部会再查一遍，但这里只取
    `id + sql_text` 两列、且只在配了步骤时才发生，代价可控；换来的是
    「加载快照必须早于步骤执行」这条时序不需要改执行器结构。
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
            select(BankOperation.id, BankOperation.sql_text).where(
                BankOperation.id.in_(op_ids),
                BankOperation.project_id == project_id,
            )
        )
    ).all()
    refs: set[tuple[str, int]] = set()
    for _op_id, sql_text in rows:
        refs |= refs_from_sql(sql_text)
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
        return json.loads(text)
    except Exception:  # noqa: BLE001 —— 非 JSON 响应体是合法形态，原文返回
        return text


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
        stmt = select(UpstreamSnapshot).where(
            UpstreamSnapshot.project_id == project_id,
            column.in_(ids),
            UpstreamSnapshot.updated_at >= cutoff,
        )
        if session_key:
            stmt = stmt.where(UpstreamSnapshot.session_key == session_key)
        # id DESC 只是确定性 tiebreaker；"最近一次"的真正保证来自 updated_at
        # 的 DATETIME(6) 微秒精度（审计 S-3：秒精度下同秒多行会取到最旧一条）。
        stmt = stmt.order_by(
            UpstreamSnapshot.updated_at.desc(), UpstreamSnapshot.id.desc()
        )
        rows = (await session.execute(stmt)).scalars().all()
        for row in rows:
            key = int(getattr(row, column.key))
            if key in out[kind]:
                continue  # 已取到最新的一条
            out[kind][key] = _snapshot_dict(row)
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


async def _maybe_cleanup(session: AsyncSession, project_id: int) -> None:
    """按项目节流清理（过期行 + 行数上限），失败只 warning。

    节流字典是**每进程**独立的；多 worker 部署下每进程每分钟各清理一次，
    但 DELETE 走 `(project_id, updated_at)` 索引，成本可控。
    """
    now = time.monotonic()
    if now - _last_cleanup.get(project_id, 0.0) < _CLEANUP_INTERVAL_S:
        return
    # 字典上限：项目数有限，但防长期运行后无界增长（审计 A-4）
    if len(_last_cleanup) > 4096:
        _last_cleanup.clear()
    _last_cleanup[project_id] = now
    try:
        await cleanup_expired(session, project_id)
    except Exception as e:  # noqa: BLE001 —— 清理失败不能影响快照写入/响应
        logger.warning(
            "上游快照清理失败（忽略）：project=%s %s: %.200s",
            project_id, type(e).__name__, e,
        )


async def cleanup_expired(session: AsyncSession, project_id: int) -> int:
    """删除过期快照 + 把项目行数压到 `MAX_ROWS_PER_PROJECT` 以内。

    返回删除行数。行数上限是**免认证端点**的兜底：session_key 由调用方控制，
    不设上限时 30 分钟窗口内的行数可以无限增长（审计 S-2）。
    """
    cutoff = datetime.now(timezone.utc) - SNAPSHOT_TTL
    result = await session.execute(
        delete(UpstreamSnapshot).where(
            UpstreamSnapshot.project_id == project_id,
            UpstreamSnapshot.updated_at < cutoff,
        )
    )
    deleted = int(result.rowcount or 0)
    total = (
        await session.execute(
            select(func.count()).select_from(UpstreamSnapshot).where(
                UpstreamSnapshot.project_id == project_id
            )
        )
    ).scalar_one()
    overflow = int(total) - MAX_ROWS_PER_PROJECT
    if overflow > 0:
        # 淘汰最旧的行；MySQL 支持 DELETE ... ORDER BY ... LIMIT
        await session.execute(
            delete(UpstreamSnapshot)
            .where(UpstreamSnapshot.project_id == project_id)
            .order_by(UpstreamSnapshot.updated_at.asc(), UpstreamSnapshot.id.asc())
            .limit(overflow)
        )
        deleted += overflow
    return deleted


async def record_snapshot(
    session: AsyncSession,
    *,
    project_id: int,
    session_key: str,
    api_id: int,
    example_id: int,
    status_code: int,
    body_text: str | None,
) -> dict[str, Any]:
    """upsert 一条快照并返回模板可见形态（与 `load_snapshots` 同构）。

    ## 并发语义（2026-10-21 测试工程师实测的 500 根因）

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
        await session.execute(stmt)
    else:  # pragma: no cover —— 应用自身存储只支持 MySQL（config 层拒绝其它方言）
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
    # 读回快照 id（upsert 更新分支拿不到 lastrowid，统一 select 一次）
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
    # 清理放最后且**独立事务**：清理失败（锁争用/死锁）绝不能回滚已提交的快照，
    # 也不能把调用方 session 弄脏。_maybe_cleanup 内部已吞异常。
    await _maybe_cleanup(session, project_id)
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
            parts.append(f"{kind}:{ref_id}#{snap.get('snapshot_id')}")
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
