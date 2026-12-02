"""AI 生成知识库。

设计：
语法细则不再全量塞进 system prompt（原函数目录占 56% 且大部分与
  当前需求无关），改为**知识条目**：按 intent/对话历史关键词检索，
  只注入命中的 top 条目——prompt 更小、注意力更集中
条目正文与 docs/user-manual.md §7 对应（内置要点式提炼）；
  docs/user-manual.md 存在时优先解析其 §7 章节作为正文（开发环境
  手册即最新），部署环境无手册文件时用内置兜底
纯机械检索，零 LLM token
"""

from __future__ import annotations

import re
from pathlib import Path

# 手册相对仓库根的位置；运行 cwd 通常为 backend/
_MANUAL_CANDIDATES = (
    Path(__file__).resolve().parents[3] / "docs" / "user-manual.md",
    Path(__file__).resolve().parents[2] / "docs" / "user-manual.md",
)

# 内置知识条目（要点式提炼自手册 §7；anchor 对应手册小节，便于校验）
_BUILTIN_ENTRIES: list[dict] = [
    {
        "anchor": "7.1",
        "title": "表达式基础与拼接（防语法错误）",
        "keywords": ["拼接", "字符串", "表达式", "语法错误", "name or number", "welcome", "expected", "mail"],
        "body": (
            "- 混合拼接（字面文本+变量）：字面文本写在 ${} **之外**，变量各用 ${}：\n"
            '  "welcome, ${request.json.username}! mail to ${request.json.email}"\n'
            "- 点号后只能跟属性名（foo.bar），**不能跟引号**——foo.'bar' 非法，字符串 key 写 foo['bar']\n"
            "- 只能使用函数目录中的函数名，不要自创函数\n"
            "- 三个以上字段建议先用 $set 存变量再引用"
        ),
    },
    {
        "anchor": "7.1b",
        "title": "表达式是 Python 语法（不是 JS）",
        "keywords": ["&&", "||", "三目", "三元", "? :", "逻辑运算", "and", "or", "语法错误",
                     "unexpected char", "条件表达式"],
        "body": (
            "- 表达式里用 `and` / `or` / `not`，**不要写 `&&` / `||` / `!`**（会报 unexpected char '&'）\n"
            "- 三目运算符用 Python 写法 `x if 条件 else y`；**不要写 `条件 ? x : y`**"
            "（会报 unexpected char '?'）\n"
            "- 更复杂的分支优先用 `$if` / `$switch` 指令，而不是把长条件塞进表达式\n"
            "- 比较：`==` `!=` `>` `<` `>=` `<=`；包含用 `in`；判空用 `== None` 或 `default()`"
        ),
    },
    {
        "anchor": "7.2b",
        "title": "可能缺失的字段必须先 default() 兜底",
        "keywords": ["未定义", "undefined", "变量未定义", "default", "缺失", "兜底",
                     "query", "可选参数", "没传"],
        "body": (
            "- 请求里**可能没传**的字段（query 参数、可选请求体字段、可选请求头）在表达式里直接引用会报\n"
            "  「变量未定义」——**不会**自动走 `$else`，也不会当成空串。\n"
            "- 必须先兜底：`default(request.query.sort, '') == 'price'`、"
            "`default(request.json.size, 10)`、`default(request.headers['X-Vip'], '') == 'true'`\n"
            "- 只要需求里出现「没传就默认 X」「可选」「缺失时」这类字眼，对应的每个引用都要 `default()` 包住\n"
            "- ⚠️ **但先自查两件事再包 default()**：① 字段名/函数名有没有拼错；\n"
            "  ② 命名空间有没有写错（`vars.global` 与 `vars.interface` 是两个层级）。\n"
            "  拼写错或层级错时包 `default()` 只是把问题盖住，并没有修好"
        ),
    },
    {
        "anchor": "7.2",
        "title": "请求上下文 request.*",
        "keywords": ["request.json", "request.query", "request.headers", "request.body", "body_json", "path_params", "form", "client_ip", "请求头", "请求体", "路径参数"],
        "body": (
            "- request.method / request.path / request.headers['X-Xxx']（大小写不敏感）\n"
            "- request.query.foo：Query 参数；request.body：原始字符串\n"
            "- request.json：请求体解析为 JSON（解析失败为 null）；request.body_json 是别名\n"
            "- request.form.foo：表单；path_params.id：路径参数 /orders/{id}；request.client_ip：调用方 IP\n"
            "- 字段缺失时返回 Undefined，配 default(request.json.x, 兜底值) 使用"
        ),
    },
    {
        "anchor": "7.3",
        "title": "$set 局部变量",
        "keywords": ["$set", "set", "变量", "复用", "缓存值"],
        "body": '- $set 必须是对象**第一个 key**，值为 {变量名: 表达式}：\n  {"$set": {"n": "${random_int(1,5)}"}, "id": "${n}"}\n- 同一对象内后续字段可直接引用变量名',
    },
    {
        "anchor": "7.4",
        "title": "$if / $then / $else",
        "keywords": ["$if", "if", "条件", "分支", "判断", "vip", "满足"],
        "body": '- $if 的值是**表达式本身，不要包 ${}**：\n  {"$if": "request.json.user.vip == true", "$then": {...}, "$else": {...}}\n- 条件为真保留 $then，否则 $else；无 $else 时整个对象被移除',
    },
    {
        "anchor": "7.4b",
        "title": "$if 嵌套与条件组合（含请求头判断）",
        "keywords": ["嵌套", "if 嵌套", "条件组合", "headers", "请求头判断", "多层条件",
                     "分支", "x-vip", "x-token", "x-region"],
        "body": (
            "- `$if` 的 `$then` / `$else` 里可以再放一个完整的 `$if` 对象，**层数不限**\n"
            "- 判请求头：`request.headers['X-Vip'] == 'true'`（键名大小写不敏感，必须走方括号）\n"
            "- ⚠️ **`$if` 不能与普通键并列**：`{\"status\": 1, \"$if\": ..., \"$then\": {...}}` 会只返回\n"
            "  `$then` 的内容，`status` 被**静默丢掉且不报错**。要保留字段就把它分别写进两个分支：\n"
            "  `{\"$if\": cond, \"$then\": {\"status\": 1, ...}, \"$else\": {\"status\": 1}}`\n"
            "- 条件不成立且**不想要任何字段**时，分支给空对象 `{}`\n"
            "- 条件里引用变量：`vars.global.xxx` 与 `vars.interface.xxx` 是两个层级，不要互相改写\n"
            "- 取值兜底用 `default(表达式, 兜底值)`；字段缺失时表达式返回 Undefined"
        ),
    },
    {
        "anchor": "7.5",
        "title": "$repeat 循环",
        "keywords": ["$repeat", "repeat", "list", "列表", "数组", "循环", "多条", "index"],
        "body": (
            '- $repeat 只能出现在**数组首元素**：["${repeat(次数或数组)}", 模板元素...]\n'
            '- 次数：["${repeat(request.json.num)}", {"i": "${index}"}]\n'
            "- 遍历数组：[\"${repeat(request.json.items, as='it')}\", \"${it.name}\"]\n"
            "- 循环变量：index(0 起)/index1(1 起)/total/first/last；上限 10000\n"
            "- 次数容忍数字字符串；建议 default(request.json.num, 3) 兜底"
        ),
    },
    {
        "anchor": "7.6",
        "title": "$switch 多分支",
        "keywords": ["$switch", "switch", "多分支", "case", "多条件"],
        "body": '- $switch 的值必须是**数组**，每个分支 {"$if": 条件, "$then": 结果}，最后可加 {"$else": 结果}：\n  {"$switch": [{"$if": "x == 1", "$then": "A"}, {"$if": "x == 2", "$then": "B"}, {"$else": "C"}]}\n- 不要用 $cases/$default 对象写法',
    },
    {
        "anchor": "7.7",
        "title": "$raw 原样输出",
        "keywords": ["$raw", "raw", "原样"],
        "body": '- {"$raw": 任意内容}：内容不做模板求值，原样输出（含 ${} 也不解析）',
    },
    {
        "anchor": "7.8",
        "title": "转义",
        "keywords": ["转义", "$${", "escape", "字面量"],
        "body": '- 字面量 "${" 写作 "$${"；单独的 $ 不需要转义',
    },
    {
        "anchor": "7.9",
        "title": "变量与数据银行",
        "keywords": ["vars.global", "vars.interface", "数据银行", "前置步骤", "捕获", "银行变量", "步骤超时", "scope"],
        "body": (
            "- 两个命名空间（**两个层级，不是新旧关系**）：${vars.interface.xxx} 接口级"
            "——当前接口的变量（该接口上次落库的值 + 本次请求期捕获，本次优先），换个接口"
            "就看不到；${vars.global.xxx} 项目级——跨接口共享\n"
            "- 捕获规则写哪一层由 scope 决定，**两者都落库**，区别只在作用域："
            "scope=interface（**默认**，界面上不勾「全局」）写本接口的接口级变量；"
            "scope=global（勾「全局」）写项目级变量\n"
            "- 变量缺失返回 Undefined，建议 default() 兜底\n"
            "- 前后置每步独立超时（默认 10s，1~30s 可调），步骤之间不共享时间预算\n"
            "- 变量单值上限 65535 字节（按 UTF-8 字节数算，汉字 3 字节、emoji 4 字节）："
            "超限保存被拒；写回超限时跳过该变量、不打断响应，原因记在调用日志的步骤明细里\n"
            "- SQL 安全边界：禁止查系统库/元数据表（mysql/information_schema/performance_schema/sys/"
            "pg_catalog/pg_settings/sqlite_master/pragma_*）、系统变量（@@...）、高危文件配置函数"
            "（pg_read_file/current_setting/readfile/load_extension）及 MySQL/SQLite 显式跨库"
            "（PG 放行同库业务 schema）\n"
            "- Mock 前后置数据库写步骤（is_write=True）默认关闭：需系统设置开启"
            "「允许 Mock 步骤执行数据库写入」（mock_allow_write_steps），并在 X-Mock-Token 或 "
            "Authorization: Bearer 携带 write 权限项目 API Token 或项目写成员 JWT"
        ),
    },
    {
        "anchor": "7.9b",
        "title": "上游响应引用（跨接口取 A 的响应）",
        "keywords": ["upstream", "上游", "上游响应", "快照", "X-Mock-Session", "session",
                     "随机订单", "跨接口", "依赖上游", "A 的响应", "取到 A", "调用顺序"],
        "body": (
            "- HTML/XML/文本(text)正文的上游引用：正文可带**恰好一个** "
            "${default(upstream.api[__step_output__:<step_id>:/id].body.<field>, '访客')} "
            "表达式，并同时声明上游绑定 upstream_api_id 与 upstream_response_field；"
            "执行时只把这一处替换成真实接口 id，**正文其余内容原样保留**（不改成 JSON 模板）；"
            "兜底字面量固定为 '访客'，第二个 ${...} 或别的兜底值都会被拒绝；"
            "缺少上游绑定时这一处不会被替换（保存后仍是字面量），调用会因表达式语法错误失败，"
            "请始终同时声明\n"
            "- 引用同项目其它接口**最近一次成功响应**（A 每次随机、B 要按 A 判断时用）：\n"
            "  ${upstream.api[12].body.order_id} / ${upstream.example[9].body.order_id}；"
            "点号形态 upstream.api.12 等价\n"
            "- 元信息：${upstream.api[12].status} 是那次响应的 **HTTP 状态码**；"
            "另有 .example_id / .snapshot_id\n"
            "- 缺失（A 没调过 / 超过 30 分钟 TTL / 会话不同）是**可链式 Undefined**："
            "必须 default(upstream.api[12].body.x, '兜底') 或 | default(...)；"
            "`upstream.api[12] is defined` 为 False；未兜底直接渲染报「变量未定义」\n"
            "- 编辑器实时预览与变量悬浮试用也会读项目内最近一次成功快照"
            "（等同「未带会话」的读取语义，仍受与变量表相同的项目可见性校验）；真实 Mock 调用仍严格按 "
            "X-Mock-Session 隔离；数据银行 SQL 试运行仍没有上游上下文\n"
            "- 会话：请求头 X-Mock-Session，1–64 个 [A-Za-z0-9._:-]；头名大小写不敏感、"
            "值区分大小写（ABC 与 abc 是两个会话）；"
            "带了只读本会话，没带读项目内最近一次（可跨会话），非法值按没带处理；"
            "它不是鉴权，响应头与日志都不回显\n"
            "- 只记录渲染成功且前置/后置都成功的响应；body 按 UTF-8 截断 32KB；"
            "TTL 30 分钟；资源响应不记录；同链路重复调用覆盖旧快照\n"
            "- 前置步骤 SQL 绑定：:upstream.api.12.body.order_id / :upstream.api.12.status / "
            ":upstream.example.9.body.x；缺失或非标量该步失败并点名占位符（真实调用对外是 500 pre_steps_failed、"
            "细节见调用日志步骤明细；数据银行试运行才是 400 直出）；可选步骤用 "
            "\"required\": false + \"fallback\" 兜底；数据银行「试运行」没有上游上下文，"
            "含 :upstream. 的 SQL 明确 400\n"
            "- 上限：单次请求最多 64 个不同引用、模板扫描最多 1MB、每项目最多 5000 行；"
            "清理在约 120ms 预算内循环批删（约 8k 行/次），剩余下一分钟继续"
            "（超限部分按缺失处理）\n"
            "- 可观测：成功响应头 X-Mock-Upstream: api:12#5,example:9#5；"
            "调用日志 upstream_refs 记录 kind/id/snapshot_id/at\n"
            "- A、B 并行调用时 B 可能看不到 A（调用顺序问题）；session key 只是关联标识、"
            "不是鉴权；跨项目隔离；不要在 mock 响应里放真实密钥"
        ),
    },
    {
        "anchor": "7.13",
        "title": "资源库与资源响应",
        "keywords": ["asset", "资源", "资源库", "资源响应", "静态资源", "素材",
                     "外部链接", "URL 资源", "图片"],
        "body": (
            "- 资源响应正文必须**整体**是一个静态 asset:<正整数>（如 asset:12）："
            "除首尾空白外不能有前后缀，数字最多 10 位且不超过 2147483647；不能出现 ${...} 或步骤输出引用，"
            "也不能同时绑定上游接口\n"
            "- 服务端**完全不渲染**资源响应正文，只按资源 ID 取素材；"
            "动态 HTML 用 html 格式，不要用 asset\n"
            "- AI 创建的 URL 型资源**只保存地址**，服务端**从不请求**它"
            "（不抓取、不缓存）；上传型资源仍走资源库界面上传，"
            "相同内容按 SHA-256 物理去重、同项目配额去重计费并支持预检秒传\n"
        ),
    },
]

