import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.models.user import User
from app.models.project import Project, ProjectMember
from app.security import hash_password


@pytest.mark.asyncio
async def test_project_with_member(session):
    u = User(username="bob", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()

    p = Project(code="demo", name="Demo", owner_id=u.id, base_path="/", is_public=False)
    session.add(p)
    await session.commit()

    other = User(username="carol", password_hash=hash_password("p"))
    session.add(other)
    await session.commit()

    m = ProjectMember(project_id=p.id, user_id=other.id)
    session.add(m)
    await session.commit()

    found = (await session.execute(select(Project).where(Project.code == "demo"))).scalar_one()
    assert found.owner_id == u.id
    members = (
        await session.execute(
            select(ProjectMember).where(ProjectMember.project_id == p.id)
        )
    ).scalars().all()
    assert len(members) == 1
    assert members[0].user_id == other.id


@pytest.mark.asyncio
async def test_project_code_unique(session):
    u = User(username="x", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    session.add(Project(code="same", name="A", owner_id=u.id))
    await session.commit()
    session.add(Project(code="same", name="B", owner_id=u.id))
    with pytest.raises(IntegrityError):
        await session.commit()
