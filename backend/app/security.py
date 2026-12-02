"""认证与加密工具：bcrypt 密码哈希 + JWT 签发/解码。

安全策略：
- 密码 hash 用 bcrypt，SHA 族不推荐（太快）
- JWT 用 HS256 对称加密，密钥 jwt_secret 配置
- JWT 解码失败一律返回 None，不暴露错误细节
"""

from datetime import datetime, timedelta, timezone
from jose import JWTError, jwt
from passlib.context import CryptContext

from app.config import get_settings

settings = get_settings()

_BCRYPT_ROUNDS = max(4, min(31, int(settings.bcrypt_rounds)))

# passlib Context。deprecated="auto" 表示旧算法自动走 fallback；
# 因为 passlib 1.7.4 与 bcrypt 5.x 不兼容，我们在 pyproject.toml 固定 bcrypt<5 来规避
pwd_context = CryptContext(
    schemes=["bcrypt"],
    deprecated="auto",
    bcrypt__rounds=_BCRYPT_ROUNDS,
)


def hash_password(plain: str) -> str:
    """把明文密码哈希成 bcrypt 字符串，然后存到 DB 里。

    注意：bcrypt 本身最多只处理 72 字节，更长的密码会被静默截断。
    如果业务需要支持超长密码，应该先用 sha256 预处理一次再丢给 hash_password。
    """
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    """校验明文密码是否与哈希值匹配，返回 True/False。

    passlib 内部自动处理了不同版本 bcrypt hash 的前向兼容。
    """
    return pwd_context.verify(plain, hashed)


def create_access_token(
    subject: str,
    expires_delta: timedelta | None = None,
    session_version: int = 0,
) -> str:
    """签发 JWT Access Token。

    Args:
        subject: JWT 的 sub 声明，一般是 User.username（因为 username 唯一）
        expires_delta: 可选，覆盖全局 jwt_expires_min 配置
        session_version: 签发时用户的会话版本（单点登录用，见 models.User.session_version）。
            调用方不传即 0，与存量 token（无 sv 声明）语义一致。

    JWT 标准字段：
        sub: subject，用户名
        exp: Unix timestamp，过期时间（UTC）
        sv:  session_version，会话版本号；缺失按 0 处理（存量 token 兼容）
    """
    expire = datetime.now(timezone.utc) + (
        expires_delta or timedelta(minutes=settings.jwt_expires_min)
    )
    payload = {"sub": subject, "exp": expire, "sv": session_version}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_token_claims(token: str) -> dict | None:
    """解码并验证 JWT，返回完整 payload（claims）；失败返回 None。

    调用方按需取 sub / sv（会话版本）等声明；sv 缺失按 0 处理，
    与存量 token（本特性上线前签发）语义一致。
    """
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except JWTError:
        return None
