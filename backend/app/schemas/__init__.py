"""Pydantic schemas 聚合导出。

所有请求/响应的 DTO 都在 schemas/ 下，与 ORM 模型解耦：
- ORM 模型放 app/models/，反映 DB 表结构
- Schema 放 app/schemas/，反映 API 输入输出契约
"""
