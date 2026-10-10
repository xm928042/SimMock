# Faker 手册语言表合并 + 方法全表 + 函数库补全 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 手册 §8.5 的两张语言表合并成一张带 ★ 的 93 行表；「常用方法」15 行换成 288 条方法全表；函数库新增「上下文变量」「控制指令」两个分类。

**架构：** 全部是文档 + 面板元数据的改动，不碰模板引擎。数据源仍是 `faker_locales.ALL_LOCALES` 和 `faker_doc._public_methods()` 反射，加两个新的 markdown 生成函数，由 `gen_manual_locales.py` 注入手册。函数库新增两个分类由 `manual.py` 的两个新函数产出，前端按新增的 `kind` 字段分流按钮。

**技术栈：** Python 3.11 / pytest / Markdown 注入脚本；Vue 3 + TypeScript + Element Plus。

**工作目录：** 主工作区（`/Users/zhouxiongwang/Documents/Ww-MockPlatfrom`）。**不要在 `.worktrees/` 里起 dev server**，前端验证一律走 5173。

---

## 文件结构

| 文件 | 职责 | 本次改动 |
|---|---|---|
| `backend/app/template/faker_doc.py` | faker 方法/语言的手册与面板元数据生成 | 加 2 个 markdown 生成函数；`locale_markdown_table()` 加 ★ 列；删 `marked_writing_markdown_table()` |
| `backend/scripts/gen_manual_locales.py` | 把生成的表注入手册 | 区块改为「一张语言表 + 方法全表」 |
| `backend/app/template/manual.py` | 函数库面板元数据总表 | 加 `kind` 字段、`context_entries()`、`directive_entries()`、2 个分类标签 |
| `backend/tests/test_faker_doc.py` | faker 文档一致性守卫 | 改 4 个用例、删 2 个、新增 3 个 |
| `backend/tests/test_template_library.py`（新建） | 函数库 context/directive 分类守卫 | 新建 |
| `docs/user-manual.md` | 用户手册 | 删 2 处、加 1 段、修 1 行 |
| `frontend/src/api/template.ts` | 后端接口的 TS 类型 | `FunctionMeta` 加 `kind?` |
| `frontend/src/components/workbench/FunctionLibrary.vue` | 函数库抽屉 UI | 按 `kind` 分流按钮与示例样式 |

---

## 任务 1：语言表加 ★ 列，删掉标记表

**文件：**
- 修改：`backend/app/template/faker_doc.py:746-787`
- 测试：`backend/tests/test_faker_doc.py`

- [ ] **步骤 1：编写失败的测试**

在 `backend/tests/test_faker_doc.py` 里删掉两个依赖旧函数的用例：

```python
def test_marked_writing_table_returns_list():
    """`marked_writing_markdown_table()` 必须返回 **list**，不是 str。

    这条是被真实事故逼出来的：`gen_manual_locales.py` 里两个生成函数的返回
    类型不一样（这个返回 list、locale 表返回已 join 好的 str），脚本对两个都
    调了 `"\n".join(...)` —— 对 str 再 join 等于**每个字符拆一行**，手册从
    2100 行变成 8397 行、6 万字被逐字符打散。
    守卫钉住返回类型，下次再写错 join 会在 CI 里立刻红，而不是等手册被毁。
    """
    lines = marked_writing_markdown_table()
    assert isinstance(lines, list), type(lines)
    assert all(isinstance(x, str) for x in lines)
```

（连同 `test_marked_writing_table_matches_by_short` 一起删除，并从文件顶部的
import 里去掉 `marked_writing_markdown_table`。）

然后在 `test_locale_tables_match_source` 后面新增：

```python
def test_locale_table_stars_match_by_short():
    """★ 必须且只能打在 `by_short()` 判定的那一行。

    这是合并两张表后唯一的新语义：93 行里每行都写 `${faker_en.name()}`，
    只有带 ★ 的那一行才是「`${faker_en}` 真的解析到这儿」。少打会让用户
    找不到默认 locale，多打会让规则失效。
    """
    lines = locale_markdown_table().splitlines()
    body = [ln for ln in lines if ln.startswith("| `")]

    def code_of(line: str) -> str:
        return line.split("`")[1]

    def starred(line: str) -> bool:
        return "★" in line

    marks = {loc.short for loc in faker_locales.ALL_LOCALES}
    assert len(body) == len(faker_locales.ALL_LOCALES)
    assert sum(1 for ln in body if starred(ln)) == len(marks), (
        f"★ 数量 {sum(1 for ln in body if starred(ln))} != 唯一标记数 {len(marks)}"
    )

    for ln in body:
        code = code_of(ln)
        loc = next(l for l in faker_locales.ALL_LOCALES if l.code == code)
        should = faker_locales.by_short(loc.short).code == code
        assert starred(ln) is should, f"{code} 的 ★ 应为 {should}: {ln}"
```

同时改 `test_generated_tables_have_no_character_split_lines`，把第二个表源删掉：

```python
    for name, table in (
        ("locale_markdown_table", locale_markdown_table().splitlines()),
        ("faker_method_markdown_tables", list(faker_method_markdown_tables())),
    ):
