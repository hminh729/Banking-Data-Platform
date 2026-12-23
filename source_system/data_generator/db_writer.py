"""Làm database nguồn của FinBank liên tục thay đổi, như một ngân hàng đang mở cửa.

    uv run --env-file .env python source_system/data_generator/db_writer.py
    ... db_writer.py --tps 5 --speed 10        # ngân hàng nhộn nhịp hơn
    ... db_writer.py --duration 60             # tự dừng sau 1 phút

Seed.py tạo lịch sử ban đầu một lần; file này tạo dữ liệu MỚI mãi mãi: payment,
khách mới, đổi thông tin, khóa thẻ, vay, tiền gửi, trả nợ...

Hai đường ghi sổ cái (core.transactions):
  * qua hệ thống thanh toán: ghi payments.payment_orders trước, thành công thì ghi
    sổ cái kèm payment_id (chuyển tiền, quẹt thẻ, ATM, lương, khách tự trả nợ...);
  * nghiệp vụ nội bộ của core: ghi thẳng sổ cái, payment_id để trống (giải ngân,
    ngân hàng tự trích nợ, gửi tiết kiệm, tất toán, đóng tài khoản).

Dừng bằng Ctrl+C. Mỗi sự kiện là một transaction nên dừng giữa chừng vẫn an toàn.
Chỉ được chạy MỘT bản: file_writer dựa vào việc payment_orders.seq được commit
theo đúng thứ tự.
"""

from __future__ import annotations

import argparse
import collections
import os
import random
import signal
import time
import uuid
from datetime import datetime, timezone

import psycopg
from faker import Faker

from seed import (CITIES, MONTHLY_INCOME, SEGMENT_WEIGHTS, SEGMENTS, add_months,
                  bank_deposit_rate, bank_loan_rate, money)

LOCK_KEY = 728_001          # khóa advisory của Postgres, đảm bảo chỉ một db_writer chạy
BANKS = ["VCB", "BIDV", "CTG", "TCB", "MBB", "ACB", "VPB"]
CHANNELS = {                # kênh thanh toán: trọng số (tỷ lệ xuất hiện)
    "QR": 30, "INTERNAL_TRANSFER": 18, "INTERBANK_247": 17, "CARD_POS": 12,
    "CARD_ECOM": 8, "ATM": 6, "BILL_PAY": 4, "SALARY": 5,
}
# Các sự kiện hiếm: số lần mỗi phút khi --speed 1.
PER_MINUTE = {
    "new_customer": 2.0, "change_profile": 1.0, "toggle_block": 0.5, "new_loan": 0.25,
    "new_deposit": 0.25, "close_account": 0.1, "delete_card": 0.05, "start_churn": 0.5,
    "repay_loan": 1.0,
}
# Mục đích (payment_orders.purpose) suy ra từ kênh; ATM là rút tiền nên không có mục đích.
PURPOSE = {
    "QR": "PURCHASE", "CARD_POS": "PURCHASE", "CARD_ECOM": "PURCHASE", "BILL_PAY": "BILL",
    "SALARY": "SALARY", "INTERNAL_TRANSFER": "TRANSFER", "INTERBANK_247": "TRANSFER", "ATM": None,
}
# Kênh khách hay dùng để chủ động trả nợ.
REPAY_CHANNELS = {"INTERNAL_TRANSFER": 45, "QR": 40, "INTERBANK_247": 15}


def now() -> datetime:
    """Giờ hiện tại theo UTC."""
    return datetime.now(timezone.utc)


