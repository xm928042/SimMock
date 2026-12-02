"""Task 1: tool form metadata is the single source of editable fields."""
import asyncio
from types import SimpleNamespace

import pytest

from app.services.ai_assistant.v2.registry import ToolDefinition
from app.services.ai_assistant.v2.tool_forms import (
    TOOL_FORMS,
    FormField,
    FormOption,
    ToolForm,
    build_step_form,
)
from app.services.ai_assistant.v2.tools import (
    BankOperationCreateInput,
    ProjectCreateInput,
)
from app.services.ai_assistant.v2.workflow import WorkflowError, _apply_step_patch

#: Ruling 10：银行操作表单只暴露业务字段。身份/系统字段不进表单，
#: `_apply_step_patch` 的白名单据此自动 fail-closed。
BANK_OPERATION_BUSINESS_FIELDS = {
    "name", "datasource_id", "sql_text", "timeout_ms", "max_rows",
    "description", "capture_rules",
}


def test_project_form_exposes_is_public():
    form = build_step_form("project.create", {"code": "abc", "name": "ABC"})
    names = [f["name"] for f in form["fields"]]
    # 2026-11-08：base_path 不参与路由，字段下线。
    assert names == ["code", "name", "description", "is_public"]
    assert form["key_values"] == [
        {"name": "name", "label_key": "aiAssistant.form.project.name", "value": "ABC"},
        {"name": "code", "label_key": "aiAssistant.form.project.code", "value": "abc"},
    ]


def test_unknown_tool_has_no_form():
    assert build_step_form("bank_variable.create", {}) is None


def test_project_create_input_ignores_legacy_base_path():
    """旧任务/旧 planner 输出里的 base_path 静默剔除，不能 422 也不能生效。"""
    data = ProjectCreateInput(code="abc", name="ABC", base_path="/abc", is_public=True)
    assert data.is_public is True
    assert "base_path" not in data.model_dump()
    assert "base_path" not in data.model_fields_set


def test_update_form_prefills_current_values():
    """update 表单要带出资源当前值（用户 2026-11-08：只改描述时其余字段不能显示空白）。

    用户没提到的字段以「当前值」为基线：空白既像「将被清空」，也让卡片上看不出
    改的是哪个项目。用户显式给的字段优先于当前值。
    """
    form = build_step_form(
        "project.update",
        {"project_id": 7, "description": "新描述"},
        current_values={
            "name": "原项目", "description": "原描述", "is_public": True,
        },
    )
    by_name = {f["name"]: f["value"] for f in form["fields"]}
    assert by_name["name"] == "原项目"
    assert by_name["description"] == "新描述"      # 用户改的优先
    assert by_name["is_public"] is True
    # key_values 也必须基于填后的值：卡片上唯一能看见「改的是哪个项目」的地方
    assert [kv["value"] for kv in form["key_values"]] == ["原项目"]


def test_update_form_without_current_values_stays_empty():
    """拿不到当前资源（如目标来自上一步的 $ref）时不编造值。"""
    form = build_step_form("project.update", {"project_id": 7})
    by_name = {f["name"]: f["value"] for f in form["fields"]}
    assert by_name["name"] is None
    assert by_name["is_public"] is None
    assert form["key_values"] == []


@pytest.mark.parametrize(
    "tool_name", ["bank_operation.create", "bank_operation.update"],
)
def test_bank_form_fields_are_business_fields_only(tool_name):
    """Ruling 10：表单字段集必须恰好是业务字段。

    `_apply_step_patch` 以表单字段作为可编辑白名单；一旦有人把
    apply_mode / project_id / operation_id 加进来，这两个字段就会变成
    用户可改，绕过计划规范化与身份绑定。
    """
    form = TOOL_FORMS[tool_name]
    assert {field.name for field in form.fields} == BANK_OPERATION_BUSINESS_FIELDS
    # Ruling 4：key_values 只带 name；数据源名称由前端从 options 里取。
    assert form.key_fields == ("name",)


