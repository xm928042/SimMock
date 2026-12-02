"""Mock 热路径的进程内配置缓存。

设计约束：
**不缓存 MatchResult**：example 由 header/query/body 动态选出，缓存整条结果会把
  A 模板返回给 B 请求。这里只缓存「项目行 / 候选 API / 某 API 的 examples」三类
  只读快照，选择逻辑每次重跑。
**写操作立即失效**：ORM 的 after_flush 监听 Project/Api/ApiExample，任何写事务
  提交前清空缓存；多 worker 场景靠 1s 短 TTL 兜底（保存后立刻调最多旧 1s）。
**不缓存大字段副本**：直接持有 ORM 行对象（列已加载），不复制 response_body，
  避免 MEDIUMTEXT 双份内存；条目数有上限，超出按最旧淘汰。
"""

from __future__ import annotations

import copy
import os
import threading
import time
from collections import OrderedDict
from typing import Any

from sqlalchemy import event, inspect as sa_inspect
from sqlalchemy.orm import Session

from app.models.api import Api
from app.models.bank_variable import BankVariable
from app.models.example import ApiExample
from app.models.project import Project

_TTL_S = max(0.0, int(os.getenv("SIMMOCK_MOCK_CACHE_TTL_MS", "5000")) / 1000.0)
_MAX_ENTRIES = max(0, int(os.getenv("SIMMOCK_MOCK_CACHE_ENTRIES", "256")))
_MAX_BYTES = max(0, int(os.getenv("SIMMOCK_MOCK_CACHE_BYTES", str(32 * 1024 * 1024))))
_ENABLED = _MAX_ENTRIES > 0 and _TTL_S > 0 and _MAX_BYTES > 0

_WATCHED_TABLES = frozenset({
    Project.__tablename__,
    Api.__tablename__,
    ApiExample.__tablename__,
    BankVariable.__tablename__,
})

_lock = threading.Lock()
_data: "OrderedDict[tuple[str, Any], tuple[float, Any, int]]" = OrderedDict()
_exact_indexes: "OrderedDict[tuple[int, str, int], tuple[float, int, list[Api], dict[str, list[Api]]]]" = OrderedDict()
_total_bytes = 0
_epoch = 0
_bank_vars_epoch = 0
_hits = 0
_misses = 0


_MISS = object()


def _is_expired_orm(obj: Any) -> bool:
    if obj is None:
        return False
    try:
        return bool(sa_inspect(obj).expired)
    except Exception:  # noqa: BLE001 —— 兼容测试轻量替身对象
        return False


def _detach_snapshot(obj: Any) -> Any:
    """将 ORM 行拷贝为脱离 Session 的只读快照，防跨请求 rollback() 触发 DetachedInstanceError。

    不可变标量（含大字符串 response_body）按引用共享，仅对可变 dict/list 深拷贝。
    注意：严禁对原实例调用 session.expunge()，以免调用方当前事务后续修改/提交失效。
    """
    if obj is None:
        return None
    try:
        insp = sa_inspect(obj)
        mapper = insp.mapper
    except Exception:  # noqa: BLE001 —— 兼容轻量测试替身
        return obj
    if insp.session is None and not insp.expired:
        return obj
    clone = type(obj)()
    obj_dict = getattr(obj, "__dict__", {})
    for attr in mapper.column_attrs:
        key = attr.key
        val = obj_dict[key] if key in obj_dict else getattr(obj, key)
        if isinstance(val, (dict, list)):
            val = copy.deepcopy(val)
        setattr(clone, key, val)
    return clone


