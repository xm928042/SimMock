"""导入路径的默认示例名按**界面语言**取（2026-10-31 D21）。

## 缺陷长什么样

英文界面导入项目 / OpenAPI 时，包里没写 name 的响应模板落库成「默认响应」——
英文 UI + 中文数据。旧代码三处口径不一致：

- `_execute_import` 的 `ApiExample(name=… or "默认响应")` 是裸字面量；
- `openapi_to_native` 调 `default_example_name("zh-CN")`，写死中文；
- 两个请求体都不接收语言，前端无从告知。

## 修法

`ImportRequest` / `OpenApiImportRequest` 新增 `locale`（`zh|en`，默认 zh
保持旧客户端行为），透传到 `_execute_import` 与 `openapi_to_native`。
前端按**界面语言**（不是 navigator.language）填这个字段。

## 判据分两类

- 行为：`openapi_to_native` 是纯函数，直接跑两种语言；p3 / 默认名的
  表达式从源码 AST 取出后**求值**（旧版 p3 条件写反，正是这条抓的）。
- 接线：`_execute_import` 与两个端点依赖 DB，只能查源码结构；每条都配
  正样本（必须找到）与反样本（必须不存在），避免目标消失后断言永真。

跑法：pytest tests/test_import_locale.py --noconftest -q
"""
from __future__ import annotations

import ast
import copy
import pathlib
import sys
import textwrap

import pytest
from pydantic import ValidationError

from app.i18n import default_example_name
from app.routers.port import (
    ImportRequest,
    OpenApiImportRequest,
    openapi_to_native,
)

ROOT = pathlib.Path(__file__).resolve().parents[1]
PORT = ROOT / "app" / "routers" / "port.py"
SOURCE = PORT.read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)

MIN_SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "t", "version": "1"},
    "paths": {
        "/ping": {
            "get": {
                "responses": {
                    "200": {
                        "description": "ok",
                        "content": {"application/json": {"example": {"ok": True}}},
                    }
                }
            }
        }
    },
}


# ---------- 行为：纯函数 ----------


def _example_name(payload: dict) -> str:
    return payload["apis"][0]["examples"][0]["name"]


def test_openapi_default_example_name_follows_locale():
    assert _example_name(openapi_to_native(MIN_SPEC, "en")) == "Untitled"
    assert _example_name(openapi_to_native(MIN_SPEC, "zh")) == "默认响应"
    # 缺省参数保持旧行为：老客户端不传 locale 时仍是中文（不静默改数据语义）
    assert _example_name(openapi_to_native(MIN_SPEC)) == "默认响应"


def test_openapi_payload_otherwise_identical_across_locales():
    """两种语言只允许默认名不同 —— 防止有人顺手改了别的字段。"""
    zh = openapi_to_native(copy.deepcopy(MIN_SPEC), "zh")
    en = openapi_to_native(copy.deepcopy(MIN_SPEC), "en")
    zh["apis"][0]["examples"][0]["name"] = "<same>"
    en["apis"][0]["examples"][0]["name"] = "<same>"
    assert zh == en


def test_import_schema_leaves_name_unset():
    """导入 schema 的 name 缺省必须是 None。

    基类 `ExampleBase.name` 的默认值是中文「默认响应」，Pydantic 会在**校验阶段**
    就把它填上 —— `_execute_import` 里的 `or default_stub_name` 于是变成死代码，
    英文界面导入仍落中文名（2026-10-31 API 级测试实测抓到）。
    """
    from app.schemas.example import ExampleBase, ExampleImportBase

    assert ExampleImportBase().name is None
    assert ExampleImportBase(name="x").name == "x"
    # 基类默认值保持原样：创建入口仍靠它（导入侧才按 locale 取）
    assert ExampleBase().name == "默认响应"


@pytest.mark.parametrize("model,kw", [
    (ImportRequest, {"data": {}}),
    (OpenApiImportRequest, {"spec": {}}),
])
def test_import_requests_accept_locale_and_default_to_zh(model, kw):
    assert model(**kw).locale == "zh"
    assert model(**kw, locale="en").locale == "en"
    # 前端必须归一化成 zh|en（'zh-CN' 曾被后端判成英文，见 ai_assist 的 ui_lang）
    with pytest.raises(ValidationError):
        model(**kw, locale="zh-CN")


# ---------- 行为：从源码取出表达式求值 ----------


def _func(name: str) -> ast.AST:
    """按名字取唯一函数定义。

    2026-10-31 第三轮审计：同名顶层诱饵函数放在真实函数之前时，旧版取第一个
    —— 所有静态守卫都盯着诱饵，真实函数随便改都绿。重名一律视为判据失效。
    """
    nodes = [
        node for node in ast.walk(TREE)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    ]
    assert len(nodes) == 1, (
        f"port.py 里 {name} 定义了 {len(nodes)} 次（行号 {[n.lineno for n in nodes]}）"
        " —— 守卫无法确定在看哪个函数"
    )
    return nodes[0]


