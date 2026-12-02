"""按独立审计结论修用例：换值探针 + 强化断言 + 随机性断言。

审计发现（2026-10-15 独立 subagent，自产数据）：
- 13/30 用例能被「冻结常量模板」骗过（其中 7 条 intent 明确要求取上下文）
- 10 个错误实现能通过断言（uuid 写死、配对错乱、null 字段、顺序打乱…）
"""
import json
from pathlib import Path

V2 = Path('benchmark/cases/v2')

# 随机值类的用例：加两条**同上下文**探针 + distinct —— 常量模板必挂
RANDOM_DISTINCT = {
    "simple-03": ("$.user_id", "user_id 用 uuid（随机）"),
    "complex-03": ("$.total_amount", "total 是 100~999 的随机整数"),
    "multidim-04": ("$.users[0].id", "id 用去横线短 uuid（随机）"),
    "adversarial-05": ("$.records[0].id", "id 短 uuid（随机）"),
    "multidim-03": ("$.query_time", "query_time 是当前毫秒时间戳"),
}


def load(name):
    p = V2 / f"{name}.json"
    return p, json.loads(p.read_text(encoding="utf-8"))


def save(p, d):
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def case_of(d, cid):
    return next(c for c in d["cases"] if c["id"] == cid)


def add_random_distinct(c):
    """同上下文跑两次，断言某字段两次取值不同（常量模板必挂）。"""
    path, why = RANDOM_DISTINCT[c["id"]]
    base = c["probes"][0]
    c["probes"] = [
        {**base, "name": "r1"},
        {**base, "name": "r2"},
    ]
    c.setdefault("cross_probes", []).append(
        {"op": "distinct", "probes": ["r1", "r2"], "path": path})
    c["notes"] += (f" **审计补强（2026-10-15）**：加两条同上下文探针 + distinct "
                   f"断言 `{path}` 两次取值不同——{why}；常量模板会被抓住。")


def add_swap_probe(c, new_ctx, new_expect, why):
    """加一条换值探针：同结构、不同输入值，断言输出跟着变。"""
    base = c["probes"][0]
    c["probes"].append({
        "name": "swap",
        "context": {**(base.get("context") or {}), **new_ctx},
        "expect": new_expect,
    })
    c["notes"] += f" **审计补强（2026-10-15）**：加换值探针——{why}。"


