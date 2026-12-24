"""Database tạm cho test (tạo rồi xóa). Cần DATABASE_URL và PostgreSQL đang chạy.

Test không đụng tới dữ liệu của finbank và luôn ghi file vào thư mục tạm, không lên R2."""

import os
import subprocess
import uuid

import pytest
from psycopg import conninfo, sql

from ingestion.common.db import connect


@pytest.fixture(scope="module")
def dsn():
    base = os.environ.get("DATABASE_URL")
    if not base:
        pytest.skip("DATABASE_URL is not set")
    name = f"finbank_test_{uuid.uuid4().hex[:8]}"
    with connect(base) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            url = base.rsplit("/", 1)[0] + f"/{name}"
            assert conninfo.conninfo_to_dict(url)["dbname"] == name
            subprocess.run(["alembic", "upgrade", "head"], check=True,
                           env={**os.environ, "DATABASE_URL": url}, capture_output=True)
            yield url
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def conn(dsn):
    with connect(dsn) as connection:
        connection.execute("TRUNCATE meta.checkpoints, meta.files, meta.runs")
        yield connection
