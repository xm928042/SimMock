"""AI 助手的调用日志诊断（只读、跨项目、脱敏）。

平台请求日志（``simmock_request_logs``）是平台自己产出的排障数据，**不是**
用户登记的数据源。这个模块只做三件事：

1. 把「帮我排查接口调用异常」「哪个项目调用最多」这类话识别成诊断意图，
   并解析时间窗 / 显式收窄意图；
2. 按与日志页相同的可见性聚合数据（admin 全量；普通用户仅 owner/member
   项目，public-only 不算；孤儿日志仅 admin）；
3. 输出一份**有上界、已脱敏**的聚合结果，交给模型整理成人话。

的项目/接口只是背景，不是查询前置条件；只有明确说「这个项目 / 这个接口」才
收窄，且收窄目标必须仍在可见集合内。
"""
from __future__ import annotations

import ipaddress
import json
import logging
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, case, distinct, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.schemas.log import normalize_steps_detail
from app.services.log_stats import MAX_RANGE_DAYS, _naive_utc
from app.services.log_visibility import member_project_ids
from app.services.match_diagnostics import normalize_match_diagnostics
from app.utils.redact import redact_path

logger = logging.getLogger(__name__)

DEFAULT_HOURS = 24.0
MIN_HOURS = 1 / 60
MAX_HOURS = MAX_RANGE_DAYS * 24
SLOW_MS = 1000
# 按天明细最多保留 14 天、3 个接口 / 3 个项目：诊断块要进 prompt（6800 字
# 上界），90 天 × 全量接口的笛卡尔积会直接挤掉其它排障信息。
DAILY_MAX_DAYS = 14
DAILY_TOP_ENTITIES = 3
# 诊断块最终要塞进 prompt。prompt.CONTEXT_LIMIT 是 8000，这里留出块头与
# 分隔符的余量；超过就按固定顺序裁剪，绝不让 JSON 被从中间切断。
# 6800 + 块头（~74 字符）= 6874 < prompt.DIAGNOSIS_LIMIT 7000：prompt 侧
# 再截一次时不会切掉 JSON 尾部字段。
PAYLOAD_LIMIT = 6800
# 去重 IP 计数是有界扫描：只取前 N+1 个原始写法，超出时回答「至少」，
# 不让历史脏数据把一次诊断的查询拖成全表扫描。
UNIQUE_IPS_LIMIT = 1000

# matched_rule → (中文原因, English reason)。只列真正代表失败的规则；
# match_type（如 exact / fuzzy）与 fallback_upstream 不算异常。
# fallback_timeout 是超时专用规则，不属于通用失败规则表（它会进
# RULE_ANOMALY_KIND 单独归 upstream_timeout）；这里刻意不收录。
FAILURE_RULES: dict[str, tuple[str, str]] = {
    "not_matched": ("未匹配到接口", "no API matched"),
    "not_found_api": ("接口不存在", "API not found"),
    "render_failed": ("响应模板渲染失败", "response template render failed"),
    "pre_steps_failed": ("前置步骤失败", "pre-steps failed"),
    "post_steps_failed": ("后置步骤失败", "post-steps failed"),
    "fallback_error": ("兜底响应失败", "fallback response failed"),
    "project_disabled": ("项目已禁用", "project disabled"),
    "invalid_asset_body": ("静态资源响应体无效", "invalid static asset body"),
    "route_reject": ("请求路径被安全拦截", "request path rejected"),
}

# 规则 → 异常类型。异常分类按**证据**（规则 / 状态码 / 是否归属接口 / 耗时）
# 归入固定类型，不按具体状态码逐个枚举：新出现的 4xx/5xx（含上游透传）自动
# 落到 example_status / upstream / orphan 等既有类型里。
RULE_ANOMALY_KIND: dict[str, str] = {
    "route_reject": "security_reject",
    "not_matched": "match_failure",
    "not_found_api": "match_failure",
    "render_failed": "execution_failure",
    "pre_steps_failed": "execution_failure",
    "post_steps_failed": "execution_failure",
    "invalid_asset_body": "execution_failure",
    "project_disabled": "project_state",
    "fallback_error": "upstream_failure",
    "fallback_timeout": "upstream_timeout",
}

# kind → (中文标签, English label, source, actionable)。source 表示证据来源：
# platform=平台规则、upstream=上游依赖、example_config=示例配置、log=日志质量、
# performance=性能。actionable=False 的类型不得被当成平台故障。
ANOMALY_KIND_META: dict[str, tuple[str, str, str, bool]] = {
    "security_reject": ("安全拦截", "security reject", "platform", True),
    "match_failure": ("未匹配到接口", "no API matched", "platform", True),
    "execution_failure": ("执行失败", "execution failed", "platform", True),
    "project_state": ("项目状态异常", "project state", "platform", True),
    "upstream_failure": ("上游依赖失败", "upstream failure", "upstream", True),
    "upstream_timeout": ("上游请求超时", "upstream timeout", "upstream", True),
    "expected_example_status": (
        "示例配置的状态码", "status configured by an example",
        "example_config", False,
    ),
    "unexplained_status": (
        "未记录失败规则的状态码", "status without a failure rule",
        "log", True,
    ),
    "unmatched_or_orphan": (
        "未归属日志", "unattributed logs", "log", True,
    ),
    "log_integrity": ("日志字段缺失", "log data missing", "log", True),
    "latency_anomaly": ("慢请求", "slow requests", "performance", True),
}

ANOMALY_KIND_NOTE: dict[str, tuple[str, str]] = {
    "expected_example_status": (
        "接口示例自己配置的状态码，可能是有意的（例如鉴权失败 401），"
        "不代表平台故障。",
        "Status codes configured by API examples; they may be intentional "
        "(for example a 401 auth failure) and are not platform failures.",
    ),
    "unexplained_status": (
        "有状态码，但没有失败规则，也没有可对应的示例；按待排查处理，"
        "不要断言有意或平台故障。",
        "A status was recorded without a failure rule or a matching example; "
        "treat it as needing investigation, not as intentional or a platform failure.",
    ),
    "upstream_timeout": (
        "上游在 timeout_s 内未响应（默认 10 秒）；先查项目透传的超时设置与"
        "上游负载，再查网络。",
        "The upstream did not respond within timeout_s (default 10 seconds); "
        "check the project's upstream timeout setting and upstream load first.",
    ),
    "unmatched_or_orphan": (
        "未归属到已匹配接口的历史/异常记录（未命中规则优先归「未匹配到接口」）。",
        "Historical or abnormal records not attributed to a matched API "
        "(unmatched rules are classified as match failure first).",
    ),
    "log_integrity": (
        "日志缺少响应状态码，无法判断请求结果。",
        "The log has no response status, so the result cannot be determined.",
    ),
    "latency_anomaly": (
        f"响应耗时不低于 {SLOW_MS} ms，且未被其它异常类型归类。",
        f"Response time is at least {SLOW_MS} ms and not classified as another kind.",
    ),
}

# 单个类型的状态码 / 规则列表有上界；超出时置 statuses_truncated，不能悄悄截断。
MAX_KIND_STATUSES = 10
MAX_KIND_RULES = 5
MAX_KIND_APIS = 3


_CLAUSE_SPLIT_RE = re.compile(r"[，。；,;:：!?！？\n]|以及|并且|然后|顺便")
_LOG_NOUN_RE = re.compile(
    r"(调用记录|调用日志|请求日志|访问日志|错误日志|异常日志|日志记录|调用情况|调用统计|"
    r"调用量|接口调用|请求量|call\s*logs?|request\s*logs?|api\s*calls?|traffic)",
    re.I,
)
_ISSUE_RE = re.compile(
    r"(异常|报错|错误|失败|超时|慢请求|很慢|最慢|响应慢|偏慢|耗时|延迟|未命中|没命中|"
    r"5\d\d|4\d\d|5xx|4xx|error|fail(?:ed|ure)?|slow|timeout|latenc|unmatched)",
    re.I,
)
_COUNT_RE = re.compile(
    r"(哪个项目|哪些项目|各项目|所有项目|全部项目|全局|跨项目|排名|排行|"
    r"最多|最少|次数|多少|统计|分布|top|most|which project|all projects|"
    r"rank|count)",
    re.I,
)
# 「每天 / 按天 / per day」：只在用户明确要日粒度时才查 daily，避免每次诊断
# 都多三条查询、并挤占 prompt 预算。
_DAILY_RE = re.compile(
    r"(每天|每日|按天|按日|分天|逐日|逐天|每一天|每天各|日均|"
    r"daily|per[-\s]?day|by\s*day|each\s*day|every\s*day|"
    r"day[-\s]by[-\s]day)",
    re.I,
)
# 独立出现的 IP（不匹配 clip / ipsum 这类单词内部），以及「IP 地址」。
_IP_RE = re.compile(
    r"(?<![A-Za-z])(?:client\s*ip|source\s*ip|ipv[46]|ips?|"
    r"ip\s*(?:地址|addr|adress|address))(?![A-Za-z])",
    re.I,
)
# IP 只有和「排行 / 最多」或调用量词同句才查排行榜：用户问「我的 IP 是
# 多少」不是在要调用日志，避免把通用 IP 问题吞进诊断。
_IP_RANK_RE = re.compile(
    r"(排行|排名|最多|最少|最大|最高|前几|分布|"
    r"busiest|top|most|rank)", re.I,
)
# 「有哪些 IP 访问过」「IP 访问统计」：没有排行词但显然在问调用方。
_IP_ACTIVITY_RE = re.compile(r"(访问|访问过|access(?:ed)?)", re.I)
# 「不同 IP 有几个」：去重词必须和数量词同句，避免「这个 IP 和那个不同吗」
# 被当成 IP 统计。
_IP_DISTINCT_RE = re.compile(r"(不同|去重|唯一|distinct|unique)", re.I)
_IP_COUNT_RE = re.compile(r"(多少|几个|数量|数目|总数|how\s*many|count)", re.I)
# 成功率 / 错误率 / 响应时间：summary 里已有百分比与平均/最大延迟，但旧
# 判据只认「调用 / 请求 / 5xx」，这些问法会落到「范围外」。
_RATE_RE = re.compile(
    r"(成功率|错误率|失败率|错误比例|失败比例|"
    r"error\s*rate|success\s*rate|failure\s*rate)", re.I,
)
_LATENCY_RE = re.compile(
    r"(响应时间|响应耗时|请求耗时|平均延迟|延迟|耗时|"
    r"latency|response\s*time)", re.I,
)
# P95/P99 目前没有分位聚合：识别出来是为了如实回答「未计算」，不是拿
# 平均延迟冒充分位值。
_PERCENTILE_RE = re.compile(
    r"(?<![A-Za-z0-9])p(?:50|9[059]|99)(?![0-9])|分位|percentile", re.I,
)
# 小时分布：只认「每小时 / 时段 / 哪个小时」，不认「24 小时」这类时长。
_HOURLY_RE = re.compile(
    r"(每小时|按小时|分时|时段|哪个小时|哪一小时|什么时段|小时分布|"
    r"hourly|hour[-\s]by[-\s]hour|by\s*hour|which\s*hour|peak\s*hour)",
    re.I,
)
_HOURLY_ACCUM_ZH = "查询窗口超过 24 小时，小时分布按 UTC 小时在窗口内累计。"
_HOURLY_ACCUM_EN = (
    "The window exceeds 24 hours; hourly buckets accumulate by UTC hour of day."
)
_DAILY_TRUNCATED_ZH = f"按天明细最多展示最近 {DAILY_MAX_DAYS} 天。"
_DAILY_TRUNCATED_EN = (
    f"Daily breakdown is capped at the most recent {DAILY_MAX_DAYS} days."
)
_IP_CAVEAT_ZH = "客户端 IP 优先取 X-Forwarded-For 首段，可被请求方伪造，仅供参考。"
_IP_CAVEAT_EN = (
    "Client IPs come from the first X-Forwarded-For hop and can be "
    "spoofed; treat them as a hint only."
)
_TRAFFIC_RE = re.compile(r"(调用|请求量|请求数|流量|call|request|traffic)", re.I)
_SURFACE_RE = re.compile(r"(调用|请求|接口|mock|apis?|requests?|calls?)", re.I)
_DIAG_RE = re.compile(
    r"(排查|诊断|定位|分析|看看|查一下|查查|查询|有没有|有哪些|哪条|最近|"
    r"原因|为什么|why|"
    r"troubleshoot|diagnos|investigat|analy[sz]e|show|list|recent|any)",
    re.I,
)
# 「过去半小时 5xx」这类问法没有「调用/接口」名词，也没有「调用日志」：
# 只有异常码 + 时间窗，但它显然在要数据。异常词与时间词同句即按诊断处理
# （配置类问法会先被 _CONFIG_RE 排除）。
_TIME_HINT_RE = re.compile(
    r"(最近|过去|近|今天|今日|昨天|本周|上周|刚才|这两天|这几天|"
    r"last|past|today|yesterday|this week)",
    re.I,
)
# 时间词 + 异常词不足以判日志诊断：「最近新建项目失败了怎么办」「最近保存
# 示例报错」是平台操作问题。必须有日志表面词（调用/请求/接口）或 HTTP
# 状态码，才是在问调用数据。
_LOG_SURFACE_RE = re.compile(
    r"(调用|请求|接口|响应|状态码|mock|apis?|requests?|calls?|"
    r"[45]\d\d|5xx|4xx)",
    re.I,
)
_ERROR_CODE_RE = re.compile(r"(?<!\d)(?:[45]\d\d|5xx|4xx)(?!\d)", re.I)
# 显式状态码：后面跟次/个/条/多/毫秒的三位数是数量或耗时（「500 次」「500ms」），
# 不是状态码；否则「最近 500 次调用」会被当成 500 错误。
_STATUS_CODE_RE = re.compile(
    r"(?<!\d)([45]\d\d)(?!\d)(?!\s*(?:次|个|条|万|千|百|多|ms|毫秒))", re.I,
)
_STATUS_CLASS_RE = re.compile(r"(?<![A-Za-z0-9])([45])xx(?![A-Za-z0-9])", re.I)
# 资源编号不是 HTTP 码；仅遮蔽编号，保留实体名和同句真正的状态码证据。
# 接受 Unicode 横向空白，但不能跨过 str.splitlines() 识别的任何行边界。
_RESOURCE_ID_SPACE = r"[^\S\r\n\v\f\x1c-\x1e\x85  ]"
_RESOURCE_ID_RE = re.compile(
    r"(?:接口|项目|示例|模板|日志|操作|变量|资源|"
    r"(?<![A-Za-z0-9_])(?:api|project|example|template|log|operation|variable|resource))"
    rf"(?:{_RESOURCE_ID_SPACE}*[_-]?{_RESOURCE_ID_SPACE}*(?:id|编号|标识))?"
    rf"{_RESOURCE_ID_SPACE}*(?:[:：=#]|为|是)?{_RESOURCE_ID_SPACE}*\d+(?![0-9A-Za-z_])"
    # 「ID499的接口」：ID 前缀 + 数字 + 的 + 实体，资源号不能进状态过滤。
    rf"|(?<![A-Za-z0-9_])(?:id){_RESOURCE_ID_SPACE}*\d+{_RESOURCE_ID_SPACE}*的{_RESOURCE_ID_SPACE}*"
    r"(?:接口|项目|示例|模板|日志|操作|变量|资源)"
    rf"|(?<![0-9A-Za-z_])\d+{_RESOURCE_ID_SPACE}*号{_RESOURCE_ID_SPACE}*"
    r"(?:接口|项目|示例|模板|日志|操作|变量|资源)",
    re.I,
)


def _http_evidence_text(text: str) -> str:
    """日志分类和状态码参数共用的实体编号归一化入口。"""
    normalized = unicodedata.normalize("NFKC", text or "")
    # Reuse the scope grammar: a collective project word is not an ID label.
    global_scope_positions = {
        position for scope in _GLOBAL_RE.finditer(normalized)
        for position in range(*scope.span())
    }
    return _RESOURCE_ID_RE.sub(
        lambda match: (match.group() if match.start() in global_scope_positions
                       else re.sub(r"\d+", " ", match.group())), normalized,
    )


