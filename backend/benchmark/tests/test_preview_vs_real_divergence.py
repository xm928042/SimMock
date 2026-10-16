"""预览链与真跑链的**已知分歧**——把它们钉住，防止无声扩大。

## 为什么单列一个文件（2026-10-16 第十六轮审计）

AI 助手的修复循环靠**本地试运行**判断模板对不对，生产走 **mock 路由**。两条链路的
上下文必须一致，否则「预览通过但真跑不同」——**用户在预览里看到正常、上线才发现不对**。

审计实测的分界线很清楚：

| 分歧类型 | 例子 | 危险度 |
|---|---|---|
| **报未定义** | `request.headers['X-Vip']`（预览的示例请求没带这个头） | **安全**——AI 会去加 `default()` |
| **有值但值不同** | `request.path`（真跑 `/orders/42`，预览 `/`）<br>`request.client_ip`（真跑 `203.0.113.9`，预览 `127.0.0.1`） | **危险**——模板裸写不报错，预览自信地给出错值 |

本轮 3 个提交（`bd5f02a`/`700f72e`/`c36bd9c`）把 query/headers/path_params 归一化了
（审计实测：真跑 vs 预览不一致 **8/9 → 0/9**，23 条文档写法 **3 条不一致 → 0 条**），
**但没碰 `request.path` / `request.client_ip`**，而且**没有任何守卫拦它们**。

这个文件就是那条缺失的守卫。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from app.services.ai_assist import _build_validation_context  # noqa: E402
from app.template.engine import render_text  # noqa: E402

#: 预览链的默认示例请求（前端 `AiAssistDrawer.vue` 发过来的形态）
_PREVIEW_CTX = {"method": "GET", "path": "/", "headers": {}, "query": {}}


def _preview(tpl: str, **kw):
    ctx = dict(_PREVIEW_CTX)
    ctx.update(kw)
    return render_text(tpl, _build_validation_context(ctx, None))


def test_known_divergent_fields_are_pinned() -> None:
    """把「有值但值不同」的两个字段**钉住当前行为**。

    ⚠️ 这条**不是在守卫正确性**，是在守卫**知情**：
    - 如果将来有人修好（让预览给 undefined 或真实值），这条会红 → 提醒更新注释与文档；
    - 如果将来分歧**扩大**（新增第三个这类字段），也提醒补进来。

    真正的修法（未做，属前端/产品决策）：预览的示例请求应当**默认取该接口的真实
    path 模板**（如 `/orders/{orderId}`）而不是 `/`；`client_ip` 则应给 `undefined`
    而不是硬编码 `127.0.0.1`——**未知就报未定义（fail-safe），不要编一个值**。

    **第十七轮审计补**：同类分歧还有一个 `path_params.*`（预览用前端占位 `'1'`、
    真跑是真实路径参数），我第一版只钉了两个字段、漏了它——**同一个「一个样本堵不住一类」**。
    """
    # request.path：预览给 '/'，真跑给真实路径
    assert _preview("${request.path}") == "/"
    # request.client_ip：预览硬编码 127.0.0.1
    assert _preview("${request.client_ip}") == "127.0.0.1"
    # path_params：预览用前端占位 '1'，真跑是真实路径参数（第十七轮审计补：
    # 它与我原先钉的两个字段是**同类分歧**，我漏了它）
    assert _preview("${path_params.id}", path_params={"id": "1"}) == "1"


def test_unknown_fields_fail_safe_as_undefined() -> None:
    """反向守卫：**预览不知道的字段必须报未定义**，不许编值。

    这是「危险 / 安全」的分界线。缺 headers/query 时预览报未定义 → AI 会去加
    `default()` → 这是**正确**的修复动作。若哪天改成「给个默认值」，这条会红。
    """
    from app.template.errors import TemplateRenderError

    for tpl in ("${request.headers['X-Nope']}", "${request.query.nope}",
                "${request.json.nope}"):
        with pytest.raises(TemplateRenderError):
            _preview(tpl)


def test_normalized_containers_agree_with_real_http_semantics() -> None:
    """归一化后的容器必须是**字符串**语义（与真实 HTTP 一致）——审计实测的那 8/9 条。

    真跑侧的值永远是 str（HTTP 头/query 参数都是文本），预览侧必须对齐。
    改前预览会给 int/bool/list，导致 `${request.query.flag == 'true'}` 真跑 true、
    预览 false。
    """
    out = _preview("${request.query.flag == 'true'}", query={"flag": "true"})
    assert out == "true", f"预览与真跑的字符串语义不一致：{out!r}"
    # 数字也要是字符串（真跑侧如此）
    assert _preview("${request.query.n}", query={"n": 2}) == "2"
    assert _preview("${request.headers['X-N']}", headers={"X-N": 1}) == "1"
