"""Alembic environment. Runs on the connection handed over by Database.create_all()
(config.attributes["connection"]), or standalone: alembic -c database/alembic.ini upgrade head."""
from alembic import context
from sqlalchemy import create_engine

from database.models import Base

config = context.config
target_metadata = Base.metadata


def run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata,
                      render_as_batch=connection.dialect.name == "sqlite", compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


conn = config.attributes.get("connection")
if conn is not None:
    run(conn)
else:
    from core.config import get_settings
    url = get_settings().database_url.replace("+asyncpg", "+psycopg").replace("+aiosqlite", "")
    with create_engine(url).connect() as c:
        run(c)
        c.commit()