_QUESTION_RE = re.compile(r"(吗|呢|多少|几[次条个]|[?？])")
# 「清理/导出/删除调用日志」是维护诉求，不是查询。只有祈使式（动词紧跟
# 日志名词）才排除；「最近删除的调用记录」仍按查询/诊断处理。
_MAINTENANCE_RE = re.compile(
    r"(?:^|[，。；,;:：!?！？\s])(?:帮我|请|麻烦)?"
    r"(?:清理|清空|导出|删除|删掉|移除|归档|下载|清除)(?:所有|全部|这些|最近的)?"
    r"\s*(?:调用记录|调用日志|请求日志|访问日志|错误日志|异常日志)",
)
# 日历词目前没有时区信息，无法切出「昨天 00:00–今天 00:00」；保留识别但
# 在结果里明确说明实际窗口，绝不静默把「昨天」当成 24h。
_CALENDAR_RE = re.compile(
    r"(今天|今日|昨天|昨日|本周|这周|上周|本月|这个月|上个月|"
    r"today|yesterday|this week|last week|this month|last month)",
    re.I,
)
# 「调用日志在哪里查看 / 保存多久 / 支持导出吗」问的是入口或产品策略，
# 走手册而不是 24 小时数据统计。必须在「日志名词即命中」
# 之前排除，否则这些问法拿到的是一份统计而不是手册锚点。
_LOG_MANUAL_RE = re.compile(
    r"(在哪里|在哪儿|在哪看|在哪查看|入口在哪|怎么查看|如何查看|怎么看|"
    r"怎么打开|如何打开|保存多久|保留多久|留存多久|存储多久|保留期|留存期|"
    r"保存时间|存储周期|支持导出|可以导出|能导出|导出吗|下载吗|支持下载|"
    r"where (?:can|do|to) .{0,12}(?:see|view|find|check|access)|"
    r"how long .{0,16}(?:kept|retained|stored|saved)|"
    r"export .{0,16}logs?|download .{0,16}logs?)",
    re.I,
)
# 「怎么配置 / 怎么清理 / 保留策略」是手册问题，不是数据查询。按分句排除：
# 同一句里既有配置词又有明确的数据诉求（「最近异常」另一分句）时仍按诊断走。
_CONFIG_RE = re.compile(
    r"(怎么配置|如何配置|怎么设置|如何设置|配置方法|怎么清理|如何清理|"
    r"怎么导出|如何导出|保留策略|保留多久|过期|生命周期|怎么开启|如何开启|"
    r"怎么关闭|如何关闭|原理|是什么意思|什么含义|是啥意思|怎么实现|如何实现|"
    r"怎么计算|如何计算|怎么算|计算公式|"
    r"how (?:do|can|to) .{0,24}(?:configure|set up|clean|export|enable|disable)|"
    r"how does)",
    re.I,
)
# 配额 / 清理策略同样含「每天 / 调用 / 请求」，但问的是产品规则而不是日志
# 数据；必须在 daily/IP 判据之前按分句排除。
_QUOTA_RE = re.compile(
    r"(上限|配额|额度|套餐|频率限制|"
    r"(?:每天|每日|每小时|每分钟).{0,8}(?:能|可以|最多).{0,8}(?:调用|请求)|"
    r"几点(?:清理|清空)|定时清理|自动清理|"
    r"quota|rate\s*limit|allowance|plan\s*limit)",
    re.I,
)
_GLOBAL_RE = re.compile(
    r"(所有项目|全部项目|各个项目|各项目|全局|跨项目|哪个项目|哪些项目|"
    r"all projects|across projects|which project|every project)",
    re.I,
)
_CURRENT_PROJECT_RE = re.compile(
    r"(这个项目|该项目|当前项目|本项目|this project|current project)", re.I,
)
_CURRENT_API_RE = re.compile(
    r"(这个接口|该接口|当前接口|本接口|这个\s*api|this api|current api)", re.I,
)
# 项目/接口名里如果只有这些通用词，不能拿来收窄范围：「接口」这种项目名
# 会命中每一条日志问题。长度 < 2 的名字同样忽略（噪音大于信号）。
_NAMED_SCOPE_STOPWORDS = frozenset({
    "调用", "请求", "接口", "日志", "项目", "数据", "统计", "异常", "错误",
    "响应", "状态", "成功", "失败", "测试", "默认", "全部", "所有",
    "demo", "test", "api", "apis", "log", "logs", "request", "requests",
})


_LOG_ID_RE = re.compile(
    r"(?:日志|log)\s*(?:id|编号|#)\s*[:：#]?\s*(\d{1,19})", re.I,
)

_ZH_UNIT_HOURS = {
    "分钟": 1 / 60, "分": 1 / 60,
    "小时": 1.0, "钟头": 1.0,
    "天": 24.0, "日": 24.0,
    "周": 168.0, "星期": 168.0,
    "个月": 720.0, "月": 720.0,
}
_ZH_NUM = {
    "半": 0.5, "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_ZH_DURATION_RE = re.compile(
    r"(?:最近|近|过去|前)\s*(\d{1,4}(?:\.\d+)?|[一二两三四五六七八九十半]+)\s*"
    r"个?\s*(半)?\s*(分钟|分|小时|钟头|天|日|周|星期|个月|月)"
)
_EN_DURATION_RE = re.compile(
    r"(?:last|past|recent)\s*(\d{1,4}(?:\.\d+)?)?\s*"
    r"(minute|min|hour|day|week|month)s?",
    re.I,
)
_EN_UNIT_HOURS = {
    "minute": 1 / 60, "min": 1 / 60, "hour": 1.0,
    "day": 24.0, "week": 168.0, "month": 720.0,
}

_DENIAL_RE = re.compile(
    # 「没有调用日志数据源 / 没有权限 / 无法访问」：要求出现数据源/权限/
    # 访问这类**能力断言**，不把「窗口内没有记录」误当拒答。
    r"(?:没有|不具备|缺少|无)[^，,。；;\n]{0,12}"
    r"(?:调用日志|请求日志|调用记录|日志)[^，,。；;\n]{0,12}(?:数据源|权限|访问)"
    # 「我没有权限查看调用日志 / 我无法获取调用日志 / 我查不到调用日志」
    r"|(?:我|助手|本助手)?[^，,。；;\n]{0,16}"
    r"(?:无法|不能|无权|没有|查不到|拿不到|看不到)"
    r"[^，,。；;\n]{0,10}(?:访问|查看|查询|获取|读取)?[^，,。；;\n]{0,6}"
    r"(?:调用日志|请求日志|调用记录|日志)"
    r"|只能(?:读取|查询|访问)[^，,。；;\n]{0,16}(?:已登记|登记|用户)[^，,。；;\n]{0,8}数据源"
    # 英文：I don't have access to call logs. / I cannot access call logs.
    r"|(?:i|the assistant)[^.\n]{0,40}(?:don'?t|do not|doesn'?t|does not|cannot|"
    r"can'?t|unable to|have no|has no)[^.\n]{0,30}"
    r"(?:access|view|query|read|get|fetch|permission)[^.\n]{0,24}"
    r"(?:call logs?|request logs?|logs?)"
    r"|(?:i|the assistant)[^.\n]{0,40}(?:have no|has no|don'?t have|do not have)"
    r"[^.\n]{0,16}(?:access|permission)"
    r"|(?:no|not any)[^.\n]{0,16}(?:call[- ]logs?|request logs?|log data)"
    r"[^.\n]{0,16}(?:data source|datasource|data|access|permission)"
    r"|there (?:is|are) no[^.\n]{0,24}(?:call[- ]logs?|log data)",
    re.I,
)
# 「如果没有调用日志数据，可以扩大时间范围」是合法说明，不是拒答。
_CONDITIONAL_RE = re.compile(
    r"(如果|若|假如|倘若|要是|万一|一旦|if |when |provided )", re.I,
)
# 「最近 24 小时没有找到接口调用记录」是平台自己的零记录陈述，不是
# 「没有日志数据源/权限」的拒答。模型复述这句话时
# 不能被整段替换掉，否则它补充的建议会丢。
_NO_RECORD_RE = re.compile(
    r"(?:没有|未|暂无|无)\s*(?:找到|发现|查到|搜索到|命中|检索到)"
    r"[^，,。；;\n]{0,10}(?:记录|日志)"
    r"|(?:窗口内|范围内|最近|这段时间)[^，,。；;\n]{0,12}"
    r"(?:没有|无)[^，,。；;\n]{0,8}(?:调用记录|调用日志|请求日志|日志)",
    re.I,
)
# 拒答的第二分句常省略日志名词：「如果你想查调用日志，我没有权限」。
# 同一句里出现过日志名词时，后半段的「没有权限/无法访问」也算拒答。
_DENIAL_BARE_RE = re.compile(
    r"(?:我|助手|本助手|平台|系统)[^，,。；;\n]{0,10}"
    r"(?:没有|无|不具备|无法|不能|无权)[^，,。；;\n]{0,8}"
    r"(?:权限|访问|查看|查询|获取|读取)"
    r"|(?:i|the assistant)[^.\n]{0,16}"
    r"(?:don'?t|do not|have no|cannot|can'?t)[^.\n]{0,10}"
    r"(?:access|permission)",
    re.I,
)


def _denies_logs(text: str) -> bool:
    """按句判断是否在声称「没有调用日志数据源/权限」。

        先按句号切句、再按逗号切子句：条件从句（如果/若/if）本身跳过，
        但同一句后半段的真拒答仍要抓住——「如果你想查调用日志，我没有权限」
        不能被整体放过。零记录陈述不是拒答。
    """
    for sentence in re.split(r"[。！？!?\n]|\.\s+", text or ""):
        sentence_has_log = bool(
            _LOG_NOUN_RE.search(sentence) or "日志" in sentence
            or "记录" in sentence
        )
        for piece in re.split(r"[，,；;:：]", sentence):
            piece = piece.strip()
            if not piece:
                continue
            if _CONDITIONAL_RE.search(piece) or _NO_RECORD_RE.search(piece):
                continue
            if _DENIAL_RE.search(piece):
                return True
            if sentence_has_log and _DENIAL_BARE_RE.search(piece):
                return True
    return False


def _parse_zh_number(raw: str) -> float | None:
    try:
        return float(raw)
    except ValueError:
        pass
    if raw == "十":
        return 10.0
    if raw.startswith("十"):
        return 10.0 + _ZH_NUM.get(raw[1:], 0)
    if "十" in raw:
        tens, ones = raw.split("十", 1)
        return float(_ZH_NUM.get(tens, 0) * 10 + _ZH_NUM.get(ones, 0))
    value = _ZH_NUM.get(raw)
    return float(value) if value is not None else None


def _clamp_hours(hours: float) -> float:
    return max(MIN_HOURS, min(MAX_HOURS, hours))


def parse_window_hours(text: str) -> float:
    """从消息里解析时间窗（小时）；没有就默认 24h，夹在 [1 分钟, 90 天]。"""
    lowered = text or ""
    match = _ZH_DURATION_RE.search(lowered)
    if match is not None:
        number = _parse_zh_number(match.group(1))
        unit = _ZH_UNIT_HOURS.get(match.group(3))
        if number is not None and number > 0 and unit:
            # 「一个半小时」= 1.5 小时；「半小时」的数字组本身就是 0.5。
            if match.group(2):
                number += 0.5
            return _clamp_hours(number * unit)
    match = _EN_DURATION_RE.search(lowered)
    if match is not None:
        raw = match.group(1)
        # 「last hour」「last week」没有数字时按 1 个单位（英文常见说法）。
        number = float(raw) if raw else 1.0
        unit = _EN_UNIT_HOURS.get(match.group(2).lower())
        if number > 0 and unit:
            return _clamp_hours(number * unit)
    return DEFAULT_HOURS


def parse_log_id(text: str) -> int | None:
    """取**最后一个**日志 ID：模板名/请求体里可能先出现一句「日志 ID：999」，
    真正的日志 ID 由抽屉放在问题末尾。取第一个会查错日志。"""
    for raw in reversed(_LOG_ID_RE.findall(text or "")):
        value = int(raw)
        if value > 0:
            return value
    return None


def _wants_ip_ranking(text: str) -> bool:
    """是否在要「调用方 IP 排行」，而不是泛泛地问 IP/配置/单 IP 失败原因。"""
    normalized = _http_evidence_text(text)
    for clause in _CLAUSE_SPLIT_RE.split(normalized):
        clause = clause.strip()
        if not clause:
            continue
        if (_CONFIG_RE.search(clause) or _MAINTENANCE_RE.search(clause)
                or _LOG_MANUAL_RE.search(clause) or _QUOTA_RE.search(clause)):
            continue
        if _IP_RE.search(clause) and (
                _IP_RANK_RE.search(clause)
                or _IP_ACTIVITY_RE.search(clause)
                # 裸「调用」不足以判排行：「这个 IP 为什么调用失败」要的是
                # 失败原因，不是全量 IP 榜。必须有次数/统计类词。
                or (_TRAFFIC_RE.search(clause) and _COUNT_RE.search(clause))
                or (_IP_DISTINCT_RE.search(clause)
                    and _IP_COUNT_RE.search(clause))):
            return True
    return False


def _wants_daily(text: str) -> bool:
    """是否在要「按天调用量」，而不是配置类里恰好出现「每天 / 按天」。

    「按天计费的接口怎么配」只有日粒度词与「接口」，没有任何调用量/异常
    信号；早期判据用裸 ``_SURFACE_RE``，会把这类配置问题吞成日志统计。
    """
    normalized = _http_evidence_text(text)
    for clause in _CLAUSE_SPLIT_RE.split(normalized):
        clause = clause.strip()
        if not clause:
            continue
        if (_CONFIG_RE.search(clause) or _MAINTENANCE_RE.search(clause)
                or _LOG_MANUAL_RE.search(clause) or _QUOTA_RE.search(clause)):
            continue
        if not _DAILY_RE.search(clause):
            continue
        if (_TRAFFIC_RE.search(clause) or _LOG_NOUN_RE.search(clause)
                or _ERROR_CODE_RE.search(clause)
                or ((_COUNT_RE.search(clause) or _ISSUE_RE.search(clause))
                    and _SURFACE_RE.search(clause))):
            return True
    return False


def _wants_hourly(text: str) -> bool:
    """是否在要小时分布，而不是配额/定时任务或「24 小时」这类时长。"""
    normalized = _http_evidence_text(text)
    for clause in _CLAUSE_SPLIT_RE.split(normalized):
        clause = clause.strip()
        if not clause:
            continue
        if (_CONFIG_RE.search(clause) or _MAINTENANCE_RE.search(clause)
                or _LOG_MANUAL_RE.search(clause) or _QUOTA_RE.search(clause)):
            continue
        if not _HOURLY_RE.search(clause):
            continue
        if (_TRAFFIC_RE.search(clause) or _LOG_NOUN_RE.search(clause)
                or _ERROR_CODE_RE.search(clause)
                or ((_COUNT_RE.search(clause) or _ISSUE_RE.search(clause))
                    and _SURFACE_RE.search(clause))):
            return True
    return False


def looks_like_call_log_query(text: str) -> bool:
    """是否在问平台调用日志 / 接口异常数据（确定性判据）。

    正例（用户实拍与欢迎卡）：帮我排查接口调用异常 / 那最近有异常的调用记录吗 /
    最近哪个项目调用接口数量最多 / 最近 5xx 的请求。
    反例：查一下订单中心的接口（纯接口列表）、请求日志怎么清理（手册）、
    「接口调用异常怎么配置重试」（配置类问法）。
    """
    raw = unicodedata.normalize("NFKC", (text or "").strip())
    if not raw:
        return False
    # 「日志 ID：123 为什么失败」是日志详情「问 AI」的显式形态：没有「调用
    # 记录」这类名词，但点名了一条日志，必须走诊断（否则会落到手册问答）。
    if _LOG_ID_RE.search(raw):
        return True
    for clause in _CLAUSE_SPLIT_RE.split(_http_evidence_text(raw)):
        clause = clause.strip()
        if not clause:
            continue
        if (_CONFIG_RE.search(clause) or _MAINTENANCE_RE.search(clause)
                or _LOG_MANUAL_RE.search(clause) or _QUOTA_RE.search(clause)):
            continue
        if _LOG_NOUN_RE.search(clause):
            return True
        # 「错误率多少 / 平均响应时间」：summary 已有这些指标，属于调用统计；
        # 计算公式、超时配置等问法已被上面的配置词排除。
        if _RATE_RE.search(clause) or _LATENCY_RE.search(clause):
            return True
        if _ISSUE_RE.search(clause) and _SURFACE_RE.search(clause):
            return True
        # 「接口 500 是什么原因」仍可诊断接口，但编号不成为状态筛选。
        if re.search(r"(?:接口|\bapi)\s+是什么原因", clause, re.I):
            return True
        # 「402 报错怎么解决」：没有时间/数量词，状态码 + 异常词就是数据诉求。
        if ((_STATUS_CODE_RE.search(clause) or _STATUS_CLASS_RE.search(clause))
                and _ISSUE_RE.search(clause)):
            return True
        # 「过去半小时 5xx」：只有异常码 + 时间窗。必须再有日志表面词或
        # HTTP 状态码——否则「最近新建项目失败了怎么办」会被吞掉。
        if (_ISSUE_RE.search(clause) and _TIME_HINT_RE.search(clause)
                and _LOG_SURFACE_RE.search(clause)):
            return True
        # 「5xx 多吗」「500 是什么原因」：状态码 + 数量/疑问/诊断词。
        if _ERROR_CODE_RE.search(clause) and (
                _TIME_HINT_RE.search(clause) or _COUNT_RE.search(clause)
                or _QUESTION_RE.search(clause) or _DIAG_RE.search(clause)):
            return True
        # 「这个项目 / 这个接口最近有异常吗」：显式指向当前目标 + 异常词。
        if (_CURRENT_PROJECT_RE.search(clause) or _CURRENT_API_RE.search(clause)) \
                and _ISSUE_RE.search(clause):
            return True
        if _COUNT_RE.search(clause) and _TRAFFIC_RE.search(clause):
            return True
        # 「最近 3 天每天的请求数」：日粒度词 + 调用量/异常信号。配置
        # 问法（按天计费的接口怎么配）交给手册，不吞成统计。
        if _wants_daily(clause):
            return True
        # 「哪个 IP 调用最多」：IP + 排行/调用量词。必须在配置类问法被跳过
        # 之后再判，否则「IP 白名单怎么配置」也会进诊断。
        if _wants_ip_ranking(clause):
            return True
        if _wants_hourly(clause):
            return True
    return False