def test_bank_form_exposes_datasource_name_and_number_value():
    form = build_step_form(
        "bank_operation.create",
        {"name": "查询", "datasource_id": 4, "sql_text": "SELECT 1"},
        option_sets={"project.datasources": [FormOption(4, "本地开发库")]},
    )
    ds = next(f for f in form["fields"] if f["name"] == "datasource_id")
    assert ds["control"] == "select"
    assert ds["options"] == [{"value": 4, "label": "本地开发库"}]
    assert ds["value"] == 4
    assert form["key_values"] == [
        {"name": "name", "label_key": "aiAssistant.form.bankOp.name", "value": "查询"},
    ]


def test_bank_form_without_option_sets_has_empty_datasource_options():
    """调用方没给选项表（或项目无数据源）时下发空列表，不编造选项。"""
    form = build_step_form("bank_operation.create", {"project_id": 1})
    ds = next(f for f in form["fields"] if f["name"] == "datasource_id")
    assert ds["options"] == []


def test_existing_string_options_stay_plain_strings():
    """旧表单的字符串选项序列化形状不变（前端 Task 7 才消费对象选项）。"""
    form = build_step_form("api.create", {"method": "GET", "path": "/hello"})
    method = next(f for f in form["fields"] if f["name"] == "method")
    assert method["options"][0] == "GET"
    assert isinstance(method["options"][0], str)


def test_inline_form_option_serializes_to_value_label(monkeypatch):
    """`FormField.options` 也可直接放 FormOption（不依赖 option_source）。"""
    monkeypatch.setitem(
        TOOL_FORMS,
        "test.option",
        ToolForm(
            tool="test.option",
            fields=(
                FormField(
                    "pick", "aiAssistant.form.bankOp.name", "select",
                    options=(FormOption("a", "选项 A"), "b"),
                ),
            ),
            key_fields=(),
        ),
    )
    form = build_step_form("test.option", {"pick": "a"})
    assert form["fields"][0]["options"] == [{"value": "a", "label": "选项 A"}, "b"]


class _FakeStepFormSession:
    """只满足 _step_form 的项目/数据源/目标名称查询：返回预置 (id, name) 行。

    ``name_rows`` 按语句里出现的表名分派（simmock_apis / simmock_api_examples /
    simmock_bank_operations）；其它语句仍回落到 ``rows``（数据源下拉）。
    """

    def __init__(
        self, rows: list[tuple[int, str]], *, project: object | None = None,
        name_rows: dict[str, list[tuple[int, str]]] | None = None,
    ):
        self.rows = rows
        self.project = project
        self.name_rows = name_rows or {}
        self.execute_calls = 0
        self.get_calls = 0
        self.statements: list[str] = []

    async def get(self, _model, _pk):
        self.get_calls += 1
        return self.project

    async def execute(self, stmt):
        self.execute_calls += 1
        sql = str(stmt)
        self.statements.append(sql)
        for table, rows in sorted(
            self.name_rows.items(), key=lambda item: len(item[0]), reverse=True,
        ):
            if table in sql:
                # 立即绑定 rows：循环变量延迟绑定会把所有查询都喂成最后一张表。
                # 长表名优先：example 查询 join 了 simmock_apis，别被短名截胡。
                return SimpleNamespace(all=lambda rows=rows: rows)
        return SimpleNamespace(
            all=lambda: self.rows,
            scalar_one_or_none=lambda: None,
        )


def _step_form_owner():
    """owner 即写权限：can_write_project 的纯内存分支，不触发成员查询。"""
    return SimpleNamespace(id=1, is_admin=False)


def test_step_form_injects_project_datasource_options():
    """路由层按 step_input.project_id 查项目数据源，按 id 升序下发。"""
    from app.routers.ai_assistant import _step_form

    session = _FakeStepFormSession(
        [(4, "本地开发库"), (7, "测试库")],
        project=SimpleNamespace(id=3, owner_id=1),
    )
    form = asyncio.run(_step_form(
        session,
        SimpleNamespace(project_id=None),
        SimpleNamespace(tool_name="bank_operation.create"),
        {
            "project_id": 3, "name": "查询",
            "datasource_id": 4, "sql_text": "SELECT 1",
        },
        _step_form_owner(),
    ))
    ds = next(f for f in form["fields"] if f["name"] == "datasource_id")
    assert ds["options"] == [
        {"value": 4, "label": "本地开发库"},
        {"value": 7, "label": "测试库"},
    ]
    assert session.get_calls == 1
    assert session.execute_calls == 1


