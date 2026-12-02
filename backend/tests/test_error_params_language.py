"""params 不得夹带中文（2026-10-29 对抗审计 P0-1..P0-5 的落地守卫）。

## 缺陷长什么样

后端 `AppError(code, message, *, key, params)` 的 `params` 会流到**前端英文模板**
（`i18n.global.t(key, params)`）。所以 params 里出现中文，英文界面渲染出的就是
「英文句式 + 中文片段」：

    errors.bankVar.valueTooLarge  en: "the value is {p2}"
    params: {"p2": "有 70000 个字符、70000 字节"}     ← value_size_facts() 的返回值
    渲染 → "the value is 有 70000 个字符、70000 字节, over the 65535-byte limit"

同类还有：`str('接口级' if ... else '项目级')`（枚举）、`str(x or '未命名')`（兜底）、
`str(_type_zh(v))`（类型名）。2026-10-29 实测共 9 处，全部在 bank.py / port.py /
step_runner.py。

## 为什么既有守卫全盲

实测把 `'missing'` 改回 `'缺陷复现'`：
- `tests/test_error_keys.py`   EXIT=0（只查 key/params 与 f-string 槽位对齐）
- `scripts/i18n/build_map.py --check` EXIT=0（只查 map 与 chunks 一致）
- `frontend error-key-coverage.test.mts` EXIT=0（用**哨兵值** V1/V2 渲染，
  从不喂真实后端 params）

也就是说这三个守卫都没看过"params 里的值是什么语言"。本文件补这一面。

## 口径

三类来源全查（漏一类就等于没查）：
  1. 字面量：`params={"p1": "中文"}`
  2. 调用：`params={"p2": str(f())}` 且 `f` 的 return 里有中文字面量
  3. 三元/条件表达式里的中文（上面第 1 类已覆盖，ast.walk 会走到）

子类与手写 JSONResponse 也要覆盖：`iter_sites()` 只扫 `AppError(...)` 直接调用，
`AIUpstreamError`（ai_assist.py）与 `path_guard.py` 的手写体都在它视野外。

## 为什么是棘轮而不是"必须为 0"

存量里可能还有我们**认可**的中文 params（例如刻意要用户看到的中文示例值）。
所以：基线记录当前全部命中，集合只能缩小、不能扩大。新增 = 红。

跑法：pytest tests/test_error_params_language.py --noconftest（不依赖 MySQL）
"""
from __future__ import annotations

import ast
import json
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts" / "i18n" / "cjk_params_baseline.json"

CJK_RE = re.compile(r"[一-鿿]")


def _has_cjk(node: ast.AST | None) -> str | None:
    """这个表达式树里第一个中文字面量；没有则 None。"""
    if node is None:
        return None
    for c in ast.walk(node):
        if isinstance(c, ast.Constant) and isinstance(c.value, str) and CJK_RE.search(c.value):
            return c.value
    return None


def _build_return_cjk_index(trees: list[ast.AST]) -> dict[str, str | None]:
    """全仓索引：函数名 → 它 return 的中文字面量（没有则不在表里）。

    为什么需要跨函数：`params={"p2": str(value_size_facts(value))}` 的中文不在
    调用点，而在 `app/models/bank_variable.py` 的 `value_size_facts()` 里。
    这是本轮**最严重**的一类（整段中文塞进一个参数），只扫调用点的判据完全看不到 ——
    实测把 bank.py 改回整段传参，那一版判据 EXIT=0（假绿）。

    按名字索引（不做 import 解析）的代价：同名函数会互相污染。可接受 ——
    这里只回答"这个函数**可能**返回中文吗"，宁可多报给人看，不可漏。
    """
    index: dict[str, str | None] = {}
    for tree in trees:
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for sub in ast.walk(fn):
                if isinstance(sub, ast.Return) and sub.value is not None:
                    hit = _has_cjk(sub.value)
                    if hit is not None:
                        index.setdefault(fn.name, hit)
    return index


_RETURN_CJK: dict[str, str] = {}


def _cjk_via_call(node: ast.AST) -> str | None:
    """表达式里调用的函数是否返回中文。"""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            fn = getattr(sub.func, "id", None) or getattr(sub.func, "attr", None)
            if fn in _RETURN_CJK:
                return _RETURN_CJK[fn]
    return None


def _cjk_via_variable(name: str, before: ast.AST, scope: ast.AST) -> str | None:
    """params 的值是个**变量名**时，回看它在同一函数内**最近一次**被赋成什么。

    为什么需要这一层：`name_key = str(name or '未命名')` 之后
    `params={"p1": name_key}` —— 只扫字面量的判据看不到这个洞。实测把 bank.py 的
    'unnamed variable' 改回 '未命名'，那一版判据 EXIT=0（假绿）。

    ⚠️ 只看**最近一次**赋值（行号最大且早于调用点），不是"历史上任何一次"。
    第一版遍历了全部赋值，结果追到同一函数里**别的分支**对同名变量的中文赋值
    （port.py 912 行的 `e` 被 200 行外另一个 `e = '…中文…'` 命中），
    把一处已经修好的代码报成缺陷。同名变量在不同代码块里不是同一个东西。
    """
    best_line = -1
    best: str | None = None
    for node in ast.walk(scope):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            continue
        if node.lineno >= getattr(before, "lineno", 0):
            continue
        if node.lineno <= best_line:
            continue
        best_line = node.lineno
        best = _has_cjk(node.value)
    return best