class Bank:
    """Mỗi phương thức public (payment, new_customer, ...) là một loại sự kiện của ngân hàng."""

    def __init__(self, conn: psycopg.Connection) -> None:
        """Nhớ kết nối, nạp danh sách merchant và chi nhánh, rồi dựng danh sách tài khoản."""
        self.conn = conn
        self.fake = Faker("vi_VN")
        self.stats: collections.Counter = collections.Counter()
        self.merchants = self.query("SELECT merchant_id, mcc, city FROM payments.merchants")
        self.branches = self.query("SELECT branch_id, city FROM core.branches")
        self.pool: list[tuple] = []
        self.weights: list[float] = []
        self.refresh_pool()

    # ---------- helpers ----------

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        """Chạy câu SELECT và trả về tất cả các dòng."""
        return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple = ()) -> tuple | None:
        """Chạy câu SQL và trả về đúng một dòng (None nếu không có dòng nào)."""
        return self.conn.execute(sql, params).fetchone()

    def refresh_pool(self) -> None:
        """Nạp lại danh sách tài khoản có thể phát sinh payment.

        Khách càng hoạt động (activity_level cao) càng hay được chọn; khách
        đang churn có trọng số thấp nên giao dịch thưa dần. Gọi lại mỗi phút
        để thấy khách mới và tài khoản vừa đổi trạng thái."""
        rows = self.query(
            """SELECT a.account_id, a.customer_id, c.segment, p.home_city, p.activity_level
                 FROM core.accounts a
                 JOIN core.customers c USING (customer_id)
                 JOIN sim.customer_profile p USING (customer_id)
                WHERE c.status = 'ACTIVE' AND a.status IN ('ACTIVE', 'BLOCKED')""")
        self.pool = [row[:4] for row in rows]
        self.weights = [float(row[4]) + 0.01 for row in rows]

    def post(self, account_id: int, direction: str, kind: str, amount: int,
             when: datetime, payment_id: str | None = None, loan_id: int | None = None,
             deposit_id: int | None = None) -> int:
        """Đổi số dư tài khoản và ghi một dòng vào sổ cái (transactions); trả về transaction_id.

        Hai việc luôn đi cùng nhau để số dư luôn bằng tổng các bút toán.
        payment_id để trống với nghiệp vụ nội bộ; loan_id / deposit_id gắn dòng sổ cái với
        khoản vay hoặc sổ tiết kiệm liên quan. Người gọi phải mở sẵn transaction và đã khóa
        tài khoản."""
        sign = 1 if direction == "CREDIT" else -1
        balance = self.one(
            "UPDATE core.accounts SET balance = balance + %s WHERE account_id = %s RETURNING balance",
            (sign * amount, account_id))[0]
        return self.one(
            """INSERT INTO core.transactions
                   (account_id, payment_id, loan_id, deposit_id, direction, type, amount,
                    balance_after, txn_time)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING transaction_id""",
            (account_id, payment_id, loan_id, deposit_id, direction, kind, amount, balance,
             when))[0]

    def record_order(self, payment_id: str, when: datetime, channel: str, reason: str | None,
                     amount: int, customer_id: int, city: str, from_account: int | None,
                     to_account: int | None = None, card_id: int | None = None,
                     bank: str | None = None, counterparty: str | None = None,
                     merchant: str | None = None, mcc: str | None = None,
                     purpose: str | None = None, loan_id: int | None = None) -> None:
        """Ghi một lệnh vào payments.payment_orders (thành công khi reason là None).

        Dùng chung cho payment ngẫu nhiên và cho khách chủ động trả nợ. Thiết bị và IP suy
        ra từ khách nên mỗi khách luôn dùng cùng một thiết bị."""
        self.conn.execute(
            """INSERT INTO payments.payment_orders
                   (payment_id, event_time, channel, purpose, status, failure_reason,
                    from_account_id, to_account_id, card_id, merchant_id, loan_id,
                    counterparty_bank, counterparty_name, mcc, amount, device_id, ip_address,
                    geo_city, description)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (payment_id, when, channel, purpose, "FAILED" if reason else "SUCCESS", reason,
             from_account, to_account, card_id, merchant, loan_id, bank, counterparty, mcc,
             amount, f"DEV-{customer_id:07d}",
             f"14.{customer_id % 250}.{customer_id // 250 % 250}.10",
             city, f"{channel.lower().replace('_', ' ')} {payment_id[-6:]}"))

    def lock(self, account_id: int) -> tuple[float, str]:
        """Khóa dòng tài khoản (FOR UPDATE) đến hết transaction; trả về (số dư, trạng thái).

        Khóa trước khi kiểm tra số dư để hai giao dịch cùng lúc không cùng tiêu một khoản tiền."""
        balance, status = self.one(
            "SELECT balance, status FROM core.accounts WHERE account_id = %s FOR UPDATE",
            (account_id,))
        return balance, status

    # ---------- payments ----------

    def payment(self) -> None:
        """Tạo một lệnh thanh toán ngẫu nhiên.

        Chọn tài khoản, kênh và số tiền; kiểm tra thẻ, trạng thái, số dư. Luôn ghi
        lệnh vào payments.payment_orders (thành công hoặc thất bại kèm lý do). Nếu
        thành công thì ghi thêm bút toán và đổi số dư, tất cả trong MỘT transaction."""
        if not self.pool:
            return
        account_id, customer_id, segment, home_city = random.choices(self.pool, self.weights)[0]
        channel = random.choices(list(CHANNELS), list(CHANNELS.values()))[0]
        # Stable income per customer, so salaries look the same every month.
        income = MONTHLY_INCOME[segment] * random.Random(customer_id).lognormvariate(0, 0.3)
        amount = money(income) if channel == "SALARY" else money(
            income / 25 * random.lognormvariate(0, 0.9))
        payment_id, when = f"PAY-{uuid.uuid4().hex}", now()
        to_account = card_id = bank = counterparty = merchant = mcc = None
        city = home_city

        if channel == "INTERNAL_TRANSFER":
            to_account = random.choice(self.pool)[0]
            if to_account == account_id:
                return
        elif channel in ("INTERBANK_247", "SALARY"):
            bank = random.choice(BANKS)
            counterparty = self.fake.company() if channel == "SALARY" else self.fake.name()
        elif channel in ("QR", "CARD_POS", "CARD_ECOM", "BILL_PAY"):
            merchant, mcc, merchant_city = random.choice(self.merchants)
            if channel == "CARD_POS" and random.random() < 0.05:
                city = merchant_city

        with self.conn.transaction():
            # Lock in id order so that two transfers cannot deadlock.
            locked = {i: self.lock(i) for i in sorted({account_id, to_account or account_id})}
            balance, status = locked[account_id]
            reason = None
            if channel in ("CARD_POS", "CARD_ECOM", "ATM"):
                card = self.one(
                    """SELECT card_id, status FROM core.cards WHERE account_id = %s
                        ORDER BY (status = 'ACTIVE') DESC, card_id LIMIT 1""", (account_id,))
                if card is None:
                    return                      # this customer has no card
                card_id = card[0]
                if card[1] != "ACTIVE":
                    reason = "CARD_BLOCKED" if card[1] == "BLOCKED" else "CARD_EXPIRED"
            if status != "ACTIVE":
                reason = "ACCOUNT_BLOCKED"
            elif to_account and locked[to_account][1] != "ACTIVE":
                reason = "RECIPIENT_UNAVAILABLE"
            elif reason is None and channel != "SALARY" and amount > balance:
                reason = "INSUFFICIENT_FUNDS"
            elif reason is None and random.random() < 0.005:
                reason = "TIMEOUT"

            # SALARY là tiền đi VÀO: người gửi (công ty) ở ngoài ngân hàng nên from_account_id
            # để trống, tài khoản của khách là bên nhận (to_account_id).
            from_account, receiver = ((None, account_id) if channel == "SALARY"
                                      else (account_id, to_account))
            self.record_order(payment_id, when, channel, reason, amount, customer_id, city,
                              from_account, receiver, card_id, bank, counterparty, merchant,
                              mcc, purpose=PURPOSE[channel])
            # SALARY is money coming in: only the receiver's ledger row is written.
            if reason is None:
                if channel == "SALARY":
                    self.post(account_id, "CREDIT", "SALARY", amount, when, payment_id)
                else:
                    kind = {"ATM": "WITHDRAWAL", "INTERNAL_TRANSFER": "TRANSFER",
                            "INTERBANK_247": "TRANSFER"}.get(channel, "PAYMENT")
                    self.post(account_id, "DEBIT", kind, amount, when, payment_id)
                    if to_account:
                        self.post(to_account, "CREDIT", "TRANSFER", amount, when, payment_id)
        self.stats["payment_failed" if reason else "payment_ok"] += 1

    # ---------- customers, accounts, cards ----------

    def new_customer(self) -> None:
        """Thêm một khách mới kèm tài khoản, thẻ ghi nợ, địa chỉ và khoản nộp tiền đầu tiên."""
        branch_id, city = random.choice(self.branches)
        segment = random.choices(SEGMENTS, SEGMENT_WEIGHTS)[0]
        address, when = self.fake.street_address(), now()
        with self.conn.transaction():
            customer_id = self.one(
                """INSERT INTO core.customers
                       (name, dob, phone, address, city, segment, status)
                   VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE') RETURNING customer_id""",
                (self.fake.name(), self.fake.date_of_birth(minimum_age=18, maximum_age=75),
                 f"09{random.randrange(10**8):08d}", address, city, segment))[0]
            self.conn.execute(
                "INSERT INTO sim.customer_profile VALUES (%s, %s, FALSE, %s)",
                (customer_id, round(random.betavariate(2, 2), 3), city))
            self.conn.execute(
                """INSERT INTO core.customer_address_history
                       (customer_id, address, city, valid_from) VALUES (%s, %s, %s, %s)""",
                (customer_id, address, city, when))
            account_id = self.one(
                """INSERT INTO core.accounts
                       (customer_id, branch_id, type, status, opened_at)
                   VALUES (%s, %s, 'CURRENT', 'ACTIVE', %s) RETURNING account_id""",
                (customer_id, branch_id, when))[0]
            self.conn.execute(
                """INSERT INTO core.cards
                       (account_id, card_type, status, expiry_date)
                   VALUES (%s, 'DEBIT', 'ACTIVE', %s)""",
                (account_id, add_months(when, 60).date()))
            self.post(account_id, "CREDIT", "CASH_DEPOSIT",
                      money(MONTHLY_INCOME[segment] * random.uniform(0.5, 2)), when)
        self.stats["new_customer"] += 1

    def change_profile(self) -> None:
        """Một khách ngẫu nhiên đổi segment, hoặc đổi địa chỉ (đóng dòng lịch sử cũ, mở dòng mới)."""
        row = self.one("""SELECT customer_id FROM core.customers WHERE status = 'ACTIVE'
                           ORDER BY random() LIMIT 1""")
        if row is None:
            return
        customer_id, when = row[0], now()
        with self.conn.transaction():
            if random.random() < 0.5:
                self.conn.execute("UPDATE core.customers SET segment = %s WHERE customer_id = %s",
                                  (random.choices(SEGMENTS, SEGMENT_WEIGHTS)[0], customer_id))
            else:
                address, city = self.fake.street_address(), random.choice(CITIES)[0]
                self.conn.execute(
                    "UPDATE core.customers SET address = %s, city = %s WHERE customer_id = %s",
                    (address, city, customer_id))
                self.conn.execute(
                    """UPDATE core.customer_address_history SET valid_to = %s
                        WHERE customer_id = %s AND valid_to IS NULL""", (when, customer_id))
                self.conn.execute(
                    """INSERT INTO core.customer_address_history
                           (customer_id, address, city, valid_from) VALUES (%s, %s, %s, %s)""",
                    (customer_id, address, city, when))
                self.conn.execute(
                    "UPDATE sim.customer_profile SET home_city = %s WHERE customer_id = %s",
                    (city, customer_id))
        self.stats["change_profile"] += 1

    def toggle_block(self) -> None:
        """Khóa hoặc mở khóa một thẻ hoặc một tài khoản (đảo trạng thái).

        Tài khoản đang có khoản vay hoặc tiền gửi còn hiệu lực thì không bị đụng tới."""
        if random.random() < 0.6:
            self.conn.execute(
                """UPDATE core.cards SET status = CASE status WHEN 'ACTIVE' THEN 'BLOCKED'
                                                             ELSE 'ACTIVE' END
                    WHERE card_id = (SELECT c.card_id FROM core.cards c
                                       JOIN core.accounts a USING (account_id)
                                      WHERE c.status <> 'EXPIRED' AND a.status = 'ACTIVE'
                                        AND (c.status = 'BLOCKED') = %s
                                      ORDER BY random() LIMIT 1)""", (random.random() < 0.5,))
        else:
            self.conn.execute(
                """UPDATE core.accounts SET status = CASE status WHEN 'ACTIVE' THEN 'BLOCKED'
                                                                ELSE 'ACTIVE' END
                    WHERE account_id = (SELECT account_id FROM core.accounts a
                        WHERE status = %s
                          AND NOT EXISTS (SELECT 1 FROM core.loans l
                                           WHERE l.account_id = a.account_id AND l.status <> 'CLOSED')
                          AND NOT EXISTS (SELECT 1 FROM core.deposits d
                                           WHERE d.account_id = a.account_id AND d.status = 'ACTIVE')
                        ORDER BY random() LIMIT 1)""",
                ("BLOCKED" if random.random() < 0.5 else "ACTIVE",))
        self.stats["toggle_block"] += 1

    def close_account(self) -> None:
        """Rút hết tiền rồi đóng một tài khoản phụ (không bao giờ đóng tài khoản đầu tiên của khách).

        Thẻ gắn với tài khoản đó bị khóa theo."""
        with self.conn.transaction():
            row = self.one(
                """SELECT account_id, balance FROM core.accounts a
                    WHERE status = 'ACTIVE'
                      AND EXISTS (SELECT 1 FROM core.accounts o
                                   WHERE o.customer_id = a.customer_id AND o.account_id < a.account_id)
                      AND NOT EXISTS (SELECT 1 FROM core.loans l
                                       WHERE l.account_id = a.account_id AND l.status <> 'CLOSED')
                      AND NOT EXISTS (SELECT 1 FROM core.deposits d
                                       WHERE d.account_id = a.account_id AND d.status = 'ACTIVE')
                    ORDER BY random() LIMIT 1 FOR UPDATE""")
            if row is None:
                return
            account_id, balance = row
            if balance > 0:
                self.post(account_id, "DEBIT", "WITHDRAWAL", balance, now())
            self.conn.execute("UPDATE core.accounts SET status = 'CLOSED' WHERE account_id = %s",
                              (account_id,))
            self.conn.execute(
                """UPDATE core.cards SET status = 'BLOCKED'
                    WHERE account_id = %s AND status = 'ACTIVE'""", (account_id,))
        self.stats["close_account"] += 1

    def delete_card(self) -> None:
        """Xóa hẳn một thẻ đã khóa và chưa từng dùng (hiếm).

        Có mục đích để sau này CDC có sự kiện DELETE để bắt."""
        deleted = self.conn.execute(
            """DELETE FROM core.cards WHERE card_id = (
                   SELECT c.card_id FROM core.cards c
                    WHERE c.status = 'BLOCKED'
                      AND NOT EXISTS (SELECT 1 FROM payments.payment_orders p WHERE p.card_id = c.card_id)
                    ORDER BY random() LIMIT 1)""").rowcount
        self.stats["delete_card"] += deleted

    def start_churn(self) -> None:
        """Mô phỏng khách rời bỏ dần.

        Khách đang churn giảm thêm mức hoạt động; đồng thời chọn thêm một khách
        mới bắt đầu churn. Mức hoạt động thấp nghĩa là ít được chọn làm payment."""
        with self.conn.transaction():
            self.conn.execute(
                """UPDATE sim.customer_profile SET activity_level = activity_level * 0.98
                    WHERE churning""")
            self.conn.execute(
                """UPDATE sim.customer_profile SET churning = TRUE,
                          activity_level = activity_level * 0.5
                    WHERE customer_id = (SELECT customer_id FROM sim.customer_profile
                                          WHERE NOT churning ORDER BY random() LIMIT 1)""")
        self.stats["start_churn"] += 1

    # ---------- loans and deposits ----------

    def pick_borrower(self) -> tuple | None:
        """Chọn ngẫu nhiên một tài khoản đang hoạt động để vay hoặc gửi tiết kiệm."""
        return self.one(
            """SELECT a.account_id, c.segment
                 FROM core.accounts a JOIN core.customers c USING (customer_id)
                WHERE a.status = 'ACTIVE' AND c.status = 'ACTIVE'
                ORDER BY random() LIMIT 1""")

    def new_loan(self) -> None:
        """Mở khoản vay mới: ghi khoản vay, giải ngân vào tài khoản, đặt kỳ trả nợ đầu tiên."""
        row = self.pick_borrower()
        if row is None:
            return
        account_id, segment = row
        when, term = now(), random.choice([12, 24, 36, 60])
        rate = bank_loan_rate(when, term)    # bám theo biểu lãi suất của API
        principal = money(MONTHLY_INCOME[segment] * random.uniform(3, 12))
        with self.conn.transaction():
            loan_id = self.one(
                """INSERT INTO core.loans
                       (account_id, principal, interest_rate, term_months,
                        outstanding, status, disbursed_at)
                   VALUES (%s, %s, %s, %s, %s, 'ACTIVE', %s) RETURNING loan_id""",
                (account_id, principal, rate, term, principal, when))[0]
            self.lock(account_id)
            self.post(account_id, "CREDIT", "LOAN_DISBURSEMENT", principal, when, loan_id=loan_id)
            self.schedule(loan_id, add_months(when, 1), principal, rate, term)
        self.stats["new_loan"] += 1

    def schedule(self, loan_id: int, due: datetime, principal: float, rate: float,
                 term: int) -> None:
        """Thêm một kỳ trả nợ vào lịch (số tiền theo công thức trả đều hằng tháng)."""
        monthly = float(rate) / 12
        amount = money(float(principal) * monthly / (1 - (1 + monthly) ** -term))
        self.conn.execute(
            """INSERT INTO core.loan_payment_history (loan_id, due_date, amount_due)
               VALUES (%s, %s, %s)""", (loan_id, due.date(), amount))

    def new_deposit(self) -> None:
        """Mở khoản tiền gửi: khách nộp tiền mặt vào rồi chuyển vào sổ tiết kiệm có kỳ hạn."""
        row = self.pick_borrower()
        if row is None:
            return
        account_id, segment = row
        when, term = now(), random.choice([1, 3, 6, 12])
        amount = money(MONTHLY_INCOME[segment] * random.uniform(1, 6))
        with self.conn.transaction():
            self.lock(account_id)
            self.post(account_id, "CREDIT", "CASH_DEPOSIT", amount, when)
            deposit_id = self.one(
                """INSERT INTO core.deposits
                       (account_id, amount, interest_rate, term_months,
                        open_date, maturity_date, status)
                   VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE') RETURNING deposit_id""",
                (account_id, amount, bank_deposit_rate(when, term), term,
                 when.date(), add_months(when, term).date()))[0]
            self.post(account_id, "DEBIT", "DEPOSIT_OPEN", amount, when, deposit_id=deposit_id)
        self.stats["new_deposit"] += 1

    def daily_jobs(self) -> None:
        """Các việc theo ngày: thu nợ đến hạn, trả tiền gửi đáo hạn, đánh dấu khách ngừng hoạt động.

        Chạy lặp lại nhiều lần vẫn an toàn vì mỗi việc chỉ xử lý những gì đang đến hạn."""
        self.collect_installments()
        self.pay_out_deposits()
        self.conn.execute(
            """UPDATE core.customers c SET status = 'INACTIVE'
                 FROM sim.customer_profile p
                WHERE p.customer_id = c.customer_id AND p.churning AND c.status = 'ACTIVE'
                  AND NOT EXISTS (
                        SELECT 1 FROM core.accounts a JOIN core.transactions t USING (account_id)
                         WHERE a.customer_id = c.customer_id
                           AND t.txn_time > now() - interval '30 days')""")

    def collect_installments(self) -> None:
        """Thu kỳ trả nợ đã đến hạn của các khoản vay.

        Đủ tiền thì trừ tiền, giảm dư nợ (trả hết thì đóng khoản vay). Thiếu tiền
        hoặc lỡ hẹn (khoảng 1%) thì khoản vay thành OVERDUE. Sau đó đặt kỳ kế tiếp."""
        due = self.query(
            """SELECT l.loan_id, h.repayment_id, h.amount_due, h.amount_paid
                 FROM core.loans l
                 JOIN LATERAL (SELECT * FROM core.loan_payment_history x
                                WHERE x.loan_id = l.loan_id
                                ORDER BY due_date DESC LIMIT 1) h ON TRUE
                WHERE l.status <> 'CLOSED' AND h.due_date <= current_date""")
        for loan_id, repayment_id, amount_due, amount_paid in due:
            with self.conn.transaction():
                account_id, outstanding, rate, term, principal, disbursed, status = self.one(
                    """SELECT account_id, outstanding, interest_rate, term_months, principal,
                              disbursed_at, status
                         FROM core.loans WHERE loan_id = %s FOR UPDATE""", (loan_id,))
                number = self.one(
                    "SELECT count(*) FROM core.loan_payment_history WHERE loan_id = %s",
                    (loan_id,))[0]
                # A borrower who is already overdue has stopped paying.
                if status == "ACTIVE" and amount_paid == 0:
                    balance, account_status = self.lock(account_id)
                    interest = int(outstanding * rate / 12)
                    amount = int(outstanding) + interest if number >= term else int(amount_due)
                    # About 1% of installments are missed even though the money is there.
                    if account_status == "ACTIVE" and balance >= amount and random.random() > 0.01:
                        # Ngân hàng tự trích nợ: ghi thẳng sổ cái, không có payment_id.
                        outstanding, status = self.settle_installment(
                            loan_id, repayment_id, account_id, outstanding, interest, amount)
                        self.stats["repayment"] += 1
                    else:
                        status = "OVERDUE"
                        self.stats["overdue"] += 1
                    self.conn.execute(
                        "UPDATE core.loans SET outstanding = %s, status = %s WHERE loan_id = %s",
                        (outstanding, status, loan_id))
                if status != "CLOSED" and number < term:
                    self.schedule(loan_id, add_months(disbursed, number + 1),
                                  principal, rate, term)

    def settle_installment(self, loan_id: int, repayment_id: int, account_id: int,
                           outstanding: float, interest: int, amount: int,
                           payment_id: str | None = None) -> tuple[float, str]:
        """Ghi nhận một kỳ trả nợ đã trả: bút toán sổ cái, đánh dấu kỳ, giảm dư nợ.

        Trả về (dư nợ mới, trạng thái mới của khoản vay). payment_id có giá trị khi khách tự
        trả qua hệ thống thanh toán, để trống khi ngân hàng tự trích. Người gọi đã khóa khoản
        vay và tài khoản; việc đặt kỳ kế tiếp và cập nhật bảng loans do người gọi làm."""
        transaction_id = self.post(account_id, "DEBIT", "LOAN_REPAYMENT", amount, now(),
                                   payment_id=payment_id, loan_id=loan_id)
        self.conn.execute(
            """UPDATE core.loan_payment_history
                  SET paid_date = current_date, amount_due = %s, amount_paid = %s,
                      transaction_id = %s
                WHERE repayment_id = %s""", (amount, amount, transaction_id, repayment_id))
        outstanding -= max(min(amount - interest, outstanding), 0)
        return outstanding, "CLOSED" if outstanding == 0 else "ACTIVE"

    def repay_loan(self) -> None:
        """Khách chủ động trả kỳ nợ sắp đến hạn (trong 10 ngày tới) qua kênh thanh toán.

        Khác với việc ngân hàng tự trích nợ: ở đây có một lệnh trong payments.payment_orders
        (purpose = LOAN_REPAYMENT, kèm loan_id). Thành công thì ghi sổ cái kèm payment_id và
        trả kỳ đó, rồi đặt kỳ kế tiếp. Thiếu tiền hoặc tài khoản bị khóa thì chỉ ghi lệnh
        thất bại, kỳ nợ giữ nguyên để lần trích tự động xử lý."""
        row = self.one(
            """SELECT l.loan_id, h.repayment_id, h.amount_due, l.account_id
                 FROM core.loans l
                 JOIN LATERAL (SELECT * FROM core.loan_payment_history x
                                WHERE x.loan_id = l.loan_id
                                ORDER BY due_date DESC LIMIT 1) h ON TRUE
                WHERE l.status = 'ACTIVE' AND h.amount_paid = 0
                  AND h.due_date > current_date AND h.due_date <= current_date + 10
                ORDER BY random() LIMIT 1""")
        if row is None:
            return
        loan_id, repayment_id, amount_due, account_id = row
        payment_id, when = f"PAY-{uuid.uuid4().hex}", now()
        channel = random.choices(list(REPAY_CHANNELS), list(REPAY_CHANNELS.values()))[0]
        with self.conn.transaction():
            account_id, outstanding, rate, term, principal, disbursed, status = self.one(
                """SELECT l.account_id, l.outstanding, l.interest_rate, l.term_months, l.principal,
                          l.disbursed_at, l.status
                     FROM core.loans l WHERE l.loan_id = %s FOR UPDATE""", (loan_id,))
            customer_id, city = self.one(
                """SELECT a.customer_id, p.home_city FROM core.accounts a
                     JOIN sim.customer_profile p USING (customer_id)
                    WHERE a.account_id = %s""", (account_id,))
            number = self.one(
                "SELECT count(*) FROM core.loan_payment_history WHERE loan_id = %s", (loan_id,))[0]
            interest = int(outstanding * rate / 12)
            amount = int(outstanding) + interest if number >= term else int(amount_due)
            balance, account_status = self.lock(account_id)
            reason = None
            if account_status != "ACTIVE":
                reason = "ACCOUNT_BLOCKED"
            elif balance < amount:
                reason = "INSUFFICIENT_FUNDS"
            self.record_order(payment_id, when, channel, reason, amount, customer_id, city,
                              account_id, purpose="LOAN_REPAYMENT", loan_id=loan_id)
            if reason is None:
                outstanding, status = self.settle_installment(
                    loan_id, repayment_id, account_id, outstanding, interest, amount, payment_id)
                self.conn.execute(
                    "UPDATE core.loans SET outstanding = %s, status = %s WHERE loan_id = %s",
                    (outstanding, status, loan_id))
                if status != "CLOSED" and number < term:
                    self.schedule(loan_id, add_months(disbursed, number + 1),
                                  principal, rate, term)
        self.stats["repay_loan_failed" if reason else "repay_loan_ok"] += 1

    def pay_out_deposits(self) -> None:
        """Trả gốc và lãi cho các khoản tiền gửi đã đến ngày đáo hạn rồi đóng khoản đó."""
        matured = self.query(
            """SELECT deposit_id, account_id, amount, interest_rate, term_months
                 FROM core.deposits WHERE status = 'ACTIVE' AND maturity_date <= current_date""")
        for deposit_id, account_id, amount, rate, term in matured:
            with self.conn.transaction():
                self.lock(account_id)
                self.post(account_id, "CREDIT", "DEPOSIT_PAYOUT",
                          int(amount) + int(amount * rate * term / 12), now(),
                          deposit_id=deposit_id)
                self.conn.execute(
                    "UPDATE core.deposits SET status = 'MATURED' WHERE deposit_id = %s",
                    (deposit_id,))
            self.stats["deposit_payout"] += 1


