"""Test runner.py bằng nguồn giả (các con số), trên database tạm (xem conftest.py):
chạy hai lần, lỗi giữa chừng, lỗi ghi file, hai tiến trình cùng chạy.
"""

import pytest

from ingestion.common import state
from ingestion.common.config import Dataset
from ingestion.common.db import connect
from ingestion.common.runner import Batch, run
from ingestion.common.storage import Storage

DATASET = Dataset("test", "numbers", "cursor", "me", "dữ liệu thử")


def numbers(limit: int, fail_at: int | None = None):
    """Nguồn giả: các số 1..limit, mỗi batch 2 số."""
    def extract(checkpoint):
        last = checkpoint["last"] if checkpoint else 0
        while last < limit:
            chunk = list(range(last + 1, min(last + 2, limit) + 1))
            if fail_at in chunk:
                raise RuntimeError("boom")
            last = chunk[-1]
            yield Batch("\n".join(map(str, chunk)).encode(), len(chunk), "csv", {"last": last})
    return extract


def stored(conn, storage):
    paths = conn.execute("SELECT path FROM meta.files ORDER BY file_id").fetchall()
    return [int(n) for (path,) in paths for n in storage.read(path).split()]


def test_run_twice_adds_nothing(conn, tmp_path):
    storage = Storage(str(tmp_path))
    assert run(conn, storage, DATASET, numbers(5)).rows == 5
    assert run(conn, storage, DATASET, numbers(5)).files == 0
    assert stored(conn, storage) == [1, 2, 3, 4, 5]


def test_failure_keeps_checkpoint_and_rerun_completes(conn, tmp_path):
    storage = Storage(str(tmp_path))
    with pytest.raises(RuntimeError):
        run(conn, storage, DATASET, numbers(6, fail_at=5))
    assert state.get_checkpoint(conn, DATASET.id) == {"last": 4}
    assert conn.execute("SELECT status FROM meta.runs").fetchall() == [("FAILED",)]
    run(conn, storage, DATASET, numbers(6))
    assert stored(conn, storage) == [1, 2, 3, 4, 5, 6]


def test_storage_error_does_not_move_checkpoint(conn, tmp_path):
    class Broken(Storage):
        def write(self, path, data):
            raise OSError("no space")

    with pytest.raises(OSError):
        run(conn, Broken(str(tmp_path)), DATASET, numbers(4))
    assert state.get_checkpoint(conn, DATASET.id) is None
    assert conn.execute("SELECT count(*) FROM meta.files").fetchone()[0] == 0


def test_second_runner_is_rejected(conn, dsn, tmp_path):
    with connect(dsn) as other:
        state.lock(other, DATASET.id)
        with pytest.raises(state.AlreadyRunning):
            run(conn, Storage(str(tmp_path)), DATASET, numbers(2))
