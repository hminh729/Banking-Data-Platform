"""CỬA VÀO của ingestion: file này được gọi đầu tiên khi bạn gõ lệnh.

    uv run --env-file .env python -m ingestion.cli <lệnh>
    uv run --env-file .env python -m ingestion.cli run postgres
    
    datasets            liệt kê các bộ dữ liệu đã cấu hình
    check               thử database và storage
    run postgres        lấy dữ liệu (nguồn: postgres, payments, api)
    backfill postgres.transactions --from 2026-12-01 --to 2026-12-07
                        lấy lại một khoảng ngày, không đụng checkpoint
    verify postgres     đối chiếu file mới với bảng nguồn (--full: mọi file)
    status              đã lấy đến đâu

File này không tự đọc dữ liệu. Nó chỉ nhận lệnh rồi gọi các file khác:
    common/config.py     đọc danh sách bộ dữ liệu
    common/db.py         kết nối PostgreSQL
    common/storage.py    nơi lưu file (máy bạn hoặc R2)
    common/runner.py     điều khiển một lần lấy dữ liệu
    sources/postgres.py  đọc bảng thành file CSV nén
    sources/csv_files.py đọc file CSV thanh toán
    sources/api.py       gọi API, có thử lại
    verify.py            đối chiếu

Cách chạy đầy đủ: docs/ingestion.md.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date

import typer

from ingestion import verify as verification
from ingestion.common import runner, state
from ingestion.common.config import Dataset, env, load_datasets
from ingestion.common.db import connect
from ingestion.common.storage import Storage
from ingestion.sources import api, csv_files, postgres

app = typer.Typer(help="Ingestion của FinBank", no_args_is_help=True)


# Chạy trước mọi lệnh: bật log. Thêm -v để log chi tiết hơn.
@app.callback()
def main(verbose: bool = typer.Option(False, "--verbose", "-v", help="Log chi tiết")) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@app.command()
def datasets() -> None:
    """Liệt kê các bộ dữ liệu đã cấu hình."""
    for dataset in load_datasets().values():
        typer.echo(f"{dataset.id:36} {dataset.method:10} {dataset.owner:8} {dataset.description}")


@app.command()
def check() -> None:
    """Thử kết nối database, schema meta và ghi, đọc, xóa một file trong storage."""
    with connect() as conn:
        conn.execute("SELECT 1 FROM meta.checkpoints LIMIT 1")
    typer.echo("database: ok")
    storage = Storage()
    path = f"_check/{uuid.uuid4().hex}"
    storage.write(path, b"ok")
    try:
        if storage.read(path) != b"ok":
            raise typer.Exit(1)
    finally:
        storage.delete(path)
    typer.echo(f"storage: ok ({storage.uri})")


# Dùng cho run và verify: đổi chữ bạn gõ thành danh sách bộ dữ liệu.
# "postgres" = cả 10 bảng; "postgres.cards" = một bảng. Gõ sai tên thì báo lỗi ngay.
def select(names: list[str]) -> list[Dataset]:
    """Đổi "postgres" hoặc "postgres.cards" thành danh sách bộ dữ liệu."""
    datasets = load_datasets()
    selected = {}
    for name in names:
        matches = [d for d in datasets.values() if name in (d.id, d.source)]
        if not matches:
            raise typer.BadParameter(f"không có bộ dữ liệu {name!r} (xem lệnh datasets)")
        selected.update((d.id, d) for d in matches)
    return list(selected.values())


NAMES = typer.Argument(..., help="postgres, payments, api hoặc <nguồn>.<tên> (nhiều tên được)")


def open_sources(selected: list[Dataset]) -> dict:
    """Mỗi database nguồn (theo connection_env) mở một kết nối, dùng chung cho các bảng của nó."""
    names = {d.connection_env for d in selected if d.type == "postgres"}
    return {name: connect(env(name)) for name in names}


def extractor(dataset: Dataset, databases: dict) -> runner.Extractor:
    """Chọn code đọc theo loại nguồn, trả về hàm extract(checkpoint) cho runner."""
    if dataset.type == "postgres":
        source = databases[dataset.connection_env]
        return lambda checkpoint: postgres.extract(source, dataset, checkpoint)
    if dataset.type == "csv":
        return lambda checkpoint: csv_files.extract(dataset, checkpoint)

    def from_api(checkpoint):
        with api.client(env(dataset.connection_env), dataset) as http:
            yield from api.extract(http, dataset, checkpoint)
    return from_api


@app.command()
def run(names: list[str] = NAMES) -> None:
    """Lấy dữ liệu: lần đầu lấy toàn bộ, các lần sau lấy phần mới hoặc đã sửa."""
    selected = select(names)
    storage = Storage()
    # In nơi sẽ lưu, để bạn biết đang ghi lên R2 hay vào thư mục trên máy.
    typer.echo(f"storage: {storage.uri}")
    # Kết nối đọc và kết nối ghi sổ tách riêng, để việc này không chặn việc kia:
    # "databases" đọc dữ liệu nghiệp vụ; "meta" ghi sổ theo dõi, luôn nằm ở DATABASE_URL.
    databases = open_sources(selected)
    try:
        with connect() as meta:
            # Làm từng bộ một. runner lo phần khóa, lưu file, ghi checkpoint;
            # extractor lo phần đọc dữ liệu.
            for dataset in selected:
                try:
                    runner.run(meta, storage, dataset, extractor(dataset, databases))
                except state.AlreadyRunning:
                    typer.echo(f"{dataset.id}: đang có tiến trình khác chạy", err=True)
                    raise typer.Exit(1)
    finally:
        for connection in databases.values():
            connection.close()


def backfiller(dataset: Dataset, databases: dict, start: date, end: date) -> runner.Extractor:
    """Như extractor(), nhưng lấy theo khoảng ngày; checkpoint truyền vào bị bỏ qua."""
    if dataset.type == "postgres":
        source = databases[dataset.connection_env]
        return lambda _: postgres.backfill(source, dataset, start, end)
    if dataset.type == "csv":
        return lambda _: csv_files.backfill(dataset, start, end)

    def from_api(_):
        with api.client(env(dataset.connection_env), dataset) as http:
            yield from api.backfill(http, dataset, start, end)
    return from_api


def parse_day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise typer.BadParameter(f"{value!r}: ngày phải có dạng YYYY-MM-DD") from None


@app.command()
def backfill(names: list[str] = NAMES,
             start: str = typer.Option(..., "--from", help="Ngày đầu, YYYY-MM-DD (UTC)"),
             end: str = typer.Option(None, "--to", help="Ngày cuối, tính cả; bỏ trống = một ngày")
             ) -> None:
    """Lấy lại dữ liệu của một ngày hoặc khoảng ngày. Checkpoint giữ nguyên."""
    first = parse_day(start)
    last = parse_day(end) if end else first
    if last < first:
        raise typer.BadParameter("--to phải sau --from")
    selected = select(names)
    storage = Storage()
    typer.echo(f"storage: {storage.uri}")
    databases = open_sources(selected)
    try:
        with connect() as meta:
            for dataset in selected:
                if dataset.method == "full":
                    typer.echo(f"{dataset.id}: bỏ qua, mỗi lần run đã lấy cả bảng")
                    continue
                try:
                    runner.run(meta, storage, dataset,
                               backfiller(dataset, databases, first, last),
                               replace=True)
                except state.AlreadyRunning:
                    typer.echo(f"{dataset.id}: đang có tiến trình khác chạy", err=True)
                    raise typer.Exit(1)
    finally:
        for connection in databases.values():
            connection.close()


@app.command()
def verify(names: list[str] = NAMES,
           full: bool = typer.Option(False, "--full", help="Tải và so lại mọi file")) -> None:
    """So file mới (chưa đối chiếu) với nguồn; chạy run trước."""
    selected = select(names)
    storage, failed = Storage(), False
    databases = open_sources(selected)
    try:
        with connect() as meta:
            # Đối chiếu từng bộ, in một dòng kết quả.
            for dataset in selected:
                if dataset.type == "postgres":
                    report = verification.verify(meta, databases[dataset.connection_env],
                                                 storage, dataset, full)
                    detail = (f"nguồn={report.source_rows} trong file={report.file_rows} "
                              f"mất={report.lost} thiếu={report.missing} thừa={report.extra} "
                              f"khác={report.different}")
                else:
                    report = verification.verify_files(meta, storage, dataset, full)
                    detail = f"thiếu={report.missing} hỏng={report.different}"
                failed = failed or not report.ok
                if report.note:
                    typer.echo(f"{dataset.id:36} BỎ QUA {report.note}")
                    continue
                typer.echo(f"{dataset.id:36} {'OK ' if report.ok else 'LỆCH'} "
                           f"file tải={report.files} {detail}")
    finally:
        for connection in databases.values():
            connection.close()
    if failed:
        raise typer.Exit(1)


@app.command()
def status() -> None:
    """Checkpoint và kết quả lần chạy gần nhất của từng bộ dữ liệu."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT DISTINCT ON (r.dataset) r.dataset, r.status, r.started_at, c.value
                 FROM meta.runs r LEFT JOIN meta.checkpoints c USING (dataset)
                ORDER BY r.dataset, r.started_at DESC""").fetchall()
    if not rows:
        typer.echo("chưa có lần chạy nào")
    for dataset, status, started, checkpoint in rows:
        typer.echo(f"{dataset:36} {status:8} {started:%Y-%m-%d %H:%M:%S} {checkpoint}")


if __name__ == "__main__":
    app()
