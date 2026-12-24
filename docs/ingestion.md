# Cách chạy ingestion

Ba nguồn: **PostgreSQL** (10 bảng), **CSV** lệnh thanh toán và **API** (tỷ giá, lãi suất, vĩ mô).
Mọi lệnh chạy ở thư mục gốc của project.

## 1. Chuẩn bị R2 và `.env`

1. Trên Cloudflare: **R2 Object Storage** → **Create bucket**, đặt tên `finbank-dev`.
2. Ở trang R2: **Manage R2 API Tokens** → tạo token quyền **Object Read & Write** cho bucket đó.
3. Ghi vào `.env` (file này không commit; đừng dán key vào chat):

```
STORAGE_URI=s3://finbank
AWS_ENDPOINT_URL=https://<ACCOUNT_ID>.r2.cloudflarestorage.com
AWS_ACCESS_KEY_ID=<Access Key ID>
AWS_SECRET_ACCESS_KEY=<Secret Access Key>
AWS_REGION=auto
```

Muốn thử trên máy trước thì để `STORAGE_URI=data/storage`, không cần các dòng `AWS_*`.

## 2. Kiểm tra kết nối

```bash
docker compose up -d --wait
uv run --env-file .env alembic upgrade head
uv run --env-file .env python -m ingestion.cli check
```

Đúng thì thấy `database: ok` và `storage: ok (s3://finbank-dev)`.

## 3. Lấy dữ liệu lần đầu (full load)

Tắt `db_writer` nếu đang chạy, để bước đối chiếu khớp được.

```bash
uv run --env-file .env python -m ingestion.cli run postgres
```

- Với khoảng 100.000 khách: `transactions` khoảng 366 file (mỗi ngày một file, khoảng 10.000 dòng),
  9 bảng còn lại mỗi bảng 1 file, tổng khoảng 120 MB.
- Chạy một vài bảng: `run postgres.branches postgres.cards`. Nên thử bảng nhỏ này trước.
- Đứt mạng hoặc Ctrl+C giữa chừng: chạy lại đúng lệnh đó, nó làm tiếp từ batch cuối đã lưu.

Đối chiếu file với bảng nguồn (tải file về để so từng dòng):

```bash
uv run --env-file .env python -m ingestion.cli verify postgres
```

Mỗi bảng phải `OK`, với `thiếu=0 thừa=0 khác=0`.

`verify` chỉ tải file **chưa đối chiếu**. File đã khớp được đánh dấu `meta.files.verified_at`,
lần sau không tải lại. Muốn tải và so lại tất cả:

```bash
uv run --env-file .env python -m ingestion.cli verify postgres --full
```

Nên chạy `--full` thỉnh thoảng, vì kiểu mặc định không thấy được dòng bị xóa ở nguồn,
hay file cũ trong storage bị hỏng hoặc mất.

## 4. Thử incremental

```bash
# cho db_writer tạo dữ liệu mới vài phút rồi Ctrl+C
uv run --env-file .env python source_system/data_generator/db_writer.py

uv run --env-file .env python -m ingestion.cli run postgres
uv run --env-file .env python -m ingestion.cli verify postgres
```

Lần này chỉ có file nhỏ chứa dòng mới hoặc đã sửa. Riêng `branches` và `merchants` lấy lại cả bảng.
Bảng dùng watermark đọc lùi 5 phút, nên chạy hai lần sát nhau có thể thấy lại vài dòng cũ.

## CSV thanh toán

```bash
uv run --env-file .env python source_system/data_generator/file_writer.py --once   # xuất CSV
uv run --env-file .env python -m ingestion.cli run payments
uv run --env-file .env python -m ingestion.cli verify payments
```

- Đọc `data/landing/payments/*.csv`, đưa nguyên file lên storage, chỉ tải file chưa tải.
- Lần đầu sau khi seed, phần tồn có thể thành nhiều file (mỗi file tối đa 10.000 lệnh).
- Dòng sai số cột hoặc thiếu `payment_id` được ghi thêm vào `rejected/...`. File gốc vẫn giữ nguyên.
- `verify`: `thiếu` là file trong thư mục nguồn chưa có bản giống hệt đã lưu; `hỏng` là file trong
  storage bị đổi hoặc mất.

## API