def run(bank: Bank, tps: float, speed: float, duration: float | None) -> None:
    """Vòng lặp chính: đến lúc nào thì gọi sự kiện tương ứng của Bank.

    Mỗi loại sự kiện có nhịp riêng, khoảng cách giữa hai lần là ngẫu nhiên nên
    dữ liệu không đều tăm tắp. Ngoài ra: việc theo ngày và làm mới danh sách
    tài khoản mỗi phút, in thống kê mỗi 10 giây. Nhận Ctrl+C để dừng êm."""
    stop = False

    def request_stop(*_: object) -> None:
        """Nhận Ctrl+C hoặc SIGTERM: chỉ bật cờ dừng, sự kiện đang làm dở vẫn xong trọn vẹn."""
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    # event name -> events per second
    rates = {"payment": tps, **{name: n * speed / 60 for name, n in PER_MINUTE.items()}}
    started = time.monotonic()
    schedule = {name: started + random.expovariate(rate) for name, rate in rates.items() if rate > 0}
    next_daily, next_refresh, next_report = started, started + 60, started + 10

    while not stop and (duration is None or time.monotonic() - started < duration):
        clock = time.monotonic()
        if clock >= next_daily:
            bank.daily_jobs()
            next_daily = clock + 60
        if clock >= next_refresh:
            bank.refresh_pool()
            next_refresh = clock + 60
        if clock >= next_report:
            print(dict(sorted(bank.stats.items())), flush=True)
            next_report = clock + 10
        for name, at in schedule.items():
            if clock >= at:
                getattr(bank, name)()
                # Never queue up a backlog after a slow step.
                schedule[name] = max(at, clock - 1) + random.expovariate(rates[name])
        time.sleep(max(0.0, min(min(schedule.values(), default=clock + 0.5) - time.monotonic(), 0.5)))

    print("stopped:", dict(sorted(bank.stats.items())))


def main() -> None:
    """Đọc tham số, kết nối database, giữ khóa chạy một bản duy nhất rồi chạy vòng lặp."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tps", type=float, default=2, help="payments per second")
    parser.add_argument("--speed", type=float, default=1, help="multiplier for the rarer events")
    parser.add_argument("--duration", type=float, help="stop after this many seconds")
    args = parser.parse_args()

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        parser.error("set the DATABASE_URL environment variable")

    with psycopg.connect(dsn, autocommit=True) as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
            raise SystemExit("another db_writer is already running")
        bank = Bank(conn)
        if not bank.branches:
            raise SystemExit("the database is empty: run seed.py first")
        run(bank, args.tps, args.speed, args.duration)


if __name__ == "__main__":
    main()
