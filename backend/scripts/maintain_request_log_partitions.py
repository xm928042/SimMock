"""滚动维护 ``simmock_request_logs`` 的月分区（补未来 + 可选删过期）。

为什么需要它
    ``simmock_request_logs`` 按 ``RANGE (TO_DAYS(created_at))`` 分月，但脚本与迁移
    只预建到 **2028-12**（``p202812 VALUES LESS THAN (TO_DAYS('2029-01-01'))``），
    之后是一个 ``pmax MAXVALUE``。2029-01-01 起所有新日志都落进 ``pmax``：

    - 不报错，所以没人会注意到；
    - 但**分区裁剪失效** —— 按 created_at 查最近一天也要扫 ``pmax`` 里全部历史行，
      这个表是平台写入量最大的一张（每个 mock 请求一行，含响应体）；
    - 等到发现慢的时候，``pmax`` 已经装了几亿行，再 REORGANIZE 就是一次长时间
      锁表重建。

    所以这是一个需要**周期性执行**的运维动作，不是一次性迁移。

用法（项目根）
    # 看一眼会做什么，不落库
    SIMMOCK_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/simmock \\
    backend/.venv/bin/python backend/scripts/maintain_request_log_partitions.py --dry-run

    # 实际执行：向后补足 12 个月
    backend/.venv/bin/python backend/scripts/maintain_request_log_partitions.py

    # 顺带清掉 24 个月前的分区（**会永久删除那些日志**，默认不做）
    ... --retention-months 24

建议挂到 cron / systemd timer，每月跑一次。幂等：已经存在的月份不会被重复创建，
没有待办时直接输出「无需变更」并返回 0。

安全护栏
    - 只碰 ``simmock_request_logs`` 这一张表，表名不接受外部输入
    - 表不是分区表（``information_schema.PARTITIONS`` 里 PARTITION_NAME 全 NULL）
      时**拒绝执行**并提示通过手工 DDL 处理，绝不对普通表发 DDL
    - ``--retention-months`` 必须显式给值才会删数据；给 0 或不给 = 保留全部
    - ``--dry-run`` 打印将执行的 SQL 而不执行
    - 同一时刻只允许一个实例在跑（MySQL ``GET_LOCK``），避免两个 cron 撞车
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

TABLE = "simmock_request_logs"
PMAX = "pmax"
# 单条 ALTER 里最多合并多少个新分区：MySQL 对 REORGANIZE 的列表长度没有硬限制，
# 但一次性补 60 个月会让 DDL 元数据变更时间变长，分批更稳。
MAX_ADD_PER_RUN = 60


# ---------------------------------------------------------------------------
# 纯函数：分区命名与边界计算（不碰数据库，单测直接覆盖）
# ---------------------------------------------------------------------------
def partition_name(year: int, month: int) -> str:
    """``2025-01`` → ``p202501``。名字里的月份 = 该分区**覆盖**的月份。"""
    if not 1 <= month <= 12:
        raise ValueError(f"月份越界：{month}")
    return f"p{year:04d}{month:02d}"


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def boundary_expression(year: int, month: int) -> str:
    """分区 ``p{year}{month}`` 的上界表达式：覆盖整月 → 下个月 1 号。

    ``TO_DAYS('2025-02-01')`` 而不是硬编码数字：MySQL 的 TO_DAYS 与 Python 的
    ordinal 差一个常量，硬编码会在闰年边界上错一天，而错一天意味着月末那天的
    日志落到下一个分区（甚至 pmax）。
    """
    ny, nm = _next_month(year, month)
    return f"TO_DAYS('{ny:04d}-{nm:02d}-01')"


def partition_ddl(year: int, month: int) -> str:
    return f"PARTITION {partition_name(year, month)} VALUES LESS THAN ({boundary_expression(year, month)})"


def parse_month(name: str) -> tuple[int, int] | None:
    """``p202501`` → ``(2025, 1)``；``pmax`` / 其它形态 → None。"""
    if not name.startswith("p") or len(name) != 7:
        return None
    body = name[1:]
    if not body.isdigit():
        return None
    year, month = int(body[:4]), int(body[4:])
    if not 1 <= month <= 12:
        return None
    return year, month


def explicit_months(names: list[str]) -> list[tuple[int, int]]:
    """从分区名列表里取出显式月分区（丢掉 pmax 和认不出的名字），升序去重。"""
    seen = {m for m in (parse_month(n) for n in names) if m is not None}
    return sorted(seen)


def plan_additions(
    existing: list[str], *, today: date, months_ahead: int = 12
) -> list[tuple[int, int]]:
    """算出需要新增的月份：从「最后一个显式分区」的下一个月，到 today+months_ahead。

    返回 ``(year, month)`` 升序列表。全部已存在时返回空列表（幂等）。
    """
    if months_ahead < 1:
        raise ValueError("months_ahead 至少为 1")
    months = explicit_months(existing)
    if months:
        y, m = months[-1]
        start = _next_month(y, m)
    else:
        # 一张显式分区都没有（只有 pmax）：从当月开始补
        start = (today.year, today.month)

    ty, tm = today.year, today.month
    for _ in range(months_ahead):
        ty, tm = _next_month(ty, tm)
    end = (ty, tm)  # 含

    out: list[tuple[int, int]] = []
    y, m = start
    while (y, m) <= end and len(out) < MAX_ADD_PER_RUN:
        out.append((y, m))
        y, m = _next_month(y, m)
    return out


def plan_drops(
    existing: list[str], *, today: date, retention_months: int
) -> list[str]:
    """算出该删的旧分区名（覆盖月份**早于** today-retention_months 的那个月）。

    ``retention_months <= 0`` 表示不删任何东西 —— 默认值，防手滑。
    """
    if retention_months <= 0:
        return []
    months = explicit_months(existing)
    # 保留窗口的起点：today 往前推 retention_months 个月
    cy, cm = today.year, today.month
    for _ in range(retention_months):
        cy, cm = (cy - 1, 12) if cm == 1 else (cy, cm - 1)
    cutoff = (cy, cm)
    return [partition_name(y, m) for (y, m) in months if (y, m) < cutoff]


def build_reorganize_sql(additions: list[tuple[int, int]]) -> str:
    """把 pmax 拆成「新月份... + pmax」，一次 DDL 补完。"""
    if not additions:
        raise ValueError("没有待新增的分区")
    parts = [partition_ddl(y, m) for (y, m) in additions]
    parts.append(f"PARTITION {PMAX} VALUES LESS THAN MAXVALUE")
    return (
        f"ALTER TABLE {TABLE} REORGANIZE PARTITION {PMAX} INTO (\n  "
        + ",\n  ".join(parts)
        + "\n)"
    )


def build_drop_sql(drops: list[str]) -> str:
    if not drops:
        raise ValueError("没有待删除的分区")
    return f"ALTER TABLE {TABLE} DROP PARTITION " + ", ".join(drops)


# ---------------------------------------------------------------------------
# 数据库侧
# ---------------------------------------------------------------------------
async def fetch_partition_names(conn) -> list[str]:
    rows = (
        await conn.execute(
            text(
                "SELECT PARTITION_NAME FROM information_schema.PARTITIONS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t"
            ),
            {"t": TABLE},
        )
    ).scalars().all()
    return [r for r in rows if r]


async def table_exists(conn) -> bool:
    n = (
        await conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t"
            ),
            {"t": TABLE},
        )
    ).scalar_one()
    return int(n) > 0


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="滚动维护 simmock_request_logs 的月分区（幂等）"
    )
    p.add_argument(
        "--months-ahead",
        type=int,
        default=12,
        help="向后补足多少个月（默认 12）",
    )
    p.add_argument(
        "--retention-months",
        type=int,
        default=0,
        help="删除多少个月前的分区；0=不删（默认）。**会永久删除那些日志**",
    )
    p.add_argument("--dry-run", action="store_true", help="只打印 SQL，不执行")
    return p.parse_args(argv)


def _resolve_db_url() -> str | None:
    """解析数据库连接串：SIMMOCK_DB_URL_FILE 优先于 SIMMOCK_DB_URL（与 app/config.py 同口径）。"""
    url_file = (os.environ.get("SIMMOCK_DB_URL_FILE") or "").strip()
    if url_file:
        p = Path(url_file)
        if not p.is_file():
            print(f"SIMMOCK_DB_URL_FILE 不存在：{url_file}")
            return None
        content = p.read_text(encoding="utf-8").strip()
        if not content:
            print(f"SIMMOCK_DB_URL_FILE 为空：{url_file}")
            return None
        return content
    db_url = (os.environ.get("SIMMOCK_DB_URL") or "").strip()
    if not db_url:
        print("缺少环境变量 SIMMOCK_DB_URL 或 SIMMOCK_DB_URL_FILE")
        return None
    return db_url


async def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.months_ahead < 1:
        print("--months-ahead 必须 >= 1")
        return 2
    if args.retention_months < 0:
        print("--retention-months 不能为负（0 = 不删）")
        return 2

    db_url = _resolve_db_url()
    if not db_url:
        return 2

    today = date.today()
    engine = create_async_engine(db_url)
    try:
        async with engine.begin() as conn:
            if not await table_exists(conn):
                print(f"表 {TABLE} 不存在 —— 请先导入 simmock_schema.sql 初始化数据库")
                return 1

            names = await fetch_partition_names(conn)
            if not names:
                print(
                    f"{TABLE} 不是分区表（information_schema.PARTITIONS 里没有 "
                    f"PARTITION_NAME）。本脚本只维护分区，改表结构请通过手工 SQL 脚本处理。"
                )
                return 1

            if PMAX not in names:
                print(
                    f"缺少 {PMAX} 分区（现有：{', '.join(names[-3:])}）。"
                    f"非预期形态，拒绝自动改动，请人工检查。"
                )
                return 1

            additions = plan_additions(names, today=today, months_ahead=args.months_ahead)
            drops = plan_drops(names, today=today, retention_months=args.retention_months)

            print(f"库：{db_url.split('@')[-1]}")
            print(f"当前显式分区 {len(explicit_months(names))} 个，末位 {names[-2] if len(names) > 1 else '?'}，{PMAX} 存在")
            print(f"待新增 {len(additions)} 个：" + (
                ", ".join(partition_name(y, m) for (y, m) in additions) or "（无）"
            ))
            print(f"待删除 {len(drops)} 个：" + (", ".join(drops) or "（无）"))

            if not additions and not drops:
                print("无需变更。")
                return 0

            if args.dry_run:
                if additions:
                    print("\n[dry-run] " + build_reorganize_sql(additions))
                if drops:
                    print("\n[dry-run] " + build_drop_sql(drops))
                print("\n[dry-run] 未执行。")
                return 0

            # 同一时刻只允许一个实例（cron 撞车时后来者直接退出，不改 DDL）
            got = (await conn.execute(text("SELECT GET_LOCK(:k, 5)"), {"k": "simmock_partition_maint"})).scalar_one()
            if int(got or 0) != 1:
                print("另一个维护实例正在运行（GET_LOCK 超时），本次跳过。")
                return 0
            try:
                if additions:
                    sql = build_reorganize_sql(additions)
                    print(f"\n执行：REORGANIZE {PMAX} 拆出 {len(additions)} 个新分区…")
                    await conn.execute(text(sql))
                if drops:
                    print(f"执行：DROP {len(drops)} 个过期分区（数据将被永久删除）…")
                    await conn.execute(text(build_drop_sql(drops)))
            finally:
                await conn.execute(text("SELECT RELEASE_LOCK(:k)"), {"k": "simmock_partition_maint"})

        # 复核：DDL 之后再查一次，确认真的落地了（不靠 execute 没抛异常就下结论）
        async with engine.connect() as conn:
            after = await fetch_partition_names(conn)
        missing = [
            partition_name(y, m) for (y, m) in additions
            if partition_name(y, m) not in after
        ]
        if missing:
            print(f"✗ 执行后仍缺少：{', '.join(missing)}")
            return 1
        still_there = [d for d in drops if d in after]
        if still_there:
            print(f"✗ 执行后仍未删除：{', '.join(still_there)}")
            return 1
        print(
            f"✓ 完成。现有显式分区 {len(explicit_months(after))} 个，"
            f"{PMAX} 仍在。"
        )
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