def parse_status_codes(text: str) -> list[int | str]:
    """解析问题里显式点名的状态码（保序去重，最多 5 个）。

    只认 4xx/5xx。配置 / 维护 / 手册 / 配额分句里的数字不算（「401 怎么
    配置」问的是鉴权方式）；「500 次」「500ms」这类数量与耗时也不算。
    """
    normalized = _http_evidence_text(text)
    out: list[int | str] = []
    for clause in _CLAUSE_SPLIT_RE.split(normalized):
        clause = clause.strip()
        if not clause:
            continue
        if (_CONFIG_RE.search(clause) or _MAINTENANCE_RE.search(clause)
                or _LOG_MANUAL_RE.search(clause) or _QUOTA_RE.search(clause)):
            continue
        for match in _STATUS_CLASS_RE.finditer(clause):
            token = f"{match.group(1).lower()}xx"
            if token not in out:
                out.append(token)
        for match in _STATUS_CODE_RE.finditer(clause):
            code = int(match.group(1))
            if code not in out:
                out.append(code)
        if len(out) >= 5:
            break
    return out[:5]


def parse_log_query_args(text: str) -> dict[str, Any]:
    """把诊断消息解析成 Plan.args（全部是可 JSON 序列化的标量）。

    这里只表达**用户想收窄到哪**，不判断目标是否可见；可见性校验在
    :func:`diagnose_call_logs` 里做，避免把「前端传了别人的 id」当成事实。
    """
    global_hint = bool(_GLOBAL_RE.search(text or ""))
    return {
        "keyword": text,
        "hours": parse_window_hours(text),
        "global_scope": global_hint,
        "current_project": bool(_CURRENT_PROJECT_RE.search(text or ""))
        and not global_hint,
        "current_api": bool(_CURRENT_API_RE.search(text or ""))
        and not global_hint,
        "log_id": parse_log_id(text),
        "daily": _wants_daily(text),
        "ips": _wants_ip_ranking(text),
        "hourly": _wants_hourly(text),
        "status_codes": parse_status_codes(text),
        "rate": bool(_RATE_RE.search(text or "")),
        "latency": bool(
            _LATENCY_RE.search(text or "")
            or _PERCENTILE_RE.search(text or "")
        ),
        "percentile": bool(_PERCENTILE_RE.search(text or "")),
    }


def _english(locale: str) -> bool:
    return (locale or "").lower().startswith("en")


def _reason(rule: str, english: bool) -> str:
    if rule == "fallback_timeout":
        # 超时不进 FAILURE_RULES（它是独立类型，不是通用失败），但
        # 原因文案与其它规则同一条出口，避免「原因」字段各处漂移。
        return "upstream request timeout" if english else "上游请求超时"
    pair = FAILURE_RULES.get(rule)
    if pair is None:
        return _safe_text(rule, 60)
    return pair[1] if english else pair[0]


def classify_anomaly(
    *,
    rule: str | None,
    status: int | None,
    api_id: int | None,
    has_example: bool,
    latency_ms: int | None,
) -> str | None:
    """把一条调用记录归入异常类型；正常调用返回 None。

    **唯一判据**：SQL 只按原始证据分组，分类只在这里做一次。顺序即优先级，
    每条记录最多归一类（所以 ``anomaly_total`` 等于各类型计数之和）。

    分类意图（为什么不按状态码列举）：规则失败说明平台哪一环坏了；有示例
    的状态码只能说明示例这样配置；无归属的请求是未命中或历史孤儿；缺状态码
    是日志质量问题；慢请求是性能面。新状态码 / 新上游不需要改判据。
    """
    kind = RULE_ANOMALY_KIND.get(rule or "")
    if kind is not None:
        return kind
    if rule == "fallback_upstream":
        if status is None:
            # 兜底成功的判据依赖 status；缺状态时是日志完整性问题，
            # 不能返回 None 让「最近异常」出现无 kind 的行。
            return "log_integrity"
        # 上游兜底成功（<400）是正常透传，不是异常。
        return "upstream_failure" if status >= 400 else None
    if api_id is None:
        return "log_integrity" if status is None else "unmatched_or_orphan"
    if status is None:
        return "log_integrity"
    if status >= 400:
        # 必须同时有示例证据，才能说「示例自己配置的状态码」。否则宁可标成
        # 「未记录失败规则」待排查，也不把平台 5xx 说成有意配置。
        return (
            "expected_example_status" if has_example else "unexplained_status"
        )
    if latency_ms is not None and latency_ms >= SLOW_MS:
        return "latency_anomaly"
    return None


def _anomaly_kind_label(kind: str | None, english: bool) -> str | None:
    meta = ANOMALY_KIND_META.get(kind or "")
    if meta is None:
        return None
    return meta[1] if english else meta[0]


_GROUP_LABELS: dict[str, tuple[str, str]] = {
    "headers": ("请求头", "header"),
    "query": ("query 参数", "query parameter"),
    "body": ("body 字段", "body field"),
    "path": ("path 参数", "path parameter"),
}


def _condition_failure_text(cond: dict[str, Any], english: bool) -> str | None:
    """一条失败条件 → 人话（只用键名与类别，不含任何值）。"""
    group = _GROUP_LABELS.get(str(cond.get("group") or ""))
    key = _safe_text(cond.get("key"), 120)
    if group is None or not key:
        return None
    label = group[1] if english else group[0]
    operator = _safe_text(cond.get("operator"), 40) or "equalTo"
    kind = str(cond.get("kind") or "")
    if kind == "missing":
        return f"{label} {key} is missing" if english else f"{label} {key} 缺失"
    if kind == "unexpected":
        return (
            f"{label} {key} should be absent" if english
            else f"{label} {key} 不应出现"
        )
    if kind == "variable_undefined":
        names = [
            _safe_text(v, 100)
            for v in (cond.get("missing_vars") or [])
            if isinstance(v, str) and v.strip()
        ]
        if names:
            joined = ", ".join(names) if english else "、".join(names)
            return (
                f"{label} {key} references undefined variable {joined}"
                if english else
                f"{label} {key} 引用的变量 {joined} 未定义"
            )
        return (
            f"{label} {key} references an undefined variable" if english
            else f"{label} {key} 引用的变量未定义"
        )
    if kind == "bad_expr":
        return (
            f"{label} {key} has an invalid variable expression" if english
            else f"{label} {key} 的变量表达式非法"
        )
    return (
        f"{label} {key} does not satisfy {operator}" if english
        else f"{label} {key} 的值不满足 {operator} 条件"
    )


def _example_label(ex: dict[str, Any], english: bool) -> str:
    name = _safe_text(ex.get("name"), 80)
    example_id = ex.get("example_id")
    if name and example_id is not None:
        label = f'"{name}" (#{example_id})' if english else f"「{name}」(#{example_id})"
    elif name:
        label = f'"{name}"' if english else f"「{name}」"
    elif example_id is not None:
        label = f"#{example_id}"
    else:
        label = "unnamed template" if english else "未命名模板"
    if ex.get("is_default"):
        label += " (default)" if english else "（默认）"
    return label


def _example_failure_text(
    ex: dict[str, Any], english: bool, max_conditions: int,
) -> str | None:
    """一个模板为什么没被选中；只给键名与类别。"""
    label = _example_label(ex, english)
    if ex.get("reason") == "no_enabled_conditions":
        return (
            f'template {label}: it has no effective match conditions '
            "(none declared, or all disabled) and is not the default "
            "template, so it cannot be selected"
            if english else
            f"模板{label}：没有生效的匹配条件（未声明或全部禁用）且它不是"
            "默认模板，因此不会被选中"
        )
    texts = [
        text
        for text in (
            _condition_failure_text(c, english)
            for c in (ex.get("failed") or [])[:max_conditions]
        )
        if text
    ]
    if not texts:
        return None
    sep = "; " if english else "、"
    if ex.get("mode") == "any":
        head = (
            f"template {label}: none of its match conditions were met ("
            if english else
            f"模板{label}：任一匹配条件都未满足（"
        )
    else:
        head = f"template {label}: " if english else f"模板{label}："
    body = head + sep.join(texts)
    total = len(ex.get("failed") or [])
    if ex.get("failed_truncated") or total > max_conditions:
        body += ", ..." if english else " 等"
    return body + (")" if ex.get("mode") == "any" else "")


def describe_match_failure(
    diagnostics: Any,
    english: bool,
    *,
    max_examples: int = 2,
    max_conditions: int = 3,
) -> str | None:
    """把 406 的 ``match_diagnostics`` 渲染成一句排障结论。

    纯函数、无值：期望值可能来自变量渲染出的密钥，实际值可能是调用方凭据，
    日志诊断与 406 响应都只承诺键名与失败类别。返回 None 表示没有可说的
    诊断（非 406 / 历史行 / 脏数据）。
    """
    clean = normalize_match_diagnostics(diagnostics)
    if clean is None:
        return None
    if clean.get("reason") == "no_response_templates":
        return (
            "The API has no response templates configured." if english
            else "该接口还没有配置响应模板。"
        )
    reason = clean.get("reason")
    if reason == "project_not_found":
        return (
            "The project code in the URL does not exist; check the project "
            "code (not the project name)."
            if english else
            "URL 里的项目编码不存在，请检查项目编码（不是项目名称）。"
        )
    if reason == "method_not_matched":
        methods = clean.get("allowed_methods") or []
        if english:
            joined = ", ".join(methods)
            return (
                f"The path exists but the request method is not configured; "
                f"allowed methods: {joined}."
                if joined else
                "The path exists but the request method is not configured."
            )
        joined = "、".join(methods)
        return (
            f"路径能匹配到接口，但请求方法不匹配；该路径已配置的方法：{joined}。"
            if joined else
            "路径能匹配到接口，但请求方法不匹配。"
        )
    if reason == "path_not_matched":
        return (
            "No API in this project matches the request path." if english
            else "该项目里没有匹配这个请求路径的接口。"
        )
    if reason == "path_match_failed":
        return (
            "An API with this path exists but the matcher did not select it; "
            "check the path regex or the candidate limit."
            if english else
            "该路径的接口配置存在，但匹配引擎没有选中它（请检查路径正则或"
            "候选上限，详见服务日志）。"
        )
    if reason == "path_not_evaluated":
        return (
            "The project has APIs whose path cannot be safely evaluated for "
            "this 404 (regex paths, adjacent placeholders, or the candidate "
            "limit); check the path regex/template and method."
            if english else
            "项目里有的接口路径无法在本次 404 里安全求值（正则路径、相邻"
            "占位符或候选超过上限），无法确认路径是否匹配；请检查接口的"
            "路径正则/模板与请求方法。"
        )
    parts = [
        text
        for text in (
            _example_failure_text(ex, english, max_conditions)
            for ex in clean.get("examples", [])[:max_examples]
        )
        if text
    ]
    if not parts:
        return None
    body = "; ".join(parts) if english else "；".join(parts)
    if clean.get("truncated") or len(clean.get("examples", [])) > max_examples:
        body += (
            "; more templates were not listed"
            if english else
            "；其余模板未列出"
        )
    return body + ("." if english else "。")


def _safe_text(value: Any, limit: int = 120) -> str:
    """用户可控名称/路径进确定性答案前的清洗（防 markdown/HTML 注入）。

        方括号也要转义：前端把助手回答按 markdown 渲染并放行 http(s) 链接，
        项目名里的 `[官方支持](https://evil.example)` 会变成可点击钓鱼链接
    """
    text = "" if value is None else str(value)
    text = (
        text.replace("`", "'").replace("<", "＜").replace(">", "＞")
        .replace("[", "［").replace("]", "］")
        .replace("\r", " ").replace("\n", " ").strip()
    )
    return text[:limit]


def _api_label(value: Any, english: bool) -> str:
    """接口名的统一清洗：空白名按未知处理，不让 ``- ：0 次`` 这类空标签出现。"""
    label = _safe_text(value).strip() if value else ""
    return label or ("Unknown API" if english else "未知接口")


def _valid_ip(value: Any) -> str | None:
    """XFF 是未认证输入：只有能解析成 IP 的值才进排行。

    非法文本（提示注入、HTML、零宽字符）一律丢弃，绝不原样返回；IP 归一化
    后展示（``2001:DB8:0:0:0:0:0:1`` → ``2001:db8::1``），等价写法合并计数。
    IPv6 的 zone id（``fe80::1%eth0``）是自由文本，必须剥掉——否则 XFF 能借
    它把任意指令带进 payload 与回答。
    """
    text = (value or "").strip()
    if not text:
        return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.scope_id is not None:
        address = ipaddress.IPv6Address(address.packed)
    return str(address)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _short_at(value: Any) -> str:
    """ISO 时间压到分钟（UTC）：类型行不需要微秒。"""
    text = str(value or "")
    return text[:16].replace("T", " ") + " UTC" if len(text) >= 16 else text


def _human_window(hours: float, english: bool) -> str:
    if hours < 1:
        minutes = max(1, round(hours * 60))
        if english:
            unit = "minute" if minutes == 1 else "minutes"
            return f"last {minutes} {unit}"
        return f"最近 {minutes} 分钟"
    if hours >= 48 and hours % 24 == 0:
        days = int(hours // 24)
        return f"last {days} days" if english else f"最近 {days} 天"
    if hours == int(hours):
        count = int(hours)
    else:
        count = round(hours, 1)
    if english:
        unit = "hour" if count == 1 else "hours"
        return f"last {count} {unit}"
    return f"最近 {count} 小时"


def _failed_step(raw: Any) -> dict[str, Any] | None:
    """从 steps_detail 里只取失败步骤的**非敏感**字段。

    只回 phase / op_name / status / ms：error / url / sql / captured 可能带
    凭据或变量值，诊断块绝不能外泄。
    """
    details = normalize_steps_detail(raw)
    if not details:
        return None
    for phase in ("pre", "post"):
        for step in details.get(phase, []):
            if step.get("status") != "failed":
                continue
            op_name = step.get("op_name")
            entry: dict[str, Any] = {
                "phase": "pre" if phase == "pre" else "post",
                "op_name": _safe_text(op_name, 80) if op_name else None,
                "status": "failed",
            }
            ms = step.get("ms")
            if isinstance(ms, int) and not isinstance(ms, bool) and ms >= 0:
                entry["ms"] = ms
            return entry
    return None


@dataclass
class DiagnosisResult:
    """诊断结果 + 本轮用于解析 AI 配置/记账的项目目标（不进入 prompt）。"""

    payload: dict[str, Any]
    target_project_id: int | None = None
    scope_kind: str = "global"


async def diagnose_call_logs(
    session: AsyncSession,
    user: User,
    *,
    text: str,
    args: dict[str, Any] | None,
    context: dict[str, Any] | None,
    locale: str,
) -> DiagnosisResult:
    """聚合调用日志；任何查询异常都降级成可展示的 error 载荷。"""
    english = _english(locale)
    args = args if isinstance(args, dict) else {}
    ctx = context if isinstance(context, dict) else {}
    # 坏值（非数值 / NaN / ±Inf）不能逃逸成 500，也不该被夹成 90 天全量
    # 查询：统一回退默认 24h（边界测试实测 "abc" 曾在 try 外抛 ValueError）。
    try:
        raw_hours = float(args.get("hours") or DEFAULT_HOURS)
    except (TypeError, ValueError):
        raw_hours = DEFAULT_HOURS
    if not math.isfinite(raw_hours):
        raw_hours = DEFAULT_HOURS
    hours = _clamp_hours(raw_hours)
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=hours)
    try:
        return await _diagnose(
            session, user, text=text, args=args, ctx=ctx,
            hours=hours, start=start, end=end, english=english,
        )
    except Exception:  # noqa: BLE001 - 诊断失败不能把助手打成 500
        logger.exception("AI 调用日志诊断失败 user=%s", getattr(user, "id", None))
        return DiagnosisResult(payload=_error_payload(hours, english))


def _status_conditions(codes: list[Any]) -> Any | None:
    """把状态码列表（含 4xx / 5xx 通配）变成 SQL 条件。"""
    conds = []
    for code in codes:
        if isinstance(code, int) and 400 <= code <= 599:
            conds.append(RequestLog.response_status == code)
        elif code in ("4xx", "5xx"):
            base = 400 if code == "4xx" else 500
            conds.append(RequestLog.response_status.between(base, base + 99))
    return or_(*conds) if conds else None


