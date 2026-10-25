"""BankVariable ORM - 对应 mockplat_bank_variables 表。

数据银行的「变量」资产（对标 Postman 变量管理器，2026-08-29 产品澄清）：
- 手动定义 + 操作捕获写回的变量，模板里统一用 ${vars.global.<name>} 引用
- scope 只表示作用域（global=项目级 / interface=接口级），**不是**命名空间
- 环境分组（dev/test/staging）留待 R2+，MVP scope 只有 global / interface 两个值

同一项目下**同名变量可以有多行**：靠 `api_key` 生成列把槽位分开 ——
global 行 api_key=0，interface 行 api_key=所属 api 的 id，唯一约束是
(project_id, api_key, name) 三元。因此「global 与 interface 同名共存」是允许的，
「两个接口各自同名」也是允许的，只有**同槽同名**才互斥。

`source` 是**受控枚举**（手动 / 自动写入），不是自由文本 —— 见下方常量处的
2026-10-12 收窄理由。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    Computed,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from app.models.types import UTCDateTime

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


# ---------------------------------------------------------------------------
# source 列：受控枚举（2026-10-12 从「写入来源」收窄为「分类」）
# ---------------------------------------------------------------------------
# 0037 引入这一列时的语义是**写入来源**：手动建的是「手动」，mock 捕获写回的是
# 「回写」或**具体操作名**（见 services/project_var_writeback.py）。那个语义有两个
# 用户可见的后果：
#   1. 来源列会出现「测试」「登录接口」这类值——它回答的是「哪个操作写的」，
#      而用户问的是「这东西哪来的」；
#   2. 前端「来源」筛选用的是 SELECT distinct source 动态取选项，项目里没有接口
#      写回的变量时下拉只剩「手动」一项，筛选等于失效。
# 2026-10-12 用户拍定收窄成固定两类，选项恒定、不随数据变化。
#
# ⚠️ 命名代价要说清：「自动写入」不说出是谁写的。排障时「哪个操作改了这个变量」
#    要去**调用日志的步骤明细**（steps_detail 里本来就有 op_name 与捕获变量），
#    不在这张表里。这是用户知情下的取舍（当时备选「接口写入」更准确但更长）。
SOURCE_MANUAL = "手动"
SOURCE_AUTO = "自动写入"
VARIABLE_SOURCES: tuple[str, ...] = (SOURCE_MANUAL, SOURCE_AUTO)


def normalize_source(raw: str | None) -> str:
    """把库里存的 source 归一成枚举值；**永不抛**（读路径要用）。

    为什么需要它而不只是靠数据迁移：迁移前/没跑的库里，`source` 还是操作名
    （0037～2026-10-11 写入的存量行）。放在读取层归一，界面立刻正确，也不依赖
    谁记得执行 alembic —— 两条部署路径其实都不跑它（`docker-entrypoint.sh`
    明写「启动时不再自动迁移」，`dev-start.sh` 直接起 uvicorn），写数据迁移
    等于写一段没人执行的代码。

    判据是「等不等于手动」而不是「等不等于自动写入」：任何非「手动」的存量值
    （操作名、「回写」）都归到自动写入，与 `list_variables` 的筛选口径
    （`source != '手动'`）逐字同解。

    ⚠️ **故意不特例空串**（`''`）：应用层写不出空串（insert 走列默认、update
    走常量），但手改库能。若这里把 `''` 归成手动、筛选却用 `!= '手动'`（空串
    会被判成自动写入），就会出现「列表显示手动、按手动筛不到、按自动写入反而
    筛得到」的自相矛盾。两层共用一个判据比各自补丁更牢。
    """
    return SOURCE_MANUAL if raw == SOURCE_MANUAL else SOURCE_AUTO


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
    # 作用域：global=项目级（手工建的变量默认这个）/ interface=接口级。
    # 环境分组（dev/test/staging）留待 R2+。
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    scope = Column(String(20), nullable=False, default="global", server_default=text("'global'"))
    # interface 作用域时指向所属接口；global 行为 NULL。
    # ⚠️ 声明顺序：api_id 必须先于 api_key（生成列按名字引用它）。
    # ⚠️ **故意不声明 ForeignKey**（2026-10-13 裁决，原 `ForeignKey("mockplat_apis.id",
    #    ondelete="CASCADE")` 作废）：MySQL 8.0 拒绝给 STORED 生成列的基列加**带
    #    CASCADE 的外键**（实测 `(1215, 'Cannot add foreign key constraint')`；裸 FK /
    #    RESTRICT 可通过），而 `conftest.py` 的 `Base.metadata.create_all` 也是
    #    MySQL 测试模式的建表路径（ci.yml:30 的 MySQL 门禁，现 if:false、R1 启用）
    #    —— 留 FK 会让 MySQL 模式整条 error（实测 93 errors）。
    #    去掉 FK 后模型/迁移/mockapi_schema.sql 三面一致（该脚本第 3-4 行本就全项目
    #    不建外键），api 删除时的 interface 行清理改由**应用层唯一负责**：
    #    `services/cascade.py`：删接口走 purge_interface_variables_for_apis
    #    （已接线进 apis.py / tree.py×2 / directories.py / port.py 五处）、
    #    删项目走 cascade_delete_projects。
    #    回归这条约束时请连同 tests/test_bank_variable_cascade.py 一起看
    #    （含走路由的接线用例——函数写好没人调是个测不出来的缺口）。
    api_id = Column(Integer, nullable=True)
    # 生成列（禁写）：把 api_id 的 NULL 归一成 0，好让唯一约束把
    # 「global 同名」和「interface 同名」分到不同槽位上。
    # 直接往 INSERT 里塞这一列会被数据库拒（实测 SQLite: cannot INSERT into
    # generated column），所以 ORM 侧永远不要传它。
    api_key = Column(
        Integer, Computed("COALESCE(api_id, 0)", persisted=True), nullable=True
    )
    # 变量来源：**受控枚举**，只有 SOURCE_MANUAL / SOURCE_AUTO 两个值。
    # 2026-10-12 从「写入来源（操作名）」收窄为「分类」，理由见模块顶部常量处。
    source = Column(
        String(20), nullable=False, default=SOURCE_MANUAL,
        server_default=text("'手动'"),
    )
    description = Column(String(500), nullable=True)
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )
    updated_at = Column(
        UTCDateTime, nullable=False, default=_utcnow, onupdate=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    __table_args__ = (
        # 三元而不是 (project_id, name)：要靠 api_key 把 global(0) 与各接口
        # (api.id) 分成不同槽位，同名才能跨作用域共存。
        UniqueConstraint(
            "project_id", "api_key", "name",
            name="uq_bank_variables_project_api_name",
        ),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<BankVariable({self.id}, {self.name!r}, {self.scope})>"
