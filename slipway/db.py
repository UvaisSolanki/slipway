import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from . import config


def connect() -> psycopg.Connection:
    return psycopg.connect(config.DATABASE_URL, autocommit=True, row_factory=dict_row, connect_timeout=5)


def migrate():
    """Create anything missing. Waits for the database, and is safe to run from several processes."""
    for attempt in range(30):
        try:
            conn = connect()
            break
        except psycopg.OperationalError:
            if attempt == 29:
                raise
            time.sleep(1)
    with conn, conn.transaction():
        conn.execute("select pg_advisory_xact_lock(1)")
        conn.execute((Path(__file__).parent / "schema.sql").read_text())
