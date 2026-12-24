"""Backfill: lấy đúng khoảng ngày, chia theo tháng, không đụng checkpoint."""

import gzip
from dataclasses import replace
from datetime import date

import httpx
import pytest

from ingestion.common import runner, state
from ingestion.common.config import load_datasets
from ingestion.common.storage import Storage
from ingestion.sources import api, csv_files, postgres
from ingestion.verify import verify

DATASETS = load_datasets()


def files(conn, storage):
    """Nội dung các file đã tạo, theo thứ tự."""
    rows = conn.execute("SELECT path FROM meta.files ORDER BY file_id").fetchall()
    return [storage.read(path) for (path,) in rows]


def test_transactions_by_day_range(conn, tmp_path):
    base = DATASETS["postgres.transactions"]
    dataset = replace(base, options={**base.options, "table": "public.ledger", "batch_size": 2})
    storage = Storage(str(tmp_path))
    conn.execute("DROP TABLE IF EXISTS public.ledger")
    conn.execute("CREATE TABLE public.ledger (transaction_id INT PRIMARY KEY, txn_time TIMESTAMPTZ)")
    conn.execute("""INSERT INTO public.ledger VALUES
        (1, '2026-01-30 23:59:59+00'), (2, '2026-01-31 00:00:00+00'), (3, '2026-01-31 12:00+00'),
        (4, '2026-01-31 23:00+00'), (5, '2026-02-01 23:59:59+00'), (6, '2026-02-02 00:00+00')""")
    result = runner.run(conn, storage, dataset, lambda _: postgres.backfill(
        conn, dataset, date(2026, 1, 31), date(2026, 2, 1)))
    ids = [[int(line.split(b",")[0]) for line in gzip.decompress(data).splitlines()[1:]]
           for data in files(conn, storage)]
    assert ids == [[2, 3], [4], [5]] and result.rows == 4    # tháng 1 hai batch, tháng 2 một
    assert state.get_checkpoint(conn, dataset.id) is None


def test_month_windows():
    assert list(postgres.month_windows(date(2025, 12, 15), date(2026, 1, 1))) == [
        (date(2025, 12, 15), date(2026, 1, 1)), (date(2026, 1, 1), date(2026, 1, 2))]


def test_csv_picks_files_by_event_time(conn, tmp_path):
    source, storage = tmp_path / "in", Storage(str(tmp_path / "out"))
    source.mkdir()
    base = DATASETS["payments.payment_orders"]
    dataset = replace(base, options={**base.options, "source_dir": str(source)})
    wanted = b"payment_id,event_time\nA,2026-01-01T10:00:00+00:00\nB,2026-01-02T00:00:00+00:00\n"
    (source / "p1.csv").write_bytes(wanted)
    (source / "p2.csv").write_bytes(b"payment_id,event_time\nC,2026-01-03T00:00:00+00:00\n")
    result = runner.run(conn, storage, dataset, lambda _: csv_files.backfill(
        dataset, date(2026, 1, 2), date(2026, 1, 2)))
    assert result.files == 1 and files(conn, storage) == [wanted]
    assert state.get_checkpoint(conn, dataset.id) is None


def test_api_calls_each_period_and_keeps_checkpoint(conn, tmp_path):
    asked = []

    def handle(request):
        asked.append(dict(request.url.params))
        return httpx.Response(200, json={"rates": [1]})

    http = httpx.Client(transport=httpx.MockTransport(handle), base_url="http://test")
    storage = Storage(str(tmp_path))
    for name, start, end, today in [("fx_rates", date(2026, 1, 30), date(2026, 2, 9), date(2026, 2, 1)),
                                    ("interest_rates", date(2025, 12, 31), date(2026, 1, 1), date(2026, 2, 1))]:
        dataset = DATASETS[f"api.{name}"]
        runner.run(conn, storage, dataset, lambda _: api.backfill(
            http, dataset, start, end, today, asked.append))
        assert state.get_checkpoint(conn, dataset.id) is None
    assert [p.get("at", p.get("date")) for p in asked] == [
        "2026-01-30T00:00:00Z", "2026-01-31T00:00:00Z", "2026-02-01T00:00:00Z",   # không lấy tương lai
        "2025-12-01", "2026-01-01"]


