"""ĐỌC DỮ LIỆU từ PostgreSQL, cắt thành các batch CSV nén (.csv.gz).

runner.py gọi extract(); extract() chọn một trong ba cách theo config/postgres.toml:

    _full       đọc cả bảng mỗi lần            (branches, merchants: bảng nhỏ)
    _cursor     chỉ đọc khóa lớn hơn lần trước (transactions: chỉ thêm, không sửa)
    _watermark  chỉ đọc dòng mới sửa gần đây   (7 bảng còn lại, theo cột updated_at)

Cả ba đều gọi _read() để đọc một batch.

Vì sao cursor an toàn: chỉ có một db_writer, nên khóa được ghi đúng thứ tự.
"""

from __future__ import annotations

import gzip
import io
from collections.abc import Iterator
from datetime import date, datetime, timedelta

import psycopg
from psycopg import sql

from ingestion.common.config import Dataset
from ingestion.common.runner import Batch

# Cửa vào: xem bảng dùng cách nào rồi giao cho hàm tương ứng.
def extract(conn: psycopg.Connection, dataset: Dataset,
            checkpoint: dict | None) -> Iterator[Batch]:
    """Trả về dần các batch của một bảng, kể từ checkpoint."""
    methods = {"full": _full, "cursor": _cursor, "watermark": _watermark}
    method = methods[dataset.method]
    if dataset.options.get("partition_by_date"):
        method = _by_date
    yield from method(conn, dataset, checkpoint or {})


# Lấy lại các dòng có date_column trong [start, end], mỗi tháng một lượt. Không đụng checkpoint.
def backfill(conn: psycopg.Connection, dataset: Dataset, start: date, end: date) -> Iterator[Batch]:
    key, size = dataset.options["key"], _batch_size(dataset)
    column = sql.Identifier(dataset.options["date_column"])
    for lower, upper in month_windows(start, end):
        if dataset.options.get("partition_by_date"):
            for day, data, rows in _read_days(conn, dataset, [_window(column, lower, upper)], []):
                yield Batch(data, rows, "csv.gz", None, data_date=day)
            continue
        after = None
        while True:
            conditions, params = [_window(column, lower, upper)], []
            if after is not None:
                conditions.append(_greater([key]))
                params.append(after)
            data, rows, last = _read(conn, table_of(dataset), [key], conditions, params, size)
            if rows:
                yield Batch(data, rows, "csv.gz", None)
            if rows < size:
                break
            after = last[0]


def _window(column: sql.Identifier, lower: date, upper: date) -> sql.Composed:
    """lower <= cột < upper, tính theo giờ UTC."""
    return sql.SQL("{c} >= {lower}::timestamptz AND {c} < {upper}::timestamptz").format(
        c=column, lower=sql.Literal(f"{lower}T00:00:00+00:00"),
        upper=sql.Literal(f"{upper}T00:00:00+00:00"))


def month_windows(start: date, end: date) -> Iterator[tuple[date, date]]:
    """Cắt [start, end] theo tháng, mỗi đoạn là [từ, đến) — "đến" không tính."""
    stop = end + timedelta(days=1)
    while start < stop:
        next_month = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
        yield start, min(next_month, stop)
        start = next_month


# "core.accounts" trong cấu hình -> tên bảng an toàn để ghép vào SQL.
def table_of(dataset: Dataset) -> sql.Identifier:
    return sql.Identifier(*dataset.options["table"].split("."))


# Số dòng tối đa mỗi file.
def _batch_size(dataset: Dataset) -> int:
    return dataset.options["batch_size"]


# Lấy cả bảng, mỗi lần một batch theo thứ tự khóa.
# "after" là khóa cuối của batch trước. Ít dòng hơn batch_size nghĩa là đã hết bảng.
def _full(conn, dataset, checkpoint) -> Iterator[Batch]:
    key, size, after = dataset.options["key"], _batch_size(dataset), None
    while True:
        conditions = [] if after is None else [_greater([key])]
        params = [] if after is None else [after]
        data, rows, last = _read(conn, table_of(dataset), [key], conditions, params, size)
        if rows:
            yield Batch(data, rows, "csv.gz", None)      # không cần nhớ mốc
        if rows < size:
            return
        after = last[0]


# Ví dụ: lần trước lấy đến transaction_id 100 -> lần này chỉ lấy 101 trở đi.
# Sau mỗi batch, checkpoint = khóa cuối vừa lấy.
def _cursor(conn, dataset, checkpoint) -> Iterator[Batch]:
    key, size = dataset.options["key"], _batch_size(dataset)
    last_id = checkpoint.get("last_id", 0)
    while True:
        data, rows, last = _read(conn, table_of(dataset), [key], [_greater([key])],
                                 [last_id], size)
        if not rows:
            return
        last_id = last[0]
        yield Batch(data, rows, "csv.gz", {"last_id": last_id})
        if rows < size:
            return