def test_step_form_without_datasources_sends_empty_options():
    from app.routers.ai_assistant import _step_form

    session = _FakeStepFormSession(
        [], project=SimpleNamespace(id=3, owner_id=1),
    )
    form = asyncio.run(_step_form(
        session,
        SimpleNamespace(project_id=None),
        SimpleNamespace(tool_name="bank_operation.create"),
        {"project_id": 3, "name": "查询", "datasource_id": 4,
         "sql_text": "SELECT 1"},
        _step_form_owner(),
    ))
    ds = next(f for f in form["fields"] if f["name"] == "datasource_id")
    assert ds["options"] == []


def test_step_form_without_task_user_sends_empty_options():
    """拿不到调用者身份时不能查/回显项目数据源。"""
    from app.routers.ai_assistant import _step_form

    session = _FakeStepFormSession(
        [(4, "本地开发库")],
        project=SimpleNamespace(id=3, owner_id=1),
    )
    form = asyncio.run(_step_form(
        session,
        SimpleNamespace(project_id=None),
        SimpleNamespace(tool_name="bank_operation.create"),
        {"project_id": 3, "name": "查询", "datasource_id": 4,
         "sql_text": "SELECT 1"},
        None,
    ))
    ds = next(f for f in form["fields"] if f["name"] == "datasource_id")
    assert ds["options"] == []
    assert session.get_calls == 0
    assert session.execute_calls == 0


def test_step_form_skips_query_for_unresolved_project_reference():
    """project_id 还是 $ref（未解析）且任务无项目时，不查库也不编造选项。"""
    from app.routers.ai_assistant import _step_form

    session = _FakeStepFormSession([(4, "本地开发库")])
    form = asyncio.run(_step_form(
        session,
        SimpleNamespace(project_id=None),
        SimpleNamespace(tool_name="bank_operation.create"),
        {
            "project_id": {"$ref": "step_output", "step_id": "s0", "path": "id"},
            "name": "查询", "datasource_id": 4, "sql_text": "SELECT 1",
        },
        _step_form_owner(),
    ))
    ds = next(f for f in form["fields"] if f["name"] == "datasource_id")
    assert ds["options"] == []
    assert session.get_calls == 0
    assert session.execute_calls == 0


def test_step_form_falls_back_to_task_project_for_reference():
    """step_input 的 project_id 是 $ref 时回退 task.project_id（用户有权项目）。"""
    from app.routers.ai_assistant import _step_form

    session = _FakeStepFormSession(
        [(4, "本地开发库")],
        project=SimpleNamespace(id=3, owner_id=1),
    )
    form = asyncio.run(_step_form(
        session,
        SimpleNamespace(project_id=3),
        SimpleNamespace(tool_name="bank_operation.create"),
        {
            "project_id": {"$ref": "step_output", "step_id": "s0", "path": "id"},
            "name": "查询", "datasource_id": 4, "sql_text": "SELECT 1",
        },
        _step_form_owner(),
    ))
    ds = next(f for f in form["fields"] if f["name"] == "datasource_id")
    assert ds["options"] == [{"value": 4, "label": "本地开发库"}]
    assert session.get_calls == 1
    assert session.execute_calls == 1


def _bank_patch_fixture(tool_name: str):
    task = SimpleNamespace(
        plan_json={"steps": []}, revision=1, status="awaiting_approval",
        # 61433d09 起 _apply_step_patch 会在改输入时作废未确认的重排提案；
        # ORM 模型默认这两列为 None，假 task 必须补齐同一契约。
        proposed_plan_json=None, proposed_revision=None,
    )
    step_input = {
        "project_id": 1, "name": "查询",
        "datasource_id": 4, "sql_text": "SELECT 1",
    }
    if tool_name == "bank_operation.update":
        step_input["operation_id"] = 2
    step = SimpleNamespace(
        step_key="s1", tool_name=tool_name, status="awaiting_approval",
        input_json=step_input,
        body_text=None, approval_digest=None, approved_at=None,
        impact_digest=None, error_code=None, error_detail=None,
    )
    return task, step


