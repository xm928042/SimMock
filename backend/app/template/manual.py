"""模板内置函数的元数据清单。

给前端"函数库面板 / 用户手册 / 函数试一试"提供描述信息。

元数据手工维护（不走反射），原因：
1. 函数签名里 Sequence[Any] 等类型不便直接渲染成前端友好的形式；
2. 想给每个函数附中文描述、示例、所属分类；
3. 反射会泄露内部参数名（min_value 这种），而对外文档用 min。

**faker 分类例外**：faker 的暴露面是 Faker 上游的全部方法（具体个数见手册
§8.5 那张脚本生成的「faker 方法全表」，此处不写死字面量），手抄签名必然漂移、
手抄中文名必然漏，所以它的条目由 `faker_doc.py` 生成 —— 中文名手写（机器推不
出来的那一半），签名与示例从真实 Faker 实例反射（不会与实现脱节的那一半）。
`test_faker_doc.py` 守着两侧一致。
"""

from __future__ import annotations

from typing import Literal, TypedDict

from app.template.faker_doc import faker_locale_entries, faker_method_entries


class FunctionMeta(TypedDict, total=False):
    """单个函数描述。"""

    name: str
    category: str
    signature: str
    description: str
    # 英文说明。**与 `description` 逐条对应**，不是「另一份摘要」：中文里有的
    # 代码、标识符、数字与后果说明必须原样出现在英文里，否则英文界面会用一句
    # 泛泛的英文盖掉带细节的中文（比整屏中文更像 bug，i18n
    # 记过这个反模式）。
    #
    # 约定与 `list_categories()` 的 `label` / `label_en` 一致：`description`
    # 永远保留中文原文（AI 知识库按中文关键词匹配，见 ai_knowledge.py；也是
    # 英文缺失时的回落）；前端按当前语言取。**空串等于没提供**，前端要回落
    # 中文 —— 别用「键存在」当判据。
    #
    # `description_en` 为 `total=False` 的可选键：缺了不会渲染出空白，只会回落
    # 中文。守这条的是 `backend/tests/test_function_description_en.py`（键集、
    # 非空、英文里无汉字）与前端 `scripts/function-description-i18n.test.mts`。
    description_en: str
    #: 条目**名称**与**签名**的英文半。这两处也会进英文界面
    #: （函数库卡片标题、手册里的签名行），而指令类条目的中文占位符
    #: （`<字段>` / `变量名` / `次数表达式`）在英文界面里同样是中文 ——
    #: 用户截图里那类「英文界面夹中文」。约定与 `description_en` 相同：
    #: 空串等于没提供，前端回落中文；只有**含中文**的条目才需要写。
    #: 守这条的是 `tests/test_function_description_en.py`。
    name_en: str
    signature_en: str
    example: str
    returns: str
    # 条目形态，缺省是 `expr`（合法 `${...}` 表达式），`snippet` 是 JSON 结构片段
    # （`$if` / `$repeat` 等控制指令）。消费方是前端函数库面板：snippet 类不给
    # 「试运行」「插入」按钮。为什么、以及为什么判据只能是 `kind === 'snippet'`，
    # 写在 `frontend/src/components/workbench/FunctionLibrary.vue` 的 `isSnippet`
    # 注释里，并由 `frontend/scripts/function-library-snippet.test.mts` 守住 ——
    # 本文件**不复述**那段理由：同一份声明散布在多处正是本文件上一次「改 2 处
    # 漏第 3 处」返工的成因，且前端那份才是描述真实行为的那份。
    #
    # ⚠️ 覆盖范围**只有 context / directive 两个分类**，不是「每个分类都显式写」。
    # 实测 409 条里只有 22 条带 `kind`；另外 **387 条没有这个键**，分两类来源：
    #   - 346 条由 `faker_method_entries()`（288）/ `faker_locale_entries()`（58）
    #     批量生成；
    #   - 41 条**手写**在本文件里：random 7 / time 6 / encode 11 / http 5 /
    #     id 4 / utils 8（`_FUNCTIONS` 的开头几段）。
    # ⚠️ 别把它简化成「只有 faker 分类缺 kind」—— 手写那 41 条同样没有，
    #    写成那样下一个人会去给 faker 补 key，却漏掉真正需要一起看的两类。
    # 所以读侧**必须**按缺省（expr）处理，不能假设键一定存在。
    # context 那 15 条仍逐条显式写 `kind="expr"`（`test_context_entries_are_expr`
    # 守的就是这个），因为它们是手写的、漏写就会静默变成另一种形态。
    #
    # ⚠️ 值域用 `Literal` 而不是 `str`：后端返回的 JSON 不过前端 TS 检查，
    # 将来打错成 `'snipet'`，前端 `isSnippet` 的 `=== 'snippet'` 判 false →
    # **静默按 expr 渲染、两个按钮照给**，正是本文件要防的那件事。
    # `list_functions()` 出口另有一条值域断言兜住运行期（`faker_*_entries()`
    # 那 346 条来自 faker_doc.py，不经过这里的 Literal）。
    kind: Literal["expr", "snippet"]


