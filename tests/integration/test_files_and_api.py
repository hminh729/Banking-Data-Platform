"""CSV và API trên database tạm, thư mục tạm. API giả lập chạy ngay trong tiến trình test."""

import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from ingestion.common import runner, state
from ingestion.common.config import load_datasets
from ingestion.common.storage import Storage
from ingestion.sources import api, csv_files
from ingestion.verify import verify_files

DATASETS = load_datasets()
TODAY = date(2026, 3, 15)


def payments(directory: Path):
    dataset = DATASETS["payments.payment_orders"]
    return replace(dataset, options={**dataset.options, "source_dir": str(directory)})


def run_csv(conn, storage, dataset):
    return runner.run(conn, storage, dataset,
                      lambda checkpoint: csv_files.extract(dataset, checkpoint))


def test_csv_only_new_files_and_bad_rows(conn, tmp_path):
    source, storage = tmp_path / "in", Storage(str(tmp_path / "out"))
    source.mkdir()
    dataset = payments(source)
    good = b'payment_id,amount\nA,1\nB,\n'
    (source / "p1.csv").write_bytes(good)
    (source / "p2.csv.tmp").write_bytes(b"dang ghi")
    assert run_csv(conn, storage, dataset).files == 1
    assert run_csv(conn, storage, dataset).files == 0
    path = conn.execute("SELECT path FROM meta.files").fetchone()[0]
    assert storage.read(path) == good                  # giữ nguyên file

    (source / "p2.csv").write_bytes(b'payment_id,amount\n,5\nC\nD,2\n')
    assert run_csv(conn, storage, dataset).rows == 3
    bad = list((tmp_path / "out" / "rejected").rglob("*.csv"))
    assert len(bad) == 1 and bad[0].read_text().count("p2.csv") == 2

    report = verify_files(conn, storage, dataset)
    assert report.ok and report.files == 2
    assert verify_files(conn, storage, dataset).files == 0
    (tmp_path / "out" / path).write_bytes(b"hong")
    assert verify_files(conn, storage, dataset, full=True).different == 1
    (source / "p3.csv").write_bytes(b'payment_id,amount\nE,1\n')
    assert verify_files(conn, storage, dataset).missing == 1


def run_api(conn, storage, http, name, today=TODAY, waits=None):
    dataset = DATASETS[f"api.{name}"]
    sleep = (waits if waits is not None else []).append
    return runner.run(conn, storage, dataset, lambda checkpoint: api.extract(
        http, dataset, checkpoint, today, sleep))


@pytest.fixture
def mock_api(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "source_system" / "external_apis"))
    import api as server
    monkeypatch.setattr(server, "ERROR_RATE", 0.0)
    with TestClient(server.app) as http:
        yield http


@pytest.mark.parametrize("name, first, next_day", [
    ("fx_rates", 366, 1), ("interest_rates", 13, 0), ("macro_indicators", 13, 0)])  # API dùng ngày thật: tháng 3/2026 đã công bố
def test_against_mock_api(conn, tmp_path, mock_api, name, first, next_day):
    storage = Storage(str(tmp_path))
    assert run_api(conn, storage, mock_api, name).files == first
    assert run_api(conn, storage, mock_api, name).files == 0
    assert run_api(conn, storage, mock_api, name, date(2026, 3, 16)).files == next_day
    assert verify_files(conn, storage, DATASETS[f"api.{name}"]).ok
    # thư mục dt= là ngày của dữ liệu; backfill thay file cũ chứ không thêm
    assert list(tmp_path.rglob("dt=2026-03-01/*.json"))
    total = len(list(tmp_path.rglob("*.json")))
    dataset = DATASETS[f"api.{name}"]
    runner.run(conn, storage, dataset, lambda _: api.backfill(
        mock_api, dataset, date(2026, 3, 1), date(2026, 3, 1), TODAY), replace=True)
    assert len(list(tmp_path.rglob("*.json"))) == total
    assert verify_files(conn, storage, dataset, full=True).ok


def scripted(*answers):
    """API giả: trả lần lượt các câu trả lời, hết thì luôn 200."""
    queue = list(answers)

    def handle(request):
        answer = queue.pop(0) if queue else 200
        if answer == "timeout":
            raise httpx.ReadTimeout("chậm", request=request)
        return httpx.Response(answer, json={"month": "x"}, headers={"Retry-After": "7"})
    return httpx.Client(transport=httpx.MockTransport(handle), base_url="http://test")


def test_retries_429_500_timeout(conn, tmp_path):
    waits = []
    result = run_api(conn, Storage(str(tmp_path)), scripted(429, 500, "timeout"),
                     "macro_indicators", waits=waits)
    assert result.files == 13 and len(waits) == 3
    assert waits[0] >= 7 and waits[1] >= 7 and 4 <= waits[2] < 5


@pytest.mark.parametrize("answers, error", [
    ([500] * 5, httpx.HTTPStatusError),
    (["timeout"] * 5, httpx.ReadTimeout),
    ([422], httpx.HTTPStatusError),
])
def test_gives_up_without_moving_checkpoint(conn, tmp_path, answers, error):
    with pytest.raises(error):
        run_api(conn, Storage(str(tmp_path)), scripted(*answers), "macro_indicators")
    assert state.get_checkpoint(conn, "api.macro_indicators") is None


def test_unpublished_month_is_not_marked_done(conn, tmp_path):
    result = run_api(conn, Storage(str(tmp_path)), scripted(200, 404), "macro_indicators")
    assert result.files == 1
    assert state.get_checkpoint(conn, "api.macro_indicators") == {"last": "2025-03"}
