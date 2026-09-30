"""BankVariable ORM - 对应 mockplat_bank_variables 表。

数据银行的「变量」资产（对标 Postman 变量管理器，2026-08-29 产品澄清）：
- 手动定义的项目级变量，模板里用 ${vars.project.<name>} 引用
- 操作捕获的变量不落库，是请求期上下文 ${vars.bank.<name>}
- 环境分组（dev/test/staging）留待 R2+，MVP scope 固定为 "project"
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# value 列的容量上限（**字节**，不是字符）
# ---------------------------------------------------------------------------
# value 是 MySQL TEXT，列上限 65535 **字节**。表是 utf8mb4，一个汉字 3 字节、
# emoji 4 字节，所以「按字符数判」会漏：实测 21846 个汉字 = 21846 字符 /
# 65538 字节，能过 60000 字符的闸门，却在 insert 时抛 DataError(1406) 逃成 500。
# 判据必须按字节 —— 手动建/改变量（routers/bank.py）与请求期写回
# （routers/mock.py）**共用本常量**，两处各写一个魔数必然漂移。
VALUE_MAX_BYTES = 65_535


def utf8_size(value: str) -> int | None:
    """值的 UTF-8 字节数；**含孤立代理**（编不出来）时返回 ``None``。

    为什么要 try：``"\\ud800".encode("utf-8")`` 抛 UnicodeEncodeError，而这种 str
    **真的能进到应用里** —— uvicorn 按 UTF-8 解 body，解不出的字节在 Python 里
    就是孤立代理，pydantic 不拦（它是合法 str），一路活到落库前（实测）。
    直接调 ``len(value.encode("utf-8"))`` 判大小，等于把这个 UnicodeEncodeError
    变成新的 500 逃逸口 —— 判据函数必须**永不抛**。
    返回 None 的含义是「这个值根本存不进 utf8mb4 列」，与「太大」同义处理。
    """
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return None


def value_size_facts(value: str) -> str:
    """值的大小事实：「有 N 个字符、M 字节」。

    字符数与字节数**都**报出来：用户是照着字符估算的，只报字节他看不懂差在哪。
    两条路径（手动写/请求期写回）共用，免得两处各写一遍 ``len``。
    """
    size = utf8_size(value)
    if size is None:
        return (
            f"有 {len(value)} 个字符，其中含存不进数据库的字符"
            "（U+D800 一类的孤立代理）"
        )
    return f"有 {len(value)} 个字符、{size} 字节"


def value_size_message(var_name: str, value: str, *, action: str) -> str:
    """值装不进列时的中文报错（vendor-neutral，不出现数据库原文）。

    action 是调用点的语境：手动路径给「的值超长」、写回路径给「因值过大未写回」。
    """
    facts = value_size_facts(value)
    tail = (
        "，请改成正常文本" if utf8_size(value) is None
        else f"，超过单值上限 {VALUE_MAX_BYTES} 字节"
    )
    return f"变量「{var_name}」{action}：值{facts}{tail}"


def value_fits_column(value: str) -> bool:
    """这个值能不能装进 value 列：判据**按字节**，且永不抛。"""
    size = utf8_size(value)
    return size is not None and size <= VALUE_MAX_BYTES


class BankVariable(Base):
    """数据银行变量表。"""

    __tablename__ = "mockplat_bank_variables"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = Column(String(100), nullable=False)
    value = Column(Text, nullable=True)
    # MVP 固定 "project"；预留环境分组
    scope = Column(String(20), nullable=False, default="project")
    # 变量来源（0037）："手动"或写回的操作名
    source = Column(String(20), nullable=False, default="手动")
    description = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_bank_variables_project_name"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<BankVariable({self.id}, {self.name!r}, {self.scope})>"
