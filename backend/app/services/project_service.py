"""项目创建业务用例。

该服务只负责创建项目的业务写入：校验、构造、flush 和创建。
事务提交、ORM refresh、CORS 缓存失效以及调用方的授权边界由入口保留。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import I18nValueError
from app.i18n import default_faker_locale_for, resolve_request_locale
from app.models.project import Project
from app.models.user import User
from app.schemas.project import ProjectCreate, ProjectRead
from app.services.audit_writer import write_audit
from app.template import faker_locales


class ProjectCodeExistsError(I18nValueError):
    """项目编码已被占用。"""

    def __init__(self, code: str):
        super().__init__(
            "errors.project.codeExists",
            f"项目编码 {code} 已存在",
            p1=str(code),
        )


class UnsupportedFakerLocaleError(I18nValueError):
    """项目使用了 Faker 不支持的语言。"""

    def __init__(self, locale: str):
        super().__init__(
            "errors.project.unsupportedFakerLocale",
            f"不支持的假数据语言 {locale!r}；"
            f"可用值见 GET /api/v1/template/faker/locales"
            f"（共 {len(faker_locales.ALL_LOCALES)} 个）",
            p1=repr(locale),
            p2=str(len(faker_locales.ALL_LOCALES)),
        )


def _require_supported_faker_locale(locale: str) -> None:
    if not faker_locales.is_supported(locale):
        raise UnsupportedFakerLocaleError(locale)


async def create_project(
    session: AsyncSession,
    *,
    body: ProjectCreate,
    owner: User,
    accept_language: str | None = None,
) -> Project:
    """创建项目并写入创建，但不提交事务。"""
    exists = await session.scalar(
        select(Project.id).where(Project.code == body.code)
    )
    if exists is not None:
        raise ProjectCodeExistsError(body.code)

    # 保持人工入口的旧口径：重复 code 优先于 locale 校验；纯空白按当前语言默认值处理。
    locale = (body.faker_locale or "").strip()
    if locale:
        _require_supported_faker_locale(locale)
        effective_faker_locale = locale
    else:
        ui_locale = resolve_request_locale(
            user_locale=getattr(owner, "locale", None),
            accept_language=accept_language,
        )
        effective_faker_locale = default_faker_locale_for(ui_locale)

    project = Project(
        code=body.code,
        name=body.name,
        description=body.description,
        global_headers=body.global_headers,
        cors_origins=body.cors_origins,
        fallback_upstream=body.fallback_upstream,
        record_misses=body.record_misses,
        is_public=body.is_public,
        faker_locale=effective_faker_locale,
        log_retention_days=body.log_retention_days,
        owner_id=owner.id,
    )
    session.add(project)
    await session.flush()

    snapshot = ProjectRead.model_validate(project).model_dump(mode="json")
    await write_audit(
        session,
        project_id=project.id,
        user=owner,
        action="create",
        resource_type="project",
        resource_id=project.id,
        resource_name=project.name,
        snapshot_before=None,
        snapshot_after=snapshot,
    )
    return project
