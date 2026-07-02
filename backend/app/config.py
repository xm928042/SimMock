"""应用配置模块。

通过 pydantic-settings 把所有环境变量（前缀 MOCKAPI_）解析成强类型 Settings 实例。
所有需要读配置的地方都应该调用 get_settings()，它带 lru_cache，全进程只构造一次。

环境变量清单：
    MOCKAPI_DB_URL          SQLAlchemy 异步连接串，例如 mysql+aiomysql://user:pwd@host:3306/db
    MOCKAPI_JWT_SECRET      JWT 签名密钥，长度至少 32 字符。生产单容器部署时
                            不设置则由 docker-entrypoint.sh 自动生成一次并持久化。
    MOCKAPI_JWT_EXPIRES_MIN JWT 过期时间（分钟），默认 720（12 小时）
    MOCKAPI_BCRYPT_ROUNDS   bcrypt 加密成本因子，默认 12
    MOCKAPI_CORS_ORIGINS    生产环境允许的跨域来源，逗号分隔；同源部署时留空
    MOCKAPI_SERVE_STATIC    是否托管前端静态资源（生产单容器场景为 true）
    MOCKAPI_STATIC_DIR      静态资源目录（默认 /app/static，配合 SERVE_STATIC 使用）
"""

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """应用全局配置，所有字段从环境变量或 .env 文件读取。"""

    model_config = SettingsConfigDict(
        env_prefix="MOCKAPI_", env_file=".env", extra="ignore"
    )

    # 数据库连接串。必填。
    db_url: str = Field(..., description="SQLAlchemy async URL")

    # JWT 签名密钥。生产单容器部署时可留空，由 docker-entrypoint.sh 生成。
    jwt_secret: str = Field(..., description="JWT signing secret, >=32 chars")

    # JWT 过期时间（分钟）。默认 12 小时。
    jwt_expires_min: int = Field(720, description="JWT lifetime in minutes")

    # bcrypt 成本因子。12 是 OWASP 推荐值。
    bcrypt_rounds: int = Field(12, description="bcrypt cost factor")

    # 跨域允许来源。同源部署留空；跨域调试可填 "http://localhost:5173" 等。
    cors_origins: str = Field(
        default="", description="CORS allowlist, comma-separated origins"
    )

    # 是否托管前端静态资源（生产单容器模式）
    serve_static: bool = Field(
        default=False, description="Serve frontend build under this app"
    )

    # 静态资源目录（生产镜像里前端产物挂在 /app/static）
    static_dir: str = Field(
        default="/app/static", description="Directory of frontend dist"
    )

    @field_validator("jwt_secret")
    @classmethod
    def _check_secret(cls, v: str) -> str:
        """校验 JWT 密钥长度，<32 字符直接拒绝启动。"""
        if len(v) < 32:
            raise ValueError("jwt_secret must be at least 32 characters")
        return v

    @property
    def cors_origins_list(self) -> list[str]:
        """把 comma-separated 字符串转成列表；空字符串返回空列表。"""
        raw = (self.cors_origins or "").strip()
        if not raw:
            return []
        return [item.strip() for item in raw.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    """获取单例配置对象。

    使用 lru_cache 保证全进程只构造一次。测试代码改环境变量后想强制刷新，
    可以调用 get_settings.cache_clear() 清空缓存。
    """
    return Settings()
