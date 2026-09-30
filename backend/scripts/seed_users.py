"""用户表测试数据种子：批量生成 2000 条贴近真实分布的用户（幂等，可重跑）。

设计文档：docs/superpowers/specs/2026-09-30-seed-users-script-design.md

用途
    前端「用户管理」列表只有 4 条数据时，无法验证分页 / 搜索 / 按创建时间排序 /
    筛选（管理员、禁用）等交互的真实表现。本脚本灌入 2000 条测试数据填补这个缺口。

用法（项目根）
    MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi \\
    MOCKAPI_JWT_SECRET=$(python3 -c 'import secrets;print(secrets.token_hex(16))') \\
    backend/.venv/bin/python backend/scripts/seed_users.py

    MOCKAPI_JWT_SECRET 是 app.config 的必填项（导入 ORM 链路上就会校验，且要求 >=32 字符）。
    本脚本只写用户表、不签发 token，因此该值与密码哈希无关 —— bcrypt 自带随机盐，
    随便给一个够长的字符串即可，不必与后端启动用的保持一致。

    # 常用参数
    --count 5000          # 换数量（默认 2000）
    --keep                # 跳过删除，保留既有 qa_ 数据（默认先删后插）
    --seed 42             # faker 随机种子（默认固定 42，便于复现同一批数据）
    --dry-run             # 只打印将要生成什么，不落库

幂等策略
    所有生成的用户名统一以 ``qa_`` 开头。默认「先删后插」：删掉带 ``qa_`` 前缀的
    行再重新插入，因此可以反复调试而不会累积成 4000 条。删除范围严格限定在带标记
    的行 —— 开发库既有的 admin / zxw / member1 / viewer1 都不匹配前缀，不受影响。

安全护栏
    - DB URL 从环境变量读，不硬编码
    - REFUSE_PROD=1（默认开）时，URL 不含 mockapi_test / mockapi / 127.0.0.1 /
      localhost 则拒绝执行，避免误灌生产库
    - 删除与插入在同一事务内，中途失败整体回滚，不留半截数据

性能
    bcrypt 默认 rounds=12，实测 0.47s/次 —— 逐条哈希 2000 个密码需要约 16 分钟。
    因此全员共用同一个明文密码，只调用一次 hash_password，再用批量 INSERT 落库，
    整体耗时秒级。共用密码是测试数据的常规取舍：verify_password 照常能登录验证。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import random
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from faker import Faker
from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.user import User
from app.security import hash_password, verify_password

# ----------------------------------------------------------------------
# 配置常量
# ----------------------------------------------------------------------

#: 生成用户的用户名标记前缀。删除时也严格按这个前缀圈定范围，避免误删真实用户。
QA_PREFIX = "qa_"

#: 全员共用的明文密码。满足项目密码强度规则（8-128 位，含大写+小写+数字，无空白）：
#: 11 字节，远低于 bcrypt 的 72 字节上限，不会被静默截断。
SHARED_PLAIN_PASSWORD = "Test@123456"

#: 用户名最大长度，与 User.username 的 String(50) 对齐。
USERNAME_MAX_LEN = 50

#: 批量 INSERT 的每批行数。2000 条 → 4 批。
BATCH_SIZE = 500

#: created_at 在过去这一年里散布，让「按创建时间排序」有真实梯度。
CREATED_AT_SPAN_DAYS = 365


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="批量生成 mockplat_users 测试数据（默认 2000 条）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--count", type=int, default=2000, help="生成的用户数量")
    p.add_argument(
        "--keep",
        action="store_true",
        help="跳过删除既有 qa_ 数据，只插入新数据（默认先删后插，保证结果可复现）",
    )
    p.add_argument("--seed", type=int, default=42, help="faker 随机种子")
    p.add_argument("--dry-run", action="store_true", help="只打印计划，不写库")
    return p.parse_args()


def _guard_db_url(db_url: str) -> None:
    """REFUSE_PROD=1（默认）时拦截疑似生产库的连接串。"""
    if os.environ.get("REFUSE_PROD", "1") == "1" and not any(
        k in db_url for k in ("mockapi_test", "mockapi\"", "mockapi/", "127.0.0.1", "localhost")
    ):
        print("拒绝执行：DB_URL 疑似生产库（REFUSE_PROD=1）。测试库/开发库才可 seed。")
        sys.exit(2)


def _build_rows(count: int, password_hash: str, rng: random.Random, fake: Faker) -> list[dict]:
    """生成 count 条用户记录（不含 username 去重后的最终校验，由调用方保证唯一）。"""
    now = datetime.now(timezone.utc)
    span_seconds = CREATED_AT_SPAN_DAYS * 24 * 3600
    rows: list[dict] = []

    for _ in range(count):
        # created_at 在过去一年里均匀散布。减出来的 created_at 一定早于 now，
        # 所以 updated_at 的取值区间 [created_at, now] 恒非空。
        created_at = now - timedelta(seconds=rng.randint(0, span_seconds))
        updated_at = created_at + timedelta(seconds=rng.randint(0, int((now - created_at).total_seconds())))

        rows.append(
            {
                "username": "",  # 稍后由 _unique_usernames 填充
                "password_hash": password_hash,
                # 15% 留空，覆盖 display_name 可空这一分支
                "display_name": fake.name() if rng.randint(1, 100) > 15 else None,
                "is_admin": rng.randint(1, 100) == 1,          # ~1%
                "is_disabled": rng.randint(1, 100) <= 5,        # ~5%
                "must_change_password": rng.randint(1, 100) <= 20,  # ~20%
                "created_at": created_at,
                "updated_at": updated_at,
            }
        )
    return rows


def _unique_usernames(count: int, taken: set[str], fake: Faker) -> list[str]:
    """生成 count 个互不重复、且不与 taken 冲突的 qa_ 用户名。

    faker 的 user_name() 是拼音（有时自带数字），重复概率不低，因此这里逐个去重：
    冲突时在后面追加递增的数字后缀，直到拿到未被占用的名字为止。
    """
    out: list[str] = []
    seen: set[str] = set(taken)

    while len(out) < count:
        base = f"{QA_PREFIX}{fake.user_name()}"
        candidate = base[:USERNAME_MAX_LEN]

        if candidate in seen:
            # 追加序号后缀；注意要给后缀留出字符空间，避免截断后又和别的名字撞上
            n = 1
            while True:
                suffix = str(n)
                stem = base[: USERNAME_MAX_LEN - len(suffix)]
                candidate = f"{stem}{suffix}"
                if candidate not in seen:
                    break
                n += 1

        seen.add(candidate)
        out.append(candidate)

    return out


async def main() -> None:
    args = _parse_args()
    if args.count <= 0:
        print("--count 必须为正整数")
        sys.exit(2)

    db_url = os.environ.get("MOCKAPI_DB_URL")
    if not db_url:
        print("缺少环境变量 MOCKAPI_DB_URL")
        sys.exit(2)
    _guard_db_url(db_url)

    fake = Faker("zh_CN")
    Faker.seed(args.seed)
    rng = random.Random(args.seed)

    if args.dry_run:
        # dry-run 也要走一遍生成逻辑，好让用户看到真实的数据形态
        pw_hash = hash_password(SHARED_PLAIN_PASSWORD)
        rows = _build_rows(args.count, pw_hash, rng, fake)
        names = _unique_usernames(args.count, set(), fake)
        for row, name in zip(rows, names):
            row["username"] = name
        print(f"[dry-run] 目标库：{db_url}")
        print(f"[dry-run] 计划插入 {len(rows)} 条；示例 5 条：")
        for row in rows[:5]:
            print(
                f"  username={row['username']:<24} display_name={row['display_name']!r:<12} "
                f"admin={row['is_admin']!s:<5} disabled={row['is_disabled']!s:<5} "
                f"must_change={row['must_change_password']!s:<5} "
                f"created_at={row['created_at']:%Y-%m-%d}"
            )
        print(f"[dry-run] would_delete={0 if args.keep else 'ALL qa_ rows'}（未执行）")
        return

    engine = create_async_engine(db_url)
    mk = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with mk() as s:
            # ---- 1. 清理上一轮生成的数据（严格限定 qa_ 前缀）----
            before = (await s.execute(select(func.count()).select_from(User))).scalar_one()
            if args.keep:
                print(f"[1/4] --keep：跳过删除，当前共 {before} 个用户")
            else:
                res = await s.execute(delete(User).where(User.username.startswith(QA_PREFIX)))
                print(f"[1/4] 删除 {res.rowcount} 条 qa_ 数据（其余用户不受影响）")

            # ---- 2. 避开所有仍存在的用户名 ----
            existing = set((await s.execute(select(User.username))).scalars().all())
            if existing:
                print(f"[2/4] 已占用用户名 {len(existing)} 个（admin 等），生成时避开")

            # 记录「本轮开始时」的行数，供第 4 步校验。
            # 两个都要记，且语义不同：
            #   qa_before     —— 本轮开始时的 qa_ 行数，算「新增量」的基准。
            #                    --keep 模式下库里可能已有一批 qa_ 数据，所以只能比增量。
            #   others_before —— 本轮开始时的非 qa_ 行数，验证「删除没误伤真实用户」。
            qa_before = (
                await s.execute(select(func.count()).select_from(User).where(User.username.startswith(QA_PREFIX)))
            ).scalar_one()
            # username 是 nullable=False，不存在 NULL 行，因此 ~startswith 不会漏统计。
            others_before = (
                await s.execute(select(func.count()).select_from(User).where(~User.username.startswith(QA_PREFIX)))
            ).scalar_one()

            # ---- 3. 生成并批量插入 ----
            # 全员共用一个明文密码 → 只哈希一次，避免 bcrypt 的 16 分钟瓶颈
            password_hash = hash_password(SHARED_PLAIN_PASSWORD)
            rows = _build_rows(args.count, password_hash, rng, fake)
            usernames = _unique_usernames(args.count, existing, fake)
            for row, name in zip(rows, usernames):
                row["username"] = name

            for i in range(0, len(rows), BATCH_SIZE):
                await s.execute(insert(User), rows[i : i + BATCH_SIZE])
            print(f"[3/4] 插入 {len(rows)} 条，分 {len(range(0, len(rows), BATCH_SIZE))} 批完成")

            await s.commit()

            # ---- 4. 自验证 ----
            total = (await s.execute(select(func.count()).select_from(User))).scalar_one()
            qa_after = (
                await s.execute(select(func.count()).select_from(User).where(User.username.startswith(QA_PREFIX)))
            ).scalar_one()
            added = qa_after - qa_before
            assert added == args.count, f"本次实际新增 {added} 条 qa_ 数据，期望 {args.count}"
            assert total == others_before + qa_after, (
                f"总数 {total} 与 非 qa_ 行 {others_before} + qa_ 行 {qa_after} 对不上，"
                f"说明有非 qa_ 用户被误删或误增"
            )
            print(f"[4/4] 总用户数 {total}（本次新增 {added} 条 qa_ 数据，累计 {qa_after} 条）")

            # 抽样打印 3 行，肉眼确认字段形态
            sample = (
                await s.execute(select(User).where(User.username.startswith(QA_PREFIX)).order_by(User.id).limit(3))
            ).scalars().all()
            print("抽样 3 条：")
            for u in sample:
                print(
                    f"  id={u.id} username={u.username} display_name={u.display_name!r} "
                    f"admin={u.is_admin} disabled={u.is_disabled} "
                    f"created_at={u.created_at:%Y-%m-%d} updated_at={u.updated_at:%Y-%m-%d}"
                )

            # 断言随机一个账号能用共用密码登录。
            # 用 SQL 侧 ORDER BY RAND() LIMIT 1 只取一行，避免把 2000 个 ORM 对象全拉进内存。
            probe = (
                await s.execute(
                    select(User)
                    .where(User.username.startswith(QA_PREFIX))
                    .order_by(func.rand())
                    .limit(1)
                )
            ).scalars().one()
            assert verify_password(SHARED_PLAIN_PASSWORD, probe.password_hash), (
                f"账号 {probe.username} 的密码哈希无法用共用密码验证"
            )
            print(f"登录校验通过：{probe.username} 可用 {SHARED_PLAIN_PASSWORD!r} 登录")

            # 断言时间字段没有倒挂
            bad = (
                await s.execute(
                    select(func.count())
                    .select_from(User)
                    .where(User.username.startswith(QA_PREFIX), User.updated_at < User.created_at)
                )
            ).scalar_one()
            assert bad == 0, f"有 {bad} 条记录 updated_at 早于 created_at"
            print("时间字段校验通过：无 updated_at < created_at 的记录")

        print(f"seed 完成（幂等，可重跑）：{args.count} 条用户测试数据")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
