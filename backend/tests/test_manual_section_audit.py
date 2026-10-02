r"""`scripts/audit_manual.py` 的门禁测试（2026-09-30 验收轮新增）。

## 这份文件要解决什么

`scripts/audit_manual.py` **本来就是红的**（exit 1，`缺 §7.10`）。
账本（任务 12）把它登记为「不是本次改动造成的」，但**只有文字说明、没有测试**，
所以下一个跑它的人仍然只能靠读账本才知道这件事 —— 而账本是 session 本地的、
被 gitignore 的。**登记在 gitignore 的文件里的结论等于没有结论。**

本文件把那个结论变成**可执行的门禁**：

1. `test_audit_script_exits_zero`：断言门禁本身是绿的。**本轮不修 §7.10 的标题**
   （它是对外锚点，改标题等于改 URL，见下方说明），所以本条**如实标 xfail** ——
   记着失败、记着为什么、且一旦有人修了 §7.10 就会变成 XPASS 提醒复审。
2. `test_missing_7_10_is_pre_existing_not_caused_by_this_branch`：证明它与本分支无关。
3. `test_the_7_13_section_we_added_does_match`：证明本分支**没有给这个门禁新增失败** ——
   这是「不是我造成的」与「我没制造新问题」两件不同的事，必须分别断言。

## 为什么不顺手修 §7.10

`audit_manual.py:45` 的判据是 `^### (7\.\d+) (.+?)（([a-z-]+)）\s*$`，
要求括号里是 slug。`### 7.10 预览区（行号 + 折叠）` 的括号里是中文，
所以匹配不上。改成 `（preview）` 就能过，但**那个 slug 是对外锚点**：
`AppShell.vue` / 手册目录 / 用户书签 / 文档站链接都指向它。

改它 = 破坏已有外链，而本轮的问题是「资源库端到端验收」，不是「重排手册锚点」。
正确顺序是：先在手册里保留旧锚点做重定向、再改 slug —— 那是独立的文档任务。

⚠️ 因此这个门禁**在可预见的时间内都会是红的**。一个长期红的门禁会训练人忽略它，
所以这里用 xfail 显式登记，并写清解除条件，而不是让它红着不管。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "audit_manual.py"
MANUAL = ROOT / "docs" / "user-manual.md"

# 本文件**不需要数据库**，也不碰 `session` fixture。
#
# ⚠️ 但 `tests/conftest.py` 的 `_init_db` 是 `autouse=True`，所以即使不声明
# `session`，本文件的每个用例仍会触发一次 `drop_all + create_all`。而同一测试库
# 里若还有另一条 pytest 进程在跑（全量回归与本文件并行是本项目的常态），
# MySQL 会报 `1684 Table ... was skipped since its definition is being modified
# by concurrent DDL statement` —— 实测踩到过：那 2 个 error 与本文件内容无关，
# 但它们会让人以为这份新测试有问题。
#
# 而 `conftest.py` 自己的注释已经把这条写明了：「并发多个进程跑同一库会大面积
# 假失败，非代码回归」。所以正确做法**不是**在这里硬扛，而是**串行跑**
# （见本文件末尾的运行说明）。用 pytestmark 去关掉 autouse fixture 反而更脆：
# 那要 monkeypatch conftest 的作用域，是为一份纯文本测试引入的耦合。
#
# ⚠️ 顺带一条：`conftest.py:26` 的建议命令用 **root** 连接、并推荐**全新空库** ——
# `mockuser` 在 MySQL 8.0.44 的高频 DDL 下会触发 1684 误报。本轮用 mockuser
# 跑未撞上（单进程），但那只是运气，撞上时应改用 root + 空库。
#

# 与 audit_manual.py 里那份**逐字相同**（独立抄一份：import 那个脚本会把它的
# 内部变量暴露成可被误改的公共契约，那比复制一份更容易分叉）。
SEC_RE = re.compile(r"^### (7\.\d+) (.+?)（([a-z-]+)）\s*$", re.M)
NEEDED = {"7.10", "7.1", "7.9"}


def _run_audit() -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=ROOT,
        capture_output=True, text=True, timeout=120,
    )


def test_the_regex_requires_an_ascii_slug():
    """判据本身的行为：括号里必须是 `[a-z-]+`。

    这是「§7.10 匹配不上」的**机制**，不写下来就只能靠猜。实测逐个 slug：
    `preview` / `line-fold` / `a` / `-` 匹配；含中文的（`行号 + 折叠`）不匹配。
    """
    for slug in ("preview", "line-fold", "a", "-"):
        assert SEC_RE.match(f"### 7.10 预览区（{slug}）"), slug
    assert not SEC_RE.match("### 7.10 预览区（行号 + 折叠）")


def test_missing_7_10_is_pre_existing_not_caused_by_this_branch():
    """§7.10 的标题在本分支**一个字都没改**。

    判据是「与分支起点 f08b0a0 逐字相同」，不是「我记得没改」——
    拿 git 的输出当证据，正是本项目反复要求的那件事。
    """
    base = subprocess.run(
        ["git", "show", "f08b0a0:docs/user-manual.md"],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert base.returncode == 0, "拿不到分支起点的手册（git 历史不完整？）"
    pat = re.compile(r"^### 7\.10.*$", re.M)
    old = pat.search(base.stdout)
    new = pat.search(MANUAL.read_text())
    assert old and new, "两版都该有 §7.10 标题"
    assert old.group(0) == new.group(0), (
        f"§7.10 标题被改了：{old.group(0)!r} -> {new.group(0)!r}。"
        f"若是有意的，说明它就是本分支引入的失败。"
    )


def test_the_7_13_section_we_added_does_match():
    """本分支新增的 §7.13（资源库）**能**被这个门禁的判据匹配。

    「不是本次造成的」与「本次没制造新问题」是两件事：
    只断言前者的话，一个把新章节也写成中文括号括注的改动照样能过。
    """
    matches = {x.group(1): x.group(3) for x in SEC_RE.finditer(MANUAL.read_text())}
    assert "7.13" in matches, (
        f"§7.13 匹配不上 —— 本分支给这个门禁**新增**了一个失败。"
        f"当前匹配到的：{matches}"
    )
    assert matches["7.13"] == "assets", f"slug 变了：{matches['7.13']!r}"


@pytest.mark.xfail(
    reason=(
        "§7.10 标题的括号里是中文（行号 + 折叠），而 audit_manual.py:45 的判据 "
        "要求 `[a-z-]+`。这是本分支之前就存在的红。修它要改对外锚点 slug，"
        "属于独立的文档任务（需先做旧锚点重定向）。"
    ),
    strict=True,
)
def test_audit_script_exits_zero():
    """门禁全绿。

    `strict=True` 的用意：xfail 变成 XPASS（有人修好了）时 pytest 会**失败**，
    提醒把 xfail 摘掉 —— 否则一个「已修好但标记还在」的 xfail 会永久隐藏
    那次修复。这是本项目「靠记性无效，改成门禁」那条结论的又一次应用。
    """
    r = _run_audit()
    assert r.returncode == 0, (
        f"audit_manual.py exit {r.returncode}：\n"
        f"stdout:\n{r.stdout}\nstderr:\n{r.stderr}"
    )


# --------------------------------------------------------------------------
# 运行说明（放在文件末尾而不是只在报告里 —— 「怎么跑」也是内容）
#
#   cd backend
#   MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets \
#     .venv/bin/pytest tests/test_manual_section_audit.py -q -rxX
#
# `-rxX` 是**必须的**：本文件有一条预期 xfail，不打印它就看不出「红是已登记的
# 还是新冒出来的」。跑全量回归时也建议带 `-rxX`。
#
# ⚠️ 不要与另一条 pytest 进程并发跑同一个库（见文件头关于 1684 的说明）。
# --------------------------------------------------------------------------