import os
import pytest


def test_settings_loads_from_env(monkeypatch):
    monkeypatch.setenv("MOCKPLANT_DB_URL", "mysql+aiomysql://u:p@h/d")
    monkeypatch.setenv("MOCKPLANT_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("MOCKPLANT_JWT_EXPIRES_MIN", "60")
    from app.config import get_settings
    s = get_settings()
    assert s.db_url == "mysql+aiomysql://u:p@h/d"
    assert s.jwt_secret == "x" * 32
    assert s.jwt_expires_min == 60
    assert s.bcrypt_rounds == 12


def test_settings_rejects_short_jwt_secret(monkeypatch):
    monkeypatch.setenv("MOCKPLANT_DB_URL", "mysql+aiomysql://u:p@h/d")
    monkeypatch.setenv("MOCKPLANT_JWT_SECRET", "short")
    from app.config import get_settings, Settings
    # clear cache to force reload
    get_settings.cache_clear()
    with pytest.raises(ValueError):
        Settings()
