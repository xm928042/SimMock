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


class _FieldFirstDict(dict):
    """**字段优先**的字典：属性访问先取键，取不到才落到 dict 的方法。

    为什么（2026-10-16 实测）：字段名撞上 dict 方法时，`request.json.items`
    拿到的是**方法对象**而不是字段值——`${request.json.items}` 会渲染成
    `<built-in method items of dict object ...>`，而且**不报错**。

    这是模板面**一次未过的头号模式**：Deepseek/GLM 最近两轮 11 次里 **4 次**是它
    （撞名集合：items / keys / values / get / pop / popitem / update / copy /
    clear / setdefault / fromkeys）。

    **为什么在平台侧修而不是加提示词警告**：警告段做过 A/B，**重试率没有改善**
    （8% vs 9%）——模型在 8K 字符的提示词里读不住一条反直觉的规则。
    而这是**陷阱**不是**约束**：自然的写法（`.items`）静默给出错值，
    没有理由要求用户/模型绕开它。**让陷阱不可能发生，比反复提醒别踩更有效。**
    """

    def __getattribute__(self, name: str):
        if not name.startswith("_"):
            try:
                return dict.__getitem__(self, name)
            except KeyError:
                pass
        return dict.__getattribute__(self, name)


def field_first(value: Any) -> Any:
    """把 JSON 解析出来的结构**递归**转成 `_FieldFirstDict`。

    ⚠️ 必须递归：只转顶层的话，`request.json.user.items` 这种**嵌套**撞名
    照样拿到方法对象（2026-10-16 实测：顶层转了、内层没转，测试当场红）。
    """
    if isinstance(value, dict):
        return _FieldFirstDict({k: field_first(v) for k, v in value.items()})
    if isinstance(value, list):
        return [field_first(v) for v in value]
    return value


class _CaseInsensitiveHeaders(_FieldFirstDict):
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
        self.query = field_first(query)
        self.body = body or ""
        # request.json：失败时为 None，不抛异常
        self.json = None
        if body:
            try:
                self.json = field_first(json.loads(body))
            except Exception:
                self.json = None
        # body_json 是 request.json 的别名，写 ${request.body_json.user.id} 与
        # ${request.json.user.id} 等价——照顾从 Postman 等工具迁移来的直觉。
        self.body_json = self.json
        # request.form：表单解析（application/x-www-form-urlencoded）
        # body 是 str；解析失败则 {}
        self.form: dict[str, str] = _FieldFirstDict()
        if body and isinstance(body, str):
            try:
                # parse_qs 返回 {key: [values]}，简化为 {key: value} 取第一个
                parsed = parse_qs(body, keep_blank_values=True)
                self.form = _FieldFirstDict({k: v[0] for k, v in parsed.items()})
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

    vars：数据银行变量命名空间，**两个层级，不是一回事**：
      - "interface"：当前接口的变量（该接口的持久值 + 本次请求期捕获；mock 链路里
        按「本次覆盖上次」合并后传进来，不落库的那半是 fallback 与实时捕获）
      - "global"：项目级变量（数据银行落库，跨接口共享）
    模板里用 ${vars.interface.token} / ${vars.global.base_url} 引用。
    2026-10-13：原 "project" 命名空间已删除，不做别名，统一用 "global"。
    2026-10-14：原 "bank" 改名 "interface"——它现在同时承载「本次捕获」与
    「该接口的上次持久值」，名字与数据银行的 scope 字段一字不差（一词一义）。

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
    # 命名空间**必须**带 interface / global 两个子字典：模板里 ${vars.interface.x} /
    # ${vars.global.x} 要能在「一个变量都没有」时也解析成 Undefined（而不是在空
    # dict 上取属性炸出 CPython 原文 "'dict object' has no attribute 'interface'"）。
    # 三个调用方里只有 mock 那条显式初始化了 interface/global，其余两条
    # （template_tools 的实时预览、ai_assist 的模板校验）都不保证。
    #
    # ⚠️ interface 与 global 是**两个层级，不能合并**：interface 是当前接口的变量
    # （该接口的持久值 + 本次请求期捕获，合并只在接口级桶内做），global 是项目级
    # 落库变量（api_id IS NULL，跨接口共享）。2026-10-13 曾有「把捕获 merge 进
    # global」的改法，那会让接口级值污染项目级命名空间，已否决。
    #
    # 第三层键（interface/global 之外）**保留**：mock 之外的调用方（AI 模板校验
    # 传 sample_vars）可能已经塞了自定义命名空间，静默丢掉等于让它们的既有
    # 能力消失；保留也不会与 ${vars.别的} 冲突——那条写法今天就能用，行为不变。
    # vars 本身也可能是脏值（手改库 / 调用方传了非 dict）：dict(...) 会抛
    # ValueError，必须先挡一层，否则实时预览直接 500
    _vars = dict(vars) if isinstance(vars, dict) else {}
    for _ns in ("interface", "global"):
        _sub = _vars.get(_ns)
        # 非 dict 的脏值降级成 {}，免得在 .global 上取属性时炸出 500
        _vars[_ns] = dict(_sub) if isinstance(_sub, dict) else {}
    # 2026-10-13：原 project↔global 镜像逻辑已删——project 命名空间整体移除，
    # 不再有「调用方按老名字只传 project」这回事，留着只会 KeyError。
    ns["vars"] = _vars
    return ns
