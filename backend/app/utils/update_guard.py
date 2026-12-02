"""更新接口的「显式 null」守卫。

Pydantic 里可空字段写成 ``T | None`` 后，"没传" 与 "显式传 null" 被
``model_dump(exclude_unset=True)`` 区分得很清楚：前者不在 dict 里，后者在。
非空列一旦被 setattr(None)，SQLAlchemy 会一路走到数据库 NOT NULL 约束，

这里在写库前统一拦成 400（带 ``errors.ai.fieldRequired`` 结构化键），
只检查请求里出现的键，因此不会影响"不传即不改"的语义。
"""

from __future__ import annotations

from app.errors import AppError, ErrorCode


def reject_explicit_nulls(
    data: dict, fields: dict[str, tuple[str, str]],
) -> None:
    """``data`` 中出现的、值为 None 的非空字段 → 400。

    ``fields``：字段名 → ``(中文标签, 英文标签)``，用于文案与双语 i18n 参数。
    英文缺失时显式落成 ``field``，绝不把中文标签塞进英文模板。
    """
    for key, labels in fields.items():
        if key in data and data[key] is None:
            label, label_en = labels
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"{label}不能为空（或全空白）",
                key="errors.ai.fieldRequired",
                params={"p1": str(label), "p1_en": str(label_en or "field")},
            )
