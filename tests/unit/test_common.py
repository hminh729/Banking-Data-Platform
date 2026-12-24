"""Test nhỏ, không cần database: đọc cấu hình, đặt tên file, ghi/đọc/xóa trong thư mục tạm.
"""

from datetime import datetime, timezone

import pytest

from ingestion.common.config import ConfigError, load_datasets
from ingestion.common.storage import Storage, raw_path


def test_project_config():
    datasets = load_datasets()
    assert len(datasets) == 14
    assert datasets["postgres.transactions"].method == "cursor"
    assert datasets["postgres.transactions"].options["batch_size"] == 500_000
    assert datasets["postgres.cards"].method == "watermark"
    assert not any(d.options.get("table", "").startswith("sim.") for d in datasets.values())


def test_bad_method_is_rejected(tmp_path):
    (tmp_path / "x.toml").write_text('type="csv"\nowner="a"\n[datasets.t]\nmethod="nope"\ndescription="d"\n')
    with pytest.raises(ConfigError):
        load_datasets(tmp_path)


@pytest.mark.parametrize("header, missing", [
    ('owner="a"', "type"),
    ('type="postgres"\nowner="a"', "connection_env"),
    ('type="postgres"\nconnection_env="X"\nowner="a"', "batch_size"),
])
def test_incomplete_source_is_rejected(tmp_path, header, missing):
    (tmp_path / "x.toml").write_text(
        header + '\n[datasets.t]\nmethod="full"\ndescription="d"\ntable="a.b"\nkey="id"\n')
    with pytest.raises(ConfigError, match=missing):
        load_datasets(tmp_path)


def test_raw_path():
    when = datetime(2026, 12, 24, 7, 5, 9, tzinfo=timezone.utc)
    assert raw_path("postgres", "loans", when, "abcdef123456", 2, "csv.gz") == (
        "landing/postgres/loans/dt=2026-12-24/loans_20261224T070509_abcdef12_0002.csv.gz")


def test_local_storage_round_trip(tmp_path):
    storage = Storage(str(tmp_path))
    storage.write("a/b.txt", b"hello")
    assert storage.read("a/b.txt") == b"hello"
    assert not list(tmp_path.rglob("*.tmp"))
    storage.delete("a/b.txt")
    assert not (tmp_path / "a/b.txt").exists()
