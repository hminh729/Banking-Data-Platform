"""Đọc cấu hình. Có hai nguồn cấu hình:
    ingestion/config/*.toml   lấy bảng nào, bằng cách nào (commit vào git)
    file .env                 mật khẩu, key, nơi lưu (không commit)

Được gọi bởi cli.py (đọc danh sách), db.py và storage.py (đọc .env).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
METHODS = {"full", "watermark", "cursor", "file_name", "date", "month"}
TYPES = {"postgres", "csv", "api"}
# loại nguồn -> các tùy chọn bắt buộc của mỗi bộ dữ liệu
REQUIRED = {
    "postgres": ["table", "key", "batch_size"],
    "csv": ["source_dir", "key", "date_column"],
    "api": ["endpoint", "param", "value", "history_months", "max_attempts", "timeout_seconds"],
}
COMMON = {"method", "description", "owner"}


class ConfigError(Exception):
    """Cấu hình thiếu hoặc sai."""


@dataclass(frozen=True)
class Dataset:
    """Một bộ dữ liệu cần ingest."""

    source: str                 # tên file cấu hình: postgres | payments | api | ...
    name: str
    method: str
    owner: str
    description: str
    options: dict = field(default_factory=dict)   # table, key, endpoint, batch_size...
    type: str = "postgres"      # loại nguồn: chọn code đọc
    connection_env: str | None = None   # biến .env chứa chuỗi kết nối (nguồn database)

    @property
    def id(self) -> str:
        return f"{self.source}.{self.name}"


# Đọc lần lượt postgres.toml, payments.toml, api.toml:
#   0. mỗi file phải ghi type; nguồn postgres và api phải ghi thêm connection_env
#   1. gộp phần "defaults" chung với phần riêng của từng bảng
#   2. kiểm tra có method hợp lệ, có người phụ trách và mô tả
#   3. tạo một Dataset; tên đầy đủ dạng "postgres.cards"
def load_datasets(config_dir: Path = CONFIG_DIR) -> dict[str, Dataset]:
    """Đọc mọi file <nguồn>.toml; trả về {"<nguồn>.<tên>": Dataset}."""
    datasets = {}
    for path in sorted(config_dir.glob("*.toml")):
        document = tomllib.loads(path.read_text(encoding="utf-8"))
        kind, connection_env = document.get("type"), document.get("connection_env")
        if kind not in TYPES:
            raise ConfigError(f"{path.name}: type must be one of {sorted(TYPES)}")
        if kind in ("postgres", "api") and not connection_env:
            raise ConfigError(f"{path.name}: connection_env is required")
        for name, entry in document.get("datasets", {}).items():
            merged = {**document.get("defaults", {}), **entry}
            owner = merged.get("owner", document.get("owner"))
            if merged.get("method") not in METHODS:
                raise ConfigError(f"{path.name}: {name}: method must be one of {sorted(METHODS)}")
            if not owner or not merged.get("description"):
                raise ConfigError(f"{path.name}: {name}: owner and description are required")
            needed = list(REQUIRED[kind])
            if merged["method"] == "watermark":
                needed.append("overlap_minutes")
            if kind == "postgres" and merged["method"] != "full":
                needed.append("date_column")
            missing = [option for option in needed if option not in merged]
            if missing:
                raise ConfigError(f"{path.name}: {name}: missing {', '.join(missing)}")
            dataset = Dataset(
                source=path.stem, name=name, method=merged["method"], owner=owner,
                description=merged["description"],
                type=kind, connection_env=connection_env,
                options={k: v for k, v in merged.items() if k not in COMMON})
            datasets[dataset.id] = dataset
    return datasets


# Lấy một dòng trong .env. Ví dụ env("DATABASE_URL").
def env(name: str, default: str | None = None) -> str:
    """Giá trị biến môi trường; báo lỗi nếu thiếu và không có mặc định."""
    value = os.environ.get(name) or default
    if value is None:
        raise ConfigError(f"set the {name} environment variable (see .env.example)")
    return value