# 手册 §7 锚点 → 标题映射（用于手册解析与校验）
# 允许 7.1b 这类子节锚点
_MANUAL_SECTION_RE = re.compile(r"^### (7\.\d+[a-z]?) (.+?)（([a-z-]+)）\s*$", re.M)


def _find_manual() -> Path | None:
    for p in _MANUAL_CANDIDATES:
        if p.exists():
            return p
    return None


def _parse_manual_sections(manual: Path) -> dict[str, str]:
    """解析手册 §7.x 小节：anchor -> 正文（到下一同级/上级标题为止）。"""
    text = manual.read_text(encoding="utf-8")
    sections: dict[str, str] = {}
    matches = list(_MANUAL_SECTION_RE.finditer(text))
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        # 截到下一个 ## 标题（进入其它大章）为止
        nxt = text.find("\n## ", start)
        if nxt != -1 and nxt < end:
            end = nxt
        sections[m.group(1)] = text[start:end].strip()
    return sections


def _entries() -> list[dict]:
    """内置条目 + 手册 §7 覆盖（手册存在时用手册原文）。"""
    entries = [dict(e) for e in _BUILTIN_ENTRIES]
    manual = _find_manual()
    if manual is not None:
        try:
            sections = _parse_manual_sections(manual)
        except Exception:  # noqa: BLE001 —— 手册解析失败回退内置
            return entries
        for e in entries:
            if e["anchor"] in sections:
                body = sections[e["anchor"]]
                # 正文压缩：去代码围栏注释行以外的空行，限制长度
                e["body"] = body[:700]
    return entries


