"""NGƯỜI ĐIỀU PHỐI một lần lấy dữ liệu của một bảng. Dùng chung cho mọi nguồn.

Từ cần biết:
    batch       một phần dữ liệu, lưu thành một file (tối đa 500.000 dòng)
    checkpoint  "đã lấy đến đâu", để lần sau lấy tiếp

Quy tắc quan trọng nhất: LƯU FILE XONG rồi mới dời checkpoint.
Lỡ đứt giữa chừng thì lần sau lấy lại đoạn đó, không bị mất dữ liệu.

cli.py gọi run(); run() gọi state.py (ghi sổ), storage.py (lưu file)
và hàm extract của nguồn (đọc dữ liệu, ở sources/).
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timezone

import psycopg

from ingestion.common import state
from ingestion.common.config import Dataset
from ingestion.common.storage import Storage, raw_path

log = logging.getLogger("ingestion")


@dataclass
class Batch:
    """Một phần dữ liệu đã lấy được, thành một file."""

    data: bytes
    rows: int
    extension: str                  # csv.gz, csv, json
    checkpoint: dict | None         # mốc mới SAU khi batch này được lưu; None = chưa dời mốc
    rejected: bytes | None = None   # các dòng hỏng, ghi riêng vào rejected/
    data_date: date | None = None   # ngày của dữ liệu -> thư mục dt=; None = dt là ngày ingest


Extractor = Callable[[dict | None], Iterable[Batch]]


@dataclass
class Result:
    run_id: str
    files: int = 0
    rows: int = 0


def run(conn: psycopg.Connection, storage: Storage, dataset: Dataset, extract: Extractor,
        replace: bool = False) -> Result:
    """Chạy một bộ dữ liệu: lấy từng batch, lưu file, rồi mới dời checkpoint.

    replace (dùng cho backfill): xong hết thì bỏ các file cũ của những ngày vừa ghi."""
    # Bước 1. Giữ khóa: nếu lệnh khác đang lấy bảng này thì dừng.
    state.lock(conn, dataset.id)
    try:
        # Bước 2. Tạo mã cho lần chạy và ghi vào meta.runs.
        result = Result(run_id=str(uuid.uuid4()))
        state.start_run(conn, result.run_id, dataset.id)
        try:
            # Bước 3. Xem lần trước lấy đến đâu.
            checkpoint = state.get_checkpoint(conn, dataset.id)
            log.info("%s: start, checkpoint=%s", dataset.id, checkpoint)
            # Bước 4. Nhận từng batch từ nguồn (đọc đến đâu xử lý đến đó, không nạp hết vào RAM).
            written = set()
            for part, batch in enumerate(extract(checkpoint), start=1):
                path = None
                if batch.rows:          # không tạo file rỗng
                    path = raw_path(dataset.source, dataset.name, datetime.now(timezone.utc),
                                    result.run_id, part, batch.extension, batch.data_date)
                    # 4a. Lưu file lên R2 hoặc vào máy.
                    storage.write(path, batch.data)
                    if batch.rejected:
                        bad = "rejected/" + path.removeprefix("landing/")
                        storage.write(bad, batch.rejected)
                        log.warning("%s: có dòng hỏng -> %s", dataset.id, bad)
                    result.files += 1
                    if batch.data_date:
                        written.add(batch.data_date)
                    result.rows += batch.rows
                # 4b. File đã an toàn: ghi vào meta.files và dời checkpoint.
                #     sha256 là "dấu vân tay" của file, để sau này biết file có bị đổi không.
                state.commit_batch(conn, result.run_id, dataset.id, path, batch.rows,
                                   len(batch.data), hashlib.sha256(batch.data).hexdigest(),
                                   batch.checkpoint, batch.data_date)
                if path:
                    log.info("%s: %d rows -> %s", dataset.id, batch.rows, path)
            # Chỉ bỏ file cũ SAU KHI mọi file mới đã lưu: lỗi giữa chừng thì file cũ còn nguyên.
            if replace and written:
                _remove(storage, state.drop_replaced(conn, dataset.id, sorted(written),
                                                     result.run_id))
        # Lỗi ở bất kỳ bước nào: ghi FAILED rồi báo lỗi ra ngoài.
        except BaseException as error:      # gồm cả Ctrl+C
            state.finish_run(conn, result.run_id, f"{type(error).__name__}: {error}")
            log.error("%s: failed: %s", dataset.id, error)
            raise
        # Bước 5. Không lỗi: ghi SUCCESS và in tổng kết.
        state.finish_run(conn, result.run_id)
        log.info("%s: done, %d files, %d rows", dataset.id, result.files, result.rows)
        return result
    finally:
        # Bước 6. Luôn trả khóa, kể cả khi lỗi.
        state.unlock(conn, dataset.id)


def _remove(storage: Storage, paths: list[str]) -> None:
    """Xóa file đã bị thay. Xóa không được thì chỉ cảnh báo: file đó không còn trong catalog."""
    for path in paths:
        try:
            storage.delete(path)
        except FileNotFoundError:
            pass                            # đã mất sẵn: chính là lý do cần backfill
        except OSError as error:
            log.warning("không xóa được file cũ %s: %s", path, error)
    if paths:
        log.info("đã thay %d file cũ", len(paths))
