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
    # 修法不是加断言，而是**把 intent 补全**：原 intent 没定义 action≠delete 的分支，
    # 所以那个条件按构造不可验证。补全后参考模板本来就实现了（unsupported_action）。
    ("nested-05", {"$switch": [
        {"$if": "request.headers['X-Token'] is defined and request.json['force']",
         "$then": {"allow": True, "reason": "forced"}},
        {"$if": "request.headers['X-Token'] is defined",
         "$then": {"allow": False, "reason": "need_force"}},
        {"$else": {"allow": False, "reason": "unauthorized"}}]},
     "整条 action=='delete' 条件被删"),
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
    # 修法是 case 级 template_asserts：`$if` 链能产生完全相同的输出，
    # 行为判定看不见「用了哪个指令」。
    ("adversarial-02", {"$if": "request.query['plan'] == 'pro'", "$then": {"limit": 100},
                        "$else": {"$if": "request.query['plan'] == 'free'",
                                  "$then": {"limit": 10}, "$else": {"limit": 0}}},
     "intent 要求 $switch，却用 $if 链"),
    # 第二轮审计的洞：裸子串匹配 → 一个死字符串就绕过（**我上一轮新加的 op 自己的洞**）
    ("adversarial-02",
     {"limit": "${100 if request.query['plan'] == 'pro' else (10 if request.query['plan'] == 'free' else 0)}",
      "note": "$switch"},
     "$switch 只作为死字符串出现，模板根本没用它"),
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




# ============================================================================
# 第二轮独立对抗审计（2026-10-15）—— **全部实测复现，全部仍被骗**
#
# 🔴 最重要的一课：上一轮我拿**自己**的语料宣布「17/17 全部封堵」，
# 那是**自我确认**——语料是从第一轮审计的攻击里来的，修完那些就「全绿」了。
# 换一个独立审计员、换一批**不同**的攻击，29 条里骗过 28 条。
#
# 所以：验收门必须**每轮由外部刷新**，不能只是把老语料重跑一遍。
# 下面每条都是我自己跑出来的（不是转述审计报告）。
#
# ⚠️ 一条重要的认知（修这批时踩到）：**「按探针值查表」这类攻击，
# 单靠断言抓不到**。查表模板把每个**已采样**的输入映射到正确输出，
# 在已采样的输入上它与正确实现**不可区分**——`eq_request` 也抓不到
# （我一开始以为能，实测不能）。
# 唯一解法是**探针多样性**：加一个取值前所未见的探针，查表只能返回兜底常量。
# 所以「回显/拼接」类用例必须保证该字段有 ≥3 个互不相同的取值。
# ============================================================================

ROUND2_ATTACKS = [
    # 根因 2：探针上下文太少 → 「按探针值查表」冒充实现
    ("simple-02", {"order_no": "${'A20260831001' if request.json['orderNo'] == 'A20260831001' else 'B-999'}"},
     "查表冒充原样回显"),
    ("adversarial-06", {"uid": "${'U-9527' if request.json['user-id'] == 'U-9527' else 'U-1234'}"},
     "查表冒充回显"),
    ("multidim-01", {"username": "${request.json.username}", "email": "${request.json.email}",
                     "welcome": "${'welcome, tom123! mail to tom123@example.com' if request.json.username == 'tom123' else 'welcome, amy! mail to amy@x.io'}"},
     "welcome 硬编码两条，毫无拼接"),
    # 根因 3：随机/当前时间类要求只被正则/类型断言覆盖 → 常量占位即通过
    ("multidim-04", {"users": ["${repeat(100)}", {"id": "${uuid_short()}", "name": "张三",
                                                  "mobile": "13800000000", "balance": 0}]},
     "100 条只有 id 不同"),
    ("multidim-03", {"order_id": "${path_params.orderId}", "query_time": 0,
                     "verify_code": "00000000000000000000000000000000"},
     "时间戳写死 0 / md5 写死 32 个 0"),
    ("simple-03", {"user_id": "${uuid_v4()}", "user_name": "张三", "mobile": "13800000000"},
     "姓名/手机号写死常量"),
    ("complex-04", {"departments": ["${repeat(request.json.departments, as='dept')}",
        {"name": "${dept.name}", "headcount": "${len(dept.members)}",
         "members": ["${repeat(dept.members, as='m')}",
                     {"$if": "index == 0", "$then": {"name": "${m.name}", "emp_id": "${uuid_short()}"},
                      "$else": {"name": "${m.name}"}}]}]},
     "只有每部门第一个成员有工号"),
    # 根因 5：keys_* 只看顶层 → 嵌套里塞字段不设防（顶层部分已修，嵌套仍开着）
    ("simple-01", {"code": 0, "message": "ok",
                   "data": {"version": "1.0.0", "enabled": True, "trace": "${uuid_v4()}"}},
     "顶层合规、嵌套塞随机字段（keys_* 仍只看顶层）"),
]


