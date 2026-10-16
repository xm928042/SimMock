"""内置函数库。

所有函数在 build_default_context() 时注入到模板上下文。
按分类拆文件，便于阅读与测试：

- random_fns  随机数 / 抽样 / 加权
- id_fns      uuid / 自增 / snowflake
- time_fns    当前时间 / 解析格式化
- encode_fns  哈希 / base64 / url / jwt
- faker_fns   人名 / 地址 / 身份证 等中文 fake
- http_fns    http_get / post / request（带白/黑名单）
- utils_fns   json / len / range / sum / default
"""

from app.template.functions import (
    encode_fns,
    faker_fns,
    id_fns,
    random_fns,
    time_fns,
    utils_fns,
)


def build_function_namespace(locale: str | None = None) -> dict[str, object]:
    """构造完整的内置函数命名空间字典。

    业务侧：把它合并到 ctx 后传给 render_text / render_json。

    `locale` 是项目的假数据语言（`projects.faker_locale`），决定 `${faker.*}`
    用哪种语言。**默认 None → zh_CN**：漏传时行为等同改动前，存量调用方
    （测试、无参构造）不会因此报错。
    """
    ns: dict[str, object] = {}
    ns.update(random_fns.export())
    ns.update(id_fns.export())
    ns.update(time_fns.export())
    ns.update(encode_fns.export())
    ns.update(utils_fns.export())
    ns["faker"] = faker_fns.faker_namespace(locale)
    # 语言标记（含历史写法 `${faker_en}`）由 marked_namespaces() 统一注册。
    #
    # ⚠️ 这里曾额外写过一行 `ns["faker_en"] = faker_fns.faker_en_namespace()`，
    # 紧接着就被下面这行 update **静默覆盖**（marked_namespaces() 里也有 faker_en）：
    # 今天两者是同一个单例所以没有可见后果，但**改那一行完全无效、不报错** ——
    # 将来谁想调整 `${faker_en}` 的语义，改动会静默丢弃（2026-10-16 实测）。
    # 与 faker `_HIDDEN` / `BLOCKED` 那次后门同族：都是"两份名单重叠"。
    # `tests/test_template_functions.py::test_function_namespace_has_no_silent_key_collisions`
    # 用机械对账钉住这件事。
    ns.update(faker_fns.marked_namespaces())
    # http_fns 单独注册：依赖 httpx，可能在测试中需要 mock
    from app.template.functions import http_fns
    ns.update(http_fns.export())
    return ns
