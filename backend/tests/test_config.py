import pytest

from app.config import Settings, get_settings


def test_settings_loads_from_env(monkeypatch):
    monkeypatch.setenv("MOCKAPI_DB_URL", "mysql+aiomysql://u:p@h/d")
    monkeypatch.setenv("MOCKAPI_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("MOCKAPI_JWT_EXPIRES_MIN", "60")
    get_settings.cache_clear()
    s = get_settings()
    assert s.db_url == "mysql+aiomysql://u:p@h/d"
    assert s.jwt_secret == "x" * 32
    assert s.jwt_expires_min == 60
    assert s.bcrypt_rounds == 12


def test_settings_rejects_short_jwt_secret(monkeypatch):
    monkeypatch.setenv("MOCKAPI_DB_URL", "mysql+aiomysql://u:p@h/d")
    monkeypatch.setenv("MOCKAPI_JWT_SECRET", "short")
    get_settings.cache_clear()
    with pytest.raises(ValueError):
        Settings()


def test_settings_rejects_sqlite_url(monkeypatch):
    """应用自身存储已只支持 MySQL：sqlite 连接串必须在启动期被拒。

    为什么这条值得钉：SQLite 曾是开发/测试的默认库（conftest 注入
    ``sqlite+aiosqlite:///:memory:``），2026-10-13 起整条链（迁移/模型/测试
    基线）只支持 MySQL。少了这层校验，``MOCKAPI_DB_URL=sqlite+...`` 会让应用
    带着一个「半支持」的存储形态启动 —— 迁移链早就不认它（0051 起非 MySQL
    dialect 直接 RuntimeError），却要等到跑迁移才炸。

    注意范围：被拒的是**应用自身存储**。SQLite 仍是合法的「被查询数据源」
    （数据银行的数据源配置），那条路径走的是 `models/data_source.py`，
    与本字段无关。
    """
    monkeypatch.setenv("MOCKAPI_DB_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("MOCKAPI_JWT_SECRET", "x" * 32)
    get_settings.cache_clear()
    with pytest.raises(ValueError, match="sqlite"):
        Settings()