async def _diagnose(
    session: AsyncSession,
    user: User,
    *,
    text: str,
    args: dict[str, Any],
    ctx: dict[str, Any],
    hours: float,
    start: datetime,
    end: datetime,
    english: bool,
) -> DiagnosisResult:
    visible = await member_project_ids(session, user)
    window = {
        "hours": hours,
        "label": _human_window(hours, english),
        "start": _iso(start),
        "end": _iso(end),
    }
    notes: list[str] = []
    # 日历词（今天/昨天/本周）没有时区信息，暂时按相对窗口近似。必须显式
    # 说明实际窗口，不能把「昨天」静默当 24h。
    if _CALENDAR_RE.search(text or ""):
        notes.append(
            "Calendar wording (today/yesterday/this week) is approximated by the "
            "relative window in time_range; exact calendar boundaries are not split yet."
            if english else
            "「今天/昨天/本周」等日历范围暂按 time_range 中的相对窗口近似查询，"
            "尚未按日历边界切分。"
        )
    if visible is None:
        notes.append(
            "Admin scope: all projects and logs without a project are included."
            if english else
            "管理员范围：包含全部项目与未归属项目的日志。"
        )

    explicit_log_id = args.get("log_id")
    if isinstance(explicit_log_id, int) and explicit_log_id > 0:
        return await _diagnose_explicit_log(
            session, visible, explicit_log_id, window=window,
            notes=notes, english=english,
        )

    # 显式收窄：只有「这个项目 / 这个接口」才读上下文；全局词已在校验层压掉。
    project_filter: int | None = None
    api_filter: int | None = None
    api_name: str | None = None
    project_name: str | None = None
    target_project_id: int | None = None
    scope_kind = "global"
    context_ignored = False
    if args.get("current_api"):
        raw_api = ctx.get("target_api_id")
        if not isinstance(raw_api, int) or isinstance(raw_api, bool):
            raw_api = ctx.get("api_id")
        api_id = raw_api if isinstance(raw_api, int) and not isinstance(raw_api, bool) else None
        if api_id is None or api_id <= 0:
            notes.append(
                "No current API id was supplied; the query ran across all projects."
                if english else
                "没有可用的当前接口，已按全局范围查询。"
            )
        else:
            api = await session.get(Api, api_id)
            if api is None or not _visible(visible, api.project_id):
                return DiagnosisResult(
                    payload=_denied_payload(window, english, kind="api"),
                    scope_kind="denied",
                )
            api_filter = api.id
            api_name = _safe_text(api.name)
            project_filter = api.project_id
            target_project_id = api.project_id
            scope_kind = "api"
    elif args.get("current_project"):
        raw_project = ctx.get("project_id")
        if isinstance(raw_project, int) and not isinstance(raw_project, bool) and raw_project > 0:
            project = await session.get(Project, raw_project)
            if project is None or not _visible(visible, project.id):
                return DiagnosisResult(
                    payload=_denied_payload(window, english, kind="project"),
                    scope_kind="denied",
                )
            project_filter = project.id
            project_name = _safe_text(project.name)
            target_project_id = project.id
            scope_kind = "project"
        else:
            notes.append(
                "No current project id was supplied; the query ran across all projects."
                if english else
                "没有可用的当前项目，已按全局范围查询。"
            )
    if args.get("global_scope") and (
        ctx.get("project_id") is not None or ctx.get("api_id") is not None
        or ctx.get("target_api_id") is not None
    ):
        context_ignored = True
        notes.append(
            "The question asked for all projects; the current page's project/API was ignored."
            if english else
            "问题问的是所有项目，已忽略当前页面选中的项目/接口。"
        )

    if visible is not None and not visible:
        payload = _empty_payload(window, english, scope_kind, notes)
        payload["scope"]["visible_projects"] = 0
        notes.append(
            "This account is not a member of any project, so it has no call logs to query."
            if english else
            "当前账号不是任何项目的成员，因此没有可查询的调用日志。"
        )
        payload["notes"] = notes
        payload["direct_answer"] = _direct_answer(payload, english)
        return DiagnosisResult(payload=_finalize(payload), scope_kind=scope_kind)

    # 问题里点名了项目/接口时收窄范围；只在可见范围内匹配，重名退回全局并
    # 说明原因。显式「所有项目」与页面上下文（这个项目/这个接口）优先级更高。
    if (project_filter is None and api_filter is None
            and not args.get("global_scope")):
        (named_project, named_project_name, named_api, named_api_name,
         named_kind, named_target, named_notes) = await _resolve_named_scope(
            session, visible, text, english,
        )
        notes.extend(named_notes)
        if named_kind is not None:
            project_filter = named_project
            project_name = named_project_name
            api_filter = named_api
            api_name = named_api_name
            scope_kind = named_kind
            target_project_id = named_target

    scope_conds: list[Any] = []
    if visible is not None:
        scope_conds.append(RequestLog.project_id.in_(visible))
    if project_filter is not None:
        scope_conds.append(RequestLog.project_id == project_filter)
    if api_filter is not None:
        scope_conds.append(RequestLog.api_id == api_filter)
    status_codes_arg = list(args.get("status_codes") or [])
    status_cond = _status_conditions(status_codes_arg)
    if status_cond is not None:
        scope_conds.append(status_cond)
    conds = [
        RequestLog.created_at >= _naive_utc(start),
        RequestLog.created_at <= _naive_utc(end),
        *scope_conds,
    ]

    summary_row = (
        await session.execute(
            select(
                func.count(RequestLog.id).label("total"),
                func.coalesce(
                    func.sum(case((RequestLog.response_status >= 500, 1), else_=0)), 0,
                ).label("server_errors"),
                func.coalesce(
                    func.sum(case((and_(
                        RequestLog.response_status >= 400,
                        RequestLog.response_status < 500,
                    ), 1), else_=0)), 0,
                ).label("client_errors"),
                func.coalesce(
                    func.sum(case((
                        and_(
                            RequestLog.api_id.is_(None),
                            _not_successful_fallback(),
                        ),
                        1,
                    ), else_=0)), 0,
                ).label("unmatched"),
                func.coalesce(
                    func.sum(case((RequestLog.latency_ms >= SLOW_MS, 1), else_=0)), 0,
                ).label("slow"),
                func.avg(RequestLog.latency_ms).label("avg_ms"),
                func.max(RequestLog.latency_ms).label("max_ms"),
                func.count(distinct(RequestLog.project_id)).label("active_projects"),
            ).where(*conds)
        )
    ).one()
    total = int(summary_row.total or 0)
    server_errors = int(summary_row.server_errors or 0)
    summary = {
        "total": total,
        "server_errors": server_errors,
        "client_errors": int(summary_row.client_errors or 0),
        "unmatched": int(summary_row.unmatched or 0),
        "slow_requests": int(summary_row.slow or 0),
        "error_rate": round(server_errors / total, 4) if total else 0.0,
        "avg_latency_ms": (
            round(float(summary_row.avg_ms), 1)
            if summary_row.avg_ms is not None else None
        ),
        "max_latency_ms": int(summary_row.max_ms) if summary_row.max_ms is not None else None,
        "active_projects": int(summary_row.active_projects or 0),
    }
    p95_ms = p99_ms = None
    latency_samples = 0
    if args.get("percentile"):
        p95_ms, p99_ms, latency_samples = await _latency_percentiles(
            session, conds,
        )
        summary["p95_latency_ms"] = p95_ms
        summary["p99_latency_ms"] = p99_ms
        summary["latency_samples"] = latency_samples

    ranking = await _project_ranking(session, conds, english)
    top_apis = await _top_apis(session, conds, english)
    status_codes = await _status_codes(session, conds)
    failure_rules = await _failure_rules(session, conds, english)
    unmatched_paths = await _unmatched_paths(session, conds)
    slow_apis = await _slow_apis(session, conds, english)
    anomalies, anomalies_truncated = await _recent_anomalies(
        session, conds, english,
    )
    anomaly_kinds = await _anomaly_kinds(session, conds, total, english)
    anomaly_total = sum(int(row["count"]) for row in anomaly_kinds)
    trend = await _trend(
        session, scope_conds=scope_conds, start=start, end=end,
        total=total, anomaly_kinds=anomaly_kinds,
        anomaly_total=anomaly_total,
    )
    daily_requested = bool(args.get("daily"))
    daily: list[dict[str, Any]] = []
    daily_by_api: list[dict[str, Any]] = []
    daily_by_project: list[dict[str, Any]] = []
    daily_truncated = False
    if daily_requested:
        # 跨时区用户会把 UTC 日期当本地日期；先说清口径，别让 00:00 附近的
        # 调用被误读成「昨天/今天」分桶错误。
        notes.insert(
            0,
            "Daily dates use the server's UTC calendar day."
            if english else
            "按天日期按服务端 UTC 自然日划分。",
        )
        cutoff, daily_truncated = _daily_bounds(start, end)
        cutoff_naive = _naive_utc(cutoff)
        daily = await _daily_summary(session, conds, cutoff_naive)
        daily_by_api = await _daily_by_api(
            session, conds, cutoff_naive, english,
        )
        daily_by_project = await _daily_by_project(
            session, conds, cutoff_naive, english,
        )
        if daily_truncated:
            notes.append(
                _DAILY_TRUNCATED_EN if english else _DAILY_TRUNCATED_ZH
            )

    hourly_requested = bool(args.get("hourly"))
    hourly: list[dict[str, Any]] = []
    if hourly_requested:
        if hours > 24:
            notes.append(_HOURLY_ACCUM_EN if english else _HOURLY_ACCUM_ZH)
        hourly = await _hourly_summary(session, conds)

    ips_requested = bool(args.get("ips"))
    top_ips = await _top_ips(session, conds) if ips_requested else []
    unique_ips = 0
    unique_ips_truncated = False
    if ips_requested:
        unique_ips, unique_ips_truncated = await _unique_ips(session, conds)
    if ips_requested:
        # 必须和数字一起给出：XFF 可被客户端随意填写，排行榜不是可信身份。
        notes.append(_IP_CAVEAT_EN if english else _IP_CAVEAT_ZH)

    scope = {
        "kind": scope_kind,
        "visible_projects": len(visible) if visible is not None else None,
        "project": project_name,
        "api": api_name,
        "context_ignored": context_ignored,
    }
    if status_cond is not None:
        scope["status_codes"] = status_codes_arg
    payload: dict[str, Any] = {
        "time_range": window,
        "scope": scope,
        "summary": summary,
        "project_ranking": ranking,
        "top_apis": top_apis,
        "status_codes": status_codes,
        "failure_rules": failure_rules,
        "unmatched_paths": unmatched_paths,
        "slow_apis": slow_apis,
        "recent_anomalies": anomalies,
        "anomalies_truncated": anomalies_truncated,
        "anomaly_kinds": anomaly_kinds,
        "anomaly_total": anomaly_total,
        "trend": trend,
        "notes": notes,
        "truncated": False,
        "omitted": [],
    }
    if daily_requested:
        payload["daily"] = daily
        payload["daily_by_api"] = daily_by_api
        payload["daily_by_project"] = daily_by_project
        payload["daily_truncated"] = daily_truncated
    if hourly_requested:
        payload["hourly"] = hourly
    if ips_requested:
        payload["top_ips"] = top_ips
        payload["unique_ips"] = unique_ips
        payload["unique_ips_truncated"] = unique_ips_truncated
    # 用户点名问某个指标时，事实回答把该指标放在结论里，而不是只给总数。
    focus = [
        key for key in ("hourly", "rate", "latency", "percentile")
        if args.get(key)
    ]
    if focus:
        payload["focus"] = focus
    payload["direct_answer"] = _direct_answer(payload, english)
    return DiagnosisResult(
        payload=_finalize(payload),
        target_project_id=target_project_id,
        scope_kind=scope_kind,
    )


def _mention(value: Any, text_lc: str) -> bool:
    """名称是否作为完整片段出现在问题里（忽略通用词与单字符）。"""
    name = (value or "").strip().casefold()
    return (
        len(name) >= 2
        and name not in _NAMED_SCOPE_STOPWORDS
        and name in text_lc
    )


def _names_preview(values: list[str]) -> str:
    unique = list(dict.fromkeys(v for v in values if v))
    return "、".join(unique[:3])


async def _resolve_named_scope(
    session: AsyncSession,
    visible: list[int] | None,
    text: str,
    english: bool,
) -> tuple[
    int | None, str | None, int | None, str | None,
    str | None, int | None, list[str],
]:
    """把问题里点名的项目/接口解析成查询范围。

    返回 ``(project_filter, project_name, api_filter, api_name, scope_kind,
    target_project_id, notes)``；``scope_kind`` 为 None 表示没有唯一命中
    （调用方保持原范围）。只在可见范围内匹配，重名绝不猜。
    """
    notes: list[str] = []
    text_lc = unicodedata.normalize("NFKC", text or "").casefold()
    if not text_lc:
        return None, None, None, None, None, None, notes

    project_cond = or_(
        and_(
            Project.name.isnot(None),
            func.length(Project.name) >= 2,
            func.instr(func.lower(text_lc), func.lower(Project.name)) > 0,
        ),
        and_(
            func.length(func.coalesce(Project.code, "")) >= 2,
            func.instr(
                func.lower(text_lc), func.lower(func.coalesce(Project.code, "")),
            ) > 0,
        ),
    )
    stmt = select(Project.id, Project.code, Project.name).where(project_cond)
    if visible is not None:
        stmt = stmt.where(Project.id.in_(visible))
    project_rows = [
        row for row in (await session.execute(stmt)).all()
        if _mention(row.name, text_lc) or _mention(row.code, text_lc)
    ]

    if len(project_rows) > 1:
        preview = _names_preview([str(row.name or row.code) for row in project_rows])
        notes.append(
            f"Project names in the question match multiple visible projects "
            f"({preview}); the query ran across all projects."
            if english else
            f"问题中提到的项目名匹配到多个可见项目（{preview}），无法唯一定位，"
            "已按全局范围查询。"
        )
        return None, None, None, None, None, None, notes

    if project_rows:
        project = project_rows[0]
        project_id = int(project.id)
        project_name = _safe_text(project.name) if project.name else None
        api_rows = await _named_apis(session, [project_id], text_lc, visible)
        if len(api_rows) > 1:
            preview = _names_preview([str(row.name) for row in api_rows])
            notes.append(
                f"API names in the question match multiple APIs in "
                f"「{project_name}」({preview}); the project scope was used."
                if english else
                f"问题中提到的接口名在项目「{project_name}」内匹配到多个接口"
                f"（{preview}），无法唯一定位，已按项目范围查询。"
            )
            return project_id, project_name, None, None, "project", project_id, notes
        if api_rows:
            api = api_rows[0]
            return (
                project_id, project_name, int(api.id), _safe_text(api.name),
                "api", project_id, notes,
            )
        return project_id, project_name, None, None, "project", project_id, notes

    api_rows = await _named_apis(session, visible, text_lc, visible)
    if len(api_rows) > 1:
        preview = _names_preview([str(row.name) for row in api_rows])
        notes.append(
            f"API names in the question match multiple visible APIs "
            f"({preview}); the query ran across all projects."
            if english else
            f"问题中提到的接口名匹配到多个可见接口（{preview}），无法唯一定位，"
            "已按全局范围查询。"
        )
        return None, None, None, None, None, None, notes
    if api_rows:
        api = api_rows[0]
        project = await session.get(Project, int(api.project_id))
        project_name = (
            _safe_text(project.name)
            if project is not None and project.name else None
        )
        return (
            int(api.project_id), project_name, int(api.id), _safe_text(api.name),
            "api", int(api.project_id), notes,
        )
    return None, None, None, None, None, None, notes


async def _named_apis(
    session: AsyncSession,
    project_ids: list[int] | None,
    text_lc: str,
    visible: list[int] | None,
) -> list[Any]:
    """按名称匹配可见接口；``project_ids`` 为 None 时在可见范围全量匹配。"""
    stmt = select(Api.id, Api.project_id, Api.name).where(
        Api.name.isnot(None),
        func.length(Api.name) >= 2,
        func.instr(func.lower(text_lc), func.lower(Api.name)) > 0,
    )
    if project_ids is not None:
        stmt = stmt.where(Api.project_id.in_(project_ids))
    elif visible is not None:
        stmt = stmt.where(Api.project_id.in_(visible))
    return [
        row for row in (await session.execute(stmt)).all()
        if _mention(row.name, text_lc)
    ]


def _visible(visible: list[int] | None, project_id: int | None) -> bool:
    if visible is None:
        return True
    if project_id is None:
        return False
    return project_id in visible


def _not_successful_fallback():
    """排除「未命中 mock 但上游兜底成功」的记录（status<400 的 fallback_upstream）。

    这类请求 ``api_id`` 为空，旧判据会把它算成异常/未命中；实际用户拿到的是
    200 成功响应，列进「最近异常」会误导排障。
    """
    return or_(
        RequestLog.matched_rule.is_(None),
        RequestLog.matched_rule != "fallback_upstream",
        RequestLog.response_status.is_(None),
        RequestLog.response_status >= 400,
    )


async def _project_names(
    session: AsyncSession, project_ids: list[int],
) -> dict[int, str]:
    if not project_ids:
        return {}
    rows = (
        await session.execute(
            select(Project.id, Project.name).where(Project.id.in_(project_ids))
        )
    ).all()
    return {int(pid): name for pid, name in rows}


