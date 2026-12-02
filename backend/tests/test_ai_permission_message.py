import json

from app.services.ai_assistant.permissions import (
    UserAIPermissions, permission_denied_message,
)

HINT_ZH = "AI 助手面板右上角的「操作权限」（滑杆图标）"
HINT_EN = 'the "Operation permissions" button (sliders icon) at the top right of the AI assistant panel'


def test_create_zh_has_steps_then_permission_footer():
    text = permission_denied_message(["create"], locale="zh-CN")
    assert text.startswith("新增数据可以这样手动操作：")
    assert "1. 新建项目：在项目列表页点「新建项目」。" in text
    assert "我无法直接给你创建：当前未开启「新增数据」权限。" in text
    assert (
        "若需要我帮你创建，请打开 AI 助手面板右上角的「操作权限」（滑杆图标），"
        "开启「新增数据」。"
        in text
    )


def test_four_actions_keep_fixed_order_and_dedupe():
    text = permission_denied_message(
        ["datasource_query", "delete", "create", "delete"], locale="zh-CN",
    )
    assert text.index("新增数据可以") < text.index("删除数据可以") < text.index("数据源查询可以")
    assert text.count("删除数据可以这样手动操作：") == 1


def test_unknown_action_is_ignored_and_empty_returns_empty():
    assert permission_denied_message([], locale="zh-CN") == ""
    assert permission_denied_message(["bogus"], locale="zh-CN") == ""  # type: ignore[list-item]


def test_en_locale_has_no_cjk():
    text = permission_denied_message(["update"], locale="en-US")
    assert text.startswith("You can update data manually like this:")
    assert "I can't update it for you directly" in text
    # footer 的动作名与操作权限面板英文文案逐字一致（2026-11-17 审计 P2-2）。
    assert (
        f"open {HINT_EN} and enable \"Update data\"."
        in text
    )
    assert not any("一" <= ch <= "鿿" for ch in text)


def test_permission_copy_points_to_the_real_ui_entry_not_a_gear():
    """2026-11-17 用户实测：入口是两根滑杆，不是齿轮。

    同一句「去哪开启」原先手写在 footer / prompt / planner / 能力总览四处；
    这里钉住 prompt 与 planner 的运行时文本，防止再漂移回齿轮。
    """
    from app.services.ai_assistant.prompt import _permission_state
    from app.services.ai_assistant.v2.planner import _permission_state_json

    closed = UserAIPermissions(False, False, False, False)
    zh_prompt = _permission_state(closed, english=False)
    en_prompt = _permission_state(closed, english=True)
    plan_zh = _permission_state_json(closed, english=False)
    plan_en = _permission_state_json(closed, english=True)
    zh_plan = json.dumps(plan_zh, ensure_ascii=False)
    en_plan = json.dumps(plan_en, ensure_ascii=False)
    for name, text in {
        "prompt-zh": zh_prompt,
        "prompt-en": en_prompt,
        "planner-zh": zh_plan,
        "planner-en": en_plan,
    }.items():
        assert "齿轮" not in text, name
        assert "gear" not in text.lower(), name
    assert HINT_ZH in zh_prompt
    assert HINT_ZH in plan_zh["rule"]
    assert HINT_EN in en_prompt
    assert HINT_EN in plan_en["rule"]
    for action in ("create", "update", "delete", "datasource_query"):
        zh = permission_denied_message([action], locale="zh-CN")  # type: ignore[list-item]
        en = permission_denied_message([action], locale="en-US")  # type: ignore[list-item]
        assert HINT_ZH in zh
        assert HINT_EN in en
        assert "齿轮" not in zh
        assert "gear" not in en.lower()


def test_en_all_actions_use_panel_labels_and_real_ui_names():
    """审计 P2-1/P2-2 回归：EN 四类动作的标签与 UI 按钮名都对得上真实界面。"""
    for action, header, label in [
        ("create", "You can create data manually like this:", "Create data"),
        ("update", "You can update data manually like this:", "Update data"),
        ("delete", "You can delete data manually like this:", "Delete data"),
        (
            "datasource_query",
            "You can query data sources manually like this:",
            "Data source query",
        ),
    ]:
        text = permission_denied_message([action], locale="en-US")
        assert text.startswith(header), action
        assert f'the "{label}" permission is off' in text, action
        assert f'enable "{label}"' in text, action
    create = permission_denied_message(["create"], locale="en-US")
    assert 'click "New Project"' in create
    assert '"New API" / "New directory"' in create
    assert '"More → Data Bank"' in create
    assert not any(
        "New folder" in permission_denied_message([a], locale="en-US")
        for a in ("create", "update", "delete", "datasource_query")
    )
