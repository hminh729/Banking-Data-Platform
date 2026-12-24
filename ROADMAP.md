# Roadmap Data Engineer với project xuyên suốt: Banking Data Platform

Học Data Engineering bằng cách xây một nền tảng dữ liệu cho ngân hàng giả lập **FinBank**, nâng cấp dần qua từng giai đoạn.

## Dành cho ai

Người đã viết được Python và SQL cơ bản, biết dùng Git. Bạn không cần biết trước Data Engineering.

## Bài toán nghiệp vụ

FinBank có nhiều hệ thống riêng: Core Banking, Customer, Loan, Deposit, Payment và dữ liệu bên ngoài (tỷ giá, lãi suất, kinh tế). Ban lãnh đạo cần một nền tảng tập trung để:

1. Theo dõi giao dịch và số dư tài khoản.
2. Phân tích tiền gửi, khoản vay và hiệu quả chi nhánh.
3. Xây Customer 360.
4. Phát hiện giao dịch bất thường.
5. Phân tích hành vi và dự đoán churn.
6. Cung cấp dữ liệu đáng tin cậy cho hệ thống AI.

Toàn bộ dữ liệu là **giả lập**. Không dùng dữ liệu cá nhân thật.

## Tổng quan

| Giai đoạn | Chủ đề | Project | Thời lượng |
|---|---|---|---|
| 0 | Nền tảng SQL và Database | V1: Database nguồn | 1–2 tuần |
| 1 | Python ETL và Ingestion | V2: Batch ingestion | 3–4 tuần |
| 2 | Docker, Airflow, CI/CD | V3: Production pipeline | 4–5 tuần |
| 3 | Data Modeling và Database Internals | V4a: Thiết kế Warehouse | 4–5 tuần |
| 4 | dbt và Analytics Engineering | V4b: Data Marts | 2–3 tuần |
| 5 | Spark | V5: Xử lý phân tán | 4–5 tuần |
| 6 | CDC, Kafka, Streaming | V6: Real-time pipeline | 3–4 tuần |
| 7 | Lakehouse | V7: Iceberg | 2–3 tuần |
| 8 | Capstone | V8: Data Platform hoàn chỉnh | Tùy phạm vi |

Giai đoạn 0–7 mất khoảng 23–31 tuần, chưa tính capstone.

**Cách học:** làm đúng thứ tự. Mỗi giai đoạn chỉ xong khi đạt tiêu chí hoàn thành. Đừng học Kafka trước khi nắm chắc batch và Airflow.

## Tiến độ

Mục này cho biết dự án **đang có gì**. Đọc trước khi code, cập nhật sau khi code.

Trạng thái: ⬜ chưa làm · 🟨 đang làm · ✅ xong

| Giai đoạn | Trạng thái | Cập nhật |
|---|---|---|
| 0 (V1: database nguồn) | 🟨 | 2026-12-24 |
| 1 (V2: batch ingestion) | ✅ | 2026-12-24 |
| 2 (V3: production pipeline) | ⬜ | |
| 3 (V4a: warehouse) | ⬜ | |
| 4 (V4b: data marts) | ⬜ | |
| 5 (V5: Spark) | ⬜ | |
| 6 (V6: streaming) | ⬜ | |
| 7 (V7: lakehouse) | ⬜ | |
| 8 (V8: capstone) | ⬜ | |

### Quy tắc đánh dấu

1. Chỉ tick `[x]` ở Deliverable khi đã chạy và kiểm tra được. Làm dở thì để `[ ]`.
2. Một giai đoạn chỉ ✅ khi mọi Deliverable đã tick và đạt tiêu chí **Hoàn thành khi**.
3. Sau mỗi lần code, cập nhật bảng trạng thái và nhật ký của giai đoạn đó.
4. Nhật ký chỉ ghi điều giai đoạn sau cần biết, theo mẫu dưới. Sửa mục cũ cho đúng hiện trạng, không chép lại lịch sử commit.

```markdown
### Giai đoạn N (Vx)
- **Đã có:** thành phần và đường dẫn.
- **Cách chạy / kiểm tra:** lệnh, và đã kiểm tra gì.
- **Giai đoạn sau dùng:** bảng, file, schema, biến `.env`.
- **Quyết định:** chọn gì, khác roadmap chỗ nào, vì sao.
- **Còn thiếu:** việc chưa làm, lỗi đã biết.
```

### Nhật ký

