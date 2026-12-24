# EXPLAIN ANALYZE: trước và sau khi tạo index

Script chạy toàn bộ bài tập: [`explain_analyze.sql`](explain_analyze.sql).

## Điều kiện đo

- PostgreSQL 16.15 trong Docker, cấu hình mặc định: `shared_buffers` 128MB, `work_mem` 4MB, `max_parallel_workers_per_gather` 2, `jit` bật.
- Dữ liệu `seed.py --customers 100000`: 196.976 tài khoản, 3.833.657 giao dịch, 133.261 kỳ trả nợ. Database 611 MB.
- Mỗi truy vấn chạy 3 lần sau `ANALYZE`, ghi thời gian trung vị. Số đo trên máy khác sẽ khác; hãy so tỷ lệ và kiểu plan.
- Tham số của lần đo (seed ngày 2026-12-24): `account_id = 7528`, `customer_id = 3816`, ngày `2026-11-24`.

## Kết quả

Buffers là số trang 8KB phải đọc (`shared hit` cộng `read`), lấy ở dòng trên cùng của plan.

| Bài | Truy vấn | Trước | Sau | Thời gian trước → sau | Buffers trước → sau | Kích thước index |
|---|---|---|---|---|---|---|
| 1 | Sao kê 20 giao dịch mới nhất | Parallel Seq Scan + Sort | Index Scan Backward | 114 ms → 0,05 ms | 51.754 → 4 | 115 MB |
| 2a | Giao dịch trong 1 ngày | Parallel Seq Scan | Bitmap Index + Heap Scan | 184 ms → 9 ms | 51.680 → 7.705 | 80 MB |
| 2b | Giao dịch trong 6 tháng | Parallel Seq Scan | Parallel Seq Scan | 267 ms → 253 ms | 51.680 → 51.680 | (cùng index) |
| 3 | Lọc 1 ngày, đã có index | Hàm bọc cột: Seq Scan | Viết thành khoảng: Bitmap Scan | 267 ms → 9 ms | 51.680 → 7.705 | (cùng index) |
| 4 | Kỳ nợ quá hạn chưa trả | Seq Scan | Bitmap Scan trên partial index | 9,2 ms → 1,2 ms | 1.497 → 731 | 192 kB |
| 5 | Giao dịch của một khách | Parallel Hash Join | Nested Loop + 2 Index Scan | 228 ms → 0,1 ms | 54.223 → 9 | 3,5 MB + 29 MB |
| 6 | Dòng tiền theo tháng | Seq Scan + Sort ra đĩa | Không đổi | 1.465 ms → 1.491 ms | 51.754 → 51.754 | 80 MB |

## Từng bài

### Bài 1: sao kê một tài khoản

```sql
SELECT transaction_id, txn_time, direction, type, amount, balance_after
  FROM core.transactions WHERE account_id = 7528
 ORDER BY txn_time DESC LIMIT 20;

CREATE INDEX lab_txn_account_time ON core.transactions (account_id, txn_time);
```

```
Trước: Limit -> Gather Merge -> Sort -> Parallel Seq Scan on transactions
         Filter: (account_id = 7528)   Rows Removed by Filter: 1277858 (mỗi worker)
Sau:   Limit -> Index Scan Backward using lab_txn_account_time
         Index Cond: (account_id = 7528)
```

Trước khi có index, database đọc cả 3,8 triệu dòng để giữ lại vài chục dòng rồi sắp xếp. Index ghép xếp sẵn theo `account_id`, trong mỗi tài khoản lại theo `txn_time`, nên chỉ cần đọc ngược 20 mục là đủ, không còn bước Sort.

### Bài 2: khoảng hẹp và khoảng rộng

```sql
SELECT count(*), sum(amount) FROM core.transactions
 WHERE txn_time >= DATE '2026-11-24' AND txn_time < DATE '2026-11-24' + 1;   -- 1 ngày

SELECT count(*), sum(amount) FROM core.transactions
 WHERE txn_time >= DATE '2026-11-24' - 150;                                  -- 6 tháng

CREATE INDEX lab_txn_time ON core.transactions (txn_time);
```