def _eval_expr(node: ast.AST, names: dict) -> object:
    expr = ast.Expression(body=node)
    ast.fix_missing_locations(expr)
    return eval(compile(expr, str(PORT), "eval"), {"__builtins__": __builtins__}, names)


_TYPE_ALIAS = getattr(ast, "TypeAlias", ())


def _binding_nodes(fn: ast.AST, var: str) -> list[ast.AST]:
    """收集在 `fn` **本作用域**里绑定 / 解绑 `var` 的语句节点。

    覆盖的绑定形态（2026-10-31 第三轮审计）：Assign（含解包/多目标）、
    AnnAssign（**仅带值**；`x: int` 不绑定）、AugAssign、for、海象、
    with/except 的 `as`、import 的 `as`、def/class 名、type 别名、del、
    match 捕获。

    不进入嵌套函数 / 类体（那是另一个作用域），也不把推导式目标算进来
    （Python 3 推导式有独立作用域）；推导式里的海象仍绑定到外层。
    """

    def target_binds(t: ast.AST, ctxs: tuple = (ast.Store,)) -> bool:
        return any(
            isinstance(n, ast.Name) and n.id == var and isinstance(n.ctx, ctxs)
            for n in ast.walk(t)
        )

    out: list[ast.AST] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == var:
                out.append(node)
            # 装饰器 / 默认参数仍在外层作用域求值
            for child in node.decorator_list:
                visit(child)
            for child in node.args.defaults + [d for d in node.args.kw_defaults if d]:
                visit(child)
            return
        if isinstance(node, ast.ClassDef):
            if node.name == var:
                out.append(node)
            # 装饰器 / 基类仍在外层作用域求值
            for child in node.decorator_list + node.bases + [
                k.value for k in node.keywords
            ]:
                visit(child)
            return
        if isinstance(node, ast.Lambda):
            for child in node.args.defaults + [d for d in node.args.kw_defaults if d]:
                visit(child)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            # 推导式独立作用域：目标不泄漏；只有海象绑定到外层
            for child in ast.walk(node):
                if isinstance(child, ast.NamedExpr) and target_binds(child.target):
                    out.append(child)
            return
        if isinstance(node, ast.Assign):
            if any(target_binds(t) for t in node.targets):
                out.append(node)
        elif isinstance(node, ast.AnnAssign):
            # 仅注解（`x: int`）不绑定值，不是「第二处赋值」
            if node.value is not None and target_binds(node.target):
                out.append(node)
        elif isinstance(node, (ast.AugAssign, ast.NamedExpr)):
            if target_binds(node.target):
                out.append(node)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            if target_binds(node.target):
                out.append(node)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            if any(
                item.optional_vars is not None and target_binds(item.optional_vars)
                for item in node.items
            ):
                out.append(node)
        elif isinstance(node, ast.ExceptHandler):
            if node.name == var:
                out.append(node)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if any((a.asname or a.name.split(".")[0]) == var for a in node.names):
                out.append(node)
        elif isinstance(node, ast.Delete):
            if any(target_binds(t, (ast.Del,)) for t in node.targets):
                out.append(node)
        elif isinstance(node, ast.MatchAs):
            if node.name == var:
                out.append(node)
        elif isinstance(node, ast.MatchStar):
            if node.name == var:
                out.append(node)
        elif isinstance(node, ast.MatchMapping):
            if node.rest == var:
                out.append(node)
        elif _TYPE_ALIAS and isinstance(node, _TYPE_ALIAS):
            if isinstance(node.name, ast.Name) and node.name.id == var:
                out.append(node)
        for child in ast.iter_child_nodes(node):
            visit(child)

    for child in getattr(fn, "body", []):
        visit(child)
    return out


def _assignments(fn_name: str, var: str) -> list[ast.AST]:
    return _binding_nodes(_func(fn_name), var)


def _assignment_value(fn_name: str, var: str) -> ast.AST:
    nodes = _assignments(fn_name, var)
    if not nodes:
        raise AssertionError(f"{fn_name} 里找不到对 {var} 的赋值")
    value = getattr(nodes[0], "value", None)
    assert value is not None, (
        f"{fn_name} 里 {var} 的绑定不是赋值语句：{ast.dump(nodes[0])[:200]}"
    )
    return value


def test_default_stub_name_assignment_is_locale_driven():
    """`default_stub_name = default_example_name(locale)` —— 求值两种语言。"""
    value = _assignment_value("_execute_import", "default_stub_name")
    env = {"default_example_name": default_example_name}
    assert _eval_expr(value, {**env, "locale": "en"}) == "Untitled"
    assert _eval_expr(value, {**env, "locale": "zh"}) == "默认响应"


