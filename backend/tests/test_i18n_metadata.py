"""i18n 元数据守卫：会渲染到用户面前的**中英双列**必须两边都在。

管两处（都是「后端直出、前端按当前语言取」的形态）：

1. `SETTING_DEFS` 的 `label` / `description` / `group` 必须有对应的 `_en`，
   且经 `get_effective_settings` 出口带出（前端 SystemSettingsView 按语言取）。
2. 变量来源枚举 `VARIABLE_SOURCES`：前端 `utils/varSource.ts` 的
   `SOURCE_MANUAL` / `SOURCE_AUTO` 必须与后端中文原值**逐字一致** ——
   那个值是筛选参数也是排序哨兵，英文界面下也按中文判，改一字则筛选 400
   或排序失效。

为什么单独一个文件：这些字段的消费者跨前后端，任何一侧单改都会让另一侧
静默失配（界面显示英文、请求发中文，或反过来）。这类缺陷两边编译都过。
"""
from __future__ import annotations

import re

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.bank_variable import SOURCE_AUTO, SOURCE_MANUAL, VARIABLE_SOURCES
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.system_settings import SETTING_DEFS

# 前端那份副本（单一真相在后端，这里是「漂移检测」不是「第二份真相」）。
_FRONTEND_VARSOURCE = "frontend/src/utils/varSource.ts"
_REPO_ROOT = __file__.rsplit("/backend/tests/", 1)[0]

PAIR_FIELDS = ("label", "description", "group")


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _admin(session):
    session.add(User(username="root", password_hash=hash_password("p"), is_admin=True))
    await session.commit()


def test_setting_defs_have_en():
    missing = [
        f"{key}.{f}_en"
        for key, meta in SETTING_DEFS.items()
        for f in PAIR_FIELDS
        if not str(meta.get(f"{f}_en") or "").strip()
    ]
    assert not missing, f"这些设置项缺英文字段：{missing}"


def test_setting_en_differs_from_zh():
    """_en 不能是中文的复制品：那样等于没译，而界面看不出差别。"""
    same = [
        f"{key}.{f}"
        for key, meta in SETTING_DEFS.items()
        for f in PAIR_FIELDS
        if meta.get(f"{f}_en") == meta.get(f)
    ]
    assert not same, f"这些字段的英文与中文相同：{same}"


async def test_export_carries_en(session):
    await _admin(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
    assert r.status_code == 200, r.text
    items = r.json()["settings"]
    assert items, "系统设置列表为空"
    bad = [
        f"{it['key']}.{f}"
        for it in items
        for f in (*(f"{p}_en" for p in PAIR_FIELDS),)
        if not it.get(f) or it.get(f) == it.get(f[: -len("_en")])
    ]
    assert not bad, f"出口缺英文字段或英文等于中文：{bad}"


def test_variable_source_constants_match_frontend():
    """后端中文原值必须与前端那份副本逐字一致（漂移即筛选 400 / 排序失效）。"""
    try:
        src = open(f"{_REPO_ROOT}/{_FRONTEND_VARSOURCE}", encoding="utf-8").read()
    except FileNotFoundError as e:  # pragma: no cover - 路径被移动时明说
        pytest.fail(f"读不到前端副本 {_FRONTEND_VARSOURCE}：{e}")
    for const, value in (("SOURCE_MANUAL", SOURCE_MANUAL), ("SOURCE_AUTO", SOURCE_AUTO)):
        m = re.search(rf"export const {const} = '([^']*)'", src)
        assert m, f"前端 {_FRONTEND_VARSOURCE} 里没有 {const}"
        assert m.group(1) == value, f"{const} 漂移：前端 {m.group(1)!r} ≠ 后端 {value!r}"
    # 前端也必须把这两个值都列进候选项（少一个 = 筛选下拉缺一项）
    listed = re.findall(r"SOURCE_(?:MANUAL|AUTO)", src)
    assert set(listed) >= {"SOURCE_MANUAL", "SOURCE_AUTO"}
    assert len(VARIABLE_SOURCES) == 2, "来源枚举只能有两项（前端下拉按此渲染）"
