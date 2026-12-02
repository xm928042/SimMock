"""``maintain_request_log_partitions.py`` 的回归测试。

两类用例：

1. **纯函数**（分区命名、边界表达式、补哪些月、删哪些月）—— 不连数据库，
   覆盖跨年、闰年、幂等、上限这些容易写错又不容易在真库上撞到的地方。
2. **真 DDL**（在临时库上真跑脚本，再查 ``information_schema.PARTITIONS``）——
   ``REORGANIZE PARTITION pmax`` 的语法、新分区是否真的落地、重跑是否幂等，
   只有真跑一遍才算数。临时库用完 DROP。
"""

from __future__ import annotations

import asyncio
import os
from datetime import date

import pytest
from sqlalchemy import create_engine, text

from scripts.maintain_request_log_partitions import (
    MAX_ADD_PER_RUN,
    boundary_expression,
    build_drop_sql,
    build_reorganize_sql,
    explicit_months,
    main,
    parse_month,
    partition_ddl,
    partition_name,
    plan_additions,
    plan_drops,
)


# ---------------------------------------------------------------------------
# 1. 纯函数
# ---------------------------------------------------------------------------
def test_partition_name_and_parse_roundtrip():
    assert partition_name(2025, 1) == "p202501"
    assert partition_name(2028, 12) == "p202812"
    assert parse_month("p202501") == (2025, 1)
    assert parse_month("p202812") == (2028, 12)
    # 认不出来的形态一律 None，绝不能瞎猜成某个真实月份
    for bad in ("pmax", "p2025", "p2025011", "p202513", "p202500", "x202501", "p20a501"):
        assert parse_month(bad) is None, bad
    with pytest.raises(ValueError):
        partition_name(2025, 13)
    with pytest.raises(ValueError):
        partition_name(2025, 0)


def test_boundary_expression_handles_year_and_leap_boundaries():
    """上界必须是「下个月 1 号」，跨年与闰年都要对。

    用 TO_DAYS('YYYY-MM-DD') 而不是硬编码数字：硬编码在闰年边界会错一天，
    错一天就意味着月末那天的日志落到下一个分区（甚至 pmax），裁剪失效。
    """
    assert boundary_expression(2025, 1) == "TO_DAYS('2025-02-01')"
    assert boundary_expression(2025, 12) == "TO_DAYS('2026-01-01')"  # 跨年
    assert boundary_expression(2024, 2) == "TO_DAYS('2024-03-01')"  # 闰年 2 月
    assert partition_ddl(2029, 1) == (
        "PARTITION p202901 VALUES LESS THAN (TO_DAYS('2029-02-01'))"
    )


def test_plan_additions_continues_after_last_explicit_partition():
    """最后一个显式分区是 2026-12，today=2026-10 补 12 个月 → 补到 2027-10。"""
    existing = ["p202611", "p202612", "pmax"]
    got = plan_additions(existing, today=date(2026, 10, 25), months_ahead=12)
    assert got[0] == (2027, 1)
    assert got[-1] == (2027, 10)
    assert len(got) == 10


def test_first_month_needing_action_matches_docs():
    """文档（DEPLOY.md「请求日志分区滚动维护」）写的"第一次需要执行是 2028-01"必须成立。

    这条用例把文档里的时间点钉死：schema.sql 建到 p202812、脚本保证未来 12 个月，
    所以 2027 年内跑都是「无需变更」，2028-01 才第一次补出 p202901。
    文档若再被改成别的时间点，这里会红。
    """
    existing = [partition_name(2028, m) for m in range(1, 13)] + ["pmax"]
    for month in range(1, 13):
        assert plan_additions(existing, today=date(2027, month, 1), months_ahead=12) == [], (
            f"2027-{month:02d} 不该有待补分区"
        )
    assert plan_additions(existing, today=date(2028, 1, 1), months_ahead=12) == [(2029, 1)]
    assert plan_additions(existing, today=date(2028, 2, 1), months_ahead=12) == [
        (2029, 1), (2029, 2)
    ]


def test_plan_additions_does_nothing_when_already_far_enough():
    """仓库自带的 schema.sql 已经建到 2028-12，2026 年跑这个脚本应当无事可做。

    这条用例是「脚本不会把已有的 48 个分区再拆一遍」的护栏。
    """
    existing = [partition_name(2028, m) for m in range(1, 13)] + ["pmax"]
    assert plan_additions(existing, today=date(2026, 10, 25), months_ahead=12) == []


def test_plan_additions_is_idempotent():
    """已经补到 2029-12 时再跑一次，不能重复创建（DDL 会直接报分区已存在）。"""
    existing = [partition_name(2029, m) for m in range(1, 13)] + ["pmax"]
    assert plan_additions(existing, today=date(2026, 10, 25), months_ahead=12) == []


