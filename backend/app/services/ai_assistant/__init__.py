"""全局 AI 助手服务包（设计：AI 助手统一入口）。

与 ``app/services/ai_assist.py`` 的分工：
- ``ai_assist`` 是项目工作台里的生成逻辑（模板 / SQL），保持原样；
- 本包是**全局**助手的能力层：会话、手册检索、能力路由、查询、回合执行。

所有按 id 读取会话的入口都必须带 ``user_id`` 过滤（见 conversations.py）。
"""
