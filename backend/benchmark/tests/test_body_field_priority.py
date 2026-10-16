"""request.json 的字段优先于 dict 方法。"""
import sys
from pathlib import Path
sys.path.insert(0, "/Users/zhouxiongwang/Documents/Ww-MockPlatfrom/backend")
from app.template.context import build_default_context

def ctx(body):
    return build_default_context(method="POST", path="/x", headers={}, query={}, body=body)

def test_field_named_items_wins_over_dict_method():
    """`request.json.items` 必须拿到**字段值**，不是 dict 的 .items 方法。

    2026-10-16 实测：这是模板面一次未过的**头号模式**（Deepseek/GLM 最近两轮
    11 次里 4 次是它）。加提示词警告无效（lint 段实验证伪），所以在平台侧消除。
    """
    c = ctx('{"items": [1,2,3]}')
    assert c["request"].json.items == [1, 2, 3]

def test_all_dict_method_names_are_shadowed_by_fields():
    c = ctx('{"keys": "k", "values": "v", "get": "g", "pop": "p", "update": "u", "copy": "c", "clear": "cl"}')
    j = c["request"].json
    assert j.keys == "k" and j.values == "v" and j.get == "g"
    assert j.pop == "p" and j.update == "u" and j.copy == "c" and j.clear == "cl"

def test_real_dict_methods_still_work_when_no_such_field():
    """没有同名字段时，dict 方法必须照常可用（不能把 dict 用坏）。"""
    c = ctx('{"a": 1}')
    j = c["request"].json
    assert list(j.keys()) == ["a"]
    assert j.get("a") == 1
    assert len(j) == 1 and list(j) == ["a"] and j["a"] == 1
    assert "a" in j

def test_normal_fields_and_nesting_unchanged():
    c = ctx('{"user": {"id": 7, "name": "x"}}')
    assert c["request"].json.user.id == 7
    assert c["request"].json["user"]["name"] == "x"