def _project_label(
    names: dict[int, str], project_id: int | None, english: bool,
) -> str:
    if project_id is None:
        return "Unattributed project" if english else "未归属项目"
    name = names.get(project_id)
    if name:
        return _safe_text(name)
    return "Deleted project" if english else "已删除项目"


async def _project_ranking(
    session: AsyncSession, conds: list[Any], english: bool,
) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(
                RequestLog.project_id.label("pid"),
                func.count(RequestLog.id).label("calls"),
                func.coalesce(
                    func.sum(case((RequestLog.response_status >= 500, 1), else_=0)), 0,
                ).label("errors"),
                func.avg(RequestLog.latency_ms).label("avg_ms"),
            )
            .where(*conds)
            .group_by(RequestLog.project_id)
            .order_by(func.count(RequestLog.id).desc(), RequestLog.project_id.asc())
            .limit(10)
        )
    ).all()
    names = await _project_names(
        session, [int(r.pid) for r in rows if r.pid is not None],
    )
    return [
        {
            "project": _project_label(names, r.pid, english),
            "calls": int(r.calls or 0),
            "server_errors": int(r.errors or 0),
            "avg_latency_ms": round(float(r.avg_ms), 1) if r.avg_ms is not None else None,
        }
        for r in rows
    ]


async def _top_apis(
    session: AsyncSession, conds: list[Any], english: bool,
) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(
                RequestLog.api_id.label("api_id"),
                func.max(RequestLog.api_name).label("api_name"),
                func.max(RequestLog.project_id).label("pid"),
                func.count(RequestLog.id).label("calls"),
                func.coalesce(
                    func.sum(case((RequestLog.response_status >= 500, 1), else_=0)), 0,
                ).label("errors"),
                func.avg(RequestLog.latency_ms).label("avg_ms"),
            )
            .where(*conds, RequestLog.api_id.isnot(None))
            .group_by(RequestLog.api_id)
            .order_by(func.count(RequestLog.id).desc(), RequestLog.api_id.asc())
            .limit(10)
        )
    ).all()
    names = await _project_names(
        session, [int(r.pid) for r in rows if r.pid is not None],
    )
    return [
        {
            "api": _api_label(r.api_name, english),
            "project": _project_label(names, r.pid, english),
            "calls": int(r.calls or 0),
            "server_errors": int(r.errors or 0),
            "avg_latency_ms": round(float(r.avg_ms), 1) if r.avg_ms is not None else None,
        }
        for r in rows
    ]


async def _top_ips(
    session: AsyncSession, conds: list[Any],
) -> list[dict[str, Any]]:
    """调用方 IP 排行（只按本次诊断的可见性范围聚合）。

    ``client_ip`` 来自 ``X-Forwarded-For`` 首段或直连地址，可被伪造；这里
    只做计数与最近时间，不把 IP 当身份。空 IP 不参与排行，避免 null 聚合
    成一行「未知来源」误导排障。
    """
    rows = (
        await session.execute(
            select(
                RequestLog.client_ip.label("client_ip"),
                func.count(RequestLog.id).label("calls"),
                func.coalesce(
                    func.sum(case((RequestLog.response_status >= 500, 1), else_=0)), 0,
                ).label("errors"),
                func.max(RequestLog.created_at).label("last_at"),
            )
            .where(
                *conds,
                RequestLog.client_ip.isnot(None),
                func.trim(RequestLog.client_ip) != "",
            )
            .group_by(RequestLog.client_ip)
            .order_by(
                func.count(RequestLog.id).desc(),
                RequestLog.client_ip.asc(),
            )
            # 多取一些再在 Python 侧校验/合并：历史数据里的 "\t"、非 IP 文本
            # 和等价 IPv6 写法都不能直接占排行位置。
            .limit(50)
        )
    ).all()
    merged: dict[str, dict[str, Any]] = {}
    for r in rows:
        ip = _valid_ip(r.client_ip)
        if ip is None:
            continue
        last_at = _iso(r.last_at)
        item = merged.get(ip)
        if item is None:
            merged[ip] = {
                "ip": ip,
                "calls": int(r.calls or 0),
                "server_errors": int(r.errors or 0),
                "last_at": last_at,
            }
        else:
            item["calls"] += int(r.calls or 0)
            item["server_errors"] += int(r.errors or 0)
            if last_at and (not item["last_at"] or last_at > item["last_at"]):
                item["last_at"] = last_at
    return sorted(
        merged.values(), key=lambda row: (-row["calls"], row["ip"]),
    )[:10]


async def _unique_ips(
    session: AsyncSession, conds: list[Any],
) -> tuple[int, bool]:
    """不同客户端 IP 数（有界）：只扫前 LIMIT+1 个原始写法。

    同一地址的不同 IPv6 写法、空白文本、非法 IP 都在 Python 侧归一化：
    SQL 的 count(distinct) 会把等价写法算成多个，也可能把脏文本算进去。
    返回 ``(count, truncated)``；truncated 时 count 只是下限。
    """
    rows = (
        await session.execute(
            select(RequestLog.client_ip)
            .where(
                *conds,
                RequestLog.client_ip.isnot(None),
                func.trim(RequestLog.client_ip) != "",
            )
            .group_by(RequestLog.client_ip)
            .order_by(RequestLog.client_ip.asc())
            .limit(UNIQUE_IPS_LIMIT + 1)
        )
    ).scalars().all()
    seen: set[str] = set()
    for raw in rows:
        ip = _valid_ip(raw)
        if ip is not None:
            seen.add(ip)
    truncated = len(rows) > UNIQUE_IPS_LIMIT
    # 展示值同样夹到上限：否则会出现「至少 1001 个（上限 1000 个）」。
    return min(len(seen), UNIQUE_IPS_LIMIT), truncated


async def _hourly_summary(
    session: AsyncSession, conds: list[Any],
) -> list[dict[str, Any]]:
    """按 UTC 小时聚合；只返回有调用的时段，空桶由调用方解释成 0。"""
    hour = func.hour(RequestLog.created_at).label("hour")
    rows = (
        await session.execute(
            select(
                hour,
                func.count(RequestLog.id).label("calls"),
                func.coalesce(
                    func.sum(case((RequestLog.response_status >= 500, 1), else_=0)),
                    0,
                ).label("errors"),
            )
            .where(*conds)
            .group_by(hour)
            .order_by(hour)
        )
    ).all()
    return [
        {
            "hour": int(r.hour),
            "calls": int(r.calls or 0),
            "server_errors": int(r.errors or 0),
        }
        for r in rows
        if r.hour is not None
    ]


def _daily_bounds(start: datetime, end: datetime) -> tuple[datetime, bool]:
    """按天明细的时间下界与截断标记：最多回看 DAILY_MAX_DAYS × 24 小时。

    用时长而不是「今日 00:00 − N 天」做下界：后者会让「最近 14 天」这种
    正好 336h 的窗口也报截断，并静默丢掉首日不足一天的部分。按 UTC 自然日
    分组后，14 天窗口最多跨 15 个日期桶（首日不足一天）。
    """
    floor = end - timedelta(days=DAILY_MAX_DAYS)
    return max(start, floor), start < floor


async def _daily_summary(
    session: AsyncSession, conds: list[Any], cutoff: datetime,
) -> list[dict[str, Any]]:
    day = func.date(RequestLog.created_at).label("day")
    rows = (
        await session.execute(
            select(
                day,
                func.count(RequestLog.id).label("calls"),
                func.coalesce(
                    func.sum(case((RequestLog.response_status >= 500, 1), else_=0)),
                    0,
                ).label("errors"),
            )
            .where(*conds, RequestLog.created_at >= cutoff)
            .group_by(day)
            .order_by(day)
        )
    ).all()
    return [
        {
            "date": str(r.day)[:10],
            "calls": int(r.calls or 0),
            "server_errors": int(r.errors or 0),
        }
        for r in rows
    ][-(DAILY_MAX_DAYS + 1):]


async def _daily_by_api(
    session: AsyncSession, conds: list[Any], cutoff: datetime, english: bool,
) -> list[dict[str, Any]]:
    """调用量前 3 的接口按天明细（同一段有界窗口）。"""
    base = (
        *conds,
        RequestLog.created_at >= cutoff,
        RequestLog.api_id.isnot(None),
    )
    top_rows = (
        await session.execute(
            select(RequestLog.api_id.label("api_id"))
            .where(*base)
            .group_by(RequestLog.api_id)
            .order_by(func.count(RequestLog.id).desc(), RequestLog.api_id.asc())
            .limit(DAILY_TOP_ENTITIES)
        )
    ).all()
    top_ids = [int(r.api_id) for r in top_rows if r.api_id is not None]
    if not top_ids:
        return []
    day = func.date(RequestLog.created_at).label("day")
    rows = (
        await session.execute(
            select(
                day,
                RequestLog.api_id.label("api_id"),
                func.max(RequestLog.api_name).label("api_name"),
                func.max(RequestLog.project_id).label("pid"),
                func.count(RequestLog.id).label("calls"),
            )
            .where(*base, RequestLog.api_id.in_(top_ids))
            .group_by(day, RequestLog.api_id)
            .order_by(day, RequestLog.api_id)
        )
    ).all()
    names = await _project_names(
        session, [int(r.pid) for r in rows if r.pid is not None],
    )
    # api_name 是按天取 max 的：同一接口前几天的名字为空时，会今天叫
    # 「订单列表」、昨天叫「未知接口」。按 api_id 收敛成最新一个非空名字，
    # 保证同接口在所有日期行只有一个标签。
    labels: dict[int, str] = {}
    for r in rows:
        cleaned = _safe_text(r.api_name).strip() if r.api_name else ""
        if cleaned:
            labels[int(r.api_id)] = cleaned
    return [
        {
            "date": str(r.day)[:10],
            "api": _api_label(labels.get(int(r.api_id)), english),
            "project": _project_label(names, r.pid, english),
            "calls": int(r.calls or 0),
        }
        for r in rows
    ]


async def _daily_by_project(
    session: AsyncSession, conds: list[Any], cutoff: datetime, english: bool,
) -> list[dict[str, Any]]:
    """调用量前 3 的项目按天明细（同一段有界窗口）。"""
    base = (
        *conds,
        RequestLog.created_at >= cutoff,
        RequestLog.project_id.isnot(None),
    )
    top_rows = (
        await session.execute(
            select(RequestLog.project_id.label("pid"))
            .where(*base)
            .group_by(RequestLog.project_id)
            .order_by(func.count(RequestLog.id).desc(), RequestLog.project_id.asc())
            .limit(DAILY_TOP_ENTITIES)
        )
    ).all()
    top_ids = [int(r.pid) for r in top_rows if r.pid is not None]
    if not top_ids:
        return []
    day = func.date(RequestLog.created_at).label("day")
    rows = (
        await session.execute(
            select(
                day,
                RequestLog.project_id.label("pid"),
                func.count(RequestLog.id).label("calls"),
            )
            .where(*base, RequestLog.project_id.in_(top_ids))
            .group_by(day, RequestLog.project_id)
            .order_by(day, RequestLog.project_id)
        )
    ).all()
    names = await _project_names(
        session, [int(r.pid) for r in rows if r.pid is not None],
    )
    return [
        {
            "date": str(r.day)[:10],
            "project": _project_label(names, r.pid, english),
            "calls": int(r.calls or 0),
        }
        for r in rows
    ]


def _nearest_rank(values: list[int], percentile: float) -> int | None:
    """最近秩分位（nearest-rank）：ceil(P/100 × N) 处的样本，不做插值。

    与平均/最大延迟一样是整数毫秒；插值分位数会造出数据库里不存在的值，
    排障时反而误导。
    """
    if not values:
        return None
    rank = max(1, math.ceil(percentile / 100 * len(values)))
    return values[min(rank, len(values)) - 1]


async def _latency_percentiles(
    session: AsyncSession, conds: list[Any],
) -> tuple[int | None, int | None, int]:
    """P95/P99（最近秩）与参与计算的样本数；缺延迟的日志不参与。

    只在用户点名分位值时才跑：排序 90 天全量延迟是重查询，不能每轮诊断
    都付一次。样本上界与 UNIQUE_IPS_LIMIT 同思路——只取前 20001 个延迟
    值，超出时按截断样本计算并如实返回样本数上限说明。
    """
    rows = (
        await session.execute(
            select(RequestLog.latency_ms)
            .where(
                *conds,
                RequestLog.latency_ms.isnot(None),
            )
            .order_by(RequestLog.latency_ms.asc())
            .limit(20001)
        )
    ).scalars().all()
    samples = [int(v) for v in rows]
    return (
        _nearest_rank(samples, 95),
        _nearest_rank(samples, 99),
        len(samples),
    )


async def _status_codes(
    session: AsyncSession, conds: list[Any],
) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(
                RequestLog.response_status.label("status"),
                func.count(RequestLog.id).label("count"),
            )
            .where(*conds, RequestLog.response_status.isnot(None))
            .group_by(RequestLog.response_status)
            .order_by(func.count(RequestLog.id).desc(), RequestLog.response_status.asc())
            .limit(10)
        )
    ).all()
    return [{"status": int(r.status), "count": int(r.count or 0)} for r in rows]


async def _failure_rules(
    session: AsyncSession, conds: list[Any], english: bool,
) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(
                RequestLog.matched_rule.label("rule"),
                func.count(RequestLog.id).label("count"),
                func.max(RequestLog.response_status).label("status"),
            )
            .where(*conds, RequestLog.matched_rule.in_(list(FAILURE_RULES)))
            .group_by(RequestLog.matched_rule)
            .order_by(func.count(RequestLog.id).desc(), RequestLog.matched_rule.asc())
            .limit(8)
        )
    ).all()
    return [
        {
            "rule": r.rule,
            "reason": _reason(str(r.rule), english),
            "count": int(r.count or 0),
            "last_status": int(r.status) if r.status is not None else None,
        }
        for r in rows
    ]


async def _unmatched_paths(
    session: AsyncSession, conds: list[Any],
) -> list[dict[str, Any]]:
    base = (
        *conds,
        RequestLog.api_id.is_(None),
        _not_successful_fallback(),
    )
    agg = (
        select(
            RequestLog.request_path.label("path"),
            func.count(RequestLog.id).label("count"),
            func.max(RequestLog.created_at).label("last_at"),
        )
        .where(*base)
        .group_by(RequestLog.request_path)
        .subquery()
    )
    # 「最近状态码」取该路径最后一条记录的状态。`max(response_status)`
    # 语义是「最严重的状态」，旧实现会把历史 500 显示在一条刚成功的
    # 406 记录旁边。
    ranked = (
        select(
            RequestLog.request_path.label("path"),
            RequestLog.response_status.label("status"),
            func.row_number().over(
                partition_by=RequestLog.request_path,
                order_by=(RequestLog.created_at.desc(), RequestLog.id.desc()),
            ).label("rn"),
        )
        .where(*base)
        .subquery()
    )
    rows = (
        await session.execute(
            select(agg.c.path, agg.c.count, agg.c.last_at, ranked.c.status)
            .join(ranked, and_(ranked.c.path == agg.c.path, ranked.c.rn == 1))
            .order_by(agg.c.count.desc(), agg.c.path.asc())
            .limit(8)
        )
    ).all()
    return [
        {
            "path": _safe_text(redact_path(r.path) or ""),
            "count": int(r.count or 0),
            "last_status": int(r.status) if r.status is not None else None,
            "last_at": _iso(r.last_at),
        }
        for r in rows
    ]


async def _slow_apis(
    session: AsyncSession, conds: list[Any], english: bool,
) -> list[dict[str, Any]]:
    slow = func.sum(case((RequestLog.latency_ms >= SLOW_MS, 1), else_=0))
    rows = (
        await session.execute(
            select(
                RequestLog.api_id.label("api_id"),
                func.max(RequestLog.api_name).label("api_name"),
                func.count(RequestLog.id).label("calls"),
                slow.label("slow"),
                func.avg(RequestLog.latency_ms).label("avg_ms"),
                func.max(RequestLog.latency_ms).label("max_ms"),
            )
            .where(
                *conds,
                RequestLog.api_id.isnot(None),
                RequestLog.latency_ms.isnot(None),
            )
            .group_by(RequestLog.api_id)
            .having(slow > 0)
            .order_by(slow.desc(), func.avg(RequestLog.latency_ms).desc())
            .limit(5)
        )
    ).all()
    return [
        {
            "api": _api_label(r.api_name, english),
            "calls": int(r.calls or 0),
            "slow_requests": int(r.slow or 0),
            "avg_latency_ms": round(float(r.avg_ms), 1) if r.avg_ms is not None else None,
            "max_latency_ms": int(r.max_ms) if r.max_ms is not None else None,
        }
        for r in rows
    ]


