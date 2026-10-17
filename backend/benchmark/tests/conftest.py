"""benchmark 守卫的**独立运行环境**（2026-10-17 跨会话复核）。

⚠️ 为什么需要：这些守卫 import 应用模块（`app.services.ai_assist` → `app.config`），
而 `Settings()` 从环境变量或 **cwd 的 `.env`** 读配置。用 `git archive` / `git worktree`
出来的干净树没有 `.env`，单跑某个文件时会在 **collection 阶段**报
`db_url/jwt_secret required` —— 而 `pytest -q` 的摘要里 "1 error during collection"
和 "0 failed" 在 `grep FAILED` 下**长得一样**，很容易把"测试没跑"误读成"守卫全绿"。

这里只给**构造 Settings 所需的最小值**：benchmark 守卫是纯逻辑测试，不连库。
（真实测试库的连接串仍由 `tests/conftest.py` 管 —— 它只认 `MOCKAPI_TEST_DB_URL`，
刻意忽略 `MOCKAPI_DB_URL`，防止把每用例清库打到开发库上，见那边的长注释。）
"""

import os

# `setdefault`：不覆盖调用者已经设好的值（本地 shell / CI 里可能是真的配置）。
os.environ.setdefault(
    "MOCKAPI_DB_URL",
    # 语法合法、端口不可达 —— 这些用例不会建立连接，只要求 Settings() 能构造。
    "mysql+aiomysql://bench:bench@127.0.0.1:1/bench_none",
)
os.environ.setdefault(
    "MOCKAPI_JWT_SECRET", "benchmark-only-jwt-secret-0123456789abcdef"
)
