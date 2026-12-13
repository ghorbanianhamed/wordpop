"""Database engine and session handling (PostgreSQL in production, SQLite for dev/tests)."""

from collections.abc import Iterator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def make_engine(url: str):
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    # pool_pre_ping handles serverless Postgres (Neon) closing idle connections
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)


engine = make_engine(get_settings().database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Any fixed number: the PostgreSQL lock that lets only one copy of the app set up the database.
SCHEMA_LOCK_ID = 7_315_002_026


def init_db(bind=None) -> None:
    """Create new tables and add new columns, in ONE transaction.

    During a deploy, two copies of the app (or the app and the scheduler) can start at the
    same moment. Without care both try to CREATE the same new table and one crashes
    (PostgreSQL: duplicate key ... "pg_type_typname_nsp_index"). So on PostgreSQL the
    transaction first takes an advisory lock: the second copy waits, then finds everything
    already done. The lock is released automatically when the transaction ends, and a
    transaction-level lock also works through connection poolers such as Neon's."""
    from . import models  # noqa: F401  (register models)

    bind = bind or engine
    with bind.begin() as conn:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": SCHEMA_LOCK_ID})
        Base.metadata.create_all(bind=conn)
        _add_missing_columns(conn)


def _add_missing_columns(conn) -> None:
    """create_all() makes new tables but never changes existing ones.
    This adds any new nullable columns to tables that already exist, so an
    existing database keeps working after an upgrade. (Alembic is on the roadmap.)"""
    inspector = inspect(conn)
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        existing = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing or not column.nullable:
                continue
            col_type = column.type.compile(dialect=conn.dialect)
            conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{column.name}" {col_type}'))
    _widen_text_columns(conn, inspector)


def _widen_text_columns(conn, inspector) -> None:
    """Columns that became TEXT in the models (e.g. words.text, to allow sentences and poems)
    are widened in existing PostgreSQL databases. SQLite does not enforce lengths."""
    if conn.dialect.name != "postgresql":
        return
    from sqlalchemy import Text

    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        db_types = {c["name"]: c["type"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            current = db_types.get(column.name)
            if isinstance(column.type, Text) and current is not None and getattr(current, "length", None):
                conn.execute(text(f'ALTER TABLE {table.name} ALTER COLUMN "{column.name}" TYPE TEXT'))
