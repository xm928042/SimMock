"""开发库全量演示数据种子（幂等，可重跑）。

覆盖（每类都足够填满一屏以上）：
  用户 / 项目列表 / 目录 / 接口 / 模板（含 ${vars.global.*} 与 ${vars.interface.*}）/
  全局变量 / 接口级变量 / 数据银行操作（两种 scope 的捕获规则）/ 资源库 /
  调用日志 / 审计日志

幂等策略：本脚本造的项目 code 一律以 ``demo-`` 开头；重跑时先按该前缀清掉
这些项目及其全部子数据（接口/模板/变量/操作/资产/日志/审计），再重建。
**不动**其它项目（如 grant-demo）与真实数据。

用法（项目根）：
    SIMMOCK_DB_URL=mysql+aiomysql://<user>:<pwd>@127.0.0.1:13306/simmock \\
    SIMMOCK_JWT_SECRET=$(python3 -c 'import secrets;print(secrets.token_hex(16))') \\
    backend/.venv/bin/python backend/scripts/seed_dev_dataset.py

    --into-project grant-demo   把全部子数据灌进这个既有项目（不新建 demo-* 项目）
    --projects 20     项目数（默认 14，仅在不带 --into-project 时生效）
    --scale 1.0       数据量倍数（日志/变量条数按此缩放）
    --clean           只清不建
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.dev_seed_guard import dev_db_url  # noqa: E402

DB_URL = dev_db_url()  # 解析后的硬护栏：本机 + 库名恰为 simmock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
# app.db 在 import 时读取环境变量建引擎；硬护栏必须先于任何 app.models，
# 否则非法 URL 会在护栏执行前抛 SQLAlchemy 异常。

from app.models.api import Api  # noqa: E402
from app.models.asset import Asset  # noqa: E402
from app.models.audit_log import AuditLog  # noqa: E402
from app.models.bank_operation import BankOperation  # noqa: E402
from app.models.bank_variable import BankVariable, SOURCE_AUTO, SOURCE_MANUAL  # noqa: E402
from app.models.directory import Directory  # noqa: E402
from app.models.example import ApiExample  # noqa: E402
from app.models.project import Project  # noqa: E402
from app.models.request_log import RequestLog  # noqa: E402
from app.models.user import User  # noqa: E402
from app.security import hash_password  # noqa: E402

PREFIX = "demo-"

# 演示操作的捕获规则（模块级常量：**可被测试直接断言**，2026-10-14 二期门 P1-1）。
#
# ⚠️ 路径必须带 `$.body.` 前缀：http_request 的结果形状是
# `{status, headers, body, truncated}`（`step_runner.run_http_request` 的返回），
# 而 `$.args.p` 这类路径是**响应正文**里的字段 —— 少了 `body.` 就永远零命中，
# 演示操作跑成功却一个变量都捕不到（这正是 P1-1：种子数据自己就是坏的，
# 于是"用演示库验收二期"这个前提根本不成立）。
# 手册 :973 明写这个约定："正文里的 `$.data.token` 写进变量行是 `$.body.data.token`"。
#
# `tests/test_seed_capture_paths.py` 拿真实的 httpbin 响应形状跑一遍，
# 断言三条路径**都命中**——那是这条注释的机器化版本。
HTTP_DEMO_CAPTURE_RULES = [
    {"var": "user_id", "path": "$.body.args.p", "scope": "interface"},
    {"var": "api_token", "path": "$.body.headers.Host", "scope": "global"},
    {"var": "trace_id", "path": "$.body.url", "scope": "interface"},
]
RNG = random.Random(20261015)
NOW = datetime.now(timezone.utc).replace(tzinfo=None)

PROJECT_NAMES = [
    ("电商中台", "订单、商品、库存、结算等核心域的 mock 集合"),
    ("支付网关", "统一下单、回调验签、退款、对账"),
    ("用户中心", "注册登录、实名、会员等级、权益"),
    ("风控引擎", "名单命中、限额校验、设备指纹"),
    ("物流轨迹", "运单创建、轨迹推送、签收回传"),
    ("营销活动", "优惠券、拼团、秒杀、抽奖"),
    ("内容社区", "发帖、评论、点赞、举报"),
    ("消息推送", "站内信、短信、Push、模板管理"),
    ("数据报表", "日活、留存、转化漏斗"),
    ("开放平台", "第三方应用授权、OpenAPI 网关"),
    ("IoT 设备", "设备注册、心跳、指令下发"),
    ("客服工单", "工单创建、流转、满意度"),
    ("发票服务", "开票、红冲、查验"),
    ("对账中心", "渠道对账、差错处理"),
    ("配置中心", "灰度开关、AB 实验"),
    ("文件服务", "上传、转码、鉴权下载"),
    ("地址库", "省市区、经纬度、智能解析"),
    ("搜索服务", "索引构建、联想、纠错"),
    ("推荐引擎", "召回、排序、冷启动"),
    ("实名认证", "三要素、活体、人脸比对"),
]

API_SEEDS = [
    ("GET", "/users/{id}", "用户详情"),
    ("POST", "/users", "创建用户"),
    ("GET", "/users", "用户列表"),
    ("PUT", "/users/{id}", "更新用户"),
    ("DELETE", "/users/{id}", "删除用户"),
    ("POST", "/auth/login", "登录"),
    ("POST", "/auth/refresh", "刷新令牌"),
    ("GET", "/orders", "订单列表"),
    ("POST", "/orders", "创建订单"),
    ("GET", "/orders/{id}", "订单详情"),
    ("POST", "/orders/{id}/cancel", "取消订单"),
    ("POST", "/pay", "发起支付"),
    ("POST", "/pay/callback", "支付回调"),
    ("GET", "/products", "商品列表"),
    ("GET", "/products/{id}", "商品详情"),
    ("POST", "/inventory/deduct", "扣减库存"),
    ("GET", "/coupons", "优惠券列表"),
    ("POST", "/coupons/claim", "领取优惠券"),
    ("GET", "/logs", "操作日志"),
    ("GET", "/health", "健康检查"),
]

TEMPLATE_BODIES = [
    # 引用全局变量 + 接口级变量（本次改造的核心特性）
    '{\n  "code": 0,\n  "msg": "ok",\n  "data": {\n    "user_id": "${vars.interface.user_id}",\n    "env": "${vars.global.env_name}",\n    "token": "${vars.global.api_token}"\n  }\n}',
    '{\n  "code": 0,\n  "data": {\n    "trace_id": "${uuid_v4()}",\n    "created_at": "${now()}"\n  }\n}',
    '{\n  "code": 0,\n  "data": {\n    "name": "${faker.name()}",\n    "phone": "${faker.phone_number()}",\n    "amount": ${random_int(1, 9999)},\n    "status": "PAID"\n  }\n}',
    '{\n  "code": 0,\n  "data": {\n    "list": [\n      {"id": 1, "name": "示例一"},\n      {"id": 2, "name": "示例二"}\n    ],\n    "total": 2,\n    "page": "${request.query.page}"\n  }\n}',
    '{\n  "code": 0,\n  "msg": "${default(vars.global.not_exist, \'默认文案\')}",\n  "data": null\n}',
    '{\n  "code": 0,\n  "data": {\n    "base_url": "${vars.global.base_url}",\n    "sign": "${md5(\'salt\')}"\n  }\n}',
]

LOG_PATHS = ["/users/1", "/users", "/orders", "/orders/88", "/pay", "/products", "/health", "/logs"]
PNG_1PX = base64.b64encode(
    bytes.fromhex("89504e470d0a1a0a0000000d494844520000000100000001080600000"
                  "01f15c4890000000a49444154789c6360000002000100ffff03000006000557bfabd40000000049454e44ae426082")
).decode()


async def _purge(session, project_ids: list[int], *, include_project: bool = False) -> None:
    """清掉这些项目的子数据；include_project=True 时连项目行一起删。

    注意 ApiExample 挂在 api_id 上（无 project_id），要按 api_ids 删。
    """
    api_ids = (await session.execute(select(Api.id).where(Api.project_id.in_(project_ids)))).scalars().all()
    if api_ids:
        await session.execute(delete(ApiExample).where(ApiExample.api_id.in_(list(api_ids))))
    for model in (Api, Directory, BankOperation, BankVariable, Asset, RequestLog, AuditLog):
        await session.execute(delete(model).where(model.project_id.in_(project_ids)))
    if include_project:
        await session.execute(delete(Project).where(Project.id.in_(project_ids)))


async def run(n_projects: int, scale: float, clean_only: bool, into_code: str | None = None) -> int:
    engine = create_async_engine(DB_URL, echo=False)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as session:
        # ---- 幂等清理 ----
        if into_code:
            # 灌进既有项目：只清**这个项目**的子数据（不动项目本身、不动别的项目）
            target = (await session.execute(select(Project).where(Project.code == into_code))).scalar_one_or_none()
            if target is None:
                print(f"找不到 code={into_code} 的项目", file=sys.stderr)
                await engine.dispose()
                return 1
            await _purge(session, [target.id])
            await session.commit()
            print(f"已清空项目 {into_code}(id={target.id}) 的子数据，准备重灌")
        old = [] if into_code else (await session.execute(
            select(Project.id).where(Project.code.like(f"{PREFIX}%")))).scalars().all()
        if old:
            await _purge(session, list(old), include_project=True)
            await session.commit()
            print(f"清理旧演示项目 {len(old)} 个")
        if clean_only:
            await engine.dispose()
            return 0

        # ---- 用户（复用同一密码哈希：bcrypt 每次 ~0.5s，只算一次）----
        admin = (await session.execute(select(User).where(User.username == "admin"))).scalar_one_or_none()
        if admin is None:
            print("缺少 admin 账号：请先运行 init-admin 初始化管理员", file=sys.stderr)
            await engine.dispose()
            return 1
        owner_id = admin.id
        pw = hash_password("admin123")
        extra_users = []
        for uname, disp, is_admin in [("demo_pm", "演示-产品", False), ("demo_dev", "演示-研发", False),
                                      ("demo_qa", "演示-测试", False)]:
            exists = (await session.execute(select(User.id).where(User.username == uname))).scalar_one_or_none()
            if exists is None:
                extra_users.append({"username": uname, "password_hash": pw, "display_name": disp,
                                    "is_admin": is_admin, "is_disabled": False, "must_change_password": False,
                                    "created_at": NOW, "updated_at": NOW})
        if extra_users:
            await session.execute(insert(User), extra_users)
            await session.commit()
            print(f"新增用户 {len(extra_users)} 个（密码同演示账号）")

        total = {"project": 0, "api": 0, "example": 0, "gvar": 0, "ivar": 0,
                 "op": 0, "asset": 0, "log": 0, "audit": 0, "dir": 0}
        if into_code:
            plan = [(target, 0)]
        else:
            plan = []
            for i in range(n_projects):
                name, desc = PROJECT_NAMES[i % len(PROJECT_NAMES)]
                code = f"{PREFIX}{i + 1:02d}"
                # 假数据语言用产品默认值。原先随机塞 zh_CN/en_US/ja_JP，
                # 演示项目打开项目设置会看到「日语」——验收时被当成
                # 「默认语言坏了」（2026-11-08 用户截图）。要演示多语言，
                # 在项目设置里显式改，不要靠种子随机。
                proj = Project(code=code, name=f"{name}", description=desc,
                               base_path=f"/{code}", global_headers={"X-Demo": code},
                               owner_id=owner_id, is_public=(i % 4 == 0), is_disabled=False,
                               faker_locale="zh_CN", created_at=NOW)
                session.add(proj)
                await session.flush()
                total["project"] += 1
                plan.append((proj, i))

        for proj, i in plan:
            code = proj.code

            # 目录（两级）
            dirs = []
            for dname in ["基础接口", "业务接口", "内部接口"]:
                d = Directory(project_id=proj.id, parent_id=0, sort_order=len(dirs), name=dname, created_at=NOW)
                session.add(d)
                await session.flush()
                dirs.append(d)
                for sub in ["v1", "v2"][: 1 + i % 2]:
                    sd = Directory(project_id=proj.id, parent_id=d.id, sort_order=0, name=sub, created_at=NOW)
                    session.add(sd)
                    await session.flush()
                    dirs.append(sd)
                    total["dir"] += 1
                total["dir"] += 1

            # 数据银行操作（含两种 scope 的捕获规则）
            ops = []
            for j in range(3 + i % 3):
                op = BankOperation(
                    project_id=proj.id, name=f"{code}-操作{j + 1}",
                    op_type="http_request", http_method="GET",
                    # 默认本机 mock 服务，避免演示操作直接外呼公网；试跑前需启动
                    # 本地 8000，捕获规则仍按 run_http_request 的包装形状验收。
                    http_url=f"http://127.0.0.1:8000/mock/{code}/ping?p={code}", timeout_ms=5000, max_rows=100,
                    is_write=False, description="演示操作（外呼）",
                    capture_rules=[dict(r) for r in HTTP_DEMO_CAPTURE_RULES],
                    created_at=NOW,
                )
                session.add(op)
                await session.flush()
                ops.append(op)
                total["op"] += 1

            # 接口 + 模板
            n_api = 6 + i % 6
            # 本机 /mock/{code}/ping 的默认响应必须保留 httpbin 形状，
            # 否则演示捕获规则在页面真跑时仍然一条都捕不到。
            ping_api = Api(project_id=proj.id, directory_id=dirs[0].id,
                           method="GET", path="/ping", match_type="exact",
                           priority=100, sort_order=-1, name="演示捕获回显")
            session.add(ping_api)
            await session.flush()
            total["api"] += 1
            session.add(ApiExample(
                api_id=ping_api.id, name="默认响应", match_mode="all",
                status_code=200, response_headers={"Content-Type": "application/json"},
                response_body=json.dumps({
                    "args": {"p": "${request.query.p}"},
                    "headers": {"Host": "${request.headers['Host']}"},
                    "url": "http://127.0.0.1:8000/mock${request.path}?p=${request.query.p}",
                }, ensure_ascii=False),
                response_format="json", created_at=NOW, is_default=True,
            ))
            total["example"] += 1

            for k in range(n_api):
                method, path, aname = API_SEEDS[(i * 3 + k) % len(API_SEEDS)]
                api = Api(project_id=proj.id, directory_id=RNG.choice(dirs).id, method=method,
                          path=f"{path}", match_type="exact", priority=0, sort_order=k,
                          name=aname, description=f"{aname}（演示）",
                          pre_steps=[{"op_id": ops[k % len(ops)].id}] if ops and k % 3 == 0 else None,
                          created_at=NOW, updated_at=NOW)
                session.add(api)
                await session.flush()
                total["api"] += 1
                for m in range(1 + k % 3):
                    body = TEMPLATE_BODIES[(i + k + m) % len(TEMPLATE_BODIES)]
                    ex = ApiExample(api_id=api.id, name="默认响应" if m == 0 else f"场景{m}",
                                    match_mode="all", status_code=200,
                                    response_headers={"Content-Type": "application/json"},
                                    response_body=body, response_format="json", created_at=NOW)
                    session.add(ex)
                    total["example"] += 1

            # 全局变量（够翻好几页）
            n_gv = int(40 * scale)
            session.add_all([
                BankVariable(project_id=proj.id, name=f"gv_{n:03d}", value=f"{code}-值-{n}",
                             scope="global", api_id=None, source=SOURCE_MANUAL,
                             description=f"演示全局变量 {n}", created_at=NOW, updated_at=NOW)
                for n in range(n_gv)
            ])
            # 关键变量（模板里真引用到的）
            session.add_all([
                BankVariable(project_id=proj.id, name="env_name", value="staging", scope="global",
                             api_id=None, source=SOURCE_MANUAL, description="环境名", created_at=NOW, updated_at=NOW),
                BankVariable(project_id=proj.id, name="base_url", value=f"https://api.{code}.example.com",
                             scope="global", api_id=None, source=SOURCE_MANUAL, created_at=NOW, updated_at=NOW),
                BankVariable(project_id=proj.id, name="api_token", value="tok_" + "x" * 24, scope="global",
                             api_id=None, source=SOURCE_AUTO, description="由操作写回", created_at=NOW, updated_at=NOW),
            ])
            total["gvar"] += n_gv + 3

            # 接口级变量（绑定到具体接口）
            api_ids = (await session.execute(select(Api.id).where(Api.project_id == proj.id))).scalars().all()
            for aid in api_ids[:3]:
                session.add_all([
                    BankVariable(project_id=proj.id, name="user_id", value=str(10000 + aid), scope="interface",
                                 api_id=aid, source=SOURCE_AUTO, description="接口级捕获", created_at=NOW, updated_at=NOW),
                    BankVariable(project_id=proj.id, name="trace_id", value=f"tr-{aid}-abcdef", scope="interface",
                                 api_id=aid, source=SOURCE_MANUAL, created_at=NOW, updated_at=NOW),
                ])
                total["ivar"] += 2

            # 资源库
            for n in range(int(8 * scale)):
                is_img = n % 3 == 0
                session.add(Asset(
                    project_id=proj.id, kind="upload" if is_img else "url",
                    name=f"{code}-资源{n:02d}" + (".png" if is_img else ""),
                    mime="image/png" if is_img else "application/pdf",
                    filename=f"{code}-{n:02d}" + (".png" if is_img else ".pdf"),
                    size_bytes=len(PNG_1PX) if is_img else RNG.randint(1024, 5_000_000),
                    content_b64=PNG_1PX if is_img else None,
                    url=None if is_img else f"https://cdn.example.com/{code}/{n}.pdf",
                    delivery="inline" if is_img else "attachment",
                    width=1 if is_img else None, height=1 if is_img else None,
                    created_by=owner_id, created_at=NOW, updated_at=NOW,
                ))
                total["asset"] += 1

            # 调用日志
            n_log = int(60 * scale)
            logs = []
            for n in range(n_log):
                method, path, _ = API_SEEDS[(i + n) % len(API_SEEDS)]
                status = RNG.choice([200, 200, 200, 200, 404, 500, 400])
                lat = RNG.randint(3, 480)
                logs.append({
                    "project_id": proj.id, "api_id": RNG.choice(list(api_ids)),
                    "example_name": "默认响应", "api_name": f"{method} {path}",
                    "request_method": method, "request_path": path,
                    "request_headers": {"User-Agent": "seed/1.0", "X-Demo": code},
                    "request_query": {"page": str(1 + n % 5)}, "request_body": None,
                    "response_status": status, "response_headers": {"Content-Type": "application/json"},
                    "response_body": json.dumps({"code": 0 if status == 200 else status, "msg": "seed"}, ensure_ascii=False),
                    "latency_ms": lat, "delay_ms": 0, "total_ms": lat,
                    "client_ip": f"10.0.{i}.{n % 250}", "matched_rule": "exact",
                    "steps_detail": None,
                    "created_at": NOW - timedelta(minutes=n * 7),
                })
            await session.execute(insert(RequestLog), logs)
            total["log"] += n_log

            # 审计日志
            n_audit = int(20 * scale)
            audits = []
            for n in range(n_audit):
                action = RNG.choice(["create", "update", "delete", "takeover", "grant"])
                rtype = RNG.choice(["project", "api", "example", "variable", "asset", "operation"])
                audits.append({
                    "project_id": proj.id, "user_id": owner_id, "username": admin.username,
                    "action": action, "resource_type": rtype, "resource_id": 1 + n,
                    "resource_name": f"{code}-{rtype}-{n}", "snapshot_before": None,
                    "snapshot_after": {"note": "seed"}, "created_at": NOW - timedelta(minutes=n * 13),
                })
            await session.execute(insert(AuditLog), audits)
            total["audit"] += n_audit

            await session.commit()

        await engine.dispose()

    print("seed 完成：")
    for k, v in total.items():
        print(f"  {k}: {v}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="开发库全量演示数据种子（幂等，demo- 前缀）")
    p.add_argument("--projects", type=int, default=14, help="项目数（默认 14）")
    p.add_argument("--scale", type=float, default=1.0, help="数据量倍数（日志/变量条数）")
    p.add_argument("--clean", action="store_true", help="只清不建")
    p.add_argument("--into-project", default=None, metavar="CODE",
                   help="把子数据灌进这个既有项目 code（如 grant-demo），不新建 demo-* 项目")
    a = p.parse_args(argv)
    return asyncio.run(run(a.projects, a.scale, a.clean, a.into_project))


if __name__ == "__main__":
    raise SystemExit(main())
