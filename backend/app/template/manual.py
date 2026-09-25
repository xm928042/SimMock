"""模板内置函数的元数据清单。

给前端"函数库面板 / 用户手册 / 函数试一试"提供描述信息。

元数据手工维护（不走反射），原因：
1. 函数签名里 Sequence[Any] 等类型不便直接渲染成前端友好的形式；
2. 想给每个函数附中文描述、示例、所属分类；
3. 反射会泄露内部参数名（min_value 这种），而对外文档用 min。
"""

from __future__ import annotations

from typing import TypedDict


class FunctionMeta(TypedDict, total=False):
    """单个函数描述。"""

    name: str
    category: str
    signature: str
    description: str
    example: str
    returns: str


# 顺序按"日常使用频度"排，而非字母序。
_FUNCTIONS: list[FunctionMeta] = [
    # ---------------- random ----------------
    {"name": "random_int", "category": "random", "signature": "random_int(min, max)", "description": "返回 [min, max] 闭区间的随机整数。", "example": "${random_int(1, 100)}", "returns": "int"},
    {"name": "random_float", "category": "random", "signature": "random_float(min, max, precision=2)", "description": "返回 [min, max] 区间的随机浮点数。", "example": "${random_float(0, 1, 4)}", "returns": "float"},
    {"name": "random_str", "category": "random", "signature": "random_str(length, charset='A-Za-z0-9')", "description": "生成随机字符串，可自定义字符集。", "example": "${random_str(8)}", "returns": "string"},
    {"name": "random_choice", "category": "random", "signature": "random_choice(items)", "description": "从列表中随机取一个元素。", "example": "${random_choice(['A','B','C'])}", "returns": "any"},
    {"name": "random_sample", "category": "random", "signature": "random_sample(items, n)", "description": "无重复随机抽取 n 个元素。", "example": "${random_sample([1,2,3,4,5], 3)}", "returns": "list"},
    {"name": "random_bool", "category": "random", "signature": "random_bool(true_prob=0.5)", "description": "按概率返回 true / false。", "example": "${random_bool(0.8)}", "returns": "bool"},
    {"name": "random_weighted", "category": "random", "signature": "random_weighted(items, weights)", "description": "按权重抽取一个元素。", "example": "${random_weighted(['vip','free'], [1, 9])}", "returns": "any"},
    # ---------------- id ----------------
    {"name": "uuid_v4", "category": "id", "signature": "uuid_v4()", "description": "生成 UUID v4 字符串。", "example": "${uuid_v4()}", "returns": "string"},
    {"name": "uuid_short", "category": "id", "signature": "uuid_short()", "description": "UUID v4 去横线，32 位字符串。", "example": "${uuid_short()}", "returns": "string"},
    {"name": "snowflake", "category": "id", "signature": "snowflake()", "description": "生成 64 位雪花 ID。", "example": "${snowflake()}", "returns": "int"},
    {"name": "incr", "category": "id", "signature": "incr(key='default')", "description": "进程内自增计数器，按 key 隔离。", "example": "${incr('order')}", "returns": "int"},
    # ---------------- time ----------------
    {"name": "now", "category": "time", "signature": "now()", "description": "返回当前 UTC 时间（datetime）。", "example": "${now()}", "returns": "datetime"},
    {"name": "now_ms", "category": "time", "signature": "now_ms()", "description": "当前 Unix 毫秒时间戳。", "example": "${now_ms()}", "returns": "int"},
    {"name": "now_iso", "category": "time", "signature": "now_iso()", "description": "ISO-8601 当前 UTC 时间字符串。", "example": "${now_iso()}", "returns": "string"},
    {"name": "date_format", "category": "time", "signature": "date_format(value, fmt='%Y-%m-%d %H:%M:%S')", "description": "把时间格式化为字符串。", "example": "${date_format(now(), '%Y/%m/%d')}", "returns": "string"},
    {"name": "date_parse", "category": "time", "signature": "date_parse(text, fmt='%Y-%m-%d %H:%M:%S')", "description": "把字符串解析为 datetime。", "example": "${date_parse('2026-01-01', '%Y-%m-%d')}", "returns": "datetime"},
    {"name": "date_add", "category": "time", "signature": "date_add(value, days=0, hours=0, minutes=0, seconds=0)", "description": "在时间上加减秒/分/时/天。", "example": "${date_add(now(), days=7)}", "returns": "datetime"},
    # ---------------- encode ----------------
    {"name": "md5", "category": "encode", "signature": "md5(value)", "description": "MD5 摘要 (hex)。", "example": "${md5('hello')}", "returns": "string"},
    {"name": "sha1", "category": "encode", "signature": "sha1(value)", "description": "SHA1 摘要 (hex)。", "example": "${sha1('hello')}", "returns": "string"},
    {"name": "sha256", "category": "encode", "signature": "sha256(value)", "description": "SHA256 摘要 (hex)。", "example": "${sha256('hello')}", "returns": "string"},
    {"name": "base64_encode", "category": "encode", "signature": "base64_encode(value)", "description": "Base64 编码。", "example": "${base64_encode('hello')}", "returns": "string"},
    {"name": "base64_decode", "category": "encode", "signature": "base64_decode(text)", "description": "Base64 解码。", "example": "${base64_decode('aGVsbG8=')}", "returns": "string"},
    {"name": "url_encode", "category": "encode", "signature": "url_encode(value)", "description": "URL 编码。", "example": "${url_encode('a b')}", "returns": "string"},
    {"name": "url_decode", "category": "encode", "signature": "url_decode(text)", "description": "URL 解码。", "example": "${url_decode('a%20b')}", "returns": "string"},
    {"name": "hex_encode", "category": "encode", "signature": "hex_encode(value)", "description": "十六进制编码。", "example": "${hex_encode('hello')}", "returns": "string"},
    {"name": "hex_decode", "category": "encode", "signature": "hex_decode(text)", "description": "十六进制解码。", "example": "${hex_decode('68656c6c6f')}", "returns": "string"},
    {"name": "jwt_encode", "category": "encode", "signature": "jwt_encode(payload, secret, algorithm='HS256')", "description": "生成 JWT。", "example": "${jwt_encode({'sub':1}, 'k')}", "returns": "string"},
    {"name": "jwt_decode", "category": "encode", "signature": "jwt_decode(token, secret, algorithm='HS256')", "description": "解析 JWT，失败抛错。", "example": "${jwt_decode(token, 'k')}", "returns": "dict"},
    # ---------------- faker ----------------
    {"name": "faker.name", "category": "faker", "signature": "faker.name()", "description": "随机姓名（中文）。", "example": "${faker.name()}", "returns": "string"},
    {"name": "faker.phone_number", "category": "faker", "signature": "faker.phone_number()", "description": "随机手机号。", "example": "${faker.phone_number()}", "returns": "string"},
    {"name": "faker.email", "category": "faker", "signature": "faker.email()", "description": "随机邮箱。", "example": "${faker.email()}", "returns": "string"},
    {"name": "faker.address", "category": "faker", "signature": "faker.address()", "description": "随机详细地址（中文）。", "example": "${faker.address()}", "returns": "string"},
    {"name": "faker.id_card", "category": "faker", "signature": "faker.id_card()", "description": "随机身份证号。", "example": "${faker.id_card()}", "returns": "string"},
    {"name": "faker.company", "category": "faker", "signature": "faker.company()", "description": "随机公司名。", "example": "${faker.company()}", "returns": "string"},
    {"name": "faker.text", "category": "faker", "signature": "faker.text(max_nb_chars=200)", "description": "随机文本段落。", "example": "${faker.text(50)}", "returns": "string"},
    # ---------------- http ----------------
    {"name": "http_get", "category": "http", "signature": "http_get(url, headers=None, params=None, timeout=3)", "description": "GET 请求，返回 {status, headers, text, json}。SSRF 黑名单已生效，内网回调需系统设置白名单放行。", "example": "${http_get('https://example.com')}", "returns": "dict"},
    {"name": "http_post", "category": "http", "signature": "http_post(url, headers=None, json=None, data=None, timeout=3)", "description": "POST 请求。", "example": "${http_post('https://example.com', json={'a':1})}", "returns": "dict"},
    {"name": "http_request", "category": "http", "signature": "http_request(method, url, ...)", "description": "通用 HTTP 请求。", "example": "${http_request('PUT', 'https://example.com')}", "returns": "dict"},
    # ---------------- utils ----------------
    {"name": "json_dumps", "category": "utils", "signature": "json_dumps(obj, ensure_ascii=False)", "description": "对象序列化为 JSON 字符串。", "example": "${json_dumps({'a':1})}", "returns": "string"},
    {"name": "json_parse", "category": "utils", "signature": "json_parse(text)", "description": "JSON 字符串反序列化为对象。", "example": "${json_parse(request.body)}", "returns": "any"},
    {"name": "default", "category": "utils", "signature": "default(value, fallback)", "description": "value 为 None/空时返回 fallback。", "example": "${default(request.query.x, 'N/A')}", "returns": "any"},
    {"name": "len", "category": "utils", "signature": "len(x)", "description": "返回长度（字符串/列表/字典）。", "example": "${len([1,2,3])}", "returns": "int"},
    {"name": "range", "category": "utils", "signature": "range(start, stop, step=1)", "description": "整数序列。", "example": "${range(1, 5)}", "returns": "list"},
    {"name": "sum", "category": "utils", "signature": "sum(iterable)", "description": "求和。", "example": "${sum([1,2,3])}", "returns": "number"},
    {"name": "max", "category": "utils", "signature": "max(iterable)", "description": "求最大值。", "example": "${max([3,1,2])}", "returns": "any"},
    {"name": "min", "category": "utils", "signature": "min(iterable)", "description": "求最小值。", "example": "${min([3,1,2])}", "returns": "any"},
]


# 分类显示名（前端 tab 用）
_CATEGORY_LABELS: dict[str, str] = {
    "random": "随机",
    "id": "标识",
    "time": "时间",
    "encode": "编解码",
    "faker": "Faker 假数据",
    "http": "HTTP 回调",
    "utils": "工具",
}


def list_functions(category: str | None = None) -> list[FunctionMeta]:
    """返回函数元数据列表。category 不为 None 时只返回该分类。"""
    if category is None:
        return list(_FUNCTIONS)
    return [f for f in _FUNCTIONS if f.get("category") == category]


def list_categories() -> list[dict[str, str]]:
    """返回 [{key, label}, ...] 给前端 tab 渲染用。"""
    return [
        {"key": k, "label": v}
        for k, v in _CATEGORY_LABELS.items()
    ]