def _except_text(value: ast.AST, before: ast.AST, scope: ast.AST) -> str | None:
    """params 的值里有没有 `str(<except 绑定的名字>)`。

    `except ValueError as e:` 之后 `params={"p3": str(e)}` —— e 的文本来自
    别处（内置函数抛中文、pydantic 抛英文），静态语言判据无从分类，
    但它**一定**会被原样插进目标语言的模板。所以整类标记出来给人看。
    """
    bound = {
        n.name for n in ast.walk(scope)
        if isinstance(n, ast.ExceptHandler) and n.name and n.lineno < getattr(before, "lineno", 0)
    }
    if not bound:
        return None
    for sub in ast.walk(value):
        if not (isinstance(sub, ast.Call) and getattr(sub.func, "id", None) == "str"):
            continue
        for a in sub.args:
            if isinstance(a, ast.Name) and a.id in bound:
                return f"<str({a.id})：except 绑定的异常文本>"
    return None


def _callsite_params_cjk(path: pathlib.Path, tree: ast.AST) -> list[str]:
    """一个文件里所有错误调用点的 params 中文命中，返回稳定标识。"""
    out: list[str] = []
    # 函数作用域表：变量回看只在同一函数内找（跨函数同名变量不是一回事）
    scopes: list[tuple[ast.AST, list[ast.AST]]] = []
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scopes.append((fn, list(ast.walk(fn))))
    scopes.append((tree, list(ast.walk(tree))))  # 模块级

    def scope_of(node: ast.AST) -> ast.AST:
        # 取最内层包含该节点的函数
        best = tree
        best_size = None
        for fn, nodes in scopes:
            if node in nodes:
                size = len(nodes)
                if best_size is None or size < best_size:
                    best, best_size = fn, size
        return best

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        # AppError 直接调用、以及所有 AppError 子类的实例化（按名字认，不做 import 解析）
        fname = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if fname is None:
            continue
        if fname != "AppError" and not fname.endswith("Error"):
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        params_node = kw.get("params")
        if params_node is None:
            continue
        # dict 字面量与 dict(...) 两种形态
        pairs: list[tuple[ast.AST, ast.AST]] = []
        if isinstance(params_node, ast.Dict):
            pairs = list(zip(params_node.keys, params_node.values))
        else:
            for sub in ast.walk(params_node):
                if isinstance(sub, ast.Dict):
                    pairs.extend(zip(sub.keys, sub.values))
        scope = scope_of(node)
        for k, v in pairs:
            key_name = k.value if isinstance(k, ast.Constant) else "?"
            # 相对路径算不出来时（自检测试传的是虚拟路径）退回原样
            try:
                where = f"{path.relative_to(ROOT)}:{node.lineno}"
            except ValueError:
                where = f"{path}:{node.lineno}"
            # 四层：① 表达式里的字面量 ② 调用的函数返回中文 ③ 变量回看赋值
            hit = _has_cjk(v)
            if hit is None:
                hit = _cjk_via_call(v)
            if hit is None:
                for sub in ast.walk(v):
                    if isinstance(sub, ast.Name):
                        hit = _cjk_via_variable(sub.id, node, scope)
                        if hit is not None:
                            break
            # ④ `str(e)`（e 由 except 绑定）：异常文本语言不可控。
            #    2026-10-30 审计 P0-5：内置函数/校验器抛的是中文 ValueError，
            #    整段中文经 param 流进英文模板。前三层都看不到它 ——
            #    `e` 不是字面量、不是函数返回、也不是本函数内的赋值。
            if hit is None:
                hit = _except_text(v, node, scope)
            if hit is not None:
                out.append(f"{where} params[{key_name!r}] ← {hit!r}")
    return out


