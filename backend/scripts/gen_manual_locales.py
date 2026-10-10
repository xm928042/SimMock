"""把 faker 的语言表注入 docs/user-manual.md 的 §8.5。

## 为什么要有这个脚本

手册 §8.5 里的「可用假数据语言」全表与「faker 方法全表」原先都是手写的，
数据源是 `faker_locales.ALL_LOCALES` 与 `faker_doc._public_methods()` 的反射。
手抄进 markdown 必然与代码脱节 —— 上游 Faker 加/删一个 locale 或方法，
手册就悄悄错了，而**没有任何测试会红**（markdown 里的表格没人解析）。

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

from app.template import faker_locales  # noqa: E402
from app.template.faker_doc import (  # noqa: E402
    faker_method_markdown_tables,
    locale_markdown_table,
)

BEGIN = "<!-- faker-locales:begin -->"
END = "<!-- faker-locales:end -->"


def build_block() -> str:
    # ⚠️ 注意两个生成函数的返回类型**不一样**，别想当然地都 join：
    # - faker_method_markdown_tables() -> (list[str], list[str])，要 join
    # - locale_markdown_table()       -> str（内部已 join 过），**再 join 会把
    #   每一个字符拆成一行**，手册直接变成 6000+ 行乱码（踩过一次）。
    #
    # ⚠️ 标题里的**所有数字都从数据源算**，一个字面量都不写死：上游 Faker
    # 加删一个方法/locale 后重新生成，标题必须自己跟着变。写死的话
    # `--check` 会「发现不一致 → 重新生成 → 又变绿」，而手册里留着一个错的
    # 数字 —— 正是这个脚本要消灭的那类手抄漂移。
    common, rest = faker_method_markdown_tables()
    locales = locale_markdown_table()
    # 每段表头 + 分隔线各占 2 行（两段共 4 行），不是数据行。
    common_n, rest_n = len(common) - 2, len(rest) - 2
    methods_n = common_n + rest_n
    locale_n = len(faker_locales.ALL_LOCALES)
    mark_n = len({loc.short for loc in faker_locales.ALL_LOCALES})
    return "\n".join([
        BEGIN,
        "",
        f"#### 可用假数据语言全表（{locale_n} 个）",
        "",
        "项目设置里的「假数据语言」下拉就是这张表，可按代码、中文名或自称搜索。",
        "",
        f"标记取 locale 代码的语言段（`en_US` → `en`）。{locale_n} 个 locale 共 {mark_n} 个",
        "唯一标记，同一标记下有多个 locale 时，`${faker_xx}` 固定解析到**带 ★ 的",
        "那一行**；要精确到某个国家，用 `${faker(\"xx_XX\")}` 显式指定。",
        "",
        locales,
        "",
        f"#### faker 方法全表（{methods_n} 个）",
        "",
        "下面列的是「Faker 假数据」分类的全集，与工作台右侧「函数库」抽屉",
        "逐条对应，每条都能点「试运行」看到真实输出。",
        "",
        f"自研中文方法（模板里最常用，{common_n} 个）：",
        "",
        "\n".join(common),
        "",
        "<details>",
        f"<summary>其余 {rest_n} 个 Faker 官方方法（点击展开）</summary>",
        "",
        "\n".join(rest),
        "",
        "</details>",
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
                f"✗ 手册的 faker 区块（语言表 + 方法表）与代码不一致：{MANUAL}\n"
                "  修法：.venv/bin/python scripts/gen_manual_locales.py",
                file=sys.stderr,
            )
            return 1
        print("✓ 手册的 faker 区块（语言表 + 方法表）与代码一致")
        return 0

    MANUAL.write_text(head + build_block() + tail, encoding="utf-8")
    print(f"✓ 已写入 {MANUAL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())