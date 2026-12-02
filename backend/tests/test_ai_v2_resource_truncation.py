"""资源清单裁剪：apis 不得只留前半段（GPT 审计 P1，E2E 重复建接口）。

E2E 实测：18 个接口 2629 字符被预算 shrinker 砍半为前 9 个，模型按可见编号
继续创建出已存在的 POST /random/010。这里钉住：
- 第一刀只丢非识别字段，18 个 id/method/path 全部保留；
- 仍超限时退化为「总数 + id 区间」并标 truncated；
- truncated 时 planner system 末尾出现处置规则；正常请求不多付 token。
"""

from __future__ import annotations

import json

from app.services.ai_assistant.v2.planner import (
    _TRUNCATED_GUIDANCE,
    _shrink_apis,
    _shrink_resource_lists,
    build_planner_messages,
)
from app.services.ai_assistant.v2.registry import ToolRegistry


def _resources(count: int = 18) -> dict:
    return {
        "project": {"id": 82, "version": "t:2026|demo"},
        "datasources": [], "variables": [], "assets": [],
        "apis": [
            {
                "id": index,
                "method": "POST",
                "path": f"/random/{index:03d}",
                # 长名字 + 版本/示例数：真实 E2E 里撑爆 2000 字符阈值的就是它们。
                "name": "订单查询接口" * 30,
                "version": "t:2026-11-20T10:00:00Z|POST /x",
                "example_count": 3,
            }
            for index in range(1, count + 1)
        ],
    }


def _planner_body(messages) -> dict:
    return json.loads(messages[-1]["content"].split("\n", 1)[1])


class _OversizedRegistry:
    """让基础 prompt 自身超 8000，强制触发资源 shrinker。"""

    def model_manifest(self, **_kwargs):
        return [
            {
                "name": f"api.tool_{index}",
                "description": "network contract detail " * 8,
                "action": "read",
                "requires_project": True,
                "approval": "per_step",
                "side_effects": [],
                "input_schema": {"type": "object", "properties": {}},
            }
            for index in range(800)
        ]


def test_shrink_apis_keeps_every_id_method_path():
    resources = _resources()
    assert len(json.dumps(resources["apis"], ensure_ascii=False)) >= 2000

    assert _shrink_resource_lists(resources) is True
    apis = resources["apis"]
    assert len(apis) == 18
    assert [entry["id"] for entry in apis] == list(range(1, 19))
    assert [entry["path"] for entry in apis] == [
        f"/random/{index:03d}" for index in range(1, 19)
    ]
    assert all(set(entry) == {"id", "method", "path"} for entry in apis)
    assert resources["truncated"] is True
    assert resources["truncated_kinds"] == ["apis"]


def test_shrink_apis_second_stage_is_total_plus_ranges():
    resources = _resources()
    _shrink_resource_lists(resources)
    assert _shrink_resource_lists(resources) is True
    apis = resources["apis"]
    assert len(apis) == 1
    assert apis[0]["total"] == 18
    assert apis[0]["id_ranges"] == "1-18"
    assert resources["truncated"] is True
    assert resources["truncated_kinds"] == ["apis"]


def test_shrink_apis_ranges_handle_gaps():
    resources = {
        "apis": [
            {"id": value, "method": "GET", "path": f"/g{value}", "name": "x"}
            for value in (1, 2, 3, 10, 12, 13)
        ],
    }
    # 直接调用第二段（第一次已经是紧凑形态时不会命中阈值，这里手动构造）。
    resources["apis"] = [
        {"id": entry["id"], "method": entry["method"], "path": entry["path"]}
        for entry in resources["apis"]
    ]
    assert _shrink_apis(resources, allow_summary=True) is True
    assert resources["apis"][0]["id_ranges"] == "1-3,10,12-13"


def test_planner_system_rule_only_when_truncated():
    registry = ToolRegistry().freeze()
    truncated = build_planner_messages(
        request="增加一个接口", context={}, registry=registry,
        resources=_resources(count=2) | {"truncated": True},
    )
    assert _TRUNCATED_GUIDANCE in truncated[0]["content"]
    assert "truncated_kinds" in _TRUNCATED_GUIDANCE
    clean = build_planner_messages(
        request="增加一个接口", context={}, registry=registry,
        resources=_resources(count=2),
    )
    assert _TRUNCATED_GUIDANCE not in clean[0]["content"]


def test_shrink_generic_list_marks_its_kind():
    resources = {
        "assets": [
            {"id": index, "name": "x" * 200} for index in range(30)
        ],
    }
    assert _shrink_resource_lists(resources) is True
    assert resources["truncated"] is True
    assert resources["truncated_kinds"] == ["assets"]


def test_budget_shrink_keeps_all_paths_or_total_ranges():
    """E2E 形态：基础 prompt 超预算 + 18 个长名接口。

    预算余量决定停在第一刀（紧凑清单，全部 method/path 可见）还是第二刀
    （总数 + id 区间）；两种形态都不得让模型以为清单完整，且必须有规则。
    """
    messages = build_planner_messages(
        request="再创建 100 个接口",
        context={},
        registry=_OversizedRegistry(),
        resources=_resources(),
    )
    body = _planner_body(messages)
    resources_body = body["page_context"]["project_resources"]
    apis = resources_body["apis"]
    if len(apis) == 18:
        assert {entry["path"] for entry in apis} == {
            f"/random/{index:03d}" for index in range(1, 19)
        }
        assert all(set(entry) == {"id", "method", "path"} for entry in apis)
    else:
        assert len(apis) == 1
        assert apis[0]["total"] == 18
        assert apis[0]["id_ranges"] == "1-18"
    assert resources_body["truncated"] is True
    assert _TRUNCATED_GUIDANCE in messages[0]["content"]