def test_default_stub_name_uses_shared_helper():
    """必须是 `default_example_name(locale)`，不是「两种语言各写一个字面量」。

    2026-10-31 第三轮审计：改成
    `"Untitled" if locale == "en" else "默认响应"` 时，上面两条求值守卫
    （只看两个输出值）全绿 —— 语言源就从 i18n 模块漂移成了手写三元。
    """
    value = _assignment_value("_execute_import", "default_stub_name")
    assert isinstance(value, ast.Call), ast.dump(value)[:200]
    assert isinstance(value.func, ast.Name) and value.func.id == "default_example_name", (
        ast.dump(value)[:200]
    )
    assert (
        len(value.args) == 1
        and isinstance(value.args[0], ast.Name)
        and value.args[0].id == "locale"
        and not value.keywords
    ), ast.dump(value)[:200]


_BIND_FORMS = [
    ("target = 1", 1),
    ("a, target = 1, 2", 1),
    ("x = target = 1", 1),
    ("target: int = 2", 1),
    ("target += 1", 1),
    ("for target in []:\n    pass", 1),
    ('with open("x") as target:\n    pass', 1),
    ("try:\n    pass\nexcept Exception as target:\n    pass", 1),
    ("import os as target", 1),
    ("from os import path as target", 1),
    ("def target():\n    pass", 1),
    ("class target:\n    pass", 1),
    ("del target", 1),
    ("match x:\n    case target:\n        pass", 1),
    ("(target := 1)", 1),
    ("[target := i for i in range(3)]", 1),
]
if sys.version_info >= (3, 12):
    _BIND_FORMS.append(("type target = int", 1))

_NON_BIND_FORMS = [
    ("target: int", 0),  # 仅注解：不绑定值
    ("def g():\n    target = 1", 0),  # 嵌套函数是另一个作用域
    ("class C:\n    target = 1", 0),  # 类体是另一个作用域
    ("[target for target in range(3)]", 0),  # 推导式目标不泄漏
    ("d[target] = 1", 0),  # 读，不是绑定
    ("obj.target = 1", 0),  # 属性，不是名字
]


@pytest.mark.parametrize("body,count", _BIND_FORMS + _NON_BIND_FORMS)
def test_binding_collector_covers_python_binding_forms(body, count):
    """绑定收集器的自证：该抓的抓、该放的放（穷举 Python 的绑定形态）。

    2026-10-31 第三轮审计用 `with ... as default_stub_name` 等形态绕过了
    旧版「只认 Assign」的守卫；负向用例防止把读 / 别的作业域误算进来。
    """
    src = "def f():\n" + textwrap.indent(body, "    ") + "\n"
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef))
    assert len(_binding_nodes(fn, "target")) == count


def _badstub_p3() -> ast.AST:
    for node in ast.walk(TREE):
        if not isinstance(node, ast.Call):
            continue
        if getattr(node.func, "id", None) != "AppError":
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        key = kw.get("key")
        if isinstance(key, ast.Constant) and key.value == "errors.import.badStub":
            params = kw["params"]
            assert isinstance(params, ast.Dict)
            for k, v in zip(params.keys, params.values):
                if isinstance(k, ast.Constant) and k.value == "p3":
                    return v
    raise AssertionError("找不到 errors.import.badStub 的 p3 表达式")


def test_badstub_p3_shows_auto_name_as_neutral_english():
    """旧版条件写反：自动名（中文「默认响应」）反而进了英文模板。

    p3 的表达式直接从源码取出求值 —— 不是抄一份逻辑再断言，改实现就会红。
    """
    p3 = _badstub_p3()
    assert _eval_expr(p3, {"is_default_stub": True, "stub_name": "默认响应"}) == "untitled example"
    assert _eval_expr(p3, {"is_default_stub": True, "stub_name": "Untitled"}) == "untitled example"
    # 用户自己起的名字原样展示（两种语言都不该被替换掉）
    assert _eval_expr(p3, {"is_default_stub": False, "stub_name": "我的模板"}) == "我的模板"
    assert _eval_expr(p3, {"is_default_stub": False, "stub_name": "My stub"}) == "My stub"


def test_default_stub_name_assigned_once():
    """`default_stub_name` 只允许一处赋值。

    2026-10-31 审计 P2：分支里再写一次 `default_stub_name = "默认响应"` 时，
    取第一处赋值的守卫仍绿，而 en + 该分支会写中文名。
    """
    nodes = _assignments("_execute_import", "default_stub_name")
    assert len(nodes) == 1, (
        f"default_stub_name 被赋值 {len(nodes)} 次（行号 {[n.lineno for n in nodes]}）"
    )