```

（`faker_method_markdown_tables` 在任务 2 才存在，所以**这一步先只留
`locale_markdown_table` 一项**，任务 2 再加回来。）

- [ ] **步骤 2：运行测试验证失败**

运行：
```bash
cd backend && .venv/bin/pytest tests/test_faker_doc.py::test_locale_table_stars_match_by_short -q
```
预期：FAIL，`NameError` 或 `AssertionError` —— ★ 列还不存在。

- [ ] **步骤 3：改 `locale_markdown_table()` 加 ★ 列**

把 `backend/app/template/faker_doc.py:746-761` 整个函数替换为：

```python
def locale_markdown_table() -> str:
    """「可用假数据语言」全表，供 `docs/user-manual.md` 内联。

    由 `ALL_LOCALES` 生成，与函数库面板、下拉框同源 —— 改一处三处同步。

    ## ★ 列

    93 个 locale 只有 56 个唯一语言标记，同一标记下常有多个 locale
    （`en` 下面挂着 13 个）。`${faker_xx}` 只能解析到**其中一个**，就是
    `by_short()` 判定的那一个。表格每行都写「模板写法」（同一标记的 13 行
    写的是同一个写法，方便复制），★ 额外标出**哪个 locale 才是真的**。

    没有 ★ 的话，`en_US` 那行写着 `${faker_en.name()}` 会让用户以为
    `${faker_en}` 就是美国英语 —— 它其实是中性英语 `en`。
    """
    lines = [
        "| 代码 | 中文名 | 自称 | 语言标记 | 模板写法 | ★ 默认 | 备注 |",
        "|------|--------|------|----------|----------|--------|------|",
    ]
    for loc in faker_locales.ALL_LOCALES:
        note = loc.deprecated or ""
        picked = faker_locales.by_short(loc.short)
        star = "★" if picked.code == loc.code else ""
        lines.append(
            f"| `{loc.code}` | {loc.label} | {loc.native} | `{loc.short}` | "
            f"`${{faker_{loc.short}.name()}}` | {star} | {note} |"
        )
    return "\n".join(lines)
```

然后**删除** `marked_writing_markdown_table()`（原 `:764-787` 整个函数）。

- [ ] **步骤 4：运行测试验证通过**

运行：
```bash
cd backend && .venv/bin/pytest tests/test_faker_doc.py -q
```
预期：PASS。★ 数量 56，与唯一标记数一致。

- [ ] **步骤 5：Commit**

```bash
git add backend/app/template/faker_doc.py backend/tests/test_faker_doc.py
git commit -m "feat(faker-doc): 语言表加 ★ 列，删掉重复的语言标记表"
```

---

## 任务 2：faker 方法全表（288 条）

**文件：**
- 修改：`backend/app/template/faker_doc.py`（新增函数）
- 修改：`backend/scripts/gen_manual_locales.py`
- 修改：`backend/tests/test_faker_doc.py`
- 修改：`docs/user-manual.md`

- [ ] **步骤 1：编写失败的测试**

在 `backend/tests/test_faker_doc.py` 的「4) 手册表格与数据源同源」小节追加：

```python
def test_faker_method_markdown_tables_cover_every_entry():
    """方法全表必须一条不漏地覆盖函数库面板的 faker 分类。"""
    common, rest = faker_method_markdown_tables()
    headers = 2  # 每段各一行表头 + 一行分隔线
    body = common[headers:] + rest[headers:]
    names = {ln.split("`")[1] for ln in body}
    expected = {e["signature"] for e in faker_method_entries()}
    assert names == expected, (
        f"缺: {sorted(expected - names)[:5]} 多: {sorted(names - expected)[:5]}"
    )


def test_faker_method_markdown_tables_split_own_first():
    """自研方法必须在常���段，其余在折叠段。"""
    common, rest = faker_method_markdown_tables()
    common_names = {ln.split("`")[1] for ln in common[2:]}
    own = {
        f"faker.{name}"
        for name, member in vars(type(faker_fns.faker_namespace())).items()
        if not name.startswith("_") and (callable(member) or name == "locale")
    }
    common_names = {n if n.startswith("faker.") else f"faker.{n}" for n in common_names}
    assert common_names == own, (
        f"常用段与自研方法不符，多: {sorted(common_names - own)[:5]} "
        f"缺: {sorted(own - common_names)[:5]}"
    )
    assert not any(
        ln.split("`")[1] in common_names for ln in rest[2:]
    ), "折叠段重复包含了常用段的方法"
```

并在文件顶部 import 里加上 `faker_method_markdown_tables`：

```python
from app.template.faker_doc import (
    _ALLOW_EMPTY_EXAMPLE,
    _HIDDEN,
    _LABELS,
    _NEEDS_OPTIONAL_DEP,
    _public_methods,
    faker_locale_entries,
    faker_method_entries,
    faker_method_markdown_tables,
    locale_markdown_table,
)
```

- [ ] **步骤 2：运行测试验证失败**

运行：
```bash
cd backend && .venv/bin/pytest tests/test_faker_doc.py -q -k "method_markdown"
```
预期：FAIL，`ImportError: cannot import name 'faker_method_markdown_tables'`。

- [ ] **步骤 3：实现 `faker_method_markdown_tables()`**

在 `backend/app/template/faker_doc.py` 的 `locale_markdown_table()` 之后插入：

```python
def _own_method_names() -> set[str]:
    """自研方法名集合（`faker_namespace` 上定义的，不来自 Faker 上游）。

    `faker_method_entries()` 的排序也用它，两处必须同一份 —— 否则手册里
    「常用」那一段和函数库面板置顶的那一批会对不上。
    """
    ns_cls = type(faker_fns.faker_namespace())
    return {
        name for name, member in vars(ns_cls).items()
        if not name.startswith("_") and (callable(member) or name == "locale")
    }


def _method_markdown_table(entries: list[dict[str, str]]) -> list[str]:
    """把函数条目渲染成 markdown 表格行（不含表头）。

    三列：函数（带真实签名）/ 说明 / 示例调用。

    **没有「输出示例」列**：这些方法的输出是随机值，288 条手写必然与实现
    漂移 —— 这正是 `gen_manual_locales.py` 存在的理由，不能在注入区块里
    偷偷手抄。
    """
    lines = []
    for e in entries:
        lines.append(
            f"| `{e['signature']}` | {e['description']} | `{e['example']}` |"
        )
    return lines