@pytest.mark.parametrize(
    "tool_name", ["bank_operation.create", "bank_operation.update"],
)
@pytest.mark.parametrize("identity_field", ["apply_mode", "project_id", "operation_id"])
def test_bank_patch_rejects_identity_fields(tool_name, identity_field):
    """身份/系统字段不在表单白名单里 → 编辑入口必须抛 field_not_editable。"""
    task, step = _bank_patch_fixture(tool_name)
    registry = SimpleNamespace(get=lambda _name: SimpleNamespace())

    with pytest.raises(WorkflowError) as exc:
        _apply_step_patch(task, step, {identity_field: 1}, registry)

    assert exc.value.code == "field_not_editable"


def test_bank_patch_accepts_business_field():
    """反向保护：业务字段仍可编辑（白名单别收得太窄）。"""
    task, step = _bank_patch_fixture("bank_operation.create")
    definition = ToolDefinition(
        name="bank_operation.create",
        description="创建数据库查询操作",
        input_model=BankOperationCreateInput,
        action="create",
        required_rbac="ai.bank_operation.create",
        capability="bank_operation",
        grant_mode="conversation_grant",
        grant_action="create",
        approval="per_step",
    )
    registry = SimpleNamespace(get=lambda _name: definition)

    _apply_step_patch(task, step, {"name": "新名称"}, registry)

    assert step.input_json["name"] == "新名称"
    assert step.input_json["sql_text"] == "SELECT 1"
    assert step.input_json["datasource_id"] == 4
# ---------------------------------------------------------------------------
# 资源库表单（Task 4）：URL 型资源的参数可读、可编辑
# ---------------------------------------------------------------------------


def test_asset_create_form_exposes_name_and_url():
    form = build_step_form("asset.create", {
        "name": "logo", "url": "https://cdn.example.com/a.png",
    })
    assert [f["name"] for f in form["fields"]] == ["name", "url"]
    by_name = {f["name"]: f for f in form["fields"]}
    assert by_name["name"]["label_key"] == "aiAssistant.form.asset.name"
    assert by_name["url"]["label_key"] == "aiAssistant.form.asset.url"
    assert by_name["name"]["required"] is True
    assert by_name["url"]["required"] is True
    assert form["key_values"] == [{
        "name": "name",
        "label_key": "aiAssistant.form.asset.name",
        "value": "logo",
    }]


def test_asset_update_form_shows_target_and_editable_fields():
    form = build_step_form("asset.update", {"asset_id": 3, "name": "logo"})
    assert [f["name"] for f in form["fields"]] == [
        "asset_id", "name", "delivery", "url",
    ]
    by_name = {f["name"]: f for f in form["fields"]}
    assert by_name["asset_id"]["label_key"] == "aiAssistant.form.asset.id"
    assert by_name["asset_id"]["readonly"] is True
    assert by_name["delivery"]["control"] == "select"
    assert by_name["delivery"]["options"] == ["inline", "attachment"]
    assert by_name["delivery"]["label_key"] == "aiAssistant.form.asset.delivery"
    assert by_name["url"]["label_key"] == "aiAssistant.form.asset.url"


def test_asset_delete_form_shows_target_asset_read_only():
    """删除步骤没有可编辑业务字段；至少让用户看见删的是哪个资源。"""
    form = build_step_form("asset.delete", {"asset_id": 9})
    assert [f["name"] for f in form["fields"]] == ["asset_id"]
    field = form["fields"][0]
    assert field["label_key"] == "aiAssistant.form.asset.id"
    assert field["readonly"] is True
    assert form["key_values"] == [{
        "name": "asset_id",
        "label_key": "aiAssistant.form.asset.id",
        "value": 9,
    }]


