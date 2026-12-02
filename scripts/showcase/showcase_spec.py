from pathlib import Path

LANGUAGES = ("zh", "en")
GIF_MAX_BYTES = 4 * 1024 * 1024
SHOT_MAX_BYTES = 500 * 1024
TOTAL_MAX_BYTES = 25 * 1024 * 1024
ASSET_ROOT = Path("docs/showcase/assets")

GIF_SCENES = {
    "zh": (
        {"key": "hero", "duration_s": 14,
         "caption_zh": "一个工作台，管完接口 / Stub / 模板 / 日志",
         "caption_en": "One workbench for APIs, stubs, templates and logs"},
        {"key": "template", "duration_s": 12,
         "caption_zh": "动态模板：$repeat / $if / 变量",
         "caption_en": "Dynamic templates: $repeat / $if / variables"},
        {"key": "try-log", "duration_s": 14,
         "caption_zh": "发一次请求，响应与日志即刻可查",
         "caption_en": "Send a request, inspect the response and log"},
        {"key": "databank", "duration_s": 12,
         "caption_zh": "数据银行：SQL 取数，变量复用",
         "caption_en": "Data bank: SQL queries and reusable variables"},
    ),
}
# 同一场景的中英字幕已在上面成对给出，en 直接复用同一份场景定义。
GIF_SCENES["en"] = GIF_SCENES["zh"]

SHOTS = {
    "zh": (
        {"key": "projects", "caption_zh": "项目列表", "caption_en": "Projects"},
        {"key": "api-stub", "caption_zh": "接口与多 Stub 匹配", "caption_en": "APIs and stub matching"},
        {"key": "template", "caption_zh": "响应模板与实时预览", "caption_en": "Response template and live preview"},
        {"key": "databank", "caption_zh": "数据银行与变量", "caption_en": "Data bank and variables"},
        {"key": "logs", "caption_zh": "调用日志", "caption_en": "Call logs"},
        {"key": "ai", "caption_zh": "AI 模板助手", "caption_en": "AI template assistant"},
    ),
}
SHOTS["en"] = SHOTS["zh"]

PROJECT_SPECS = {
    "zh": {
        "code": "showcase-zh-orders",
        "name": "订单中心",
        "description": "展示用示例项目：订单查询、多 Stub 匹配与动态模板",
        "faker_locale": "zh_CN",
        "dirs": {"basic": "基础接口", "business": "业务接口", "internal": "内部接口"},
        "apis": {
            "login": "登录", "health": "健康检查", "orders": "订单列表",
            "create_order": "创建订单", "order_detail": "订单详情", "delete_user": "删除用户",
        },
        "examples": {"default": "默认响应", "prod": "生产环境", "page2": "第二页"},
        "bank": {
            "datasource": "展示 SQLite",
            "sql_op": "查询订单",
            "http_op": "调用健康检查",
            "var_description": "展示环境名",
        },
    },
    "en": {
        "code": "showcase-en-orders",
        "name": "E-commerce Orders",
        "description": "Showcase project: order APIs, stub matching and dynamic templates",
        "faker_locale": "en",
        "dirs": {"basic": "Basic", "business": "Business", "internal": "Internal"},
        "apis": {
            "login": "Login", "health": "Health check", "orders": "List orders",
            "create_order": "Create order", "order_detail": "Order detail", "delete_user": "Delete user",
        },
        "examples": {"default": "Default response", "prod": "Production", "page2": "Page 2"},
        "bank": {
            "datasource": "Showcase SQLite",
            "sql_op": "Query orders",
            "http_op": "Call health check",
            "var_description": "Showcase environment name",
        },
    },
}


def scene_keys(lang: str) -> set[str]:
    return {s["key"] for s in GIF_SCENES[lang]}


def shot_keys(lang: str) -> set[str]:
    return {s["key"] for s in SHOTS[lang]}
