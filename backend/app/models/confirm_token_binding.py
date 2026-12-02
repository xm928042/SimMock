"""删除票据的版本绑定：跨请求 typed 漂移分类的载体。

删除票据的上下文摘要是**整体哈希**：票据对不上时，服务端无法反解
「变的是目标版本还是内容」。早期旧协议票还能靠「旧上下文形状已知」
再算一次来分类；新协议票（上下文含版本段）一旦失配，原本只能全部报
通用拒绝。这张表在**签票时**记下服务端当时读到的版本列表，于是执行期
可以用「签发时的版本段」重建上下文、跑一次无副作用的 ``check_shape``：

- 重建通过 → 缺的只是当前版本 vs 签发版本 → typed 漂移（票据不消费）；
- 重建也失败 → 内容/影响范围也变了 → 沿用通用拒绝。

存 ``sha256(token)`` 而不是原文：原文已由 ``simmock_confirm_token_uses``
承担重放判重，本表只用于分类；即使本表泄露，拿到的也不是可用票据。
``versions_json`` **只在服务端分类时读取，绝不进任何响应体**。

时间列用 BIGINT 存 epoch 秒（与 ``ConfirmTokenUse`` 同口径）：健康检查与
GC 只做整数比较，MySQL / SQLite 逐字一致。生命周期与票据 TTL 相同
（600s），由 ``confirm_token.gc_bindings`` 顺手清理。
"""

from __future__ import annotations

from sqlalchemy import BigInteger, CHAR, Column, Text

from app.db import Base


class ConfirmTokenBinding(Base):
    """票据 → 签发时目标版本列表（一次性写入，只读分类）。"""

    __tablename__ = "simmock_confirm_token_bindings"

    #: sha256(票据原文) 的十六进制串（64 字符）。主键即身份：同一张票
    #: 重复绑定只保留第一次（nonce 保证票据字节唯一，正常路径不会重复）。
    token_digest = Column(CHAR(64), primary_key=True)
    #: JSON 数组（与 sorted(set(target_ids)) 逐位对齐的版本事实）。
    versions_json = Column(Text, nullable=False)
    #: epoch 秒；GC 删除 expires_at < now 的行。
    expires_at = Column(BigInteger, nullable=False, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ConfirmTokenBinding({self.token_digest[:8]}…)>"