# Ví dụ: lần trước bắt đầu lúc 10:00 -> lần này lấy dòng có updated_at sau 09:55
# (lùi 5 phút cho chắc). Dòng mới và dòng bị sửa đều có updated_at mới.
def _watermark(conn, dataset, checkpoint) -> Iterator[Batch]:
    """Checkpoint có hai dạng:

    {"since": T}                                  lần trước đã xong, bắt đầu lúc T
    {"since": T|None, "after": [...], "started_at": S}   đang lấy dở, chạy tiếp từ "after"
    """
    key, size = dataset.options["key"], _batch_size(dataset)
    overlap = dataset.options["overlap_minutes"]
    since, after = checkpoint.get("since"), checkpoint.get("after")
    started_at = checkpoint.get("started_at") or conn.execute(
        "SELECT now()").fetchone()[0].isoformat()
    # lần đầu đi theo khóa chính; các lần sau đi theo (updated_at, khóa)
    order = [key] if since is None else ["updated_at", key]

    while True:
        # Mỗi vòng: ghép điều kiện lọc -> đọc một batch -> còn thì đi tiếp.
        conditions, params = [], []
        if since is not None:
            conditions.append(sql.SQL("updated_at > %s::timestamptz - make_interval(mins => %s)"))
            params += [since, overlap]
        if after is not None:
            conditions.append(_greater(order))
            params += after
        data, rows, last = _read(conn, table_of(dataset), order, conditions, params, size)
        if rows < size:
            # batch cuối (có thể rỗng): lần sau lấy từ giờ lần này bắt đầu
            yield Batch(data, rows, "csv.gz", {"since": started_at})
            return
        after = [v.isoformat() if isinstance(v, datetime) else v for v in last]
        yield Batch(data, rows, "csv.gz",
                    {"since": since, "after": after, "started_at": started_at})


def _by_date(conn, dataset, checkpoint) -> Iterator[Batch]:
    """Bảng chỉ thêm, chia file theo ngày (transactions).

    Lần đầu đọc theo NGÀY, mỗi lượt một tháng, vì khóa không tăng theo thời gian trong dữ liệu
    seed. Các lần sau đọc theo KHÓA như cursor, rồi tách theo ngày.

    Checkpoint:  {"last_id": N}                     đã lấy đến khóa N
                 {"upper_id": N, "next_day": D}     lần đầu đang dở, chạy tiếp từ ngày D
    """
    if "last_id" not in checkpoint:
        yield from _first_load(conn, dataset, checkpoint)
        return
    key, size = sql.Identifier(dataset.options["key"]), _batch_size(dataset)
    table, last_id = table_of(dataset), checkpoint["last_id"]
    while True:
        upper, count = conn.execute(sql.SQL(
            "SELECT max({key}), count(*) FROM (SELECT {key} FROM {table} WHERE {key} > %s "
            "ORDER BY {key} LIMIT {size}) AS batch").format(
                key=key, table=table, size=sql.Literal(size)), (last_id,)).fetchone()
        if not count:
            return
        in_range = sql.SQL("{key} > {low} AND {key} <= {high}").format(
            key=key, low=sql.Literal(last_id), high=sql.Literal(upper))
        groups = _read_days(conn, dataset, [in_range], [])
        for number, (day, data, rows) in enumerate(groups, start=1):
            # chỉ dời mốc sau file cuối của batch
            mark = {"last_id": upper} if number == len(groups) else None
            yield Batch(data, rows, "csv.gz", mark, data_date=day)
        last_id = upper
        if count < size:
            return


def _first_load(conn, dataset, checkpoint) -> Iterator[Batch]:
    key, table = sql.Identifier(dataset.options["key"]), table_of(dataset)
    column = sql.Identifier(dataset.options["date_column"])
    upper = checkpoint.get("upper_id") or conn.execute(
        sql.SQL("SELECT max({}) FROM {}").format(key, table)).fetchone()[0]
    if upper is None:
        return                      # bảng trống
    bounded = sql.SQL("{} <= {}").format(key, sql.Literal(upper))
    first, last = conn.execute(sql.SQL(
        "SELECT (min({c}) AT TIME ZONE 'UTC')::date, (max({c}) AT TIME ZONE 'UTC')::date "
        "FROM {t} WHERE {w}").format(c=column, t=table, w=bounded)).fetchone()
    if "next_day" in checkpoint:
        first = date.fromisoformat(checkpoint["next_day"])
    for lower, until in month_windows(first, last):
        groups = _read_days(conn, dataset, [_window(column, lower, until), bounded], [])
        for number, (day, data, rows) in enumerate(groups):
            day_done = number + 1 == len(groups) or groups[number + 1][0] != day
            mark = ({"upper_id": upper, "next_day": str(day + timedelta(days=1))}
                    if day_done else None)
            yield Batch(data, rows, "csv.gz", mark, data_date=day)
    yield Batch(b"", 0, "csv.gz", {"last_id": upper})      # xong lần đầu


