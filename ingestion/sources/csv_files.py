"""ĐỌC FILE CSV từ một thư mục (hiện là lệnh thanh toán do file_writer xuất).

runner.py gọi extract(). Với mỗi file CHƯA tải:
    1. đọc nguyên file, không sửa gì
    2. dò dòng hỏng (sai số cột, thiếu khóa) để ghi ra một file riêng
    3. trả về một Batch; lưu xong thì tên file được nhớ vào checkpoint

File CSV đã xuất không bao giờ bị sửa, nên nhớ tên là đủ để không tải lại.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import date
from pathlib import Path

from ingestion.common.config import Dataset
from ingestion.common.runner import Batch


def source_files(dataset: Dataset) -> list[Path]:
    """Các file .csv trong thư mục nguồn, theo tên (file .tmp đang ghi dở bị bỏ qua)."""
    directory = Path(dataset.options["source_dir"])
    if not directory.is_dir():
        raise FileNotFoundError(
            f"chưa có thư mục {directory} (xuất CSV: file_writer.py --once)")
    return sorted(directory.glob("*.csv"))


def extract(dataset: Dataset, checkpoint: dict | None) -> Iterator[Batch]:
    done = set((checkpoint or {}).get("files", []))
    for path in source_files(dataset):
        if path.name in done:
            continue
        data = path.read_bytes()
        rows, rejected = inspect(data, dataset.options["key"], path.name)
        done.add(path.name)
        yield Batch(data, rows, "csv", {"files": sorted(done)}, rejected)


def backfill(dataset: Dataset, start: date, end: date) -> Iterator[Batch]:
    """Tải lại nguyên các file có ít nhất một dòng thuộc [start, end] (theo date_column, UTC).

    Không theo ngày trong tên file, vì đó là ngày xuất file. Không đụng checkpoint."""
    column, first, last = dataset.options["date_column"], start.isoformat(), end.isoformat()
    for path in source_files(dataset):
        data = path.read_bytes()
        reader = csv.DictReader(io.StringIO(data.decode("utf-8"), newline=""))
        if any(first <= (row.get(column) or "")[:10] <= last for row in reader):
            rows, rejected = inspect(data, dataset.options["key"], path.name)
            yield Batch(data, rows, "csv", None, rejected)


def inspect(data: bytes, key: str, name: str) -> tuple[int, bytes | None]:
    """Trả về (số dòng dữ liệu, CSV các dòng hỏng hoặc None).

    Chỉ bắt lỗi cấu trúc. Giá trị trống ở cột khác là dữ liệu thật (bất thường MISSING_VALUE),
    để bước làm sạch sau này xử lý."""
    reader = csv.reader(io.StringIO(data.decode("utf-8"), newline=""))
    header = next(reader, [])
    if key not in header:
        raise ValueError(f"{name}: file không có cột {key}")
    position, rows, bad = header.index(key), 0, []
    for row in reader:
        rows += 1
        if len(row) != len(header):
            bad.append((reader.line_num, f"có {len(row)} cột, cần {len(header)}", row))
        elif not row[position]:
            bad.append((reader.line_num, f"thiếu {key}", row))
    if not bad:
        return rows, None
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["source_file", "line", "error", "values"])
    writer.writerows([name, line, error, "|".join(row)] for line, error, row in bad)
    return rows, output.getvalue().encode("utf-8")