def _kw_hit(kw: str, low: str) -> bool:
    """关键词命中判定。

        短英文词（≤3 字符、纯 ASCII）**必须按词边界匹配**：子串匹配会让 `or` 命中
        `world`/`color`/`format`、`and` 命中 `brand`——实测 25 条无关意图里有 6 条
        被这样误注入。
    """
    k = kw.lower()
    if k.isascii() and k.isalpha():
        # 纯字母 ASCII 词一律按词边界：否则 form 命中 format、or 命中 world
        return re.search(rf"\b{re.escape(k)}\b", low) is not None
    return k in low


def select_knowledge(text: str, max_items: int = 2) -> str:
    """按 intent/对话文本关键词检索知识条目，返回注入块（无命中返回空串）。"""
    if not text:
        return ""
    low = text.lower()
    scored = []
    for e in _entries():
        score = sum(1 for kw in e["keywords"] if _kw_hit(kw, low))
        if score > 0:
            scored.append((score, e))
    scored.sort(key=lambda x: -x[0])
    top = [e for _, e in scored[:max_items]]
    if not top:
        return ""
    lines = ["## 相关知识（按你的需求从平台手册检索）"]
    for e in top:
        lines.append(f"### {e['title']}（手册 {e['anchor']} 节）\n{e['body']}")
    return "\n".join(lines)


