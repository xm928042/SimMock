"""只读能力的确定性路由（P1：手册 / 跳转 / 项目查询 / 接口查询）。

为什么先做确定性规则而不是直接让模型选工具：同一句话在任何页面必须走
同一套判定（设计 G2）。规则命中不了才落到手册问答，由模型整理答案。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# 别名 → 前端 router 里真实存在的路由名（见 frontend/src/router.ts）。
# 注意：手册没有路由（它是抽屉），所以「打开手册」不在这里——走手册问答。
NAV_ROUTES: dict[str, str] = {
    "项目列表": "projects",
    "审计": "audit",
    "用户管理": "users",
    "设置": "settings",
}

_NAV_VERBS = ("打开", "跳到", "跳转", "去", "看看", "进入")
_QUERY_WORDS = ("哪些", "列表", "我的", "查", "有什么", "多少")

# 写能力意图词（确定性规则，与 C2 导航同构）：
# 创建项目用**模式**而不是整串：旧词表只认「创建项目/新建项目/建个项目/
# 建项目/创建一个项目」五种，动词与「项目」之间插个量词/修饰词就漏
# （「新建一个测试项目」），同义词也漏（「新增/加/建」）。实测用户说
# 「新增一个项目…」落进手册问答，模型按提示词回答「我不能直接替你创建
# 或修改数据」——产品明明能做，用户看到的却是拒绝（2026-11-02）。
#
# 两条模式分工：
# - 多字动词（创建/新建/新增/建立/添加/搞/弄/整）允许 8 字以内的修饰
#   （「创建一个新项目」「新增一个订单中心项目」）；
# - 单字动词（加/建）只允许量词，且「加」排除 参加/增加/追加/附加 等
#   复合词——否则「参加项目」「增加项目预算」都会弹创建卡（审计实测）。
# 动词必须在「项目」之前：「项目新增了哪些接口」不是创建意图。
_CREATE_MULTI_RE = re.compile(
    r"(?:创建|新建|新增|建立|添加)"
    r"(?:一个|个|一|1|两|几)?[^，。；,;:：]{0,16}?项目"
)
# 口语动词必须紧贴量词/项目，不能把「整理项目」「整合项目」「搞懂项目」
# 误读成创建指令。正式动词允许中间修饰语；口语分支不允许自由吞字符。
_CREATE_CASUAL_RE = re.compile(r"(?:搞|弄|整)(?:一个|个|一|1)?项目")
# 单字动词必须独立出现；排除「创建/新建/新增/添加」内部的尾字，
# 否则前面的否定词被正式动词分支拒绝后，会被这里从子串重新命中。
_CREATE_SINGLE_RE = re.compile(
    r"(?<![参增追附叠外强创新添])"
    r"(?:加|建(?!议|设|成))"
    r"(?:一个|个)?[^，。；,;:：]{0,6}?项目"
)
# 「开个项目」是可接受的创建口语，但不能从「打开/公开/离开」里截取「开」。
_CREATE_OPEN_RE = re.compile(
    r"(?<![打公离])开(?:一个|个|一|1)[^，。；,;:：]{0,4}?项目"
)
_CREATE_NEGATED_PREFIX_RE = re.compile(
    r"(?:并不是|并非|并不|不是|不会|未必|不要|不需要|不必|不想|不打算|不希望|"
    r"不可能|无须|无需|不用|禁止|避免|别|勿|不|不应|不该|不能|不可|不可以|暂不|不准备|从不)"
    r"(?:再|去|帮我|帮忙|给我|替我|为我|继续)*$"
)
_CREATE_NON_ACTION_PREFIX_RE = re.compile(
    r"(?:建议|推荐|研究|讨论|了解|说明|解释|介绍|讲解|查看|搜索|查询|"
    r"询问|问问|回顾|复盘|整理|关于|正在|已经|已|刚刚|刚才|曾经|"
    r"此前|之前|完成了|已完成|当前在|正准备)"
    r"(?:一下|一下是否|一下怎么|你|我|这件事|此事)?$"
)
# 「…项目」后面接这些成分时是名词短语、说明或问句，不是创建指令。
_CREATE_OBJECT_SUFFIXES = (
    "组", "成员", "文档", "依赖", "字段", "变量", "接口", "流程", "规则",
    "规范", "按钮", "日志", "缓存", "页面", "名称", "会议", "模板", "说明",
    "需求", "预算", "计划", "进度", "列表", "详情", "设置", "配置", "信息",
    "管理", "培训", "后", "前", "里", "中", "的", "有", "在", "需", "要",
    "难", "吗", "呢", "之", "会", "是否", "能否", "可否", "是不是",
    "要不要", "需不需要", "能不能", "功能", "描述", "教程", "指南", "代码",
    "结构", "组件", "结果", "失败", "成功", "权限", "条件", "限制", "步骤",
    "方法", "入口", "是什么", "如何", "为什么", "原因", "思路", "项目",
)


def _looks_like_create_project(text: str) -> bool:
    """创建项目意图：明确动词 + 项目，排除否定、讨论、已发生状态和名词短语。

    所有过滤均限定在当前分句，确保「不要创建项目；请新建一个项目」仍可命中
    后半句的明确指令。每个候选都单独检查，避免第一个名词短语吞掉后续真指令。
    """
    patterns = (
        _CREATE_MULTI_RE,
        _CREATE_CASUAL_RE,
        _CREATE_SINGLE_RE,
        _CREATE_OPEN_RE,
    )
    for pattern in patterns:
        for match in pattern.finditer(text):
            prefix = text[:match.start()]
            clause_prefix = re.split(r"[，。；,;:：\n!?！？]", prefix)[-1].strip()
            if (
                _CREATE_NEGATED_PREFIX_RE.search(clause_prefix)
                or _CREATE_NON_ACTION_PREFIX_RE.search(clause_prefix)
            ):
                continue
            suffix = text[match.end():].lstrip()
            # 标点后的描述仍属于同一候选的后缀（「新增项目，为什么…」），
            # 不能因逗号打断 startswith 检查而把问句误认成创建。
            suffix = suffix.lstrip("，。；,;:： 　")
            # 字段赋值是创建指令的一部分（「新增项目，名称叫 X」），不是
            # 「项目名称规范」这类名词短语；只有字段名后跟赋值连接词才放行。
            field_assignment = any(
                suffix.startswith(field)
                and suffix[len(field):].startswith(("叫", "为", "是", ":", "：", " "))
                for field in ("项目名称", "项目名字", "项目名", "名称", "名字")
            )
            if field_assignment or not suffix.startswith(_CREATE_OBJECT_SUFFIXES):
                return True
    return False


_DELETE_VERBS = ("删除", "删掉", "删了", "移除")
_DELETE_OBJECTS = ("项目", "接口", "变量", "api", "示例")
_DELETE_FILLERS = ("这个", "那个", "一下", "把", "的", "这个变量", "个")
# C4 意图：与 C8 同口径——名词 + 动词**同时**出现才算，问句已在上面排掉。
# 旧表是整串匹配（"生成响应模板"），「生成一个响应模板」「帮我写个响应模板」
# 这类中间带量词/助词的常见说法全都漏掉，只有逐字对齐才命中。
_TEMPLATE_NOUNS = ("模板", "响应体")
_TEMPLATE_VERBS = ("生成", "写", "修复", "改", "优化", "补", "做")
# C5 意图（前置步骤）：必须排在 C4 之前——「给模板加前置步骤」同时含
# 「模板」与「前置步骤」，按 C4 先判会去生成响应体，那是另一件事。
# 动词表比 C4 宽：「加/挂/配/编排」是这类需求的自然说法。
_PRE_STEP_NOUNS = ("前置步骤", "前置操作", "前序步骤", "前置处理",
                   "数据银行操作", "银行操作")
_PRE_STEP_VERBS = ("生成", "写", "修复", "改", "优化", "补", "做",
                   "加", "挂", "配", "设置", "编排", "调整")
# C8 意图（M-3 后续）：名词 + 动词**同时**出现才算，且问句已在上面排掉。
# 单看「SQL」会把「SQL 怎么写」也吞掉（那是问手册，不是让我改）。
_SQL_NOUNS = ("sql", "查询语句")
# 「调整/更新」也算 SQL 动词：它们只在 update 语境里出现，缺了会让
# 「调整 SQL 让它只返回一列」掉进手册问答（实测）。
_SQL_VERBS = ("生成", "写", "修复", "改", "优化", "补", "调整", "更新")
# C8 的 create / update 之分（2026-10-30）：同样命中 SQL 意图时，
# 「把…改成」「修改一下」是**改已有操作**，「生成/写一个」是新建。
# 判错的代价很实：用户说改，助手给 create 卡，确认后多出第二条操作，
# 原来那条没动——「确认 A 实际执行 B」。
_SQL_UPDATE_HINTS = ("改成", "改为", "修改", "调整", "更新",
                     "换个写法", "优化一下")

_WRITE_NEGATION_RE = re.compile(
    r"(?:并不是|并非|并不|不是|不会|未必|不要|不需要|不必|不想|不打算|不希望|"
    r"不可能|无须|无需|不用|禁止|避免|别|勿|不应|不该|不能|不可|不可以|暂不|"
    r"不准备|从不|不(?!但))"
)
_WRITE_NON_ACTION_START_RE = re.compile(
    r"^\s*(?:我)?(?:建议|推荐|研究|讨论|了解|说明|解释|介绍|讲解|查看|搜索|"
    r"查询|询问|问问|回顾|复盘|整理|关于|正在|已经|已|刚刚|刚才|曾经|此前|"
    r"之前|完成了|已完成|当前在|正准备)"
)

def _has_unnegated_verb(clause: str, verbs: tuple[str, ...], *, case_insensitive: bool = False) -> bool:
    """该分句是否包含正向动作动词；否定、讨论和已发生描述不算写指令。"""
    haystack = clause.lower() if case_insensitive else clause
    candidates = [(haystack.find(v.lower() if case_insensitive else v), v)
                  for v in verbs if (v.lower() if case_insensitive else v) in haystack]
    for position, _verb in sorted(candidates):
        prefix = clause[:position].strip()
        if (_WRITE_NEGATION_RE.search(prefix)
                or _CREATE_NON_ACTION_PREFIX_RE.search(prefix)
                or _WRITE_NON_ACTION_START_RE.search(clause)):
            continue
        return True
    return False

def _has_write_intent(text: str, nouns: tuple[str, ...], verbs: tuple[str, ...],
                      *, case_insensitive: bool = False) -> bool:
    """名词与动作必须出现在同一分句，且动作不是否定/讨论/回顾。"""
    for clause in re.split(r"[，。；,;:：\n!?！？]", text):
        haystack = clause.lower() if case_insensitive else clause
        if any((n.lower() if case_insensitive else n) in haystack for n in nouns):
            if _has_unnegated_verb(clause, verbs, case_insensitive=case_insensitive):
                return True
    return False


@dataclass(frozen=True)
class Capability:
    name: str
    action: str
    description: str


CAPABILITIES: dict[str, Capability] = {
    "manual_answer": Capability("manual_answer", "read", "按手册回答并给锚点链接"),
    "navigate": Capability("navigate", "read", "跳到指定页面"),
    "query_projects": Capability("query_projects", "read", "列出用户可见的项目"),
    "query_apis": Capability("query_apis", "read", "列出项目内的接口"),
}


@dataclass(frozen=True)
class Plan:
    capability: str
    args: dict[str, Any] = field(default_factory=dict)


def plan_capability(message: str, context: dict[str, Any] | None = None) -> Plan:
    text = (message or "").strip()
    ctx = context or {}
    lowered = text.lower()

    # 0) 写能力意图（优先于读类：用户说「创建」时不会是想问「怎么创建」——
    #    问句会带「怎么/如何/能不能」，先排掉））
    # 问句先排掉写意图。**只放问句标记，不要放「有什么/有哪些/哪里/
    # 是什么」**：这些词是统一前置门，加进来会把「删除有什么风险的变量」
    # 「生成模板，字段有什么都行」「写个 SQL 查有哪些订单」一起排掉
    # （2026-11-02 审计实测 11 条回归）。「创建项目在哪」这类问句由创建
    # 分支自己的 _CREATE_OBJECT_SUFFIXES 判定。
    is_question = any(
        w in text for w in (
            "怎么", "如何", "能不能", "能否", "是否", "可否", "是不是",
            "要不要", "需不需要", "会不会", "吗", "?", "？",
        )
    )
    if not is_question:
        if _looks_like_create_project(text):
            return Plan("create_project", extract_project_form(text))
        if (_has_write_intent(text, _PRE_STEP_NOUNS, _PRE_STEP_VERBS)
                # 含 SQL 名词时让给 C8：「生成银行操作的 SQL」「改一下银行
                # 操作的 SQL」说的是改 SQL 内容，不是挑前置步骤。C5 只能
                # 选 op_id，被劫持时用户会拿到一张毫无意义的前置步骤卡
                # （审计 I-3，实测三句全被吞）。
                and not any(n in lowered for n in _SQL_NOUNS)):
            if ctx.get("api_id"):
                return Plan("generate_pre_steps", {"api_id": ctx["api_id"]})
            return Plan("manual_answer", {"query": text})
        if _has_write_intent(text, _TEMPLATE_NOUNS, _TEMPLATE_VERBS, case_insensitive=True):
            if ctx.get("api_id"):
                return Plan("generate_template", {"api_id": ctx["api_id"]})
            # 缺目标：回落手册（给候选/引导到接口页，不猜——Task 3 口径）
            return Plan("manual_answer", {"query": text})
        # C8：SQL 名词 + 动词同时出现。问句已在上面的 is_question 排掉，
        # 所以「SQL 怎么写」不会到这里。放在删除之前：删除分支要求对象
        # 在枚举里（项目/接口/变量/示例），与 SQL 不重叠。
        if _has_write_intent(text, _SQL_NOUNS, _SQL_VERBS, case_insensitive=True):
            sql_mode = (
                "update"
                if any(h in text for h in _SQL_UPDATE_HINTS)
                else "create"
            )
            return Plan("generate_sql", {"keyword": text, "sql_mode": sql_mode})
        # 删除意图按分句检查：否定/讨论句不弹危险操作卡；多种对象类型同句
        # 出现时不猜目标类型（例如「删项目里的接口」不能选一个类型硬执行）。
        for clause in re.split(r"[，。；,;:：\n!?！？]", text):
            verb_positions = [
                (clause.find(v), v) for v in _DELETE_VERBS if v in clause
            ]
            if not verb_positions:
                continue
            verb_pos, _verb = min(verb_positions)
            prefix = clause[:verb_pos].strip()
            if (_CREATE_NEGATED_PREFIX_RE.search(prefix)
                    or _CREATE_NON_ACTION_PREFIX_RE.search(prefix)):
                continue
            keyword = extract_delete_keyword(clause)
            # 对象类型只从关键词之前的短语判断，不能把目标自身的名字当对象词：
            # 「删除变量 api_key」里的 api 是变量名，不是 API 对象类型。
            keyword_at = clause.find(keyword) if keyword else -1
            object_hint = clause[:keyword_at] if keyword_at >= 0 else clause
            object_types: list[str] = []
            if "变量" in object_hint:
                object_types.append("bank_variable")
            if "项目" in object_hint:
                object_types.append("project")
            if ("接口" in object_hint or
                    re.search(r"(?<![A-Za-z0-9_-])api(?![A-Za-z0-9_-])", object_hint, re.I)):
                object_types.append("api")
            if len(object_types) != 1:
                continue
            return Plan("delete_targets", {
                "keyword": keyword,
                "object_type": object_types[0],
            })

    # 1) 导航：动词 + 目标别名同时出现才算（避免「设置怎么配」被当成跳转）
    if any(verb in text for verb in _NAV_VERBS):
        for alias, route in NAV_ROUTES.items():
            if alias in text:
                return Plan("navigate", {"route": route})

    wants_list = any(word in text for word in _QUERY_WORDS)
    # 2) 接口查询优先于项目查询：「这个项目有哪些接口」问的是接口
    if wants_list and ("接口" in text or "api" in lowered):
        return Plan("query_apis", {
            "keyword": text,
            "project_id": ctx.get("project_id"),
        })
    # 3) 项目查询
    if wants_list and "项目" in text:
        return Plan("query_projects", {"keyword": text})
    # 4) 兜底：当手册问答
    return Plan("manual_answer", {"query": text})


# 创建项目表单提取（Task 5 口径：提不出 → None，上层给表单状态，不猜值）。
_CODE_TOKEN_RE = r"[a-zA-Z][a-zA-Z0-9_-]{2,49}"
_CODE_AFTER = ("编码", "code", "code:")
_NAME_QUOTED = ("「", "『", '"', "「")
_NAME_AFTER = ("名称", "名字", "name", "叫")


def extract_delete_keyword(text: str) -> str:
    """从删除意图消息里提取定位关键词（Task 8 C7 接线）。

    「删除变量 t7delvar」→ t7delvar；「把 g1 这个变量删掉」→ g1。
    剥掉动词、对象词与口语填充词后剩下的 token；剩下的仍是对象词本身
    （「删除这个接口」）→ 空串——上层无定位词不给卡，回手册让用户点名
    （D15 不猜：零个或多个匹配都不替用户决定删什么）。
    """
    import re as _re

    # API 路径以 `/` 开头；不能先剥标点再取 token，否则 `/users` 会变成
    # `users`，与库里的 Api.path 永远不相等（唯一匹配因此静默回落手册）。
    path_match = _re.search(r"/[^\s，。；,;!?！？]+", text)
    if path_match:
        path = path_match.group(0).rstrip("，。；,;!?！？")
        if path:
            return path

    out = text
    for w in (*_DELETE_VERBS, "把", "个", "这个", "那个", "一下", "这个变量",
              *_DELETE_OBJECTS):
        out = out.replace(w, " ")
    out = out.strip()
    # 剩下的优先取英文/数字 token（变量名/项目编码形态）；纯中文残余不算
    # 定位词（「订单中心」这类名称交回手册问答更稳，名称定位靠重读比对）。
    m = _re.search(r"[A-Za-z0-9_][A-Za-z0-9_-]*", out)
    return m.group(0) if m else ""


def extract_project_form(text: str) -> dict[str, Any]:
    """从创建意图消息里提取 code/name；提不出的字段为 None。"""
    import re as _re

    lowered = text.lower()
    code: str | None = None
    name: str | None = None

    # code：优先「编码/code」关键词后面的 token
    for kw in ("编码", "code"):
        idx = lowered.find(kw)
        if idx >= 0:
            m = _re.search(_CODE_TOKEN_RE, text[idx + len(kw):])
            if m:
                code = m.group(0)
                break
    # 兜底：正文里第一个独立英文 token（「创建项目 demo_x」形态）。
    # 只在**名称关键词之前**找：没有「编码/code」时，「新增一个项目名为
    # test0101 的项目」里的 test0101 是名称不是编码，按表单契约
    # （提不出 → None，不猜值，Task 5 口径）不能拿来当 code。
    if code is None:
        name_positions = [
            pos for kw in ("名称", "名字", "name", "名为", "叫")
            if (pos := lowered.find(kw)) >= 0
        ]
        limit = min(name_positions) if name_positions else len(text)
        m = _re.search(_CODE_TOKEN_RE, text[:limit])
        if m:
            token = m.group(0)
            # 排除关键词本身（code/code: 命中上面的分支；api/ai 等泛词不算）
            if token.lower() not in ("code", "api", "ai"):
                code = token

    # name：引号名优先
    for lq, rq in (("「", "」"), ("『", "』"), ('"', '"')):
        i = text.find(lq)
        if i >= 0:
            j = text.find(rq, i + len(lq))
            if j > i:
                name = text[i + len(lq):j]
                break
    # 「名称 X」「名称叫 X」「叫 X」形态（X 到句尾/标点为止）。
    # 2026-11-01 实测：用户自然写法是「名称 AI验收项目」（空格而非冒号），
    # 旧实现只认「名称：/名称叫」，于是 name=None，确认卡显示「—」且 apply 必失败。
    if name is None:
        # 「名为 X」是自然说法（「新增一个项目名为 test0101 的项目」），
        # 旧表只有「名称/名字/name/叫」，这类消息的 name 恒为 None。
        for kw in ("名称", "名字", "name", "名为", "叫"):
            idx = text.lower().find(kw)
            if idx >= 0:
                rest = text[idx + len(kw):]
                # 剥掉分隔符与「是/为/叫」等口语连接词；再取到标点/空白为止
                rest = _re.sub(r"^[\s：:是为叫]+", "", rest)
                # 取到标点/空白/「的」为止：无空格写法「名为test0101的项目」
                # 不能把「的项目」一起吞进 name（2026-11-02 审计实测）。
                m = _re.match(r"([^，。,.;；!！?？\s的]{1,100})", rest)
                if m and m.group(1):
                    name = m.group(1).strip()
                    break

    return {"code": code, "name": name}
