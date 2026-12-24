"""KIỂM TRA: file đã lưu có khớp bảng nguồn không. cli.py gọi verify() khi bạn chạy lệnh verify.

Hai kiểu:
    mặc định   chỉ tải file CHƯA đối chiếu, và chỉ so phần nguồn thay đổi từ lần verify trước
    --full     tải mọi file, so cả bảng (chậm hơn; thấy được dòng bị xóa và file cũ bị hỏng)

Cách làm: tải file về bảng tạm -> mỗi khóa giữ bản mới nhất -> so từng dòng với nguồn.
Khớp thì đánh dấu verified_at trong meta.files; lệch thì không đánh dấu.

"Phần nguồn thay đổi" tùy cách lấy:
    cursor     khóa lớn hơn mốc đã kiểm tra, đến khóa cuối đã lấy
    watermark  updated_at sau mốc đã kiểm tra, đến giờ bắt đầu của lần run gần nhất
    full       bản chụp của lần run gần nhất
"""

from __future__ import annotations

import gzip
import hashlib
import logging
from dataclasses import dataclass

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from ingestion.common import state
from ingestion.common.config import Dataset
from ingestion.common.storage import Storage
from ingestion.sources import csv_files
from ingestion.sources.postgres import table_of

log = logging.getLogger("ingestion")


@dataclass
class Report:
    files: int = 0       # số file đã tải về để kiểm tra
    source_rows: int = 0  # số dòng nguồn thuộc phạm vi kiểm tra
    file_rows: int = 0   # số khóa khác nhau đọc được từ file
    missing: int = 0     # nguồn có, file không có
    extra: int = 0       # file có, nguồn không còn
    different: int = 0   # cùng khóa nhưng khác giá trị
    note: str | None = None   # lý do không kiểm tra được
    lost: int = 0        # file có trong catalog nhưng mất hoặc hỏng trong storage

    @property
    def ok(self) -> bool:
        return not (self.note or self.lost or self.missing or self.extra or self.different)


def verify(meta: psycopg.Connection, conn: psycopg.Connection, storage: Storage,
           dataset: Dataset, full: bool = False) -> Report:
    """meta: nơi có schema meta. conn: database nguồn của bộ dữ liệu."""
    # 1. Tìm phạm vi cần so.
    checkpoint = state.get_checkpoint(meta, dataset.id)
    complete = _complete(dataset, checkpoint)
    if not full and not complete:
        return Report(note="chưa lấy xong, chạy run rồi verify lại")
    scope = comparable = sql.SQL("TRUE")
    upto = None
    if dataset.method == "cursor" and complete:
        upto = {"key": checkpoint["last_id"]}
        if not full:
            scope = _between(sql.Identifier(dataset.options["key"]), _last_upto(meta, dataset),
                             upto, "key")
    elif dataset.method == "watermark" and complete:
        upto = {"time": checkpoint["since"]}
        if not full:
            scope = _between(sql.Identifier("updated_at"), _last_upto(meta, dataset),
                             upto, "time")
            # dòng sửa SAU lần run không so: file chưa thể có giá trị mới
            comparable = sql.SQL("s.updated_at <= {}").format(sql.Literal(upto["time"]))

    # 2. Chọn file cần tải.
    files = _files(meta, dataset, full)
    if not files and dataset.method == "full" and not full and _was_verified(meta, dataset):
        return Report()                  # bản chụp mới nhất đã kiểm tra rồi

    # 3. Nạp file vào bảng tạm và so với nguồn.
    report = _compare(conn, storage, dataset, files, scope, comparable)

    # 4. Khớp thì đánh dấu, để lần sau không tải lại.
    if report.ok and complete and files:
        meta.execute("""UPDATE meta.files SET verified_at = now(), verified_upto = %s
                         WHERE file_id = ANY(%s)""",
                     (Jsonb(upto) if upto else None, [f[0] for f in files]))
    return report


def verify_files(meta: psycopg.Connection, storage: Storage, dataset: Dataset,
                 full: bool = False) -> Report:
    """Cho CSV và API: file trong storage còn nguyên vẹn không (so sha256).

    CSV còn so thêm với thư mục nguồn: file nào có dữ liệu cũng phải có bản giống hệt đã lưu
    (nếu không thì tính là thiếu)."""
    report = Report()
    files = _files(meta, dataset, full)
    for _, path, sha256 in files:
        report.files += 1
        try:
            same = hashlib.sha256(storage.read(path)).hexdigest() == sha256
        except FileNotFoundError:
            same = False
        report.different += not same
    if dataset.type == "csv":
        saved = {row[0] for row in meta.execute(
            "SELECT sha256 FROM meta.files WHERE dataset = %s", (dataset.id,)).fetchall()}
        for path in csv_files.source_files(dataset):
            data = path.read_bytes()
            if csv_files.inspect(data, dataset.options["key"], path.name)[0]:
                report.source_rows += 1
                report.missing += hashlib.sha256(data).hexdigest() not in saved
    if report.ok and files:
        meta.execute("UPDATE meta.files SET verified_at = now() WHERE file_id = ANY(%s)",
                     ([f[0] for f in files],))
    return report


