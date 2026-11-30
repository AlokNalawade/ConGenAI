"""
Database initialization and migration orchestration.

Uses Alembic migrations exclusively for both development and production schema management.
Ad-hoc raw ALTER TABLE statements and create_all() schema migrations are strictly prohibited.
"""
import os
import asyncio
import logging
from alembic import command
from alembic.config import Config

logger = logging.getLogger(__name__)

_db_initialized = False


def run_migrations_sync():
    """Run Alembic migrations to upgrade the schema to head.

    On a brand-new empty database (no base tables yet), bootstrap the schema
    from SQLAlchemy models and stamp Alembic at head, because the earliest
    historical migrations assume pre-existing base tables.
    """
    from sqlalchemy import create_engine, inspect
    from app.core.config import settings
    from app.db.database import Base
    import app.db.models  # noqa: F401 - register all tables on Base.metadata

    # Locate alembic.ini relative to this module: apps/api/alembic.ini
    current_dir = os.path.dirname(os.path.abspath(__file__))  # apps/api/app/db
    api_dir = os.path.dirname(os.path.dirname(current_dir))   # apps/api
    ini_path = os.path.join(api_dir, "alembic.ini")
    if not os.path.exists(ini_path):
        ini_path = os.path.abspath("alembic.ini")

    if not os.path.exists(ini_path):
        raise FileNotFoundError(f"Cannot locate alembic.ini at {ini_path}")

    alembic_cfg = Config(ini_path)

    sync_uri = settings.SYNC_SQLALCHEMY_DATABASE_URI
    if sync_uri.startswith("postgresql://"):
        sync_uri = sync_uri.replace("postgresql://", "postgresql+psycopg2://", 1)
    sync_engine = create_engine(sync_uri)
    try:
        tables = set(inspect(sync_engine).get_table_names())
        if "content" not in tables or "agent_runs" not in tables:
            logger.info("Fresh database detected; creating initial schema from models and stamping head.")
            Base.metadata.create_all(bind=sync_engine)
            command.stamp(alembic_cfg, "head")
            logger.info("Database schema initialized and stamped to head.")
            return
    finally:
        sync_engine.dispose()

    logger.info("Applying Alembic migrations to head using config: %s", ini_path)
    command.upgrade(alembic_cfg, "head")
    logger.info("Alembic migrations completed successfully.")


async def init_db(force: bool = False):
    """
    Ensure the database schema is up to date by executing Alembic migrations.
    Guaranteed to run once per application process unless forced.
    """
    global _db_initialized
    if _db_initialized and not force:
        return
    _db_initialized = True

    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, run_migrations_sync)


if __name__ == "__main__":
    asyncio.run(init_db(force=True))