def _session_read_epochs(session: Any) -> tuple[int, int]:
    """返回本事务首次读取快照时锁定的失效代际（防 REPEATABLE READ 事务期间写入陈旧缓存）。"""
    sync_sess = getattr(session, "sync_session", session)
    info = getattr(sync_sess, "info", None)
    if isinstance(info, dict):
        ep = info.get("_mock_cache_read_epoch")
        b_ep = info.get("_mock_cache_read_bank_epoch")
        if ep is not None and b_ep is not None:
            return int(ep), int(b_ep)
    ep = current_epoch()
    b_ep = current_bank_vars_epoch()
    if isinstance(info, dict):
        info["_mock_cache_read_epoch"] = ep
        info["_mock_cache_read_bank_epoch"] = b_ep
    return ep, b_ep


def _mark_session_loaded(session: Any) -> None:
    """标记当前事务从库里加载并写过缓存（仅这些会话回滚时才需清缓存）。"""
    sync_sess = getattr(session, "sync_session", session)
    info = getattr(sync_sess, "info", None)
    if isinstance(info, dict):
        info["_mock_cache_loaded"] = True


def _is_dirty_session(session: Any) -> bool:
    """本事务内已有监控表写入（含未 flush 的 ORM 改动）时跳过全局缓存，防脏写污染。"""
    sync_sess = getattr(session, "sync_session", session)
    info = getattr(sync_sess, "info", None)
    if isinstance(info, dict) and info.get("_mock_cache_dirty"):
        return True
    for attr in ("new", "dirty", "deleted"):
        for obj in getattr(sync_sess, attr, ()) or ():
            if isinstance(obj, (Project, Api, ApiExample, BankVariable)):
                return True
    return False


def _is_dirty_bank_session(session: Any) -> bool:
    """本事务内已有银行变量或项目/接口写操作时跳过 bank_vars 全局缓存。"""
    if _is_dirty_session(session):
        return True
    sync_sess = getattr(session, "sync_session", session)
    info = getattr(sync_sess, "info", None)
    return bool(isinstance(info, dict) and info.get("_mock_cache_bank_dirty"))


def current_epoch() -> int:
    """返回当前写失效代际；用于防止 flush~commit 窗口并发读回填旧快照。"""
    with _lock:
        return _epoch


def current_bank_vars_epoch() -> int:
    """返回银行变量独立失效代际。"""
    with _lock:
        return _bank_vars_epoch


def _evict_key(key: tuple[str, Any]) -> None:
    global _total_bytes
    with _lock:
        old = _data.pop(key, None)
        if old is not None:
            _total_bytes = max(0, _total_bytes - old[2])
        if key[0] == "candidates" and isinstance(key[1], tuple) and len(key[1]) == 2:
            pid, method = key[1]
            for ek in [k for k in _exact_indexes if k[0] == pid and k[1] == method]:
                _exact_indexes.pop(ek, None)


def _get_entry(key: tuple[str, Any]) -> tuple[bool, Any]:
    global _hits, _misses, _total_bytes
    if not _ENABLED:
        return False, None
    now = time.monotonic()
    with _lock:
        item = _data.get(key)
        if item is None:
            _misses += 1
            return False, None
        expires_at, value, _size = item
        if expires_at <= now:
            _data.pop(key, None)
            _total_bytes = max(0, _total_bytes - _size)
            _misses += 1
            return False, None
        _data.move_to_end(key)
        _hits += 1
        return True, value


def _get(key: tuple[str, Any]) -> Any | None:
    hit, value = _get_entry(key)
    return value if hit else None


def _put(
    key: tuple[str, Any],
    value: Any,
    *,
    size: int = 0,
    expected_epoch: int | None = None,
    expected_bank_epoch: int | None = None,
) -> None:
    if not _ENABLED or size > _MAX_BYTES:
        return
    global _total_bytes
    with _lock:
        if expected_epoch is not None and _epoch != expected_epoch:
            return
        if expected_bank_epoch is not None and _bank_vars_epoch != expected_bank_epoch:
            return
        old = _data.pop(key, None)
        if old is not None:
            _total_bytes -= old[2]
        _data[key] = (time.monotonic() + _TTL_S, value, size)
        _total_bytes += size
        _data.move_to_end(key)
        while _data and (len(_data) > _MAX_ENTRIES or _total_bytes > _MAX_BYTES):
            _, evicted = _data.popitem(last=False)
            _total_bytes -= evicted[2]


