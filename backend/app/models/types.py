"""模型层的统一时间类型（2026-10-12 时区排查后新增）。

## 它解决什么

后端一律用 UTC 写时间（`default=_utcnow` = `datetime.now(timezone.utc)`），
MySQL 的 `DATETIME` 又不存时区，于是：

- **写**：aware UTC → pymysql 忽略 tzinfo → 库里存 UTC wall time ✓
- **读**：pymysql 还我一个 **naive** datetime，语义上它是 UTC，但对象上
  没有任何标记

问题出在这个"没有标记"。naive datetime 一离开模型层就会出事：

1. `.timestamp()` 按**本地时区**解释它（Python 文档原话：naive datetime 被
   认为是系统本地时间）→ UTC+8 上少 8 小时。实测 `datetime(2026,10,12,5,36,9)`
   的 `.timestamp()` 比真实 UTC epoch 少 28800 秒。
2. pydantic 序列化成**不带时区后缀**的 ISO 串 → 前端 `new Date()` 按 JS 规范
   当本地时区解析 → 用户看到的时间少 8 小时（2026-10-12 用户实测：下午 13:00
   的操作，界面显示 05:00，同一个 bug 经 `formatTime` 扩散到 11 个展示点）。

## 做法

读回时统一贴回 `tzinfo=timezone.utc`，让"UTC"从口头约定变成对象上的事实：

- `.timestamp()` 自动正确（aware 不再有本地时区歧义）
- pydantic 序列化成 `2026-10-12T05:36:09+00:00`，前端拿到的就是**带时区**的串

写侧把 aware 转回 naive UTC 再交给驱动（MySQL DATETIME 不存时区，
带 tzinfo 写进去也是被忽略，不如显式转干净）。

## 兼容性

- 写入侧原本就传 aware UTC（`_utcnow`）或 `now(timezone.utc)`，行为不变
- 原本传 naive 的写入点（如 `now(timezone.utc).replace(tzinfo=None)`）仍是
  naive UTC，bind 端原样透传，行为不变
- 读侧从 naive 变 aware：所有 `datetime.now(timezone.utc)` 与读回值的比较
  从"抛 TypeError"变成"正常工作"（这是顺带修掉的潜在坑）
"""

from datetime import timezone

from sqlalchemy import DateTime
from sqlalchemy.dialects import mysql
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator):
    """DateTime 的统一口径：写 UTC，读回 **aware UTC**。

    `impl = DateTime(timezone=True)` 保持不变 —— 在 MySQL 上 `timezone=True`
    本就是空头承诺（DATETIME 无时区列），真正的口径由下面两个方法保证。
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        """写入：aware → naive UTC；naive 原样（约定它已是 UTC）。"""
        if value is None:
            return None
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    def process_result_value(self, value, dialect):
        """读出：naive → 贴 UTC；aware → 归一成 UTC。"""
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class UTCDateTime6(UTCDateTime):
    """`UTCDateTime` 的**微秒精度**版本（MySQL `DATETIME(6)`）。

    为什么不能直接 `UTCDateTime().with_variant(mysql.DATETIME(fsp=6), "mysql")`：
    variant 会把整个 TypeDecorator 换掉，连带丢掉 `process_bind_param`
    （aware→naive）与 `process_result_value`（naive→aware）。后果实测：
    - 读回的 `updated_at` 是 **naive**，而查询 cutoff 是 aware；
    - ORM 的 DELETE 默认 `synchronize_session="auto"` 会把 WHERE 条件拿到
      Python 里对**已加载对象**求值 → `TypeError: can't compare offset-naive
      and offset-aware datetimes`（清理静默失败、5000 行上限形同虚设）。
    所以这里只替换 **DDL 方言实现**，绑定/结果处理沿用父类。
    """

    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "mysql":
            return dialect.type_descriptor(mysql.DATETIME(fsp=6))
        return super().load_dialect_impl(dialect)
