"""Nơi cất file dữ liệu. Phần còn lại của code không cần biết file nằm ở đâu:
    STORAGE_URI=data/storage   thư mục trên máy
    STORAGE_URI=s3://finbank   bucket trên Cloudflare R2

runner.py gọi write (lưu), verify.py gọi read (tải về), lệnh check dùng cả write, read, delete.
"""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path

import fsspec

from ingestion.common.config import env

DEFAULT_URI = "data/storage"


# Đặt tên cho một file sắp lưu.
def raw_path(source: str, dataset: str, when: datetime, run_id: str, part: int,
             extension: str, data_date: date | None = None) -> str:
    """Đường dẫn chuẩn: landing/<nguồn>/<bảng>/dt=YYYY-MM-DD/<bảng>_<giờ UTC>_<run>_<phần>.<đuôi>.

    when phải là giờ UTC. dt= là data_date (ngày của dữ liệu) nếu có, không thì là ngày ingest."""
    return (f"landing/{source}/{dataset}/dt={data_date or when.date()}/"
            f"{dataset}_{when:%Y%m%dT%H%M%S}_{run_id[:8]}_{part:04d}.{extension}")


class Storage:
    # Đọc STORAGE_URI. Nếu là s3://... thì lấy thêm key R2 trong .env.
    def __init__(self, uri: str | None = None) -> None:
        self.uri = (uri or env("STORAGE_URI", DEFAULT_URI)).rstrip("/")
        options = {}
        if self.uri.startswith("s3://"):
            options = {
                "key": env("AWS_ACCESS_KEY_ID"), "secret": env("AWS_SECRET_ACCESS_KEY"),
                "client_kwargs": {"endpoint_url": env("AWS_ENDPOINT_URL"),
                                  "region_name": env("AWS_REGION", "auto")},
            }
        self.fs, self.root = fsspec.core.url_to_fs(self.uri, **options)
        self.local = not self.uri.startswith("s3://")

    # Ghép thư mục gốc (hoặc tên bucket) với đường dẫn của file.
    def _full(self, path: str) -> str:
        return f"{self.root}/{path}"

    def write(self, path: str, data: bytes) -> None:
        """Ghi file sao cho người đọc không bao giờ thấy file ghi dở.

        Trên máy: ghi .tmp rồi đổi tên. Trên S3, một lần PUT đã là nguyên tử."""
        target = self._full(path)
        if not self.local:
            self.fs.pipe_file(target, data)
            return
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        temporary = f"{target}.tmp"
        with open(temporary, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)

    # Tải toàn bộ nội dung một file.
    def read(self, path: str) -> bytes:
        return self.fs.cat_file(self._full(path))

    # Xóa một file (chỉ lệnh check dùng, để dọn file thử).
    def delete(self, path: str) -> None:
        self.fs.rm_file(self._full(path))