@pytest.mark.parametrize("case_id,payload,label", ROUND2_ATTACKS,
                         ids=[f"r2-{a[2][:16]}" for a in ROUND2_ATTACKS])
def test_round2_attacks_are_caught(case_id, payload, label):
    assert _caught(case_id, payload), f"{case_id}：{label} 仍被骗过"


# 根因 6（已修）：intent 明说 $set 的用例补上 template_asserts
SET_CASES = [
    ("nested-06", {"$switch": [
        {"$if": "request.json.amount - 10 > 100",
         "$then": {"tier": "big", "final": "${request.json.amount - 10}"}},
        {"$else": {"tier": "small", "final": "${request.json.amount - 10}"}}]},
     "完全不用 $set，虽然 intent 明说了"),
    ("complex-03", {"total_amount": "${random_int(100, 999)}",
                    "payable_amount": "${random_int(100, 999)}",
                    "fee": "${random_int(100, 999) + 10}"},
     "不用 $set"),
    ("nested-09", {"goods": {"$switch": [
        {"$if": "request.json.count > 0", "$then": ["${repeat(3)}",
         {"id": "${uuid_short()}", "name": "${faker_zh.name()}", "price": "${random_int(1, 999)}"}]},
        {"$else": []}]}}, "不用 $set"),
]


@pytest.mark.parametrize("case_id,payload,label", SET_CASES, ids=[a[2] for a in SET_CASES])
def test_set_cases_require_the_set_directive(case_id, payload, label):
    assert _caught(case_id, payload), f"{case_id}：{label} 仍被骗过"


# 第二轮审计中**已修**的（exact_items 一次修掉一类：元素多带字段）
EXACT_FIXED = [
    ("nested-02", {"tasks": {"$switch": [
        {"$if": "default(request.json.type, '') == 'daily'",
         "$then": ["${repeat(3)}", {"name": "daily-task"}]},
        {"$if": "default(request.json.type, '') == 'weekly'",
         "$then": ["${repeat(2)}", {"$if": "index == 0", "$then": {"name": "weekly-task"},
                                    "$else": {}}]},
        {"$else": []}]}}, "weekly 分支第 2 条是空对象"),
    ("simple-04", {"cities": [{"city": "北京", "code": "010", "junk": 1},
                              {"city": "上海", "code": "021", "junk": 2},
                              {"city": "广州", "code": "020", "junk": 3}]},
     "每个元素多带 junk"),
    ("adversarial-03", {"gifts": ["${repeat(6)}",
                                  {"name": "redpack", "amount": 8, "junk": "!!!"}]},
     "每份奖品多带 junk"),
    ("nested-03", {"goods": ["${repeat(request.json['items'], as='it')}",
                             {"name": "${it.name}",
                              "status": "${'in_stock' if it.stock > 0 else 'sold_out'}",
                              "junk": 1}]}, "每条 goods 多带 junk"),
    ("nested-05", {"$switch": [
        {"$if": "request.headers['X-Token'] is defined and request.json['force']",
         "$then": {"allow": True, "reason": "forced", "junk": 1}},
        {"$if": "request.headers['X-Token'] is defined and default(request.query.action, '') == 'delete'",
         "$then": {"allow": False, "reason": "need_force", "junk": 1}},
        {"$else": {"allow": False, "reason": "unsupported_action", "junk": 1}}]},
     "每个分支多带 junk"),
]


@pytest.mark.parametrize("case_id,payload,label", EXACT_FIXED, ids=[f"ex-{a[2][:14]}" for a in EXACT_FIXED])
def test_exact_items_family_is_caught(case_id, payload, label):
    assert _caught(case_id, payload), f"{case_id}：{label} 仍被骗过"


# ============================================================================
# 第三/四轮独立审计（2026-10-15，两个不同威胁模型）
#
# - 一个用**对抗**威胁模型：死分支满足结构要求、null 占位、换值缺失
# - 一个用**现实**威胁模型：扮演中等模型，写「最自然的错误实现」
#   后者给出了最有用的数字：**漏判率 11%（4/36，三次重跑稳定）**
#
# 现实威胁模型的结论必须记住：**基准分数是需求满足率的「上界」**，
# 它对「漏条件/差一边界/字段名错/层级错/回显写成常量」可靠，
# 但在「数值子类型精度」和「只用 exists 覆盖的字段」上系统性失明。
# ============================================================================

def _dead_switch_template() -> str:
    """`$switch` 放在 `$if "False"` 的死分支里——AST 有它，但永不求值。

    分步构造而不是写一个大字面量：手写这种嵌套花括号我已经数错两次。
    """
    switch = {"$switch": [{"$if": "True", "$then": {"limit": 1}},
                          {"$else": {"limit": 2}}]}
    dead = {"$if": "False", "$then": switch, "$else": {"limit": 0}}
    pro = {"$if": "request.query.plan == 'pro'", "$then": {"limit": 100}, "$else": dead}
    free = {"$if": "request.query.plan == 'free'", "$then": {"limit": 10}, "$else": pro}
    return json.dumps(free, ensure_ascii=False)