def _complete(dataset: Dataset, checkpoint: dict | None) -> bool:
    """Lần lấy trước đã xong trọn vẹn chưa. Bảng full không dùng checkpoint."""
    if dataset.method == "full":
        return True
    if dataset.method == "cursor":
        return bool(checkpoint and "last_id" in checkpoint)
    return bool(checkpoint and checkpoint.get("since") and "after" not in checkpoint)


def _last_upto(meta: psycopg.Connection, dataset: Dataset) -> dict | None:
    """Mốc của lần verify thành công gần nhất. None = chưa verify lần nào."""
    row = meta.execute("""SELECT verified_upto FROM meta.files
                           WHERE dataset = %s AND verified_upto IS NOT NULL
                           ORDER BY file_id DESC LIMIT 1""", (dataset.id,)).fetchone()
    return row[0] if row else None


def _between(column: sql.Identifier, lower: dict | None, upper: dict, name: str) -> sql.Composable:
    """Điều kiện: lower < cột <= upper (chưa có lower thì chỉ chặn trên)."""
    condition = sql.SQL("{} <= {}").format(column, sql.Literal(upper[name]))
    if lower:
        condition = sql.SQL("{} AND {} > {}").format(condition, column, sql.Literal(lower[name]))
    return condition


def _files(meta: psycopg.Connection, dataset: Dataset, full: bool) -> list[tuple]:
    """(file_id, path, sha256) của các file cần tải, theo thứ tự tạo."""
    query = "SELECT file_id, path, sha256 FROM meta.files WHERE dataset = %(dataset)s"
    if dataset.method == "full":        # mỗi lần chạy là một bản chụp đầy đủ: lấy bản cuối
        query += """ AND run_id = (SELECT run_id FROM meta.runs
                                    WHERE dataset = %(dataset)s AND status = 'SUCCESS'
                                    ORDER BY started_at DESC LIMIT 1)"""
    if not full:
        query += " AND verified_at IS NULL"
    return meta.execute(query + " ORDER BY file_id", {"dataset": dataset.id}).fetchall()


def _was_verified(meta: psycopg.Connection, dataset: Dataset) -> bool:
    return meta.execute("""SELECT EXISTS (SELECT 1 FROM meta.files
                            WHERE dataset = %s AND verified_at IS NOT NULL)""",
                        (dataset.id,)).fetchone()[0]


def _compare(conn: psycopg.Connection, storage: Storage, dataset: Dataset, files: list[tuple],
             scope: sql.Composable, comparable: sql.Composable) -> Report:
    """Bảng tạm tự mất khi transaction kết thúc."""
    table, key = table_of(dataset), sql.Identifier(dataset.options["key"])
    lost = 0
    with conn.transaction():
        # Bảng tạm _raw giống bảng nguồn, thêm cột _file = file số mấy.
        conn.execute(sql.SQL("CREATE TEMP TABLE _raw (LIKE {}) ON COMMIT DROP").format(table))
        conn.execute("ALTER TABLE _raw ADD COLUMN _file BIGINT")
        # Tải từng file, kiểm tra dấu vân tay, giải nén, nạp vào _raw.
        for file_id, path, sha256 in files:
            try:
                data = storage.read(path)
            except FileNotFoundError:
                data = None
            if data is None or hashlib.sha256(data).hexdigest() != sha256:
                lost += 1
                log.error("%s: file mất hoặc hỏng: %s", dataset.id, path)
                continue
            text = gzip.decompress(data)
            header = text[:text.index(b"\n")].decode().split(",")
            conn.execute(sql.SQL("ALTER TABLE _raw ALTER COLUMN _file SET DEFAULT {}")
                         .format(sql.Literal(file_id)))
            statement = sql.SQL("COPY _raw ({}) FROM STDIN WITH (FORMAT csv, HEADER)").format(
                sql.SQL(", ").join(map(sql.Identifier, header)))
            with conn.cursor().copy(statement) as copy:
                copy.write(text)

        # Một dòng bị sửa sẽ xuất hiện ở nhiều file: giữ bản ở file mới nhất.
        conn.execute(sql.SQL("""CREATE TEMP TABLE _latest ON COMMIT DROP AS
                                SELECT DISTINCT ON ({key}) * FROM _raw
                                 ORDER BY {key}, _file DESC""").format(key=key))
        conn.execute("ALTER TABLE _latest DROP COLUMN _file")
        conn.execute("ANALYZE _latest")

        def count(query: str) -> int:
            return conn.execute(sql.SQL(query).format(
                source=table, key=key, scope=scope, comparable=comparable)).fetchone()[0]

        return Report(
            files=len(files),
            lost=lost,
            source_rows=count("SELECT count(*) FROM {source} WHERE {scope}"),
            file_rows=count("SELECT count(*) FROM _latest"),
            missing=count("""SELECT count(*) FROM {source} s WHERE {scope} AND NOT EXISTS
                             (SELECT 1 FROM _latest l WHERE l.{key} = s.{key})"""),
            extra=count("""SELECT count(*) FROM _latest l WHERE NOT EXISTS
                           (SELECT 1 FROM {source} s WHERE s.{key} = l.{key})"""),
            different=count("""SELECT count(*) FROM _latest l JOIN {source} s USING ({key})
                                WHERE {comparable} AND ROW(l.*) IS DISTINCT FROM ROW(s.*)"""))