async def _recent_anomalies(
    session: AsyncSession, conds: list[Any], english: bool,
) -> tuple[list[dict[str, Any]], bool]:
    anomaly = or_(
        # 所有 4xx/5xx 都进异常列表：手册宣称覆盖 4xx，旧实现只认 406，
        # 429/401/403 会被 summary.client_errors 计数却看不到具体记录。
        RequestLog.response_status >= 400,
        RequestLog.matched_rule.in_(list(FAILURE_RULES)),
        RequestLog.api_id.is_(None),
        # 与 anomaly_kinds 的覆盖面保持一致：缺状态码与慢请求也是异常类型，
        # 明细里必须能找到，否则「总览有、明细永远没有」。
        RequestLog.response_status.is_(None),
        RequestLog.latency_ms >= SLOW_MS,
    )
    rows_all = (
        await session.execute(
            select(
                RequestLog.id.label("log_id"),
                RequestLog.created_at.label("created_at"),
                RequestLog.project_id.label("pid"),
                RequestLog.api_id.label("api_id"),
                RequestLog.api_name.label("api_name"),
                RequestLog.example_id.label("example_id"),
                RequestLog.example_name.label("example_name"),
                RequestLog.request_method.label("method"),
                RequestLog.request_path.label("path"),
                RequestLog.response_status.label("status"),
                RequestLog.latency_ms.label("latency_ms"),
                RequestLog.matched_rule.label("rule"),
                RequestLog.steps_detail.label("steps_detail"),
                RequestLog.match_diagnostics.label("match_diagnostics"),
            )
            .where(*conds, anomaly, _not_successful_fallback())
            .order_by(RequestLog.created_at.desc(), RequestLog.id.desc())
            # 多取一行只为判断是否截断；列表本身仍只展示 10 条。
            .limit(11)
        )
    ).all()
    truncated = len(rows_all) > 10
    rows = rows_all[:10]
    names = await _project_names(
        session, [int(r.pid) for r in rows if r.pid is not None],
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        rule = str(r.rule) if r.rule else None
        status = int(r.status) if r.status is not None else None
        latency = int(r.latency_ms) if r.latency_ms is not None else None
        kind = classify_anomaly(
            rule=rule, status=status, api_id=r.api_id,
            has_example=(
                r.example_id is not None
                or bool(str(r.example_name or "").strip())
            ),
            latency_ms=latency,
        )
        out.append({
            "log_id": int(r.log_id),
            "at": _iso(r.created_at),
            "project": _project_label(names, r.pid, english),
            "api": _safe_text(r.api_name) if r.api_name else None,
            "example": _safe_text(r.example_name) if r.example_name else None,
            "method": r.method,
            "path": _safe_text(redact_path(r.path) or ""),
            "status": status,
            "latency_ms": latency,
            "rule": rule,
            "kind": kind,
            # 没有任何失败规则时，旧实现显示「未知原因」；现在按证据给出
            # 「示例配置的状态码」这类真实归类，避免把有意的 401/402 误报成故障。
            "reason": (
                _reason(rule, english) if rule in FAILURE_RULES
                else _anomaly_kind_label(kind, english)
            ),
            "failed_step": _failed_step(r.steps_detail),
            # 406 的具体原因（缺哪个头 / 哪个 query / body 字段 / 变量未定义）。
            # 短版：只取第一个失败模板的前 2 条条件，避免列表行变成一堵墙。
            "match_failure": describe_match_failure(
                r.match_diagnostics, english,
                max_examples=1, max_conditions=2,
            ),
        })
    return out, truncated


def _orphan_flag():
    return case((RequestLog.api_id.is_(None), 1), else_=0)


def _has_example_flag():
    return case((
        or_(
            RequestLog.example_id.isnot(None),
            func.length(func.trim(func.coalesce(RequestLog.example_name, ""))) > 0,
        ),
        1,
    ), else_=0)


def _slow_flag():
    return case((
        and_(RequestLog.latency_ms.isnot(None), RequestLog.latency_ms >= SLOW_MS),
        1,
    ), else_=0)


async def _kind_top_apis(
    session: AsyncSession, conds: list[Any], english: bool,
) -> dict[str, list[dict[str, Any]]]:
    """规则型异常类型内按次数排序的接口（最多 MAX_KIND_APIS 个）。

    只统计有 api_id 的日志：孤儿记录没有接口可归，硬凑成「未知接口」会把
    不同类型的账混在一起。兜底成功（fallback_upstream 且 <400）不是异常，
    不能算进 upstream_failure。
    """
    rules = tuple(RULE_ANOMALY_KIND) + ("fallback_upstream",)
    rows = (
        await session.execute(
            select(
                RequestLog.matched_rule.label("rule"),
                RequestLog.api_id.label("api_id"),
                func.max(RequestLog.api_name).label("api_name"),
                func.max(RequestLog.request_path).label("path"),
                func.count(RequestLog.id).label("count"),
            )
            .where(
                *conds,
                RequestLog.matched_rule.in_(rules),
                RequestLog.api_id.isnot(None),
                or_(
                    RequestLog.matched_rule != "fallback_upstream",
                    RequestLog.response_status >= 400,
                ),
            )
            .group_by(RequestLog.matched_rule, RequestLog.api_id)
        )
    ).all()
    merged: dict[str, dict[int, dict[str, Any]]] = {}
    for r in rows:
        rule = str(r.rule)
        kind = RULE_ANOMALY_KIND.get(rule)
        if kind is None:
            if rule != "fallback_upstream":
                continue
            kind = "upstream_failure"
        entry = merged.setdefault(kind, {}).setdefault(
            int(r.api_id), {"api": None, "path": None, "count": 0},
        )
        entry["count"] += int(r.count or 0)
        if r.api_name and str(r.api_name).strip():
            entry["api"] = _safe_text(r.api_name)
        if r.path:
            entry["path"] = redact_path(str(r.path))

    out: dict[str, list[dict[str, Any]]] = {}
    for kind, per_api in merged.items():
        items = []
        for entry in per_api.values():
            label = (
                entry["api"] or entry["path"]
                or ("Unknown API" if english else "未知接口")
            )
            items.append({"api": label, "count": int(entry["count"])})
        items.sort(key=lambda item: (-item["count"], item["api"]))
        out[kind] = items
    return out


async def _anomaly_kinds(
    session: AsyncSession, conds: list[Any], total: int, english: bool,
) -> list[dict[str, Any]]:
    """把窗口内的异常调用按类型聚合（每类一行，含占比与首末时间）。

    SQL 只按原始证据分组——``matched_rule`` / ``response_status`` / 是否
    归属接口 / 是否慢——分类交给 ``classify_anomaly`` 唯一实现。把 CASE 写进
    SQL 会让判据出现第二份拷贝，规则一改就漂移。
    """
    orphan = _orphan_flag()
    has_example = _has_example_flag()
    slow = _slow_flag()
    # 粗过滤只减少扫描量，**不是**分类判据：它刻意比 classify_anomaly 宽
    # （失败规则 / 无归属 / 缺状态 / 4xx-5xx / 慢请求都可能命中）。常见命中
    # 规则来自平台写入的 matched_rule（match_type），不能把「有规则」当异常。
    anomaly = or_(
        RequestLog.matched_rule.in_(
            tuple(RULE_ANOMALY_KIND) + ("fallback_upstream",),
        ),
        RequestLog.response_status >= 400,
        RequestLog.response_status.is_(None),
        RequestLog.api_id.is_(None),
        RequestLog.latency_ms >= SLOW_MS,
    )
    rows = (
        await session.execute(
            select(
                RequestLog.matched_rule.label("rule"),
                RequestLog.response_status.label("status"),
                orphan.label("orphan"),
                has_example.label("has_example"),
                slow.label("slow"),
                func.count(RequestLog.id).label("count"),
                func.min(RequestLog.created_at).label("first_at"),
                func.max(RequestLog.created_at).label("last_at"),
            )
            .where(*conds, anomaly)
            .group_by(
                RequestLog.matched_rule,
                RequestLog.response_status,
                orphan,
                has_example,
                slow,
            )
        )
    ).all()

    merged: dict[str, dict[str, Any]] = {}
    for r in rows:
        rule = str(r.rule) if r.rule else None
        status = int(r.status) if r.status is not None else None
        kind = classify_anomaly(
            rule=rule, status=status,
            api_id=None if r.orphan else -1,
            has_example=bool(r.has_example),
            latency_ms=SLOW_MS if r.slow else None,
        )
        if kind is None:
            continue
        entry = merged.setdefault(kind, {
            "count": 0,
            "statuses": set(),
            "rules": set(),
            "rules_overflow": False,
            "first_at": None,
            "last_at": None,
        })
        entry["count"] += int(r.count or 0)
        if status is not None:
            entry["statuses"].add(status)
        if rule is not None and rule not in entry["rules"]:
            # matched_rule 是 String(100) 且无 DB 枚举；历史/直改数据可以让
            # 规则名数量无界。内存集合也只保留上界，溢出单独记标记。
            if len(entry["rules"]) < MAX_KIND_RULES:
                entry["rules"].add(rule)
            else:
                entry["rules_overflow"] = True
        if r.first_at is not None and (
            entry["first_at"] is None or r.first_at < entry["first_at"]
        ):
            entry["first_at"] = r.first_at
        if r.last_at is not None and (
            entry["last_at"] is None or r.last_at > entry["last_at"]
        ):
            entry["last_at"] = r.last_at

    top_apis = await _kind_top_apis(session, conds, english)
    out: list[dict[str, Any]] = []
    ordered = sorted(merged.items(), key=lambda item: (-item[1]["count"], item[0]))
    for kind, entry in ordered:
        label_zh, label_en, source, actionable = ANOMALY_KIND_META[kind]
        statuses = sorted(entry["statuses"])
        rules = sorted(entry["rules"])
        # 只把真正的失败规则拼进原因；match_type（exact / fuzzy）不是失败原因。
        # fallback_timeout 不在 FAILURE_RULES，但它是本类型的直接原因，也要拼。
        reason = "、".join(
            _reason(rule, english) for rule in rules
            if rule in FAILURE_RULES or rule == "fallback_timeout"
        ) or (label_en if english else label_zh)
        note_zh, note_en = ANOMALY_KIND_NOTE.get(kind, ("", ""))
        item = {
            "kind": kind,
            "label": label_en if english else label_zh,
            "source": source,
            "actionable": actionable,
            "count": entry["count"],
            # 两次查询之间若发生过写入（READ COMMITTED），share 也不能超过 1。
            "share": (
                min(1.0, round(entry["count"] / total, 4)) if total else 0.0
            ),
            "statuses": statuses[:MAX_KIND_STATUSES],
            "statuses_truncated": len(statuses) > MAX_KIND_STATUSES,
            # 规则名来自日志字段，按文本上界输出（不假设它一定是枚举）。
            "rules": [_safe_text(rule, 60) for rule in rules[:MAX_KIND_RULES]],
            "rules_truncated": bool(entry["rules_overflow"]),
            "reason": reason,
            "note": note_en if english else note_zh,
            "first_at": _iso(entry["first_at"]),
            "last_at": _iso(entry["last_at"]),
        }
        # 只有真的存在接口明细才输出字段：空列表 × 10 类会白占数百字节，
        # 把每日明细挤出上界（实测 90 天运行）。
        kind_apis = top_apis.get(kind) or []
        if kind_apis:
            item["top_apis"] = kind_apis[:MAX_KIND_APIS]
            item["top_apis_truncated"] = len(kind_apis) > MAX_KIND_APIS
        out.append(item)
    return out


async def _trend(
    session: AsyncSession,
    *,
    scope_conds: list[Any],
    start: datetime,
    end: datetime,
    total: int,
    anomaly_kinds: list[dict[str, Any]],
    anomaly_total: int,
) -> dict[str, Any]:
    """与紧邻的等长上一窗口对比：量级、新增状态码 / 规则 / 异常类型。

    一次分组查询同时覆盖两个窗口（按 ``created_at < start`` 分桶），分类仍由
    ``classify_anomaly`` 完成。上一窗口为空时不给倍数——0 为分母没有意义，
    也不能用 0.0 冒充「持平」。
    """
    prev_start = start - (end - start)
    is_prev = case((RequestLog.created_at < _naive_utc(start), 1), else_=0)
    orphan = _orphan_flag()
    has_example = _has_example_flag()
    slow = _slow_flag()
    rows = (
        await session.execute(
            select(
                is_prev.label("is_prev"),
                RequestLog.matched_rule.label("rule"),
                RequestLog.response_status.label("status"),
                orphan.label("orphan"),
                has_example.label("has_example"),
                slow.label("slow"),
                func.count(RequestLog.id).label("count"),
            )
            .where(
                RequestLog.created_at >= _naive_utc(prev_start),
                RequestLog.created_at <= _naive_utc(end),
                *scope_conds,
            )
            .group_by(
                is_prev,
                RequestLog.matched_rule,
                RequestLog.response_status,
                orphan,
                has_example,
                slow,
            )
        )
    ).all()

    prev_total = 0
    prev_statuses: set[int] = set()
    current_statuses: set[int] = set()
    prev_rules: set[str] = set()
    current_rule_counts: dict[str, int] = {}
    prev_kind_counts: dict[str, int] = {}
    for r in rows:
        count = int(r.count or 0)
        status = int(r.status) if r.status is not None else None
        rule = str(r.rule) if r.rule else None
        if r.is_prev:
            prev_total += count
            if status is not None:
                prev_statuses.add(status)
            if rule in FAILURE_RULES:
                prev_rules.add(rule)
            kind = classify_anomaly(
                rule=rule, status=status,
                api_id=None if r.orphan else -1,
                has_example=bool(r.has_example),
                latency_ms=SLOW_MS if r.slow else None,
            )
            if kind is not None:
                prev_kind_counts[kind] = prev_kind_counts.get(kind, 0) + count
        else:
            if status is not None:
                current_statuses.add(status)
            if rule in FAILURE_RULES:
                current_rule_counts[rule] = (
                    current_rule_counts.get(rule, 0) + count
                )

    new_statuses = sorted(current_statuses - prev_statuses)
    new_rules = sorted(
        (rule for rule in current_rule_counts if rule not in prev_rules),
        key=lambda rule: (-current_rule_counts[rule], rule),
    )
    new_kinds = [
        {
            "kind": row.get("kind"),
            "label": row.get("label"),
            "count": int(row.get("count") or 0),
        }
        for row in anomaly_kinds
        if row.get("kind") not in prev_kind_counts
    ]
    prev_anomaly_total = sum(prev_kind_counts.values())
    return {
        "prev_start": _iso(prev_start),
        "prev_end": _iso(start),
        "prev_total": prev_total,
        "total_delta": total - prev_total,
        # 0 为分母没有倍数可言；下游必须如实说「无基线」。
        "total_ratio": (
            round(total / prev_total, 4) if prev_total > 0 else None
        ),
        "prev_anomaly_total": prev_anomaly_total,
        "anomaly_delta": anomaly_total - prev_anomaly_total,
        "new_statuses": new_statuses[:MAX_KIND_STATUSES],
        "new_statuses_truncated": len(new_statuses) > MAX_KIND_STATUSES,
        "new_rules": new_rules[:MAX_KIND_RULES],
        "new_rules_truncated": len(new_rules) > MAX_KIND_RULES,
        "new_kinds": new_kinds,
    }


async def _diagnose_explicit_log(
    session: AsyncSession,
    visible: list[int] | None,
    log_id: int,
    *,
    window: dict[str, Any],
    notes: list[str],
    english: bool,
) -> DiagnosisResult:
    """日志详情「问 AI」：只查用户点名的那一条（不受时间窗限制）。

        可见性放进 SQL：非成员用任意 log_id 也只会扫到 0 行，避免先读出
        MEDIUMTEXT 请求/响应体再做内存过滤。
    """
    stmt = select(RequestLog).where(RequestLog.id == log_id)
    if visible is not None:
        if not visible:
            row = None
        else:
            stmt = stmt.where(RequestLog.project_id.in_(visible))
            row = (
                await session.execute(
                    stmt.order_by(RequestLog.created_at.desc()).limit(1)
                )
            ).scalars().first()
    else:
        row = (
            await session.execute(
                stmt.order_by(RequestLog.created_at.desc()).limit(1)
            )
        ).scalars().first()
    if row is None or not _visible(visible, row.project_id):
        # 不存在与无权返回同一形状：不泄露「这条日志存在但你看不到」。
        payload = _empty_payload(window, english, "denied", notes)
        payload["explicit_log"] = {"log_id": log_id, "found": False}
        payload["direct_answer"] = (
            f"Log #{log_id} was not found or is not accessible to you."
            if english else
            f"没有找到日志 #{log_id}，或你无权访问它。"
        )
        return DiagnosisResult(payload=_finalize(payload), scope_kind="denied")
    names = await _project_names(
        session, [int(row.project_id)] if row.project_id is not None else [],
    )
    rule = str(row.matched_rule) if row.matched_rule else None
    explicit = {
        "log_id": int(row.id),
        "found": True,
        "at": _iso(row.created_at),
        "project": _project_label(names, row.project_id, english),
        "api": _safe_text(row.api_name) if row.api_name else None,
        "example": _safe_text(row.example_name) if row.example_name else None,
        "method": row.request_method,
        "path": _safe_text(redact_path(row.request_path) or ""),
        "status": int(row.response_status) if row.response_status is not None else None,
        "latency_ms": int(row.latency_ms) if row.latency_ms is not None else None,
        "rule": rule,
        "reason": _reason(rule, english) if rule else None,
        "failed_step": _failed_step(row.steps_detail),
        # 用户点「问 AI」最想要的答案：到底哪个条件没匹配上。
        "match_failure": describe_match_failure(row.match_diagnostics, english),
    }
    notes.append(
        "The named log was queried directly, outside the time window."
        if english else
        "指定日志已单独查询，不受本次时间窗限制。"
    )
    payload = _empty_payload(window, english, "log", notes)
    payload["explicit_log"] = explicit
    payload["direct_answer"] = _explicit_direct_answer(explicit, english)
    return DiagnosisResult(
        payload=_finalize(payload),
        target_project_id=row.project_id,
        scope_kind="log",
    )


def _empty_payload(
    window: dict[str, Any], english: bool, scope_kind: str, notes: list[str],
) -> dict[str, Any]:
    return {
        "time_range": window,
        "scope": {
            "kind": scope_kind,
            "visible_projects": None,
            "project": None,
            "api": None,
            "context_ignored": False,
        },
        "summary": {
            "total": 0, "server_errors": 0, "client_errors": 0,
            "unmatched": 0, "slow_requests": 0, "error_rate": 0.0,
            "avg_latency_ms": None, "max_latency_ms": None,
            "active_projects": 0,
        },
        "project_ranking": [], "top_apis": [], "status_codes": [],
        "failure_rules": [], "unmatched_paths": [], "slow_apis": [],
        "recent_anomalies": [], "anomalies_truncated": False,
        "anomaly_kinds": [], "anomaly_total": 0, "trend": None,
        "notes": notes,
        "truncated": False, "omitted": [], "direct_answer": "",
    }


def _denied_payload(
    window: dict[str, Any], english: bool, *, kind: str,
) -> dict[str, Any]:
    note = (
        f"The current {kind} is not accessible to you; no data was queried."
        if english else
        f"你无权访问指定的{'接口' if kind == 'api' else '项目'}，未执行查询。"
    )
    payload = _empty_payload(window, english, "denied", [note])
    payload["direct_answer"] = (
        f"You do not have access to the selected {kind}, so I did not query any logs."
        if english else
        f"你无权访问指定的{'接口' if kind == 'api' else '项目'}，我没有查询调用日志。"
    )
    return payload


def _error_payload(hours: float, english: bool) -> dict[str, Any]:
    payload = _empty_payload(
        {
            "hours": hours,
            "label": _human_window(hours, english),
            "start": None,
            "end": None,
        },
        english, "error", [],
    )
    payload["error"] = "diagnosis_unavailable"
    payload["direct_answer"] = (
        "Call logs are temporarily unavailable; please try again later."
        if english else
        "调用日志暂时无法查询，请稍后重试。"
    )
    return payload


def _explicit_direct_answer(log: dict[str, Any], english: bool) -> str:
    status = log.get("status")
    if status is None:
        status = "—"
    parts: list[str] = []
    if english:
        parts.append(f"Log #{log['log_id']} returned {status}.")
        if log.get("api"):
            parts.append(f"API: {log['api']}.")
        if log.get("project"):
            parts.append(f"Project: {log['project']}.")
        if log.get("reason"):
            parts.append(f"Reason: {log['reason']}.")
        if log.get("match_failure"):
            parts.append(f"Details: {log['match_failure']}")
        step = log.get("failed_step")
        if isinstance(step, dict) and step.get("op_name"):
            parts.append(
                f"Failed {step.get('phase')} step: {step.get('op_name')}."
            )
    else:
        parts.append(f"日志 #{log['log_id']} 返回 {status}。")
        if log.get("api"):
            parts.append(f"接口「{log['api']}」。")
        if log.get("project"):
            parts.append(f"项目「{log['project']}」。")
        if log.get("reason"):
            parts.append(f"原因：{log['reason']}。")
        if log.get("match_failure"):
            parts.append(f"具体原因：{log['match_failure']}")
        step = log.get("failed_step")
        if isinstance(step, dict) and step.get("op_name"):
            phase = "前置" if step.get("phase") == "pre" else "后置"
            parts.append(f"失败的{phase}步骤：{step.get('op_name')}。")
    return " ".join(parts)


def _status_label(payload: dict[str, Any]) -> str:
    codes = (payload.get("scope") or {}).get("status_codes") or []
    return "/".join(str(code) for code in codes)


def _anomaly_kind_sentence(payload: dict[str, Any], english: bool) -> str:
    """结论里带一句异常类型摘要（Top 3）；没有异常时不加噪音。"""
    rows = payload.get("anomaly_kinds") or []
    total = int(payload.get("anomaly_total") or 0)
    if not rows or total <= 0:
        return ""
    top = rows[:3]
    if english:
        parts = ", ".join(
            f"{row.get('label')} {int(row.get('count') or 0)}" for row in top
        )
        return f" By anomaly kind: {parts}."
    parts = "、".join(
        f"{row.get('label')} {int(row.get('count') or 0)} 次" for row in top
    )
    return f"异常按类型看：{parts}。"


def _trend_sentence(payload: dict[str, Any], english: bool) -> str:
    """结论里带一句量级变化与新增类型；无上一窗口时不编造倍数。"""
    trend = payload.get("trend")
    if not isinstance(trend, dict):
        return ""
    total = int((payload.get("summary") or {}).get("total") or 0)
    prev_total = int(trend.get("prev_total") or 0)
    if prev_total > 0:
        ratio = trend.get("total_ratio")
        ratio_text = f"{float(ratio):.2f}x" if ratio is not None else ""
        delta = int(trend.get("total_delta") or 0)
        if english:
            body = (
                f" Compared with the previous equal-length window: calls "
                f"{prev_total} → {total} ({delta:+d}, {ratio_text})."
            )
        else:
            body = (
                f"与上一等长窗口相比，调用量 {prev_total} → {total}"
                f"（{delta:+d}，{ratio_text}）。"
            )
    elif english:
        body = (
            " Compared with the previous equal-length window: it had no "
            "calls, so there is no baseline and no ratio."
        )
    else:
        body = "与上一等长窗口相比，上一窗口没有调用记录，无基线，不计算倍数。"
    new_kinds = trend.get("new_kinds") or []
    if new_kinds:
        labels = (
            ", ".join(str(row.get("label")) for row in new_kinds[:5])
            if english else
            "、".join(str(row.get("label")) for row in new_kinds[:5])
        )
        body += (
            f" New anomaly kinds: {labels}." if english
            else f"新增异常类型：{labels}。"
        )
    return body


def _direct_answer(payload: dict[str, Any], english: bool) -> str:
    if payload.get("error"):
        return (
            "Call logs are temporarily unavailable; please try again later."
            if english else
            "调用日志暂时无法查询，请稍后重试。"
        )
    if payload.get("scope", {}).get("kind") == "denied":
        return (
            "You do not have access to the selected project or API, so no logs were queried."
            if english else
            "你无权访问指定的项目或接口，我没有查询调用日志。"
        )
    summary = payload.get("summary") or {}
    total = int(summary.get("total") or 0)
    window = payload.get("time_range", {}).get("label", "")
    status_label = _status_label(payload)
    if total <= 0:
        if status_label:
            return (
                f"{window.capitalize()} no API calls with status "
                f"{status_label} were found."
                if english else
                f"{window}没有状态码 {status_label} 的接口调用记录。"
            )
        return (
            f"{window.capitalize()} no API call records were found."
            if english else
            f"{window}没有找到接口调用记录。"
        )
    top = (payload.get("project_ranking") or [{}])[0]
    parts: list[str] = []
    if english:
        parts.append(
            f"{window.capitalize()}, status {status_label}: {total} API calls"
            if status_label else
            f"{window.capitalize()} there were {total} API calls"
        )
        if top.get("project"):
            parts.append(
                f"across {summary.get('active_projects', 0)} projects; "
                f"the busiest was {top['project']} with {top.get('calls', 0)} calls"
            )
        parts.append(
            f"({summary.get('server_errors', 0)} server errors, "
            f"{summary.get('client_errors', 0)} client errors, "
            f"{summary.get('unmatched', 0)} unmatched, "
            f"{summary.get('slow_requests', 0)} slow requests)"
        )
        return (
            ", ".join(parts) + "."
            + _metric_sentences(payload, summary, total, english)
            + _trend_sentence(payload, english)
            + _anomaly_kind_sentence(payload, english)
        )
    parts.append(
        f"{window}，状态码 {status_label} 共有 {total} 次接口调用"
        if status_label else
        f"{window}共有 {total} 次接口调用"
    )
    if top.get("project"):
        parts.append(
            f"覆盖 {summary.get('active_projects', 0)} 个项目，"
            f"调用最多的是「{top['project']}」（{top.get('calls', 0)} 次）"
        )
    parts.append(
        f"其中服务端错误 {summary.get('server_errors', 0)} 次、"
        f"客户端错误 {summary.get('client_errors', 0)} 次、"
        f"未命中 {summary.get('unmatched', 0)} 次、"
        f"慢请求 {summary.get('slow_requests', 0)} 次"
    )
    return "，".join(parts) + "。" + _metric_sentences(
        payload, summary, total, english,
    ) + _trend_sentence(payload, english) + _anomaly_kind_sentence(
        payload, english,
    )


def _metric_sentences(
    payload: dict[str, Any], summary: dict[str, Any], total: int, english: bool,
) -> str:
    """用户点名成功率/错误率/延迟时，把 summary 里已有的指标写进结论。

    ``focus`` 由 ``parse_log_query_args`` 产生；这里不重新猜意图，避免出现
    静态判据与诊断两套口径。错误率按 5xx 计，分位值未聚合时必须如实说明。
    """
    focus = payload.get("focus") or []
    extras: list[str] = []
    if "rate" in focus:
        server = int(summary.get("server_errors") or 0)
        client = int(summary.get("client_errors") or 0)
        total_n = max(total, 1)
        extras.append(
            f"Server error rate {server / total_n * 100:.1f}% "
            f"({server}/{total}, 5xx basis); 4xx share "
            f"{client / total_n * 100:.1f}%; 2xx/3xx share "
            f"{max(0, total - server - client) / total_n * 100:.1f}%."
            if english else
            f"服务端错误率 {server / total_n * 100:.1f}%"
            f"（{server}/{total}，按 5xx 计）；4xx 占比 "
            f"{client / total_n * 100:.1f}%；2xx/3xx 占比 "
            f"{max(0, total - server - client) / total_n * 100:.1f}%。"
        )
    if "latency" in focus:
        avg = summary.get("avg_latency_ms")
        peak = summary.get("max_latency_ms")
        if avg is None:
            extras.append(
                "No latency samples in this window."
                if english else
                "该时间范围内没有可用的延迟数据。"
            )
        else:
            extras.append(
                f"Average latency {avg} ms, max {peak} ms."
                if english else
                f"平均延迟 {avg} ms，最大延迟 {peak} ms。"
            )
    if "percentile" in focus:
        if "p95_latency_ms" in summary:
            p95 = summary.get("p95_latency_ms")
            p99 = summary.get("p99_latency_ms")
            samples = int(summary.get("latency_samples") or 0)
            if p95 is None:
                extras.append(
                    "No latency samples in this window; P95/P99 cannot be "
                    "computed."
                    if english else
                    "该时间范围内没有可用的延迟样本，无法计算 P95/P99。"
                )
            else:
                extras.append(
                    f"P95 latency {p95} ms, P99 latency {p99} ms "
                    f"({samples} samples, nearest-rank)."
                    if english else
                    f"P95 延迟 {p95} ms，P99 延迟 {p99} ms"
                    f"（最近秩法，样本 {samples} 条）。"
                )
        else:
            extras.append(
                "P95/P99 percentiles are not computed in this answer."
                if english else
                "本次回答未计算 P95/P99 分位值。"
            )
    return (" " + " ".join(extras)) if extras else ""


def _finalize(payload: dict[str, Any]) -> dict[str, Any]:
    """按固定顺序裁剪到 PAYLOAD_LIMIT 以内，并标记 omitted。"""
    def size() -> int:
        return len(json.dumps(payload, ensure_ascii=False))

    omitted: list[str] = []
    # 裁剪顺序按「与排障问题的相关性」倒序：recent_anomalies 最后才丢。
    # 首版把它排在第一个，繁忙实例上用户问「最近异常」却拿到空列表。
    # 预留 200 字节给末尾的 truncated/omitted：它们本身也占空间，否则会出现
    # 「裁剪后刚好 6990，补上标记 7030」→ prompt 把 JSON 从中间截断。
    for key in (
        "status_codes", "failure_rules", "top_apis",
        "unmatched_paths", "slow_apis", "project_ranking", "recent_anomalies",
        # 类型内 Top 接口是明细，先清空这个子字段，保住每日汇总等原始数据。
        "anomaly_kind_apis",
        # 趋势是可重算摘要：让位给原始明细，但晚于最近异常。
        "trend", "daily_by_project", "daily_by_api", "daily", "hourly",
        "top_ips", "anomaly_kinds",
    ):
        if size() + 200 <= PAYLOAD_LIMIT:
            break
        if key == "anomaly_kind_apis":
            stripped = False
            for row in payload.get("anomaly_kinds") or []:
                if row.get("top_apis"):
                    row["top_apis"] = []
                    row["top_apis_truncated"] = False
                    stripped = True
            if stripped:
                omitted.append("anomaly_kinds.top_apis")
            continue
        if payload.get(key):
            payload[key] = []
            if key == "anomaly_kinds":
                # 类型列表丢了，总量不能留成悬空数字。
                payload.pop("anomaly_total", None)
            if key == "trend":
                # 趋势是可重算摘要；空对象会让渲染层误以为有数据。
                payload["trend"] = None
            omitted.append(key)
    if not payload.get("daily") and not payload.get("daily_truncated"):
        payload.pop("daily_truncated", None)
    # 硬界：notes / 结论尾巴 / explicit_log 是仅剩的大块；逐级退让，保证
    # json.dumps 不超过上界（prompt 侧按字符截断时也就能安全 json.loads）。
    # 这些裁剪同样要出现在 omitted 里，否则模型会把缩水后的说明当全量。
    trimmed: list[str] = []
    while size() > PAYLOAD_LIMIT and payload.get("notes"):
        payload["notes"].pop()
        if "notes" not in trimmed:
            trimmed.append("notes")
    while size() > PAYLOAD_LIMIT and len(payload.get("direct_answer") or "") > 60:
        answer = str(payload["direct_answer"])
        payload["direct_answer"] = answer[: max(60, len(answer) * 3 // 4)]
        if "direct_answer" not in trimmed:
            trimmed.append("direct_answer")
    if size() > PAYLOAD_LIMIT and payload.get("explicit_log"):
        payload["explicit_log"] = {"truncated": True}
        trimmed.append("explicit_log")
    if size() > PAYLOAD_LIMIT:
        payload["direct_answer"] = ""
        if "direct_answer" not in trimmed:
            trimmed.append("direct_answer")
    payload["truncated"] = bool(omitted or trimmed)
    payload["omitted"] = omitted + trimmed
    return payload


def render_fact_answer(payload: dict[str, Any], locale: str) -> str:
    """确定性事实回答：无模型时直接用；模型拒答时用它替换。"""
    english = _english(locale)
    direct = str(payload.get("direct_answer") or "").strip()
    if not direct:
        direct = _direct_answer(payload, english)
    if payload.get("error"):
        return direct
    lines: list[str] = [direct]
    trend = payload.get("trend")
    total_n = int((payload.get("summary") or {}).get("total") or 0)
    prev_total = int(trend.get("prev_total") or 0) if isinstance(trend, dict) else 0
    if (
        isinstance(trend, dict)
        and "trend" not in (payload.get("omitted") or [])
        and (total_n > 0 or prev_total > 0)
    ):
        lines.append(
            "### Previous-window comparison" if english else "### 与上一窗口对比"
        )
        span = (
            f"{_short_at(trend.get('prev_start'))} ~ "
            f"{_short_at(trend.get('prev_end'))}"
        )
        if prev_total > 0:
            ratio = trend.get("total_ratio")
            ratio_text = f"{float(ratio):.2f}x" if ratio is not None else ""
            delta = int(trend.get("total_delta") or 0)
            lines.append(
                f"- Previous equal-length window ({span}): {prev_total} "
                f"calls; this window {total_n} ({delta:+d}, {ratio_text})."
                if english else
                f"- 上一等长窗口（{span}）共 {prev_total} 次调用；本窗口 "
                f"{total_n} 次（{delta:+d}，{ratio_text}）。"
            )
        else:
            lines.append(
                f"- Previous equal-length window ({span}) had no calls; "
                f"this window {total_n}, no baseline, no ratio."
                if english else
                f"- 上一等长窗口（{span}）没有调用记录；本窗口 {total_n} 次，"
                "无基线，不计算倍数。"
            )
        new_kinds = trend.get("new_kinds") or []
        if new_kinds:
            kind_labels = (
                ", ".join(str(row.get("label")) for row in new_kinds)
                if english else
                "、".join(str(row.get("label")) for row in new_kinds)
            )
            lines.append(
                f"- New anomaly kinds: {kind_labels}" if english
                else f"- 新增异常类型：{kind_labels}"
            )
        else:
            lines.append(
                "- New anomaly kinds: none" if english
                else "- 新增异常类型：无"
            )
        statuses = trend.get("new_statuses") or []
        status_bit = "、".join(str(code) for code in statuses)
        if status_bit:
            if trend.get("new_statuses_truncated"):
                status_bit += (
                    f" (first {MAX_KIND_STATUSES} shown)" if english
                    else f"（仅列前 {MAX_KIND_STATUSES} 个）"
                )
            lines.append(
                f"- New status codes: {status_bit}" if english
                else f"- 新增状态码：{status_bit}"
            )
        else:
            lines.append(
                "- New status codes: none" if english else "- 新增状态码：无"
            )
        rules = trend.get("new_rules") or []
        rule_bit = "、".join(_reason(str(rule), english) for rule in rules)
        if rule_bit:
            if trend.get("new_rules_truncated"):
                rule_bit += (
                    f" (first {MAX_KIND_RULES} shown)" if english
                    else f"（仅列前 {MAX_KIND_RULES} 个）"
                )
            lines.append(
                f"- New failure rules: {rule_bit}" if english
                else f"- 新增失败规则：{rule_bit}"
            )
        else:
            lines.append(
                "- New failure rules: none" if english else "- 新增失败规则：无"
            )
    kinds = payload.get("anomaly_kinds") or []
    total_calls = int((payload.get("summary") or {}).get("total") or 0)
    if (
        "anomaly_kinds" in payload
        and "anomaly_kinds" not in (payload.get("omitted") or [])
        and (kinds or total_calls > 0)
    ):
        lines.append("### Anomaly kinds" if english else "### 异常类型")
        if len(kinds) > 5:
            lines.append(
                "- Showing the top 5 kinds only." if english
                else "- 仅列调用最多的前 5 类。"
            )
        if not kinds:
            lines.append(
                "- No anomalous calls were classified in this window."
                if english else
                "- 该时间范围内没有可归类的异常调用。"
            )
        for row in kinds[:5]:
            if english:
                bits = [
                    f"{row.get('count', 0)} calls "
                    f"({float(row.get('share') or 0) * 100:.1f}% of calls)"
                ]
                statuses = row.get("statuses") or []
                if statuses:
                    status_bit = "status " + "/".join(str(s) for s in statuses)
                    if row.get("statuses_truncated"):
                        status_bit += f" (first {MAX_KIND_STATUSES} shown)"
                    bits.append(status_bit)
                rules = row.get("rules") or []
                if rules:
                    rule_bit = "rule " + ", ".join(str(x) for x in rules)
                    if row.get("rules_truncated"):
                        rule_bit += f" (first {MAX_KIND_RULES} shown)"
                    bits.append(rule_bit)
                apis = row.get("top_apis") or []
                if apis:
                    api_bit = "top APIs " + ", ".join(
                        f"{item.get('api')} {item.get('count')}"
                        for item in apis
                    )
                    if row.get("top_apis_truncated"):
                        api_bit += f" (first {MAX_KIND_APIS} shown)"
                    bits.append(api_bit)
                if row.get("first_at"):
                    bits.append("first " + _short_at(row["first_at"]))
                if row.get("last_at"):
                    bits.append("last " + _short_at(row["last_at"]))
                line = f"- {row.get('label')}: " + "; ".join(bits)
            else:
                bits = [
                    f"{row.get('count', 0)} 次"
                    f"（占调用 {float(row.get('share') or 0) * 100:.1f}%）"
                ]
                statuses = row.get("statuses") or []
                if statuses:
                    status_bit = "状态码 " + "/".join(str(s) for s in statuses)
                    if row.get("statuses_truncated"):
                        status_bit += f"（仅列前 {MAX_KIND_STATUSES} 个）"
                    bits.append(status_bit)
                rules = row.get("rules") or []
                if rules:
                    rule_bit = "规则 " + "、".join(str(x) for x in rules)
                    if row.get("rules_truncated"):
                        rule_bit += f"（仅列前 {MAX_KIND_RULES} 个）"
                    bits.append(rule_bit)
                apis = row.get("top_apis") or []
                if apis:
                    api_bit = "主要接口：" + "、".join(
                        f"{item.get('api')} {item.get('count')} 次"
                        for item in apis
                    )
                    if row.get("top_apis_truncated"):
                        api_bit += f"（仅列前 {MAX_KIND_APIS} 个）"
                    bits.append(api_bit)
                if row.get("first_at"):
                    bits.append("首次 " + _short_at(row["first_at"]))
                if row.get("last_at"):
                    bits.append("最近 " + _short_at(row["last_at"]))
                line = f"- {row.get('label')}：" + "；".join(bits)
            note = str(row.get("note") or "").strip()
            if note:
                line += f" ({note})" if english else f"（{note}）"
            lines.append(line)
    anomalies = payload.get("recent_anomalies") or []
    explicit = payload.get("explicit_log")
    if isinstance(explicit, dict) and explicit.get("found") is False:
        anomalies = []
    if anomalies:
        lines.append("### Recent anomalies" if english else "### 最近异常记录")
        if payload.get("anomalies_truncated"):
            lines.append(
                "- Only the latest 10 records are shown." if english
                else "- 仅列最近 10 条。"
            )
        for row in anomalies[:5]:
            status = row.get("status")
            reason = row.get("reason") or row.get("rule") or (
                "unknown" if english else "未知原因"
            )
            when = row.get("at") or ""
            api = row.get("api") or row.get("path") or ""
            line = f"- {when} · {row.get('project')} · {api} · {status} · {reason}"
            # 不是「未匹配到接口」这六个字。句末标点交给行尾括号。
            detail = str(row.get("match_failure") or "").strip().rstrip("。.")
            if detail:
                line += f" ({detail})" if english else f"（{detail}）"
            # 预置/后置步骤失败：失败到哪一步同样要说出来（无模型事实回答
            # 也能定位），否则只有「前置步骤失败」六个字。
            step = row.get("failed_step")
            if isinstance(step, dict) and step.get("op_name"):
                phase = "Pre" if step.get("phase") == "pre" else "Post"
                line += (
                    f" ({phase} step: {step.get('op_name')})"
                    if english else
                    f"（失败{'前置' if step.get('phase') == 'pre' else '后置'}"
                    f"步骤：{step.get('op_name')}）"
                )
            lines.append(line)
    ranking = payload.get("project_ranking") or []
    if ranking:
        lines.append("### Project ranking" if english else "### 项目调用量排行")
        for row in ranking[:5]:
            lines.append(
                f"- {row.get('project')}: {row.get('calls', 0)} calls"
                f" ({row.get('server_errors', 0)} server errors)"
                if english else
                f"- {row.get('project')}：{row.get('calls', 0)} 次"
                f"（服务端错误 {row.get('server_errors', 0)} 次）"
            )
    apis = payload.get("top_apis") or []
    if apis:
        lines.append("### API ranking" if english else "### 接口调用量排行")
        for row in apis[:5]:
            if english:
                lines.append(
                    f"- {row.get('api')} ({row.get('project')}): "
                    f"{row.get('calls', 0)} calls"
                    f" ({row.get('server_errors', 0)} server errors)"
                )
            else:
                lines.append(
                    f"- {row.get('api')}（{row.get('project')}）："
                    f"{row.get('calls', 0)} 次"
                    f"（服务端错误 {row.get('server_errors', 0)} 次）"
                )
    ips = payload.get("top_ips") or []
    if "top_ips" in payload and "top_ips" not in (payload.get("omitted") or []):
        lines.append("### Top client IPs" if english else "### 调用方 IP 排行")
        # 紧贴数字给可伪造提示：notes 只显示前 6 条，排在队尾会被挤掉。
        lines.append(_IP_CAVEAT_EN if english else _IP_CAVEAT_ZH)
        if "unique_ips" in payload:
            count = int(payload.get("unique_ips") or 0)
            if payload.get("unique_ips_truncated"):
                lines.append(
                    f"- At least {count} distinct client IPs "
                    f"(dedup cap: {UNIQUE_IPS_LIMIT})."
                    if english else
                    f"- 至少有 {count} 个不同的客户端 IP"
                    f"（去重统计上限 {UNIQUE_IPS_LIMIT} 个）。"
                )
            else:
                lines.append(
                    f"- {count} distinct client IPs."
                    if english else
                    f"- 共有 {count} 个不同的客户端 IP。"
                )
        if not ips:
            lines.append(
                "- No client IP was recorded in this window."
                if english else
                "- 该时间范围内没有记录到客户端 IP。"
            )
        for row in ips[:10]:
            last = f", last {row.get('last_at')}" if english else (
                f"，最近 {row.get('last_at')}"
            )
            suffix = last if row.get("last_at") else ""
            if english:
                lines.append(
                    f"- {row.get('ip')}: {row.get('calls', 0)} calls"
                    f" ({row.get('server_errors', 0)} server errors)"
                    + suffix
                )
            else:
                lines.append(
                    f"- {row.get('ip')}：{row.get('calls', 0)} 次"
                    f"（服务端错误 {row.get('server_errors', 0)} 次）"
                    + suffix
                )
    hourly = payload.get("hourly") or []
    if "hourly" in payload and "hourly" not in (payload.get("omitted") or []):
        lines.append("### Hourly calls (UTC)" if english else "### 每小时调用量（UTC）")
        long_window = float((payload.get("time_range") or {}).get("hours") or 0) > 24
        if long_window:
            # 累计口径紧跟标题：notes 只显示前 6 条，排到队尾会被挤掉。
            lines.append(_HOURLY_ACCUM_EN if english else _HOURLY_ACCUM_ZH)
        if not hourly:
            lines.append(
                "- No calls were recorded in this window."
                if english else
                "- 该时间范围内没有调用记录。"
            )
        else:
            peak = max(
                hourly, key=lambda row: (int(row.get("calls") or 0),
                                         -int(row.get("hour") or 0)),
            )
            peak_hour = int(peak.get("hour") or 0)
            lines.append(
                f"- Busiest hour: {peak_hour:02d}:00-{peak_hour + 1:02d}:00 UTC, "
                f"{peak.get('calls', 0)} calls "
                f"({peak.get('server_errors', 0)} server errors)"
                if english else
                f"- 调用最多时段：{peak_hour:02d}:00–{peak_hour + 1:02d}:00（UTC），"
                f"{peak.get('calls', 0)} 次"
                f"（服务端错误 {peak.get('server_errors', 0)} 次）"
            )
            for row in hourly:
                hour = int(row.get("hour") or 0)
                lines.append(
                    f"- {hour:02d}:00 UTC: {row.get('calls', 0)} calls "
                    f"({row.get('server_errors', 0)} server errors)"
                    if english else
                    f"- {hour:02d}:00（UTC）：{row.get('calls', 0)} 次"
                    f"（服务端错误 {row.get('server_errors', 0)} 次）"
                )
    daily = payload.get("daily") or []
    if daily:
        lines.append("### Daily calls" if english else "### 每日调用量")
        if payload.get("daily_truncated"):
            # 截断说明紧跟标题：notes 只显示前 6 条，排到队尾会被挤掉。
            lines.append(
                _DAILY_TRUNCATED_EN if english else _DAILY_TRUNCATED_ZH
            )
        for row in daily[: DAILY_MAX_DAYS + 1]:
            lines.append(
                f"- {row.get('date')}: {row.get('calls', 0)} calls "
                f"({row.get('server_errors', 0)} server errors)"
                if english else
                f"- {row.get('date')}：{row.get('calls', 0)} 次"
                f"（服务端错误 {row.get('server_errors', 0)} 次）"
            )
    elif "daily" in payload and "daily" not in (payload.get("omitted") or []):
        # 空结果也要给结论：用户问「每天多少次」，沉默会被理解成功能不可用。
        lines.append("### Daily calls" if english else "### 每日调用量")
        if payload.get("daily_truncated"):
            lines.append(_DAILY_TRUNCATED_EN if english else _DAILY_TRUNCATED_ZH)
            lines.append(
                f"- No calls were recorded in the last {DAILY_MAX_DAYS} days."
                if english else
                f"- 最近 {DAILY_MAX_DAYS} 天没有调用记录。"
            )
        else:
            lines.append(
                "- No calls were recorded in this window."
                if english else
                "- 该时间范围内没有调用记录。"
            )
    by_api = payload.get("daily_by_api") or []
    if by_api:
        lines.append(
            "### Daily calls by API (top 3)" if english
            else "### 每日接口调用量（前 3）",
        )
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in by_api:
            grouped.setdefault(
                (str(row.get("api") or ""), str(row.get("project") or "")),
                [],
            ).append(row)
        for (api, project), rows in list(grouped.items())[:DAILY_TOP_ENTITIES]:
            parts = "; ".join(
                f"{r.get('date')}: {r.get('calls', 0)} calls"
                if english else
                f"{r.get('date')} {r.get('calls', 0)} 次"
                for r in rows
            )
            lines.append(
                f"- {api} ({project}): {parts}"
                if english else
                f"- {api}（{project}）：{parts}"
            )
    by_project = payload.get("daily_by_project") or []
    if by_project:
        lines.append(
            "### Daily calls by project (top 3)" if english
            else "### 每日项目调用量（前 3）",
        )
        grouped_project: dict[str, list[dict[str, Any]]] = {}
        for row in by_project:
            grouped_project.setdefault(
                str(row.get("project") or ""), [],
            ).append(row)
        for project, rows in list(grouped_project.items())[:DAILY_TOP_ENTITIES]:
            parts = "; ".join(
                f"{r.get('date')}: {r.get('calls', 0)} calls"
                if english else
                f"{r.get('date')} {r.get('calls', 0)} 次"
                for r in rows
            )
            lines.append(f"- {project}: {parts}" if english else f"- {project}：{parts}")
    slow = payload.get("slow_apis") or []
    if slow:
        lines.append("### Slow APIs" if english else "### 慢接口")
        for row in slow[:5]:
            if english:
                lines.append(
                    f"- {row.get('api')}: {row.get('slow_requests', 0)} slow / "
                    f"{row.get('calls', 0)} calls, avg {row.get('avg_latency_ms')} ms"
                )
            else:
                lines.append(
                    f"- {row.get('api')}：慢请求 {row.get('slow_requests', 0)} 次 / "
                    f"共 {row.get('calls', 0)} 次，平均 {row.get('avg_latency_ms')} ms"
                )
    unmatched = payload.get("unmatched_paths") or []
    if unmatched:
        lines.append("### Unmatched paths" if english else "### 未命中路径")
        for row in unmatched[:5]:
            lines.append(
                f"- {row.get('path')}: {row.get('count', 0)} calls, "
                f"last status {row.get('last_status')}"
                if english else
                f"- {row.get('path')}：{row.get('count', 0)} 次，"
                f"最近状态码 {row.get('last_status')}"
            )
    rules = payload.get("failure_rules") or []
    if rules:
        lines.append("### Failure reasons" if english else "### 失败原因分布")
        for row in rules[:5]:
            lines.append(f"- {row.get('reason')}: {row.get('count', 0)}")
    # IP 可伪造 / 每日截断提示已在对应段落渲染，普通 notes 里不再重复。
    hidden_notes = {_IP_CAVEAT_ZH, _IP_CAVEAT_EN}
    if payload.get("hourly") and float(
        (payload.get("time_range") or {}).get("hours") or 0
    ) > 24:
        hidden_notes.update({_HOURLY_ACCUM_ZH, _HOURLY_ACCUM_EN})
    if payload.get("daily_truncated"):
        hidden_notes.update({_DAILY_TRUNCATED_ZH, _DAILY_TRUNCATED_EN})
    notes = [
        note for note in (payload.get("notes") or [])
        if note not in hidden_notes
    ]
    # notes 解释范围与限制：忽略当前项目、日历词按 24h 近似、账号无项目等。
    # 无模型/拒答兜底时用户只能看到这段文字，不能把范围变化静默吞掉。
    if notes:
        lines.append("### Notes" if english else "### 说明")
        for note in notes[:6]:
            lines.append(f"- {note}")
    if payload.get("truncated"):
        lines.append(
            "Results were truncated to fit the response limit."
            if english else
            "结果较长，已按上限截断。"
        )
    scope = payload.get("scope") or {}
    # 扩大时间窗只对「窗口内没有数据」有意义；无权/无项目/查询失败时
    # 扩窗解决不了问题（P2-2）。
    if (int((payload.get("summary") or {}).get("total") or 0) == 0
            and not explicit
            and scope.get("kind") not in ("denied", "error")
            and scope.get("visible_projects") != 0):
        lines.append(
            "You can widen the time range, for example by asking for the last 7 days."
            if english else
            "可以扩大时间范围后重试，例如问「最近 7 天」。"
        )
    return "\n\n".join(lines)


def guard_log_answer(answer: str, payload: dict[str, Any], locale: str) -> str:
    """模型若把「平台调用日志」误当成用户数据源而拒答，用事实回答替换。

    这是实拍缺陷的最后一道闸：数据已经查到了，绝不能让用户再看到
    「助手没有调用日志数据源 / 没有权限」。
    """
    text = answer or ""
    if not text or payload.get("error"):
        return text
    if _denies_logs(text):
        logger.warning("AI log diagnosis answer denied despite real data; replaced")
        return render_fact_answer(payload, locale)
    return text
