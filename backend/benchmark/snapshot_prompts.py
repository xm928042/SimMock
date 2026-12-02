"""一次性脚本：冻结当前 build_system_prompt 的输出，作为段落化重构的守卫。

用法：cd backend && .venv/bin/python benchmark/snapshot_prompts.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from app.services.ai_assist import build_system_prompt  # noqa: E402

OUT = Path(__file__).resolve().parent / "tests" / "golden_prompts.json"

# 覆盖：中/英 × json/text × 有/无函数详情与知识命中
COMBOS = [
    {"intent": "注册响应，返回 username 并拼接欢迎语", "ui_lang": "zh", "mode": "json"},
    {"intent": "按请求体数量生成订单列表", "ui_lang": "zh", "mode": "json"},
    {"intent": "根据请求头 X-Vip 判断会员等级", "ui_lang": "zh", "mode": "json"},
    {"intent": "用 $switch 写套餐限制", "ui_lang": "zh", "mode": "json"},
    {"intent": "做个登录页", "ui_lang": "zh", "mode": "text"},
    {"intent": "register response with username", "ui_lang": "en", "mode": "json"},
    # en + text：英文模式的登录页示例（2026-10-31 D20），没有这条快照就锁不住
    {"intent": "make a login page", "ui_lang": "en", "mode": "text"},
    {"intent": "", "ui_lang": "zh", "mode": "json"},
]


def main() -> None:
    out = []
    for c in COMBOS:
        out.append({**c, "prompt": build_system_prompt(
            intent=c["intent"], ui_lang=c["ui_lang"], mode=c["mode"])})
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已冻结 {len(out)} 条快照 → {OUT}")


if __name__ == "__main__":
    main()
