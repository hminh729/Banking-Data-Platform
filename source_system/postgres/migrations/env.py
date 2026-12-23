"""Alembic environment. Migrations are hand-written SQL; there are no ORM models."""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

fileConfig(context.config.config_file_name)

url = os.environ.get("DATABASE_URL")
if not url:
    raise SystemExit("set DATABASE_URL (see .env.example)")
# SQLAlchemy needs the driver name; seed.py (plain psycopg) does not.
url = url.replace("postgresql://", "postgresql+psycopg://", 1)

if context.is_offline_mode():
    context.configure(url=url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
