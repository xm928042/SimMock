"""资源库 URL 判据（单一真源）。

管理端的「创建外链 / 转链接 / 改地址」三条写路径与 AI 助手 V2 的
``asset.create`` / ``asset.update`` 必须判断同一个集合：同一个地址在四条路上
给出不同结论（能建不能改）是用户无法理解的，也是安全边界上最容易漏的一种。

这里只放**形状**（scheme / 空白 / 换行）；「能不能原样上响应头」的字符集
判据在 ``asset_store.url_header_problem``，调用方按各自场景映射文案。
"""
from __future__ import annotations

import re

#: 入库形状：http(s) + 非空白；用 ``\Z`` 而不是 ``$``（后者会在末尾换行前匹配）。
URL_RE = re.compile(r"^https?://[^\s]+\Z", re.IGNORECASE)

#: 形状不合格时的 400 文案（管理端；公开端点的文案口径不同，不要复用）。
URL_SHAPE_MSG = (
    "网址需以 http:// 或 https:// 开头，且不能含空格或换行"
    "（不接受 file/javascript/data 等协议）"
)
