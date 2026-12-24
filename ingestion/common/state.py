""""Sổ theo dõi" của ingestion, nằm trong 3 bảng của schema meta:
    meta.runs          mỗi lần chạy: đang chạy, thành công hay lỗi
    meta.files         danh sách file đã lưu
    meta.checkpoints   mỗi bộ dữ liệu đã lấy đến đâu

Chỉ runner.py gọi các hàm ở đây, theo thứ tự:
    lock -> start_run -> get_checkpoint -> commit_batch (mỗi file một lần) -> finish_run -> unlock
"""

from __future__ import annotations

from datetime import date

import psycopg
from psycopg.types.json import Jsonb


class AlreadyRunning(Exception):
    """Đang có tiến trình khác chạy cùng bộ dữ liệu."""


def lock(conn: psycopg.Connection, dataset: str) -> None:
    """Giữ advisory lock cho một bộ dữ liệu, để hai lần chạy không giẫm lên nhau."""
    if not conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))",
                        (f"ingestion:{dataset}",)).fetchone()[0]:
        raise AlreadyRunning(dataset)


# Trả khóa khi chạy xong hoặc lỗi.
def unlock(conn: psycopg.Connection, dataset: str) -> None:
    conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (f"ingestion:{dataset}",))


def start_run(conn: psycopg.Connection, run_id: str, dataset: str) -> None:
    """Ghi một lần chạy mới. Lần chạy cũ còn RUNNING là đã chết giữa chừng (đang giữ lock)."""
    conn.execute("""UPDATE meta.runs SET status = 'FAILED', finished_at = now(),
                           error = 'interrupted'
                     WHERE dataset = %s AND status = 'RUNNING'""", (dataset,))
    conn.execute("INSERT INTO meta.runs (run_id, dataset, status) VALUES (%s, %s, 'RUNNING')",
                 (run_id, dataset))


# Đóng lần chạy: SUCCESS, hoặc FAILED kèm thông báo lỗi.
def finish_run(conn: psycopg.Connection, run_id: str, error: str | None = None) -> None:
    conn.execute("""UPDATE meta.runs SET status = %s, finished_at = now(), error = %s
                     WHERE run_id = %s""", ("FAILED" if error else "SUCCESS", error, run_id))


# Đọc mốc của lần trước. None = chưa lấy lần nào.
def get_checkpoint(conn: psycopg.Connection, dataset: str) -> dict | None:
    row = conn.execute("SELECT value FROM meta.checkpoints WHERE dataset = %s",
                       (dataset,)).fetchone()
    return row[0] if row else None


def commit_batch(conn: psycopg.Connection, run_id: str, dataset: str, path: str | None,
                 rows: int, size: int, sha256: str, checkpoint: dict | None,
                 data_date: date | None = None) -> None:
    """Ghi file vào catalog và dời checkpoint trong CÙNG một transaction.

    Gọi sau khi file đã nằm trong storage. Nếu chết trước bước này thì checkpoint đứng yên,
    lần sau lấy lại; file mồ côi không có trong meta.files nên không được tính."""
    with conn.transaction():
        if path is not None:
            conn.execute("""INSERT INTO meta.files
                                (run_id, dataset, path, row_count, byte_size, sha256, data_date)
                            VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                         (run_id, dataset, path, rows, size, sha256, data_date))
        if checkpoint is not None:
            conn.execute("""INSERT INTO meta.checkpoints (dataset, value, run_id)
                            VALUES (%s, %s, %s)
                            ON CONFLICT (dataset) DO UPDATE
                               SET value = EXCLUDED.value, run_id = EXCLUDED.run_id,
                                   updated_at = now()""",
                         (dataset, Jsonb(checkpoint), run_id))


def drop_replaced(conn: psycopg.Connection, dataset: str, dates: list[date],
                  run_id: str) -> list[str]:
    """Bỏ khỏi catalog các file cũ của những ngày vừa backfill; trả về đường dẫn của chúng.

    Mốc đã verify (verified_upto) có thể đang nằm ở chính file bị bỏ, nên chuyển nó sang một
    file đã verify còn lại. Không thì lần verify sau sẽ báo thiếu sai."""
    with conn.transaction():
        bound = conn.execute("""SELECT verified_upto FROM meta.files
                                 WHERE dataset = %s AND verified_upto IS NOT NULL
                                 ORDER BY file_id DESC LIMIT 1""", (dataset,)).fetchone()
        paths = [row[0] for row in conn.execute(
            """DELETE FROM meta.files
                WHERE dataset = %s AND data_date = ANY(%s) AND run_id <> %s
            RETURNING path""", (dataset, dates, run_id)).fetchall()]
        if paths and bound:
            conn.execute("""UPDATE meta.files SET verified_upto = %s
                             WHERE file_id = (SELECT max(file_id) FROM meta.files
                                               WHERE dataset = %s AND verified_at IS NOT NULL)""",
                         (Jsonb(bound[0]), dataset))
    return paths