def main():
    # ---- simple-02：回显 orderNo → 换值探针 ----
    p, d = load("simple")
    c = case_of(d, "simple-02")
    add_swap_probe(c, {"body": {"orderNo": "B-999"}},
                   [{"path": "$.order_no", "op": "eq", "value": "B-999"}],
                   "硬编码 'A20260831001' 的实现会被抓住")

    # ---- simple-03：uuid/手机号 强化 + 随机性 ----
    c = case_of(d, "simple-03")
    c["probes"][0]["expect"] = [
        {"path": "$.user_id", "op": "regex", "value": "^[0-9a-f-]{8,}$"},
        {"path": "$.user_name", "op": "regex", "value": "[\\u4e00-\\u9fa5]"},
        {"path": "$.mobile", "op": "regex", "value": "^1\\d{2}-?\\d{3,4}-?\\d{3,4}$"},
    ]
    add_random_distinct(c)

    # ---- simple-04：城市-区号**配对**（lookup_eq）----
    c = case_of(d, "simple-04")
    c["probes"][0]["expect"] += [
        {"path": "$.cities", "op": "lookup_eq", "key_field": "city",
         "key_value": "北京", "value_field": "code", "value": "010"},
        {"path": "$.cities", "op": "lookup_eq", "key_field": "city",
         "key_value": "上海", "value_field": "code", "value": "021"},
        {"path": "$.cities", "op": "lookup_eq", "key_field": "city",
         "key_value": "广州", "value_field": "code", "value": "020"},
    ]
    c["notes"] += (" **审计补强（2026-10-15）**：原断言只断「三个城市 + 三个区号」的集合，"
                   "配对错乱（北京配 020）能通过——加 lookup_eq 断配对。")
    save(p, d)

    # ---- adversarial：回显 user-id 换值 + 100 条字段形态 + 随机性 ----
    p, d = load("adversarial")
    c = case_of(d, "adversarial-06")
    add_swap_probe(c, {"body": {"user-id": "U-1234"}},
                   [{"path": "$.uid", "op": "eq", "value": "U-1234"}],
                   "硬编码 'U-9527' 的实现会被抓住")

    c = case_of(d, "adversarial-05")
    c["probes"][0]["expect"] += [
        {"path": "$.records[0].phone", "op": "regex", "value": "^1\\d{2}-?\\d{3,4}-?\\d{3,4}$"},
        {"path": "$.records[0].email", "op": "regex", "value": "@"},
        {"path": "$.records[0].address", "op": "regex", "value": "[\\u4e00-\\u9fa5]"},
        {"path": "$.records[0].company", "op": "regex", "value": "[\\u4e00-\\u9fa5]"},
        {"path": "$.records[0].name", "op": "regex", "value": "[\\u4e00-\\u9fa5]"},
        {"path": "$.records[0].id", "op": "regex", "value": "^[0-9a-f-]{8,}$"},
    ]
    c["notes"] += (" **审计补强（2026-10-15）**：原断言只断字段 exists，"
                   "8 个字段全是 null 也能通过——补字段形态断言。")
    add_random_distinct(c)
    save(p, d)

    # ---- complex：换值探针 + 形态强化 + 随机性 ----
    p, d = load("complex")
    c = case_of(d, "complex-04")
    add_swap_probe(
        c, {"body": {"departments": [{"name": "财务部", "members": [{"name": "赵六"}]}]}},
        [{"path": "$.departments", "op": "len_eq", "value": 1},
         {"path": "$.departments[0].name", "op": "eq", "value": "财务部"},
         {"path": "$.departments[0].headcount", "op": "eq", "value": 1},
         {"path": "$.departments[0].members[0].name", "op": "eq", "value": "赵六"},
         {"path": "$.departments[0].members[0].emp_id", "op": "regex", "value": "^[0-9a-f-]{6,}$"}],
        "硬编码部门/成员/工号的实现会被抓住")

    c = case_of(d, "complex-02")
    c["probes"][0]["expect"] = [
        {"path": "$.vip_user", "op": "eq", "value": True},
        {"path": "$.orders", "op": "len_eq", "value": 5},
        {"path": "$.orders[0].amount", "op": "between", "min": 10, "max": 500},
        {"path": "$.orders[0].order_id", "op": "regex", "value": "^[0-9a-f-]{8,}$"},
    ]
    c["notes"] += (" **审计补强（2026-10-15）**：order_id 原先只断 type=string，"
                   "写死固定串能通过——改断 uuid 形态。")

    c = case_of(d, "complex-05")
    for pr in c["probes"]:
        for a in pr["expect"]:
            if a.get("path") == "$.pay_time" and a.get("op") == "type":
                a.update({"op": "regex", "value": "^\\d{4}-\\d{2}-\\d{2}T"})
    c["notes"] += (" **审计补强（2026-10-15）**：pay_time 原先只断 type=string，"
                   "写成 'now' 也能通过——改断 ISO 形态。")

    c = case_of(d, "complex-03")
    add_random_distinct(c)
    save(p, d)

    # ---- multidim：换值 + 顺序 + 随机性 ----
    p, d = load("multidim")
    c = case_of(d, "multidim-01")
    c["probes"][0]["expect"] = [
        {"path": "$.username", "op": "eq", "value": "tom123"},
        {"path": "$.email", "op": "eq", "value": "tom123@example.com"},
        {"path": "$.welcome", "op": "regex",
         "value": "^welcome, tom123! mail to tom123@example\\.com$"},
    ]
    add_swap_probe(c, {"body": {"username": "amy", "email": "amy@x.io"}},
                   [{"path": "$.username", "op": "eq", "value": "amy"},
                    {"path": "$.welcome", "op": "regex", "value": "^welcome, amy! mail to amy@x\\.io$"}],
                   "三段拼接顺序打乱、或硬编码原值的实现会被抓住")

    c = case_of(d, "multidim-03")
    for a in c["probes"][0]["expect"]:
        if a.get("path") == "$.verify_code" and a.get("op") == "len_eq":
            a.update({"op": "regex", "value": "^[0-9a-f]{32}$"})
    add_swap_probe(c, {"path": "/orders/ORD-99", "path_params": {"orderId": "ORD-99"}},
                   [{"path": "$.order_id", "op": "eq", "value": "ORD-99"},
                    {"path": "$.verify_code", "op": "regex", "value": "^[0-9a-f]{32}$"}],
                   "硬编码 ORD-77 / 固定 32 位串的实现会被抓住")
    c["notes"] += (" **审计补强（2026-10-15）**：verify_code 原先只断 32 位字符串，"
                   "32 个 x 也能通过——改断 md5 十六进制形态。")
    add_random_distinct(c)
    save(p, d)

    # ---- nested：换值 + 邮箱形态 ----
    p, d = load("nested")
    c = case_of(d, "nested-03")
    add_swap_probe(
        c, {"body": {"items": [{"name": "香蕉", "stock": 0}, {"name": "橙子", "stock": 3}]}},
        [{"path": "$.goods", "op": "len_eq", "value": 2},
         {"path": "$.goods[0].name", "op": "eq", "value": "香蕉"},
         {"path": "$.goods[0].status", "op": "eq", "value": "sold_out"},
         {"path": "$.goods[1].name", "op": "eq", "value": "橙子"},
         {"path": "$.goods[1].status", "op": "eq", "value": "in_stock"}],
        "硬编码 goods 的实现会被抓住")

    c = case_of(d, "nested-07")
    for pr in c["probes"]:
        for a in pr["expect"]:
            if a.get("path") == "$.profile.email":
                a.update({"op": "regex", "value": "^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$"})
    c["notes"] += (" **审计补强（2026-10-15）**：email 原先只断含 '@'，'a@b' 也能通过——"
                   "改断正常邮箱形态。")
    save(p, d)
    print("用例补强完成")


if __name__ == "__main__":
    main()
