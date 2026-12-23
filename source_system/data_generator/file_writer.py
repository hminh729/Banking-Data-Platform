"""Xuất các lệnh thanh toán mới ra file CSV, như hệ thống thanh toán gửi file theo đợt.

    uv run --env-file .env python source_system/data_generator/file_writer.py
    ... file_writer.py --interval 10     # cứ 10 giây một file
    ... file_writer.py --once            # xuất phần còn tồn rồi thoát

Mỗi đợt (batch) là một file MỚI; file đã xuất ra không bao giờ bị sửa.
Bảng sim.export_state nhớ đã xuất đến đâu nên tắt đi bật lại không mất, không trùng.
Nguồn dữ liệu là payments.payment_orders do db_writer ghi. Khi tạo một đợt, file_writer gán
batch_id của đợt đó cho từng lệnh trong dải seq (cột payment_orders.batch_id), nên đây là nơi
duy nhất ghi cột này và cũng là cách biết một lệnh đã được xuất ở đợt nào.
"""

from __future__ import annotations

import argparse
import csv
import os
import signal
import threading
from datetime import datetime, timezone
from pathlib import Path

import psycopg

LOCK_KEY = 728_002          # khóa advisory: chỉ một file_writer chạy cùng lúc
DEFAULT_OUT = Path(__file__).resolve().parents[2] / "data" / "landing" / "payments"
COLUMNS = [
    "payment_id", "event_time", "channel", "purpose", "status", "failure_reason",
    "from_account_id", "to_account_id", "card_id", "loan_id", "counterparty_bank", "counterparty_name",
    "merchant_id", "mcc", "amount", "currency", "fx_rate", "fee",
    "device_id", "ip_address", "geo_city", "description",
]


def next_batch(conn: psycopg.Connection, max_rows: int) -> tuple | None:
    """Quyết định đợt xuất tiếp theo: (batch_id, từ seq, đến seq, tên file).

    Còn đợt dang dở (lần trước chết giữa chừng) thì làm lại đúng đợt đó với đúng
    tên file cũ. Không thì lấy tối đa max_rows payment có seq lớn hơn đợt trước,
    ghi tên file vào export_state TRƯỚC khi viết file và gán batch_id cho các lệnh
    trong đợt (cùng một transaction). Không có gì mới thì trả về None."""
    with conn.transaction():
        pending = conn.execute(
            """SELECT batch_id, from_seq, to_seq, file_name FROM sim.export_state
                WHERE NOT done ORDER BY batch_id LIMIT 1""").fetchone()
        if pending:
            return pending
        from_seq, to_seq = conn.execute(
            """SELECT min(seq), max(seq) FROM (
                   SELECT seq FROM payments.payment_orders
                    WHERE seq > (SELECT COALESCE(max(to_seq), 0) FROM sim.export_state)
                    ORDER BY seq LIMIT %s) new_rows""", (max_rows,)).fetchone()
        if from_seq is None:
            return None
        # The name is stored before the file is written, so a retry reuses it.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        batch = conn.execute(
            """INSERT INTO sim.export_state (from_seq, to_seq, file_name)
               VALUES (%s, %s, %s || '_' || %s)
               RETURNING batch_id, from_seq, to_seq, file_name""",
            (from_seq, to_seq, f"payments_{stamp}", f"{from_seq:010d}.csv")).fetchone()
        # Mark the orders of this batch in the same transaction as the batch itself.
        conn.execute(
            "UPDATE payments.payment_orders SET batch_id = %s WHERE seq BETWEEN %s AND %s",
            (batch[0], from_seq, to_seq))
        return batch


def export(conn: psycopg.Connection, batch: tuple, out_dir: Path) -> int:
    """Ghi một đợt ra file CSV và đánh dấu đã xong; trả về số dòng đã ghi.

    Lấy các lệnh theo batch_id của đợt, ghi vào file .tmp, đảm bảo xuống đĩa, rồi đổi tên thành .csv. Đổi tên là một
    bước nguyên tử nên người đọc không bao giờ thấy file ghi dở. Chỉ sau khi file
    đã nằm đúng chỗ mới đánh dấu done trong export_state."""
    batch_id, _, _, file_name = batch
    rows = conn.execute(
        f"SELECT {', '.join(COLUMNS)} FROM payments.payment_orders "
        "WHERE batch_id = %s ORDER BY seq", (batch_id,)).fetchall()

    # Readers only look for *.csv, so they never see a half-written file.
    temporary = out_dir / f"{file_name}.tmp"
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(COLUMNS + ["batch_id"])
        for row in rows:
            values = [v.isoformat() if isinstance(v, datetime) else v for v in row]
            writer.writerow(values + [batch_id])
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(out_dir / file_name)

    conn.execute("UPDATE sim.export_state SET done = TRUE WHERE batch_id = %s", (batch_id,))
    return len(rows)


def main() -> None:
    """Đọc tham số, kết nối database, rồi lặp: lấy đợt mới, xuất file, chờ --interval giây.

    Nếu còn tồn nhiều (đủ max_rows) thì xuất tiếp ngay không chờ. Ctrl+C để dừng êm."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--interval", type=float, default=30, help="seconds between batches")
    parser.add_argument("--max-rows", type=int, default=10_000, help="rows per file")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--once", action="store_true", help="export the backlog and exit")
    args = parser.parse_args()

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        parser.error("set the DATABASE_URL environment variable")
    args.out.mkdir(parents=True, exist_ok=True)

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())

    with psycopg.connect(dsn, autocommit=True, options="-c timezone=UTC") as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
            raise SystemExit("another file_writer is already running")
        while not stop.is_set():
            batch = next_batch(conn, args.max_rows)
            if batch:
                count = export(conn, batch, args.out)
                print(f"batch {batch[0]}: {count} rows -> {batch[3]}", flush=True)
                if count == args.max_rows:
                    continue            # still behind, do not wait
            if args.once and not batch:
                break
            if not args.once:
                stop.wait(args.interval)


if __name__ == "__main__":
    main()
