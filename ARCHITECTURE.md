# Kiến trúc FinBank Data Platform

Project học Data Engineering trên một ngân hàng giả lập. Toàn bộ dữ liệu là giả.
Lộ trình và tiêu chí hoàn thành từng giai đoạn: [`ROADMAP.md`](ROADMAP.md).

## Trạng thái hiện tại

Tiến độ từng giai đoạn: mục **Tiến độ** trong [`ROADMAP.md`](ROADMAP.md).

| Có code | Còn trống (chỉ có `.gitkeep`) |
|---|---|
| `source_system/`, `compose.yaml`, `ingestion/` | `orchestration/`, `processing/`, `lakehouse/`, `warehouse/`, `serving/` |

## Luồng dữ liệu hiện có

```
seed.py ─────► PostgreSQL ◄───── db_writer.py (chạy liên tục)
               core, payments, sim
                     │
                     └─► file_writer.py ─► data/landing/payments/*.csv

api.py (FastAPI) ─► /fx-rates, /interest-rates, /macro-indicators, /health
```

## Cấu trúc thư mục

```
source_system/
  data_generator/
    seed.py          lịch sử ban đầu (một lần, database rỗng)
    db_writer.py     sinh sự kiện mới liên tục: payment, khách, vay, tiền gửi, trả nợ, bất thường
    file_writer.py   xuất payment_orders mới ra CSV theo batch
  external_apis/
    api.py           API giả lập
    rates.py         chuỗi ngẫu nhiên và lãi suất, dùng chung với seed.py, db_writer.py
  postgres/migrations/
    sql/             SQL viết tay (schema nằm ở đây)
    versions/        revision Alembic, gọi file SQL
ingestion/
  cli.py             lệnh: datasets, check, run, backfill, verify, status
  sources/           mỗi nguồn một module đọc dữ liệu (postgres.py, csv_files.py, api.py)
  verify.py          đối chiếu file thô với nguồn
  config/*.toml      một file cho mỗi nguồn: loại, biến kết nối, phương pháp, người phụ trách, mô tả
  common/            cấu hình, storage (STORAGE_URI), database, trạng thái, khung chạy
tests/unit, tests/integration              pytest (integration tạo database tạm)
compose.yaml                               PostgreSQL 16, wal_level=logical
docs/erd.md                                ERD và ghi chú thiết kế
docs/finbank_classdiagram.md               class diagram, khớp Visual Paradigm
docs/analytics_queries.sql                 truy vấn nghiệp vụ
docs/data_dictionary.md                    mô tả từng bảng, cột
docs/explain_analyze.md, .sql              bài tập index và EXPLAIN ANALYZE
docs/ingestion.md                          cách chạy ingestion, cấu hình R2
docs/commands.md                           tổng hợp mọi lệnh
docs/data_catalog.md                       mô tả các bộ dữ liệu thô
data/                                      file sinh ra, không commit
```

## Database

| Schema | Bảng | Vai trò |
|---|---|---|
| `core` | `branches`, `customers`, `customer_address_history`, `accounts`, `cards`, `transactions`, `loans`, `loan_payment_history`, `deposits` | Core banking, có ingest |
| `payments` | `payment_orders`, `merchants` | Hệ thống thanh toán, nguồn của CSV |
| `sim` | `customer_profile`, `export_state`, `ground_truth` | Nội bộ simulator, **không ingest** |
| `meta` | `runs`, `files`, `checkpoints` | Trạng thái ingestion và catalog file thô, **không ingest** |

- Thẻ, khoản vay, tiền gửi nối với khách và chi nhánh **qua `accounts`**.
- `core.transactions` là sổ cái. Một payment thành công sinh 1–2 dòng; lệnh thất bại không có dòng nào.
- `payment_id` là NULL với nghiệp vụ nội bộ (giải ngân, trích nợ tự động, tất toán) và toàn bộ dữ liệu seed.
- Mốc xuất CSV là `payment_orders.seq`.

## Quy tắc phải giữ khi sửa code

- Số dư tài khoản = tổng CREDIT − tổng DEBIT, và không âm.
- Đổi số dư và ghi sổ cái trong cùng một transaction, khóa tài khoản theo thứ tự id.
- File thô chỉ hợp lệ khi có trong `meta.files`; checkpoint chỉ dời sau khi file đã lưu.
- `dt=` của `transactions` và API là ngày dữ liệu (backfill thay file của ngày đó); nguồn khác là ngày ingest.
- Chỉ chạy một bản `db_writer` và một bản `file_writer` (advisory lock).
- File CSV đã xuất không bị sửa; ghi qua `.tmp` rồi đổi tên.
- Tiền dùng `NUMERIC(18,2)`. Bảng `core.*` có `created_at`, `updated_at` (trigger tự cập nhật).
- Schema đổi thì thêm migration mới, cập nhật `docs/erd.md`, `docs/data_dictionary.md` và class diagram.
- Index phân tích cố ý chưa tạo, để làm bài `EXPLAIN ANALYZE`.

## Cách chạy

Python ≥ 3.12, quản lý bằng `uv`. Biến môi trường xem `.env.example`.

```bash
docker compose up -d --wait
uv run --env-file .env alembic upgrade head
uv run --env-file .env python source_system/data_generator/seed.py --customers 1000
uv run --env-file .env python source_system/data_generator/db_writer.py
uv run --env-file .env python source_system/data_generator/file_writer.py
uv run uvicorn api:app --app-dir source_system/external_apis --port 8000
uv run --env-file .env python -m ingestion.cli check
uv run --env-file .env python -m ingestion.cli run postgres     # chi tiết: docs/ingestion.md
uv run --env-file .env pytest
```

Làm lại từ đầu: `docker compose down -v` (xóa toàn bộ database),
đồng thời dọn `data/landing/` để không lẫn CSV cũ.