#: 目录里**保留**的 faker 方法（覆盖常见 mock 数据面）。
#:
#: 为什么需要这张表：faker 方法签名占
#: `protocol` 段的 **73.6%**（290 条 / 11081 字符），而核心非 faker 签名只占
#: 62 条 / 1547 字符——**token 大头在 faker 长尾**。裁掉长尾后提示词省 53%，
#: 三个模型的通过率变化 +3.3 / +3.3 / −3.3pp（**全部在各自噪声底内**），
#: token 合计降 29~43%。
#:
#: ⚠️ **核心函数签名一个都不能少**：实测把它们一起砍掉（变体 `fn_names`）
#: 会让弱模型掉 **10.0pp**（Kimi），而只裁 faker 长尾只掉 3.3pp。
#: 所以这张表只用于 faker，且选留规则是「造一条像样的假数据真正会用到的」：
#: 身份 / 地址 / 联系方式 / 公司 / 文本 / 日期 / 网络 / 颜色 / 编码 / 金融 / 地理 / 通用随机。
#: **裁掉的**：平台令牌（android/ios/mac/windows_platform_token）、条码（ean/isbn/upc）、
#: 加密币、护照、军事地址、csv/xml/psv/tsv 等格式生成器、faker 自带的 py* 类型工厂。
_FAKER_KEEP = {
    "faker.name", "faker.first_name", "faker.last_name", "faker.name_male",
    "faker.name_female", "faker.user_name", "faker.prefix", "faker.suffix",
    "faker.profile", "faker.id_card_cn", "faker.passport_number", "faker.ssn",
    "faker.address", "faker.city", "faker.country", "faker.postcode",
    "faker.street_address", "faker.street_name", "faker.province", "faker.state",
    "faker.latitude", "faker.longitude", "faker.coordinate",
    "faker.email", "faker.safe_email", "faker.free_email", "faker.company_email",
    "faker.phone", "faker.phone_number", "faker.mobile", "faker.msisdn",
    "faker.company", "faker.job", "faker.catch_phrase", "faker.bs",
    "faker.text", "faker.sentence", "faker.paragraph", "faker.word",
    "faker.words", "faker.sentences", "faker.paragraphs",
    "faker.date", "faker.time", "faker.date_time", "faker.iso8601",
    "faker.unix_time", "faker.year", "faker.month", "faker.month_name",
    "faker.day_of_week", "faker.date_of_birth", "faker.future_date",
    "faker.past_date", "faker.timezone",
    "faker.url", "faker.domain_name", "faker.ipv4", "faker.ipv6",
    "faker.mac_address", "faker.user_agent", "faker.tld", "faker.hostname",
    "faker.color_name", "faker.hex_color", "faker.uuid4", "faker.md5",
    "faker.sha1", "faker.sha256", "faker.password",
    "faker.credit_card_number", "faker.bank_card_cn", "faker.currency_code",
    "faker.language_code", "faker.boolean", "faker.pyint", "faker.pyfloat",
    "faker.pystr", "faker.pydecimal", "faker.numerify", "faker.lexify",
    "faker.bothify", "faker.emoji", "faker.file_name", "faker.file_ext",
    "faker.mime_type", "faker.http_method", "faker.http_status_code",
    "faker.image_url", "faker.slug", "faker.plate_cn",
}
#: 保留的 locale 命名空间（原本 55 个，列全太长）
_FAKER_LOCALE_KEEP = {"faker_zh", "faker_en"}


