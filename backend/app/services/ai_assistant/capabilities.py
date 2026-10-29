"""只读能力的确定性路由（P1：手册 / 跳转 / 项目查询 / 接口查询）。

为什么先做确定性规则而不是直接让模型选工具：同一句话在任何页面必须走
同一套判定（设计 G2）。规则命中不了才落到手册问答，由模型整理答案。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# 别名 → 前端 router 里真实存在的路由名（见 frontend/src/router.ts）。
# 注意：手册没有路由（它是抽屉），所以「打开手册」不在这里——走手册问答。
NAV_ROUTES: dict[str, str] = {
    "项目列表": "projects",
    "审计": "audit",
    "用户管理": "users",
    "设置": "settings",
}

_NAV_VERBS = ("打开", "跳到", "跳转", "去", "看看", "进入")
_QUERY_WORDS = ("哪些", "列表", "我的", "查", "有什么", "多少")


@dataclass(frozen=True)
class Capability:
    name: str
    action: str
    description: str


CAPABILITIES: dict[str, Capability] = {
    "manual_answer": Capability("manual_answer", "read", "按手册回答并给锚点链接"),
    "navigate": Capability("navigate", "read", "跳到指定页面"),
    "query_projects": Capability("query_projects", "read", "列出用户可见的项目"),
    "query_apis": Capability("query_apis", "read", "列出项目内的接口"),
}


@dataclass(frozen=True)
class Plan:
    capability: str
    args: dict[str, Any] = field(default_factory=dict)


def plan_capability(message: str, context: dict[str, Any] | None = None) -> Plan:
    text = (message or "").strip()
    ctx = context or {}
    lowered = text.lower()

    # 1) 导航：动词 + 目标别名同时出现才算（避免「设置怎么配」被当成跳转）
    if any(verb in text for verb in _NAV_VERBS):
        for alias, route in NAV_ROUTES.items():
            if alias in text:
                return Plan("navigate", {"route": route})

    wants_list = any(word in text for word in _QUERY_WORDS)
    # 2) 接口查询优先于项目查询：「这个项目有哪些接口」问的是接口
    if wants_list and ("接口" in text or "api" in lowered):
        return Plan("query_apis", {
            "keyword": text,
            "project_id": ctx.get("project_id"),
        })
    # 3) 项目查询
    if wants_list and "项目" in text:
        return Plan("query_projects", {"keyword": text})
    # 4) 兜底：当手册问答
    return Plan("manual_answer", {"query": text})
