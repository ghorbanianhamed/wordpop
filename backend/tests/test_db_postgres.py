"""Start-up on PostgreSQL when several copies of the app start at once (a deploy).

Needs a real PostgreSQL, so it only runs when TEST_POSTGRES_URL is set, e.g.
    TEST_POSTGRES_URL=postgresql://postgres@localhost:5432/wordpop_test pytest tests/test_db_postgres.py
The database is emptied first.
"""

import os
import threading

import pytest
from sqlalchemy import inspect, text

from app.config import Settings
from app.db import init_db, make_engine

URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set TEST_POSTGRES_URL to run PostgreSQL tests")


def test_copies_starting_together_dont_crash():
    url = Settings._normalize_db_url(URL)
    admin = make_engine(url)
    with admin.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))

    copies, errors = 6, []
    barrier = threading.Barrier(copies)

    def start_copy():
        engine = make_engine(url)  # each copy has its own connections, like separate processes
        try:
            barrier.wait()
            init_db(engine)
        except Exception as exc:  # noqa: BLE001 - collect, then assert below
            errors.append(repr(exc))
        finally:
            engine.dispose()

    threads = [threading.Thread(target=start_copy) for _ in range(copies)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    tables = set(inspect(admin).get_table_names())
    assert {"users", "words", "plus_codes", "plus_code_redemptions", "word_images"} <= tables
    admin.dispose()
