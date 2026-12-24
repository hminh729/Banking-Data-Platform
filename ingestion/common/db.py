"""Kết nối PostgreSQL. Không truyền gì thì dùng DATABASE_URL trong .env (nơi có schema meta);
database nguồn khác thì truyền chuỗi kết nối vào.

autocommit: mỗi câu lệnh tự lưu ngay. Giờ luôn là UTC để file không lệch múi giờ.
"""

from __future__ import annotations

import psycopg

from ingestion.common.config import env


def connect(dsn: str | None = None) -> psycopg.Connection:
    """Kết nối autocommit, múi giờ UTC. Muốn gộp nhiều lệnh thì dùng conn.transaction()."""
    return psycopg.connect(dsn or env("DATABASE_URL"), autocommit=True,
                           options="-c timezone=UTC")