def test_api_example_create_form_offers_asset_format():
    """模板创建表单必须能选 asset；这由后端表单白名单驱动，前端不写死。"""
    form = build_step_form("api_example.create", {"response_body": "asset:7"})
    by_name = {f["name"]: f for f in form["fields"]}
    assert by_name["response_format"]["options"] == [
        "json", "xml", "html", "text", "asset",
    ]


def test_api_example_update_form_offers_asset_format():
    """R1：spec 要求 update 侧同样允许 asset 格式。"""
    form = build_step_form("api_example.update", {"response_body": "asset:7"})
    by_name = {f["name"]: f for f in form["fields"]}
    assert by_name["response_format"]["options"] == [
        "json", "xml", "html", "text", "asset",
    ]


def test_api_example_update_form_shows_target_ids():
    """用户 2026-11-16：update 表单要能看出改的是哪个接口/模板。

    表单业务字段可能因为 partial update 而空白（截图里的模板名称），
    目标 id 必须单独下发，且不依赖 name 是否存在。
    """
    form = build_step_form(
        "api_example.update",
        {"api_id": 481, "example_id": 891, "status_code": 200},
        project_id=61,
    )
    assert form["targets"] == [
        {"name": "api_id", "label_key": "aiAssistant.form.api.id", "value": 481},
        {"name": "example_id", "label_key": "aiAssistant.form.example.id",
         "value": 891},
        {"name": "project_id", "label_key": "aiAssistant.form.project.id",
         "value": 61},
    ]


def test_target_refs_use_human_label_not_raw_id():
    """目标本身是上一步输出时回显可读标签，不把 $ref 字典塞给用户。"""
    form = build_step_form(
        "api_example.update",
        {"api_id": {"$ref": "step_output", "step_id": "s0", "path": "/id"},
         "example_id": 891},
        ref_labels={"api_id": "步骤输出：s0"},
        project_id=61,
    )
    by_name = {t["name"]: t for t in form["targets"]}
    assert by_name["api_id"] == {
        "name": "api_id", "label_key": "aiAssistant.form.api.id",
        "value": None, "display_value": "步骤输出：s0",
    }
    assert by_name["example_id"]["value"] == 891


def test_target_labels_render_as_display_values():
    """路由查到的实体名称以 display_value 下发；id 只留在契约里。"""
    form = build_step_form(
        "api_example.update",
        {"api_id": 481, "example_id": 891},
        project_id=61,
        target_labels={
            "api_id": "登录接口",
            "example_id": "成功响应",
            "project_id": "演示项目",
        },
    )
    assert form["targets"] == [
        {"name": "api_id", "label_key": "aiAssistant.form.api.id",
         "value": 481, "display_value": "登录接口"},
        {"name": "example_id", "label_key": "aiAssistant.form.example.id",
         "value": 891, "display_value": "成功响应"},
        {"name": "project_id", "label_key": "aiAssistant.form.project.id",
         "value": 61, "display_value": "演示项目"},
    ]


def test_target_ref_label_wins_over_resolved_entity_name():
    """$ref 目标回显「步骤输出：sX」；按 id 查到的名称不能覆盖它。"""
    form = build_step_form(
        "api_example.update",
        {"api_id": {"$ref": "step_output", "step_id": "s0", "path": "/id"},
         "example_id": 891},
        ref_labels={"api_id": "步骤输出：s0"},
        project_id=61,
        target_labels={"api_id": "不该出现", "example_id": "成功响应"},
    )
    by_name = {t["name"]: t for t in form["targets"]}
    assert by_name["api_id"]["display_value"] == "步骤输出：s0"
    assert "不该出现" not in str(form["targets"])


def test_target_ids_are_not_part_of_the_editable_whitelist():
    """身份 id 只展示：一旦混进 fields，PATCH 就能改目标（与 Ruling 10 同罪）。"""
    for tool_name in (
        "project.update", "api.update", "api_example.update",
        "bank_operation.update",
    ):
        form = TOOL_FORMS[tool_name]
        target_names = {target.name for target in form.targets}
        assert target_names
        assert target_names.isdisjoint({field.name for field in form.fields})