# 顺序按"日常使用频度"排，而非字母序。
_FUNCTIONS: list[FunctionMeta] = [
    # ---------------- random ----------------
    {"name": "random_int", "category": "random", "signature": "random_int(min, max)", "description": "返回 [min, max] 闭区间的随机整数。", "description_en": "Returns a random integer in the closed interval [min, max].", "example": "${random_int(1, 100)}", "returns": "int"},
    {"name": "random_float", "category": "random", "signature": "random_float(min, max, precision=2)", "description": "返回 [min, max] 区间的随机浮点数。", "description_en": "Returns a random float in the interval [min, max].", "example": "${random_float(0, 1, 4)}", "returns": "float"},
    {"name": "random_str", "category": "random", "signature": "random_str(length, charset='A-Za-z0-9')", "description": "生成随机字符串，可自定义字符集。", "description_en": "Generates a random string; the character set is customizable.", "example": "${random_str(8)}", "returns": "string"},
    {"name": "random_choice", "category": "random", "signature": "random_choice(items)", "description": "从列表中随机取一个元素。", "description_en": "Picks one element at random from a list.", "example": "${random_choice(['A','B','C'])}", "returns": "any"},
    {"name": "random_sample", "category": "random", "signature": "random_sample(items, n)", "description": "无重复随机抽取 n 个元素。", "description_en": "Draws n elements at random without duplicates.", "example": "${random_sample([1,2,3,4,5], 3)}", "returns": "list"},
    {"name": "random_bool", "category": "random", "signature": "random_bool(true_prob=0.5)", "description": "按概率返回 true / false。", "description_en": "Returns true / false according to a probability.", "example": "${random_bool(0.8)}", "returns": "bool"},
    {"name": "random_weighted", "category": "random", "signature": "random_weighted(items, weights)", "description": "按权重抽取一个元素。", "description_en": "Draws one element according to weights.", "example": "${random_weighted(['vip','free'], [1, 9])}", "returns": "any"},
    # ---------------- id ----------------
    {"name": "uuid_v4", "category": "id", "signature": "uuid_v4()", "description": "生成 UUID v4 字符串。", "description_en": "Generates a UUID v4 string.", "example": "${uuid_v4()}", "returns": "string"},
    {"name": "uuid_short", "category": "id", "signature": "uuid_short()", "description": "UUID v4 去横线后取前 8 位（短 id）。", "description_en": "Takes the first 8 characters of a UUID v4 with hyphens removed (a short id).", "example": "${uuid_short()}", "returns": "string"},
    {"name": "snowflake", "category": "id", "signature": "snowflake()", "description": "生成 64 位雪花 ID。", "description_en": "Generates a 64-bit snowflake ID.", "example": "${snowflake()}", "returns": "int"},
    {"name": "incr", "category": "id", "signature": "incr(key='default')", "description": "进程内自增计数器，按 key 隔离。", "description_en": "An in-process auto-increment counter, isolated by key.", "example": "${incr('order')}", "returns": "int"},
    # ---------------- time ----------------
    {"name": "now", "category": "time", "signature": "now()", "description": "返回当前**本机时区**时间（datetime）。", "description_en": "Returns the current time in the **local machine timezone** (datetime).", "example": "${now()}", "returns": "datetime"},
    {"name": "now_ms", "category": "time", "signature": "now_ms()", "description": "当前 Unix 毫秒时间戳（无时区属性）。", "description_en": "The current Unix millisecond timestamp (no timezone attached).", "example": "${now_ms()}", "returns": "int"},
    {"name": "now_iso", "category": "time", "signature": "now_iso()", "description": "ISO-8601 当前**本机时区**时间字符串（带时区偏移）。", "description_en": "The current time in the **local machine timezone** as an ISO-8601 string (with timezone offset).", "example": "${now_iso()}", "returns": "string"},
    {"name": "date_format", "category": "time", "signature": "date_format(value, fmt='%Y-%m-%d %H:%M:%S')", "description": "把时间格式化为字符串。", "description_en": "Formats a time value into a string.", "example": "${date_format(now(), '%Y/%m/%d')}", "returns": "string"},
    {"name": "date_parse", "category": "time", "signature": "date_parse(text, fmt='%Y-%m-%d %H:%M:%S')", "description": "把字符串解析为 datetime（无时区的串按本机时区解释）。", "description_en": "Parses a string into a datetime (a string without timezone is interpreted in the local machine timezone).", "example": "${date_parse('2026-01-01', '%Y-%m-%d')}", "returns": "datetime"},
    {"name": "date_add", "category": "time", "signature": "date_add(value, days=0, hours=0, minutes=0, seconds=0)", "description": "在时间上加减秒/分/时/天。", "description_en": "Adds or subtracts seconds/minutes/hours/days on a time value.", "example": "${date_add(now(), days=7)}", "returns": "datetime"},
    # ---------------- encode ----------------
    {"name": "md5", "category": "encode", "signature": "md5(value)", "description": "MD5 摘要 (hex)。", "description_en": "MD5 digest (hex).", "example": "${md5('hello')}", "returns": "string"},
    {"name": "sha1", "category": "encode", "signature": "sha1(value)", "description": "SHA1 摘要 (hex)。", "description_en": "SHA1 digest (hex).", "example": "${sha1('hello')}", "returns": "string"},
    {"name": "sha256", "category": "encode", "signature": "sha256(value)", "description": "SHA256 摘要 (hex)。", "description_en": "SHA256 digest (hex).", "example": "${sha256('hello')}", "returns": "string"},
    {"name": "base64_encode", "category": "encode", "signature": "base64_encode(value)", "description": "Base64 编码。", "description_en": "Base64 encoding.", "example": "${base64_encode('hello')}", "returns": "string"},
    {"name": "base64_decode", "category": "encode", "signature": "base64_decode(text)", "description": "Base64 解码。", "description_en": "Base64 decoding.", "example": "${base64_decode('aGVsbG8=')}", "returns": "string"},
    {"name": "url_encode", "category": "encode", "signature": "url_encode(value)", "description": "URL 编码。", "description_en": "URL encoding.", "example": "${url_encode('a b')}", "returns": "string"},
    {"name": "url_decode", "category": "encode", "signature": "url_decode(text)", "description": "URL 解码。", "description_en": "URL decoding.", "example": "${url_decode('a%20b')}", "returns": "string"},
    {"name": "hex_encode", "category": "encode", "signature": "hex_encode(value)", "description": "十六进制编码。", "description_en": "Hexadecimal encoding.", "example": "${hex_encode('hello')}", "returns": "string"},
    {"name": "hex_decode", "category": "encode", "signature": "hex_decode(text)", "description": "十六进制解码。", "description_en": "Hexadecimal decoding.", "example": "${hex_decode('68656c6c6f')}", "returns": "string"},
    {"name": "jwt_encode", "category": "encode", "signature": "jwt_encode(payload, secret, algorithm='HS256')", "description": "生成 JWT。", "description_en": "Generates a JWT.", "example": "${jwt_encode({'sub':1}, 'k')}", "returns": "string"},
    {"name": "jwt_decode", "category": "encode", "signature": "jwt_decode(token, secret, algorithm='HS256')", "description": "解析 JWT，失败抛错。", "description_en": "Decodes a JWT; throws an error on failure.", "example": "${jwt_decode(token, 'k')}", "returns": "dict"},
    # ---------------- faker ----------------
    # ⚠️ faker 的条目**不在这里手写**：上游全量方法手抄签名必然漂移。
    # 由 faker_fns 反射真实方法集 + faker_doc 的中文说明生成，见下方拼装。
    # ---------------- http ----------------
    {"name": "http_get", "category": "http", "signature": "http_get(url, headers=None, timeout=3)", "description": "GET 请求，返回 {status, headers, text, json}。SSRF 黑名单已生效，内网回调需系统设置白名单放行。", "description_en": "GET request; returns {status, headers, text, json}. The SSRF blacklist is in effect, so internal-network callbacks need to be allowed by the allowlist in system settings.", "example": "${http_get('https://example.com')}", "returns": "dict {status, headers, text, json}; None when the request fails, and json is None for non-JSON responses"},
    {"name": "http_post", "category": "http", "signature": "http_post(url, json=None, data=None, headers=None, timeout=3)", "description": "POST 请求，返回 {status, headers, text, json}。", "description_en": "POST request; returns {status, headers, text, json}.", "example": "${http_post('https://example.com', json={'a':1})}", "returns": "dict {status, headers, text, json}; None when the request fails, and json is None for non-JSON responses"},
    {"name": "http_request", "category": "http", "signature": "http_request(method, url, json=None, data=None, headers=None, timeout=3)", "description": "通用 HTTP 请求，返回 {status, headers, text, json}。", "description_en": "Generic HTTP request; returns {status, headers, text, json}.", "example": "${http_request('PUT', 'https://example.com')}", "returns": "dict {status, headers, text, json}; None when the request fails, and json is None for non-JSON responses"},
    {"name": "http_try", "category": "http", "signature": "http_try(url, headers=None, timeout=3, method='GET', json=None, data=None)", "description": "非抛出式 HTTP 请求：失败不抛错，返回 {ok:false, status, headers, text, json, error}（error 是 typed 原因，如 invalid_url / ssrf_blocked / dns_error / timeout / tls_error / connection_error / http_status）；成功返回 {ok:true, status, headers, text, json, error:null}。text 是响应原文，json 仅在 JSON 响应时是解析对象，没有 body 字段。", "description_en": "Non-throwing HTTP request: failures do not raise; they return {ok:false, status, headers, text, json, error} (error is a typed reason such as invalid_url / ssrf_blocked / dns_error / timeout / tls_error / connection_error / http_status). Success returns {ok:true, status, headers, text, json, error:null}. text is the raw response body, json is the parsed object only for JSON responses, and there is no body field.", "example": "${http_try('https://example.com')}", "returns": "dict {ok, status, headers, text, json, error}; never raises, ok=false carries a typed error code, and json is None for non-JSON responses"},
    {"name": "http_require", "category": "http", "signature": "http_require(url, headers=None, timeout=3, method='GET', json=None, data=None)", "description": "严格 HTTP 请求：任何失败（含 status>=400）抛 TemplateEffectError，错误码固定 template_effect_failed；成功返回 {status, headers, text, json}。text 是响应原文，json 仅在 JSON 响应时是解析对象，没有 body 字段。", "description_en": "Strict HTTP request: any failure (including status>=400) raises TemplateEffectError with the fixed code template_effect_failed; success returns {status, headers, text, json}. text is the raw response body, json is the parsed object only for JSON responses, and there is no body field.", "example": "${http_require('https://example.com')}", "returns": "dict {status, headers, text, json}; raises template_effect_failed on any failure, and json is None for non-JSON responses"},
    # ---------------- utils ----------------
    {"name": "json_dumps", "category": "utils", "signature": "json_dumps(obj, ensure_ascii=False)", "description": "对象序列化为 JSON 字符串。", "description_en": "Serializes an object into a JSON string.", "example": "${json_dumps({'a':1})}", "returns": "string"},
    {"name": "json_parse", "category": "utils", "signature": "json_parse(text)", "description": "JSON 字符串反序列化为对象。", "description_en": "Deserializes a JSON string into an object.", "example": "${json_parse(request.body)}", "returns": "any"},
    {"name": "default", "category": "utils", "signature": "default(value, fallback)", "description": "value 为 None/空时返回 fallback。", "description_en": "Returns fallback when value is None/empty.", "example": "${default(request.query.x, 'N/A')}", "returns": "any"},
    {"name": "len", "category": "utils", "signature": "len(x)", "description": "返回长度（字符串/列表/字典）。", "description_en": "Returns the length (string/list/dict).", "example": "${len([1,2,3])}", "returns": "int"},
    {"name": "range", "category": "utils", "signature": "range(start, stop, step=1)", "description": "整数序列。", "description_en": "Integer sequence.", "example": "${range(1, 5)}", "returns": "list"},
    {"name": "sum", "category": "utils", "signature": "sum(iterable)", "description": "求和。", "description_en": "Returns the sum.", "example": "${sum([1,2,3])}", "returns": "number"},
    {"name": "max", "category": "utils", "signature": "max(iterable)", "description": "求最大值。", "description_en": "Returns the maximum value.", "example": "${max([3,1,2])}", "returns": "any"},
    {"name": "min", "category": "utils", "signature": "min(iterable)", "description": "求最小值。", "description_en": "Returns the minimum value.", "example": "${min([3,1,2])}", "returns": "any"},
]