def _catalog_name(signature: str) -> str:
    """`random_int(min, max)` → `random_int`。"""
    return signature.split("(", 1)[0].strip()


def function_names_line() -> str:
    """全函数纯签名一行（紧凑目录，不含长说明——说明由命中条目承载）。

    faker 只列 `_FAKER_KEEP` 里的；其余签名**原样保留**（见该表上方的实测依据）。
    """
    from app.template.manual import list_functions

    out = []
    for fn in list_functions():
        sig = fn["signature"]
        name = _catalog_name(sig)
        if name.startswith("faker."):
            if name in _FAKER_KEEP:
                out.append(sig)
        elif name.startswith("faker_"):
            if name in _FAKER_LOCALE_KEEP:
                out.append(sig)
        else:
            out.append(sig)
    return " | ".join(out)


#: `TemplateRenderError.origin` → 回喂块（**结构化优先**）。
#:
#: 并行会话把"错误来源"做成了稳定契约（`startup` / `timeout` / `crash` /
#: `payload` / `busy` / `too_large`）。**比关键词匹配可靠** —— 上一轮对方改了
#: `render_worker_error` 的文案措辞，我按关键词做的分支就断了。
#: 只有在拿不到 origin（从日志/对话里贴进来的历史错误）时才退回关键词。
_BY_ORIGIN: dict[str, str] = {
    "startup": (
        "### 渲染子进程启动失败（**不是模板的问题**）\n"
        "- 子进程重新 import 应用时读不到配置（例如只写了 `.env` 没 export，"
        "或不是从 `backend/` 目录启动）。这是**部署/启动环境**问题。\n"
        "- **不要改模板**：语法、字段名、结构都可能是对的。\n"
        "- 正确动作：告诉用户「服务端渲染环境异常，请联系管理员」。"
    ),
    "busy": (
        "### 渲染服务繁忙（**不是模板的问题**）\n"
        "- 平台当前并发渲染排满了，这条模板**还没轮到执行**就被拒绝了。\n"
        "- **不要改模板**：语法、字段名、结构都可能是对的。\n"
        "- 正确动作：告诉用户「服务繁忙，请稍后重试」，或稍等再试一次。"
    ),
    "crash": (
        "### 渲染进程异常退出\n"
        "- 渲染在独立进程里跑，它崩溃了（通常是内存耗尽）。**这不是语法错误**。\n"
        "- 改法：简化模板 —— 去掉超大计算、减少批量生成的数量、"
        "避免对未知长度的值做重复或乘法。\n"
        "- 不要改语法，也不要改字段名。"
    ),
    "timeout": (
        "### 渲染超时：模板里有**超大计算**\n"
        "- 平台在渲染预算 + 余量后强制中止了渲染进程。**这不是语法错误**。\n"
        "- 常见来源：`**` 的大指数、`\"x\" * 大数`、`[0] * 大数`、"
        "批量生成函数传了巨大参数（如 `faker.pylist(10000000)`）、"
        "对请求体字段做乘法而该字段可能很大。\n"
        "- 改法：**把规模降下来** —— 指数/重复次数改成小常数、"
        "批量函数参数 ≤100、需要大量数据时只生成 3-5 条样例。\n"
        "- **不要改语法**（语法本来就对），也**不要改字段名**。"
    ),
    "payload": (
        "### 渲染参数无法跨进程\n"
        "- 上下文里有无法序列化的值（连接对象 / 锁 / lambda 等）。这是**平台侧**问题。\n"
        "- **不要改模板**：告诉用户联系管理员。"
    ),
    "too_large": (
        "### 渲染输出超过上限\n"
        "- 模板产出的内容太大（平台有输出上限）。\n"
        "- 改法：把规模降下来 —— 减少重复次数、缩小批量生成的数量。"
    ),
}


