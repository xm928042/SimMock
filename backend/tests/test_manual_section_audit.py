r"""`scripts/audit_manual.py` 的门禁测试。

## 历史与现状

这个门禁曾经长期是红的（exit 1，`缺 §7.10`）：`audit_manual.py:45` 的判据
`^### (7\.\d+) (.+?)（([a-z-]+)）\s*$` 要求括号里是 ASCII slug，而
`### 7.10 预览区（行号 + 折叠）` 括号里是中文。当时的处理是**如实登记**
（`strict` xfail），不是让它红着不管。

2026-10-29 的 i18n P4 给 §7.10 等 34 个标题补上了 ASCII slug，并把它们的
**旧中文 slug 收进 `ANCHOR_ALIASES`**（前端 `src/utils/manualSlug.ts`），
旧外链仍可跳转 —— 这正是当初写下的解除条件。于是：

- xfail 被摘除，`test_audit_script_exits_zero` 恢复为普通断言；
- 原 `test_missing_7_10_is_pre_existing_not_caused_by_this_branch` 的判据是
  「§7.10 标题与分支起点逐字相同」——该前提随本次修改消失，断言必然红。
  它要守的东西改由 `test_7_10_has_ascii_slug_now` 接管（钉住新 slug 本身）。

旧锚点重定向那一半**不在本文件断言**：别名表是前端对象，由
`frontend/scripts/user-manual-i18n.test.mts` 直接 import 后校验（同语言、无第二次解析）。

## 仍然成立的提醒

本文件**不需要数据库**，但 `tests/conftest.py` 的 `_init_db` 是 `autouse=True`，
每个用例仍会触发一次 `drop_all + create_all`。同一测试库上并发跑另一条 pytest
会撞 MySQL 1684（`Table ... was skipped since its definition is being modified by
concurrent DDL statement`）—— 那不是本文件的回归，串行跑即可。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "audit_manual.py"
MANUAL = ROOT / "docs" / "user-manual.md"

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

    这条防的是「把判据放宽到什么都匹配」——判据一松，门禁绿了但什么也没守住。
    """
    for slug in ("preview", "line-fold", "a", "-"):
        assert SEC_RE.match(f"### 7.10 预览区（{slug}）"), slug
    assert not SEC_RE.match("### 7.10 预览区（行号 + 折叠）")


def test_7_10_has_ascii_slug_now():
    """§7.10 补了 ASCII slug（P4），门禁不再因它而红。

    钉住具体 slug 而不只钉「能匹配」：slug 是 `?` 帮助图标的锚点，改它等于改外链；
    真要改，必须同时把旧值写进 `ANCHOR_ALIASES` 并更新本断言。
    """
    matches = {x.group(1): x.group(3) for x in SEC_RE.finditer(MANUAL.read_text())}
    assert "7.10" in matches, (
        f"§7.10 又匹配不上判据了（标题被改回中文括号？）。当前匹配到的：{sorted(matches)}"
    )
    assert matches["7.10"] == "preview-pane", f"slug 变了：{matches['7.10']!r}"


def test_the_7_13_section_we_added_does_match():
    """资源库 §7.13 **能**被这个门禁的判据匹配。

    「不是本次造成的」与「本次没制造新问题」是两件事：
    只断言前者的话，一个把新章节也写成中文括号括注的改动照样能过。
    """
    matches = {x.group(1): x.group(3) for x in SEC_RE.finditer(MANUAL.read_text())}
    assert "7.13" in matches, (
        f"§7.13 匹配不上 —— 这个门禁**新增**了一个失败。"
        f"当前匹配到的：{matches}"
    )
    assert matches["7.13"] == "assets", f"slug 变了：{matches['7.13']!r}"


def test_audit_script_exits_zero():
    """门禁全绿。

    曾经标 `strict` xfail（§7.10 的中文括号）；P4 补 slug 后它转绿，
    XPASS 提醒的正是「该摘掉 xfail 了」—— 这里就是那次摘除。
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
#   SIMMOCK_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/simmock_test_assets \
#     .venv/bin/pytest tests/test_manual_section_audit.py -q
#
# ⚠️ 不要与另一条 pytest 进程并发跑同一个库（见文件头关于 1684 的说明）。
# --------------------------------------------------------------------------
