"""写回值序列化与写入项校验（第 59 轮审计 W 的 P2/P3-2 回归）。

不碰数据库：`serialize_write_value` 是纯函数；`upsert_project_writes` 的写入项
校验在**任何 DB 操作之前**执行（守卫放在重试 try 之外），所以传 `session=None`
即可验证 loud 失败。
"""

from __future__ import annotations

import pytest

from app.services.project_var_writeback import (
    serialize_write_value,
    upsert_project_writes,
)


def test_serialize_bool_as_json_literal():
    """布尔必须写成 JSON 字面量 true/false（第 59 轮 P2）。

    原实现落到 `str(value)` → "True"/"False"：
    - `{"a": "${vars.global.f}"}` 渲染成字符串 "True"（源数据是 true）；
    - `{"a": ${vars.global.f}}` 产出非法 JSON → 500 TemplateRenderError。
    """
    assert serialize_write_value(True) == "true"
    assert serialize_write_value(False) == "false"
    # 数字/字符串不受影响（bool 是 int 子类，顺序必须对）
    assert serialize_write_value(1) == "1"
    assert serialize_write_value("x") == "x"
    assert serialize_write_value(None) is None


async def test_upsert_rejects_non_dict_item():
    """非 dict 写入项必须 loud 失败，而不是整批静默回滚（第 59 轮 P3-2）。

    原行为：守卫把它当 global 放行 → `_apply` 里 `(item or {}).get("value")`
    抛 AttributeError → 被重试块 `except Exception` 吞掉 → 整批回滚但返回 []
    （调用方以为写成功）。
    """
    with pytest.raises(ValueError, match="写入项必须是 dict"):
        await upsert_project_writes(None, 1, {"tok": "裸值"})


async def test_upsert_skips_none_value():
    """第 60 轮：`value=None`（未捕获）不落库。

    调用方通常已各自滤掉 None，但直调本函数会把旧值写成 NULL 并把 source
    翻成「自动写入」。用一个"任何 DB 操作都报错"的假 session 钉住：
    None 项必须在触库之前被跳过。
    """

    class _NoDbSession:
        async def execute(self, *args, **kwargs):  # noqa: D401
            raise AssertionError("value=None 不应触发任何 DB 操作")

        async def commit(self):
            # 函数末尾会无条件 commit（空批次也提交），这本身无害；
            # 要钉的是"没有 execute"（即没有读写 bank_variables）。
            return None

    skipped = await upsert_project_writes(
        _NoDbSession(), 1, {"v": {"value": None, "scope": "global"}}
    )
    assert skipped == []