_DEAD_SWITCH_TPL = _dead_switch_template()

ROUND3_ATTACKS = [
    # 现实威胁模型：数值子类型（占其漏判的一半）
    ("complex-02", {"$if": "request.json.vip", "$then": {"vip_user": True, "orders": [
        "${repeat(5)}", {"amount": "${random_int(10,500)}", "order_id": "${uuid_v4()}"}]},
        "$else": {"vip_user": False, "orders": []}},
     "amount 用 random_int（intent 要「随机小数」）"),
    ("multidim-04", {"users": ["${repeat(100)}", {"id": "${uuid_v4()}", "name": "${faker.name()}",
        "mobile": "${faker.mobile()}", "balance": "${random_float(0,10000,2)}"}]},
     "id 用带横线 uuid_v4（intent 要「去横线短 uuid」）"),
    ("complex-01", {"items": ["${repeat(range(4), as='i')}",
        {"$if": "request.query.channel == 'app'",
         "$then": {"seq": "${i + 1}", "amount": 500, "push_id": "${random_str(6)}"},
         "$else": {"seq": "${i + 1}", "amount": 500}}]},
     "amount 写死 500（intent 要「1 到 999 的随机整数」）"),
    # 现实威胁模型：只用 exists 覆盖的字段填常量 / null
    ("adversarial-05", {"records": ["${repeat(100)}", {"id": "${uuid_short()}",
        "name": "${faker.name()}", "phone": "13800138000", "email": "${faker.email()}",
        "address": "${faker.address()}", "idcard": "110101199001011234",
        "company": "${faker.company()}", "remark": "${faker.text()}"}]},
     "phone/idcard 写成固定值（intent 要随机）"),
    ("adversarial-05", {"records": ["${repeat(100)}", {"id": "${uuid_short()}",
        "name": "${faker.name()}", "phone": "${faker.phone()}", "email": "${faker.email()}",
        "address": "${faker.address()}", "idcard": None,
        "company": "${faker.company()}", "remark": None}]},
     "必填字段填 null（`exists` 把 null 当存在）"),
    # 对抗威胁模型：当前时间只用 type/宽松 regex 断
    ("multidim-03", {"order_id": "${path_params.orderId}", "query_time": 1000000000001,
                     "verify_code": "${md5(path_params.orderId)}"},
     "query_time 写死 2001 年（intent 要「当前毫秒时间戳」）"),
    ("complex-05", {"$switch": [
        {"$if": "request.json['status'] == 'paid'", "$then": {
            "$if": "request.json['invoice'] == True",
            "$then": {"channel": "wx", "pay_time": "2019-01-01T00:00:00",
                      "invoice": {"url": "https://example.com/i.pdf"}},
            "$else": {"channel": "wx", "pay_time": "2019-01-01T00:00:00"}}},
        {"$if": "request.json['status'] == 'pending'",
         "$then": {"pay_time": None, "reason": "awaiting"}},
        {"$else": {"reason": "cancelled"}}]},
     "pay_time 写死 2019（intent 要「当前 ISO 时间」）"),
    # 对抗威胁模型：换值缺失 → eq_request 形同虚设
    ("nested-10", {"$if": "'keyword' in request.query", "$then": {
        "$if": "'sort' in request.query and request.query['sort'] == 'price'",
        "$then": {"keyword": "phone", "sorted_by": "price"}, "$else": {"keyword": "phone"}},
        "$else": {"keyword": "all"}},
     "keyword 写死 phone（两个探针都传 phone，eq_request 恒真）"),
    # 对抗威胁模型：死分支满足结构要求（用 json.dumps 构造，避免手写花括号出错）
    ("adversarial-02", _DEAD_SWITCH_TPL,
     "$switch 只在 `$if \"False\"` 的死分支里（AST 有、永不求值）"),
]


@pytest.mark.parametrize("case_id,payload,label", ROUND3_ATTACKS,
                         ids=[f"r3-{a[2][:18]}" for a in ROUND3_ATTACKS])
def test_round3_attacks_are_caught(case_id, payload, label):
    assert _caught(case_id, payload), f"{case_id}：{label} 仍被骗过"


