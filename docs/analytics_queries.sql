-- 1. Số khách theo phân khúc và trạng thái
SELECT segment, status, count(*) AS customers FROM core.customers GROUP BY 1, 2 ORDER BY 1, 2;

-- 2. Top 10 chi nhánh có tổng số dư lớn nhất
SELECT b.branch_name, b.region, count(*) AS accounts, sum(a.balance) AS total_balance
  FROM core.accounts a JOIN core.branches b USING (branch_id)
 WHERE a.status = 'ACTIVE' GROUP BY 1, 2 ORDER BY total_balance DESC LIMIT 10;

-- 3. Phân bố số dư tài khoản theo khoảng
SELECT CASE WHEN balance = 0 THEN '0' WHEN balance < 1e6 THEN '< 1M' WHEN balance < 10e6 THEN '1M - 10M'
            WHEN balance < 100e6 THEN '10M - 100M' ELSE '>= 100M' END AS bucket,
       count(*) AS accounts, sum(balance) AS total_balance
  FROM core.accounts WHERE status <> 'CLOSED' GROUP BY 1 ORDER BY min(balance);

-- 6. Top 20 khách có tổng số dư cao nhất
SELECT c.customer_id, c.name, c.segment, count(*) AS accounts, sum(a.balance) AS total_balance
  FROM core.customers c JOIN core.accounts a USING (customer_id)
 GROUP BY 1, 2, 3 ORDER BY total_balance DESC LIMIT 20;

-- 7. Mỗi khách có mấy tài khoản
SELECT accounts, count(*) AS customers
  FROM (SELECT customer_id, count(*) AS accounts FROM core.accounts GROUP BY 1) t GROUP BY 1 ORDER BY 1;

-- 8. Tỷ lệ tài khoản bị khóa hoặc đóng theo chi nhánh
SELECT b.branch_name, count(*) AS accounts,
       round(100.0 * count(*) FILTER (WHERE a.status = 'BLOCKED') / count(*), 1) AS pct_blocked,
       round(100.0 * count(*) FILTER (WHERE a.status = 'CLOSED')  / count(*), 1) AS pct_closed
  FROM core.accounts a JOIN core.branches b USING (branch_id)
 GROUP BY 1 ORDER BY pct_blocked DESC LIMIT 10;

-- 9. Tài khoản còn tiền nhưng 90 ngày không có giao dịch (nằm im)
SELECT a.account_id, a.customer_id, a.balance, max(t.txn_time) AS last_txn
  FROM core.accounts a LEFT JOIN core.transactions t USING (account_id)
 WHERE a.status = 'ACTIVE' AND a.balance > 0
 GROUP BY a.account_id
HAVING coalesce(max(t.txn_time), a.opened_at) < now() - interval '90 days'
 ORDER BY a.balance DESC LIMIT 20;

-- 22. Cohort: khách mở tài khoản đầu tiên theo tháng và tỷ lệ còn hoạt động
SELECT date_trunc('month', f.first_open)::date AS cohort, count(*) AS customers,
       count(*) FILTER (WHERE c.status = 'ACTIVE') AS still_active,
       round(100.0 * count(*) FILTER (WHERE c.status = 'ACTIVE') / count(*), 1) AS pct_active
  FROM (SELECT customer_id, min(opened_at) AS first_open FROM core.accounts GROUP BY 1) f
  JOIN core.customers c USING (customer_id) GROUP BY 1 ORDER BY 1;

Dòng tiền (sổ cái)

-- 4. Dòng tiền vào, ra, ròng theo tháng
SELECT date_trunc('month', txn_time)::date AS month,
       sum(amount) FILTER (WHERE direction = 'CREDIT') AS inflow,
       sum(amount) FILTER (WHERE direction = 'DEBIT')  AS outflow,
       sum(CASE direction WHEN 'CREDIT' THEN amount ELSE -amount END) AS net
  FROM core.transactions GROUP BY 1 ORDER BY 1;

-- 5. Số lượng và giá trị theo loại giao dịch
SELECT type, direction, count(*) AS txns, sum(amount) AS total, round(avg(amount)) AS avg_amount
  FROM core.transactions GROUP BY 1, 2 ORDER BY total DESC;

-- 21. Khách giảm giao dịch hơn một nửa so với 90 ngày trước (dấu hiệu rời bỏ)
WITH t AS (
    SELECT a.customer_id,
           count(*) FILTER (WHERE x.txn_time >= now() - interval '90 days') AS recent,
           count(*) FILTER (WHERE x.txn_time <  now() - interval '90 days') AS previous
      FROM core.transactions x JOIN core.accounts a USING (account_id)
     WHERE x.type IN ('PAYMENT', 'TRANSFER', 'WITHDRAWAL', 'SALARY')
       AND x.txn_time >= now() - interval '180 days'
     GROUP BY 1)
SELECT c.customer_id, c.segment, c.status, t.previous, t.recent
  FROM t JOIN core.customers c USING (customer_id)
 WHERE t.previous >= 5 AND t.recent <= t.previous * 0.5 ORDER BY t.previous - t.recent DESC LIMIT 20;

Câu 4 cộng cả hai chiều của chuyển nội bộ nên dòng vào và ra đều phình lên. Muốn đo dòng tiền thật của ngân hàng thì lọc bỏ type = 'TRANSFER'.

Khoản vay

