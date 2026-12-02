import pytest

from app.config import Settings, get_settings


def test_settings_loads_from_env(monkeypatch):
    monkeypatch.setenv("SIMMOCK_DB_URL", "mysql+aiomysql://u:p@h/d")
    monkeypatch.setenv("SIMMOCK_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("SIMMOCK_JWT_EXPIRES_MIN", "60")
    get_settings.cache_clear()
    s = get_settings()
    assert s.db_url == "mysql+aiomysql://u:p@h/d"
    assert s.jwt_secret == "x" * 32
    assert s.jwt_expires_min == 60
    assert s.bcrypt_rounds == 12


def test_settings_rejects_short_jwt_secret(monkeypatch):
    monkeypatch.setenv("SIMMOCK_DB_URL", "mysql+aiomysql://u:p@h/d")
    monkeypatch.setenv("SIMMOCK_JWT_SECRET", "short")
    get_settings.cache_clear()
    with pytest.raises(ValueError):
        Settings()


def test_settings_rejects_sqlite_url(monkeypatch):
    """应用自身存储已只支持 MySQL：sqlite 连接串必须在启动期被拒。

    为什么这条值得钉：SQLite 曾是开发/测试的默认库，目前应用自身存储
    只支持 MySQL。少了这层校验，``SIMMOCK_DB_URL=sqlite+...`` 会让应用
    带着不支持的存储形态启动并延后到运行时才报错。

    注意范围：被拒的是**应用自身存储**。SQLite 仍是合法的「被查询数据源」
    （数据银行的数据源配置），那条路径走的是 `models/data_source.py`，
    与本字段无关。
    """
    monkeypatch.setenv("SIMMOCK_DB_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("SIMMOCK_JWT_SECRET", "x" * 32)
    get_settings.cache_clear()
    with pytest.raises(ValueError, match="sqlite"):
        Settings()