Chạy API giả lập ở một terminal khác, và có `API_BASE_URL=http://localhost:8000` trong `.env`.

```bash
uv run uvicorn api:app --app-dir source_system/external_apis --port 8000

uv run --env-file .env python -m ingestion.cli run api
uv run --env-file .env python -m ingestion.cli verify api
```

- Lần đầu lấy từ 12 tháng trước: khoảng 366 file tỷ giá, 13 file lãi suất, 12 file vĩ mô.
  Mỗi file là một JSON nguyên như API trả về. Mất vài phút vì API cố ý trả lỗi 429, 500.
- Các lần sau chỉ lấy ngày hoặc tháng mới. Chạy lại trong cùng ngày thì không có file nào.
- Lỗi 429, 5xx, timeout: thử lại tối đa `max_attempts` lần, chờ tăng dần.
- Chỉ số vĩ mô của tháng hiện tại chưa công bố (404): chờ, lần sau lấy.
- `verify api` chỉ kiểm tra file trong storage còn nguyên (sha256), không gọi lại API.

## Backfill: lấy lại theo ngày

Dùng khi mất hoặc hỏng file của một khoảng ngày, hoặc nguồn đã đính chính dữ liệu cũ.

### Thư mục `dt=` là ngày gì

| Bộ dữ liệu | `dt=` | Backfill |
|---|---|---|
| `transactions` | Ngày giao dịch (`txn_time`, UTC) | **Thay** file cũ của ngày đó |
| API | Ngày của dữ liệu; lãi suất, vĩ mô dùng ngày đầu tháng | **Thay** file cũ của ngày hoặc tháng đó |
| Bảng khác, CSV | Ngày ingest | Thêm file mới |

### Mất một file `transactions` hoặc API

```bash
uv run --env-file .env python -m ingestion.cli verify postgres.transactions --full   # báo mất=1 và đường dẫn
uv run --env-file .env python -m ingestion.cli backfill postgres.transactions --from <ngày trong dt=>
```

File cũ của ngày đó chỉ bị xóa sau khi mọi file mới đã lưu xong. Với bảng khác, backfill cả khoảng
ngày của dữ liệu, rồi tự xóa dòng của file mất trong `meta.files`.

```bash
# một ngày
uv run --env-file .env python -m ingestion.cli backfill api.fx_rates --from 2026-12-01
# một khoảng, tính cả hai đầu (ngày theo giờ UTC)
uv run --env-file .env python -m ingestion.cli backfill postgres.transactions --from 2026-10-01 --to 2026-12-31
```

| Nguồn | Lấy theo |
|---|---|
| `postgres.transactions` | `txn_time`, mỗi ngày một file |
| Bảng watermark khác | `updated_at` |
| `branches`, `merchants` | Bỏ qua: mỗi lần `run` đã lấy cả bảng |
| CSV | Tải lại nguyên file nào có `event_time` trong khoảng |
| API | Gọi lại từng ngày hoặc từng tháng trong khoảng |

- **Checkpoint giữ nguyên**, lần `run` sau vẫn lấy tiếp như cũ.
- Bảng watermark và CSV: backfill thêm file mới, chạy hai lần thì có hai bản; bên đọc lấy bản mới nhất theo khóa.
- Database chỉ trả **giá trị hiện tại**, không trả lại được giá trị của ngày đó. Với bảng watermark,
  `--from` là ngày dòng được sửa lần cuối, không phải ngày tạo nghiệp vụ.
- Lỗi giữa chừng thì chạy lại cả lệnh.

## 5. Xem trạng thái

```bash
uv run --env-file .env python -m ingestion.cli status     # checkpoint, lần chạy gần nhất
uv run --env-file .env python -m ingestion.cli datasets   # bộ dữ liệu đã cấu hình
```

Danh sách file đã tạo nằm ở bảng `meta.files`. Trên R2, file nằm theo dạng
`landing/<nguồn>/<bảng>/dt=YYYY-MM-DD/<bảng>_<giờ UTC>_<mã chạy>_<phần>.<đuôi>`
(`.csv.gz` cho database, `.csv` cho thanh toán, `.json` cho API).

## 6. Đổi nơi lưu hoặc lấy lại từ đầu