def clear() -> None:
    """测试/写路径用：清空全部缓存并递增写失效代际。"""
    global _total_bytes, _epoch, _bank_vars_epoch
    with _lock:
        _data.clear()
        _exact_indexes.clear()
        _total_bytes = 0
        _epoch += 1
        _bank_vars_epoch += 1


def invalidate_bank_vars(project_id: int | None = None) -> None:
    """仅使银行变量缓存失效，不误伤 project/candidates/examples 缓存。"""
    global _total_bytes, _bank_vars_epoch
    with _lock:
        _bank_vars_epoch += 1
        for key in list(_data.keys()):
            if key[0] != "bank_vars":
                continue
            if project_id is None or (isinstance(key[1], tuple) and key[1][0] == project_id):
                old = _data.pop(key, None)
                if old is not None:
                    _total_bytes = max(0, _total_bytes - old[2])


def stats() -> dict[str, Any]:
    with _lock:
        return {
            "enabled": _ENABLED,
            "entries": len(_data),
            "max_entries": _MAX_ENTRIES,
            "max_bytes": _MAX_BYTES,
            "bytes": _total_bytes,
            "ttl_ms": int(_TTL_S * 1000),
            "hits": _hits,
            "misses": _misses,
        }


async def get_project(session: Any, code: str) -> Project | None:
    dirty = _is_dirty_session(session)
    key = ("project", code)
    if not dirty:
        hit, cached = _get_entry(key)
        if hit:
            if not _is_expired_orm(cached):
                return cached
            _evict_key(key)
    from sqlalchemy import select

    ep, _ = _session_read_epochs(session) if not dirty else (None, None)
    value = (
        await session.execute(select(Project).where(Project.code == code))
    ).scalar_one_or_none()
    if not dirty:
        snap = _detach_snapshot(value)
        _mark_session_loaded(session)
        _put(
            key,
            snap,
            size=256 if snap is not None else 8,
            expected_epoch=ep,
        )
        return snap
    return value


async def get_candidates(session: Any, project_id: int, method: str) -> list[Api]:
    dirty = _is_dirty_session(session)
    key = ("candidates", (project_id, method))
    if not dirty:
        hit, cached = _get_entry(key)
        if hit:
            if not any(_is_expired_orm(a) for a in cached):
                return cached
            _evict_key(key)
    from sqlalchemy import select

    from app.services.mock_router import _MAX_MATCH_CANDIDATES

    ep, _ = _session_read_epochs(session) if not dirty else (None, None)
    rows = list(
        (
            await session.execute(
                select(Api)
                .where(Api.project_id == project_id, Api.method == method)
                .order_by(Api.id.asc())
                .limit(_MAX_MATCH_CANDIDATES + 1)
            )
        ).scalars().all()
    )
    if not dirty:
        snaps = [_detach_snapshot(r) for r in rows]
        _mark_session_loaded(session)
        _put(
            key,
            snaps,
            size=sum(len(getattr(a, "path", "") or "") + 256 for a in snaps),
            expected_epoch=ep,
        )
        return snaps
    return rows