# ---------------------------------------------------------------------------
# 上下文变量
# ---------------------------------------------------------------------------
#
# 却得自己手敲。这些**都是 `${...}` 里的合法表达式**（`kind="expr"`），
# 面板的「试运行」「插入」照常给。
#
# **示例统一用 `default()` 兜底「依赖入参请求」的字段**（headers / query /
# body 解析结果 / path 参数 / vars.*），只有「字段恒存在」的才写裸表达式。
# 判据不是好不好看，而是**面板「试运行」默认上下文下必须能跑**：
# 抽屉底部的「模拟请求上下文」默认 `headers:{}, query:{}, path_params:{}, body:''`
# （`frontend/.../workbench/ExampleEditor.vue:1335-1343`），
# 而 `/template/try` 的 `_RequestCtx` 连 `vars` 字段都没有。此时裸写
# `${request.query.plan}` 会报「变量未定义：请确认变量名拼写正确」——
# **拼写是对的，是上下文没填**，文案主动误导用户。卡片点一下就报错，
# 正是本条目要消灭的「教了个调不通的写法」。
#
# 两条守门（都真跑引擎，不是查表）：
# - `test_every_context_entry_renders_in_panel_default_context`：面板默认上下文
#   （与 ExampleEditor 的默认值逐项对齐）下 15 条全部渲染成功；
# - `test_every_context_entry_renders`：手工填满的上下文下同样全部渲染成功。
#
# ⚠️ `default()` 只兜「对象存在、字段缺失」。**命名空间整体不存在时兜不住**
# （`sandbox.py` 用 StrictUndefined，取属性那一步就抛，default 拿不到值），
# 所以自定义命名空间那条要先给命名空间本身兜底。
#
# 兜底值的类型要与语义对得上：数值字段兜 `0`、字符串字段兜 `'N/A'` 或 `''`。