# ============================================================================
# 第五轮独立审计（2026-10-15）—— 两条最有价值的结论
#
# 1. **探针没覆盖的条件 = 不存在的条件**（nested-10 的 sort≠price、
#    complex-01 的 count≠4 都属此类）。判定是纯机械的「探针枚举」，
#    intent 文本从不参与判定——任何没被「为假」探针踩过的分支，
#    实现都可以写死或写反。
# 2. **形态断言（regex/type/between/num_kind）远比 intent 松**：
#    `^[0-9a-f-]{6,}$` 允许横线、无长度上界、`between` 不查小数位数。
#    「去横线短 uuid / 两位小数」这些修饰词全部落空。
#
# 另一条同轮的重要发现（参考模板审计）：**4 个参考模板本身不满足 intent**
# ——对可选字段直接 `request.json.X == v`，而平台对未定义变量 fail-closed，
# 于是「否则」分支在字段缺失时根本执行不到、整份响应渲染失败。
# **地面真值错了，围绕它加固的断言就都是错的**。已修参考 + 补「字段缺失」探针。
# ============================================================================

ROUND5_ATTACKS = [
    ("nested-10", {"$if": "default(request.query.sort, '') != ''",
                   "$then": {"keyword": "${default(request.query.keyword, 'all')}",
                             "sorted_by": "${request.query.sort}"},
                   "$else": {"keyword": "${default(request.query.keyword, 'all')}"}},
     "sort 存在就给 sorted_by（intent 要求只在 =price 时给）"),
    ("complex-01", {"items": ["${repeat(4)}",
        {"$if": "default(request.query.channel, '') == 'app'",
         "$then": {"seq": "${index1}", "amount": "${random_int(1,999)}",
                   "push_id": "${uuid_short()}"},
         "$else": {"seq": "${index1}", "amount": "${random_int(1,999)}"}}]},
     "条数硬编码 4（intent 说「听 query 的 count」）"),
    ("complex-04", {"departments": ["${repeat(request.json.departments, as='d')}",
        {"name": "${d.name}", "headcount": "${len(d.members)}",
         "members": ["${repeat(d.members, as='m')}",
                     {"name": "${m.name}", "emp_id": "${uuid_v4()}"}]}]},
     "emp_id 用带横线 uuid_v4（intent 要「去横线短 uuid」）"),
    ("multidim-04", {"users": ["${repeat(100)}", {"id": "${uuid_short()}",
        "name": "${faker.name()}", "mobile": "${faker.mobile()}",
        "balance": "${random_float(0, 10000, 6)}"}]},
     "balance 六位小数（intent 要「两位小数」）"),
    ("simple-03", {"user_id": "${random_str(36,'0123456789abcdef')}",
                   "user_name": "${faker.name()}", "mobile": "${faker.mobile()}"},
     "user_id 用 36 位随机 hex（intent 要 uuid）"),
    ("multidim-03", {"order_id": "${path_params.orderId}", "query_time": "${now_ms()}",
                     "verify_code": "${random_str(32, '0123456789abcdef')}"},
     "verify_code 随机 hex 冒充 md5(orderId)（distinct 被随机恰好满足）"),
    ("adversarial-05", {"records": ["${repeat(100)}", {"id": "${uuid_short()}",
        "name": "张三", "phone": "${faker.phone()}", "email": "${faker.email()}",
        "address": "北京市", "idcard": "${faker.ssn()}", "company": "某公司",
        "remark": "备注"}]},
     "name/address/company/remark 全写常量（intent 要随机）"),
]


@pytest.mark.parametrize("case_id,payload,label", ROUND5_ATTACKS,
                         ids=[f"r5-{a[2][:18]}" for a in ROUND5_ATTACKS])
def test_round5_attacks_are_caught(case_id, payload, label):
    assert _caught(case_id, payload), f"{case_id}：{label} 仍被骗过"


# 参考模板的「可选字段缺失」探针（第五轮审计：4 个参考模板在这里渲染失败）
def test_reference_templates_survive_missing_optional_fields():
    """intent 说「不是 X 时…」，那么**字段缺失**就属于那个分支——
    模板必须用 `default()`，不能直接 `request.json.X == v`（未定义变量会 fail-closed）。"""
    from benchmark.reference import BENCH_FAKER_LOCALE, load_reference
    from benchmark.judge import render_probe

    probes = {
        "complex-05": {"method": "POST", "path": "/pay", "body": {"status": "paid"}},
        "complex-02": {"method": "POST", "path": "/user", "body": {}},
        "complex-01": {"method": "GET", "path": "/orders", "query": {"count": "2"}},
        "nested-07": {"method": "POST", "path": "/profile", "body": {}},
    }
    failures = []
    for cid, ctx in probes.items():
        ref = load_reference(cid)
        tmpl = ref if isinstance(ref, str) else ref.get("template")
        ok, _, err = render_probe(tmpl, _CASES[cid].get("mode", "json"), ctx, None,
                                  faker_locale=BENCH_FAKER_LOCALE)
        if not ok:
            failures.append((cid, str(err)[:70]))
    assert not failures, f"参考模板在可选字段缺失时渲染失败：{failures}"