Checkpoint **không phân biệt nơi lưu**. Nếu đã chạy với `data/storage` rồi mới chuyển sang R2,
R2 chỉ nhận phần mới, và `verify` không tìm thấy file cũ. Trước khi chuyển, xóa trạng thái:

```bash
docker compose exec -T postgres psql -U finbank -d finbank \
  -c "TRUNCATE meta.checkpoints, meta.files, meta.runs"
```

Lệnh này không xóa dữ liệu nghiệp vụ và không xóa file đã lưu; file cũ tự xóa nếu không cần.
Cũng phải làm vậy sau khi `seed.py` lại database mà không chạy `docker compose down -v`.

## Thêm nguồn hoặc bảng

**Bảng mới trong database đã có:** thêm một khối vào file `.toml` của nguồn đó.

```toml
[datasets.ten_bang]
table = "schema.ten_bang"
method = "watermark"      # full | cursor | watermark
key = "id"
description = "Mô tả"
```

- `watermark` cần cột `updated_at` được cập nhật khi dòng bị sửa.
- `cursor` cần khóa tăng dần và bảng chỉ thêm.
- `key` là một cột.

**Database PostgreSQL khác:** tạo `ingestion/config/<tên>.toml` và thêm chuỗi kết nối vào `.env`
(ví dụ `CRM_DATABASE_URL=postgresql://...`). Không phải sửa code.

```toml
type = "postgres"
connection_env = "CRM_DATABASE_URL"
owner = "ten_nguoi_phu_trach"
defaults = { batch_size = 500000, overlap_minutes = 5 }

[datasets.users]
table = "public.users"
method = "watermark"
key = "user_id"
description = "Người dùng CRM"
```

Rồi chạy `run <tên>`. Sổ theo dõi (schema `meta`) vẫn nằm ở `DATABASE_URL`.
`verify` tạo bảng tạm trong database nguồn, nên tài khoản kết nối cần quyền `TEMP`.

**Thư mục CSV khác hoặc endpoint API mới:** thêm khối vào file `.toml` loại `csv` hoặc `api`
(hoặc file mới). CSV cần `source_dir`, `key`; API cần `endpoint`, `param`, `value`
(xem `api.toml`). API trả dữ liệu theo kiểu khác (phân trang, cần đăng nhập) thì phải viết thêm code.

**Loại nguồn khác** (MySQL...): chưa có code đọc.

Test `tests/unit/test_common.py` đếm số bộ dữ liệu, thêm xong thì sửa con số đó.

## Chuyển `transactions` sang cách chia theo ngày (làm một lần)

File `transactions` đã ingest trước đó nằm chung trong `dt=2026-12-24`. Để chia lại:

```bash
uv run --env-file .env alembic upgrade head
docker compose exec -T postgres psql -U finbank -d finbank -c "
  DELETE FROM meta.files       WHERE dataset = 'postgres.transactions';
  DELETE FROM meta.checkpoints WHERE dataset = 'postgres.transactions';
  DELETE FROM meta.runs        WHERE dataset = 'postgres.transactions';"
```

Trên web Cloudflare, xóa thư mục `landing/postgres/transactions/` (xóa rồi không lấy lại được;
dữ liệu gốc vẫn còn trong database). Sau đó:

```bash
uv run --env-file .env python -m ingestion.cli run postgres.transactions
uv run --env-file .env python -m ingestion.cli verify postgres.transactions
```

## Lỗi hay gặp

| Thông báo | Nguyên nhân |
|---|---|
| `set the AWS_... environment variable` | `.env` thiếu dòng đó |
| `AccessDenied` hoặc `Forbidden` | Token sai quyền, hoặc cấp cho bucket khác |
| `NoSuchBucket` | Chưa tạo bucket, hoặc sai tên trong `STORAGE_URI` |
| `đang có tiến trình khác chạy` | Một lệnh `run` khác đang lấy cùng bảng |

## Giới hạn

- Thẻ bị xóa ở nguồn chưa phát hiện được (chờ CDC); `verify` sẽ báo `thừa`.
- File thô có thể chứa một dòng nhiều lần; bên đọc lấy bản mới nhất theo khóa.
- Tắt `db_writer` khi verify. `--full` bắt buộc nguồn đứng yên từ lúc `run` đến lúc đối chiếu.
- `BỎ QUA` nghĩa là lần `run` trước chưa xong; chạy `run` lại rồi verify.
