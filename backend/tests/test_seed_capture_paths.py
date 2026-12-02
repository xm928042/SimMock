"""演示数据的捕获规则必须**真的能命中** http_request 的结果形状（2026-10-14 二期门 P1-1）。

## 为什么需要这条守卫

`scripts/seed_dev_dataset.py` 原先写的路径是 `$.args.p` / `$.headers.Host` / `$.url`
—— 那是 httpbin **响应正文**里的字段，而 http_request 的结果形状是
`{status, headers, body, truncated}`（`step_runner.run_http_request` 的返回）。
少了 `body.` 这一层，三条规则**全部零命中**：演示操作跑成功（HTTP 200）却一个变量
都捕不到，四路径的「已写入」反馈**永不出现**。

后果不只是"演示不好看"：二期验收门的前提是"用 grant-demo 的演示数据做真机验收"，
而种子数据自己就是坏的 —— 这个前提**根本不成立**。P1-1 就是这么溜过一期、二期的
所有门禁的：没有任何东西跑过种子的捕获规则。

手册 :973 明写这个约定："正文里的 `$.data.token` 写进变量行是 `$.body.data.token`"。

## 判别力自证

把 `HTTP_DEMO_CAPTURE_RULES` 里任一 `path` 的 `body.` 去掉 → 本条红。
（这正是 P1-1 的原始形态，实测三条全零命中。）
"""

from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from unittest.mock import patch
from pathlib import Path

import pytest

from app.services.step_runner import capture_values

ROOT = Path(__file__).resolve().parents[1]


def _load_seed_module():
    """按文件路径加载种子脚本；注入本地开发库 URL 仅用于过顶层硬护栏。"""
    path = ROOT / "scripts" / "seed_dev_dataset.py"
    spec = spec_from_file_location("_seed_dev_dataset_under_test", path)
    assert spec and spec.loader, f"无法加载 {path}"
    mod = module_from_spec(spec)
    env = {"SIMMOCK_DB_URL": "mysql+aiomysql://u:p@127.0.0.1:13306/simmock"}
    with patch.dict("os.environ", env, clear=True):
        spec.loader.exec_module(mod)
    return mod


# httpbin.org/get 的真实响应形状，**外面套一层 run_http_request 的包装**
# （`{status, headers, body, truncated}`）—— 这层包装正是 P1-1 漏掉的东西。
HTTPBIN_GET_WRAPPED = {
    "status": 200,
    "headers": {"Content-Type": "application/json"},
    "body": {
        "args": {"p": "demo-alpha"},
        "headers": {"Host": "httpbin.org", "User-Agent": "curl/8"},
        "url": "https://httpbin.org/get?p=demo-alpha",
    },
    "truncated": False,
}


def test_demo_capture_rules_all_hit_wrapped_http_result():
    """三条演示捕获规则对**包装后**的结果必须全部命中。"""
    mod = _load_seed_module()
    rules = mod.HTTP_DEMO_CAPTURE_RULES
    assert rules, "演示捕获规则为空"

    got = capture_values(HTTPBIN_GET_WRAPPED, rules)
    missed = [name for name, value in got.items() if value is None]
    assert not missed, (
        f"演示捕获规则零命中：{missed}（拿到 {got}）。"
        "http_request 的结果形状是 {status, headers, body, truncated} —— "
        "正文里的字段必须写成 `$.body.<字段>`（手册 :973 的约定）"
    )
    # 顺带钉住"命中不等于对"：值要来自**正文**，不是外层包装。
    assert got["user_id"] == "demo-alpha", got
    assert got["trace_id"] == "https://httpbin.org/get?p=demo-alpha", got


@pytest.mark.parametrize("rule_index", [0, 1, 2])
def test_each_demo_rule_is_guarded_individually(rule_index: int):
    """逐条钉：任一条去掉 `body.` 都要被上面那条抓到（防止"两条碰巧命中"掩盖一条）。"""
    mod = _load_seed_module()
    name = mod.HTTP_DEMO_CAPTURE_RULES[rule_index]["var"]
    # 基线自证：种子规则本身若已经零命中（P1-1 的形态），下面的 replace 就是个 no-op，
    # 断言会**空转通过** —— 先把这件事喊出来，别让这条用例在坏世界里假装绿。
    assert capture_values(HTTPBIN_GET_WRAPPED, mod.HTTP_DEMO_CAPTURE_RULES)[name] is not None, (
        f"基线规则 {name} 自己就零命中（种子数据是坏的）—— 本用例没有判别力，"
        "先修 HTTP_DEMO_CAPTURE_RULES"
    )

    broken = [dict(r) for r in mod.HTTP_DEMO_CAPTURE_RULES]
    broken[rule_index]["path"] = broken[rule_index]["path"].replace("$.body.", "$.", 1)
    assert broken[rule_index]["path"] != mod.HTTP_DEMO_CAPTURE_RULES[rule_index]["path"], (
        f"规则 {name} 的 path 里没有 `$.body.` 前缀，本用例无从变异"
    )

    got = capture_values(HTTPBIN_GET_WRAPPED, broken)
    assert got[name] is None, (
        f"第 {rule_index} 条（{name}）去掉 body. 之后仍然命中 —— "
        "说明它在读外层包装而不是响应正文，这条规则的意图是错的"
    )