### Giai đoạn 0 (V1)
- **Đã có:** schema `core`, `payments`, `sim` (`source_system/postgres/`); `seed.py`, `db_writer.py`, `file_writer.py` (`source_system/data_generator/`); API giả lập (`source_system/external_apis/`); ERD, class diagram, data dictionary, 22 truy vấn, bài so sánh `EXPLAIN ANALYZE` (`docs/`); `compose.yaml`.
- **Cách chạy / kiểm tra:** xem [`ARCHITECTURE.md`](ARCHITECTURE.md) và [`docs/explain_analyze.md`](docs/explain_analyze.md). Database hiện tại seed 100.000 khách (196.976 tài khoản, 3,83 triệu giao dịch), số dư khớp sổ cái.
- **Giai đoạn sau dùng:** database `finbank` (`DATABASE_URL`); CSV ở `data/landing/payments/`; API cổng 8000.
- **Quyết định:** thẻ, khoản vay, tiền gửi nối với khách và chi nhánh qua `accounts`. Index của bài `EXPLAIN` không giữ lại, schema vẫn ở migration `0001`.
- **Giao dịch bất thường:** `db_writer.py` sinh 6 loại và ghi đáp án vào `sim.ground_truth`; quy tắc sinh ở `docs/data_dictionary.md`. Dữ liệu seed không có bất thường.
- **Còn thiếu:** `docs/analytics_queries.sql` có dòng ghi chú chưa đặt sau `--` nên chạy cả file sẽ lỗi, và các con số ghi chú trong đó là của bộ dữ liệu cũ. `file_writer` chưa chạy thử trên bộ 100.000 khách (`db_writer` đã chạy 5 phút ngày 2026-12-24: số dư khớp sổ cái, đủ 6 loại bất thường). Thu nhập khách nay dùng chung `monthly_income()` giữa `seed.py` và `db_writer.py`, nhưng database `finbank` hiện tại seed bằng công thức cũ nên lương lịch sử lệch mức với lương mới cho tới khi seed lại.

### Giai đoạn 1 (V2)
- **Đã có:** khung ingestion (`ingestion/`): cấu hình 14 bộ dữ liệu, storage theo `STORAGE_URI`, schema `meta` (migration `0002`–`0004`), khung chạy lưu file rồi mới dời checkpoint. Nguồn PostgreSQL (`sources/postgres.py`): full, cursor, watermark theo batch. Nguồn CSV (`sources/csv_files.py`): tải nguyên file mới, dòng hỏng ghi vào `rejected/`. Nguồn API (`sources/api.py`): theo ngày hoặc tháng, retry với backoff và `Retry-After`. Lệnh `datasets`, `check`, `run`, `verify`, `status`.
- **Cách chạy / kiểm tra:** [`docs/ingestion.md`](docs/ingestion.md). `uv run --env-file .env pytest` qua 39 test trên database tạm và thư mục tạm. Người dùng đã chạy `run postgres` lên R2 (`s3://finbank`, 2026-12-24), `transactions` chia theo ngày (366 file) đã verify khớp; CSV và API chưa chạy thật.
- **Giai đoạn sau dùng:** file thô ở `landing/<nguồn>/<bảng>/dt=YYYY-MM-DD/`; chỉ đọc file có trong `meta.files`. Biến `.env`: `STORAGE_URI`, `AWS_*`, `API_BASE_URL`.
- **Quyết định:** không tạo database đích; `staging` và `upsert` để giai đoạn 3. `transactions` dùng cursor; `branches`, `merchants` full load; còn lại watermark (đọc lùi 5 phút). CDC sau này cho `cards`, và cho `transactions` khi làm cảnh báo thời gian thực. Docker Compose cho simulator để giai đoạn 2.
- **Backfill:** `backfill <nguồn> --from --to`, không dời checkpoint; cột ngày lấy từ `date_column` trong cấu hình. `transactions` và API chia thư mục theo ngày dữ liệu (`meta.files.data_date`), backfill thay file cũ của ngày đó. Backfill mới kiểm tra bằng test.
- **Đối chiếu:** `verify` chỉ tải file chưa đối chiếu (`meta.files.verified_at`); `verify --full` so lại mọi file, cần để thấy dòng bị xóa hoặc file cũ hỏng.
- **Thêm nguồn:** database PostgreSQL khác chỉ cần thêm file `.toml` (`type`, `connection_env`) và một dòng `.env`; xem `docs/ingestion.md`. `meta` luôn ở `DATABASE_URL`.
- **Kiểm chứng (2026-12-24):** chạy trọn ba nguồn trên database tạm và thư mục tạm, API giả lỗi 15%: chạy hai lần, dữ liệu mới và bản ghi sửa, backfill đều `verify --full` khớp; xóa một thẻ thì báo `thừa=1`. Lỗi giữa chừng và timeout kiểm bằng pytest.
- **Còn thiếu:** CSV và API chưa chạy lên R2 thật (R2 đã kiểm với PostgreSQL, cùng lớp storage). Dòng bị xóa chỉ thấy khi `verify --full`, chờ CDC. File thô có thể chứa một khóa nhiều lần, bên đọc lấy bản mới nhất. `staging`/`upsert` để giai đoạn 3.