_CONTEXT_ENTRIES: list[FunctionMeta] = [
    {"name": "request.method", "category": "context", "kind": "expr", "signature": "request.method", "description": "请求方法（GET / POST / …）。字段恒存在，无需 `default()`。", "description_en": "Request method (GET / POST / ...). The field always exists; no `default()` needed.", "example": "${request.method}", "returns": "string"},
    {"name": "request.path", "category": "context", "kind": "expr", "signature": "request.path", "description": "命中的路径，不含 `/mock/{项目码}` 前缀。字段恒存在，无需 `default()`。", "description_en": "The matched path, excluding the `/mock/{project_code}` prefix. The field always exists; no `default()` needed.", "example": "${request.path}", "returns": "string"},
    {"name": "request.client_ip", "category": "context", "kind": "expr", "signature": "request.client_ip", "description": "调用方 IP。**必须带 `request.` 前缀**，裸写 `client_ip` 会报「变量未定义」。取不到 IP 时是空串或 `null`（`context.py` 原样保留调用方传入的值，面板默认给空串），不会报错，无需 `default()` 兜底。", "description_en": "Caller IP. **The `request.` prefix is mandatory**; writing just `client_ip` reports an undefined-variable error. When the IP cannot be determined, it is an empty string or `null` (`context.py` keeps the value passed in by the caller unchanged, and the panel defaults to an empty string), which does not raise an error; no `default()` fallback is needed.", "example": "${request.client_ip}", "returns": "string"},
    {"name": "request.headers", "category": "context", "kind": "expr", "signature": "request.headers['X-Xxx']", "description": "请求头，key 大小写不敏感。key 含 `-` 或空格时必须用下标 `request.headers['X-Vip']`；与 dict 方法同名（`items` / `keys` / `values` / `get`）时**点号与下标都能取到字段值**（字段优先，2026-10-16 起）。请求没带这个头时用 `default()` 兜底（示例已兜）。", "description_en": "Request headers; keys are case-insensitive. When a key contains `-` or a space, the subscript form `request.headers['X-Vip']` is mandatory. When a key has the same name as a dict method (`items` / `keys` / `values` / `get`), **both dot notation and subscript retrieve the field value** (fields take precedence, since 2026-10-16). When the request does not carry the header, use `default()` as a fallback (the example already does).", "example": "${default(request.headers['X-Vip'], 'N/A')}", "returns": "string"},
    {"name": "request.query", "category": "context", "kind": "expr", "signature": "request.query.foo", "description": "查询参数 `?foo=1` 里的 `foo`。请求没带该参数时用 `default()` 兜底（示例已兜）。", "description_en": "The `foo` in the query parameter `?foo=1`. When the request does not carry the parameter, use `default()` as a fallback (the example already does).", "example": "${default(request.query.plan, 'N/A')}", "returns": "string"},
    {"name": "request.body", "category": "context", "kind": "expr", "signature": "request.body", "description": "请求体**原始字符串**。字段恒存在（没有 body 时是空串），无需 `default()`。", "description_en": "The request body as a **raw string**. The field always exists (an empty string when there is no body); no `default()` needed.", "example": "${request.body}", "returns": "string"},
    {"name": "request.json", "category": "context", "kind": "expr", "signature": "request.json", "description": "请求体解析成的 JSON 对象；解析失败（含 body 为空串）为 `null`。字段名与 dict 方法同名（`items` / `keys` / `values` / `get` …）时点号直接取字段值，`request.json['items']` 等价；只有 key 含 `-` 或空格时才**必须**用下标。字段缺失用 `default()` 兜底（示例已兜），数值字段兜 `0`。", "description_en": "The request body parsed into a JSON object; `null` when parsing fails (including when the body is an empty string). When a field name has the same name as a dict method (`items` / `keys` / `values` / `get` ...), dot notation reads the field value directly and is equivalent to `request.json['items']`; only when a key contains `-` or a space is the subscript form **mandatory**. When the field is missing, use `default()` as a fallback (the example already does); for numeric fields fall back to `0`.", "example": "${default(request.json.amount, 0)}", "returns": "any"},
    {"name": "request.body_json", "category": "context", "kind": "expr", "signature": "request.body_json", "description": "`request.json` 的别名，二者等价。", "description_en": "An alias of `request.json`; the two are equivalent.", "example": "${default(request.body_json.amount, 0)}", "returns": "any"},
    {"name": "request.form", "category": "context", "kind": "expr", "signature": "request.form.foo", "description": "表单字段（`application/x-www-form-urlencoded`）。非表单请求或字段缺失时用 `default()` 兜底（示例已兜）。", "description_en": "Form fields (`application/x-www-form-urlencoded`). For non-form requests or when the field is missing, use `default()` as a fallback (the example already does).", "example": "${default(request.form.username, 'N/A')}", "returns": "string"},
    {"name": "path.x", "category": "context", "kind": "expr", "signature": "path.<name>", "description": "路径参数。接口 path 写成 `/orders/{id}` 时可读 `${path.id}`；没有该参数时用 `default()` 兜底（示例已兜）。", "description_en": "Path parameters. When the interface path is written as `/orders/{id}`, `${path.id}` can be read; when the parameter is absent, use `default()` as a fallback (the example already does).", "example": "${default(path.id, '')}", "returns": "string"},
    {"name": "path_params.x", "category": "context", "kind": "expr", "signature": "path_params.<name>", "description": "`path.<name>` 的别名，两种写法等价。", "description_en": "An alias of `path.<name>`; the two forms are equivalent.", "example": "${default(path_params.id, '')}", "returns": "string"},
    # 接口级：当前接口的变量（本次请求期捕获 + 该接口的上次持久值）。
    # 与下面的 vars.global 是**两个层级**，不是新旧关系——曾有人把两者合并进一个
    # global，按 口径已否决：那会让接口级值污染项目级命名空间。
    # 接口级命名空间由「bank」改名为 interface（名字与数据银行的
    # scope 一字不差）；旧写法报错时由 `errors._LEGACY_ROOTS_NEW` 指路过来。
    {"name": "vars.interface.x", "category": "context", "kind": "expr", "signature": "vars.interface.<name>", "description": "当前接口的变量：该接口的前置/后置步骤捕获出的值 + 该接口上次落库的值（本次优先）。换个接口就看不到——它与项目级的 `vars.global` 是**两个层级**，不是新旧关系。还没值时用 `default()` 兜底（示例已兜）—— 面板「试运行」不执行前置步骤；它只读该接口**已落库**的持久值，本次请求期才捕获的值拿不到，所以还没落库时仍会判未定义。", "description_en": "Variables of the current interface: values captured by the interface's pre-step / post-step plus the value this interface last persisted (the current run takes precedence). They are not visible from another interface; this and the project-level `vars.global` are **two layers**, not an old/new relationship. When there is no value yet, use `default()` as a fallback (the example already does): the panel's try-it runner does not execute pre-steps; it only reads values already persisted for this interface, so a value captured during the current request is unavailable and the reference is still undefined until it is persisted.", "example": "${default(vars.interface.token, 'N/A')}", "returns": "string"},
    # 项目级：数据银行落库变量（跨接口共享）。起这是唯一规范名，
    # 项目级旧名（原 `project`）已删除、不做别名，由 errors 的映射表指路。
    {"name": "vars.global.x", "category": "context", "kind": "expr", "signature": "vars.global.<name>", "description": "数据银行里的项目级变量（手动定义 + 操作捕获写回），跨接口共享。还没定义时用 `default()` 兜底（示例已兜）—— 面板「试运行」不执行前置步骤；它只读项目级**已落库**的变量，本次请求期才捕获的值拿不到，所以还没落库时仍会判未定义。", "description_en": "Project-level variables in the data bank (manually defined + written back by operation capture), shared across interfaces. When not defined yet, use `default()` as a fallback (the example already does): the panel's try-it runner does not execute pre-steps; it only reads project-level values already persisted, so a value captured during the current request is unavailable and the reference is still undefined until it is persisted.", "example": "${default(vars.global.base_url, 'N/A')}", "returns": "string"},
    # ⚠️ 引擎只保证 `vars.interface` / `vars.global` 两个命名空间存在（见
    # `context.build_default_context`），自定义命名空间整个缺失时
    # `default(vars.my_ns.k, 'N/A')` **照样报「变量未定义」** —— StrictUndefined
    # 在取属性那一步就抛了，default() 根本拿不到值。必须先给命名空间兜底。
    {"name": "vars.<自定义>.x", "name_en": "vars.<custom>.x", "category": "context", "kind": "expr", "signature": "vars.<命名空间>.<name>", "signature_en": "vars.<namespace>.<name>", "description": "其他自定义命名空间，与 vars.interface / vars.global 同级。命名空间本身可能不存在（引擎只保证这两个存在），`default()` 只能兜**命名空间里的字段**，兜不住缺失的命名空间——那要先给命名空间兜底。取字段时点号 `vars.my_ns.k` 与下标 `vars.my_ns['k']` **都能取到值**（字段优先，2026-10-16 起）；但**不要用 `.get('k')` 这种「调 dict 方法」的写法**——命名空间里若恰好有个变量叫 `get`/`items`/`keys`，点号会取到那个字段（而不是 dict 的方法），再调用它就报错。本示例用下标是通用写法（对 key 含 `-`/空格也成立）。", "description_en": "Other custom namespaces, at the same level as vars.interface / vars.global. A namespace itself may not exist (the engine only guarantees those two), and `default()` can only fall back for **fields inside the namespace**, not for a missing namespace: fall back on the namespace itself first. When reading a field, both dot notation `vars.my_ns.k` and subscript `vars.my_ns['k']` **retrieve the value** (fields take precedence, since 2026-10-16); but **do not use a dict-method call such as `.get('k')`**: if the namespace happens to contain a variable named `get`/`items`/`keys`, dot notation reads that field (not the dict method), and calling it then raises an error. This example uses subscript because it is the general form (it also works for keys containing `-`/spaces).", "example": "${default(default(vars.my_ns, {})['k'], 'N/A')}", "returns": "any"},
    # 上游响应引用：同项目其它接口**最近一次成功响应**
    # 的快照。缺失（A 没调过 / 超过 30 分钟 TTL / 会话不同）是可链式 Undefined，
    # `default()` 能兜住；未兜底直接渲染报「变量未定义」（不是空串）。
    # ⚠️ 面板「试运行」现在会读项目内最近一次快照，但快照仍可能缺失（没调过 /
    # 超过 30 分钟），所以示例必须兜底，否则点一下就是红字。
    {"name": "upstream.api[12].body.x", "category": "context", "kind": "expr", "signature": "upstream.api[<id>].body.<字段>", "signature_en": "upstream.api[<id>].body.<field>", "description": "同项目 API `<id>` 最近一次成功响应的 body 字段。另有 `upstream.api.12.body.x`（点号形态）与 `upstream.example[<id>].body.x`（按模板 id 引用）；元信息有 `.status`（那次响应的 HTTP 状态码）、`.example_id`、`.snapshot_id`。缺失（A 没调过 / 超过 30 分钟 / 会话不同）是可链式 Undefined，必须 `default()` 兜底——不兜底直接渲染会报「变量未定义」。会话用请求头 `X-Mock-Session` 关联，它不是鉴权。编辑器的实时预览与变量试用会读取项目内最近一次成功快照（等同「未带会话」的读取语义）；真实 Mock 调用仍严格按 `X-Mock-Session` 隔离。详见 §7.9b。", "description_en": "The body field of the most recent successful response from API `<id>` in the same project. There are also `upstream.api.12.body.x` (dot form) and `upstream.example[<id>].body.x` (referenced by template id); metadata includes `.status` (the HTTP status code of that response), `.example_id` and `.snapshot_id`. A missing value (API A was never called / the snapshot is older than 30 minutes / the session differs) is a chainable Undefined and must be guarded with `default()`; rendering directly without a fallback reports an undefined-variable error. Sessions are associated through the `X-Mock-Session` request header; it is not authentication. The editor's live preview and variable try-it read the most recent successful snapshot in the project (the same semantics as a request without a session); real mock calls still isolate strictly by `X-Mock-Session`. See §7.9b for details.", "example": "${default(upstream.api[12].body.order_id, 'N/A')}", "returns": "any"},
]


