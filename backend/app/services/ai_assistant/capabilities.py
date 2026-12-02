"""只读能力的确定性路由（P1：手册 / 跳转 / 项目查询 / 接口查询）。

为什么先做确定性规则而不是直接让模型选工具：同一句话在任何页面必须走
同一套判定（设计 G2）。规则命中不了才落到手册问答，由模型整理答案。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.services.ai_assistant.log_diagnosis import (
    looks_like_call_log_query,
    parse_log_query_args,
)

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

# 明确拒绝类请求：不进入手册检索，避免把无关小节和引用一并展示给用户。
# 只拦最明确的一类（成人内容）；其余范围外请求仍由 system prompt 的
# 停止规则处理，不在这里扩张成不受限的内容分类器。
_DISALLOWED_RE = re.compile(
    r"(?:黄片|色情|成人网站|裸照|裸聊|约炮|porn(?:ography)?|nsfw)",
    re.I,
)


def _looks_like_disallowed_request(text: str) -> bool:
    return bool(_DISALLOWED_RE.search(text))


# 能力总览：问「你能做什么」不是手册知识问题，而是要求一份介绍。
# 若走 manual_answer，模型会按检索到的手册小节写成「依据 23.1…」，并把
# 所有检索节都挂成「参考手册」chip。这里单独识别，
# 由 runner 生成确定性的两段式回答，不调模型、不带引用。
# 只认面向助手本身的问法；「这个接口能做什么」是问接口，不在此列。
_CAPABILITY_OVERVIEW_RE = re.compile(
    r"(?:你|您)(?:都|还|到底)?(?:能|能够|可以|会)(?:帮我|给我|为我)?"
    r"(?:做|干)(?:些|点|什么|哪些|啥|嘛)"
    r"|(?:你|您)(?:都|还)?(?:有|具备)(?:些|哪些|什么)?(?:能力|功能|本领)"
    r"|(?:你|您)(?:都|还)?会(?:些|点|什么|哪些|啥|嘛)"
    r"|(?:你|您)擅长(?:什么|哪些|啥)"
    r"|(?:你|您)的(?:能力|功能)(?:是)?(?:什么|哪些)"
    r"|what\s+(?:can|could)\s+you\s+(?:do(?:\s+for\s+me)?|help(?:\s+me)?(?:\s+with)?)"
      r"\s*[?.!]?\s*$"
    r"|how\s+can\s+you\s+help(?:\s+me)?\s*[?.!]?\s*$"
    r"|what\s+you\s+can\s+do\s*[?.!]?\s*$"
    r"|what\s+are\s+you\s+able\s+to\s+do\s*[?.!]?\s*$"
    r"|what\s+(?:are\s+your\s+(?:capabilities|functions)|do\s+you\s+do)"
      r"\s*[?.!]?\s*$"
    r"|what\s+are\s+you\s+capable\s+of\s*[?.!]?\s*$",
    re.I,
)

# 复合问句的分句符。只切显式的第二意图，不切「还有」——「你还有什么能力」
# 里的「还有」是能力问法本身的一部分。
_CAPABILITY_CLAUSE_SPLIT_RE = re.compile(
    r"[，。；,;:：!?！？\n]|以及|并且|然后|顺便"
)
# 寒暄/道谢类分句不构成第二个意图。
_CAPABILITY_FILLER_ONLY_RE = re.compile(
    r"^(?:请问|你好|您好|嗨|哈喽|在吗|我想知道|我想问一下|想问一下|"
    r"帮我|告诉我|谢谢|多谢|感谢|好的|嗯|哦|呀|呢|啊|吧|吗|嘛|的|了|啦|哈|"
    r"[\s，。；,;:：!?！？~～.·、])*$"
)
# 「你能做什么样的接口 / 你能做什么项目」问的是交付物，不是能力介绍。
_CAPABILITY_TRAILING_OBJECT_RE = re.compile(
    r"^\s*(?:样|的|项目|接口|模板|变量|数据源|数据银行|资源库|SQL)", re.I,
)
# 「我不想 / 别问我」不是提问；「我不知道你能做什么」仍算提问。
_CAPABILITY_NEGATED_RE = re.compile(
    r"(?:不想知道|别问|不要问|不用问|无需问)[^。！？!?，,；;]{0,12}$"
)
# 「这个接口你能做什么」问的是接口；带「在/页/里」的页面语境仍算能力介绍。
_CAPABILITY_OBJECT_PREFIX_RE = re.compile(
    r"(?:这个|那个|该|当前|此)?"
    r"(?:接口|项目|模板|变量|数据源|数据银行|资源库|错误信息|错误|手册|文档)"
    r"[^，。；,;:：!?！？\n]{0,6}$"
)
_CAPABILITY_PREFIX_LOCATIVE_RE = re.compile(r"(?:在|于|页|里|中|上|下)")


def _looks_like_capability_overview(text: str) -> bool:
    """是否在问助手本身；句中出现能力问法不等于自我介绍。

        同一句里还有修改/生成/页面编辑时，能力总览必须让位。
        引述别人话、明确不想知道、问交付物（「什么样的接口」）
        也不该命中。
    """
    match = _CAPABILITY_OVERVIEW_RE.search(text)
    if match is None:
        return False
    prefix = text[:match.start()].rstrip()
    suffix = text[match.end():]
    # 引用别人的话（错误信息/文档里写着「你能做什么」）不是自我介绍。
    if (prefix.endswith(("「", "『", '"', "“", "'"))
            or suffix.lstrip().startswith(("」", "』", '"', "”", "'"))):
        return False
    if _CAPABILITY_NEGATED_RE.search(prefix):
        return False
    if _CAPABILITY_TRAILING_OBJECT_RE.match(suffix):
        return False
    if (_CAPABILITY_OBJECT_PREFIX_RE.search(prefix)
            and not _CAPABILITY_PREFIX_LOCATIVE_RE.search(prefix)):
        return False
    parts = _CAPABILITY_CLAUSE_SPLIT_RE.split(text)
    if len(parts) > 1:
        for part in parts:
            if not part.strip():
                continue
            if _CAPABILITY_OVERVIEW_RE.search(part):
                continue
            if _CAPABILITY_FILLER_ONLY_RE.match(part.strip()):
                continue
            return False
    return True

# 写能力意图词（确定性规则，与 C2 导航同构）：
# 创建项目用**模式**而不是整串：旧词表只认「创建项目/新建项目/建个项目/
# 建项目/创建一个项目」五种，动词与「项目」之间插个量词/修饰词就漏
# 「新增一个项目…」落进手册问答，模型按提示词回答「我不能直接替你创建
#
# 两条模式分工：
# - 多字动词（创建/新建/新增/建立/添加/搞/弄/整）允许 8 字以内的修饰
#   （「创建一个新项目」「新增一个订单中心项目」）；
# - 单字动词（加/建）只允许量词，且「加」排除 参加/增加/追加/附加 等
# 复合词——否则「参加项目」「增加项目预算」都会弹创建卡。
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
    r"|(?:昨[天日晚夜]|前天|上(?:周|星期)[一二三四五六日天]?|上个?月)"
    r"\s*(?:[上下]午|早上|中午|晚上|夜里)?\s*(?:就|早就|已经?)?\s*$"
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
# 英文删除请求里的动词、范围虚词与前序动作词。按词边界（忽略大小写）
# 剥离后，剩下的才是用户点名的目标；否则首个 ASCII token 往往是
# `Delete`/`named`/`last`/`release`，会把「显式名称」误判成会话回指。
_EN_DELETE_STOPWORDS = (
    "delete", "deleting", "deleted", "remove", "removing", "removed",
    "drop", "dropping", "dropped", "undo", "revert", "withdraw", "roll",
    "back", "the", "a", "an", "named", "called", "from", "in", "on", "at",
    "for", "to", "of", "last", "previous", "release", "version", "old",
    "older", "current", "this", "that", "these", "those", "all", "any",
    "some", "one", "conversation", "task", "operation", "step", "request",
    "what", "you", "we", "your", "our", "me", "us", "just", "created",
    "added", "did", "done", "previously", "earlier",
)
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
# C8 的 create / update 之分：同样命中 SQL 意图时，
# 「把…改成」「修改一下」是**改已有操作**，「生成/写一个」是新建。
# 原来那条没动——「确认 A 实际执行 B」。
_SQL_UPDATE_HINTS = ("改成", "改为", "修改", "调整", "更新",
                     "换个写法", "优化一下")

# C4 追问：先让助手生成/改过响应模板，随后用户用
# 「你可以替我修改吗」「需要更多的 Fake 字段」这类**不带目标名词**的
# 追问继续下指令。只看当前句必然落进手册问答：要么问句门（「吗」）
# 直接排掉写意图，要么名词与动词不在同一分句。用户收到的回答是
# 「我不能直接替你修改」——产品明明有 C4 的 diff/确认/撤销链路。
#
# 判据是四件事同时成立，历史只用来补「目标」，不用来补「动作」：
#   1. 页面上下文有 api_id（没有确定目标就不猜，回手册引导）；
#   2. 模板话题出现在当前句或最近往来里（模板/响应体/html/faker…）；
#   3. 当前句有改写动作，且不在「已改完」的分句里；
#   4. 不是知识问句、也不是别的写目标（项目/接口名/变量/前置/SQL/删除…）。
# 第 4 条是防劫持：把「改模板名称」「加前置条件查数据库」当 C4 处理，
# 用户确认后改的是响应体，不是他说的东西——比拒绝更糟。
_FOLLOWUP_ACTION_RE = re.compile(
    r"(?:修改|改成|改为|改一?下|调整|优化|补充|增加|添加|更新|换成|换一|"
    r"重做|再来|丰富|多加|去掉|删掉|"
    r"(?<![参追附叠外强添更])加(?:上|入|点|些)?)"
)
_MORE_FIELDS_RE = re.compile(
    r"(?:更多|再多|多加|多来|多给|多补)[^，。；,;:：\n]{0,10}?"
    r"(?:字段|参数|fake|faker|数据)", re.I,
)
_FOLLOWUP_TOPIC_WORDS = ("模板", "响应体", "响应内容", "html", "faker", "fake")
# 「帮我/替我/可以/能不能」是请求语气；没有它时，带「吗/？」的句子
# 视为纯提问（「改吗」目标不明，交回手册）。
_FOLLOWUP_REQUEST_RE = re.compile(
    r"(?:帮我|替我|给我|帮忙|请你|麻烦|能否|能不能|可不可以|可以|直接|顺便)"
)
_FOLLOWUP_KNOWLEDGE_RE = re.compile(
    r"(?:怎么|如何|为什么|是什么|什么是|介绍|解释|区别|风险|注意|原理|"
    r"教程|文档|手册|有哪些|有什么)"
)
# 「我改好/已经修改了」是已发生描述，「建议/讨论/整理」是讨论，都不是
# 指令。按分句剔除，避免同句后半段的真请求被一起丢掉
# （「已经改完了，再帮我加两个字段」后半句仍应命中）。
_FOLLOWUP_NON_ACTION_RE = re.compile(
    r"(?:已经?|刚刚|刚才|此前|之前|曾经|完成了|已完成)"
    r"(?:修改|改成|改为|改|调整|优化|补充|增加|添加|更新|生成|写|做|修复|换|弄|搞)"
    r"|(?:修改|改成|改为|改|调整|优化|补充|增加|添加|更新|生成|写|做|修复|换|弄|搞)"
    r"(?:好|完|了|过)"
    r"|(?:建议|推荐|研究|讨论|了解|说明|解释|介绍|讲解|查看|搜索|查询|"
    r"询问|问问|回顾|复盘|整理|关于|正在|正准备)"
)
# 模板之外的写目标：出现就让给对应能力，C4 追问不得劫持。
_FOLLOWUP_OTHER_TARGET_RE = re.compile(
    r"(?:项目|接口(?:名|名称|路径|方法)?|路径|method|变量|前置|数据库|sql|"
    r"删除|权限|账号|用户|配置|模型|名称|名字)",
    re.I,
)
# bank_op 页面上的「其他写目标」：与模板版一致，但**去掉 sql**——SQL 本身
# 就是操作弹窗要改的目标（「再优化一下 SQL」不是别的写目标）。
_BANK_OP_PAGE_OTHER_TARGET_RE = re.compile(
    r"(?:项目|接口(?:名|名称|路径|方法)?|路径|method|变量|前置|数据库|"
    r"删除|权限|账号|用户|配置|模型|名称|名字)",
    re.I,
)


def _looks_like_template_refinement(
    text: str,
    ctx: dict[str, Any],
    history: list[dict[str, str]] | None,
) -> bool:
    """当前句是否是「继续改刚才那个响应模板」的追问（详见上方常量注释）。"""
    if not _explicit_target(ctx):
        return False
    if _FOLLOWUP_OTHER_TARGET_RE.search(text):
        return False
    # 目标可以来自当前句或最近 6 条往来；每条截断，避免把整段长回答
    # 反复拼进来（判定只需要「话题出现过」）。
    topic_text = text + "\n" + "\n".join(
        (item.get("content") or "")[:1500] for item in (history or [])[-6:]
    )
    lowered_topic = topic_text.lower()
    if not any(
        (word in lowered_topic) if word.isascii() else (word in topic_text)
        for word in _FOLLOWUP_TOPIC_WORDS
    ):
        return False
    action_clauses = [
        clause for clause in re.split(r"[，。；,;:：\n!?！？]", text)
        if clause.strip() and not _FOLLOWUP_NON_ACTION_RE.search(clause)
    ]
    has_action = any(
        _FOLLOWUP_ACTION_RE.search(clause) or _MORE_FIELDS_RE.search(clause)
        for clause in action_clauses
    )
    if not has_action:
        return False
    if _FOLLOWUP_KNOWLEDGE_RE.search(text):
        return False
    if re.search(r"[吗?？]", text) and not _FOLLOWUP_REQUEST_RE.search(text):
        return False
    return True


# 页面先验的知识问句门：只认明确的祈使标记。`_FOLLOWUP_REQUEST_RE` 里的
# 裸「可以/直接/顺便」会把纯提问放行（「可以怎么优化」「可以告诉我怎么
# 优化吗」都会被升级成生成卡），所以知识词命中时必须出现真正的请求语气。
_PAGE_EDIT_REQUEST_RE = re.compile(
    r"(?:帮我|替我|给我|帮忙|请你|麻烦|能否|能不能|可不可以)"
)


def _looks_like_page_edit(text: str) -> bool:
    """当前句是否像「在某个编辑页里继续改」的请求（目标由 page_state 补）。

    与 :func:`_looks_like_template_refinement` 共用动作词表，但**不要求**
    消息里出现目标名词：编辑器的 ``api_id``、数据银行操作的 ``operation_id``
    由 page_state 提供（「再丰富一点」「再优化一下」本身不含目标）。
    知识问句（「怎么改」）没有显式祈使语气时不算编辑指令。
    """
    action_clauses = [
        clause for clause in re.split(r"[，。；,;:：\n!?！？]", text)
        if clause.strip() and not _FOLLOWUP_NON_ACTION_RE.search(clause)
    ]
    if not any(
        _FOLLOWUP_ACTION_RE.search(clause) or _MORE_FIELDS_RE.search(clause)
        for clause in action_clauses
    ):
        return False
    if (_FOLLOWUP_KNOWLEDGE_RE.search(text)
            and not _PAGE_EDIT_REQUEST_RE.search(text)):
        return False
    return True


# 显式创建/删除/导航：这些请求必须交给 V2 规划器或对应能力，不能让生成
# 预路由用同句里的模板/SQL 动词把它抢走（「创建一个接口并生成模板」）。
_PAGE_WRITE_OBJECTS = r"(?:项目|接口|响应模板|示例|数据银行|资源库|变量)"
# 创建口径与 `_CREATE_MULTI_RE` 对齐（创建/新建/新增/建立/添加）。口语
# 「搞/弄/整」必须紧贴量词（否则「整理接口」会被误读）；单字「加/建」
# 排除 参加/增加/追加/附加 与 建议/建设/建成 等复合词。
_PAGE_EXPLICIT_CREATE_RE = re.compile(
    r"(?:创建|新建|新增|建立|添加)"
    r"(?:一个|个|一|1|两|几)?[^，。；,;:：]{0,6}?"
    + _PAGE_WRITE_OBJECTS
    + r"|(?:搞|弄|整)(?:一个|个|一|1)?" + _PAGE_WRITE_OBJECTS
    + r"|(?<![参增追附叠外强创新添])(?:加|建(?!议|设|成))"
      r"(?:一个|个|一|1)?[^，。；,;:：]{0,6}?" + _PAGE_WRITE_OBJECTS
)
# 删除对象：模板类必须确认删的是模板本身——「删掉模板里的字段」是编辑器
# 内的合法改模板请求（删字段），不是删除模板，因此模板后不能紧跟定位/
# 所属成分（里/中/内/上/下/之/的）。
_PAGE_DELETE_VERB_RE = "(?:" + "|".join(map(re.escape, _DELETE_VERBS)) + ")"
_PAGE_EXPLICIT_DELETE_RE = re.compile(
    _PAGE_DELETE_VERB_RE + r".{0,6}(?:项目|接口|示例|数据银行|资源库|变量)"
    r"|" + _PAGE_DELETE_VERB_RE + r".{0,6}(?:这个|该|整个|当前)?(?:响应模板|模板)"
    r"(?![里中内上下之的])"
)
_PAGE_EXPLICIT_NAV_RE = re.compile(
    r"(?:打开|跳转|进入|切到|回到).{0,6}(?:项目|接口|模板|数据银行|工作台|设置)"
)


def _explicit_write_or_nav(text: str) -> bool:
    """消息是否在明确要求创建/删除/跳转。

    含「前置步骤/后置步骤」时例外：它描述的正是生成链路本身
    （「给接口加前置步骤」），此时「接口」不是新的写目标。
    """
    if "前置步骤" in text or "后置步骤" in text:
        return False
    if _is_mixed_log_request(text):
        return True
    return any(
        _is_action_request(clause, match.group(), position=match.start())
        for clause in _action_clauses(text)
        for pattern in (_PAGE_EXPLICIT_CREATE_RE, _PAGE_EXPLICIT_DELETE_RE, _PAGE_EXPLICIT_NAV_RE)
        for match in pattern.finditer(clause)
    )


_WRITE_NEGATION_RE = re.compile(
    r"(?:并不是|并非|并不|不是|不会|未必|不要|不需要|不必|不想|不打算|不希望|"
    r"不可能|无须|无需|不用|禁止|避免|别|勿|甭|不应|不该|不能|不可|不可以|暂不|"
    r"不准备|从不|还没|没有|尚未|不(?!但))"
)
_WRITE_NON_ACTION_START_RE = re.compile(
    r"^\s*(?:我)?(?:只是)?(?:建议|推荐|研究|讨论|了解|说明|解释|介绍|讲解|查看|搜索|"
    r"查询|询问|问问|回顾|复盘|整理|关于|正在|已经|已|刚刚|刚才|曾经|此前|"
    r"之前|完成了|已完成|当前在|正准备)"
)

def _has_unnegated_verb(
    clause: str, verbs: tuple[str, ...], *, case_insensitive: bool = False,
    position: int | None = None,
) -> bool:
    """该分句是否包含正向动作动词；可用候选原文位置核查其前缀语境。"""
    haystack = clause.lower() if case_insensitive else clause
    candidates = ([(position, "")] if position is not None else [
        (haystack.find(v.lower() if case_insensitive else v), v)
        for v in verbs if (v.lower() if case_insensitive else v) in haystack
    ])
    for position, _verb in sorted(candidates):
        prefix = clause[:position].strip()
        # 正反问语气不是否定（「能不能帮我删除」）；真正的「不能删除」仍拒绝。
        prefix = re.sub(r"能不能|可不可以|要不要|需不需要|用不用|该不该", "能否", prefix)
        # 提醒语气不是否定（「别忘了新建一个接口」）；真正的「别新建」仍拒绝。
        prefix = re.sub(r"别忘|不要忘|不用忘|别漏", "记得", prefix)
        if (_WRITE_NEGATION_RE.search(prefix)
                or _CREATE_NON_ACTION_PREFIX_RE.search(prefix)
                or _WRITE_NON_ACTION_START_RE.search(clause)
                or re.search(r"(?:被|最近|历史)\s*$", prefix)
                or re.search(
                    r"\b(?:not|never|cannot|no\s+need\s+to|"
                    r"(?:don|can|won|shouldn|doesn|didn)['’]?t)\b",
                    prefix, re.I,
                )):
            continue
        return True
    return False

_ACTION_QUOTED_RE = re.compile(r'「[^」\r\n]*」|『[^』\r\n]*』|“[^”\r\n]*”|"[^"\r\n]*"')
_ACTION_INQUIRY_RE = re.compile(
    r"何时|什么时候|问问|告诉我|\b(?:what|how|why|when|explain)\b", re.I,
)


def _action_context_text(text: str) -> str:
    """仅为意图证据遮蔽引号内容；不改原请求、目标提取或规划器输入。"""
    return _ACTION_QUOTED_RE.sub(lambda match: " " * len(match.group()), text)


def _action_clauses(text: str) -> list[str]:
    """分句只看引号外标点，但保留原文目标（例如 打开「接口详情」）。"""
    clauses, start = [], 0
    for match in _CAPABILITY_CLAUSE_SPLIT_RE.finditer(_action_context_text(text)):
        clauses.append(text[start:match.start()])
        start = match.end()
    return [*clauses, text[start:]]


def _is_action_request(clause: str, marker: str, *, position: int | None = None) -> bool:
    """Router 和显式能力模式共用的正向动作语境，不拥有另一套动作词表。"""
    from app.services.ai_assistant.log_diagnosis import (
        _COUNT_RE, _DIAG_RE, _ISSUE_RE, _LOG_NOUN_RE, _http_evidence_text,
    )

    position = clause.lower().find(marker.lower()) if position is None else position
    if position < 0 or clause[position:position + len(marker)].lower() != marker.lower():
        return False
    clause = _action_context_text(clause)
    if not clause[position:position + len(marker)].strip():
        return False
    if not _has_unnegated_verb(clause, (marker,), case_insensitive=True, position=position):
        return False
    prefix, suffix = clause[:position], clause[position + len(marker):]
    if _FOLLOWUP_KNOWLEDGE_RE.search(prefix) or _ACTION_INQUIRY_RE.search(prefix):
        return False
    if _FOLLOWUP_KNOWLEDGE_RE.search(clause) and not _PAGE_EDIT_REQUEST_RE.search(clause):
        return False
    if marker == "调用":
        tail = _http_evidence_text(suffix).lstrip()
        if (_DIAG_RE.search(prefix) or _LOG_NOUN_RE.match("调用" + tail)
                or _ISSUE_RE.match(tail) or _COUNT_RE.match(tail)
                or (_COUNT_RE.search(prefix) and tail.startswith("成功"))
                or re.match(r"(?:方式|方法|数量)", tail)):
            return False
    return True


def _is_mixed_log_request(text: str) -> bool:
    """日志半句不能吞掉另一动作；含糊编辑也保留完整规划/澄清资格。"""
    if not looks_like_call_log_query(text):
        return False
    from app.services.ai_assistant.v2.router import classify_intent

    intent = classify_intent(message=text)
    return intent.kind in {"write", "execute", "generate"} or intent.matched_rule == "ambiguous_write"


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
    "capability_overview": Capability(
        "capability_overview", "read", "能力总览：能做什么与写操作边界"),
    "manual_answer": Capability("manual_answer", "read", "按手册回答并给锚点链接"),
    "refuse": Capability("refuse", "read", "明确拒绝类请求的固定边界回答"),
    "navigate": Capability("navigate", "read", "跳到指定页面"),
    "query_projects": Capability("query_projects", "read", "列出用户可见的项目"),
    "query_apis": Capability("query_apis", "read", "列出项目内的接口"),
    "query_call_logs": Capability(
        "query_call_logs", "read",
        "按时间范围汇总调用日志并定位异常（默认跨全部可见项目）",
    ),
}

# /v2/plan 预路由直接短路的三类生成能力。前置步骤没有 generation 字段：
# 补充示例浮层只服务模板（C4）与 SQL（C8）生成。
GENERATION_CAPABILITIES: tuple[str, ...] = (
    "generate_template", "generate_pre_steps", "generate_sql",
)


@dataclass(frozen=True)
class Plan:
    capability: str
    args: dict[str, Any] = field(default_factory=dict)


def _explicit_target(ctx: dict[str, Any]) -> int | None:
    """C4/C5 写目标：**只认显式门**。

        target_api_id 由 /stream 入口解析 target_client_id → bundle 可见 api
        条目后注入；裸 ``api_id`` 顶层键保留兼容（V2 内部/旧链路），但前端
        context 白名单已不再产它——即「前端随手给 api_id」的旧
        通道自然关闭。两者都缺 → None（不写，回手册）。
    """
    value = ctx.get("target_api_id")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    legacy = ctx.get("api_id")
    if isinstance(legacy, int) and not isinstance(legacy, bool) and legacy > 0:
        return legacy
    return None


def _positive_int(value: Any) -> int | None:
    """严格正整数（bool 是 int 子类，必须排除）。"""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def plan_capability(
    message: str,
    context: dict[str, Any] | None = None,
    *,
    history: list[dict[str, str]] | None = None,
) -> Plan:
    text = (message or "").strip()
    ctx = context or {}
    lowered = text.lower()

    # 明确拒绝类请求优先于一切能力：不能因为句中出现「生成/模板」等词
    # 就把它送进手册检索或生成链路。
    if _looks_like_disallowed_request(text):
        return Plan("refuse", {"query": text})

    # 能力总览优先于手册兜底：这是「介绍你自己」，不是「查手册」。
    # 放在 C4 追问之前：它不依赖历史目标，也不该被模板名词劫持。
    # 同句里还有明确写/导航时让给真实请求（「你能做什么，帮我建个项目」
    # 要的是建项目，不是自我介绍）。
    if _looks_like_capability_overview(text) and not _explicit_write_or_nav(text):
        return Plan("capability_overview", {"query": text})

    # 在生成追问/页面先验之前保留混合请求，避免只处理日志或模板半句。
    if _is_mixed_log_request(text):
        return Plan("manual_answer", {"query": text})

    # C4 追问优先于问句门：这类句子多为「你可以替我修改吗」的是非问句，
    # 会被下面的 is_question 一律排掉。判定自身已排除知识问句与别的写目标。
    if _looks_like_template_refinement(text, ctx, history):
        return Plan("generate_template", {"api_id": _explicit_target(ctx)})

    #    问句会带「怎么/如何/能不能」，先排掉））
    # 问句先排掉写意图。**只放问句标记，不要放「有什么/有哪些/哪里/
    # 是什么」**：这些词是统一前置门，加进来会把「删除有什么风险的变量」
    # 「生成模板，字段有什么都行」「写个 SQL 查有哪些订单」一起排掉
    # 。「创建项目在哪」这类问句由创建
    # 分支自己的 _CREATE_OBJECT_SUFFIXES 判定。
    from app.services.ai_assistant.v2.router import classify_intent

    action_requested = classify_intent(message=text).kind in {"write", "execute", "generate"}
    is_question = any(
        w in text for w in (
            "怎么", "如何", "能不能", "能否", "是否", "可否", "是不是",
            "要不要", "需不需要", "会不会", "吗", "?", "？",
        )
    )
    polite_delete = action_requested and _has_write_intent(text, _DELETE_OBJECTS, _DELETE_VERBS)
    if not is_question or polite_delete:
        if _looks_like_create_project(text):
            return Plan("create_project", extract_project_form(text))
        if (_has_write_intent(text, _PRE_STEP_NOUNS, _PRE_STEP_VERBS)
                # 含 SQL 名词时让给 C8：「生成银行操作的 SQL」「改一下银行
                # 操作的 SQL」说的是改 SQL 内容，不是挑前置步骤。C5 只能
                # 选 op_id，被劫持时用户会拿到一张毫无意义的前置步骤卡
                and not any(n in lowered for n in _SQL_NOUNS)):
            if _explicit_target(ctx):
                return Plan("generate_pre_steps", {"api_id": _explicit_target(ctx)})
            return Plan("manual_answer", {"query": text})
        if _has_write_intent(text, _TEMPLATE_NOUNS, _TEMPLATE_VERBS, case_insensitive=True):
            if _explicit_target(ctx):
                return Plan("generate_template", {"api_id": _explicit_target(ctx)})
            # 缺目标：回落手册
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
            # 「最近删除的接口有哪些」「查看被删除的接口」是查询历史，不是
            # 祈使删除；只有明确的执行请求才弹删除卡。
            if (re.search(r"(?:被|已|已经|曾经|刚刚|最近|历史)\s*(?:删除|删掉|移除)", clause)
                    and not re.search(r"(?:帮我|请|麻烦|给我)\s*(?:删除|删掉|移除)", clause)):
                continue
            # 「删除接口 /orders 的调用记录」问的是调用日志/记录，不是删接口。
            # 交给后面的日志诊断（只读），绝不生成删除接口的确认卡。
            # 先去掉空白与零宽字符再匹配：「调用 记录」「调用​记录」
            # 仍然是在问日志，不能靠插字符绕过。
            # 按**整句**归一化：分句切点本身可能就是「调用\n记录」的换行。
            # 复合句「删除接口，然后查看调用记录」会因此让给日志诊断——
            # 方向是安全（不误删），用户重说一次即可。
            flat_all = re.sub(r"[\s\u200b-\u200f\u2060\ufeff]+", "", text)
            if any(noun in flat_all for noun in (
                    "调用记录", "调用日志", "请求日志", "访问日志",
                    "错误日志", "异常日志")):
                continue
            if not _has_unnegated_verb(clause, _DELETE_VERBS):
                continue
            keyword = extract_delete_keyword(clause)
            # 从整句中剔除定位关键词后判断对象类型：对象词可能出现在目标前
            # （「删除变量 t7」），也可能出现在目标后（「把 g1 这个变量删掉」）。
            # 先剔除目标可避免「删除变量 api_key」把变量名中的 api 误判为 API。
            object_hint = clause.replace(keyword, "", 1) if keyword else clause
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

    # 2) 调用日志诊断：必须排在接口/项目列表查询之前。裸「查」会把
    #    「帮我排查接口调用异常」误判成 query_apis，再拿当前 project_id
    #    当查询范围——实拍缺陷就是模型围绕当前项目编造「0 条记录」。
    #    全局/当前目标只是意图，可见性校验在 log_diagnosis 里做。
    if looks_like_call_log_query(text):
        return Plan("query_call_logs", parse_log_query_args(text))

    wants_list = any(word in text for word in _QUERY_WORDS)
    # 3) 接口查询优先于项目查询：「这个项目有哪些接口」问的是接口
    if wants_list and ("接口" in text or "api" in lowered):
        return Plan("query_apis", {
            "keyword": text,
            "project_id": ctx.get("project_id"),
        })
    # 4) 项目查询
    if wants_list and "项目" in text:
        return Plan("query_projects", {"keyword": text})
    # 5) 兜底：当手册问答
    return Plan("manual_answer", {"query": text})


def plan_capability_with_page(
    message: str,
    context: dict[str, Any] | None = None,
    *,
    history: list[dict[str, str]] | None = None,
    page_state: dict[str, Any] | None = None,
) -> Plan:
    """在 :func:`plan_capability` 之上叠加页面先验（page_state hints）。

    ``page_state`` 是 ``page_state_hints`` 的产物（键是 ``page_kind`` 而非
    ``kind``）。页面先验**只在**基础判定落到 ``manual_answer`` 时生效：
    编辑器里的「再丰富一点」、操作弹窗里的「再优化一下」本身没有目标
    名词，只能由页面补 ``api_id`` / ``operation_id``。

    先验不是覆盖：显式创建/删除/导航优先，基础结果是 ``generate_*`` 时也
    降级为手册问答，交给 V2 规划器（/stream 的 C4/C5/C8 复用同一入口）。
    """
    text = (message or "").strip()
    plan = plan_capability(message, context, history=history)
    explicit_write_or_nav = _explicit_write_or_nav(text)
    if explicit_write_or_nav and plan.capability in GENERATION_CAPABILITIES:
        return Plan("manual_answer", {"query": text})

    state = page_state if isinstance(page_state, dict) else {}
    page_kind = state.get("page_kind")
    # 显式写/导航优先：页面先验不得覆盖（「删掉示例」「创建一个接口」）。
    # 只读页面也不提供「继续编辑」先验；真正的写权限门在 /stream。
    if (not explicit_write_or_nav and not state.get("readonly")
            and _looks_like_page_edit(text)):
        if plan.capability == "manual_answer" and page_kind == "example_editor":
            project_id = _positive_int(state.get("project_id"))
            api_id = _positive_int(state.get("api_id"))
            if (project_id is not None and api_id is not None
                    and not _FOLLOWUP_OTHER_TARGET_RE.search(text)):
                return Plan("generate_template", {"api_id": api_id})
        elif plan.capability == "manual_answer" and page_kind == "bank_op":
            if not _BANK_OP_PAGE_OTHER_TARGET_RE.search(text):
                operation_id = _positive_int(state.get("operation_id"))
                return Plan("generate_sql", {
                    "keyword": text,
                    "sql_mode": (
                        "update" if operation_id is not None else "create"
                    ),
                })
    # 基础判定已经是 SQL 生成时，页面的 operation_id 才是 update/create
    # 的权威来源（消息里的「改成」只说明改，不说明改哪条）。
    if plan.capability == "generate_sql" and page_kind == "bank_op":
        operation_id = _positive_int(state.get("operation_id"))
        plan.args["sql_mode"] = "update" if operation_id is not None else "create"
    return plan


# 创建项目表单提取。
_CODE_TOKEN_RE = r"[a-zA-Z][a-zA-Z0-9_-]{2,49}"
_CODE_AFTER = ("编码", "code", "code:")
_NAME_QUOTED = ("「", "『", '"', "「")
_NAME_AFTER = ("名称", "名字", "name", "叫")


def extract_delete_keyword(text: str) -> str:
    """从删除意图消息里提取定位关键词。

        「删除变量 t7delvar」→ t7delvar；「把 g1 这个变量删掉」→ g1。
        剥掉动词、对象词与口语填充词后剩下的 token；剩下的仍是对象词本身
        （「删除这个接口」）→ 空串——上层无定位词不给卡，回手册让用户点名
    """
    import re as _re

    # API 路径以 `/` 开头；不能先剥标点再取 token，否则 `/users` 会变成
    # `users`，与库里的 Api.path 永远不相等（唯一匹配因此静默回落手册）。
    path_match = _re.search(r"/[^\s，。；,;!?！？]+", text)
    if path_match:
        path = path_match.group(0).rstrip("，。；,;!?！？")
        if path:
            return path

    # `named/called/名为/叫` 后面是用户点名的目标，优先于通用剥离。
    # 先取它，避免目标名恰好撞上范围词（如 API 名为 `release`）时被剥空。
    named_match = _re.search(
        r"(?:named|called|名为|叫做|叫)\s*[\"'“”「」『』]?"
        r"([A-Za-z0-9_][A-Za-z0-9_.-]*)",
        text, _re.IGNORECASE,
    )
    if named_match:
        named = named_match.group(1).rstrip(".-")
        if named:
            return named

    out = text
    for w in (*_DELETE_VERBS, "把", "个", "这个", "那个", "一下", "这个变量",
              *_DELETE_OBJECTS, *_EN_DELETE_STOPWORDS):
        if w.isascii():
            # 英文对象词（api）必须按词边界剥离：「删除变量 api_key」里的
            # api 是变量名的一部分，直接 replace 会把 api_key 吃成 _key，
            # 定位词随之丢失，删除卡就永远不出现。英文大小写不敏感：
            # 「删除刚刚创建的 API」里的 API 同样是对象词。
            out = _re.sub(
                rf"(?<![A-Za-z0-9_-]){_re.escape(w)}(?![A-Za-z0-9_-])", " ", out,
                flags=_re.IGNORECASE,
            )
        else:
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
    # 不能拿来当 code。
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
    # 实测：用户自然写法是「名称 AI验收项目」（空格而非冒号），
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
                # 不能把「的项目」一起吞进 name。
                m = _re.match(r"([^，。,.;；!！?？\s的]{1,100})", rest)
                if m and m.group(1):
                    name = m.group(1).strip()
                    break

    return {"code": code, "name": name}