def ledger(conn, storage, dataset, backfill=None):
    """Chạy run, hoặc backfill cho các ngày (từ, đến)."""
    if backfill:
        return runner.run(conn, storage, dataset,
                          lambda _: postgres.backfill(conn, dataset, *backfill), replace=True)
    return runner.run(conn, storage, dataset,
                      lambda checkpoint: postgres.extract(conn, dataset, checkpoint))


def test_partitioned_by_data_date_and_backfill_replaces(conn, tmp_path):
    base = DATASETS["postgres.transactions"]
    dataset = replace(base, options={**base.options, "table": "public.ledger"})
    storage = Storage(str(tmp_path))
    conn.execute("DROP TABLE IF EXISTS public.ledger")
    conn.execute("""CREATE TABLE public.ledger
                    (transaction_id INT PRIMARY KEY, txn_time TIMESTAMPTZ, note TEXT)""")
    # khóa không theo thứ tự thời gian, có NULL, chuỗi rỗng và xuống dòng
    conn.execute("""INSERT INTO public.ledger VALUES
        (1, '2026-02-01 10:00+00', ''), (2, '2026-01-01 10:00+00', NULL),
        (3, '2026-02-01 11:00+00', E'a,\nb')""")

    def folders():
        return sorted(p.parent.name for p in tmp_path.rglob("*.csv.gz"))

    assert ledger(conn, storage, dataset).rows == 3
    assert folders() == ["dt=2026-01-01", "dt=2026-02-01"]
    assert verify(conn, conn, storage, dataset).ok
    assert ledger(conn, storage, dataset).files == 0

    conn.execute("INSERT INTO public.ledger VALUES (4, '2026-01-01 12:00+00', 'muộn')")
    assert ledger(conn, storage, dataset).rows == 1        # thêm file vào ngày cũ
    assert verify(conn, conn, storage, dataset).ok
    assert folders() == ["dt=2026-01-01", "dt=2026-01-01", "dt=2026-02-01"]

    next(tmp_path.rglob("dt=2026-01-01/*.csv.gz")).unlink()
    assert verify(conn, conn, storage, dataset, True).lost == 1

    for _ in range(2):                                      # chạy hai lần vẫn một file mỗi ngày
        ledger(conn, storage, dataset, (date(2026, 1, 1), date(2026, 1, 1)))
        assert folders() == ["dt=2026-01-01", "dt=2026-02-01"]
    assert verify(conn, conn, storage, dataset).ok          # không báo thiếu sai
    assert verify(conn, conn, storage, dataset, True).ok


def test_failed_backfill_keeps_old_files(conn, tmp_path):
    base = DATASETS["postgres.transactions"]
    dataset = replace(base, options={**base.options, "table": "public.ledger", "batch_size": 1})
    conn.execute("DROP TABLE IF EXISTS public.ledger")
    conn.execute("CREATE TABLE public.ledger (transaction_id INT PRIMARY KEY, txn_time TIMESTAMPTZ)")
    conn.execute("INSERT INTO public.ledger VALUES (1, '2026-01-01+00'), (2, '2026-01-01+00')")
    ledger(conn, Storage(str(tmp_path)), dataset)
    old = sorted(tmp_path.rglob("*.csv.gz"))

    class FailsOnSecondWrite(Storage):
        writes = 0

        def write(self, path, data):
            self.writes += 1
            if self.writes == 2:
                raise OSError("mất mạng")
            super().write(path, data)

    with pytest.raises(OSError):
        ledger(conn, FailsOnSecondWrite(str(tmp_path)), dataset,
               (date(2026, 1, 1), date(2026, 1, 1)))
    assert all(path.exists() for path in old)
    assert verify(conn, conn, Storage(str(tmp_path)), dataset, True).ok