# ---------------------------------------------------------------------------
# 控制指令
# ---------------------------------------------------------------------------
#
# 这些**不是函数**，是 JSON 结构级的指令。统一标 `kind="snippet"`。
#
# 每条示例都是**可直接粘贴的完整 JSON 片段**，且每条都过了三道守卫：
# `json.loads` 验语法、`render_json` 验指令名与结构真的对（后者能挡住
# 「JSON 合法但指令拼错」——光验语法等于没验）、测试文件里的
# `_DIRECTIVE_EXPECTED` 钉死渲染结果（能挡住「渲染得出东西但语义是错的」）。
#
# 面板因此不给这 8 条「试运行」「插入」按钮。为什么、以及那个容易踩的坑
# （`POST /template/try` 走 `eval_expression` 而非 `render_json`，`{"$if": ...}`
# 是合法 dict 字面量，**会假成功**并回显 `$then` / `$else` 这种真实渲染里
# 不存在的键），写在 `frontend/src/components/workbench/FunctionLibrary.vue`
# 的 `isSnippet` 注释里，由 `frontend/scripts/function-library-snippet.test.mts`
# 守住 —— 不在这里复述，前端那份才是描述真实行为的那份。

_LOOP_VARS = (
    "循环体可用变量：`index`（0 起）、`index1`（1 起）、`total`、"
    "`first`、`last`"
)