def _current() -> list[str]:
    """所有 params 夹带中文的错误调用点（字面量 / 跨函数返回 / 变量赋值三层）。"""
    global _RETURN_CJK
    trees: list[tuple[pathlib.Path, ast.AST]] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf8"))
        except SyntaxError as e:
            pytest.skip(f"{path} 解析失败，本次不统计：{e}")
        trees.append((path, tree))
    # 先把全仓的"函数返回中文"索引建好，再扫调用点 —— 顺序反了就看不到跨函数那一层
    _RETURN_CJK = _build_return_cjk_index([t for _, t in trees])

    out: list[str] = []
    for path, tree in trees:
        out.extend(_callsite_params_cjk(path, tree))
    # 手写 JSONResponse 的 message_key 旁也要看 params（path_guard.py 一类）
    for path, tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            for k, v in zip(node.keys, node.values):
                if not (isinstance(k, ast.Constant) and k.value == "params"):
                    continue
                if not isinstance(v, ast.Dict):
                    continue
                for pk, pv in zip(v.keys, v.values):
                    for c in ast.walk(pv):
                        if (
                            isinstance(c, ast.Constant)
                            and isinstance(c.value, str)
                            and CJK_RE.search(c.value)
                        ):
                            key_name = (
                                pk.value if isinstance(pk, ast.Constant) else "?"
                            )
                            try:
                                where = f"{path.relative_to(ROOT)}:{node.lineno}"
                            except ValueError:
                                where = f"{path}:{node.lineno}"
                            out.append(
                                f"{where} "
                                f"JSONResponse params[{key_name!r}] ← {c.value!r}"
                            )
                            break
    return sorted(set(out))


def test_baseline_exists() -> None:
    assert BASELINE.exists(), (
        f"{BASELINE} 缺失。新建基线：pytest tests/test_error_params_language.py "
        "--noconftest 会把当前命中打出来，照抄进 JSON 的 cjk_params 数组即可。"
    )


_LINE_NO = re.compile(r"^(?P<f>[^:]+):\d+\s")


def _norm(entry: str) -> str:
    """去掉条目里的行号 —— 棘轮比的是**内容**，不是行号。

    ⚠️ 2026-10-30 审计 P1-5 实测：`ai_assist.py` 里同一段文案整体下移 23 行后，
    基线按旧行号记录，于是「新增 2 处」和「基线 2 条已失效」**同时**报红 ——
    而代码一个字没改。行号是会漂的，内容不会。
    """
    return _LINE_NO.sub(lambda m: m.group("f") + " ", entry)


def test_params_cjk_does_not_grow() -> None:
    """params 夹带中文的调用点只能减少、不能增加。"""
    base = {_norm(e) for e in json.loads(BASELINE.read_text(encoding="utf8"))["cjk_params"]}
    cur = {_norm(e) for e in _current()}
    added = sorted(cur - base)
    assert not added, (
        f"新增 {len(added)} 处 params 夹带中文（英文界面会渲染出「英文句式 + 中文片段」）。"
        "修法：params 传结构化/中性值，中文只留在 message 里。"
        "若确实必须传中文（如刻意展示的中文示例值），连同理由写进 "
        "docs/i18n/allowlist.md 并把条目加进基线：\n  " + "\n  ".join(added)
    )


def test_baseline_has_no_stale_entries() -> None:
    """基线条目消失 = 已修好。要让维护者删基线，不能静默留在里面。"""
    base = {_norm(e) for e in json.loads(BASELINE.read_text(encoding="utf8"))["cjk_params"]}
    cur = {_norm(e) for e in _current()}
    gone = sorted(base - cur)
    if gone:
        pytest.fail(
            f"基线有 {len(gone)} 条已不存在（说明已修好）：从 cjk_params_baseline.json "
            f"删掉它们\n  " + "\n  ".join(gone)
        )


def test_judgement_is_not_vacuous() -> None:
    """★ 判据自检：基线是空的，"全绿"与"判据根本没在工作"输出完全相同。

    所以拿一段**已知有缺陷**的代码喂给判据，它必须报出命中。少了这条，
    哪天有人把 `CJK_RE` 改成永不相交、或把 ast.walk 换成只看顶层，
    本文件会安静地全绿 —— 而那正是它唯一该拦的时刻。
    """
    src = (
        "from app.errors import AppError, ErrorCode\n"
        "raise AppError(\n"
        "    ErrorCode.BAD_REQUEST,\n"
        "    '中文 message',\n"
        "    key='errors.probe.bad',\n"
        "    params={'p1': '已知缺陷：中文参数'},\n"
        ")\n"
    )
    hits = _callsite_params_cjk(pathlib.Path("app/probe.py"), ast.parse(src))
    assert hits, (
        "判据失效：喂一段 params 明显含中文的代码，却一个都没报出来。"
        "检查 CJK_RE / ast.walk 范围 / params 的两种形态（dict 字面量与 dict(...)）。"
    )
    # 反向：同样的代码但 params 是干净的，必须**不**报（否则判据在滥杀）
    clean = (
        "from app.errors import AppError, ErrorCode\n"
        "raise AppError(\n"
        "    ErrorCode.BAD_REQUEST,\n"
        "    '中文 message',\n"
        "    key='errors.probe.good',\n"
        "    params={'p1': 'missing', 'p2': '3'},\n"
        ")\n"
    )
    assert _callsite_params_cjk(pathlib.Path("app/probe.py"), ast.parse(clean)) == [], (
        "判据滥杀：params 全是 ASCII 却报出命中。"
    )