- **1 ngày** khoảng 8.500 dòng (0,2% bảng): planner dùng index.
- **6 tháng** khoảng 1,9 triệu dòng (50% bảng): planner vẫn đọc tuần tự, dù index đã có. Đọc một lượt cả bảng rẻ hơn nhảy qua lại theo index.

`Heap Blocks: exact=7679` cho 8.501 dòng: gần như mỗi dòng nằm ở một trang riêng, vì seed ghi theo từng khách nên thứ tự trên đĩa không theo thời gian. Đó là lý do 1 ngày vẫn phải đọc 7.705 trang.

### Bài 3: hàm bọc quanh cột

```sql
-- Không dùng được index
WHERE (txn_time AT TIME ZONE 'UTC')::date = DATE '2026-11-24'
-- Dùng được index
WHERE txn_time >= DATE '2026-11-24' AND txn_time < DATE '2026-11-24' + 1
```

Hai điều kiện cho cùng kết quả khi session dùng múi giờ UTC. Index lưu giá trị của `txn_time`, không lưu giá trị của biểu thức, nên cách viết đầu phải tính biểu thức cho từng dòng. Có hai cách sửa: viết lại thành khoảng (nên dùng), hoặc tạo expression index đúng với biểu thức đó.

### Bài 4: partial index

```sql
SELECT loan_id, due_date, amount_due FROM core.loan_payment_history
 WHERE paid_date IS NULL AND due_date < DATE '2026-11-24';

CREATE INDEX lab_lph_unpaid_due ON core.loan_payment_history (due_date) WHERE paid_date IS NULL;
```

Index chỉ chứa các kỳ chưa trả nên rất nhỏ (192 kB), và ít tốn công cập nhật khi ghi các dòng đã trả. Truy vấn chỉ dùng được index này khi điều kiện của nó bao gồm `paid_date IS NULL`.

### Bài 5: thuật toán join đổi theo index

```sql
SELECT a.account_id, count(*) AS txns, sum(t.amount) AS total
  FROM core.accounts a JOIN core.transactions t USING (account_id)
 WHERE a.customer_id = 3816 GROUP BY a.account_id;

CREATE INDEX lab_acc_customer ON core.accounts (customer_id);
CREATE INDEX lab_txn_account  ON core.transactions (account_id);
```

```
Trước: Parallel Hash Join (t.account_id = a.account_id)
         -> Parallel Seq Scan on transactions       (3,8 triệu dòng)
         -> Parallel Hash -> Seq Scan on accounts   (lọc còn 1 dòng)
Sau:   Nested Loop
         -> Index Scan using lab_acc_customer
         -> Index Scan using lab_txn_account        (84 dòng)
```

PostgreSQL **không tự tạo index cho khóa ngoại**. Khi phía lọc chỉ còn vài dòng và phía kia có index theo cột join, Nested Loop là rẻ nhất.

### Bài 6: index không giúp gì

```sql
SELECT date_trunc('month', txn_time)::date AS month,
       sum(amount) FILTER (WHERE direction = 'CREDIT') AS inflow,
       sum(amount) FILTER (WHERE direction = 'DEBIT')  AS outflow
  FROM core.transactions GROUP BY 1 ORDER BY 1;

CREATE INDEX lab_txn_time ON core.transactions (txn_time);
```

Truy vấn cần mọi dòng nên index không bớt được dữ liệu phải đọc. Hai chỗ tốn thời gian trong plan:

- `Sort Method: external merge  Disk: ~34MB` mỗi worker: `work_mem` 4MB không đủ, phải sắp xếp trên đĩa.
- `JIT ... Total` khoảng 400–600 ms: thời gian biên dịch truy vấn.

Muốn nhanh hơn phải đổi cách khác: tăng `work_mem`, tổng hợp sẵn theo tháng, hoặc dùng warehouse dạng cột (giai đoạn 3).

## Cách đánh index

