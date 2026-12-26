from alembic import context

import app.database.models  # noqa: F401  (registra as tabelas)
from app.database.base import Base
from app.database.connection import get_engine

MIGRATION_LOCK = 727_001


def run() -> None:
    if context.is_offline_mode():
        raise SystemExit("Migrations offline não são suportadas; configure DATABASE_URL.")
    with get_engine().connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
        with context.begin_transaction():
            # Impede duas migrations simultâneas.
            connection.exec_driver_sql(f"SELECT pg_advisory_xact_lock({MIGRATION_LOCK})")
            context.run_migrations()


run()
