"""应用配置模块。

通过 pydantic-settings 把所有环境变量（前缀 MOCKPLANT_）解析成强类型 Settings 实例。
所有需要读配置的地方都应该调用 get_settings()，它带 lru_cache，全进程只构造一次。

环境变量清单：
    MOCKPLANT_DB_URL          SQLAlchemy 异步连接串，例如 mysql+aiomysql://user:pwd@host:3306/db
    MOCKPLANT_JWT_SECRET      JWT 签名密钥，长度至少 32 字符
    MOCKPLANT_JWT_EXPIRES_MIN JWT 过期时间（分钟），默认 720（12 小时）
    MOCKPLANT_BCRYPT_ROUNDS   bcrypt 加密成本因子，默认 12
"""

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """应用全局配置，所有字段从环境变量或 .env 文件读取。"""

    # env_prefix="MOCKPLANT_" 表示真实环境变量名前缀；env_file=".env" 表示同时支持 .env 文件
    # extra="ignore" 表示忽略未声明的额外环境变量，避免误报错
    model_config = SettingsConfigDict(
        env_prefix="MOCKPLANT_", env_file=".env", extra="ignore"
    )

    # 数据库连接串。必填，无默认值，未设置会启动失败（这是有意为之，避免连错库）
    db_url: str = Field(..., description="SQLAlchemy async URL")

    # JWT 签名密钥。必填，且要求 >=32 字符，防止弱密钥被暴力破解
    jwt_secret: str = Field(..., description="JWT signing secret, >=32 chars")

    # JWT 过期时间（分钟）。默认 12 小时，覆盖一个工作日的开发场景
    jwt_expires_min: int = Field(720, description="JWT lifetime in minutes")

    # bcrypt 成本因子。12 是 OWASP 推荐值；越大越安全但 hash 越慢
    bcrypt_rounds: int = Field(12, description="bcrypt cost factor")

    @field_validator("jwt_secret")
    @classmethod
    def _check_secret(cls, v: str) -> str:
        """校验 JWT 密钥长度，<32 字符直接拒绝启动。"""
        if len(v) < 32:
            raise ValueError("jwt_secret must be at least 32 characters")
        return v


@lru_cache
def get_settings() -> Settings:
    """获取单例配置对象。

    使用 lru_cache 保证全进程只构造一次。测试代码改环境变量后想强制刷新，
    可以调用 get_settings.cache_clear() 清空缓存。
    """
    return Settings()