# 结构指令只在 JSON 渲染里生效：文本/XML/HTML 走字符串插值，
# `$if/$switch/$set/$raw/$repeat` 只是普通键/普通字符串，会被**原样输出**。
# 每条指令说明都带上这句，避免用户切了格式后照着手册写、结果静默错值。
# ⚠️ 这句必须**逐条内联成字面量**：`frontend/scripts/function-library-snippet.test.mts`
#    用正则 + `readPyStrExpr` 读 description 字段后的字符串表达式，认
#    `("..." "...")` 隐式拼接，但**不认**常量相加 —— 抽常量会让这些条目被读成空串。
#    注释里也不要写出带引号的字段名原文：守卫按全文正则抓，会把注释也算一条。

_DIRECTIVE_ENTRIES: list[FunctionMeta] = [
    {
        "name": "$set", "category": "directive", "kind": "snippet",
        "signature": '"$set": {"变量名": "表达式"}', "signature_en": '"$set": {"<var name>": "expression"}',
        "description": (
            "**仅 JSON 模式**：XML / HTML / 文本格式不会解析本指令。"
            "声明局部变量，必须是对象的**第一个 key**；后续用 `${变量名}` 引用。"
        ),
        "description_en": "**JSON mode only**: XML / HTML / text formats do not interpret this directive." " Declares a local variable; it must be the **first key** of the object. Reference it later with `${variable_name}`.",
        "example": '{"$set": {"n": "${random_int(1, 5)}"}, "count": "${n}"}',
        "returns": "object",
    },
    {
        "name": "$if", "category": "directive", "kind": "snippet",
        "signature": '"$if": "条件表达式"', "signature_en": '"$if": "condition expression"',
        "description": (
            "**仅 JSON 模式**：XML / HTML / 文本格式不会解析本指令。" "条件判断请改用 `${条件 ? A : B}`。"
            "条件分支，值是**表达式本身**、不要再包 `${...}`。true 走 "
            "`$then`，false 走 `$else`；两者都没写时整个对象被移除。"
            "`$then` / `$else` **不能单独使用** —— `{\"$else\": {...}}` "
            "会被静默丢成 `{}`，不报错。"
        ),
        "description_en": "**JSON mode only**: XML / HTML / text formats do not interpret this directive." " For conditionals use `${condition ? A : B}` instead." "Conditional branch; the value is the **expression itself**, do not wrap it in `${...}` again. true goes to `$then`, false goes to `$else`; when neither is present, the whole object is removed. `$then` / `$else` **cannot be used on their own**: `{\"$else\": {...}}` is silently dropped to `{}` without an error.",
        "example": '{"$if": "request.headers[\'X-Vip\'] == \'true\'", "$then": {"tier": "vip"}, "$else": {"tier": "normal"}}',
        "returns": "object",
    },
    {
        "name": "$switch", "category": "directive", "kind": "snippet",
        "signature": '"$switch": [{"$if": ..., "$then": ...}, ..., {"$else": ...}]',
        "description": (
            "**仅 JSON 模式**：XML / HTML / 文本格式不会解析本指令。" "条件判断请改用 `${条件 ? A : B}`。"
            "多分支，从上到下取第一个命中的。值**必须是数组**；对象写法会被"
            "校验器拒（`switch_must_be_list`）。全不命中且无 `$else` 时整个"
            "对象被移除。"
        ),
        "description_en": "**JSON mode only**: XML / HTML / text formats do not interpret this directive." " For conditionals use `${condition ? A : B}` instead." "Multi-branch; takes the first match from top to bottom. The value **must be an array**; an object form is rejected by the validator (`switch_must_be_list`). When nothing matches and there is no `$else`, the whole object is removed.",
        "example": '{"$switch": [{"$if": "default(request.query.plan, \'\') == \'pro\'", "$then": {"limit": 100}}, {"$else": {"limit": 0}}]}',
        "returns": "object",
    },
    {
        "name": "$raw", "category": "directive", "kind": "snippet",
        "signature": '"$raw": <任意 JSON>', "signature_en": '"$raw": <any JSON>',
        "description": "**仅 JSON 模式**：XML / HTML / 文本格式不会解析本指令。" "原样输出、绕过模板渲染。优先级最高，写在对象任意位置都生效。", "description_en": "**JSON mode only**: XML / HTML / text formats do not interpret this directive." "Outputs the value as-is, bypassing template rendering. It has the highest precedence and takes effect wherever it appears in the object.",
        "example": '{"literal": {"$raw": "${not_rendered}"}}',
        "returns": "any",
    },
    {
        "name": "${repeat(n)}", "category": "directive", "kind": "snippet",
        "signature": '"${repeat(次数表达式)}"', "signature_en": '"${repeat(count expression)}"',
        "description": (
            "**仅 JSON 模式**：XML / HTML / 文本格式不会解析本指令。"
            "数组首元素是字符串 `\"${repeat(n)}\"` 标记，后面的元素是循环体"
            f"模板，按次数展开。上限 10000。{_LOOP_VARS}。"
        ),
        "description_en": "**JSON mode only**: XML / HTML / text formats do not interpret this directive." "The first array element is the string marker `\"${repeat(n)}\"`, and the following elements are the loop body template, expanded by the given count. Upper limit 10000. Variables available in the loop body: `index` (0-based), `index1` (1-based), `total`, `first`, `last`.",
        "example": '{"items": ["${repeat(3)}", {"i": "${index}"}]}',
        "returns": "list",
    },
    {
        "name": "${repeat(arr, as='x')}", "category": "directive", "kind": "snippet",
        "signature": "\"${repeat(数组表达式, as='变量名')}\"", "signature_en": "\"${repeat(array expression, as='var name')}\"",
        "description": (
            "**仅 JSON 模式**：XML / HTML / 文本格式不会解析本指令。"
            f"遍历数组展开循环体，`as` 指定当前元素的变量名。{_LOOP_VARS}。"
            "数组字段名与 dict 方法同名（`items` / `keys` / `values` / `get`）时"
            "点号写法同样可用（字段优先，2026-10-16 起）；key 含 `-` 或空格时"
            "才**必须**用下标 `request.json['rows']`。"
            "（本示例仍用下标：它是通用写法，两种都能跑。）"
        ),
        "description_en": "**JSON mode only**: XML / HTML / text formats do not interpret this directive." "Iterates over an array to expand the loop body; `as` names the variable for the current element. Variables available in the loop body: `index` (0-based), `index1` (1-based), `total`, `first`, `last`. When an array field name has the same name as a dict method (`items` / `keys` / `values` / `get`), dot notation works as well (fields take precedence, since 2026-10-16); only when a key contains `-` or a space is the subscript form **mandatory**, as in `request.json['rows']`. (This example still uses the subscript form: it is the general form, and both work.)",
        "example": '{"rows": ["${repeat(request.json[\'rows\'], as=\'it\')}", "${it.name}"]}',
        "returns": "list",
    },
    {
        "name": "${repeat(arr)}", "category": "directive", "kind": "snippet",
        "signature": '"${repeat(数组表达式)}"', "signature_en": '"${repeat(array expression)}"',
        "description": (
            "**仅 JSON 模式**：XML / HTML / 文本格式不会解析本指令。"
            f"遍历数组展开，但不给当前元素起名字，循环体里只能用 index "
            f"系列变量。需要元素本身请用 `as='x'`。{_LOOP_VARS}。"
        ),
        "description_en": "**JSON mode only**: XML / HTML / text formats do not interpret this directive." "Iterates over an array to expand it, without naming the current element; inside the loop body only the index-family variables are available. To use the element itself, use `as='x'`. Variables available in the loop body: `index` (0-based), `index1` (1-based), `total`, `first`, `last`.",
        "example": '{"rows": ["${repeat(request.json.rows)}", "${index1}"]}',
        "returns": "list",
    },
    {
        "name": "$${ 转义", "name_en": "$${ escape", "category": "directive", "kind": "snippet",
        "signature": '"$${原样文字}"', "signature_en": '"$${literal text}"',
        "description": "输出字面量 `${`，不触发渲染。", "description_en": "Outputs the literal `${` without triggering rendering.",
        "example": '{"literal": "$${not_a_placeholder}"}',
        "returns": "string",
    },
]