def test_target_bool_or_missing_value_is_not_rendered_as_id():
    """bool 是 int 子类；缺失/未解析目标不能显示成 id。"""
    assert build_step_form("api.update", {"api_id": True})["targets"] == []
    assert build_step_form("api.update", {})["targets"] == []


def test_step_form_falls_back_to_task_project_for_target_ids():
    """表单没带 project_id 时用任务的项目 id 补目标，用户仍能确认所属项目。"""
    from app.routers.ai_assistant import _step_form

    session = _FakeStepFormSession([])
    form = asyncio.run(_step_form(
        session,
        SimpleNamespace(project_id=61),
        SimpleNamespace(tool_name="api_example.update"),
        {"api_id": 481, "example_id": 891, "status_code": 200},
        _step_form_owner(),
    ))
    assert {t["name"]: t["value"] for t in form["targets"]} == {
        "api_id": 481, "example_id": 891, "project_id": 61,
    }


def test_step_form_resolves_target_names_within_target_project():
    """卡片展示实体名称而非 id：用户看不到页面上的内部 id。"""
    from app.routers.ai_assistant import _step_form

    session = _FakeStepFormSession(
        [],
        project=SimpleNamespace(id=61, owner_id=1, name="演示项目"),
        name_rows={
            "simmock_apis": [(481, "登录接口")],
            "simmock_api_examples": [(891, "成功响应")],
        },
    )
    form = asyncio.run(_step_form(
        session,
        SimpleNamespace(project_id=61),
        SimpleNamespace(tool_name="api_example.update"),
        {"api_id": 481, "example_id": 891, "status_code": 200},
        _step_form_owner(),
    ))
    by_name = {t["name"]: t for t in form["targets"]}
    assert by_name["api_id"]["display_value"] == "登录接口"
    assert by_name["example_id"]["display_value"] == "成功响应"
    assert by_name["project_id"]["display_value"] == "演示项目"
    # id 仍保留在接口契约里供排查，卡片不渲染它。
    assert by_name["api_id"]["value"] == 481


def test_step_form_omits_target_name_when_entity_or_name_is_missing():
    """实体不属于目标项目（或名称为空）时不下发名称，交给前端占位。

    计划可由客户端整份 PUT；按 id 解析名称不能跨项目泄露别人的实体。
    """
    from app.routers.ai_assistant import _step_form

    session = _FakeStepFormSession(
        [],
        project=SimpleNamespace(id=61, owner_id=1, name="演示项目"),
        name_rows={
            # 查询按 project_id 过滤；这两行模拟被过滤后只剩无名称的行。
            "simmock_apis": [(481, None)],
            "simmock_api_examples": [],
        },
    )
    form = asyncio.run(_step_form(
        session,
        SimpleNamespace(project_id=61),
        SimpleNamespace(tool_name="api_example.update"),
        {"api_id": 481, "example_id": 999, "status_code": 200},
        _step_form_owner(),
    ))
    by_name = {t["name"]: t for t in form["targets"]}
    assert "display_value" not in by_name["api_id"]
    assert "display_value" not in by_name["example_id"]
    assert "display_value" in by_name["project_id"]


def test_step_form_hides_target_names_without_project_write_access():
    """无权写目标项目时不发名称查询：项目内容（含实体名称）不泄露。"""
    from app.routers.ai_assistant import _step_form

    session = _FakeStepFormSession(
        [],
        project=SimpleNamespace(id=61, owner_id=2, name="别人的项目"),
        name_rows={"simmock_apis": [(481, "别人的接口")]},
    )
    form = asyncio.run(_step_form(
        session,
        SimpleNamespace(project_id=61),
        SimpleNamespace(tool_name="api.update"),
        {"api_id": 481},
        _step_form_owner(),
    ))
    assert form["targets"] == [
        {"name": "api_id", "label_key": "aiAssistant.form.api.id", "value": 481},
        {"name": "project_id", "label_key": "aiAssistant.form.project.id",
         "value": 61},
    ]
    assert not any("simmock_apis" in sql for sql in session.statements)
