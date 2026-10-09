"""把 faker 的语言表注入 docs/user-manual.md 的 §8.5。

## 为什么要有这个脚本

手册里的「可用假数据语言」是 93 行 + 56 行的两张表，数据源是
`faker_locales.ALL_LOCALES`。手抄进 markdown 必然与代码脱节 —— 上游 Faker
加/删一个 locale，手册就悄悄错了，而**没有任何测试会红**（markdown 里的表格
没人解析）。

所以改成：markdown 里放两个占位标记，脚本按数据源渲染进去。CI 跑
`--check` 就能发现「代码改了但手册没重新生成」。

## 用法

    .venv/bin/python scripts/gen_manual_locales.py          # 写入
    .venv/bin/python scripts/scripts/gen_manual_locales.py --check   # 只校验

`--check` 退出码非 0 表示手册与代码不一致，应重新生成后一并提交。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
MANUAL = REPO / "docs" / "user-manual.md"

sys.path.insert(0, str(BACKEND))

from app.template.faker_doc import (  # noqa: E402
    locale_markdown_table,
    marked_writing_markdown_table,
)

BEGIN = "<!-- faker-locales:begin -->"
END = "<!-- faker-locales:end -->"


def build_block() -> str:
    # ⚠️ 两个生成函数的返回类型**不一样**，别想当然地都 join：
    # - marked_writing_markdown_table() -> list[str]，要 join
    # - locale_markdown_table()        -> str（内部已 join 过），**再 join 会把
    #   每一个字符拆成一行**，手册直接变成 6000+ 行乱码（踩过一次）。
    marks = "\n".join(marked_writing_markdown_table())
    locales = locale_markdown_table()
    return "\n".join([
        BEGIN,
        "",
        "#### 语言标记写法（`${faker_xx}`）",
        "",
        "标记取 locale 代码的语言段（`en_US` → `en`）。93 个 locale 共有 56 个",
        "唯一标记，`${faker_xx}` 指向**其中固定一个** —— 下表的「实际语言」列就是",
        "它真正用的 locale。要精确到某个国家，用 `${faker(\"xx_XX\")}` 显式指定。",
        "",
        marks,
        "",
        "#### 可用假数据语言全表（93 个）",
        "",
        "项目设置里的「假数据语言」下拉就是这张表，可按代码、中文名或自称搜索。",
        "",
        locales,
        "",
        END,
    ])


def main() -> int:
    text = MANUAL.read_text(encoding="utf-8")
    if BEGIN not in text or END not in text:
        print(f"✗ {MANUAL} 里找不到占位标记 {BEGIN} / {END}", file=sys.stderr)
        return 2

    head, rest = text.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    current = text[text.index(BEGIN): text.index(END) + len(END)]

    if "--check" in sys.argv:
        if current != build_block():
            print(
                f"✗ 手册的 faker 语言表与代码不一致：{MANUAL}\n"
                "  修法：.venv/bin/python scripts/gen_manual_locales.py",
                file=sys.stderr,
            )
            return 1
        print("✓ 手册的 faker 语言表与代码一致")
        return 0

    MANUAL.write_text(head + build_block() + tail, encoding="utf-8")
    print(f"✓ 已写入 {MANUAL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())