---

## Môi trường chạy

**Làm trên máy cá nhân trước.** Khi cần pipeline chạy 24/7 (từ giai đoạn 2) thì đưa lên VPS. Việc dùng VPS là tùy chọn.

| Thành phần | Local | Server |
|---|---|---|
| PostgreSQL, Airflow, Kafka, Debezium, Spark | Docker Compose | Docker Compose trên VPS |
| Object storage, giai đoạn 1–2 | Cloudflare R2 (`finbank-dev`) | Cloudflare R2 (`finbank-prod`) |
| Object storage, từ giai đoạn 3 | Google Cloud Storage | Google Cloud Storage |
| Iceberg catalog (từ giai đoạn 7) | Iceberg REST catalog | Iceberg REST catalog |
| Warehouse | DuckDB hoặc BigQuery | BigQuery |

Để chuyển lên server không phải viết lại, giữ các quy tắc sau từ đầu:

- Mọi service chạy được bằng Docker Compose, code Python đóng thành image.
- Địa chỉ, mật khẩu, bucket, đường dẫn đọc từ `.env`. Không ghi cứng đường dẫn máy cá nhân.
- Đọc ghi object storage qua API S3.
- Dữ liệu nằm trong volume; service có `healthcheck` và `restart`.
- Pipeline tắt vài ngày, bật lại vẫn backfill được, không trùng, không thiếu.

Khi lên VPS:

- Đổi mật khẩu mặc định, không mở cổng PostgreSQL hay Kafka ra internet.
- Theo dõi dung lượng đĩa: Debezium dừng lâu thì PostgreSQL giữ WAL lại và có thể làm đầy đĩa.
- Ước lượng cần khoảng 16 GB RAM nếu chạy đủ mọi service cùng lúc.

### Lộ trình object storage

| Giai đoạn | Dùng | Lý do |
|---|---|---|
| 1–2 (V2, V3) | Cloudflare R2 | Không tính egress, chỉ cần access key, chưa phải học IAM của GCP |
| Từ 3 (V4a trở đi) | Google Cloud Storage | BigQuery load thẳng từ GCS |

Để đổi được dễ, từ V2:

- Code đọc ghi file qua một lớp storage riêng, dùng `fsspec` (`s3fs` cho R2, `gcsfs` cho GCS).
- Đường dẫn gốc lấy từ `STORAGE_URI` trong `.env` (`s3://...` hoặc `gs://...`), thông tin xác thực cũng ở `.env`.
- Prefix thống nhất: `landing/<nguồn>/dt=YYYY-MM-DD/`.

Chuyển sang GCS **trước khi tạo bảng Iceberg**: metadata của Iceberg ghi đường dẫn đầy đủ, nên đổi storage sau đó không chỉ là đổi tiền tố. Spark cần thêm GCS connector.

**Chi phí** (kiểm tra lại trước khi dùng):

- R2: miễn phí 10 GB-tháng, 1 triệu thao tác ghi, 10 triệu thao tác đọc, không tính egress.
- GCS: phần miễn phí nhỏ (khoảng 5 GB, chỉ ở `us-central1`, `us-east1`, `us-west1`). Đọc dữ liệu từ ngoài Google có thể bị tính egress. Tạo bucket và dataset BigQuery ở vị trí tương thích, đặt budget alert.
- BigQuery: miễn phí 10 GiB lưu trữ và 1 TiB query mỗi tháng.

---

## Giai đoạn 0: Nền tảng SQL và Database (V1)

**Kiến thức**