```sql
-- B-Tree (mặc định)
CREATE INDEX ten_index ON schema.bang (cot);
-- Index ghép: cột lọc bằng (=) đứng trước, cột lọc theo khoảng hoặc sắp xếp đứng sau
CREATE INDEX ten_index ON core.transactions (account_id, txn_time);
-- Partial index: chỉ đánh một phần bảng
CREATE INDEX ten_index ON core.loan_payment_history (due_date) WHERE paid_date IS NULL;
-- Expression index: đánh trên biểu thức
CREATE INDEX ten_index ON core.transactions (((txn_time AT TIME ZONE 'UTC')::date));
-- Trên hệ thống đang chạy: không chặn ghi (không dùng được trong transaction)
CREATE INDEX CONCURRENTLY ten_index ON core.transactions (account_id, txn_time);

ANALYZE core.transactions;                                        -- cập nhật thống kê
SELECT pg_size_pretty(pg_relation_size('core.ten_index'));        -- xem kích thước
SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'core';  -- liệt kê
DROP INDEX core.ten_index;
```

Quy trình: chạy `EXPLAIN (ANALYZE, BUFFERS)` để tìm Seq Scan bỏ đi nhiều dòng (`Rows Removed by Filter`) hoặc Sort lớn, tạo index theo cột trong `WHERE`, `JOIN`, `ORDER BY`, rồi đo lại.

Lưu ý:

- Index ghép `(account_id, txn_time)` phục vụ lọc theo `account_id`, hoặc cả hai cột; lọc riêng `txn_time` thì hầu như không có lợi.
- Mỗi index tốn đĩa và làm `INSERT`, `UPDATE` chậm hơn.
- `CREATE INDEX` thường chặn ghi vào bảng trong lúc tạo. `CONCURRENTLY` lỗi giữa chừng để lại index `INVALID`, cần xóa rồi tạo lại.
- Index dùng lâu dài phải thêm qua migration Alembic. Index `lab_` ở đây chỉ để thử.

## Cách chạy tay

Cần database đã seed (xem [`ARCHITECTURE.md`](../ARCHITECTURE.md)). Chạy các lệnh từ thư mục gốc dự án.

**Chạy toàn bộ 6 bài** (script tự tạo và xóa index):

```bash
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1' \
  < docs/explain_analyze.sql > explain.log
```

**Thử từng câu** trong `psql`:

```bash
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

```sql
\timing on

-- 1. Đo trước
EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM core.transactions WHERE account_id = 7528 ORDER BY txn_time DESC LIMIT 20;
-- 2. Tạo index
CREATE INDEX lab_txn_account_time ON core.transactions (account_id, txn_time);
ANALYZE core.transactions;
-- 3. Đo lại: chạy lại câu EXPLAIN ở bước 1
-- 4. Dọn
DROP INDEX core.lab_txn_account_time;
```

Thoát bằng `\q`. Dùng DBeaver cũng được: nối tới `localhost:5432` theo thông tin trong `.env`, dán từng câu (các dòng bắt đầu bằng `\` chỉ chạy được trong `psql`).

Seed lại thì ngày thay đổi. Lấy tham số mới bằng:

```sql
SELECT account_id, count(*) FROM core.transactions GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 1;
SELECT (max(txn_time) - interval '30 days')::date FROM core.transactions;
```

**Đọc plan**

| Trong plan | Nghĩa |
|---|---|
| `cost=a..b` | Chi phí planner ước lượng, không phải mili giây |
| `actual time`, `rows`, `loops` | Số đo thật; `rows` và thời gian là trung bình mỗi vòng, nhân với `loops` |
| `Buffers: shared hit / read` | Trang lấy từ cache của PostgreSQL / phải đọc từ ngoài vào |
| `Rows Removed by Filter` | Dòng đọc lên rồi bỏ; lớn là dấu hiệu nên có index |
| `Seq Scan` | Đọc cả bảng |
| `Index Scan` | Đi theo index rồi lấy dòng từ bảng |
| `Bitmap Index Scan` + `Bitmap Heap Scan` | Gom vị trí từ index trước, rồi đọc mỗi trang một lần |
| `Nested Loop` / `Hash Join` | Lặp tra cứu từng dòng / dựng bảng băm rồi dò |

Muốn xem planner sẽ làm gì nếu bị ép dùng index (ví dụ bài 2b): chạy `SET enable_seqscan = off;`, đo, rồi `RESET enable_seqscan;`. Chỉ dùng để học.