def test_plan_additions_starts_from_today_when_only_pmax():
    """只有 pmax（没有任何显式月分区）时从当月开始补。"""
    got = plan_additions(["pmax"], today=date(2026, 10, 25), months_ahead=2)
    assert got == [(2026, 10), (2026, 11), (2026, 12)]


def test_plan_additions_respects_batch_cap():
    """落后很多年时不能一次吐出几百个分区（DDL 会很长）。"""
    got = plan_additions(["p200001", "pmax"], today=date(2026, 10, 25), months_ahead=12)
    assert len(got) == MAX_ADD_PER_RUN
    assert got[0] == (2000, 2)


def test_plan_additions_rejects_bad_months_ahead():
    with pytest.raises(ValueError):
        plan_additions(["p202812", "pmax"], today=date(2026, 10, 25), months_ahead=0)


def test_plan_drops_respects_retention_window():
    existing = [partition_name(2025, m) for m in range(1, 13)] + ["pmax"]
    # 保留 12 个月 → 截止 2025-10，2025-01..2025-09 该删
    drops = plan_drops(existing, today=date(2026, 10, 25), retention_months=12)
    assert drops == [partition_name(2025, m) for m in range(1, 10)]


def test_plan_drops_is_off_by_default():
    """默认值必须是什么都不删 —— 删分区等于删日志，不能靠"忘了传参"触发。"""
    existing = [partition_name(2025, m) for m in range(1, 13)] + ["pmax"]
    assert plan_drops(existing, today=date(2026, 10, 25), retention_months=0) == []
    assert plan_drops(existing, today=date(2026, 10, 25), retention_months=-1) == []


def test_build_sql_shapes():
    sql = build_reorganize_sql([(2029, 1), (2029, 2)])
    assert sql.startswith("ALTER TABLE simmock_request_logs REORGANIZE PARTITION pmax INTO (")
    # 最后一个必须是 pmax MAXVALUE，否则新加的边界之上就没地方落行了
    assert sql.rstrip().endswith("PARTITION pmax VALUES LESS THAN MAXVALUE\n)")
    assert sql.index("p202901") < sql.index("p202902") < sql.index("pmax VALUES")
    assert build_drop_sql(["p202501", "p202502"]) == (
        "ALTER TABLE simmock_request_logs DROP PARTITION p202501, p202502"
    )
    with pytest.raises(ValueError):
        build_reorganize_sql([])
    with pytest.raises(ValueError):
        build_drop_sql([])


def test_explicit_months_ignores_pmax_and_garbage():
    assert explicit_months(["pmax", "p202501", "p202502", "weird", "p202501"]) == [
        (2025, 1),
        (2025, 2),
    ]


# ---------------------------------------------------------------------------
# 2. 真 DDL（临时库）
# ---------------------------------------------------------------------------
_DB = "simmock_partfix"
_PARTITIONED_DDL = """
CREATE TABLE simmock_request_logs (
  id BIGINT NOT NULL AUTO_INCREMENT,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
PARTITION BY RANGE (TO_DAYS(created_at)) (
  PARTITION p202501 VALUES LESS THAN (TO_DAYS('2025-02-01')),
  PARTITION p202502 VALUES LESS THAN (TO_DAYS('2025-03-01')),
  PARTITION pmax VALUES LESS THAN MAXVALUE
)
"""
_PLAIN_DDL = """
CREATE TABLE simmock_request_logs (
  id BIGINT NOT NULL AUTO_INCREMENT,
  created_at DATETIME(6) NOT NULL,
  PRIMARY KEY (id)
) ENGINE=InnoDB
"""


def _skip_if_no_mysql() -> None:
    from tests import _mysql_probe

    if not _mysql_probe.mysql_reachable():
        pytest.skip(
            f"本机 MySQL 不可达（{_mysql_probe.MYSQL_HOST}:"
            f"{_mysql_probe.MYSQL_PORT}）——分区维护脚本未实跑。"
        )


@pytest.fixture(scope="module")
def partfix_db():
    """临时库 + 一张真分区表（只建脚本关心的两列，够 REORGANIZE 用）。"""
    _skip_if_no_mysql()
    from tests._mysql_probe import _drop_mysql_db, _mysql_urls, _recreate_mysql_db

    asyncio.run(_recreate_mysql_db(_DB))
    async_url, sync_url = _mysql_urls(_DB)
    engine = create_engine(sync_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(_PARTITIONED_DDL))
    finally:
        engine.dispose()
    yield async_url, sync_url
    asyncio.run(_drop_mysql_db(_DB))


