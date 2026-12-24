"""Test sources/postgres.py và verify.py: chèn vài dòng vào database tạm, lấy ra file,
rồi đối chiếu. Không đụng dữ liệu finbank, không lên R2.
"""

from dataclasses import replace

import pytest

from ingestion.common import runner, state
from ingestion.common.config import load_datasets
from ingestion.common.db import connect
from ingestion.common.storage import Storage
from ingestion.sources import postgres
from ingestion.verify import verify

# batch 2 dòng để 5 dòng thành 3 batch; không đọc lùi để thấy rõ chỉ lấy phần mới
DATASETS = {
    name: replace(d, options={**d.options, "batch_size": 2, "overlap_minutes": 0})
    for name, d in load_datasets().items() if d.source == "postgres"}


@pytest.fixture
def source(dsn, conn):
    with connect(dsn) as connection:
        connection.execute("""TRUNCATE core.branches, core.customers, core.accounts,
                              core.transactions, payments.merchants RESTART IDENTITY CASCADE""")
        connection.execute("""INSERT INTO core.branches (branch_name, city, region)
                              VALUES ('A', 'Hà Nội', 'NORTH')""")
        connection.execute("""INSERT INTO core.customers
            (name, dob, phone, address, city, segment, status)
            SELECT 'K' || n, DATE '1990-01-01', '090', '1, "Ngõ" 2', 'Hà Nội', 'MASS', 'ACTIVE'
              FROM generate_series(1, 5) n""")
        connection.execute("""INSERT INTO core.accounts
            (customer_id, branch_id, type, balance, status, opened_at)
            SELECT n, 1, 'CURRENT', n * 100, 'ACTIVE', now() FROM generate_series(1, 5) n""")
        add_transactions(connection, 5)
        connection.execute("""INSERT INTO payments.merchants (merchant_id, name, mcc, city)
                              VALUES ('M1', 'Cửa hàng', '5411', 'Huế'), ('M2', '', '5411', 'Huế'),
                                     ('M3', 'x', '5411', 'Huế')""")
        yield connection


def add_transactions(conn, count):
    conn.execute("""INSERT INTO core.transactions
        (account_id, direction, type, amount, balance_after, txn_time)
        SELECT 1, 'CREDIT', 'CASH_DEPOSIT', 10, 10, now() FROM generate_series(1, %s)""",
                 (count,))


def ingest(conn, source, storage, name):
    dataset = DATASETS[f"postgres.{name}"]
    return runner.run(conn, storage, dataset,
                      lambda checkpoint: postgres.extract(source, dataset, checkpoint))


def check(conn, storage, name, full=False):
    return verify(conn, conn, storage, DATASETS[f"postgres.{name}"], full)


class CountingStorage(Storage):
    reads = 0

    def read(self, path):
        self.reads += 1
        return super().read(path)


def verified_files(conn):
    return conn.execute("SELECT count(*) FROM meta.files WHERE verified_at IS NOT NULL"
                        ).fetchone()[0]


def test_every_dataset_matches_source(conn, source, tmp_path):
    storage = Storage(str(tmp_path))
    for name, dataset in DATASETS.items():
        ingest(conn, source, storage, dataset.name)
        assert check(conn, storage, dataset.name).ok, name


def test_watermark_takes_only_changes(conn, source, tmp_path):
    storage = Storage(str(tmp_path))
    first = ingest(conn, source, storage, "accounts")
    assert (first.files, first.rows) == (3, 5)
    assert ingest(conn, source, storage, "accounts").rows == 0

    source.execute("UPDATE core.accounts SET balance = 999 WHERE account_id IN (1, 3, 5)")
    assert check(conn, storage, "accounts", full=True).different == 3
    assert ingest(conn, source, storage, "accounts").rows == 3
    assert check(conn, storage, "accounts").ok


def test_cursor_takes_only_new_rows(conn, source, tmp_path):
    storage = Storage(str(tmp_path))
    assert ingest(conn, source, storage, "transactions").rows == 5
    add_transactions(source, 2)
    assert ingest(conn, source, storage, "transactions").rows == 2
    assert check(conn, storage, "transactions").ok


