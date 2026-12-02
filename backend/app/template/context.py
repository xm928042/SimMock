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

from jinja2 import StrictUndefined

from app.template.functions import build_function_namespace


def _http_text(value: Any) -> str:
    """把一个值渲染成**真实 HTTP 里会出现的那种字符串**。

    ⚠️ bool 必须用小写 `true` / `false`：浏览器（`String(true)`）与查询串里
    实际传的就是小写，用 Python 的 `True` 会让 `${request.query.flag == 'true'}`
    因大小写不一致而判错 —— 而"预览能过、真跑错"正是要消灭的那类不一致。
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value)


def normalize_http_params(
    params: dict[str, Any] | None, *, none_as_empty: bool = True
) -> dict[str, Any]:
    """把 `query` / `path_params` / `headers` 归一化成**真实 HTTP 语义**：值恒为字符串。

        ## 为什么必须归一化

        三条调用链的类型不一致：真跑走 `routers/mock.py::_query_dict` 与 URL 匹配
        （值**恒为 str**），而实时预览 / AI 模板校验走 `_RequestCtx`（前端 JSON，
        值可以是 bool / int / list）。于是**同一个模板**：

            ${request.query.flag == 'true'} 真跑 'true' 预览 'false'
            ${path.id == '42'} 真跑 'true' 预览 'false'
            ${request.headers['X-Flag']=='true'} 真跑 'true' 预览 'false'

        这是最坏的一类不一致：用户照着预览把模板写好、上线就错，而预览那一侧
        给的是**自信的错答案**（不是报错）。在 `build_default_context` 这一个入口
        归一化，三条链自动一致。

        ⚠️ 方向是「**预览向真跑对齐**」，不是反过来：真跑的值来自真实 HTTP 请求，
        它就是事实；预览的宽松类型只是前端 JSON 的副产品。
    """
    # ⚠️ `none_as_empty` 必须按**来源**区分：
    # `query` / `headers` 里没有"值为 None"这种形态（HTTP 里它们恒为字符串），
    # 把 None 归成空串是安全的；但 `path_params` 的取值域是 **`str | None`** ——
    # `mock_router._match_regex` 用 `m.groupdict()`，**可选组不参与匹配时就是 None**。
    # 对它归成空串会把真跑的输出从 `null` 改成 `''`（`|length` 从报错变成 `0`），
    # 等于用"统一类型"改坏了事实。
    out: dict[str, Any] = {}
    for k, v in (params or {}).items():
        if isinstance(v, (list, tuple)):
            # HTTP 里 `?k=a&k=b` 的语义是同名取**最后一个**
            # （与 `_query_dict` 的 `request.query_params.items()` 一致）
            v = v[-1] if v else ""
        if v is None and not none_as_empty:
            out[str(k)] = None
            continue
        out[str(k)] = _http_text(v)
    return out


class _CaseInsensitiveHeaders(dict):
    """大小写不敏感的 headers 容器。

        存的时候 key 全转小写；用户通过 `[k]` / `.get(...)` 访问时也会自动小写化。
        于是 `${request.headers['X-User-Id']}` 与 `${request.headers['x-user-id']}`
        都能命中。

        **这里不再需要"字段优先"**。属性访问的字段优先已改由沙箱求值层
        统一处理（`sandbox.py::MockSandboxedEnvironment.getattr` / `getitem`），
        容器本身回归普通 dict——不再违反 dict 契约，`json.dumps` / `copy.deepcopy`
        需要的 `.items()` 照常可调用。
    """

    def __init__(self, data: dict[str, Any] | None = None):
        super().__init__()
        if data:
            # 值也归一化成真实 HTTP 语义（HTTP 头值**恒为字符串**）—— 与
            # query / path_params 同一个理由、同一个函数，见 `normalize_http_params`。
            # 漏掉 headers 的话三条链在这里照样分歧：实测
            # `${request.headers['X-Flag'] == 'true'}` 真跑 'true'、预览 'false'。
            for k, v in normalize_http_params(data).items():
                self[str(k).lower()] = v

    def __getitem__(self, key: str) -> Any:
        return super().__getitem__(str(key).lower())

    def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]
        return super().get(str(key).lower(), default)

    def __contains__(self, key: object) -> bool:
        return super().__contains__(str(key).lower())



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
        self.query = normalize_http_params(query)
        self.body = body or ""
        # request.json：失败时为 None，不抛异常
        #
        # ⚠️ `json` 为 None 有**三种**原因，文案必须能区分：
        #   body 为空串 / body 不是合法 JSON / body **就是合法的 JSON 字面量 `null`**
        # 第三种下请求体完全合法，"请确认请求体形态"是在说谎。原因存进下划线属性
        # （沙箱拦下划线名，所以它不会变成模板可见的面）。
        self.json = None
        self._json_state = "empty"
        if body:
            try:
                self.json = json.loads(body)
                self._json_state = "ok" if self.json is not None else "null_literal"
            except Exception:
                self.json = None
                self._json_state = "parse_error"
        # body_json 是 request.json 的别名，写 ${request.body_json.user.id} 与
        # ${request.json.user.id} 等价——照顾从 Postman 等工具迁移来的直觉。
        self.body_json = self.json
        # request.form：表单解析（application/x-www-form-urlencoded）
        # body 是 str；解析失败则 {}
        self.form: dict[str, str] = {}
        if body and isinstance(body, str):
            try:
                # parse_qs 返回 {key: [values]}，简化为 {key: value}。
                #
                # ⚠️ 重复 key 取**最后一个**：原来取 `v[0]`（第一个），
                # 而另外两处都取最后一个 —— 手册 §7.4 明写"重复 key 取最后一个"、
                # `mock_router.py` 的匹配路径也是最后一个、`_query_dict` 的
                # "与表单 body 解析保持一致"更是直接断言了这条。
                # 三处声称一致、实际只有 `${request.form.x}` 不一致 —— 是它错了。
                parsed = parse_qs(body, keep_blank_values=True)
                self.form = {k: v[-1] for k, v in parsed.items()}
            except Exception:
                self.form = {}


class _ChainUndefined(StrictUndefined):
    """可链式访问的 Undefined。

        ## 为什么需要它

        上游快照缺失（A 没调过 / 超过 30 分钟 TTL / 带了别的 session）时，
        模板里常见的写法是：

            ${default(upstream.api[12].body.order_id, 'N/A')}
            ${upstream.api[12].body.order_id | default('N/A')}

        如果用普通 `StrictUndefined`，`upstream.api[12]` 先返回 Undefined，
        再取 `.body` 那一步就**立刻抛** —— `default()` 根本轮不到，用户被迫写成
        `${default(upstream.api[12], {}).body...}` 这种反直觉形态。

        本类让"取属性/取下标"在 Undefined 上继续返回自己（与 Jinja 的
        `ChainableUndefined` 同思路），于是链式访问能一路走到 `default()`；
        而**一旦被当值使用**（渲染、比较、判真、str()），父类 `StrictUndefined`
        仍然大声报错 —— 不会把缺失值静默渲染成空串。

        ⚠️ 只用于 upstream 命名空间内部，不要替换全局 Undefined 类：那会把
        `${request.json.zzz}` 这类拼写错误也变成"可链式"，掩盖真实缺陷。
    """

    __slots__ = ()

    def __repr__(self) -> str:
        """`__repr__` 也必须抛。

                `str()` 一个**容器**用的是元素的 `repr`：`${[upstream.api[99].body.x]|string}`
                在只继承 `StrictUndefined` 时会渲染出 `"[Undefined]"` —— 未定义值以
                "看起来像数据"的形态静默写进响应体，且绕过 `eval_expression` 的
                `isinstance(result, Undefined)` 检查。这正是 sandbox._LoudUndefined
                当初存在的理由，本类不能把它绕回去。
        """
        self._fail_with_undefined_error()

    def __getattr__(self, name: str) -> Any:
        # `jinja_*` 探测名必须抛 AttributeError（沙箱的 pass_arg 探测依赖它，
        # 见 sandbox._MissingKey 的同类处理），不能返回自身。
        if name.startswith("jinja_"):
            raise AttributeError(name)
        return self

    def __getitem__(self, key: Any) -> Any:
        return self


class _UpstreamMap(dict):
    """`upstream.api` / `upstream.example` 的 id → 快照映射。

    缺失 id 返回 `_ChainUndefined`（而不是抛 KeyError）：沙箱对 Mapping 缺键
    会包成 `_MissingKey`（不可链式），那样 `.body.x` 在第二跳就炸，`default()`
    兜不住。键同时兼容 int 与 str（渲染子进程走 pickle 保 int；但调用方/
    测试可能给 JSON 形态的 str key）。
    """

    def __getitem__(self, key: Any) -> Any:
        try:
            return dict.__getitem__(self, key)
        except KeyError:
            pass
        try:
            return dict.__getitem__(self, int(key))
        except (KeyError, TypeError, ValueError):
            return _ChainUndefined(name=f"upstream[{key!r}]")


def _build_upstream(raw: dict[str, Any] | None) -> dict[str, Any]:
    """把普通 dict 包成模板可用的 upstream 命名空间（缺失 id 可 default 兜底）。

    raw 形态（见 services/upstream_snapshots.load_snapshots）：
        {"api": {12: {"status": 200, "body": {...}, ...}}, "example": {9: {...}}}
    脏值一律降级为空映射：这是渲染上下文，任何形态问题都不能把请求打成 500。
    """
    data = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {}
    for kind in ("api", "example"):
        sub = data.get(kind)
        out[kind] = _UpstreamMap(sub) if isinstance(sub, dict) else _UpstreamMap()
    return out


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
    upstream: dict[str, Any] | None = None,
    strict_http_effects: bool = False,
) -> dict[str, Any]:
    """构造一个标准模板上下文。

        业务侧调用：
            ctx = build_default_context(method='GET', path='/x', ...)
            render_text(template, ctx)

        vars：数据银行变量命名空间，**两个层级，不是一回事**：
          "interface"：当前接口的变量（该接口的持久值 + 本次请求期捕获；mock 链路里
            按「本次覆盖上次」合并后传进来，不落库的那半是 fallback 与实时捕获）
          "global"：项目级变量（数据银行落库，跨接口共享）
        模板里用 ${vars.interface.token} / ${vars.global.base_url} 引用。
        原 "project" 命名空间已删除，不做别名，统一用 "global"。
        原 "bank" 改名 "interface"——它现在同时承载「本次捕获」与
        「该接口的上次持久值」，名字与数据银行的 scope 字段一字不差（一词一义）。

        faker_locale：项目的假数据语言（`projects.faker_locale`），决定
        `${faker.*}` 用哪种语言生成姓名/地址等。**留空则用默认 zh_CN**
        这不是「忘了传」也能过的参数：mock 运行时一定会传，传不到只有测试会碰到。

        upstream：上游响应快照命名空间，形态见
        `services/upstream_snapshots.load_snapshots`。模板里用
        `${upstream.api[12].body.xxx}` / `${upstream.example[9].body.xxx}` 引用。
        **缺失 id 是可链式 Undefined**（`default()` 能兜底），不是空 dict
        这是"B 这次不依赖 A"能优雅走 `$else` 的前提。所有调用方都**不传**时，
        命名空间仍存在（空映射），模板不会报 "upstream is undefined"。

        strict_http_effects：上下文属性，不是 `render_text` 的临时
        kwarg —— 这样它能穿过 `render_isolated` 的 spawn 边界。开启后只改变
        `http_try` 失败的行为（抛 `TemplateEffectError`），其余 http_* 契约不变。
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
    # path_params 的 None 必须保留（见 normalize_http_params 的 none_as_empty 说明）
    ns["path"] = normalize_http_params(path_params, none_as_empty=False)
    # 兼容别名：手册与 system prompt 教的命名是 path_params.id，
    # 早期实现挂的是 path.{...}——两者并存，消除"教了却 unde fine d"平台缺陷
    # （基准评测在 DS 上照出：multidim-03 脚本实话实说写了脚本教的
    # path_params.x，引擎却没有这个变量）
    ns["path_params"] = normalize_http_params(path_params, none_as_empty=False)
    # 命名空间**必须**带 interface / global 两个子字典：模板里 ${vars.interface.x} /
    # ${vars.global.x} 要能在「一个变量都没有」时也解析成 Undefined（而不是在空
    # dict 上取属性炸出 CPython 原文 "'dict object' has no attribute 'interface'"）。
    # 三个调用方里只有 mock 那条显式初始化了 interface/global，其余两条
    # （template_tools 的实时预览、ai_assist 的模板校验）都不保证。
    #
    # ⚠️ interface 与 global 是**两个层级，不能合并**：interface 是当前接口的变量
    # （该接口的持久值 + 本次请求期捕获，合并只在接口级桶内做），global 是项目级
    # 落库变量（api_id IS NULL，跨接口共享）。曾有「把捕获 merge 进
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
    # 原 project↔global 镜像逻辑已删——project 命名空间整体移除，
    # 不再有「调用方按老名字只传 project」这回事，留着只会 KeyError。
    ns["vars"] = _vars
    # 上游响应引用（0053）：命名空间**恒存在**（空映射也要有），否则模板里
    # `${upstream.api[1].body.x}` 会先在 "upstream" 这一层报未定义，用户没法
    # 用 default() 兜底；语义见 _UpstreamMap / _ChainUndefined。
    ns["upstream"] = _build_upstream(upstream)
    if strict_http_effects:
        # 在**上下文构造处**消费标志，不依赖某个渲染入口的 kwarg。
        from app.template.functions.http_fns import wrap_strict_http_effects

        ns = wrap_strict_http_effects(ns)
    return ns