def _read_days(conn: psycopg.Connection, dataset: Dataset, conditions: list,
               params: list) -> list[tuple[date, bytes, int]]:
    """Đọc một lượt, cắt thành (ngày, CSV nén, số dòng). Ngày quá batch_size dòng thì nhiều phần.

    Thêm cột _day ở đầu để biết dòng thuộc ngày nào, rồi cắt cột đó đi: phần còn lại giữ
    nguyên từng byte như PostgreSQL xuất ra. COPY trả mỗi lần đúng một dòng."""
    query = sql.SQL(
        "SELECT ({column} AT TIME ZONE 'UTC')::date AS _day, batch.* FROM {table} AS batch "
        "WHERE {where} ORDER BY 1, {key}").format(
            column=sql.Identifier(dataset.options["date_column"]), table=table_of(dataset),
            where=sql.SQL(" AND ").join(conditions),
            key=sql.Identifier(dataset.options["key"]))
    size, header, parts = _batch_size(dataset), None, []     # parts: [ngày, các dòng]
    with conn.transaction():
        statement = sql.SQL("COPY ({}) TO STDOUT WITH (FORMAT csv, HEADER)").format(query)
        with conn.cursor().copy(statement, params or None) as copy:
            for chunk in copy:
                day, _, line = bytes(chunk).partition(b",")
                if header is None:
                    header = line
                    continue
                if not parts or parts[-1][0] != day or len(parts[-1][1]) >= size:
                    if parts:
                        parts[-1] = _pack(parts[-1], header)    # nén ngay cho đỡ tốn RAM
                    parts.append([day, []])
                parts[-1][1].append(line)
    if parts:
        parts[-1] = _pack(parts[-1], header)
    return parts


def _pack(part: list, header: bytes) -> tuple[date, bytes, int]:
    day, lines = part
    data = gzip.compress(header + b"".join(lines), mtime=0)
    return date.fromisoformat(day.decode()), data, len(lines)


def _greater(columns: list[str]) -> sql.Composed:
    """(a, b) > (%s, %s): các dòng đứng sau một vị trí theo thứ tự sắp xếp."""
    return sql.SQL("({}) > ({})").format(
        sql.SQL(", ").join(map(sql.Identifier, columns)),
        sql.SQL(", ").join(sql.Placeholder() * len(columns)))


# Đọc một batch trong một transaction:
#   1. hỏi trước: batch có mấy dòng, dòng cuối nằm ở đâu (để đặt checkpoint)
#   2. COPY đúng những dòng đó ra CSV và nén lại trong bộ nhớ
def _read(conn: psycopg.Connection, table: sql.Identifier, order: list[str],
          conditions: list, params: list, limit: int) -> tuple[bytes, int, tuple | None]:
    """Đọc một batch: (CSV nén, số dòng, giá trị các cột sắp xếp của dòng cuối)."""
    columns = sql.SQL(", ").join(map(sql.Identifier, order))
    descending = sql.SQL(", ").join(sql.SQL("{} DESC").format(sql.Identifier(c)) for c in order)
    where = sql.SQL(" AND ").join(conditions) if conditions else sql.SQL("TRUE")
    query = sql.SQL("SELECT * FROM {} WHERE {} ORDER BY {} LIMIT {}").format(
        table, where, columns, sql.Literal(limit))
    buffer = io.BytesIO()
    # REPEATABLE READ: hai câu lệnh dưới đây nhìn thấy cùng một dữ liệu
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        last = conn.execute(
            sql.SQL("SELECT {}, count(*) OVER () FROM ({}) AS batch ORDER BY {} LIMIT 1")
            .format(columns, query, descending), params or None).fetchone()
        if last is None:
            return b"", 0, None
        with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as archive:
            statement = sql.SQL("COPY ({}) TO STDOUT WITH (FORMAT csv, HEADER)").format(query)
            with conn.cursor().copy(statement, params or None) as copy:
                for chunk in copy:
                    archive.write(chunk)
    return buffer.getvalue(), last[-1], last[:-1]