def get_exact_index(
    session: Any,
    project_id: int,
    method: str,
    candidates: list[Api],
    limit: int,
) -> dict[str, list[Api]]:
    """构建或复用候选列表中前 ``limit`` 条 exact 路由的 ``path -> [Api, ...]`` O(1) 映射。"""
    use_cache = _ENABLED and bool(candidates) and not _is_dirty_session(session)
    cache_key = (project_id, method, limit)
    now = time.monotonic()
    with _lock:
        cur_epoch = _epoch
        if use_cache:
            hit = _exact_indexes.get(cache_key)
            if (
                hit is not None
                and hit[1] == cur_epoch
                and hit[0] > now
                and hit[2] is candidates
            ):
                _exact_indexes.move_to_end(cache_key)
                return hit[3]
            if hit is not None:
                _exact_indexes.pop(cache_key, None)

    exact_map: dict[str, list[Api]] = {}
    for api in candidates[:limit]:
        if api.match_type == "exact":
            exact_map.setdefault(api.path, []).append(api)

    if use_cache:
        with _lock:
            if _epoch == cur_epoch:
                _exact_indexes[cache_key] = (
                    time.monotonic() + _TTL_S,
                    cur_epoch,
                    candidates,
                    exact_map,
                )
                _exact_indexes.move_to_end(cache_key)
                while len(_exact_indexes) > _MAX_ENTRIES:
                    _exact_indexes.popitem(last=False)
    return exact_map


async def get_examples(session: Any, api_id: int) -> tuple[list[ApiExample], bool]:
    dirty = _is_dirty_session(session)
    key = ("examples", api_id)
    if not dirty:
        hit, cached = _get_entry(key)
        if hit:
            if not any(_is_expired_orm(ex) for ex in cached[0]):
                return cached
            _evict_key(key)
    from app.services.mock_router import load_match_examples

    ep, _ = _session_read_epochs(session) if not dirty else (None, None)
    value = await load_match_examples(session, api_id)
    if not dirty:
        examples, truncated = value
        snap_examples = [_detach_snapshot(ex) for ex in examples]
        snap_value = (snap_examples, truncated)
        size = 0
        for ex in snap_examples:
            size += len(getattr(ex, "response_body", "") or "")
            size += len(str(getattr(ex, "response_headers", None) or ""))
            size += 512
        _mark_session_loaded(session)
        _put(key, snap_value, size=size, expected_epoch=ep)
        return snap_value
    return value


def _clone_var_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    if not bucket:
        return {}
    out: dict[str, Any] = {}
    for k, v in bucket.items():
        if type(v) in (str, int, float, bool, type(None)):
            out[k] = v
        else:
            out[k] = copy.deepcopy(v)
    return out


