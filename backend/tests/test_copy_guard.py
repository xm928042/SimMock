"""复制/还原路径的存量正则体检（第 31 轮）。

clone / 快照还原不过保存期校验，会把存量炸弹再传播一份。
这里只做静态体检 + `[SECURITY]` 日志（不拒绝），运行时仍有子进程硬超时兜底。
"""

from __future__ import annotations

import logging

from app.services.copy_guard import warn_unsafe_copy


def test_warn_unsafe_copy_logs_matches_bomb(caplog):
    obj = {
        "match_query": {"q": {"operator": "matches", "value": "(a+)+$"}},
        "match_headers": {"X": {"operator": "equalTo", "value": "ok"}},
    }
    with caplog.at_level(logging.WARNING):
        warn_unsafe_copy(obj, "测试复制")
    msgs = [r.getMessage() for r in caplog.records]
    assert any("[SECURITY]" in m and "测试复制" in m for m in msgs), msgs


def test_warn_unsafe_copy_silent_for_safe_data(caplog):
    obj = {
        "match_query": {"q": {"operator": "matches", "value": r"^\d+$"}},
        "capture_rules": [{"var": "v", "regex": r"Bearer\s+(\w+)"}],
    }
    with caplog.at_level(logging.WARNING):
        warn_unsafe_copy(obj, "安全复制")
    assert not caplog.records


async def test_clone_api_warns_on_legacy_bomb(session, caplog):
    """第 31 轮：克隆接口时，存量炸弹必须被静态体检抓到并打日志。"""
    import pytest
    from httpx import ASGITransport, AsyncClient

    from app.main import app
    from app.models.api import Api
    from app.models.example import ApiExample
    from app.models.project import Project
    from app.models.user import User
    from app.security import create_access_token, hash_password

    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="copyguard", name="copyguard", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    # 路径本身安全：只有模板里的 matches 条件是炸弹 → 只测"逐模板体检"这条路径
    api = Api(project_id=p.id, method="GET", path="/safe", match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    session.add(ApiExample(
        api_id=api.id, name="e", status_code=200,
        match_query={"q": {"operator": "matches", "value": "(a+)+$"}},
        response_body="{}",
    ))
    await session.commit()

    with caplog.at_level(logging.WARNING):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            r = await c.post(
                f"/api/v1/apis/{api.id}/clone",
                headers={"Authorization": f"Bearer {create_access_token('alice')}"},
            )
    assert r.status_code in (200, 201), r.text
    assert any("[SECURITY]" in rec.getMessage() for rec in caplog.records)


def test_warn_unsafe_copy_flags_template_adjacent_params(caplog):
    """第 31 轮 D1：template 的相邻参数与 regex 炸弹同口径。"""
    obj = {"match_type": "template", "path": "/x/{a}{b}"}
    with caplog.at_level(logging.WARNING):
        warn_unsafe_copy(obj, "模板路径体检")
    assert any("[SECURITY]" in r.getMessage() for r in caplog.records)
