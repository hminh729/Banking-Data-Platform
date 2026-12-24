# Tổng hợp lệnh

Chạy ở thư mục gốc của project. Giải thích chi tiết: [`ingestion.md`](ingestion.md),
[`explain_analyze.md`](explain_analyze.md). Biến môi trường: `.env.example`.

## Hằng ngày

```bash
docker compose up -d --wait                                                        # bật PostgreSQL
uv run --env-file .env python source_system/data_generator/db_writer.py            # sinh giao dịch (Ctrl+C để dừng)
uv run --env-file .env python source_system/data_generator/file_writer.py --once   # xuất CSV thanh toán
uv run uvicorn api:app --app-dir source_system/external_apis --port 8000           # API giả lập (terminal riêng)

uv run --env-file .env python -m ingestion.cli run postgres payments api           # lấy phần mới
uv run --env-file .env python -m ingestion.cli verify postgres payments api        # đối chiếu (tắt db_writer)
uv run --env-file .env python -m ingestion.cli status                              # xem trạng thái
```

## Hạ tầng và database

```bash
docker compose up -d --wait                      # bật
docker compose stop                              # tắt, giữ dữ liệu
docker compose down -v                           # XÓA toàn bộ database (xem "Làm lại từ đầu")

uv run --env-file .env alembic upgrade head      # áp migration mới
uv run --env-file .env alembic current           # đang ở bản nào

docker compose exec postgres psql -U finbank -d finbank     # mở psql
```

## Sinh dữ liệu

```bash
# lịch sử ban đầu, chỉ chạy khi database rỗng
uv run --env-file .env python source_system/data_generator/seed.py --customers 100000
# tùy chọn: --branches 50 --merchants 500 --months 12 --spend-per-month 3 --chunk 2000 --seed 42

# sự kiện mới liên tục
uv run --env-file .env python source_system/data_generator/db_writer.py
# tùy chọn: --tps 2 (lệnh thanh toán mỗi giây) --speed 1 (hệ số sự kiện hiếm) --duration 300 (giây)

# CSV thanh toán
uv run --env-file .env python source_system/data_generator/file_writer.py
# tùy chọn: --once --interval 30 --max-rows 10000 --out <thư mục>
```

## API giả lập

```bash
uv run uvicorn api:app --app-dir source_system/external_apis --port 8000
# tài liệu: http://localhost:8000/docs
# tắt lỗi giả 429/500:
API_ERROR_RATE=0 uv run uvicorn api:app --app-dir source_system/external_apis --port 8000
```

## Ingestion

Tên nguồn: `postgres`, `payments`, `api`, hoặc một bộ cụ thể như `postgres.cards`, `api.fx_rates`.

```bash
uv run --env-file .env python -m ingestion.cli check                 # thử database và storage
uv run --env-file .env python -m ingestion.cli datasets              # các bộ đã cấu hình
uv run --env-file .env python -m ingestion.cli run postgres          # lấy dữ liệu
uv run --env-file .env python -m ingestion.cli verify postgres       # đối chiếu file mới
uv run --env-file .env python -m ingestion.cli verify postgres --full    # tải và so lại mọi file
uv run --env-file .env python -m ingestion.cli status                # checkpoint, lần chạy gần nhất
uv run --env-file .env python -m ingestion.cli -v run postgres       # log chi tiết
```

### Backfill

```bash
# một ngày
uv run --env-file .env python -m ingestion.cli backfill api.fx_rates --from 2026-12-01
# một khoảng ngày, tính cả hai đầu
uv run --env-file .env python -m ingestion.cli backfill postgres.transactions --from 2026-12-01 --to 2026-12-07
```

`transactions` và API: **file cũ của ngày được backfill bị thay**.

## Test

```bash
uv run --env-file .env pytest            # cần PostgreSQL đang chạy; dùng database tạm, không đụng R2
uv run --env-file .env pytest tests/unit
```

## Bài EXPLAIN ANALYZE

```bash
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1' \
  < docs/explain_analyze.sql
```

## Xóa trạng thái ingestion

Dùng khi muốn lấy lại từ đầu, hoặc đổi `STORAGE_URI`. File đã lưu không tự xóa.

```bash
# mọi bộ dữ liệu
docker compose exec -T postgres psql -U finbank -d finbank \
  -c "TRUNCATE meta.checkpoints, meta.files, meta.runs"

# một bộ (ví dụ postgres.transactions)
docker compose exec -T postgres psql -U finbank -d finbank -c "
  DELETE FROM meta.files       WHERE dataset = 'postgres.transactions';
  DELETE FROM meta.checkpoints WHERE dataset = 'postgres.transactions';
  DELETE FROM meta.runs        WHERE dataset = 'postgres.transactions';"
```

## Làm lại từ đầu

**Xóa toàn bộ database, không lấy lại được.** Dọn thêm `data/landing/` để không lẫn CSV cũ,
và xóa file cũ trên R2 nếu không cần.

```bash
docker compose down -v
docker compose up -d --wait
uv run --env-file .env alembic upgrade head
uv run --env-file .env python source_system/data_generator/seed.py --customers 100000
```
