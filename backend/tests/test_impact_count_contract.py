"""跨语言契约：影响摘要计数键（后端生产者 ↔ 前端展示 fixture）。

为什么需要
- 前端 ``impactParts.ts`` 的 COUNT_KEYS 是手写清单；后端
  ``deletion_impact_preview`` 与 ``resource_delete`` 各自拼 counts。
  任何一侧新增/改名一个键，另一侧都会**静默**少显示一项——用户确认的
  清单少于实际执行的清单，正是这段代码当初被审计的原因。
- 单侧守卫不足以封堵：旧的前端测试手写第二份 FIELDS，只是把清单抄了
  一遍；后端没有任何测试钉住「产出的键集合」。

契约真源
- ``contracts/impact-count-keys.json``：
  - ``keys``：前端必须展示的全部计数键；
  - ``producers``：每个后端生产者产出的精确 counts 键集合；
  - ``risk_keys``：后端产出、但按设计**不进删除栏**的风险提示键
    （``step_reference_count`` 由 TaskStepCard 的 references 风险行渲染）；
  - ``legacy_unproduced``：声明了但无人产出的**死键登记区**。原 3 个
    ``ai_config_*`` 已在 17d85701 清理前后端两侧一并移除，当前为空；
    机制保留：将来再出现「前端展示、后端不产出」的键必须显式登记在此，
    而不是悄悄混进 ``keys``。

双向断言
1. 每个生产者的实际键集合 == fixture ``producers`` 对应清单（不缺、不多）；
2. 生产者并集 == (keys - legacy_unproduced) ∪ risk_keys；
3. 前端 COUNT_KEYS == keys（见 ``scripts/action-card-impact.test.mts``）。
新增/删除键只有同时改 fixture 与对应实现才会绿。
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select

from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.comment import Comment
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.project import Project
from app.models.upstream_snapshot import UpstreamSnapshot
from app.models.user import User
from app.services.ai_assistant.write_actions import deletion_impact_preview
from app.services.resource_delete import (
    delete_bank_operation,
    delete_directory_tree,
    delete_examples,
)

CONTRACT_PATH = (
    Path(__file__).resolve().parents[2] / "contracts" / "impact-count-keys.json"
)


def _contract() -> dict:
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def _count_keys(payload: dict) -> set[str]:
    """预览 target 里只取计数键；id/type/name 不是计数。"""
    keys: set[str] = set()
    for target in payload["targets"]:
        keys.update(k for k in target if k.endswith("_count"))
    return keys


async def _seed(session):
    """用户 + 数据项目 + 空项目 + 目录/接口/示例/变量/操作。"""
    user = User(username="impact-contract", password_hash="x")
    session.add(user)
    await session.flush()
    project = Project(code="impact-contract", name="契约项目", owner_id=user.id)
    empty_project = Project(
        code="impact-contract-empty", name="空项目", owner_id=user.id)
    session.add_all([project, empty_project])
    await session.flush()

    directory = Directory(project_id=project.id, parent_id=0, name="d")
    session.add(directory)
    await session.flush()
    api = Api(project_id=project.id, directory_id=directory.id,
              method="GET", path="/contract", match_type="exact")
    session.add(api)
    await session.flush()
    example = ApiExample(api_id=api.id, name="e")
    session.add(example)
    await session.flush()
    session.add_all([
        ExampleVersion(example_id=example.id, version_no=1,
                       snapshot={"ok": 1}, created_by=user.id),
        Comment(project_id=project.id, api_id=api.id, example_id=example.id,
                user_id=user.id, body="c"),
        UpstreamSnapshot(project_id=project.id, api_id=api.id,
                         example_id=example.id, status_code=200),
        BankVariable(project_id=project.id, api_id=api.id, name="v"),
    ])
    operation = BankOperation(project_id=project.id, name="op", op_type="db_query")
    session.add(operation)
    await session.commit()
    return user, project, empty_project, directory, api, example, operation


def test_contract_is_well_formed():
    """fixture 自身闭合：组内无重复、风险键与展示键不相交。"""
    contract = _contract()
    assert contract["version"] == 1
    keys = contract["keys"]
    assert len(keys) == len(set(keys)), "keys 有重复"
    assert all(key.endswith("_count") for key in keys)
    legacy = set(contract["legacy_unproduced"])
    risk = set(contract["risk_keys"])
    assert legacy <= set(keys), "legacy_unproduced 必须是 keys 的子集"
    assert not legacy & risk
    assert "interface_variable_count" in keys, (
        "V2 目录树删除会清接口变量，展示契约漏了它")
    union: set[str] = set()
    for name, producer_keys in contract["producers"].items():
        assert len(producer_keys) == len(set(producer_keys)), f"{name} 有重复键"
        assert set(producer_keys) <= set(keys) | risk, (
            f"{name} 产出了契约之外的键: {sorted(set(producer_keys) - set(keys) - risk)}")
        union |= set(producer_keys)
    assert union == (set(keys) - legacy) | risk, (
        "生产者并集必须等于 (keys - legacy_unproduced) ∪ risk_keys；"
        f"差异: {sorted(union ^ ((set(keys) - legacy) | risk))}")


async def test_preview_producers_match_contract(session):
    """预览三条分支：project（零计数也全键）/ api / bank_variable 无计数。"""
    contract = _contract()
    producers = contract["producers"]
    user, project, empty_project, _dir, api, example, _op = await _seed(session)

    data_preview = await deletion_impact_preview(
        session, user=user, project_id=project.id,
        target_type="project", target_ids=[project.id])
    empty_preview = await deletion_impact_preview(
        session, user=user, project_id=empty_project.id,
        target_type="project", target_ids=[empty_project.id])

    assert _count_keys(data_preview) == set(
        producers["deletion_impact_preview.project"])
    # 零计数的项目也必须返回**同一套键**：前端只靠键集合判断完整性，
    # 缺键和「值为 0」在卡片上是两种不同的错误。
    assert _count_keys(empty_preview) == _count_keys(data_preview)
    assert all(
        value == 0
        for target in empty_preview["targets"]
        for key, value in target.items() if key.endswith("_count")
    ), "空项目的计数必须全为 0"

    api_preview = await deletion_impact_preview(
        session, user=user, project_id=project.id,
        target_type="api", target_ids=[api.id])
    assert _count_keys(api_preview) == set(
        producers["deletion_impact_preview.api"])

    variable_ids = [int(v) for v in (await session.execute(
        select(BankVariable.id).where(BankVariable.api_id == api.id)
    )).scalars().all()]
    assert variable_ids, "播种的接口变量没被查到，测试前提变了"
    var_preview = await deletion_impact_preview(
        session, user=user, project_id=project.id,
        target_type="bank_variable", target_ids=variable_ids)
    assert _count_keys(var_preview) == set(
        producers["deletion_impact_preview.bank_variable"])


async def test_resource_delete_producers_match_contract(session):
    """dry_run 与执行共用采集代码：预览键集合即真实删除键集合。"""
    contract = _contract()
    producers = contract["producers"]
    _user, project, _empty, directory, api, example, operation = await _seed(session)

    directory_outcome = await delete_directory_tree(
        session, directory_id=directory.id, project_id=project.id, dry_run=True)
    example_outcome = await delete_examples(
        session, api_id=api.id, project_id=project.id,
        example_ids=[example.id], dry_run=True)
    operation_outcome = await delete_bank_operation(
        session, op_id=operation.id, project_id=project.id, dry_run=True)

    assert set(directory_outcome.counts) == set(
        producers["resource_delete.directory"])
    assert set(example_outcome.counts) == set(
        producers["resource_delete.example"])
    assert set(operation_outcome.counts) == set(
        producers["resource_delete.bank_operation"])

    # 风险键只由银行操作产出，且必须是**风险提示**而不是删除行。
    assert "step_reference_count" in operation_outcome.counts
    assert "step_reference_count" not in directory_outcome.counts
    assert "step_reference_count" not in example_outcome.counts