# 拼装 faker 条目：手写的内置函数在前，faker 的上游全量方法与方法语言写法在后。
# 生成放在模块加载时做一次（纯内存、无 IO），`list_functions` 每次调用只做浅拷贝。
_FUNCTIONS.extend(_CONTEXT_ENTRIES)
_FUNCTIONS.extend(_DIRECTIVE_ENTRIES)
_FUNCTIONS.extend(faker_method_entries())
_FUNCTIONS.extend(faker_locale_entries())


# 分类显示名（前端 tab 用）
# 中英双列：`label` 是中文原文、`label_en` 是英文。
# 这两个值是**页签标签**（函数库面板直接渲染），与系统设置同一条约定：
# 后端不做语言裁决，两列都给，`or` 回落中文；英文列缺失时界面退回中文，
# 比留一个空 tab 好。
_CATEGORY_LABELS: dict[str, tuple[str, str]] = {
    "random": ("随机", "Random"),
    "id": ("标识", "Identifiers"),
    "time": ("时间", "Time"),
    "encode": ("编解码", "Encoding"),
    "faker": ("Faker 假数据", "Faker data"),
    "faker_lang": ("假数据语言", "Faker languages"),
    "context": ("上下文变量", "Context variables"),
    "directive": ("控制指令", "Directives"),
    "http": ("HTTP 回调", "HTTP callbacks"),
    "utils": ("工具", "Utilities"),
}