- SQL: JOIN, CTE, Window Functions, Subquery, GROUP BY, CASE WHEN.
- Database: Transaction, ACID, isolation level, locking, MVCC, WAL.
- Index và query plan: B-Tree, `EXPLAIN ANALYZE`, sequential scan, index scan, thuật toán join.
- Modeling: entity, relationship, normalization, grain. OLTP khác OLAP.
- Python: generator, iterator, context manager, typing, exception, logging, package.
- Linux và Git: CLI, process, permission, Bash, SSH, branch, pull request.

**Công cụ:** PostgreSQL, DBeaver, Python, Git, DuckDB.

**Project V1: Database nguồn**

Schema tối thiểu (mọi bảng có `created_at`, `updated_at`; tiền dùng `NUMERIC`):

| Bảng | Trường chính |
|---|---|
| `branches` | branch_id, branch_name, city, region |
| `customers` | customer_id, name, dob, segment, branch_id, status |
| `accounts` | account_id, customer_id, branch_id, currency, balance, status |
| `cards` | card_id, customer_id, account_id, card_type, status |
| `transactions` | transaction_id, account_id, payment_id, direction, type, amount, timestamp |
| `loans` | loan_id, customer_id, branch_id, principal, interest_rate, outstanding, status |
| `loan_payment_history` | loan_id, due_date, paid_date, amount |
| `deposits` | deposit_id, customer_id, branch_id, amount, maturity_date, status |

Bảng lịch sử nên có thêm: `transaction_status_history`, `customer_address_history`, `account_balance_history`.

Viết generator sinh dữ liệu **theo quy tắc nghiệp vụ**, không random từng cột độc lập:

- Khách hàng sở hữu tài khoản, giao dịch thuộc tài khoản hợp lệ.
- Số dư thay đổi đúng theo giao dịch, khoản vay có lịch sử trả nợ hợp lý.
- Một số khách giảm dần hoạt động (tín hiệu churn).
- Lỗi và giao dịch bất thường được chèn có chủ đích, đáp án lưu riêng.

Quy mô: 50 chi nhánh, 100.000 khách, 200.000 tài khoản, 20.000 khoản vay, 1–5 triệu giao dịch.

**Deliverable**

- [x] Schema SQL và generator.
- [x] ERD và data dictionary.
- [x] 20–30 truy vấn nghiệp vụ.
- [x] So sánh `EXPLAIN ANALYZE` trước và sau khi tạo index.

**Hoàn thành khi:** nhìn một database lạ, bạn đọc được schema và viết được truy vấn báo cáo.

**Câu hỏi tự kiểm tra**

- Vì sao không chạy truy vấn phân tích nặng trên database giao dịch?
- Khi nào index không có tác dụng?
- `ROW_NUMBER`, `RANK`, `DENSE_RANK` khác nhau thế nào?
- Vì sao JOIN có thể làm số dòng tăng bất thường?

---

## Giai đoạn 1: Python ETL và Data Ingestion (V2)

**Kiến thức**

- Cấu trúc project, `pyproject.toml`, logging, custom exception, CLI (Typer), `.env` và quản lý secret.
- HTTPX, SQLAlchemy, psycopg, pytest, Pydantic.
- Xử lý theo batch để không nạp hết vào RAM.
- Full load, incremental load, watermark, checkpoint, upsert, idempotency.
- Pagination, rate limit, retry với exponential backoff và jitter.
- Backfill, late-arriving data, schema thay đổi.

`updated_at` không phải lúc nào cũng là watermark an toàn: dữ liệu đến muộn, timestamp trùng, bản ghi bị xóa, nguồn không cập nhật timestamp.

**Project V2: Ingestion framework**

```
PostgreSQL ─┐
CSV ────────┼─► Extract ─► Validate ─► Staging (raw) ─► Upsert ─► Bảng đích
API ────────┘                              │
                                   checkpoint, metadata
```

Ba nguồn:

- **PostgreSQL:** dữ liệu nghiệp vụ.
- **CSV:** lệnh thanh toán, mỗi batch một file mới.
- **API:** tỷ giá, lãi suất, chỉ số kinh tế.

**Deliverable**

- [x] Framework chạy bằng CLI, cấu hình riêng cho từng nguồn.
- [x] Full load và incremental load, checkpoint lưu trong PostgreSQL.
- [x] Lưu file thô vào R2 qua lớp storage, cấu hình bằng `STORAGE_URI`.
- [x] Retry, xử lý rate limit, logging, unit test, tài liệu.
- [x] Backfill được một ngày hoặc một khoảng ngày.