@pytest.mark.parametrize("name, again", [("accounts", 3), ("transactions", 5)])
def test_resume_after_failure(conn, source, tmp_path, name, again):
    class FailsOnSecondWrite(Storage):
        writes = 0

        def write(self, path, data):
            self.writes += 1
            if self.writes == 2:
                raise OSError("mất mạng")
            super().write(path, data)

    with pytest.raises(OSError):
        ingest(conn, source, FailsOnSecondWrite(str(tmp_path)), name)
    # accounts nhớ được batch đầu; transactions chưa xong ngày nào nên đọc lại cả ngày
    assert ingest(conn, source, Storage(str(tmp_path)), name).rows == again
    assert check(conn, Storage(str(tmp_path)), name).ok


def test_source_in_another_database(conn, dsn, tmp_path):
    """Nguồn nằm ở database khác, sổ theo dõi vẫn ở database chính."""
    name = "other_source"
    conn.execute(f"CREATE DATABASE {name}")
    try:
        with connect(dsn.rsplit("/", 1)[0] + f"/{name}") as other:
            other.execute("CREATE TABLE public.users (id INT PRIMARY KEY, name TEXT)")
            other.execute("INSERT INTO public.users VALUES (1, 'a'), (2, 'b'), (3, 'c')")
            dataset = replace(DATASETS["postgres.branches"], source="crm", name="users",
                              options={"table": "public.users", "key": "id", "batch_size": 2})
            storage = Storage(str(tmp_path))
            runner.run(conn, storage, dataset,
                       lambda checkpoint: postgres.extract(other, dataset, checkpoint))
            report = verify(conn, other, storage, dataset)
            assert report.ok and report.file_rows == 3
    finally:
        conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.mark.parametrize("name, change", [
    ("accounts", "UPDATE core.accounts SET balance = 7 WHERE account_id = 2"),
    ("transactions", """INSERT INTO core.transactions
        (account_id, direction, type, amount, balance_after, txn_time)
        VALUES (1, 'CREDIT', 'CASH_DEPOSIT', 1, 1, now())"""),
    ("branches", "UPDATE core.branches SET city = 'Huế'"),
])
def test_verify_downloads_only_new_files(conn, source, tmp_path, name, change):
    storage = CountingStorage(str(tmp_path))
    first = ingest(conn, source, storage, name).files
    assert check(conn, storage, name).ok
    assert storage.reads == first

    assert check(conn, storage, name).ok        # không có gì mới: không tải
    assert storage.reads == first

    source.execute(change)
    second = ingest(conn, source, storage, name).files
    assert check(conn, storage, name).ok
    assert storage.reads == first + second
    assert verified_files(conn) == first + second

    assert check(conn, storage, name, full=True).ok


@pytest.mark.parametrize("name, change, checkpoint", [
    ("accounts", "UPDATE core.accounts SET balance = 7 WHERE account_id = 2",
     "jsonb_build_object('since', now())"),
    ("transactions", """INSERT INTO core.transactions
        (account_id, direction, type, amount, balance_after, txn_time)
        VALUES (1, 'CREDIT', 'CASH_DEPOSIT', 1, 1, now())""",
     "jsonb_build_object('last_id', 6)"),
])
def test_verify_finds_skipped_rows(conn, source, tmp_path, name, change, checkpoint):
    """Checkpoint dời đi mà dòng mới không vào file nào: verify phải báo thiếu."""
    storage = Storage(str(tmp_path))
    ingest(conn, source, storage, name)
    assert check(conn, storage, name).ok
    source.execute(change)
    conn.execute(f"UPDATE meta.checkpoints SET value = {checkpoint}")
    assert check(conn, storage, name).missing == 1
    assert check(conn, storage, name).missing == 1      # chưa khớp thì không đánh dấu


def test_change_after_run_is_not_a_mismatch(conn, source, tmp_path):
    storage = Storage(str(tmp_path))
    ingest(conn, source, storage, "accounts")
    source.execute("UPDATE core.accounts SET balance = 7 WHERE account_id = 2")
    assert check(conn, storage, "accounts").ok


def test_verify_before_run_finishes_is_skipped(conn, source, tmp_path):
    storage = Storage(str(tmp_path))
    assert check(conn, storage, "accounts").note
    assert verified_files(conn) == 0