_KIND_VALUES = ("expr", "snippet")


def list_functions(category: str | None = None) -> list[FunctionMeta]:
    """返回函数元数据列表。category 不为 None 时只返回该分类。

    出口断言 `kind` 值域：这是**唯一**能盖住 faker_doc 那 346 条的检查点
    （它们不走 `FunctionMeta` 的 Literal）。打错成 'snipet' 之类时，
    前端会静默按 expr 渲染并照给两个按钮 —— 宁可在后端这里炸。

    ⚠️ 只有**键存在时**才校验：387 条存量条目根本没有 `kind` 这个键，
    缺省按 expr 处理正是既定语义（387 条一视同仁地断言会当场炸掉）。
    """
    out = list(_FUNCTIONS) if category is None else [
        f for f in _FUNCTIONS if f.get("category") == category
    ]
    for f in out:
        if "kind" not in f:
            continue
        kind = f["kind"]
        assert kind in _KIND_VALUES, f"{f['name']} 的 kind={kind!r} 不在 {_KIND_VALUES} 内"
    return out


def list_categories() -> list[dict[str, str]]:
    """返回 [{key, label, label_en}, ...] 给前端 tab 渲染用。

    `label` 永远保留中文原文（AI 知识库按中文关键词匹配，见 ai_knowledge.py）；
    前端按当前语言取 `label` / `label_en`，缺 `label_en` 时回落中文。
    """
    return [
        {"key": k, "label": zh, "label_en": en or zh}
        for k, (zh, en) in _CATEGORY_LABELS.items()
    ]