async def get_bank_vars(
    session: Any, project_id: int, api_id: int | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    dirty = _is_dirty_bank_session(session)
    key = ("bank_vars", (project_id, api_id))
    if not dirty:
        cached = _get(key)
        if cached is not None:
            return _clone_var_bucket(cached[0]), _clone_var_bucket(cached[1])
    from app.services.bank_vars import load_bank_vars

    ep, b_ep = _session_read_epochs(session) if not dirty else (None, None)
    g, i = await load_bank_vars(session, project_id, api_id)
    if not dirty:
        size = 64
        for bucket in (g, i):
            for k, v in bucket.items():
                size += len(str(k)) + (len(v) if isinstance(v, str) else 64)
        _put(
            key,
            (g, i),
            size=size,
            expected_epoch=ep,
            expected_bank_epoch=b_ep,
        )
    return _clone_var_bucket(g), _clone_var_bucket(i)


@event.listens_for(Session, "do_orm_execute")
def _invalidate_on_bulk(state: Any) -> None:
    """ORM 批量 update/delete 不经过 after_flush，按目标表精准失效（未知目标按全清兜底）。"""
    if getattr(state, "is_update", False) or getattr(state, "is_delete", False):
        tables: set[str] = set()
        stmt = getattr(state, "statement", None)
        stmt_table = getattr(stmt, "table", None)
        if getattr(stmt_table, "name", None):
            tables.add(stmt_table.name)
        mapper = getattr(state, "mapper", None)
        local_table = getattr(mapper, "local_table", None)
        if getattr(local_table, "name", None):
            tables.add(local_table.name)
        for m in getattr(state, "all_mappers", None) or ():
            lt = getattr(m, "local_table", None)
            if getattr(lt, "name", None):
                tables.add(lt.name)
        if tables and tables.isdisjoint(_WATCHED_TABLES):
            return
        sess = getattr(state, "session", None)
        if tables == {BankVariable.__tablename__}:
            if sess is not None:
                sess.info["_mock_cache_bank_dirty"] = True
                sess.info.setdefault("_mock_cache_bank_pids", set()).add(None)
            invalidate_bank_vars(None)
            return
        if sess is not None:
            sess.info["_mock_cache_dirty"] = True
        clear()


@event.listens_for(Session, "after_flush")
def _invalidate_on_flush(session: Session, flush_context: Any) -> None:
    """Project/Api/ApiExample 写事务清全缓存；仅写 BankVariable 时只精确失效变量域。"""
    has_struct = False
    bank_pids: set[int | None] = set()
    for obj in list(session.new) + list(session.dirty) + list(session.deleted):
        if isinstance(obj, (Project, Api, ApiExample)):
            has_struct = True
            break
        if isinstance(obj, BankVariable):
            bank_pids.add(getattr(obj, "project_id", None))
    if has_struct:
        session.info["_mock_cache_dirty"] = True
        clear()
        return
    if bank_pids:
        session.info["_mock_cache_bank_dirty"] = True
        recorded = session.info.setdefault("_mock_cache_bank_pids", set())
        recorded.update(bank_pids)
        if None in bank_pids:
            invalidate_bank_vars(None)
        else:
            for pid in bank_pids:
                invalidate_bank_vars(pid)


@event.listens_for(Session, "after_begin")
def _record_begin_epoch(session: Session, transaction: Any, connection: Any) -> None:
    """在最外层事务开启时记录初始代际（嵌套 savepoint 不覆盖）。"""
    if "_mock_cache_read_epoch" not in session.info:
        session.info["_mock_cache_read_epoch"] = current_epoch()
        session.info["_mock_cache_read_bank_epoch"] = current_bank_vars_epoch()


@event.listens_for(Session, "after_commit")
def _invalidate_on_commit(session: Session) -> None:
    """提交后再清一次，防止 flush~commit 窗口内并发读回填旧值。"""
    session.info.pop("_mock_cache_read_epoch", None)
    session.info.pop("_mock_cache_read_bank_epoch", None)
    if session.info.pop("_mock_cache_dirty", False):
        session.info.pop("_mock_cache_bank_dirty", None)
        session.info.pop("_mock_cache_bank_pids", None)
        clear()
        return
    bank_dirty = session.info.pop("_mock_cache_bank_dirty", False)
    bank_pids = session.info.pop("_mock_cache_bank_pids", None)
    if bank_dirty:
        if not bank_pids or None in bank_pids:
            invalidate_bank_vars(None)
        else:
            for pid in bank_pids:
                invalidate_bank_vars(pid)


@event.listens_for(Session, "after_soft_rollback")
def _invalidate_on_rollback(session: Session, previous_transaction: Any) -> None:
    """按本 session 写入/加载范围回滚失效缓存。"""
    # 嵌套 savepoint 回滚未结束外层 REPEATABLE READ 快照，必须保留初始读代际，
    # 否则外层后续读会重采最新 epoch 并把旧快照回填进全局缓存（A1）。
    if getattr(previous_transaction, "nested", False):
        return
    session.info.pop("_mock_cache_read_epoch", None)
    session.info.pop("_mock_cache_read_bank_epoch", None)
    dirty = session.info.pop("_mock_cache_dirty", False)
    loaded = session.info.pop("_mock_cache_loaded", False)
    bank_dirty = session.info.pop("_mock_cache_bank_dirty", False)
    bank_pids = session.info.pop("_mock_cache_bank_pids", None)
    if dirty or loaded:
        clear()
        return
    if bank_dirty:
        if not bank_pids or None in bank_pids:
            invalidate_bank_vars(None)
        else:
            for pid in bank_pids:
                invalidate_bank_vars(pid)