-- 10. Danh mục cho vay và tỷ lệ nợ quá hạn
SELECT status, count(*) AS loans, sum(outstanding) AS outstanding,
       round(100.0 * sum(outstanding) / sum(sum(outstanding)) OVER (), 2) AS pct_of_portfolio
  FROM core.loans GROUP BY status ORDER BY status;

-- 11. Kỳ nợ chưa trả theo số ngày quá hạn
SELECT CASE WHEN current_date - due_date <= 30 THEN '1-30 ngày'
            WHEN current_date - due_date <= 90 THEN '31-90 ngày' ELSE '> 90 ngày' END AS dpd_bucket,
       count(*) AS installments, sum(amount_due) AS amount_due
  FROM core.loan_payment_history WHERE paid_date IS NULL AND due_date < current_date
 GROUP BY 1 ORDER BY min(current_date - due_date);

-- 12. Tỷ lệ trả đúng hạn theo tháng
SELECT date_trunc('month', due_date)::date AS month, count(*) AS installments,
       round(100.0 * count(*) FILTER (WHERE paid_date <= due_date) / count(*), 1) AS pct_on_time,
       count(*) FILTER (WHERE paid_date IS NULL) AS unpaid
  FROM core.loan_payment_history WHERE due_date < current_date GROUP BY 1 ORDER BY 1;

-- 13. Dư nợ và lãi suất bình quân theo phân khúc khách
SELECT c.segment, count(*) AS loans, sum(l.principal) AS principal, sum(l.outstanding) AS outstanding,
       round(100 * avg(l.interest_rate), 2) AS avg_rate_pct
  FROM core.loans l JOIN core.accounts a USING (account_id) JOIN core.customers c USING (customer_id)
 GROUP BY 1 ORDER BY principal DESC;

Trên dữ liệu hiện tại, nợ OVERDUE chiếm 6,73% dư nợ, và có 424 kỳ nợ chưa trả đang quá hạn.

Tiền gửi và lãi

-- 14. Tiền gửi đang hiệu lực theo kỳ hạn
SELECT term_months, count(*) AS deposits, sum(amount) AS total_amount,
       round(100 * avg(interest_rate), 2) AS avg_rate_pct
  FROM core.deposits WHERE status = 'ACTIVE' GROUP BY 1 ORDER BY 1;

-- 15. Sổ tiết kiệm đáo hạn trong 30 ngày tới (cần chuẩn bị thanh khoản)
SELECT maturity_date, count(*) AS deposits, sum(amount) AS amount
  FROM core.deposits WHERE status = 'ACTIVE' AND maturity_date BETWEEN current_date AND current_date + 30
 GROUP BY 1 ORDER BY 1;

-- 16. Chênh lệch lãi suất cho vay và huy động (bình quân theo trọng số số tiền)
SELECT round(100 * l.rate, 2) AS loan_rate_pct, round(100 * d.rate, 2) AS deposit_rate_pct,
       round(100 * (l.rate - d.rate), 2) AS spread_pct
  FROM (SELECT sum(outstanding * interest_rate) / sum(outstanding) AS rate FROM core.loans WHERE status <> 'CLOSED') l,
       (SELECT sum(amount * interest_rate) / sum(amount) AS rate FROM core.deposits WHERE status = 'ACTIVE') d;

Trên dữ liệu hiện tại, lãi cho vay bình quân là 10,35%, lãi huy động là 4,94%, chênh lệch 5,41%.

Thanh toán (cần chạy db_writer trước)

-- 17. Tỷ lệ thất bại theo kênh và lý do
SELECT channel, count(*) AS orders,
       round(100.0 * count(*) FILTER (WHERE status = 'FAILED') / count(*), 2) AS pct_failed,
       count(*) FILTER (WHERE failure_reason = 'INSUFFICIENT_FUNDS') AS insufficient_funds,
       count(*) FILTER (WHERE failure_reason = 'TIMEOUT') AS timeouts
  FROM payments.payment_orders GROUP BY 1 ORDER BY pct_failed DESC;

-- 18. Doanh số theo ngành hàng (MCC)
SELECT m.mcc, count(*) AS payments, sum(p.amount) AS revenue, count(DISTINCT p.merchant_id) AS merchants
  FROM payments.payment_orders p JOIN payments.merchants m USING (merchant_id)
 WHERE p.status = 'SUCCESS' GROUP BY 1 ORDER BY revenue DESC;

-- 19. Lệnh lớn gấp hơn 5 lần mức trung bình của chính tài khoản đó (nghi bất thường)
WITH o AS (
    SELECT payment_id, from_account_id, amount, event_time,
           avg(amount) OVER (PARTITION BY from_account_id) AS avg_amount,
           count(*)    OVER (PARTITION BY from_account_id) AS n
      FROM payments.payment_orders WHERE status = 'SUCCESS' AND from_account_id IS NOT NULL)
SELECT payment_id, from_account_id, amount, round(avg_amount) AS avg_amount,
       round(amount / avg_amount, 1) AS times_avg
  FROM o WHERE n >= 5 AND amount > 5 * avg_amount ORDER BY times_avg DESC LIMIT 20;

-- 20. Giờ cao điểm thanh toán trong ngày (giờ Việt Nam)
SELECT extract(hour FROM event_time AT TIME ZONE 'Asia/Ho_Chi_Minh') AS hour_vn,
       count(*) AS payments, sum(amount) AS total
  FROM payments.payment_orders WHERE status = 'SUCCESS' GROUP BY 1 ORDER BY 1;