def test_stub_name_comes_from_example_name():
    """`stub_name = ex.name` —— 改成 default_stub_name 会让 is_default_stub 恒真，
    错误信息里用户自起的名字永远丢失（2026-10-31 审计 P3）。"""
    nodes = _assignments("_execute_import", "stub_name")
    assert len(nodes) == 1, f"stub_name 被赋值 {len(nodes)} 次"
    v = nodes[0].value
    assert isinstance(v, ast.Attribute) and v.attr == "name", ast.dump(v)[:200]
    assert isinstance(v.value, ast.Name) and v.value.id == "ex", ast.dump(v)[:200]


def test_is_default_stub_compares_against_locale_default():
    """is_default_stub 必须和「按语言算出的默认名」比，不能和写死的中文比。"""
    value = _assignment_value("_execute_import", "is_default_stub")
    assert isinstance(value, ast.Compare), ast.dump(value)[:200]
    assert isinstance(value.left, ast.Name) and value.left.id == "stub_name"
    comp = value.comparators[0]
    assert isinstance(comp, ast.Name) and comp.id == "default_stub_name", ast.dump(comp)


def test_is_default_stub_assigned_once():
    """is_default_stub 也只允许一处绑定。

    2026-10-31 审计 P3：分支里再写一次 `is_default_stub = False` 时，
    「和默认名比」的守卫仍绿，而该分支下自动名会被当成用户自定义名 ——
    英文模板里冒出中文「默认响应」。
    """
    nodes = _assignments("_execute_import", "is_default_stub")
    assert len(nodes) == 1, (
        f"is_default_stub 被绑定 {len(nodes)} 次（行号 {[n.lineno for n in nodes]}）"
    )


# ---------- 接线：源码结构 ----------


def _has_cjk_literal(node: ast.AST) -> bool:
    import re

    cjk = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
    return any(
        isinstance(n, ast.Constant) and isinstance(n.value, str) and cjk.search(n.value)
        for n in ast.walk(node)
    )


def test_api_example_name_has_no_hardcoded_chinese():
    """`ApiExample(name=…)` 的值里不许出现中文字面量（旧缺陷正是 `or "默认响应"`）。"""
    hits = []
    for node in ast.walk(_func("_execute_import")):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "ApiExample"):
            continue
        for k in node.keywords:
            if k.arg == "name":
                hits.append(k.value)
    assert hits, "找不到 ApiExample(name=…) 调用（判据失效，不是代码正确）"
    assert all(not _has_cjk_literal(v) for v in hits), ast.dump(hits[0])[:300]


def _execute_import_calls(fn_name: str) -> list[ast.Call]:
    return [
        n for n in ast.walk(_func(fn_name))
        if isinstance(n, ast.Call)
        and getattr(n.func, "id", None) == "_execute_import"
    ]


def _is_body_locale(arg: ast.AST) -> bool:
    return (
        isinstance(arg, ast.Attribute)
        and arg.attr == "locale"
        and isinstance(arg.value, ast.Name)
        and arg.value.id == "body"
    )


def _kw(call: ast.Call, name: str) -> ast.AST | None:
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None


@pytest.mark.parametrize("endpoint", ["import_project", "import_openapi"])
def test_endpoints_pass_body_locale_to_executor(endpoint):
    """必须用**关键字** locale=body.locale 传。

    2026-10-31 审计 P2：只断言"实参里有 body.locale"时，把第 5/6 位置参数
    互换（locale 与 strategy 对调）守卫仍绿，运行时 `strategy='en'`、
    `locale='rename'` → 英文导入落中文名。
    """
    calls = _execute_import_calls(endpoint)
    assert len(calls) == 1, f"{endpoint} 应只有一条导入链路，实际 {len(calls)}"
    kw = _kw(calls[0], "locale")
    assert kw is not None and _is_body_locale(kw), (
        f"{endpoint} 没用 locale=body.locale 传：{ast.dump(calls[0])[:300]}"
    )
    assert not any(_is_body_locale(a) for a in calls[0].args), (
        f"{endpoint} 的 body.locale 还出现在位置参数里（位置互换风险）：{ast.dump(calls[0])[:300]}"
    )


def test_openapi_endpoint_converts_with_body_locale():
    calls = [
        n for n in ast.walk(_func("import_openapi"))
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "openapi_to_native"
    ]
    assert len(calls) == 1, f"import_openapi 应只转换一次，实际 {len(calls)}"
    kw = _kw(calls[0], "locale")
    assert kw is not None and _is_body_locale(kw), (
        f"openapi_to_native 没收到 locale=body.locale：{ast.dump(calls[0])[:300]}"
    )


def test_execute_import_signature_accepts_locale():
    fn = _func("_execute_import")
    names = [a.arg for a in fn.args.args]
    assert "locale" in names, names
    defaults = dict(zip(names[-len(fn.args.defaults):], fn.args.defaults)) if fn.args.defaults else {}
    assert isinstance(defaults.get("locale"), ast.Constant) and defaults["locale"].value == "zh"