**Bài kiểm tra bắt buộc:** chạy hai lần; làm lỗi giữa chừng rồi chạy lại; API trả 429, 500, timeout; cập nhật một bản ghi cũ; xóa một bản ghi nguồn.

**Hoàn thành khi:** chứng minh được không thiếu, không trùng, checkpoint không cập nhật sai.

---

## Giai đoạn 2: Docker, Airflow, CI/CD, Monitoring (V3)

**Kiến thức**

- Docker: image, container, layer, volume, network, healthcheck, resource limit.
- Airflow 3: DAG, task, operator, sensor, XCom, scheduler, executor, catchup, logical date, retry, pool, backfill, dynamic task mapping.
- CI/CD với GitHub Actions: lint, test, build image, deploy, rollback.
- Observability: metric, log, data freshness, alert.

Airflow **điều phối** công việc. Logic biến đổi nên nằm ở SQL engine, Spark hoặc database.

**Công cụ:** Docker Compose, Airflow, GitHub Actions, Prometheus, Grafana.

**Project V3:** đưa V2 vào Airflow với các DAG `ingest_customers`, `ingest_accounts`, `ingest_transactions`, `ingest_loans`, `ingest_payments`, `ingest_external_rates`, `daily_data_validation`.

Một DAG giao dịch gồm: extract, validate, load raw, kiểm tra trùng, đối soát, cập nhật checkpoint, thông báo.

**Deliverable**

- [ ] Toàn bộ service chạy bằng Docker Compose, gồm cả generator và API giả lập.
- [ ] CI test code và deploy DAG, có phương án rollback.
- [ ] Dashboard theo dõi pipeline, alert khi lỗi hoặc dữ liệu đến trễ.
- [ ] Runbook xử lý sự cố.
- [ ] (Tùy chọn) Triển khai lên VPS, chỉ đổi file `.env`.

**Hoàn thành khi:** pipeline tự chạy hằng ngày và người khác vận hành được theo tài liệu. Bạn phân biệt được "hôm nay không có dữ liệu" với "pipeline lỗi".

---

## Giai đoạn 3: Data Modeling và Database Internals (V4a)

Giai đoạn đáng đầu tư sâu nhất.

**Kiến thức**

- Warehouse, Data Lake, Lakehouse; ETL và ELT; Bronze, Silver, Gold; Kimball và Inmon.
- Fact, dimension, **grain**, star schema, snowflake schema.
- Surrogate key, degenerate dimension, conformed dimension.
- SCD Type 1, 2, 3.
- Transaction fact, periodic snapshot, accumulating snapshot.
- Late-arriving dimension, bản ghi bị xóa.
- Row store và column store, B-Tree và LSM Tree, Hash Join và Sort-Merge Join.
- Partition, clustering, predicate pushdown, projection pushdown, Parquet, compression.

**Công cụ:** PostgreSQL, DuckDB, BigQuery, Google Cloud Storage.

**Project V4a: Thiết kế Warehouse**

| Bảng | Grain (một dòng là gì) |
|---|---|
| `fact_transactions` | Một giao dịch |
| `fact_payments` | Một lệnh thanh toán, kể cả thất bại |
| `fact_daily_balance` | Một tài khoản trong một ngày |
| `fact_loan_payment` | Một kỳ trả nợ |
| `fact_deposit_snapshot` | Một khoản tiền gửi tại cuối tháng |
| `dim_customer` | Một phiên bản của khách hàng (SCD2) |
| `dim_account`, `dim_branch`, `dim_date` | Tài khoản, chi nhánh, ngày |

**Deliverable**

- [ ] Tài liệu thiết kế star schema, ghi rõ grain từng fact.
- [ ] Giải thích vì sao không query trực tiếp bảng OLTP.
- [ ] Đối soát tổng tiền giữa nguồn và warehouse.
- [ ] Benchmark trước và sau partition, clustering.
- [ ] Chuyển dữ liệu từ R2 sang GCS, chỉ đổi cấu hình, đối soát số file và số dòng.

**Hoàn thành khi:** JOIN giữa fact và dimension không làm nhân đôi số liệu.

---

## Giai đoạn 4: dbt và Analytics Engineering (V4b)

**Kiến thức**

- Source, model, seed, snapshot, `source()`, `ref()`.
- Staging, intermediate, marts.
- View, table, incremental, ephemeral; chiến lược append, merge, insert_overwrite.
- Generic test, singular test, macro, Jinja, lineage, docs.
- Môi trường dev, UAT, prod; data contract; schema evolution.

