"""模板上下文构造。

从 mock 请求 (method/path/headers/query/body) + 路径参数 path_params 出发，
生成一个完整的 Jinja2 求值上下文：

{
  "request": {...},
  "path": {...},
  "random_int": <fn>, ...
}
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

from app.template.functions import build_function_namespace


class _CaseInsensitiveHeaders(dict):
    """模拟"大小写不敏感访问"的 headers dict。

    存的时候 key 全转小写；用户通过 .get(...) / [k] 访问时也会自动小写化。
    这样 ${request.headers['X-User-Id']} 与 ${request.headers['x-user-id']}
    都能命中。
    """

    def __init__(self, data: dict[str, Any] | None = None):
        super().__init__()
        if data:
            for k, v in data.items():
                self[str(k).lower()] = v

    def __getitem__(self, key: str) -> Any:
        return super().__getitem__(str(key).lower())

    def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]
        return super().get(str(key).lower(), default)


class _RequestNs:
    """请求命名空间对象，提供属性式访问。"""

    def __init__(
        self,
        method: str,
        path: str,
        headers: dict[str, Any],
        query: dict[str, Any],
        body: str | None,
        client_ip: str | None,
    ):
        self.method = method
        self.path = path
        self.client_ip = client_ip
        self.headers = _CaseInsensitiveHeaders(headers)
        self.query = dict(query)
        self.body = body or ""
        # request.json：失败时为 None，不抛异常
        self.json = None
        if body:
            try:
                self.json = json.loads(body)
            except Exception:
                self.json = None
        # body_json 是 request.json 的别名，写 ${request.body_json.user.id} 与
        # ${request.json.user.id} 等价——照顾从 Postman 等工具迁移来的直觉。
        self.body_json = self.json
        # request.form：表单解析（application/x-www-form-urlencoded）
        # body 是 str；解析失败则 {}
        self.form: dict[str, str] = {}
        if body and isinstance(body, str):
            try:
                # parse_qs 返回 {key: [values]}，简化为 {key: value} 取第一个
                parsed = parse_qs(body, keep_blank_values=True)
                self.form = {k: v[0] for k, v in parsed.items()}
            except Exception:
                self.form = {}


def build_default_context(
    *,
    method: str = "GET",
    path: str = "/",
    headers: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
    body: str | None = None,
    path_params: dict[str, Any] | None = None,
    client_ip: str | None = None,
    vars: dict[str, Any] | None = None,
    faker_locale: str | None = None,
) -> dict[str, Any]:
    """构造一个标准模板上下文。

    业务侧调用：
        ctx = build_default_context(method='GET', path='/x', ...)
        render_text(template, ctx)

    vars：数据银行变量命名空间 {"bank": {...捕获...}, "project": {...手动...},
    "global": 与 project 同一份（2026-10-12 迁移后的规范名）}，
    模板里用 ${vars.bank.token} / ${vars.global.base_url} 引用；
    ${vars.project.*} 是 deprecated 别名，与 global 等价，继续可用。

    faker_locale：项目的假数据语言（`projects.faker_locale`），决定
    `${faker.*}` 用哪种语言生成姓名/地址等。**留空则用默认 zh_CN** ——
    这不是「忘了传」也能过的参数：mock 运行时一定会传，传不到只有测试会碰到。
    """
    ns = build_function_namespace(faker_locale)
    ns["request"] = _RequestNs(
        method=method,
        path=path,
        headers=headers or {},
        query=query or {},
        body=body,
        client_ip=client_ip,
    )
    ns["path"] = dict(path_params or {})
    # 兼容别名：手册与 system prompt 教的命名是 path_params.id，
    # 早期实现挂的是 path.{...}——两者并存，消除"教了却 unde fine d"平台缺陷
    # （2026-08-31 基准评测在 DS 上照出：multidim-03 脚本实话实说写了脚本教的
    # path_params.x，引擎却没有这个变量）
    ns["path_params"] = dict(path_params or {})
    # 命名空间**必须**带 bank / project / global 三个子字典：模板里
    # ${vars.bank.x} / ${vars.global.x} 要能在「一个变量都没有」时也解析成
    # Undefined（而不是在空 dict 上取属性炸出 CPython 原文 "'dict object' has
    # no attribute 'bank'"）。三个调用方里只有 mock 那条显式初始化了
    # bank/project/global，其余两条（template_tools 的实时预览、ai_assist 的
    # 模板校验）都不保证。
    #
    # global 与 project 同源（2026-10-12 迁移：global 是规范名，project 是
    # deprecated 别名）。调用方通常只按老名字传 project，所以任一侧非空、另一侧
    # 缺失时补一份拷贝——否则实时预览 / AI 校验里 ${vars.global.x} 取不到值，
    # 那正是本次迁移要修的 bug。只补空侧，绝不覆盖任一侧已有的非空值。
    # ⚠️ 这条镜像**不替代** mock 链路逐点同步：它只补空侧，而 mock 写回后重载时
    # global 持的是旧的非空 dict，镜像不触发。所以 routers/mock.py 的每处装载/
    # 重载都必须走 _set_global_vars（已实测：只更 project 不更 global 时，
    # ${vars.global.新写回变量} 报 undefined_variable，而 project 名正常）。
    #
    # 第三层键（bank/project/global 之外）**保留**：mock 之外的调用方（AI 模板校验
    # 传 sample_vars）可能已经塞了自定义命名空间，静默丢掉等于让它们的既有
    # 能力消失；保留也不会与 ${vars.别的} 冲突——那条写法今天就能用，行为不变。
    # vars 本身也可能是脏值（手改库 / 调用方传了非 dict）：dict(...) 会抛
    # ValueError，必须先挡一层，否则实时预览直接 500
    _vars = dict(vars) if isinstance(vars, dict) else {}
    for _ns in ("bank", "project", "global"):
        _sub = _vars.get(_ns)
        # 非 dict 的脏值降级成 {}，免得在 .bank 上取属性时炸出 500
        _vars[_ns] = dict(_sub) if isinstance(_sub, dict) else {}
    if _vars["project"] and not _vars["global"]:
        _vars["global"] = dict(_vars["project"])
    elif _vars["global"] and not _vars["project"]:
        _vars["project"] = dict(_vars["global"])
    ns["vars"] = _vars
    return ns