def faker_method_markdown_tables() -> tuple[list[str], list[str]]:
    """faker 方法全表，供手册 §8.5 内联。返回 `(常用段, 折叠段)`。

    两段都是完整的 markdown 表格（含各自的表头与分隔线），调用方负责
    把折叠段包进 `<details>`。

    分段依据是 `_own_method_names()` —— 自研中文方法（身份证、手机号、
    统一社会信用代码这些模板里最常用的）在前，其余 254 条 Faker 官方方法
    按字母序折在 `<details>` 里。不这么排的话手册会多出 250 多行首屏看不到
    的东西，把「常用方法」这一节的存在意义全毁了。

    数据源复用 `faker_method_entries()`，不重复反射。
    """
    entries = faker_method_entries()
    own = _own_method_names()
    common = [e for e in entries if e["name"][len("faker."):] in own]
    rest = [e for e in entries if e["name"][len("faker."):] not in own]
    header = [
        "| 函数 | 说明 | 示例调用 |",
        "|------|------|---------|",
    ]
    return (
        header + _method_markdown_table(common),
        header + _method_markdown_table(rest),
    )
```

- [ ] **步骤 4：运行测试验证通过**

运行：
```bash
cd backend && .venv/bin/pytest tests/test_faker_doc.py -q -k "method_markdown"
```
预期：PASS。两段合起来 288 条，常用段等于自研方法集合。

- [ ] **步骤 5：把 `test_generated_tables_have_no_character_split_lines` 补上第二个表源**

改成：

```python
    allowed = {"", "|", "-", "#", ">", "*", ":", "："}
    common, rest = faker_method_markdown_tables()
    for name, table in (
        ("locale_markdown_table", locale_markdown_table().splitlines()),
        ("faker_method_markdown_tables", common + rest),
    ):
```

- [ ] **步骤 6：改 `gen_manual_locales.py` 的 `build_block()`**

把 `backend/scripts/gen_manual_locales.py:41-66` 整个 `build_block()` 替换为：

```python
def build_block() -> str:
    # ⚠️ 注意两个生成函数的返回类型**不一样**，别想当然地都 join：
    # - faker_method_markdown_tables() -> (list[str], list[str])，要 join
    # - locale_markdown_table()       -> str（内部已 join 过），**再 join 会把
    #   每一个字符拆成一行**，手册直接变成 6000+ 行乱码（踩过一次）。
    common, rest = faker_method_markdown_tables()
    locales = locale_markdown_table()
    return "\n".join([
        BEGIN,
        "",
        "#### 可用假数据语言全表（93 个）",
        "",
        "项目设置里的「假数据语言」下拉就是这张表，可按代码、中文名或自称搜索。",
        "",
        "标记取 locale 代码的语言段（`en_US` → `en`）。93 个 locale 共 56 个",
        "唯一标记，同一标记下有多个 locale 时，`${faker_xx}` 固定解析到**带 ★ 的",
        "那一行**；要精确到某个国家，用 `${faker(\"xx_XX\")}` 显式指定。",
        "",
        locales,
        "",
        "#### faker 方法全表（288 个）",
        "",
        "下面列的是「Faker 假数据」分类的全集，与工作台右侧「函数库」抽屉",
        "逐条对应，每条都能点「试运行」看到真实输出。",
        "",
        f"自研中文方法（模板里最常用，{len(common) - 2} 个）：",
        "",
        "\n".join(common),
        "",
        "<details>",
        f"<summary>其余 {len(rest) - 2} 个 Faker 官方方法（点击展开）</summary>",
        "",
        "\n".join(rest),
        "",
        "</details>",
        "",
        END,
    ])
```

并把文件顶部的 import 改成：

```python
from app.template.faker_doc import (  # noqa: E402
    faker_method_markdown_tables,
    locale_markdown_table,
)
```

- [ ] **步骤 7：重新生成手册**

运行：
```bash
cd backend && .venv/bin/python scripts/gen_manual_locales.py && .venv/bin/python scripts/gen_manual_locales.py --check
```
预期：两次都输出 `✓`。

- [ ] **步骤 8：删掉手册里手写的「常用方法」小节**

`docs/user-manual.md` 里找到紧接在 `<!-- faker-locales:end -->` 之后的
`#### 常用方法` 小节（含表头行到 `faker.profile()` 那一行结束），
**整段删除**。

同时**保留**紧随其后的 `#### 三个必须知道的坑` 小节不动 —— 它讲的是全表
读不出来、脚本也生成不了的语义信息（某语言没这个概念会报错、英语国家独有
字段、依赖可选库）。

- [ ] **步骤 9：删掉 §8.5 的 ⚠️ 提示块**

删掉 `docs/user-manual.md` 中紧接在「`${faker.locale}`。」之后、
`<!-- faker-locales:begin -->` 之前的那段以
`> ⚠️ **`${faker_en}` 是中性英语 `en`，不是 `en_US`。**` 开头的引用块
（到 `> 其余用显式写法指定。` 为止）。

理由：它手抄了 13 个 en locale 的清单，正是这个脚本要消灭的手抄内容，
而且新表已经用 ★ 表达了同样的信息。

- [ ] **步骤 10：运行测试 + 校验**

运行：
```bash
cd backend
.venv/bin/pytest tests/test_faker_doc.py -q
.venv/bin/python scripts/gen_manual_locales.py --check
python ../scripts/audit_manual.py
```
预期：全绿，`--check` 退出码 0。

- [ ] **步骤 11：Commit**