**Công cụ:** dbt Core, BigQuery, Airflow.

**Project V4b: Data Marts**

```
Staging (V3) ─► BigQuery Bronze ─► dbt Silver (sạch) ─► dbt Gold (fact, dim, marts)
```

| Mart | Nội dung |
|---|---|
| Customer | Customer 360, phân khúc |
| Transaction | Giao dịch theo ngày |
| Deposit | Số dư tiền gửi theo tháng |
| Loan | Dư nợ, nợ quá hạn |
| Branch | Hiệu quả chi nhánh |

Lưu ý chi phí: incremental model và snapshot cần câu lệnh DML, mà BigQuery Sandbox không hỗ trợ. Cần bật billing (vẫn có free tier, hãy đặt budget alert), hoặc dùng dbt với DuckDB để học miễn phí.

**Deliverable**

- [ ] dbt models, tests, lineage, docs.
- [ ] SCD2 cho khách hàng, incremental model cho giao dịch.
- [ ] Xử lý giao dịch cập nhật muộn và bị xóa.
- [ ] Airflow chạy dbt sau khi ingest xong.

---

## Giai đoạn 5: Spark (V5)

**Kiến thức**

- Driver, executor, job, stage, task, lazy evaluation, shuffle, partition.
- Catalyst, AQE, broadcast join, sort-merge join, data skew, spill, memory.
- Small files, compaction, repartition và coalesce.

**Công cụ:** PySpark, Spark UI, Parquet, DuckDB, Google Cloud Storage.

**Project V5:** sinh 10–100 triệu giao dịch, làm sạch và tổng hợp bằng PySpark.

| Thử nghiệm | Đo gì |
|---|---|
| CSV và Parquet | Dung lượng, tốc độ đọc ghi |
| Pandas và Spark | RAM, thời gian |
| 4, 8, 16 partition | Throughput |
| Broadcast và Sort-Merge Join | Hiệu năng join |
| Repartition và Coalesce | Shuffle, số file |
| Dữ liệu đều và skew | Stage chậm trên Spark UI |

Spark không mặc định nhanh hơn PostgreSQL hay DuckDB. Mục tiêu là tìm giới hạn của từng công cụ.

**Deliverable**

- [ ] Spark pipeline chạy incremental hằng ngày.
- [ ] Báo cáo benchmark và tối ưu.

---

## Giai đoạn 6: CDC, Kafka, Streaming (V6)

**Kiến thức**

- CDC: WAL, logical replication, LSN, snapshot và streaming, sự kiện insert, update, delete.
- Kafka: broker, KRaft, topic, partition, offset, consumer group, replication, ISR, ack, rebalance, retention, log compaction.
- Streaming: event time, window, watermark, state, checkpoint, dedup, backpressure, delivery semantics.

**Công cụ:** Debezium, Kafka, Kafka UI, Spark Structured Streaming.

**Project V6**

```
PostgreSQL ─WAL─► Debezium ─► Kafka ─► Spark Streaming ─► Serving + cảnh báo
```

Bảng nào đã chạy CDC thì tắt ingestion batch của bảng đó, để Bronze không nhận cùng dữ liệu từ hai đường.

**Bài kiểm tra:** restart broker; kill consumer; gửi lại event; event sai thứ tự; xóa bản ghi; mất checkpoint; consumer lag tăng.

**Hoàn thành khi:** service restart mà dữ liệu đích không sai.

---

## Giai đoạn 7: Lakehouse (V7)

**Kiến thức**

- Object storage, table format, catalog, metadata và manifest file.
- Snapshot, time travel, schema evolution, partition evolution, compaction, concurrent write.
- Tách compute và storage.

**Công cụ:** Google Cloud Storage, Parquet, Apache Iceberg, Iceberg REST catalog, Spark, Trino.

Bản community của MinIO đã ngừng duy trì trong năm 2026, nên chọn công cụ khác cho project mới.

**Project V7:** chuyển Bronze và Silver sang Iceberg, nhận cả batch và streaming.

**Deliverable**

- [ ] Time travel, schema evolution, compaction đã thử.
- [ ] Query được bằng Spark và Trino.
- [ ] Benchmark trước và sau tối ưu.

**Hoàn thành khi:** giải thích được vì sao chỉ có file Parquet thì chưa phải Lakehouse.

