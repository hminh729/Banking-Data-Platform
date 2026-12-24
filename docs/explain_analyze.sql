-- Bài tập EXPLAIN ANALYZE: mỗi bài chạy truy vấn, tạo index, chạy lại rồi xóa index.
-- Cách chạy và kết quả: docs/explain_analyze.md. Dùng psql (file có lệnh \gset).
-- Index của bài tập đều có tên bắt đầu bằng lab_ và được xóa sau mỗi bài.
-- Mỗi truy vấn chạy 3 lần, lấy thời gian trung vị.

\pset pager off
SET timezone = 'UTC';

DROP INDEX IF EXISTS core.lab_txn_account_time, core.lab_txn_time, core.lab_txn_account,
                     core.lab_acc_customer, core.lab_lph_unpaid_due;
ANALYZE;

-- Tham số lấy từ chính dữ liệu nên chạy trên bộ seed nào cũng được.
SELECT account_id AS acc FROM core.transactions GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1 \gset
SELECT customer_id AS cust FROM core.accounts WHERE account_id = :acc \gset
SELECT (max(txn_time) - interval '30 days')::date AS day FROM core.transactions \gset
\echo account_id = :acc, customer_id = :cust, ngày = :day


\echo ===== BAI 1: sao ke 20 giao dich moi nhat cua mot tai khoan =====
\set q 'SELECT transaction_id, txn_time, direction, type, amount, balance_after FROM core.transactions WHERE account_id = ' :acc ' ORDER BY txn_time DESC LIMIT 20'
\echo --- truoc
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
CREATE INDEX lab_txn_account_time ON core.transactions (account_id, txn_time);
ANALYZE core.transactions;
\echo --- sau
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
SELECT pg_size_pretty(pg_relation_size('core.lab_txn_account_time')) AS index_size;
DROP INDEX core.lab_txn_account_time;


\echo ===== BAI 2: khoang thoi gian hep (1 ngay) va rong (6 thang) =====
\set q1 'SELECT count(*), sum(amount) FROM core.transactions WHERE txn_time >= DATE ''' :day ''' AND txn_time < DATE ''' :day ''' + 1'
\set q2 'SELECT count(*), sum(amount) FROM core.transactions WHERE txn_time >= DATE ''' :day ''' - 150'
\echo --- truoc, 1 ngay
EXPLAIN (ANALYZE, BUFFERS) :q1;
EXPLAIN (ANALYZE, BUFFERS) :q1;
EXPLAIN (ANALYZE, BUFFERS) :q1;
\echo --- truoc, 6 thang
EXPLAIN (ANALYZE, BUFFERS) :q2;
EXPLAIN (ANALYZE, BUFFERS) :q2;
EXPLAIN (ANALYZE, BUFFERS) :q2;
CREATE INDEX lab_txn_time ON core.transactions (txn_time);
ANALYZE core.transactions;
\echo --- sau, 1 ngay
EXPLAIN (ANALYZE, BUFFERS) :q1;
EXPLAIN (ANALYZE, BUFFERS) :q1;
EXPLAIN (ANALYZE, BUFFERS) :q1;
\echo --- sau, 6 thang
EXPLAIN (ANALYZE, BUFFERS) :q2;
EXPLAIN (ANALYZE, BUFFERS) :q2;
EXPLAIN (ANALYZE, BUFFERS) :q2;
SELECT pg_size_pretty(pg_relation_size('core.lab_txn_time')) AS index_size;
-- Giữ lab_txn_time cho bài 3.


\echo ===== BAI 3: ham boc quanh cot lam mat tac dung cua index =====
\set q1 'SELECT count(*), sum(amount) FROM core.transactions WHERE (txn_time AT TIME ZONE ''UTC'')::date = DATE ''' :day ''''
\set q2 'SELECT count(*), sum(amount) FROM core.transactions WHERE txn_time >= DATE ''' :day ''' AND txn_time < DATE ''' :day ''' + 1'
\echo --- ham boc cot (da co index)
EXPLAIN (ANALYZE, BUFFERS) :q1;
EXPLAIN (ANALYZE, BUFFERS) :q1;
EXPLAIN (ANALYZE, BUFFERS) :q1;
\echo --- viet lai thanh khoang (da co index)
EXPLAIN (ANALYZE, BUFFERS) :q2;
EXPLAIN (ANALYZE, BUFFERS) :q2;
EXPLAIN (ANALYZE, BUFFERS) :q2;
DROP INDEX core.lab_txn_time;


\echo ===== BAI 4: ky no qua han chua tra (partial index) =====
\set q 'SELECT loan_id, due_date, amount_due FROM core.loan_payment_history WHERE paid_date IS NULL AND due_date < DATE ''' :day ''''
\echo --- truoc
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
CREATE INDEX lab_lph_unpaid_due ON core.loan_payment_history (due_date) WHERE paid_date IS NULL;
ANALYZE core.loan_payment_history;
\echo --- sau
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
SELECT pg_size_pretty(pg_relation_size('core.lab_lph_unpaid_due')) AS index_size;
DROP INDEX core.lab_lph_unpaid_due;


\echo ===== BAI 5: join khach -> tai khoan -> giao dich =====
\set q 'SELECT a.account_id, count(*) AS txns, sum(t.amount) AS total FROM core.accounts a JOIN core.transactions t USING (account_id) WHERE a.customer_id = ' :cust ' GROUP BY a.account_id'
\echo --- truoc
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
CREATE INDEX lab_acc_customer ON core.accounts (customer_id);
CREATE INDEX lab_txn_account ON core.transactions (account_id);
ANALYZE core.accounts, core.transactions;
\echo --- sau
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
SELECT pg_size_pretty(pg_relation_size('core.lab_acc_customer')) AS acc_index_size,
       pg_size_pretty(pg_relation_size('core.lab_txn_account'))  AS txn_index_size;
DROP INDEX core.lab_acc_customer, core.lab_txn_account;


\echo ===== BAI 6: dong tien theo thang (index khong giup) =====
\set q 'SELECT date_trunc(''month'', txn_time)::date AS month, sum(amount) FILTER (WHERE direction = ''CREDIT'') AS inflow, sum(amount) FILTER (WHERE direction = ''DEBIT'') AS outflow FROM core.transactions GROUP BY 1 ORDER BY 1'
\echo --- truoc
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
CREATE INDEX lab_txn_time ON core.transactions (txn_time);
ANALYZE core.transactions;
\echo --- sau
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
EXPLAIN (ANALYZE, BUFFERS) :q;
DROP INDEX core.lab_txn_time;