```bash
git add backend/app/template/faker_doc.py backend/scripts/gen_manual_locales.py \
        backend/tests/test_faker_doc.py docs/user-manual.md
git commit -m "feat(manual): §8.5 用全量方法表替换手写的常用方法 15 行"
```

---

## 任务 3：修 `client_ip` 文档错误

**文件：**
- 修改：`docs/user-manual.md:496`

- [ ] **步骤 1：确认错误存在**

运行：
```bash
cd backend && .venv/bin/python -c "
from app.template.context import build_default_context
from app.template.engine import render_text
ctx = build_default_context(method='GET', path='/x', client_ip='1.2.3.4')
try:
    print(repr(render_text('\${client_ip}', ctx)))
except Exception as e:
    print('ERR:', e)
"
```
预期：输出 `ERR: 变量未定义：client_ip。...`（证明裸写法调不通）。

- [ ] **步骤 2：写守卫测试**

在 `backend/tests/test_manual_consistency.py` 里追加（若该文件不存在则新建）：

```python
"""手册里教「能在模板里跑」的写法，必须真的能跑。

2026-10-10 实测事故：`user-manual.md` §7.2 把调用方 IP 写成裸 `client_ip`，
而 `context.py` 一直只把它挂在 `request.client_ip` 下面 —— 用户照抄直接报
「变量未定义」。这类错误没有任何现有测试能抓到：markdown 里的表格没人解析。
"""


def test_manual_documented_context_vars_render():
    """手册 §7.2 表格里出现的每个上下文变量都要能真实渲染。"""
    import re

    from app.template.context import build_default_context
    from app.template.engine import render_text

    manual = MANUAL.read_text(encoding="utf-8")
    # 只取 §7.2 请求上下文那张表的「表达式」列
    section = manual.split("### 7.2 请求上下文")[1].split("### 7.3")[0]
    exprs = re.findall(r"^\| `([^`]+)` \|", section, re.M)

    ctx = build_default_context(
        method="POST", path="/orders/42", headers={"X-Vip": "true"},
        query={"plan": "pro"}, body='{"amount": 99}', client_ip="1.2.3.4",
        path_params={"id": "42"},
    )
    for expr in exprs:
        # 含请求方占位符的（如 headers['X-Xxx']）替换成真实取值再试
        probe = re.sub(r"'X-Xxx'", "'X-Vip'", expr)
        try:
            render_text("${" + probe + "}", ctx)
        except Exception as e:  # noqa: BLE001
            pytest.fail(f"手册 §7.2 教的 `{probe}` 渲染失败：{e}")
```

文件顶部需要 `MANUAL` 路径常量与 `import pytest`：

```python
from pathlib import Path

import pytest

MANUAL = Path(__file__).resolve().parents[2] / "docs" / "user-manual.md"
```

- [ ] **步骤 3：运行测试验证失败**

运行：
```bash
cd backend && .venv/bin/pytest tests/test_manual_consistency.py -q -k context_vars
```
预期：FAIL，`手册 §7.2 教的 client_ip 渲染失败：变量未定义：client_ip`

- [ ] **步骤 4：改手册**

把 `docs/user-manual.md` §7.2 表格里那一行：

```
| `client_ip` | 调用方 IP |
```

改成：

```
| `request.client_ip` | 调用方 IP |
```

- [ ] **步骤 5：运行测试验证通过**

运行：
```bash
cd backend && .venv/bin/pytest tests/test_manual_consistency.py -q -k context_vars
```
预期：PASS。

- [ ] **步骤 6：Commit**

```bash
git add docs/user-manual.md backend/tests/test_manual_consistency.py
git commit -m "fix(manual): §7.2 的 client_ip 改成 request.client_ip（裸写法渲染报错）"
```

---

## 任务 4：函数库新增「上下文变量」分类

**文件：**
- 修改：`backend/app/template/manual.py`
- 测试：`backend/tests/test_template_library.py`（新建）

- [ ] **步骤 1：编写失败的测试**

新建 `backend/tests/test_template_library.py`：

```python
"""函数库面板新增分类（上下文变量 / 控制指令）的守卫。

这两个分类是 2026-10-10 加的：手册 §7 一直在教 `${request.*}`、`$if`、
`${repeat(...)}`，但函数库里一条都没有 —— 用户看得见语法却没法一键插入。

这里守两件事：
1. 每条上下文变量的示例**真的能渲染**（挡住「手册/面板教了个调不通的写法」）
2. 每条控制指令的示例**是合法 JSON**（控制指令是 JSON 结构级的，写坏了
   用户粘进模板才发现）
"""

from __future__ import annotations

import json

from app.template.context import build_default_context
from app.template.engine import render_text
from app.template.manual import list_categories, list_functions


def _ctx():
    """面板「试运行」用的请求上下文。

    body 里放 `rows` 而不是 `items`：字段名叫 `items` 会撞上 `dict.items`
    绑定方法，点号访问取到的是方法不是值（实测 `repeat` 直接报
    「参数必须是整数或数组，收到 builtin_function_or_method」）。
    """
    return build_default_context(
        method="POST", path="/orders/42", headers={"X-Vip": "true"},
        query={"plan": "pro"},
        body='{"amount": 99, "rows": [{"name": "a"}, {"name": "b"}]}',
        client_ip="1.2.3.4", path_params={"id": "42"},
        vars={"project": {"base_url": "https://x"}},
    )


def test_context_and_directive_categories_registered():
    keys = [c["key"] for c in list_categories()]
    assert "context" in keys
    assert "directive" in keys


def test_context_entries_are_non_empty():
    assert len(list_functions("context")) >= 14


def test_context_entries_have_example_without_dollar_wrapper():
    """示例必须是能直接插进模板的 `${...}` 字面量。"""
    for e in list_functions("context"):
        assert e["example"].startswith("${"), e["name"]
        assert e["example"].endswith("}"), e["name"]


def test_every_context_entry_renders():
    ctx = _ctx()
    for e in list_functions("context"):
        render_text(e["example"], ctx)  # 渲染失败直接抛，测试即红


def test_every_directive_example_is_valid_json():
    for e in list_functions("directive"):
        try:
            json.loads(e["example"])
        except json.JSONDecodeError as ex:
            pytest.fail(f"{e['name']} 的示例不是合法 JSON：{ex}\n{e['example']}")


def test_directive_entries_are_snippets_and_context_are_expr():
    """`kind` 决定前端给不给「试运行 / 插入」按钮，标错了就是给错按钮。"""
    for e in list_functions("directive"):
        assert e["kind"] == "snippet", e["name"]
    for e in list_functions("context"):
        assert e.get("kind", "expr") == "expr", e["name"]


def test_then_and_else_have_no_standalone_entries():
    """`{"$else": {...}}` 单独写会**静默渲染成 `{}`**，不能作为可插入条目教出去。

    依据 `json_ast.py:243-247`：`_RESERVED_KEYS` 在普通字段循环里被 continue
    跳过，不报错、什么都不出 —— 比报错更危险。
    """
    names = {e["name"] for e in list_functions("directive")}
    assert "$then" not in names
    assert "$else" not in names
    assert any("$if" in n for n in names), "应保留 $if 条目"


def test_switch_example_is_an_array():
    """`$switch` 的值必须是数组，对象写法会被 `switch_must_be_list` 拒。"""
    for e in list_functions("directive"):
        if "$switch" in e["name"]:
            assert isinstance(json.loads(e["example"])["$switch"], list), e["example"]
```

文件顶部需要 `import pytest`：

```python
from __future__ import annotations

import json

import pytest

from app.template.context import build_default_context
```

- [ ] **步骤 2：运行测试验证失败**

运行：
```bash
cd backend && .venv/bin/pytest tests/test_template_library.py -q
```
预期：FAIL —— `assert "context" in keys`，两个分类都还没注册。

- [ ] **步骤 3：实现 `context_entries()`**

在 `backend/app/template/manual.py` 的 `_FUNCTIONS` 列表之后、
`_FUNCTIONS.extend(faker_method_entries())` 之前插入：

```python
# ---------------------------------------------------------------------------
# 上下文变量
# ---------------------------------------------------------------------------
#
# 手册 §7.2 一直在教这些写法，但函数库里原来一条都没有 —— 用户看得见语法，
# 却得自己手敲。这些**都是 `${...}` 里的合法表达式**（`kind="expr"`），
# 面板的「试运行」「插入」照常给。
#
# 每条的示例都经过 `test_every_context_entry_renders` 真实渲染验证，
# 上下文缺字段的一律用 `default()` 兜底 —— 面板「试运行」直接跑示例，
# 报「变量未定义」就是教了个调不通的写法。

_CONTEXT_ENTRIES: list[FunctionMeta] = [
    {"name": "request.method", "category": "context", "signature": "request.method", "description": "请求方法（GET / POST / …）。", "example": "${request.method}", "returns": "string"},
    {"name": "request.path", "category": "context", "signature": "request.path", "description": "命中的路径，不含 `/mock/{项目码}` 前缀。", "example": "${request.path}", "returns": "string"},
    {"name": "request.client_ip", "category": "context", "signature": "request.client_ip", "description": "调用方 IP。**必须带 `request.` 前缀**，裸写 `client_ip` 会报「变量未定义」。", "example": "${request.client_ip}", "returns": "string"},
    {"name": "request.headers", "category": "context", "signature": "request.headers['X-Xxx']", "description": "请求头，key 大小写不敏感。key 含 `-`、空格或与 dict 方法同名（`items` / `keys` / `values` / `get`）时必须用下标。", "example": "${request.headers['X-Vip']}", "returns": "string"},
    {"name": "request.query", "category": "context", "signature": "request.query.foo", "description": "查询参数 `?foo=1` 里的 `foo`。字段缺失用 `default()` 兜底。", "example": "${request.query.plan}", "returns": "string"},
    {"name": "request.body", "category": "context", "signature": "request.body", "description": "请求体**原始字符串**。", "example": "${request.body}", "returns": "string"},
    {"name": "request.json", "category": "context", "signature": "request.json", "description": "请求体解析成的 JSON 对象；解析失败为 `null`。key 与 dict 方法同名时用下标 `request.json['items']`。", "example": "${request.json.amount}", "returns": "any"},
    {"name": "request.body_json", "category": "context", "signature": "request.body_json", "description": "`request.json` 的别名，二者等价。", "example": "${request.body_json.amount}", "returns": "any"},
    {"name": "request.form", "category": "context", "signature": "request.form.foo", "description": "表单字段（`application/x-www-form-urlencoded`）。", "example": "${default(request.form.username, 'N/A')}", "returns": "string"},
    {"name": "path.x", "category": "context", "signature": "path.<name>", "description": "路径参数。接口 path 写成 `/orders/{id}` 时可读 `${path.id}`。", "example": "${path.id}", "returns": "string"},
    {"name": "path_params.x", "category": "context", "signature": "path_params.<name>", "description": "`path.<name>` 的别名，两种写法等价。", "example": "${path_params.id}", "returns": "string"},
    {"name": "vars.bank.x", "category": "context", "signature": "vars.bank.<name>", "description": "数据银行里捕获的变量。", "example": "${default(vars.bank.token, 'N/A')}", "returns": "string"},
    {"name": "vars.project.x", "category": "context", "signature": "vars.project.<name>", "description": "项目设置里手动定义的变量。", "example": "${vars.project.base_url}", "returns": "string"},
    {"name": "vars.<自定义>.x", "category": "context", "signature": "vars.<命名空间>.<name>", "description": "其他自定义命名空间，与前两者同级。", "example": "${default(vars.my_ns.k, 'N/A')}", "returns": "any"},
]
```

- [ ] **步骤 4：注册分类并跑测试**

`_CATEGORY_LABELS` 里加 `"context": "上下文变量"`（放在 `"faker_lang"` 之后），
并在 `_FUNCTIONS.extend(faker_method_entries())` **之前**加：

```python
_FUNCTIONS.extend(_CONTEXT_ENTRIES)
```

运行：

```bash
cd backend && .venv/bin/pytest tests/test_template_library.py -q
```

预期：`directive` 相关的 5 个用例 FAIL（分类还没注册，属任务 5 的范围）；
`-k "context"` 的用例全 PASS —— 这才是本任务要达到的状态。

- [ ] **步骤 5：Commit**

```bash
git add backend/app/template/manual.py backend/tests/test_template_library.py
git commit -m "feat(functions): 函数库新增「上下文变量」分类（14 条）"
```

---

## 任务 5：函数库新增「控制指令」分类

**文件：**
- 修改：`backend/app/template/manual.py`
- 测试：`backend/tests/test_template_library.py`

- [ ] **步骤 1：编写失败的测试**

在 `backend/tests/test_template_library.py` 追加：

```python
def test_repeat_examples_mention_loop_vars():
    """`${repeat(...)}` 的循环体变量必须写出来，否则用户写了 `${index}` 不知道从哪来。"""
    for e in list_functions("directive"):
        if "repeat" in e["name"]:
            for v in ("index", "total", "first", "last"):
                assert v in e["description"], f"{e['name']} 的说明里没有 {v}"
```

- [ ] **步骤 2：运行测试验证失败**

运行：
```bash
cd backend && .venv/bin/pytest tests/test_template_library.py -q -k "directive"
```

预期：大部分空转假绿（分类还没注册，循环体一次都不跑）。先加一条非空断言
把「循环体不执行 = 断言从不触发」这个坑堵上：

```python
def test_directive_entries_are_non_empty():
    """防「分类没注册 → 循环体一次都不跑 → 下面所有断言假绿」。"""
    assert len(list_functions("directive")) >= 8
```

再跑一次，预期 FAIL：`assert 0 >= 8`。

- [ ] **步骤 3：实现 `directive_entries()`**

在 `backend/app/template/manual.py` 的 `_CONTEXT_ENTRIES` 之后插入：

```python
# ---------------------------------------------------------------------------
# 控制指令
# ---------------------------------------------------------------------------
#
# 这些**不是函数**，是 JSON 结构级的指令：`$if` 单独插到编辑器光标处插进去
# 就是语法错，`/template/try` 也只接受裸表达式、跑不了它们。所以统一标
# `kind="snippet"`，前端据此隐藏「试运行」「插入」按钮，只作参考与复制。
#
# 每条示例都是**可直接粘贴的完整 JSON 片段**，且每条都过了两道守卫：
# `json.loads` 验语法、`render_json` 验指令名与结构真的对（后者能挡住
# 「JSON 合法但指令拼错」——光验语法等于没验）。

_LOOP_VARS = (
    "循环体可用变量：`index`（0 起）、`index1`（1 起）、`total`、"
    "`first`、`last`"
)

_DIRECTIVE_ENTRIES: list[FunctionMeta] = [
    {
        "name": "$set", "category": "directive", "kind": "snippet",
        "signature": '"$set": {"变量名": "表达式"}',
        "description": (
            "声明局部变量，必须是对象的**第一个 key**；后续用 `${变量名}` 引用。"
        ),
        "example": '{"$set": {"n": "${random_int(1, 5)}"}, "count": "${n}"}',
        "returns": "object",
    },
    {
        "name": "$if", "category": "directive", "kind": "snippet",
        "signature": '"$if": "条件表达式"',
        "description": (
            "条件分支，值是**表达式本身**、不要再包 `${...}`。true 走 "
            "`$then`，false 走 `$else`；两者都没写时整个对象被移除。"
            "`$then` / `$else` **不能单独使用** —— `{\"$else\": {...}}` "
            "会被静默丢成 `{}`，不报错。"
        ),
        "example": '{"$if": "request.headers[\'X-Vip\'] == \'true\'", "$then": {"tier": "vip"}, "$else": {"tier": "normal"}}',
        "returns": "object",
    },
    {
        "name": "$switch", "category": "directive", "kind": "snippet",
        "signature": '"$switch": [{"$if": ..., "$then": ...}, ..., {"$else": ...}]',
        "description": (
            "多分支，从上到下取第一个命中的。值**必须是数组**；对象写法会被"
            "校验器拒（`switch_must_be_list`）。全不命中且无 `$else` 时整个"
            "对象被移除。"
        ),
        "example": '{"$switch": [{"$if": "default(request.query.plan, \'\') == \'pro\'", "$then": {"limit": 100}}, {"$else": {"limit": 0}}]}',
        "returns": "object",
    },
    {
        "name": "$raw", "category": "directive", "kind": "snippet",
        "signature": '"$raw": <任意 JSON>',
        "description": "原样输出、绕过模板渲染。优先级最高，写在对象任意位置都生效。",
        "example": '{"literal": {"$raw": "${not_rendered}"}}',
        "returns": "any",
    },
    {
        "name": "${repeat(n)}", "category": "directive", "kind": "snippet",
        "signature": '"${repeat(次数表达式)}"',
        "description": (
            "数组首元素是字符串 `\"${repeat(n)}\"` 标记，后面的元素是循环体"
            f"模板，按次数展开。上限 10000。{_LOOP_VARS}。"
        ),
        "example": '{"items": ["${repeat(3)}", {"i": "${index}"}]}',
        "returns": "list",
    },
    {
        "name": "${repeat(arr, as='x')}", "category": "directive", "kind": "snippet",
        "signature": "\"${repeat(数组表达式, as='变量名')}\"",
        "description": (
            f"遍历数组展开循环体，`as` 指定当前元素的变量名。{_LOOP_VARS}。"
            "数组字段名与 dict 方法同名（`items` / `keys` / `values` / "
            "`get`）时**必须用下标** `request.json['rows']` —— 点号写法取到的"
            "是绑定方法不是值，会报「repeat 参数必须是整数或数组」。"
        ),
        "example": '{"rows": ["${repeat(request.json[\'rows\'], as=\'it\')}", "${it.name}"]}',
        "returns": "list",
    },
    {
        "name": "${repeat(arr)}", "category": "directive", "kind": "snippet",
        "signature": '"${repeat(数组表达式)}"',
        "description": (
            f"遍历数组展开，但不给当前元素起名字，循环体里只能用 index "
            f"系列变量。需要元素本身请用 `as='x'`。{_LOOP_VARS}。"
        ),
        "example": '{"rows": ["${repeat(request.json.rows)}", "${index1}"]}',
        "returns": "list",
    },
    {
        "name": "$${ 转义", "category": "directive", "kind": "snippet",
        "signature": '"$${原样文字}"',
        "description": "输出字面量 `${`，不触发渲染。",
        "example": '{"literal": "$${not_a_placeholder}"}',
        "returns": "string",
    },
]
```

- [ ] **步骤 4：注册分类并跑测试**

`_CATEGORY_LABELS` 里加 `"directive": "控制指令"`，并在
`_FUNCTIONS.extend(_CONTEXT_ENTRIES)` 之后加：

```python
_FUNCTIONS.extend(_DIRECTIVE_ENTRIES)
```

运行：

```bash
cd backend && .venv/bin/pytest tests/test_template_library.py -q
```

预期：全 PASS。8 条 directive 示例已实测确认能渲染出非空结果：
`$set`→`{"count": 1}`、`$if`→`{"tier": "vip"}`、`$switch`→`{"limit": 100}`、
`$raw`→`{"literal": "${not_rendered}"}`、`${repeat(3)}`→3 个元素、
`as='it'`→`{"r": ["a", "b"]}`、`$${`→字面量 `${`。

- [ ] **步骤 5：验证 directive 示例真能渲染（不止是合法 JSON）**

在 `backend/tests/test_template_library.py` 追加：

```python
def test_every_directive_example_renders_in_template():
    """合法 JSON 只是底线 —— 示例还要真的渲染得出东西。

    用 `render_json` 走完整 AST 遍历，覆盖 `$set` / `$if` / `$switch` /
    `$repeat` 的结构处理。`json.loads` 只能验语法，验不了「指令名字写错了
    没有」—— 把 `$raw` 拼成 `$raww` 它照样是合法 JSON，只是不生效。

    上下文里的 body 特意带了 `rows` 字段：数组字段名如果叫 `items`，
    点号写法会撞上 `dict.items` 绑定方法（实测报「repeat 参数必须是整数或
    数组，收到 builtin_function_or_method」），示例必须演示下标写法。
    """
    from app.template.json_ast import render_json

    ctx = build_default_context(
        method="POST", path="/orders/42", headers={"X-Vip": "true"},
        query={"plan": "pro"},
        body='{"amount": 99, "rows": [{"name": "a"}, {"name": "b"}]}',
        client_ip="1.2.3.4", path_params={"id": "42"},
        vars={"project": {"base_url": "https://x"}},
    )
    for e in list_functions("directive"):
        out = render_json(e["example"], ctx)
        assert out.strip() not in ("", "{}"), f"{e['name']} 渲染出空对象: {e['example']}"
```

运行：
```bash
cd backend && .venv/bin/pytest tests/test_template_library.py -q -k directive_example_renders
```
预期：PASS。

- [ ] **步骤 6：Commit**

```bash
git add backend/app/template/manual.py backend/tests/test_template_library.py
git commit -m "feat(functions): 函数库新增「控制指令」分类（8 条 snippet）"
```

---

## 任务 6：前端按 `kind` 分流

**文件：**
- 修改：`frontend/src/api/template.ts`
- 修改：`frontend/src/components/workbench/FunctionLibrary.vue`

- [ ] **步骤 1：给 `FunctionMeta` 加 `kind`**

在 `frontend/src/api/template.ts` 里找到 `FunctionMeta` 接口，加一个可选字段：

```typescript
export interface FunctionMeta {
  /** 函数名，如 `faker.name` / `request.query` / `$if` */
  name: string
  category: string
  signature: string
  description: string
  /** 可直接粘贴进模板的示例片段 */
  example: string
  returns: string
  /**
   * 面板行为开关：
   * - `expr`（缺省）：合法表达式，给「试运行」「插入」两个按钮
   * - `snippet`：JSON 结构级片段（`$if` / `$repeat` 等），**不给按钮** ——
   *   插到光标处插进去就是语法错，`/template/try` 也跑不了
   */
  kind?: 'expr' | 'snippet'
}
```

- [ ] **步骤 2：模板里按 kind 分流**

把 `frontend/src/components/workbench/FunctionLibrary.vue:43-53` 的
`fn-head` 到 `fn-eg` 整块替换为：

```vue
            <div class="fn-head">
              <span class="fn-name">{{ fn.name }}</span>
              <div
                v-if="isSnippet(fn)"
                class="fn-badge"
              >
                片段
              </div>
              <div
                v-else
                class="fn-head-actions"
              >
                <el-button size="small" plain @click="onTry(fn.example)">试运行</el-button>
                <el-button size="small" type="primary" plain @click="onInsert(fn.example)">插入</el-button>
              </div>
            </div>
            <div class="fn-sig">{{ fn.signature }}</div>
            <div class="fn-desc">{{ fn.desc }}</div>
            <component
              :is="isSnippet(fn) ? 'pre' : 'code'"
              class="fn-eg"
              :class="{ 'fn-eg-multi': isSnippet(fn) }"
            >{{ fn.example }}</component>
```

- [ ] **步骤 3：加 `isSnippet` 与样式**

在 `<script setup>` 里，`functionsOf` 函数**之前**插入：

```typescript
/**
 * 该条目是不是「JSON 片段」而不是表达式。
 *
 * 控制指令（`$if` / `$set` / `${repeat(...)}` 等）是**结构级**的：插到编辑器
 * 光标处插进去就是语法错，`/template/try` 也只接受裸表达式、跑不了它们。
 * 所以这类卡片不给按钮，示例改用 <pre> 展示完整多行片段。
 *
 * `kind` 缺失按 expr 处理 —— 后端存量 358 条条目没有这个字段，
 * 行为必须保持不变。
 */
function isSnippet(fn: FunctionMeta): boolean {
  return fn.kind === 'snippet'
}
```

在 `<style scoped>` 里补两条：

```css
/* 片段类条目的「不给按钮」占位标记 */
.fn-badge {
  flex: none;
  font-size: 11.5px;
  color: #909399;
  border: 1px dashed #dcdfe6;
  border-radius: 3px;
  padding: 1px 6px;
  white-space: nowrap;
}
/* 多行 JSON 片段：现有 .fn-eg 是单行样式，直接塞多行 JSON 会挤成一坨 */
.fn-eg-multi {
  white-space: pre;
  overflow-x: auto;
  margin: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
```

- [ ] **步骤 4：类型检查**

运行：
```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```
预期：退出码 0，无输出。

- [ ] **步骤 5：Commit**

```bash
git add frontend/src/api/template.ts frontend/src/components/workbench/FunctionLibrary.vue
git commit -m "feat(ui): 函数库按 kind 分流，snippet 类不给试运行/插入按钮"
```

---

## 任务 7：端到端验证

**文件：** 无改动，只验证。

- [ ] **步骤 1：全量后端测试**

```bash
cd backend
.venv/bin/python scripts/gen_manual_locales.py --check
.venv/bin/pytest tests/test_faker_doc.py tests/test_template_library.py tests/test_manual_consistency.py -q
```

预期：全绿，`--check` 退出码 0。

- [ ] **步骤 2：全量后端测试（防回归）**

```bash
cd backend && .venv/bin/pytest -q
```

预期：全绿。若有失败，确认是不是本次改动引起 —— 本次只碰 `manual.py`、
`faker_doc.py`、两个脚本和测试，不改引擎。

- [ ] **步骤 3：前端类型检查**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```

预期：退出码 0。

- [ ] **步骤 4：确认没有残留旧函数引用**

```bash
grep -rn "marked_writing_markdown_table" backend/ frontend/ docs/ 2>/dev/null
```

预期：无输出。

- [ ] **步骤 5：手册整体校验**

```bash
cd backend && python ../scripts/audit_manual.py
```

预期：PASS。

- [ ] **步骤 6：浏览器手工验证（端口必须是 5173）**

先自检端口，确认只有一个 vite：

```bash
lsof -nP -iTCP -sTCP:LISTEN | grep 517
```

发现多出来的 vite 先杀掉。然后按顺序验：

1. 打开 http://localhost:5173 → 任意项目 → 工作台
2. 点「用户手册」→ 跳到 §8.5：
   - 只有**一张** 93 行语言表，没有「语言标记写法」小节
   - 表头有 `★ 默认` 列，★ 恰好 56 处
   - `en` 那行带 ★，`en_US` 那行不带
   - 没有「常用方法」小节；「三个必须知道的坑」还在
   - 「faker 方法全表（288 个）」下自研 34 条平铺，点 `<summary>` 能展开其余 254 条
3. 打开「函数库」抽屉，tab 里出现「上下文变量」和「控制指令」
4. 「上下文变量」卡片有「试运行」「插入」按钮，点「试运行」能出结果
5. 「控制指令」卡片**没有**按钮，右侧是「片段」灰标，示例是多行 JSON 代码块
6. 手册 §7.2 的调用方 IP 那行是 `request.client_ip`

- [ ] **步骤 7：Commit（如果有遗留修正）**

```bash
git status --short
```

只提交本次相关文件，不碰工作区里其他未提交改动。

---

## 完成标准（Definition of Done）

对照 `AGENTS.md` 的三关：

1. **质疑者审计**：以对抗视角审本次 diff —— `★` 判定与 `by_short()` 是否
   真的同源、★ 数量会不会因为上游加 locale 而失配、`kind` 缺省是否影响存量
   358 条条目、控制指令示例有没有「合法 JSON 但渲染不出东西」的
2. **实际验证**：任务 7 的命令全部跑过并留下证据（命令 + 退出码）
3. **测试工程师测试**：用等价类/边界值补至少 5 个边界用例，建议覆盖：
   - 上游新增 locale 后 ★ 数量守卫是否还成立
   - 单 locale 标记（如 `ja_JP`）的 ★ 行
   - `$${` 转义渲染出字面量 `${`
   - `${repeat(0)}` / `${repeat(arr, as='x')}` 边界
   - `{"$else": {...}}` 单独出现时确实静默变 `{}`（验证测试的立论）
   临时脚本放 /tmp，不污染工作区。