---

## Giai đoạn 8: Capstone (V8)

**Bổ sung**

- Data quality, đối soát, lineage, data catalog, schema contract.
- SLA, phân quyền, che PII, monitoring chi phí.
- Serving: PostgreSQL và FastAPI.
- AI (tùy chọn): Text-to-SQL hoặc RAG, qua semantic layer. Kiểm soát quyền và kiểm tra SQL trước khi chạy. Không fine-tune model để ghi nhớ số liệu.

**Deliverable**

- [ ] Kiến trúc, pipeline, test, monitoring, tài liệu, incident report.
- [ ] Use case chạy thật: Customer 360, giao dịch ngày, tiền gửi và khoản vay, hiệu quả chi nhánh, feature cho fraud và churn.

---

## Warehouse nằm ở đâu trong kiến trúc cuối

- **Lakehouse (Iceberg)** giữ Bronze và Silver: dữ liệu thô và dữ liệu sạch.
- **Warehouse (BigQuery)** giữ Gold: fact, dimension, data mart do dbt xây.
- Airflow đọc Silver (PyIceberg hoặc Spark), nạp vào dataset `staging` của BigQuery bằng load job, rồi chạy dbt.
- **Trino** dùng để query trực tiếp lakehouse khi cần khám phá dữ liệu.

Muốn chạy hoàn toàn trên máy cá nhân: thay GCS bằng SeaweedFS, thay BigQuery bằng dbt chạy trên Trino, ghi Gold thành bảng Iceberg. Một số cú pháp SQL và cấu hình incremental sẽ phải sửa.

## Luồng dữ liệu khi hoàn thiện

```mermaid
flowchart TD
    subgraph SRC["Máy local hoặc VPS: nguồn và ingestion"]
        PG[(PostgreSQL<br/>nghiệp vụ)]
        CSV[File CSV<br/>thanh toán]
        API[API ngoài<br/>tỷ giá, lãi suất]
        DBZ[Debezium]
        KF[Kafka]
        STR[Spark Streaming]
        ALERT[Cảnh báo giao dịch]
    end

    subgraph LAKE["Google Cloud Storage"]
        LAND[Landing<br/>CSV, JSON thô]
        BRZ[Bronze<br/>Iceberg]
        SLV[Silver<br/>Iceberg]
    end

    subgraph BQ["BigQuery"]
        STG[staging]
        GOLD[Gold<br/>fact, dim SCD2, marts]
    end

    subgraph SERVE["Máy local hoặc VPS: serving"]
        SRV[PostgreSQL serving<br/>FastAPI]
        BI[Dashboard]
        ML[Feature fraud, churn]
        AI[AI Assistant]
    end

    PG -->|WAL| DBZ --> KF --> STR
    STR --> BRZ
    STR --> ALERT
    CSV --> LAND
    API --> LAND
    LAND -->|Spark batch| BRZ
    BRZ -->|làm sạch, dedup| SLV
    SLV -->|Airflow load| STG
    STG -->|dbt| GOLD
    GOLD --> BI
    GOLD --> ML
    GOLD --> SRV
    ML --> SRV
    SRV --> AI
```

Airflow điều phối các bước batch. Prometheus và Grafana giám sát toàn hệ thống. Iceberg catalog quản lý metadata của Bronze và Silver.

| Bước | Việc xảy ra |
|---|---|
| 1. Phát sinh | Simulator ghi PostgreSQL, thả file CSV, API trả tỷ giá và lãi suất |
| 2. Thu thập | Thay đổi trong PostgreSQL đi qua Debezium và Kafka (trước giai đoạn 6 là batch theo lịch); CSV và API được Airflow lấy theo lịch |
| 3. Bronze | Lưu nguyên bản, chỉ thêm metadata |
| 4. Silver | Dedup, ép kiểu, chuẩn hóa múi giờ và tiền tệ, áp dụng insert, update, delete, tách dòng lỗi |
| 5. Gold | Nạp Silver vào BigQuery, dbt xây fact, dimension (SCD2) và data mart |
| 6. Sử dụng | Dashboard, Customer 360, feature ML, API, AI Assistant |
| Song song | Luồng streaming cảnh báo giao dịch bất thường gần thời gian thực |

Giai đoạn 1–4 chưa có lakehouse: dữ liệu đi qua PostgreSQL staging. Từ giai đoạn 7 mới chuyển sang Iceberg.
