import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

from app.config import get_settings
from app.db import Base
import app.models  # noqa: F401  populate metadata


config = context.config
if config.config_file_name is not None:
    # disable_existing_loggers 必须显式关掉：fileConfig 默认 True，会把
    # alembic.ini [loggers] keys（root/sqlalchemy/alembic）里没列到的 logger
    # 全部置 disabled。app.routers.mock 等应用 logger 不在名单里，一旦迁移在
    # 同一进程内跑过（管理命令、测试夹具），这些 logger 就永久失声——
    # 实测表现为 test_post_steps 的 3 个 caplog 断言在整文件单跑时通过、
    # 排在 test_migrations 之后跑就全空（assert '回落' in ''）。
    fileConfig(config.config_file_name, disable_existing_loggers=False)
config.set_main_option("sqlalchemy.url", get_settings().db_url)
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
