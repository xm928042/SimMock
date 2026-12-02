"""模板里「字段名优先于 Python 对象的方法」。

## 这个陷阱是什么

`${request.json.items}` 在请求体真有 `items` 字段时，曾渲染成
`<built-in method items of dict object>`——**静默给错值、不报错**。
2026-10-16 实测：这是模板面一次未过的头号模式（Deepseek/GLM 两轮 11 次里 4 次），
撞名集合 = dict 的全部公开方法名。

## 判据为什么必须落在**渲染层**

第一版修法把"字段优先"做在 Python 对象上（`context.py` 的
`_FieldFirstDict.__getattribute__`）。它**违反 dict 契约**，于是 CPython 的 json
C 编码器（内部走 `PyMapping_Items` → `d.items()`）一碰含 `items` 键的对象就炸：
`${request.json}` 整包回显、`${json_dumps(request.json)}`、`copy.deepcopy`
全部从"正常"变成**裸 `TypeError`**——而 mock 路由只 catch `TemplateRenderError`，
异常逃出请求处理函数，响应退化成 internal_error 通用体且不写调用日志。

**"字段优先"是模板语言的语义，不是 Python 对象的语义**。所以：
- 判据在渲染层（`${a.items}` 要拿到字段值）
- Python 侧 `d.items` 仍必须是方法（下面有断言钉住，防止有人再把语义塞回对象层）
- 序列化/回显必须继续可用（下面有专门的回归守卫）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.template.context import build_default_context  # noqa: E402
from app.template.engine import render_text  # noqa: E402
from app.template.json_ast import render_json  # noqa: E402
from app.template.errors import TemplateRenderError  # noqa: E402

#: dict 的全部公开方法名——用户字段名撞上它们的集合
DICT_METHODS = [
    "items", "keys", "values", "get", "pop", "popitem",
    "update", "copy", "clear", "setdefault", "fromkeys",
]


def render(template: str, **kw) -> str:
    return render_text(template, build_default_context(**kw))


def ctx_all_collide() -> dict:
    """每个命名空间都塞一份撞名字典，值形如 `NS:key`。"""
    collide = {m: f"X:{m}" for m in DICT_METHODS}
    return dict(
        method="POST",
        path="/x",
        headers=dict(collide),
        query=dict(collide),
        body=json.dumps(collide),
        path_params=dict(collide),
        vars={"interface": dict(collide), "global": dict(collide)},
    )


@pytest.mark.parametrize("method", DICT_METHODS)
@pytest.mark.parametrize(
    "ns",
    [
        "request.json",
        "request.body_json",
        "request.query",
        "request.headers",
        "path",
        "path_params",
        "vars.interface",
        "vars.global",
    ],
)
def test_field_wins_over_dict_method_in_every_namespace(ns: str, method: str) -> None:
    """键存在时，`${ns.method}` 必须拿到字段值——8 个命名空间 × 11 个方法名。

    修复只覆盖 `request.*` 的那一版在这张矩阵上会红 55 格（`path` / `path_params` /
    `vars.interface` / `vars.global` 全是裸 dict）。
    """
    assert render("${%s.%s}" % (ns, method), **ctx_all_collide()) == f"X:{method}"


@pytest.mark.parametrize("method", DICT_METHODS)
def test_subscript_form_agrees_with_dot_form(method: str) -> None:
    """`${ns['items']}` 与 `${ns.items}` 必须同值。

    ⚠️ 只覆盖 `getattr` 是不够的：Jinja 的 `getitem` 在 `obj[arg]` 抛 LookupError 后
    回退用的是**内建 getattr**，不走本类的 `getattr` 钩子——实测 18 条下标语料漏网。

    ⚠️⚠️ 但**光测"键存在"是空转的**：键存在时 `obj[arg]` 本来就取到值，
    把 `getitem` 钩子整个删掉这条照样绿（2026-10-16 守卫质量审计实测 11 passed）。
    真正依赖钩子的是**缺键**的下标 —— 见下面那条 `missing` 断言。
    """
    assert render("${path['%s']}" % method, **ctx_all_collide()) == f"X:{method}"
    # 缺键：没有钩子的话 Jinja 会回退到内建 getattr → 拿到方法对象而不是 Undefined
    with pytest.raises(TemplateRenderError) as ei:
        render("${path['%s']}" % method, **_absent_ctx("path"))
    assert ei.value.code == "undefined_variable"


def test_nested_and_list_element_collisions() -> None:
    """嵌套一层 / 列表元素里撞名，同样要拿到字段值。"""
    body = json.dumps({"user": {"items": "N:u"}, "rows": [{"items": "N:r0"}]})
    kw = dict(method="POST", path="/x", headers={}, query={}, body=body)
    assert render("${request.json.user.items}", **kw) == "N:u"
    assert render("${request.json.rows[0].items}", **kw) == "N:r0"
    assert render("${request.json[0].items}", **dict(kw, body='[{"items":"ARR:0"}]')) == "ARR:0"


def test_vars_value_that_is_an_object() -> None:
    """数据银行里值是 JSON 对象时，再取撞名键也要对（真实链路：库值还原成 dict）。"""
    kw = dict(
        method="GET", path="/x", headers={}, query={}, body=None,
        vars={"interface": {}, "global": {"cfg": {"items": "V:cfg"}}},
    )
    assert render("${vars.global.cfg.items}", **kw) == "V:cfg"


# ---------------------------------------------------------------------------
# 缺键：必须**大声**，不能静默给方法对象
# ---------------------------------------------------------------------------


#: 缺键场景的语料：`ns → (兄弟表达式, 兄弟期望值)`。
#:
#: ⚠️ **兄弟断言不是装饰**。只写 `pytest.raises(TemplateRenderError)` 的话，
#: 命名空间**整个不存在**时测试照样绿 —— 2026-10-16 对抗验证实测：把 `path` /
#: `path_params` / `vars` 从上下文里删掉，那 22 条"必须大声"的守卫**全部仍然通过**。
#: 先证明命名空间真的在、兄弟键真的取得到，缺键报错才有判别力。
_ABSENT_CASES: dict[str, tuple[str, str]] = {
    "request.json": ("${request.json.other}", "1"),
    "request.body_json": ("${request.body_json.other}", "1"),
    "request.query": ("${request.query.other}", "1"),
    "request.headers": ("${request.headers.other}", "1"),
    "request.form": ("${request.form.other}", "1"),
    "path": ("${path.other}", "1"),
    "path_params": ("${path_params.other}", "1"),
    "vars.interface": ("${vars.interface.other}", "1"),
    "vars.global": ("${vars.global.other}", "1"),
}


def _absent_ctx(ns: str) -> dict:
    """除 `other` 外没有任何键的上下文（`request.form` 需要 urlencoded body）。"""
    kw = dict(
        method="POST", path="/x", headers={"other": "1"}, query={"other": "1"},
        body='{"other":"1"}', path_params={"other": "1"},
        vars={"interface": {"other": "1"}, "global": {"other": "1"}},
    )
    if ns == "request.form":
        kw["body"] = "other=1"
    return kw


@pytest.mark.parametrize("ns", sorted(_ABSENT_CASES))
@pytest.mark.parametrize("tpl", ["${%s.items}", "${%s['items']}"])
def test_absent_colliding_key_is_loud(ns: str, tpl: str) -> None:
    """键不存在时不能静默返回方法对象——必须报错（StrictUndefined）。

    这是第一版修复的漏网：`_FieldFirstDict` 只在键**存在**时优先，缺键时
    `__getattribute__` 落回 `dict.__getattribute__` 拿到绑定方法（非 Undefined），
    于是 `default()` 也兜不住。
    """
    kw = _absent_ctx(ns)
    sibling, expect = _ABSENT_CASES[ns]
    assert render(sibling, **kw) == expect, "命名空间/兄弟键不存在 —— 这条断言失去判别力"
    with pytest.raises(TemplateRenderError) as ei:
        render(tpl % ns, **kw)
    assert ei.value.code == "undefined_variable"


@pytest.mark.parametrize("ns", sorted(_ABSENT_CASES))
def test_default_catches_absent_colliding_key(ns: str) -> None:
    """手册推荐的兜底写法必须真的兜得住（缺键 → Undefined → default 生效）。"""
    kw = _absent_ctx(ns)
    sibling, expect = _ABSENT_CASES[ns]
    assert render(sibling, **kw) == expect
    assert render("${default(%s.items, 'FB')}" % ns, **kw) == "FB"
    assert render("${default(%s['items'], 'FB')}" % ns, **kw) == "FB"


# ---------------------------------------------------------------------------
# 回归守卫：整包回显 / 序列化不能被"字段优先"弄坏
# ---------------------------------------------------------------------------


def test_echoing_object_containing_items_key_still_works() -> None:
    """`${request.json}` / `${json_dumps(...)}` 含 items 键时必须照常渲染。

    ⚠️ 这是把"字段优先"做在 Python 对象层时**必然**踩的雷：json 的 C 编码器内部
    调 `d.items()`，而 `_FieldFirstDict` 把 `items` 换成了字段值 → 裸 `TypeError`。
    本测试钉住"回显含 items 的对象"这条路径。
    """
    body = json.dumps({"items": [1, 2], "user": {"items": [1]}, "n": 1})
    kw = dict(method="POST", path="/x", headers={}, query={}, body=body)
    assert json.loads(render("${request.json}", **kw)) == {"items": [1, 2], "user": {"items": [1]}, "n": 1}
    assert json.loads(render("${request.json.user}", **kw)) == {"items": [1]}
    assert json.loads(render("${json_dumps(request.json)}", **kw))["items"] == [1, 2]
    # query / headers 整包
    assert json.loads(render("${request.query}", **dict(kw, body=None, query={"items": "1"}))) == {"items": "1"}


def test_python_side_dict_contract_is_preserved() -> None:
    """Python 侧 `d.items` 必须**仍然是方法**——语义只在模板语言层。

    第一版把语义塞进对象层，直接违反 dict 契约（json/copy/pickle 全崩）。
    这条断言是防止有人再把它塞回去的钉子。
    """
    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body='{"items":[1,2],"n":1}')
    j = ctx["request"].json
    assert callable(j.items) and list(j.items()) == [("items", [1, 2]), ("n", 1)]
    assert list(j.keys()) == ["items", "n"]
    assert json.dumps(j) == '{"items": [1, 2], "n": 1}'
    assert len(j) == 2 and j["items"] == [1, 2] and "items" in j


# ---------------------------------------------------------------------------
# 周边不能坏
# ---------------------------------------------------------------------------


def test_headers_stay_case_insensitive() -> None:
    kw = dict(method="POST", path="/x", headers={"X-Items": "HX", "Items": "HI"},
              query={}, body=None)
    assert render("${request.headers.items}", **kw) == "HI"
    assert render("${request.headers.ITEMS}", **kw) == "HI"
    assert render("${request.headers.iTeMs}", **kw) == "HI"
    assert render("${request.headers['X-Items']}", **kw) == "HX"
    assert render("${request.headers['x-items']}", **kw) == "HX"


@pytest.mark.parametrize(
    "tpl",
    [
        "${request.json.__class__}",
        "${request.json.__init__.__globals__}",
        "${request.json['__class__']}",
        "${path.__class__}",
        "${path['__class__']}",
        "${len.__globals__}",
        "${''.__class__}",
    ],
)
def test_sandbox_still_blocks_underscore_access(tpl: str) -> None:
    """字段优先不能变成沙箱后门：下划线开头的名字一律仍由沙箱拦。"""
    with pytest.raises(TemplateRenderError):
        render(tpl, **ctx_all_collide())


# ---------------------------------------------------------------------------
# 缺键时的**两半**语义（代理对象）：当值用 → 大声；当函数调用 → 落到真方法
# ---------------------------------------------------------------------------


def test_dict_method_call_still_works_when_key_absent() -> None:
    """缺键时代理必须落到**真方法**。

    手册 §7.2 教的 `default(vars.my_ns, {}).get('k', 'N/A')` 依赖这条
    （`tests/test_manual_consistency.py::test_default_cannot_catch_missing_namespace_but_can_catch_missing_field`
    也钉了它）。缺键一律返回 Undefined 会把这条文档化的用法打断——第一版就是这么错的。
    """
    kw = dict(method="POST", path="/x", headers={}, query={}, body='{"a":1}',
              path_params={}, vars={"interface": {}, "global": {}})
    assert render("${default(vars.my_ns, {}).get('k', 'N/A')}", **kw) == "N/A"
    assert render("${request.json.get('missing', 'FB')}", **kw) == "FB"
    assert render("${request.headers.get('X-Nope', 'FB')}", **kw) == "FB"


def test_missing_key_proxy_is_loud_as_a_value() -> None:
    """同一代理**当值用**时必须大声（不是渲染成方法对象的 repr）。"""
    kw = dict(method="POST", path="/x", headers={}, query={}, body='{"a":1}',
              path_params={"a": "1"}, vars={"interface": {}, "global": {}})
    # 兄弟断言：证明 `path` / `vars.global` 真的存在（否则报错可以来自命名空间缺失）
    assert render("${path.a}", **kw) == "1"
    assert render("${vars.global}", **kw) == "{}"
    for tpl in ("${request.json.items}", "${request.json.items|length}",
                "${vars.global.keys}", "${path.pop}"):
        with pytest.raises(TemplateRenderError) as ei:
            render(tpl, **kw)
        assert ei.value.code == "undefined_variable"


def test_key_present_wins_over_method_even_when_called() -> None:
    """键存在时字段优先**连调用也拦住**——`get` 是字段就只能当值。

    这是"字段优先"的必然代价：同名时 dict 方法不可调用。报错是**大声**的
    （`'str' object is not callable`），不是静默错值。
    """
    kw = dict(method="POST", path="/x", headers={}, query={}, body='{"get":"G"}',
              path_params={}, vars={"interface": {}, "global": {}})
    assert render("${request.json.get}", **kw) == "G"
    with pytest.raises(TemplateRenderError):
        render("${request.json.get('a')}", **kw)


# ---------------------------------------------------------------------------
# 求值入口必须**全部**覆盖：`|attr` 是漏过一整个入口的那次
# ---------------------------------------------------------------------------


def test_attr_filter_is_field_first() -> None:
    """`|attr('x')` 必须与 `a.x` **同语义**（Mapping 上字段优先）。

    ⚠️ Jinja 自带的 `do_attr` 用的是**内建 `getattr`**，既不走 `environment.getattr`
    也不走 `getitem`。只覆盖后两者时，`|attr` 会**整个入口漏网**，而且不止撞名键：
    `${request.json|attr('n')}` 这种普通键也一起坏掉（2026-10-16 对抗验证实测，
    它是本次改动**唯一**的反向变差）。更糟的是 `routers/mock.py::_header_expr_known`
    认这段表达式 —— 方法对象 repr（含**堆地址**）会**写进真实 HTTP 响应头**。
    """
    kw = dict(method="POST", path="/x", headers={"x-token": "TK"}, query={},
              body='{"items":"FIELD","n":1}', path_params={"items": "P"})
    assert render("${request.json|attr('items')}", **kw) == "FIELD"
    assert render("${request.json|attr('n')}", **kw) == "1"
    assert render("${path|attr('items')}", **kw) == "P"
    assert render("${request.headers|attr('x-token')}", **kw) == "TK"


def test_attr_filter_missing_key_is_loud() -> None:
    """`|attr` 取不到也要**大声**，不能回退成方法对象。"""
    kw = dict(method="POST", path="/x", headers={}, query={}, body='{"a":1}')
    assert render("${request.json|attr('a')}", **kw) == "1"
    with pytest.raises(TemplateRenderError) as ei:
        render("${request.json|attr('nope')}", **kw)
    assert ei.value.code == "undefined_variable"


# ---------------------------------------------------------------------------
# 模板不许有副作用：缺键代理只能转发**只读**方法
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["clear", "pop", "popitem", "update", "setdefault"])
def test_mutating_dict_methods_are_not_reachable(method: str) -> None:
    """可变 dict 方法不许从模板调到，且渲染后 ctx 必须**一个字节都没变**。

    平台本来有 `$set` 专门表达"改 ctx"（`json_ast` 要求它必须是第一个键）。
    放任 `d.clear()` / `d.pop()` 会让模板静默改 ctx，且**跨占位符可观察** ——
    mock 链路先渲染响应头、再渲染 body 且用**同一个 ctx**，
    于是写在响应头里的 `${request.json.clear()}` 会把 body 的数据静默清空。
    """
    kw = dict(method="POST", path="/x", headers={}, query={},
              body='{"items":"F","a":1,"b":2}')
    ctx = build_default_context(**kw)
    before = json.dumps(ctx["request"].json, sort_keys=True)
    with pytest.raises(TemplateRenderError) as ei:
        render_text("${request.json.%s()}" % method, ctx)
    assert ei.value.code == "undefined_variable"
    assert json.dumps(ctx["request"].json, sort_keys=True) == before


def test_readonly_dict_method_call_still_works() -> None:
    """只读方法必须照旧可用 —— 收紧不能把手册 §7.2 那条一起挡掉。"""
    kw = dict(method="POST", path="/x", headers={}, query={}, body='{"a":1}')
    assert render("${request.json.get('missing','FB')}", **kw) == "FB"
    # `|list` 之后走的是 json 序列化，所以是双引号
    assert render("${request.json.keys()|list}", **kw) == '["a"]'
    assert render("${request.json.values()|list}", **kw) == "[1]"


# ---------------------------------------------------------------------------
# 判据必须走 `type(obj)`：上下文里有**敌意 `__getattr__`** 的对象
# ---------------------------------------------------------------------------


def test_hostile_getattr_object_does_not_break_the_mapping_judgement() -> None:
    """`${faker.*}` 的宿主对象对下划线名一律抛 AttributeError，判据不能被它带崩。

    ⚠️ `ABCMeta.__instancecheck__` 会读 `instance.__class__`，所以
    `isinstance(obj, Mapping)` 会把这个 AttributeError 从判据里抛出去 ——
    2026-10-16 实测打挂 **344 条** faker 文档测试。判据必须只碰 `type(obj)`。
    这条守卫是那次事故的钉子：把 `_is_mapping` 换成 `isinstance` 它必须变红。
    """
    kw = dict(method="POST", path="/x", headers={}, query={}, body='{"items":"F"}')
    assert render("${request.json.items}", **kw) == "F"
    got = render("${faker.name()}", **kw)
    assert isinstance(got, str) and got, "faker 命名空间应仍能正常代理"


# ---------------------------------------------------------------------------
# `request.form` 也在矩阵里（它同样是用户可控的裸 dict）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", DICT_METHODS)
def test_form_namespace_is_field_first_too(method: str) -> None:
    """表单字段名撞 dict 方法时同样要取字段值。

    `request.form` 是用户可控的裸 dict，曾经被漏在守卫矩阵之外
    （对抗验证 F4）。
    """
    body = "&".join("%s=FORM-%s" % (m, m) for m in DICT_METHODS)
    kw = dict(method="POST", path="/x", headers={}, query={}, body=body)
    assert render("${request.form.%s}" % method, **kw) == "FORM-%s" % method
    assert render("${request.form['%s']}" % method, **kw) == "FORM-%s" % method


# ---------------------------------------------------------------------------
# 未定义值**嵌在容器里**时也必须大声（JSON 模式曾经漏兜）
# ---------------------------------------------------------------------------


def test_undefined_inside_container_is_loud_in_json_mode() -> None:
    """嵌在数组/对象里的未定义值，JSON 模式必须转成 `TemplateRenderError`。

    ⚠️ 顶层未定义由 `eval_expression` 主动触发 `str()` 就报错了；但 `${[nope_var]}`
    这种嵌在容器里的，`isinstance(result, Undefined)` 为假，要到**序列化**时才炸。
    文本模式在 `render_text` 里有 `except UndefinedError` 兜底，**JSON 模式没有** ——
    裸 `UndefinedError` 逃出请求处理函数（`mock.py` 只 catch `TemplateRenderError`），
    响应退化成 internal_error 通用体**且 write_log 不执行**（那次请求在调用日志里查不到）。
    """
    ctx = build_default_context(method="POST", path="/x", headers={}, query={}, body='{"a":1}')
    for tpl in ('{"v":"${[nope_var]}"}', '{"v":"${[request.json.nope]}"}',
                '{"v":"${[vars.global.nope]}"}'):
        with pytest.raises(TemplateRenderError) as ei:
            render_json(tpl, ctx)
        assert ei.value.code == "undefined_variable"
    # 正常路径不受影响
    assert json.loads(render_json('{"v":"${[request.json.a, 2]}"}', ctx)) == {"v": [1, 2]}


# ---------------------------------------------------------------------------
# 可变**内建容器**（list / set）也要挡住：白名单只覆盖 Mapping 时漏掉的一半
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["pop", "sort", "reverse", "append", "extend",
                                    "insert", "remove", "clear"])
def test_mutating_list_methods_are_not_reachable(method: str) -> None:
    """请求体是 JSON 数组时，list 的可变方法同样不许从模板调到。

    ⚠️ 只读白名单最初只对 **Mapping** 生效，list 不是 Mapping → 走
    `SandboxedEnvironment.getattr` 直接拿到真绑定方法，于是
    `${request.json.pop()}|${request.json}` → `'3|[1, 2]'`：**同一个 ctx**，
    写在响应头里就能静默清空 body 的数据（2026-10-16 对抗验证实测）。
    """
    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body='[1,2,3]')
    before = list(ctx["request"].json)
    with pytest.raises(TemplateRenderError) as ei:
        render_text("${request.json.%s()}" % method, ctx)
    assert ei.value.code == "undefined_variable"
    assert ctx["request"].json == before


@pytest.mark.parametrize("tpl,expect", [("${request.json.count(1)}", "1"),
                                        ("${request.json.index(2)}", "1")])
def test_readonly_list_methods_still_work(tpl: str, expect: str) -> None:
    """list 的**只读**方法必须照旧可用（收紧不能把只读的也挡掉）。"""
    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body='[1,2,3]')
    assert render_text(tpl, ctx) == expect


# ---------------------------------------------------------------------------
# JSON 模式回退：**数据**里的 `$` 键 vs **模板**里的指令键（第 5 轮审计 FP-1）
# ---------------------------------------------------------------------------


def test_fallback_does_not_mistake_data_keys_for_directives() -> None:
    """请求数据里的 `$set` 键**不是指令** —— 回退判据必须落在模板**原文**上。

    ⚠️ 判据一度落在**渲染结果**的键集合上：模板 `{"payload": ${request.json.body}}`
    配请求数据 `{"$set": {...}}`，渲染结果里就带着 `$set` → 被判成"指令被静默丢掉"
    → 500。用户一行指令都没写，却拿到"指令被丢掉了"（第 5 轮审计 FP-1 实测）。

    模板**原文**里出现的指令键才是作者写的指令：JSON 模式下它一定会被对象层处理掉，
    回退成文本插值就等于把它当普通键输出（守卫失效 + 静默错值），那才该大声。
    """
    from app.routers.mock import render_body_with_fallback

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"body": {"$set": {"a": 1}}}))
    # 数据里的 $set → 正常输出（响应体不会再被平台当模板解析）
    out = render_body_with_fallback(
        '{"payload": ${request.json.body}}', ctx, is_json_mode=True
    )
    assert json.loads(out) == {"payload": {"$set": {"a": 1}}}
    # 模板里**真写了**指令键（含笔误）→ 必须大声
    for tpl in ('{"a": ${request.json.body}, "$set": {"v": 1}}',
                '{"a": ${request.json.body}, "$swtich": 2}',
                '{"a": ${request.json.body}, "$raw": {"v": 1}}'):
        with pytest.raises(TemplateRenderError) as ei:
            render_body_with_fallback(tpl, ctx, is_json_mode=True)
        # 2026-10-30 起 JSON 解析错误码按位置细分（json_expecting_value 等，commit 530a2df），
        # 这里只锁「属于 JSON 解析类错误」，不锁具体细分码。
        assert ei.value.code.startswith("json_"), tpl
    # 反方向：模板原文里**没有**指令键时不许误判（合法 `$` 业务键也放行）
    assert json.loads(render_body_with_fallback(
        '{"a": ${request.json.body}, "$ease-in": 1}', ctx, is_json_mode=True
    )) == {"a": {"$set": {"a": 1}}, "$ease-in": 1}
    # ⚠️ 判据必须**与嵌套深度无关**：早先那版扫的是"渲染结果的键集合"，
    # 于是只在顶层枚举了 4 条用例 —— 嵌套/数组里的指令键零覆盖（第 5 轮守卫质量审计
    # 的 m2 变异：改成只查顶层键 → 36 passed 全绿）。扫模板原文天然覆盖任意深度。
    # ⚠️ 必须有一条**多行**样本（2026-10-17 第 6 轮守卫质量审计 F7）：原样本全是单行，
    # 把扫描改成"只看第一行"时 274 条测试全绿 —— 而多行模板里指令键落在第 3 行时，
    # 引擎照旧半执行（实测 200 + `$if` 守卫的分支原样输出）。
    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(
            '{\n  "a": ${request.json.body},\n  "$if": "false", "$then": {"secret": 1}\n}',
            ctx, is_json_mode=True,
        )
    assert ei.value.code.startswith("json_")
    for tpl in ('{"a": {"b": ${request.json.body}, "$if": "1"}}',
                '{"a": [${request.json.body}, {"$swtich": 2}]}',
                '{"a": ${request.json.body}, "$raw": {"b": 1}}'):
        with pytest.raises(TemplateRenderError) as ei:
            render_body_with_fallback(tpl, ctx, is_json_mode=True)
        assert ei.value.code.startswith("json_"), tpl
    # ⚠️ 反方向：**合法 JSON** 的模板根本不走回退路径，`$raw` 由对象层正常处理 ——
    # 判据只在"JSON 解析失败 → 回退文本插值"那条路上生效，不能顺手把正常渲染也拦了
    # （写这条用例时我自己踩过：把 `{"a": {"$raw": {"b": 1}}}` 放进"必须报错"那组）。
    assert json.loads(render_body_with_fallback(
        '{"a": {"$raw": {"b": 1}}}', ctx, is_json_mode=True
    )) == {"a": {"b": 1}}
    # 反方向：嵌套里的**数据**键仍放行
    assert json.loads(render_body_with_fallback(
        '{"a": {"b": ${request.json.body}}}', ctx, is_json_mode=True
    )) == {"a": {"b": {"$set": {"a": 1}}}}
    # ⚠️ **JSON 转义键**也要看穿（2026-10-17 第 5 轮自查发现）：`"\u0024if"` 经
    # `json.loads` 就是 `$if` —— 引擎的 JSON 路径认它是指令，回退路径却把 `\u0024if`
    # 原样发出去（客户端解码后正是 `$if`）。同一个"指令被当普通键输出"，只因为
    # 转义就漏掉了（实测 200）。反方向：非指令的转义键与普通键不许误伤。
    for tpl in (r'{"a": ${request.json.body}, "\u0024if": 1}',
                r'{"a": ${request.json.body}, "\u0024set": {"v": 1}}',
                r'{"a": ${request.json.body}, "\u0024swtich": 1}'):
        with pytest.raises(TemplateRenderError) as ei:
            render_body_with_fallback(tpl, ctx, is_json_mode=True)
        assert ei.value.code.startswith("json_"), tpl
    assert json.loads(render_body_with_fallback(
        r'{"a": ${request.json.body}, "\u0041bc": 1}', ctx, is_json_mode=True
    )) == {"a": {"$set": {"a": 1}}, "Abc": 1}


# ---------------------------------------------------------------------------
# 第 6 轮审计 ②/F11：字符串**值**里的 `$set` 不是指令键；F4：BOM 前缀不能绕过守卫
# ---------------------------------------------------------------------------


def test_fallback_ignores_directive_looking_text_inside_string_values() -> None:
    """值里的 `'$set':` / JSON-in-string **不是**指令键 —— 不许判"半执行"。

    ⚠️ 2026-10-17 第 6 轮审计 ②（**我上一轮引入的回归**）：判据从"渲染结果"搬到
    "模板原文"修好了 FP-1，但用的是**不认识字符串上下文**的正则 ——
    `{"n": ${x}, "tip": "'$set': 1"}` 里**值**里的 `'$set'` 被当成键 → 200 变 500；
    更糟的是遇到转义引号时会切出垃圾键（`$set\`），而垃圾键恰好落在"多一个字符且
    距离 1"那条笔误规则里。修法是按 JSON 词法走：进入字符串（正确处理 `\"` 转义）→
    读到收尾引号后跳过空白 → **后面是冒号才算键**。
    """
    from app.routers.mock import render_body_with_fallback

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"n": 7}))
    for tpl, expect in [
        ("""{"n": ${request.json.n}, "tip": "'$set': 1"}""",
         {"n": 7, "tip": "'$set': 1"}),
        ('{"n": ${request.json.n}, "doc": "{\\"$set\\": 1}"}',
         {"n": 7, "doc": '{"$set": 1}'}),
        ('{"n": ${request.json.n}, "a": "x: y"}', {"n": 7, "a": "x: y"}),
        ('{"n": ${request.json.n}, "b": "$if"}', {"n": 7, "b": "$if"}),
    ]:
        out = render_body_with_fallback(tpl, ctx, is_json_mode=True)
        assert json.loads(out) == expect, f"{tpl} -> {out}"
    # 反方向：真的指令键（含转义写法）仍要拦
    for tpl in ('{"n": ${request.json.n}, "$set": {"v": 1}}',
                '{"n": ${request.json.n}, "\\u0024if": 1}'):
        with pytest.raises(TemplateRenderError) as ei:
            render_body_with_fallback(tpl, ctx, is_json_mode=True)
        assert ei.value.code.startswith("json_"), tpl


@pytest.mark.parametrize("prefix", ["", "\ufeff", "\u200b", "\u2060", "\x00", "\x01", "\n"])
def test_fallback_guard_cannot_be_bypassed_by_a_prefix_character(prefix: str) -> None:
    """BOM / 零宽字符 / 控制字符前缀**不能**让回退守卫整条失效。

    ⚠️ 2026-10-17 第 6 轮审计 F4：前缀判据原本是 `raw_body.lstrip()[:1] in ("{", "[")`，
    而 `lstrip()` 不认 `\ufeff`（BOM）/`\u200b`/`\u2060`/`\x00` —— 带这些前缀的 body
    被判成"纯文本"→ **守卫不执行** → 200 且 `$if` 守着的分支原样泄漏。
    """
    from app.routers.mock import render_body_with_fallback

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"n": 1}))
    raw = prefix + '{"a": ${request.json.n}, "$if": "false", "$then": {"secret": 1}}'
    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(raw, ctx, is_json_mode=True)
    assert ei.value.code.startswith("json_")


@pytest.mark.parametrize("tpl", [
    # 键与冒号之间夹占位符
    r'{"a": ${request.json.body}, "$if" ${""}: "false", "$then" ${""}: {"secret": 1}}',
    # 键字符串内部含占位符
    r'{"a": ${request.json.body}, "$i${""}f": "false", "$the${""}n": {"secret": 1}}',
    # 键整体由占位符拼出
    r'{"a": ${request.json.body}, ${"\"$if\""}: "false", ${"\"$then\""}: {"secret": 1}}',
])
def test_fallback_refuses_keys_built_from_placeholders(tpl: str) -> None:
    """占位符拼出的键**渲染后等于指令键**时，必须拒绝回退（第 7 轮审计 A3）。

    ⚠️ 词法器原来完全不认识 `${...}`，于是占位符拼出来的键绕过守卫 —— 引擎渲染后
    键名就是 `$if`，而回退路径把守卫当普通键原样发出去（实测 200 + `$if`/`$then`
    泄漏）。下面前三条的键求值后都恰好是 `$if`，必须 500。

    ⚠️ 2026-11-01 校准：本条最后一条 `"$if${request.json.body}"` 求值后仍是
    `"$if7"`（键内占位符不被替换，见下条用例），**不会**变成指令键；当前实现因此
    放行并原样输出。守卫的目标是「不许泄漏 `$if`/`$then` 指令键」，不是「键里出现
    `${` 就拒绝」—— 所以把它从"必须拒绝"组挪到下方单独断言"渲染结果不含指令键"。

    ⚠️ 反方向：**值位置**的占位符是平台教的正常写法（`{"a": ${request.json.n}}` /
    `"b": "${x}"`），一个都不能误伤 —— 第一版把"字符串里有占位符"直接当不确定，
    于是 `"b": "${x}"` 也 500 了（必须等看清这个字符串是键还是值）。
    """
    from app.routers.mock import render_body_with_fallback

    # 值位置的反方向用例要用**字符串**字段：dict 插值出来是 Python repr（单引号），
    # 文本回退后本来就非法 JSON —— 那会被"输出必须是合法 JSON"那条判据拦下（另一条
    # 规则，与本条无关），我第一版用例就踩了这个。
    # `body` 必须存在：这几条模板都在值位置引用 `${request.json.body}`；缺字段会先在
    # 求值阶段报 undefined_variable，根本走不到键守卫（2026-11-01 发现的历史盲区）。
    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"s": "x", "n": 1, "body": 7}))
    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(tpl, ctx, is_json_mode=True)
    assert ei.value.code.startswith("json_"), tpl

    # 键里混占位符但求值后**不构成**指令键：允许渲染，且结果里不能出现裸 `$if`/`$then`。
    inert = '{"a": ${request.json.body}, "$if${request.json.body}": "false"}'
    parsed = json.loads(render_body_with_fallback(inert, ctx, is_json_mode=True))
    assert parsed["a"] == 7
    assert "$if" not in parsed and "$then" not in parsed, parsed
    # 反方向：值位置的占位符是平台教的正常写法，一个都不能误伤
    # 裸值位置要用**数字**字段：`{"a": ${request.json.s}}` 插值成 `{"a": x}` 本来就不是
    # 合法 JSON（字符串要带引号），那会被"输出必须是合法 JSON"那条判据拦下 —— 又是我
    # 用例写错一次。
    for ok, expect in (
        ('{"a": ${request.json.n}, "b": "${request.json.s}"}', {"a": 1, "b": "x"}),
        ('{"a": ${request.json.n}, "b": "前${request.json.s}后"}', {"a": 1, "b": "前x后"}),
        ('{"a": [${request.json.n}, 2]}', {"a": [1, 2]}),
    ):
        out = render_body_with_fallback(ok, ctx, is_json_mode=True)
        assert json.loads(out) == expect, f"{ok} -> {out}"


@pytest.mark.parametrize("value", ['"${"', '"$${x"', '"${unclosed"', '"a ${ b"', '"${{\"a\":1}"'])
def test_unclosed_placeholder_does_not_desync_the_key_scanner(value: str) -> None:
    """值字符串里有个**未闭合的 `${`** 时，键扫描不能失同步（第 8 轮审计 ①）。

    ⚠️ 我第 7 轮引入的回归：`_skip_placeholder` 在括号不配对时返回**文末**，于是扫描器
    把下一个字符串的开引号当成自己的收尾引号、一路吞到文末 —— 后面的 `$if`/`$then` 键
    **一个都扫不到** → 回退放行 → **200 且 `$if` 守着的分支原样泄漏**（实测 4 种形态全泄漏，
    基线全拦得住）。修法：括号不配对 → 返回 `-1` → 调用方**保守拒绝回退**。
    """
    from app.routers.mock import render_body_with_fallback

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"n": 7}))
    body = ('{"a": ${request.json.n}, "b": ' + value
            + ', "$if": "false", "$then": {"secret": 1}}')
    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(body, ctx, is_json_mode=True)
    assert ei.value.code.startswith("json_"), value


@pytest.mark.parametrize("tpl,expect", [
    ('{"ids": [${request.json.a}, ${request.json.b}]}', {"ids": [1, 2]}),
    ('{"tags": ["x", ${request.json.a}]}', {"tags": ["x", 1]}),
    ('{"list": [{"k": 1}, ${request.json.a}]}', {"list": [{"k": 1}, 1]}),
    ('{"list": ["a", ${request.json.a}, "c"]}', {"list": ["a", 1, "c"]}),
])
def test_bare_placeholders_inside_arrays_are_not_keys(tpl: str, expect: dict) -> None:
    """**数组**里的裸 `${...}` 不是键位置，不许判"判不了"（第 8 轮审计 ②）。

    ⚠️ 我第 7 轮引入的回归：`_at_key_position` 只判"前一个非空白字符是 `{` 或 `,`" ——
    而 JSON 数组元素也是逗号分隔，于是 `[${a}, ${b}]` 的第二个占位符被判成"键位置上的
    裸占位符" → 500。**那正是平台自己的 AI few-shot 教的形态**
    （`ai_assist.py` 的 `[${repeat(...)}, {...}]`）。修法：键位置要靠**括号栈**判，
    只有处于 `{}` 内的 `,` 才算键分隔符。
    """
    from app.routers.mock import render_body_with_fallback

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"a": 1, "b": 2}))
    out = render_body_with_fallback(tpl, ctx, is_json_mode=True)
    assert json.loads(out) == expect, f"{tpl} -> {out}"


@pytest.mark.parametrize("value", [
    '"用 $${ 转义"',          # 平台文档教的字面量转义
    '"写 ${ 开头"',            # 未配对的 ${
    '"50% off ${price"',      # 未配对 + 后面还有键
    '"${1}"',                 # 正常值占位符
])
def test_unpaired_placeholder_in_a_value_does_not_break_the_fallback(value: str) -> None:
    """**值**里的 `$${` / 未配对 `${` 不许把模板判成 500（第 10 轮审计 P0-2）。

    ⚠️ 我第 8 轮把"未配对的 `${`"当成"静态判不了"→ 一刀切拒绝回退，于是
    `{"a": ${1}, "note": "用 $${ 转义"}` 这种**渲染完全正确**的模板被误杀（基线 200）。
    引擎的语义是：`$${` 是**转义**、未配对的 `${` **当字面量** —— 占位符识别必须与它同口径
    （现在直接用引擎的 `scan_placeholders`）。
    """
    from app.routers.mock import render_body_with_fallback

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"n": 1}))
    body = '{"a": ${request.json.n}, "b": ' + value + ', "z": 2}'
    out = render_body_with_fallback(body, ctx, is_json_mode=True)
    assert "secret" not in out
    assert json.loads(out)["a"] == 1, out


@pytest.mark.parametrize("value", [
    # ⚠️ 这两条是审计报告里的**原始字符串**，已实测：旧版（b6f68d3）返回 200 且响应体里
    # 带着 `"$then": {"secret": 1}`（泄漏），新版 500 —— 所以这条守卫**可证明**能抓住旧行为。
    # 我第一版自己编的三条形态在旧版上**也是 500**（不构成泄漏），那样守卫就失去判别力了。
    '"$${\\"',                                  # $${ 转义 + 转义引号
    '"say $${ then \\"hi\\""',                 # 自然写法（值里同时有 $${ 与转义引号）
])
def test_escape_families_cannot_hide_a_directive_key(value: str) -> None:
    """`$${` / `\${` 两族不许让扫描器失同步、把 `$if` 漏掉（第 10 轮审计 P1-3）。

    ⚠️ 手写第二份占位符词法器是这一族反复出问题的根因：扫描器在 `$${` 的**第二个** `$`
    上调 `_skip_placeholder`，进入一段引擎根本不当占位符看的区域，从此失同步 →
    后面的 `$if`/`$then` 一个都扫不到 → **200 且 `$if` 守着的分支原样泄漏**。
    改用引擎的 `scan_placeholders` 当单一真源后两族都堵住。
    """
    from app.routers.mock import render_body_with_fallback

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"n": 1}))
    body = ('{"a": ${request.json.n}, "b": ' + value
            + ', "$if": "false", "$then": {"secret": 1}}')
    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(body, ctx, is_json_mode=True)
    assert ei.value.code.startswith("json_")


@pytest.mark.parametrize("gap", ['${""}', ' ${""}', '${""}${""}', '\n${""}', '\t${""}'])
def test_placeholder_between_key_and_colon_is_still_a_key(gap: str) -> None:
    """「键字符串 + 占位符 + 冒号」必须仍被判成**键**（第 11 轮审计 ①）。

    ⚠️ 我第 10 轮把占位符识别换成引擎的 `scan_placeholders` 时，**漏带了**基线里那句
    `if raw.startswith("${", k): return keys, True` —— 于是 `"$if"${""}: "false"` 被当成
    普通键，`$if`/`$then` 一个都扫不到 → 回退放行 → **200 且 `$if` 守着的分支原样泄漏**
    （实测 4 种 gap 全泄漏；定向 fuzz 216 条）。而 `backend/tests/` 里此前**没有任何用例**
    覆盖这条，所以删掉它没被拦住。
    """
    from app.routers.mock import render_body_with_fallback

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"n": 1}))
    tpl = ('{"a": ${request.json.n}, "$if"' + gap + ': "false", "$then"' + gap
           + ': {"secret": 1}}')
    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(tpl, ctx, is_json_mode=True)
    assert ei.value.code.startswith("json_"), gap


@pytest.mark.parametrize("prefix", [
    "", "x", " ", "\u115a", "\ua960", "\ud7b0", "\U0001d15a", "hello ",
])
def test_non_json_prefix_cannot_bypass_the_directive_guard(prefix: str) -> None:
    """**任何**让 body"看起来不像 JSON"的前缀都不许绕过守卫（第 12 轮审计 F3）。

    ⚠️ 原来"不以 `{`/`[` 开头"那条分支**直接 return**，于是任何前导字符都能整条绕过
    守卫 —— 不只是不可见字符，**连普通字母都行**（实测 `x{"a": ${x}, "$then": {...}}`
    → 200 且 `$then` 内容原样进响应体）。而"哪些字符在浏览器里渲染成空白"是查不完的
    清单：全表 + Chrome canvas 实测还有 **321** 个没被 `_is_invisible` 覆盖
    （176 个 `So`、124 个 `Lo`、9 个 `Mc`…），每一个都能绕过。
    修法是**结构性**的：两条分支统一跑 `_template_has_directive_key`，
    "这个字符可不可见"从此不再是安全边界。
    """
    from app.routers.mock import render_body_with_fallback

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"n": 1}))
    body = prefix + '{"a": ${request.json.n}, "$if": "false", "$then": {"secret": 1}}'
    with pytest.raises(TemplateRenderError) as ei:
        render_body_with_fallback(body, ctx, is_json_mode=True)
    assert ei.value.code.startswith("json_"), repr(prefix)


@pytest.mark.parametrize("body", [
    "<div>hello ${request.json.n}</div>",      # HTML 文本模板
    "hello world",
    "line1\nline2 ${request.json.n}",
    '{"a": ${request.json.n}}',                # 值位置裸表达式（合法 JSON 回退）
])
def test_genuine_text_bodies_still_fall_back(body: str) -> None:
    """反方向：真正的纯文本 body 照旧回退（向下兼容，不许误伤）。"""
    from app.routers.mock import render_body_with_fallback

    ctx = build_default_context(method="POST", path="/x", headers={}, query={},
                                body=json.dumps({"n": 1}))
    out = render_body_with_fallback(body, ctx, is_json_mode=True)
    assert "1" in out or out == "hello world"
