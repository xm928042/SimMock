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
    """
    assert render("${path['%s']}" % method, **ctx_all_collide()) == f"X:{method}"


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


@pytest.mark.parametrize(
    "ns",
    ["request.json", "request.query", "request.headers", "path", "path_params",
     "vars.interface", "vars.global"],
)
@pytest.mark.parametrize("tpl", ["${%s.items}", "${%s['items']}"])
def test_absent_colliding_key_is_loud(ns: str, tpl: str) -> None:
    """键不存在时不能静默返回方法对象——必须报错（StrictUndefined）。

    这是第一版修复的漏网：`_FieldFirstDict` 只在键**存在**时优先，缺键时
    `__getattribute__` 落回 `dict.__getattribute__` 拿到绑定方法（非 Undefined），
    于是 `default()` 也兜不住。
    """
    kw = dict(
        method="POST", path="/x", headers={"other": "1"}, query={"other": "1"},
        body='{"other":1}', path_params={"other": "1"},
        vars={"interface": {"other": "1"}, "global": {"other": "1"}},
    )
    with pytest.raises(TemplateRenderError):
        render(tpl % ns, **kw)


@pytest.mark.parametrize(
    "ns",
    ["request.json", "request.query", "request.headers", "path", "path_params",
     "vars.interface", "vars.global"],
)
def test_default_catches_absent_colliding_key(ns: str) -> None:
    """手册推荐的兜底写法必须真的兜得住（缺键 → Undefined → default 生效）。"""
    kw = dict(
        method="POST", path="/x", headers={"other": "1"}, query={"other": "1"},
        body='{"other":1}', path_params={"other": "1"},
        vars={"interface": {"other": "1"}, "global": {"other": "1"}},
    )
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
              path_params={}, vars={"interface": {}, "global": {}})
    for tpl in ("${request.json.items}", "${request.json.items|length}",
                "${vars.global.keys}", "${path.pop}"):
        with pytest.raises(TemplateRenderError):
            render(tpl, **kw)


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
