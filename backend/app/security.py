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

# passlib Context。deprecated="auto" 表示旧算法自动走 fallback；
# 因为 passlib 1.7.4 与 bcrypt 5.x 不兼容，我们在 pyproject.toml 固定 bcrypt<5 来规避
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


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


def create_access_token(subject: str, expires_delta: timedelta | None = None) -> str:
    """签发 JWT Access Token。

    Args:
        subject: JWT 的 sub 声明，一般是 User.username（因为 username 唯一）
        expires_delta: 可选，覆盖全局 jwt_expires_min 配置

    JWT 标准字段：
        sub: subject，用户名
        exp: Unix timestamp，过期时间（UTC）
    """
    expire = datetime.now(timezone.utc) + (
        expires_delta or timedelta(minutes=settings.jwt_expires_min)
    )
    payload = {"sub": subject, "exp": expire}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_access_token(token: str) -> str | None:
    """解码并验证 JWT，返回 subject（用户名）。

    失败场景（签名错误、过期、格式非法）全部返回 None。
    注意：这里不做用户存在性校验（那是业务层的事情），只校验 JWT 本身有效。
    """
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        return payload.get("sub")
    except JWTError:
        return None
