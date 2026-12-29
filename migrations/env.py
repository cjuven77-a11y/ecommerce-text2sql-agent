"""Alembic 迁移环境：从应用 settings 读取数据库连接。

表结构变更通过 `alembic upgrade head` 应用，替代手写 DDL 脚本。
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine

from app.config import get_settings

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = get_settings()
_db = settings.db
_url = (
    f"postgresql+psycopg://{_db.user}:{_db.password.get_secret_value()}"
    f"@{_db.host}:{_db.port}/{_db.database}"
)


def run_migrations_offline() -> None:
    context.configure(
        url=_url,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=None,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
