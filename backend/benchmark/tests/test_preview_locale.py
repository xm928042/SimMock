"""预览端点必须用**项目的** faker locale（生产一致性，2026-10-15 实测确认的 bug）。

真跑链路 `mock.py` 传 `faker_locale=project.faker_locale`，
而预览端点 `template_tools.py` 的 `_build_ctx` 不传 → 回退 `DEFAULT_LOCALE`。
于是 **en_US 项目的用户在预览里看到中文假数据、真跑却拿到英文：预览撒谎**。

用户是照预览判断模板对不对的——预览撒谎比不预览更糟。
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

import app.routers.template_tools as T  # noqa: E402


class _FakeSession:
    def __init__(self, project):
        self._project = project

    async def get(self, model, pk):
        return self._project


def test_build_ctx_locale_actually_changes_the_namespace():
    zh = T._build_ctx(T._RequestCtx(), faker_locale="zh_CN")["faker"].name()
    en = T._build_ctx(T._RequestCtx(), faker_locale="en_US")["faker"].name()
    assert zh != en, "locale 必须是有效参数，不能是摆设"


def test_project_faker_locale_reads_the_project_row():
    session = _FakeSession(SimpleNamespace(faker_locale="en_US"))
    assert asyncio.run(T._project_faker_locale(session, 7)) == "en_US"


def test_project_faker_locale_is_none_without_a_project():
    assert asyncio.run(T._project_faker_locale(_FakeSession(None), 7)) is None
    assert asyncio.run(T._project_faker_locale(_FakeSession(None), None)) is None


def test_project_faker_locale_degrades_on_db_error():
    """预览是辅助功能，读库失败不该整块报错——降级成默认。"""

    class _Boom:
        async def get(self, model, pk):
            raise RuntimeError("db down")

    assert asyncio.run(T._project_faker_locale(_Boom(), 7)) is None


def test_build_ctx_with_vars_passes_the_projects_locale(monkeypatch):
    """接线守卫：`_build_ctx_with_vars` 必须把项目 locale 传下去。

    只断言「接线」；**行为**（locale 真的改变 faker 输出）由上面几条覆盖。
    """
    captured = {}
    # 2026-10-17：接线点从 `_build_ctx` 挪到 `_ctx_payload`（单一真源 —— ctx 由原料
    # 派生，隔离路径也用同一份原料）。守卫跟着**接线点**走，不是跟着旧实现走。
    real = T._ctx_payload

    def spy(req, faker_locale=None):
        captured["locale"] = faker_locale
        return real(req, faker_locale=faker_locale)

    monkeypatch.setattr(T, "_ctx_payload", spy)
    session = _FakeSession(SimpleNamespace(faker_locale="en_US"))

    asyncio.run(T._build_ctx_with_vars(T._RequestCtx(), session, None, 7, ""))

    assert captured.get("locale") == "en_US", f"实际传了 {captured.get('locale')!r}"
