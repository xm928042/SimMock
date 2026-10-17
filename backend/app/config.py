"""应用配置模块。

通过 pydantic-settings 把所有环境变量（前缀 MOCKAPI_）解析成强类型 Settings 实例。
所有需要读配置的地方都应该调用 get_settings()，它带 lru_cache，全进程只构造一次。

环境变量清单（前缀 MOCKAPI_；生产部署详见 DEPLOY.md「配置说明」）：
    DB_URL / DB_URL_FILE    数据库连接串（仅 MySQL；文件方式更安全，优先级更高）
    JWT_SECRET              JWT 签名密钥，>=32 字符；生产可留空由 docker-entrypoint 生成
    JWT_EXPIRES_MIN         登录有效期（分钟，默认 720）
    BCRYPT_ROUNDS           bcrypt 成本因子（默认 12）
    ENC_MASTER_KEY          静态加密主密钥（secret_box：数据源密码 / AI api_key 落库
                            加密用；留空回退 jwt_secret，向后兼容既有密文）
    ENC_LEGACY_KEYS         历史主密钥列表（逗号分隔）；主密钥轮换后填旧密钥可解历史密文
    CORS_ORIGINS            生产跨域白名单，逗号分隔（同源部署留空）
    SERVE_STATIC / STATIC_DIR  是否托管前端静态资源及目录
    AI_BASE_URL / AI_API_KEY / AI_MODEL / AI_TIMEOUT_S   AI 助手环境变量兜底
    AI_ALLOW_PRIVATE_URLS   自托管 LLM（内网/127.0.0.1）是否放开私网，默认 false（SSRF 防护）
    TLS_ENABLED / TLS_CERT / TLS_KEY  TLS（HTTPS）配置，用 docker-entrypoint 注入 uvicorn
    LOGIN_RATE_LIMIT        登录限流（默认 10/minute）
"""

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """应用全局配置，所有字段从环境变量或 .env 文件读取。"""

    model_config = SettingsConfigDict(
        env_prefix="MOCKAPI_", env_file=".env", extra="ignore"
    )

    # 数据库连接串。必填（或通过 db_url_file 从文件读取）。
    db_url: str = Field("", description="SQLAlchemy async URL")

    # 数据库连接串文件路径。优先级高于 db_url，用于安全部署（避免明文环境变量）。
    db_url_file: str = Field(default="", description="Path to file containing DB URL")

    # JWT 签名密钥。生产单容器部署时可留空，由 docker-entrypoint.sh 生成。
    jwt_secret: str = Field(..., description="JWT signing secret, >=32 chars")

    # 静态加密主密钥（数据源密码 / AI 配置 api_key 落库加密用）。
    # 留空回退到 jwt_secret（向后兼容既有数据），生产建议独立配置。
    enc_master_key: str = Field(
        default="", description="Static encryption master key for secret_box"
    )
    # 逗号分隔的 legacy 加密主密钥：主密钥轮换后填入旧密钥即可解密历史密文；
    # 尝试顺序 = 当前主密钥 → legacy（越靠前越优先）。
    enc_legacy_keys: str = Field(
        default="", description="Comma-separated legacy encryption master keys"
    )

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

    # ---- AI 助手（OpenAI 兼容协议；三项任一为空则 AI 助手关闭） ----
    # 兼容 DeepSeek / 通义千问 / GLM / Kimi / OpenAI 等提供 /chat/completions 的服务
    ai_base_url: str = Field(
        default="", description="OpenAI 兼容 API base，如 https://api.deepseek.com/v1"
    )
    ai_api_key: str = Field(default="", description="AI 服务 API Key，留空关闭 AI 助手")
    ai_model: str = Field(default="", description="模型名，如 deepseek-chat / qwen-plus")
    ai_timeout_s: int = Field(default=180, description="AI 请求超时（秒）")
    ai_api_format: str = Field(
        default="openai_chat",
        description="AI 协议类型：openai_chat | anthropic | openai_responses（环境变量兜底用）",
    )
    ai_proxy_url: str = Field(
        default="",
        description="AI 出站出口代理，如 http://127.0.0.1:7890（环境变量兜底用）",
    )
    # 自托管 LLM（Ollama/vLLM 常用 127.0.0.1/内网地址）场景可显式放开私网限制；
    # 仅管理员应配置该环境变量，默认关闭（SSRF 防护）
    ai_allow_private_urls: bool = Field(
        default=False, description="允许 AI 配置指向私网/环回地址（自托管 LLM 场景）"
    )
    # 内网 HTTP 回调（模板 http_get/http_post、接口步骤请求）总开关与白名单；
    # 仅管理员应配置，默认关闭（SSRF 防护）。库里已保存优先于环境变量。
    http_allow_private: bool = Field(
        default=False, description="允许内网 HTTP 回调进入白名单判定（默认全拦）"
    )
    http_allowlist: str = Field(
        default="", description="HTTP 回调白名单，逗号分隔（IP/域名/CIDR）"
    )
    # 数据银行 DB / redis 出站总开关与白名单：步骤挂上公开 mock 端点后，
    # 匿名流量会触发成员配置的数据源连接，这里是它的私网守门。刻意不复用
    # http_allow_private/http_allowlist——语义不同，且自托管部署的数据库地址
    # 就在环回上，混到 HTTP 白名单名下运维反直觉。默认全拦（SSRF 防护）。
    db_allow_private: bool = Field(
        default=False, description="允许内网数据源进入白名单判定（默认全拦）"
    )
    db_allowlist: str = Field(
        default="", description="数据源白名单，逗号分隔（IP/域名/CIDR）"
    )
    # sqlite 数据源的 database_name 是本地文件路径，留空=不限制（仅告警）；
    # 填了目录才把路径收敛进去，避免打断存量部署里配了真实路径的数据源。
    sqlite_data_dir: str = Field(
        default="", description="sqlite 数据目录，留空=不限制（仅告警）"
    )

    # 是否启用 TLS（HTTPS）。生产内网部署建议开启；本地开发保持 false（HTTP）。
    tls_enabled: bool = Field(default=False, description="Enable HTTPS/TLS in container")
    tls_cert: str = Field(default="", description="Path to TLS cert PEM")
    tls_key: str = Field(default="", description="Path to TLS key PEM")
    login_rate_limit: str = Field(default="10/minute", description="Login brute-force rate limit")
    # 模板工具（preview/validate/try）的**按用户**限流。默认 600/minute：
    #
    # 数值来历（含一次自我修正，2026-10-18 对抗审计 P1-3）：
    # 编辑器每次 debounce（400ms）发 preview + validate **两个**请求，两者都走
    # 同一个 user.id 桶。关键：debounce 是**合并**的 —— 连续击键只触发一次完整
    # 周期，不是每键一次。所以真实速率上限由 debounce 周期决定：
    #     (60s / 0.4s) × 2 请求 = 300 请求/min
    # 这个上限与击键速度无关（10 键/s 与 2.5 键/s 都是 300），人工不可能超过它。
    # 600 = 上限 × 2，留一倍余量。**审计曾按"10 键/s × 2 × 60 = 1200/min"估算，
    # 那个算法把每次击键当成一次 debounce 触发，忽略了 debounce 正是防这个的**；
    # 我据此一度把默认提到 2400，随后用上面的公式自证那是错的（会让阈值失去意义）。
    #
    # ⚠️ 真正的隐患不在这里：前端 debounce **不取消在途请求**
    # （ExampleEditor.vue 无 AbortController），快速打字会堆积在途请求，
    # 实测 10 个在途并发即出现 render_busy。修法在前端加 abort，不在这里抬阈值。
    #
    # ⚠️ 三个端点**共用**一个桶：它们都走 `run_render` 的同一个 2-worker
    # 渲染池，按请求频率收租才对；换端点绕不过去。
    # `0/单位` = 关闭（与 `template_max_body_mb` 的 0=off 同约定）。
    template_rate_limit: str = Field(
        default="600/minute", description="Template tools per-user rate limit"
    )
    # 请求体大小上限（2026-10-18 并发实测）。模板工具路径默认 8MB：
    # 1MB 模板最坏 JSON 转义约 6 倍 + 请求上下文。0 = 关闭该路径的上限。
    template_max_body_mb: int = Field(
        default=8, description="Max request body MB for /api/v1/template/* (0=off)"
    )
    # 全局请求体上限。默认 0 = 不设限：资源库批量上传合法地可达数百 MB
    # （assets.py：50 文件 × 11MB）。需要时显式打开。
    max_request_body_mb: int = Field(
        default=0, description="Global max request body MB (0=unlimited)"
    )

    @field_validator("db_url")
    @classmethod
    def _resolve_db_url(cls, v: str, info) -> str:
        """解析 db_url：db_url_file 优先；随后做方言与必填校验。"""
        file_path = info.data.get("db_url_file", "")
        if file_path:
            from pathlib import Path
            p = Path(file_path)
            if not p.is_file():
                raise ValueError(f"db_url_file does not exist: {file_path}")
            content = p.read_text().strip()
            if not content:
                raise ValueError(f"db_url_file is empty: {file_path}")
            v = content
        if not v:
            raise ValueError(
                "db_url is required: set MOCKAPI_DB_URL or MOCKAPI_DB_URL_FILE"
            )
        # 应用自身存储只支持 MySQL（2026-10-13 裁决）：迁移链自 0051 起非 MySQL
        # dialect 直接 RuntimeError，模型层的 SQLite 变体也在同批移除。放行
        # sqlite 只会让应用带着"半支持"的存储形态启动，等跑迁移/写库才炸。
        # 注意范围：被拒的是**应用自身存储**；SQLite 仍是合法的"被查询数据源"
        # （数据银行 datasource，见 models/data_source.py），与 db_url 无关。
        if v.startswith("sqlite"):
            raise ValueError(
                "sqlite is not supported for the application's own storage: "
                "MOCKAPI_DB_URL / MOCKAPI_DB_URL_FILE must be a MySQL URL "
                "(e.g. mysql+aiomysql://user:pwd@host:3306/db). SQLite remains "
                "supported only as a queried datasource, not as app storage."
            )
        return v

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