def knowledge_for_error(err: str | None, *, origin: str | None = None) -> str | None:
    """错误签名 → 强制注入的知识条目（关键词检索对错误文本全盲时的兜底）。

        基准粗筛发现：template_syntax_error 类错误的关键词与
        知识条目零交集，回喂注入落空——按错误签名直接映射。

        `origin` 是 `TemplateRenderError.origin`。**优先用它**；
        为 `None` 时退回下面的关键词匹配（历史错误 / 从日志贴进来的文本）。
    """
    if not err:
        return None
    if origin is not None and origin in _BY_ORIGIN:
        return _BY_ORIGIN[origin]
    entries = {e["anchor"]: e for e in _entries()}
    # 注意顺序：lint_js_operator / unexpected char 必须在 template_syntax 之前，
    # 否则永远走不到（模板语法错误码就是 [template_syntax_error]，实测确认）
    if "lint_unquoted_expression" in err:
        return (
            "### 表达式必须写在引号内\n"
            '- 值位置写 `${request.json.x}`（没引号）会让 JSON 解析把 `{` 当成对象开头，'
            "报「缺少有效的 JSON 值」——**这个错误信息不会告诉你真因**。\n"
            '- 正确写法：`"field": "${request.json.x}"`（整个表达式包在引号里）\n'
            '- 数字/布尔值也一样：`"count": "${repeat(3)}"` 而不是 `"count": ${repeat(3)}`'
        )
    if "lint_js_operator" in err or "unexpected char" in err:
        e = entries.get("7.1b")
        return f"### {e['title']}（手册 {e['anchor']} 节）\n{e['body']}" if e else None
    if "expected name or number" in err or "template_syntax" in err:
        e = entries.get("7.1")
        base = f"### {e['title']}（手册 {e['anchor']} 节）\n{e['body']}" if e else ""
        # 基准实测高频具体错误：request..xxx（双点号漏属性）与 request.'xxx'
        # （点号后引号）——错误提示本身无指向性，回喂必须点对点给出改法
        precise = (
            "\n**你极可能犯的具体错误（基准实测最高频）**：\n"
            '- `${request..xxx}` 双点号：漏写了一级属性（json/headers/query 等），'
            "正确写法如 `${request.json.orderNo}`\n"
            '- `${request.\'xxx\'}` 点号后跟引号：属性名不加引号，'
            "正确写法如 `${request.json.username}`"
        )
        return (base + precise) if base else precise
    if "is undefined" in err:
        e = entries.get("7.2")
        return (
            f"### {e['title']}（手册 {e['anchor']} 节）\n{e['body']}\n"
            "- 未定义即写错了名字：只能用函数目录列出的函数名，不要发明函数"
        )
    if "max_tokens" in err or "截断" in err:
        return "### 输出精简指引\n- 减少生成条目数量与字段数；用户需要大量数据时生成 3-5 条样例即可"
    # 渲染**被硬超时 kill** / 子进程崩溃 —— 必须点对点说明
    # "不是语法问题、是值太大"。否则 `select_knowledge` 会兜出无关的
    # 「请求上下文 request.*」块，AI 去改语法/改变量名，越修越远（实测确认）。
    # 扫描/渲染因"过多未闭合 `${`"中止 —— 两个新码，**同一病因**。
    # 之前 `knowledge_for_error` 对它们都返回 None、`select_knowledge` 返回空串，
    # AI 拿到的是"什么都没有"，最可能的错误反应是去改字段名/语法。
    if "template_too_complex" in err or "lint_scan_truncated" in err:
        return (
            "### 模板里有**过多未闭合的 `${`**\n"
            "- 平台扫描占位符时预算耗尽，为防 DoS 中止了检查/渲染。\n"
            "- **这是模板本身的问题**，不是环境、也不是字段名：\n"
            "  · 想输出**字面量** `${` 要写成 `$${`（两个美元符号）；\n"
            "  · 表达式漏了 `}` —— 逐处检查 `${` 是否都有配对的 `}`。\n"
            "- **不要改字段名**、**不要改语法结构**（`request.json.x` 这些都对）。\n"
            "- 改完只保留必要的占位符；大量重复的 `${...}` 改用 `$repeat`。"
        )
    if "render_busy" in err:
        # 排队超时：
        # **不是模板的问题** —— 让 AI 去改模板是最坏的反应（白烧修复轮次）。
        return (
            "### 渲染服务繁忙（**不是模板的问题**）\n"
            "- 平台当前并发渲染排满了，这条模板**还没轮到执行**就被拒绝了。\n"
            "- **不要改模板**：语法、字段名、结构都可能是对的。\n"
            "- 正确动作：告诉用户「服务繁忙，请稍后重试」，或稍等再试一次。"
        )
    if "render_timeout" in err:
        return (
            "### 渲染超时：模板里有**超大计算**\n"
            "- 平台在渲染预算 + 余量后强制中止了渲染进程。**这不是语法错误**。\n"
            "- 常见来源：`**` 的大指数、`\"x\" * 大数`、`[0] * 大数`、"
            "批量生成函数传了巨大参数（如 `faker.pylist(10000000)`）、"
            "对请求体字段做乘法而该字段可能很大。\n"
            "- 改法：**把规模降下来** —— 指数/重复次数改成小常数、"
            "批量函数参数 ≤100、需要大量数据时只生成 3-5 条样例。\n"
            "- **不要改语法**（语法本来就对），也**不要改字段名**。"
        )
    if "render_worker_error" in err:
        # ⚠️ 这个码有**三个来源**：
        #    ① 子进程**启动失败**（部署/环境问题）② 崩溃/内存 ③ 参数不可序列化。
        #    混成一条会让 AI 对"环境问题"去改模板 —— 白烧修复轮次且改不解决。
        if "启动失败" in err or "部署/启动环境" in err:
            return (
                "### 渲染子进程启动失败（**不是模板的问题**）\n"
                "- 子进程重新 import 应用时读不到配置（例如只写了 `.env` 没 export，"
                "或不是从 `backend/` 目录启动）。这是**部署/启动环境**问题。\n"
                "- **不要改模板**：语法、字段名、结构都可能是对的。\n"
                "- 正确动作：告诉用户「服务端渲染环境异常，请联系管理员」。"
            )
        return (
            "### 渲染进程异常退出\n"
            "- 渲染在独立进程里跑，它崩溃了（通常是内存耗尽）。**这不是语法错误**。\n"
            "- 改法：简化模板 —— 去掉超大计算、减少批量生成的数量、"
            "避免对未知长度的值做重复或乘法。\n"
            "- 不要改语法，也不要改字段名。"
        )
    if "expression_error" in err and ("被拒绝" in err or "太大" in err):
        return (
            "### 表达式构造了**过大的值**\n"
            "- 平台拒绝了这条表达式：它会在一次运算里分配巨量内存"
            "（超大幂、超长重复、超大列表、格式串宽度）。\n"
            "- 改法：把规模降下来（指数/重复次数改成小常数、批量函数参数 ≤100）。\n"
            "- **不要改语法**（语法没错），也**不要改字段名**（名字没错）。"
        )
    # 新增 lint 规则（均来自基准校准阶段的实测陷阱）→ 点对点回喂
    if "lint_if_sibling_keys" in err:
        e = entries.get("7.4b")
        return f"### {e['title']}（手册 {e['anchor']} 节）\n{e['body']}" if e else None
    # （已移除）lint_request_json_method 的回喂条目——该陷阱已在平台侧消除
    # （`sandbox.py::MockSandboxedEnvironment.getattr/getitem` 让 Mapping 上的属性访问
    #   与下标访问都优先取字段），lint 与回喂一并删除。
    if "lint_random_str_charset" in err:
        return (
            "### random_str 的第二个参数是字符集不是范围\n"
            "- `random_str(10, '0-9')` 会把 `-` 当成一个普通字符，产出 `199-00090--` 这类值\n"
            "- 要数字写 `random_str(10, '0123456789')`；随机手机号直接用 `faker.mobile()`"
        )
    if "变量未定义" in err or "undefined" in err.lower():
        e = entries.get("7.2b")
        return f"### {e['title']}（手册 {e['anchor']} 节）\n{e['body']}" if e else None
    return None


def select_functions(text: str, max_items: int = 4) -> str:
    """intent/历史中**点名**的函数 → 注入其签名+示例（按需详情）。"""
    if not text:
        return ""
    from app.template.manual import list_functions

    low = text.lower()
    out = []
    for fn in list_functions():
        if fn["name"].lower() in low:
            out.append(f"- {fn['signature']} {fn['description']} 示例：{fn['example']}")
        if len(out) >= max_items:
            break
    return "\n".join(out)
