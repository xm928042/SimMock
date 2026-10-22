"""ApiExample ORM 模型 - 对应 api_examples 表。

一个 API 下可以挂多个响应样本（example）：
- match_headers / match_query：可选的"路由到该 example"的条件
- is_default：条件全空的 default 是纯兜底；全部候选按条件精确度统一排序，
  精确度并列时非 default 优先（详见 docs/user-manual.md §12）
- response_body：模板字符串，M3 接入 Jinja2/JSON 模板引擎执行
- response_delay：毫秒级人工延迟（保留为兼容字段，已被 delay_strategy 替代）
- delay_strategy / delay_min / delay_max：M17 引入的延迟策略
  * none            不延迟
  * fixed           固定 delay_min ms
  * random_max     0~delay_max ms 均匀随机
  * random_range   delay_min~delay_max ms 均匀随机
  * weak_network    弱网模拟（默认 800~3000 ms 范围）
- asset_delivery：模板级资源展示方式（2026-10-09），**三态**
  * NULL            继承资源库那一行的 delivery
  * inline          本模板引用的资源直接预览
  * attachment      本模板引用的资源强制下载
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)
from app.models.types import UTCDateTime
from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class ApiExample(Base):
    """API 响应样本表。"""

    __tablename__ = "mockplat_api_examples"

    id = Column(Integer, primary_key=True)
    api_id = Column(
        Integer,
        ForeignKey("mockplat_apis.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = Column(String(100), nullable=False, default="默认响应")
    # 匹配条件；字典存储，比较时大小写处理在路由引擎里做
    match_headers = Column(JSON, nullable=True)
    match_query = Column(JSON, nullable=True)
    # 请求体匹配条件：{"field.path": {"operator": "equalTo|contains|matches|exists", "value": "..."}}
    match_body = Column(JSON, nullable=True)
    # 路由模式：all=全部条件同时满足（默认），any=任一条件满足
    match_mode = Column(String(8), nullable=False, default="all", server_default="all")
    # 路径参数匹配条件：{"id": {"operator": "equalTo", "value": "123"}}
    # 仅 template/regex 接口能提取 path_params，其它接口下恒为空
    match_path_params = Column(JSON, nullable=True)
    # 上游响应引用（0053/0054）：保存时由 ORM 事件扫描 response_body/headers
    # 得到 [{"kind":"api"|"example","id":12}, ...]，运行时直接读，**不再每请求扫描**
    # （扫描是免认证热路径上最大的 CPU 放大源，第 13 轮审计多轮 P2 的根因）。
    upstream_refs = Column(JSON, nullable=True)
    # 数据银行前置步骤（2026-08-29）：[{"op_id": 5}, ...] —— 渲染前按序执行
    # 数据银行操作（db_query/http_request），产出按 capture_rules 注入
    # ${vars.global.*}；失败返回 pre_steps_failed 错误。内联步骤后续扩展。
    pre_steps = Column(JSON, nullable=True)

    status_code = Column(Integer, nullable=False, default=200)
    response_headers = Column(JSON, nullable=True)
    response_body = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    # M18：响应格式（json/xml/html/text），与"响应模板"上方的格式标签直接对应。
    # 该字段决定运行时的 Content-Type 优先级——在用户没有显式写 Content-Type
    # 响应头时，按此字段派发 CT（json→application/json, xml→application/xml,
    # html→text/html, text→text/plain）。NULL 表示老数据未设置，走旧兜底。
    response_format = Column(String(16), nullable=True)
    # 资源引用（2026-09-30）：body 里静态 `asset:<id>` 的 id 列表，**服务端维护的
    # 派生列**。存在的唯一理由是「谁引用了这个资源」要能一次查出来 —— 用
    # LIKE '%asset:12%' 反查会在 MEDIUMTEXT 上做 GB 级扫描（每行可达 16MB）。
    # 不进 example_versions.SNAPSHOT_FIELDS：派生列，回滚时随 body 重新推导。
    #
    # ⚠️ **`none_as_null=True` 是承重的，不是随手加的**：`sa.JSON` 默认把 Python
    # `None` 序列化成 JSON 字面量 `null`（**非 SQL NULL**），于是
    # `WHERE asset_refs IS NULL` 永远不命中 —— 实测对这样的行返回 0。
    # 影响面：迁移 0042 的 backfill 与 `find_unreconciled_examples()` 自检都以
    # `IS NULL` 作条件，那两条会**静默失效**（「查不出问题」不等于「没问题」）。
    # 它是 bind 处理标志，**不影响 DDL**（编译出来仍是 `asset_refs JSON`），
    # 所以 0042 迁移与 mockapi_schema.sql 不需要跟着改。
    asset_refs = Column(JSON(none_as_null=True), nullable=True)
    response_delay = Column(Integer, nullable=False, default=0)
    # M17：延迟策略字段。delay_strategy 非空且默认 'none'
    delay_strategy = Column(String(20), nullable=False, default="none")
    delay_min = Column(Integer, nullable=True)
    delay_max = Column(Integer, nullable=True)
    is_default = Column(Boolean, nullable=False, default=False)
    sort_order = Column(Integer, nullable=False, default=0, index=True)

    created_at = Column(UTCDateTime, default=_utcnow)

    # 模板级资源展示方式（2026-10-09）：让**同一个响应模板**覆盖资源库里的
    # delivery 设置 —— 资源库里「直接显示」，某个只想拿它当下载附件的接口，
    # 在模板上写一行即可，不必去改全局的资源。
    #
    # ## 必须是**三态**（NULL 不能收敛成 'inline'）
    #
    # | 值 | 含义 |
    # |---|---|
    # | `NULL`      | 继承资源库那一行的 delivery（默认，绝大多数用户要的就是它）|
    # | `'inline'`  | 这个接口直接预览 |
    # | `'attachment'` | 这个接口强制下载 |
    #
    # 若把「未设置」与「设置成预览」合并进同一列，就再也区分不出「用户没管过」
    # 与「用户明确要预览」—— 而版本回滚、脏库排查、以及前端「这项被覆盖了吗」
    # 的提示全都依赖这个区别。所以列宽给 10（'attachment' 是 10 个字符），
    # 不用更短的别名去做「省空间的合并」。
    #
    # ## 为什么排在**表末尾**
    #
    # MySQL 的 `ALTER TABLE ... ADD COLUMN` 只能追加：插在中间会让本列的物理
    # 位置与 `mockapi_schema.sql` 的列序对不上，而 AGENTS.md 要求
    # 「模型 / 迁移 / 全量 DDL」三处逐字段一致 —— 列序是其中最容易漏的一项。
    # 同理，它排在 `created_at` **之后**：时间戳列是全仓约定放在末尾的。
    asset_delivery = Column(String(10), nullable=True)

    # ---- 场景 / 故障注入 / 有状态（0057，WP6）--------------------------------
    # scenario：NULL/空 = 默认场景；非空 = 只在请求场景匹配时参选。
    # 场景来源优先级见 services/mock_state.resolve_scenario：
    # 请求头（项目可配）> query __scenario > 项目 active_scenario。
    scenario = Column(String(50), nullable=True)
    # fault_type：none/error/timeout/abort/malformed；fault_config 存参数
    # （error_rate、status_code、body 等），校验在 schemas/example.py。
    fault_type = Column(String(20), nullable=False, default="none", server_default="none")
    fault_config = Column(JSON, nullable=True)
    # state_ops：[{"name": "n", "op": "inc|set", "value": 1}, ...]；
    # 命中模板后按序原子写 mockplat_counters，再把 state 注入模板上下文。
    state_ops = Column(JSON, nullable=True)

    # ---- 断言 / 校验请求（0058，WP9）---------------------------------------
    # assertions：[{source:"status"|"header"|"body", path, op, expected}]，≤20 条。
    assertions = Column(JSON, nullable=True)
    # test_request：{method,path,headers,query,body}；为空时 verify 按 match_* 推导。
    test_request = Column(JSON, nullable=True)
    # 0059：由未命中透传自动录制（前端显示徽标；手工编辑后仍保留标记）
    is_recorded = Column(Boolean, nullable=False, default=False, server_default="0")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ApiExample({self.id}, api={self.api_id}, name={self.name!r})>"


# ⚠️ **派生列的维护点在本文件末尾，不在各写入点**。
# `asset_refs` 是 `response_body` 的派生物（见 app/services/asset_refs.py 的
# 模块 docstring）。写成「每个写入点手写一行 `ex.asset_refs = ...`」的话，
# 现在 7 个写入点（创建/更新/克隆、API 克隆、版本回滚、端口导入、回收站还原）
# 每漏一处就静默打开一个「删掉正在被引用的资源」的口子 —— 而且症状是运行时
# 坏图，不是保存时报错，极难查。属性 set 事件一次兜全，加载时不触发（读路径零开销）。
#
# 放在这里是因为「这一列由谁维护」的归属地就是模型本身：任何 import 到本模块
# 的代码都自动带上这个不变量，不依赖某个路由有没有 import 到服务。
# 代价是 app.models → app.services 这条边，因此 asset_refs 模块**不得**在模块级
# import app.models（会成环）—— 它内部的模型 import 全在函数体内。
from app.services.asset_refs import install_asset_refs_listener as _install_refs

_install_refs()
