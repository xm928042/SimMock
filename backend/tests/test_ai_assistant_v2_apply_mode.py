"""服务端 prefill/direct 分流判据（确定性，不依赖模型）。

判定表来自 spec §5.1：删除、非白名单工具、同资源多步一律 direct；
只有数据银行操作页上的单步 create/update 才允许 prefill。
"""

from __future__ import annotations

import json

import pytest

from app.services.ai_assistant.v2.apply_mode import decide_apply_mode
from app.services.ai_assistant.v2.planner import build_planner_messages


class StubRegistry:
    """只实现 planner 需要的清单方法（非 ToolRegistry，走旧签名分支）。"""

    def model_manifest(self) -> list[dict]:
        return []


@pytest.mark.parametrize("kwargs, expected", [
    (dict(page_kind="bank_op", project_id=1, operation_id=None, tool_name="bank_operation.create", same_resource_steps=1, is_delete=False), "prefill"),
    (dict(page_kind="bank_op", project_id=1, operation_id=7, tool_name="bank_operation.update", same_resource_steps=1, is_delete=False), "prefill"),
    (dict(page_kind=None, project_id=1, operation_id=None, tool_name="bank_operation.create", same_resource_steps=1, is_delete=False), "direct"),
    (dict(page_kind="example_editor", project_id=1, operation_id=None, tool_name="bank_operation.create", same_resource_steps=1, is_delete=False), "direct"),
    (dict(page_kind="bank_op", project_id=1, operation_id=None, tool_name="bank_operation.create", same_resource_steps=2, is_delete=False), "direct"),
    (dict(page_kind="bank_op", project_id=1, operation_id=None, tool_name="api.delete", same_resource_steps=1, is_delete=True), "direct"),
    (dict(page_kind="bank_op", project_id=1, operation_id=None, tool_name="api.create", same_resource_steps=1, is_delete=False), "direct"),
])
def test_decide_apply_mode(kwargs, expected):
    assert decide_apply_mode(**kwargs) == expected


@pytest.mark.parametrize("project_id, operation_id", [
    (True, None),   # bool 是 int 的子类，必须按非法 id 拒绝
    (1, True),
    (0, None),
    (-3, None),
    (1, 0),
    (1, -2),
])
def test_decide_apply_mode_rejects_invalid_ids(project_id, operation_id):
    """``type(value) is int`` 不是 ``isinstance``：True/0/负数都不算合法 id。"""
    assert decide_apply_mode(
        page_kind="bank_op",
        project_id=project_id,
        operation_id=operation_id,
        tool_name="bank_operation.create",
        same_resource_steps=1,
        is_delete=False,
    ) == "direct"


def test_build_planner_messages_includes_page_state_hints_only():
    messages = build_planner_messages(
        request="建一个查询", context={"project_id": 1}, registry=StubRegistry(),
        page_state={"page_kind": "bank_op", "project_id": 1, "operation_id": None,
                    "datasource_id": 4, "readonly": False, "current_sql": "SELECT 1"},
    )
    # content 前缀 "Create a plan..." 后才是 JSON，沿用既有测试的解析口径。
    payload = json.loads(messages[-1]["content"].split("\n", 1)[1])
    assert payload["page_context"]["page_state"]["page_kind"] == "bank_op"
    assert "current_sql" not in payload["page_context"]["page_state"]