def _partitions(sync_url: str) -> list[str]:
    engine = create_engine(sync_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT PARTITION_NAME FROM information_schema.PARTITIONS "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='simmock_request_logs'"
                )
            ).scalars().all()
        return [r for r in rows if r]
    finally:
        engine.dispose()


def test_main_adds_partitions_for_real_and_is_idempotent(partfix_db, monkeypatch):
    async_url, sync_url = partfix_db
    monkeypatch.setenv("SIMMOCK_DB_URL", async_url)

    before = _partitions(sync_url)
    assert "p202502" in before and "pmax" in before
    assert "p202503" not in before

    # dry-run 不许改库
    assert asyncio.run(main(["--months-ahead", "3", "--dry-run"])) == 0
    assert _partitions(sync_url) == before, "--dry-run 竟然改了库"

    rc = asyncio.run(main(["--months-ahead", "3"]))
    assert rc == 0

    after = _partitions(sync_url)
    assert "p202503" in after, f"没补上 2025-03：{after}"
    assert "pmax" in after, "pmax 被弄丢了 —— 边界之上的行将无处可去"
    assert len(after) > len(before)
    # 显式分区必须严格递增：每个 pYYYMM 的上界等于下一个月
    months = explicit_months(after)
    assert months == sorted(months) and len(set(months)) == len(months)

    # 再跑一次：幂等，不新增也不报错
    assert asyncio.run(main(["--months-ahead", "3"])) == 0
    assert _partitions(sync_url) == after


def test_main_drops_old_partitions_with_retention(partfix_db, monkeypatch):
    async_url, sync_url = partfix_db
    monkeypatch.setenv("SIMMOCK_DB_URL", async_url)
    rc = asyncio.run(main(["--months-ahead", "3", "--retention-months", "1"]))
    assert rc == 0
    after = _partitions(sync_url)
    # 保留窗口之外的老分区应当消失，但 pmax 与最近的分区还在
    assert "p202501" not in after
    assert "pmax" in after


def test_main_refuses_non_partitioned_table(tmp_path, monkeypatch):
    """普通表必须拒绝，绝不能对它发 DDL。"""
    _skip_if_no_mysql()
    from tests._mysql_probe import _drop_mysql_db, _mysql_urls, _recreate_mysql_db

    db = "simmock_partplain"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    engine = create_engine(sync_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(_PLAIN_DDL))
        monkeypatch.setenv("SIMMOCK_DB_URL", async_url)
        rc = asyncio.run(main(["--months-ahead", "3"]))
        assert rc == 1, "普通表竟然被当成分区表处理了"
        # 表还在、还是普通表
        with engine.connect() as conn:
            n = conn.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.PARTITIONS "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='simmock_request_logs' "
                    "AND PARTITION_NAME IS NOT NULL"
                )
            ).scalar_one()
        assert int(n) == 0
    finally:
        engine.dispose()
        asyncio.run(_drop_mysql_db(db))


def test_main_requires_db_url(monkeypatch):
    monkeypatch.delenv("SIMMOCK_DB_URL", raising=False)
    monkeypatch.delenv("SIMMOCK_DB_URL_FILE", raising=False)
    assert asyncio.run(main(["--months-ahead", "3"])) == 2


def test_main_db_url_file_missing_or_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMMOCK_DB_URL", "mysql+aiomysql://unused")
    missing = tmp_path / "missing_db_url"
    monkeypatch.setenv("SIMMOCK_DB_URL_FILE", str(missing))
    assert asyncio.run(main(["--months-ahead", "3"])) == 2

    empty = tmp_path / "empty_db_url"
    empty.write_text("   \n", encoding="utf-8")
    monkeypatch.setenv("SIMMOCK_DB_URL_FILE", str(empty))
    assert asyncio.run(main(["--months-ahead", "3"])) == 2


def test_main_reads_db_url_file_with_precedence(partfix_db, tmp_path, monkeypatch):
    async_url, _sync_url = partfix_db
    url_file = tmp_path / "db_url"
    url_file.write_text(async_url + "\n", encoding="utf-8")
    monkeypatch.setenv("SIMMOCK_DB_URL_FILE", str(url_file))
    # 即使 SIMMOCK_DB_URL 指向无效值，也优先读文件
    monkeypatch.setenv("SIMMOCK_DB_URL", "mysql+aiomysql://invalid:invalid@127.0.0.1:1/none")
    assert asyncio.run(main(["--months-ahead", "3", "--dry-run"])) == 0


def test_main_rejects_bad_args(monkeypatch):
    monkeypatch.setenv("SIMMOCK_DB_URL", os.environ.get("SIMMOCK_DB_URL", "x"))
    assert asyncio.run(main(["--months-ahead", "0"])) == 2
    assert asyncio.run(main(["--retention-months", "-5"])) == 2
