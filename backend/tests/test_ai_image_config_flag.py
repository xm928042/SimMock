"""`/assistant/config` 必须下发 AI 图片总开关（最终评审 P1）。

守卫要求：配置未配置（两个 return 分支）时也要下发；库里合法/非法值、
大小写真假值与后端上传闸门同口径。前端据此隐藏图片入口，后端仍保留 403。
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.main import app
from app.models.ai_config import AIConfig
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret

URL = "/api/v1/ai/assistant/config"


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    session.add(User(username="alice", password_hash=hash_password("p")))
    await session.commit()


async def _set(session, value: str):
    await session.execute(delete(SystemSetting).where(SystemSetting.key == "ai_image_enabled"))
    session.add(SystemSetting(key="ai_image_enabled", value=value))
    await session.commit()


async def _get():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get(URL, headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("value,expected", [
    ("0", False), ("false", False), ("FALSE", False), ("off", False),
    ("1", True), ("true", True), ("TRUE", True), ("on", True),
    ("yes", True), ("", True),
])
async def test_config_reports_effective_image_switch(session, value, expected):
    await _seed(session)
    await _set(session, value)
    body = await _get()
    assert body["configured"] is False  # 未配置分支也必须带开关
    assert body["image_enabled"] is expected, (value, body)


async def test_config_reports_image_switch_when_ai_is_configured(session):
    """已配置分支同样必须带开关，否则有可用模型时前端读不到 false。"""
    await _seed(session)
    session.add(AIConfig(
        name="sys", scope="system", base_url="https://ai.example.com/v1",
        model="m1", api_key_enc=encrypt_secret("sk"), default_all=True,
    ))
    await session.commit()
    await _set(session, "false")
    body = await _get()
    assert body["configured"] is True
    assert body["image_enabled"] is False


async def test_config_defaults_image_switch_to_enabled(session):
    await _seed(session)
    await session.execute(delete(SystemSetting).where(SystemSetting.key == "ai_image_enabled"))
    await session.commit()
    body = await _get()
    assert body["image_enabled"] is True


async def test_config_reports_image_per_message_limit(session):
    """前端限选必须与上传/绑定闸门同源：默认 6，库里改了就跟着变。"""
    await _seed(session)
    await session.execute(delete(SystemSetting).where(
        SystemSetting.key == "ai_image_per_message_max",
    ))
    await session.commit()
    assert (await _get())["image_per_message_max"] == 6

    session.add(SystemSetting(key="ai_image_per_message_max", value="5"))
    await session.commit()
    assert (await _get())["image_per_message_max"] == 5
