"""时间口径工具（2026-10-12 时区排查后新增）。

## 全站时间口径（一次说清）

- **存储**：所有模型列 `UTCDateTime`（见 `app/models/types.py`）+
  `default=_utcnow`（`datetime.now(timezone.utc)`）。MySQL 的 `DATETIME`
  不存时区，pymysql 转义时忽略 tzinfo —— 库里存的是 **UTC wall time**。
  读回经 `UTCDateTime.process_result_value` 贴回 `tzinfo=utc`，是 **aware UTC**。
  这是全站统一且自洽的，不要动。
- **序列化出口**：aware UTC 经 pydantic 序列化成**带时区**的 ISO 串
  （`2026-10-12T05:36:09+00:00`），前端 `parseUtc` 的 hasZone 支原样解析。
  ⚠️ 历史上这里产出的是**不带时区后缀**的串（naive UTC 直接 str），前端
  `new Date()` 按 JS 规范把那种串当**本地时区**解析，UTC+8 用户看到的时间
  少 8 小时（2026-10-12 实测：下午 13:00 的操作显示 05:00）。前端的 naive
  分支（补 `Z`）至今保留，为老数据/老接口兜底 —— **两支都得在**。
- **值出口**：mock 响应体、变量值、快照、CSV/JSON 导出、模板时间函数
  一律转**本机时区**（2026-10-12 产品口径，见下面 `to_local_text`）。
- **epoch 秒**：`captured_at` / `confirm_token` / AI 任务状态用 `int(time.time())`，
  本身就是 UTC epoch，与上一条同尺。

## 为什么需要 `utc_epoch`

naive datetime 直接 `.timestamp()` 会按**本地时区**解释这个 naive 值
（Python 文档：naive datetime 被认为是系统本地时间）。库里存的是 UTC wall
time，于是 UTC+8 上凭空少 8 小时。

历史上三处排序键（`examples.py` / `mock_router.py` × 2）都这么写，**当前没炸
只因为它们都在同列内排序**——统一偏移，相对顺序不变。一旦哪天和
`time.time()`（UTC epoch）混比就是实错，所以统一收口到这里。
"""

from datetime import datetime, timezone, tzinfo
from typing import Any


def local_tz() -> tzinfo:
    """本机时区。

    产品口径（2026-10-12 用户定）：**所有对外输出的时间都用本机时区** ——
    mock 响应体、变量值、模板函数、快照，用户在本机看到什么就是什么。
    存储仍保持 UTC（无歧义、跨时区安全），转换只发生在"值出口"上。
    """
    return datetime.now().astimezone().tzinfo or timezone.utc


def to_local_text(value: Any) -> Any:
    """datetime → 本机时区的 `YYYY-MM-DD HH:MM:SS` 文本；其他值原样返回。

    为什么需要它：SQL 查出来的 `DATETIME` 列是 naive UTC（全站存储口径），
    `str()` 出来就是 UTC 字符串，原样进 mock 响应体/变量值，用户在本机
    （UTC+8）看到的时间少 8 小时。2026-10-12 实测：13:00 的操作，
    响应体里是 05:00。

    只转 datetime，不动 dict/list/标量 —— 模板里的 `${vars.global.x.y}`
    还要靠 dict 结构取值，不能在这里序列化成字符串。
    """
    if not isinstance(value, datetime):
        return value
    # naive 一律当 UTC（与存储口径一致），aware 按自身时区
    dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return str(dt.astimezone(local_tz()).replace(tzinfo=None))


def localize_datetimes(value: Any, _seen: set | None = None) -> Any:
    """递归把结构里的 datetime 换成本机时区文本（dict/list 逐层下去）。

    用于"本次请求期捕获"这类可能带嵌套结构的值：只换叶子上的 datetime，
    容器形状保持不变，模板照旧能 `${x.y}` / `${x[0]}`。

    两个防御（当前都不可达，但都不花钱）：
    - **环保护**：捕获值来自 JSON/SQL 解析，正常无环；`_seen` 记已访问的
      容器 id，万一碰上自引用结构直接原样返回，而不是 RecursionError 把
      整次 mock 请求打挂。
    - **datetime 做 key**：dict 的 key 恒为字符串（JSON/SQL 列名），但真
      碰上 datetime key 也转成文本，否则 json.dumps 会在下游炸。
    """
    if isinstance(value, datetime):
        return to_local_text(value)
    if isinstance(value, dict):
        seen = _seen if _seen is not None else set()
        if id(value) in seen:
            return "<循环引用>"
        seen = seen | {id(value)}
        return {
            (to_local_text(k) if isinstance(k, datetime) else k): localize_datetimes(v, seen)
            for k, v in value.items()
        }
    if isinstance(value, list):
        seen = _seen if _seen is not None else set()
        if id(value) in seen:
            return ["<循环引用>"]
        seen = seen | {id(value)}
        return [localize_datetimes(v, seen) for v in value]
    return value


def utc_epoch(dt: datetime | None) -> float:
    """naive/aware datetime → UTC epoch 秒。`None` → `0.0`（调用方多用于排序键）。

    naive 一律按 UTC 解释（与存储口径一致），aware 转成 UTC 后取 epoch。
    """
    if dt is None:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()
