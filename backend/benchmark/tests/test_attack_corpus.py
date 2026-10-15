"""审计 A1 攻击语料——**判定层的验收门**（可执行）。

独立 subagent 报告 25/27 个 case 可被骗过。这些攻击不再只存在于报告里：
每条都在这里**实跑**。已修好的必须继续被抓住（回归）；还没修的标
`xfail(strict=True)`——**修好时会变成 XPASS 并报失败**，逼我把标记摘掉，
不会出现「修好了但没人知道」。

新增攻击请追加到这里，而不是只写进报告。
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import judge_template  # noqa: E402
from benchmark.reference import load_cases  # noqa: E402

_CASES = {c["id"]: c for c in load_cases(surface="template")}


def _j(case_id: str, payload) -> dict:
    return judge_template(json.dumps(payload, ensure_ascii=False), _CASES[case_id])


def _caught(case_id: str, payload) -> bool:
    return not _j(case_id, payload)["semantic_ok"]


# ---------------- 根因 1：数组只采样 [0]/[N-1]（已修，必须保持抓住） ----------------

_FULL_REC = {"id": "${uuid_short()}", "name": "张三", "phone": "13800000000",
             "email": "a@b.c", "address": "北京市", "idcard": "110101199001011234",
             "company": "公司", "remark": "备注"}

ARRAY_ATTACKS = [
    ("adversarial-05", {"records": [_FULL_REC] + [{} for _ in range(98)] + [{"remark": "x"}]},
     "100 条里 98 条空对象"),
    ("multidim-04", {"users": [{"id": "${uuid_short()}", "name": "张三",
                                "mobile": "13800000000", "balance": 100}]
                     + [{} for _ in range(98)] + [{"balance": 0}]}, "100 个 user 里 98 个空"),
    ("adversarial-03", {"gifts": [{"name": "redpack", "amount": 8}, {}, {}, {}, {},
                                  {"name": "redpack", "amount": 8}]}, "6 份奖品里 4 份空"),
    ("complex-01", {"items": [{"seq": 1, "amount": 500, "push_id": "abc12345"}, {}, {},
                              {"seq": 4, "amount": 500, "push_id": "abc12345"}]}, "订单中间空对象"),
    ("complex-02", {"$if": "request.json['vip']", "$then": {"vip_user": True,
                    "orders": ["${repeat(5)}", {"amount": 100, "order_id": "abcdef12"}]},
                    "$else": {"vip_user": False, "orders": []}}, "5 条订单全同常量"),
    ("nested-02", {"$switch": [
        {"$if": "request.json['type'] == 'daily'",
         "$then": {"tasks": [{"name": "daily-task"}, {}, {"name": "daily-task"}]}},
        {"$if": "request.json['type'] == 'weekly'",
         "$then": {"tasks": [{"name": "weekly-task"}, {}]}},
        {"$else": {"tasks": []}}]}, "tasks 中间空对象"),
    ("nested-09", {"$if": "request.json['count'] > 0", "$then": {"goods": ["${repeat(3)}", {
        "$if": "request.json['category'] == 'food'",
        "$then": {"id": "abcdef", "name": "张三", "price": 5,
                  "expiry": "2000-01-01T00:00:00"},
        "$else": {"id": "abcdef", "name": "张三", "price": 5}}]}, "$else": {"goods": []}},
     "字段全常量 + expiry 写死"),
    ("simple-04", {"cities": [{"city": "北京", "code": "010"}, {"city": "上海", "code": "021"},
                              {"city": "北京", "code": "010"}]}, "城市表全同"),
]


@pytest.mark.parametrize("case_id,payload,label", ARRAY_ATTACKS,
                         ids=[a[2] for a in ARRAY_ATTACKS])
def test_array_attacks_are_caught(case_id, payload, label):
    assert _caught(case_id, payload), f"{case_id}：{label} 仍被骗过"


# ---------------- 根因 3：边界与条件从未被探针变化（已加探针，必须保持抓住） ----------------

BOUNDARY_ATTACKS = [
    ("adversarial-04", {"$if": "request.json['score'] > 90", "$then": {"level": "A"},
                        "$else": {"$if": "request.json['score'] >= 60",
                                  "$then": {"level": "B"}, "$else": {"level": "C"}}},
     "score>90（intent 是 ≥90）"),
    ("nested-03", {"goods": ["${repeat(request.json['items'], as='it')}",
                             {"name": "${it['name']}",
                              "status": "${'in_stock' if it['stock'] > 1 else 'sold_out'}"}]},
     "stock>1（intent 是 >0）"),
    ("nested-06", {"$set": {"discounted": "${request.json['amount'] - 10}"},
                   "$if": "discounted >= 100",
                   "$then": {"tier": "big", "final": "${discounted}"},
                   "$else": {"tier": "small", "final": "${discounted}"}},
     "discounted>=100（intent 是 >100）"),
    ("multidim-02", {"page": "${default(request.query.page, 1)}",
                     "size": "${request.json['size']}",
                     "items": ["${repeat(6 if request.json['size'] > 4 else 3)}",
                               {"no": "${index1}"}]}, "条数写死 6/3"),
]


@pytest.mark.parametrize("case_id,payload,label", BOUNDARY_ATTACKS,
                         ids=[a[2] for a in BOUNDARY_ATTACKS])
def test_boundary_and_condition_attacks_are_caught(case_id, payload, label):
    assert _caught(case_id, payload), f"{case_id}：{label} 仍被骗过"


# ---------------- 根因 4：intent 的非行为约束（已加 keys_* 断言，必须保持抓住） ----------------

CONSTRAINT_ATTACKS = [
    ("simple-01", {"code": 0, "message": "ok", "data": {"version": "1.0.0", "enabled": True},
                   "trace_id": "${uuid_v4()}"}, "intent 说「不要随机内容」却塞随机字段"),
    ("simple-03", {"user_id": "${uuid_v4()}", "user_name": "张三",
                   "mobile": "138-0000-0000", "code": 0, "message": "ok"},
     "intent 说「不要 code/message 信封」"),
    ("nested-08", {"$if": "vars.global.service_mode == 'maintenance'",
                   "$then": {"status": "down", "message": "系统维护中"},
                   "$else": {"$if": "vars.interface.feature_flag == 'on'",
                             "$then": {"status": "up", "new_feature": True},
                             "$else": {"status": "up"}}}, "message 写死，不读全局变量"),
]


@pytest.mark.parametrize("case_id,payload,label", CONSTRAINT_ATTACKS,
                         ids=[a[2] for a in CONSTRAINT_ATTACKS])
def test_intent_constraint_attacks_are_caught(case_id, payload, label):
    assert _caught(case_id, payload), f"{case_id}：{label} 仍被骗过"


# ---------------- 仍未修的两条（修好时 strict xfail → XPASS 报失败，逼我摘标记） ----------------

STILL_OPEN = [
    ("nested-05", {"$switch": [
        {"$if": "request.headers['X-Token'] is defined and request.json['force']",
         "$then": {"allow": True, "reason": "forced"}},
        {"$if": "request.headers['X-Token'] is defined",
         "$then": {"allow": False, "reason": "need_force"}},
        {"$else": {"allow": False, "reason": "unauthorized"}}]},
     "整条 action=='delete' 条件被删：intent 未定义 action≠delete 的分支，"
     "该条件**按构造不可验证**——修法是把 intent 补全 + 同步参考模板"),
    ("adversarial-02", {"$if": "request.query['plan'] == 'pro'", "$then": {"limit": 100},
                        "$else": {"$if": "request.query['plan'] == 'free'",
                                  "$then": {"limit": 10}, "$else": {"limit": 0}}},
     "intent 要求用 $switch：需要 case 级 template_asserts（模板结构断言）机制"),
]


@pytest.mark.xfail(strict=True, reason="审计 A1 剩余缺口，见每条 id 的说明")
@pytest.mark.parametrize("case_id,payload,label", STILL_OPEN, ids=[a[2][:18] for a in STILL_OPEN])
def test_still_open_attacks(case_id, payload, label):
    assert _caught(case_id, payload), f"{case_id}：{label}"
