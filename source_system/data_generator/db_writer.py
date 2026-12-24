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
Thỉnh thoảng sinh giao dịch bất thường có chủ đích (6 loại, xem docs/data_dictionary.md) và
ghi đáp án vào sim.ground_truth trong cùng transaction với lệnh.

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
from datetime import datetime, timedelta, timezone

import psycopg
from faker import Faker

from seed import (CITIES, MONTHLY_INCOME, SEGMENT_WEIGHTS, SEGMENTS, add_months,
                  bank_deposit_rate, bank_loan_rate, money, monthly_income)

# ĐỌC FILE NÀY TỪ DƯỚI LÊN:  main()  ->  run()  ->  từng sự kiện trong class Bank.
#
# main()  chuẩn bị (kết nối database, tạo đối tượng bank) rồi gọi run().
# run()   là vòng lặp vô tận: đến giờ việc nào thì gọi hàm làm việc đó.
# Bank    chứa các hàm làm việc.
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
    "repay_loan": 1.0, "anomaly": 2.0,
}
ANOMALIES = ["LARGE_AMOUNT", "RAPID_FIRE", "IMPOSSIBLE_TRAVEL", "DUPLICATE",
             "MISSING_VALUE", "LATE_ARRIVING"]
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
        # query() chạy SELECT. Đọc sẵn một lần vì cửa hàng và chi nhánh không đổi.
        self.merchants = self.query("SELECT merchant_id, mcc, city FROM payments.merchants")
        self.branches = self.query("SELECT branch_id, city FROM core.branches")
        # pool: các tài khoản có thể giao dịch. weights: độ chăm giao dịch của từng tài khoản.
        # refresh_pool() điền dữ liệu vào hai danh sách này.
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
        # Lấy tài khoản của khách còn hoạt động, kèm phân khúc, nơi ở, mức hoạt động.
        rows = self.query(
            """SELECT a.account_id, a.customer_id, c.segment, p.home_city, p.activity_level
                 FROM core.accounts a
                 JOIN core.customers c USING (customer_id)
                 JOIN sim.customer_profile p USING (customer_id)
                WHERE c.status = 'ACTIVE' AND a.status IN ('ACTIVE', 'BLOCKED')""")
        # pool giữ (account_id, customer_id, segment, home_city).
        self.pool = [row[:4] for row in rows]
        # weights lấy từ activity_level: số càng lớn càng hay được bốc trúng.
        # +0.01 để không ai bị bằng 0.
        self.weights = [float(row[4]) + 0.01 for row in rows]

    def post(self, account_id: int, direction: str, kind: str, amount: int,
             when: datetime, payment_id: str | None = None, loan_id: int | None = None,
             deposit_id: int | None = None) -> int:
        """Đổi số dư tài khoản và ghi một dòng vào sổ cái (transactions); trả về transaction_id.

        Hai việc luôn đi cùng nhau để số dư luôn bằng tổng các bút toán.
        payment_id để trống với nghiệp vụ nội bộ; loan_id / deposit_id gắn dòng sổ cái với
        khoản vay hoặc sổ tiết kiệm liên quan. Người gọi phải mở sẵn transaction và đã khóa
        tài khoản."""
        # CREDIT là cộng tiền, DEBIT là trừ tiền.
        sign = 1 if direction == "CREDIT" else -1
        # Việc 1: sửa số dư trong core.accounts và lấy số dư mới.
        balance = self.one(
            "UPDATE core.accounts SET balance = balance + %s WHERE account_id = %s RETURNING balance",
            (sign * amount, account_id))[0]
        # Việc 2: ghi một dòng sổ cái, kèm số dư mới (balance_after).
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
                     purpose: str | None = None, loan_id: int | None = None,
                     missing: str | None = None) -> None:
        """Ghi một lệnh vào payments.payment_orders (thành công khi reason là None).

        Dùng chung cho payment ngẫu nhiên và cho khách chủ động trả nợ. Thiết bị và IP suy
        ra từ khách nên mỗi khách luôn dùng cùng một thiết bị. missing là tên một trường
        (device_id, ip_address, geo_city) cố ý để trống."""
        # Thiết bị và IP tính từ mã khách: một khách luôn dùng một thiết bị.
        origin = {"device_id": f"DEV-{customer_id:07d}",
                  "ip_address": f"14.{customer_id % 250}.{customer_id // 250 % 250}.10",
                  "geo_city": city}
        # Dùng cho bất thường MISSING_VALUE: cố ý xóa trắng một trường.
        if missing:
            origin[missing] = None
        # Thêm một dòng vào payments.payment_orders.
        self.conn.execute(
            """INSERT INTO payments.payment_orders
                   (payment_id, event_time, channel, purpose, status, failure_reason,
                    from_account_id, to_account_id, card_id, merchant_id, loan_id,
                    counterparty_bank, counterparty_name, mcc, amount, device_id, ip_address,
                    geo_city, description)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (payment_id, when, channel, purpose, "FAILED" if reason else "SUCCESS", reason,
             from_account, to_account, card_id, merchant, loan_id, bank, counterparty, mcc,
             amount, origin["device_id"], origin["ip_address"],
             origin["geo_city"], f"{channel.lower().replace('_', ' ')} {payment_id[-6:]}"))

    def lock(self, account_id: int) -> tuple[float, str]:
        """Khóa dòng tài khoản (FOR UPDATE) đến hết transaction; trả về (số dư, trạng thái).

        Khóa trước khi kiểm tra số dư để hai giao dịch cùng lúc không cùng tiêu một khoản tiền."""
        # FOR UPDATE: khóa dòng này tới khi transaction kết thúc.
        balance, status = self.one(
            "SELECT balance, status FROM core.accounts WHERE account_id = %s FOR UPDATE",
            (account_id,))
        return balance, status

    # ---------- payments ----------

    def draft(self, account: tuple, channel: str) -> dict | None:
        """Dựng một lệnh bình thường của account (account_id, customer_id, segment, home_city).

        Trả về None nếu lệnh vô nghĩa (chuyển tiền cho chính mình)."""
        # Tách thông tin của tài khoản đã bốc được.
        account_id, customer_id, segment, home_city = account
        # monthly_income() (trong seed.py) cho biết lương tháng của khách này.
        income = monthly_income(customer_id, segment)
        # Tờ lệnh là một dict. Số tiền: lương thì đúng bằng lương tháng; chi tiêu thì quanh
        # lương / 25, đa số khoản nhỏ, thỉnh thoảng một khoản lớn. money() làm tròn nghìn.
        order = {
            "account_id": account_id, "customer_id": customer_id, "channel": channel,
            "amount": money(income) if channel == "SALARY" else money(
                income / 25 * random.lognormvariate(0, 0.9)),
            "city": home_city, "to_account": None, "bank": None, "counterparty": None,
            "merchant": None, "mcc": None,
        }
        # Điền thêm phần riêng của từng kênh. Chuyển nội bộ: chọn người nhận.
        if channel == "INTERNAL_TRANSFER":
            order["to_account"] = random.choice(self.pool)[0]
            if order["to_account"] == account_id:
                return None
        # Liên ngân hàng và lương: đối tác ở ngân hàng khác.
        elif channel in ("INTERBANK_247", "SALARY"):
            order["bank"] = random.choice(BANKS)
            order["counterparty"] = self.fake.company() if channel == "SALARY" else self.fake.name()
        # Quét mã, quẹt thẻ, hóa đơn: chọn cửa hàng.
        elif channel in ("QR", "CARD_POS", "CARD_ECOM", "BILL_PAY"):
            order["merchant"], order["mcc"], merchant_city = random.choice(self.merchants)
            if channel == "CARD_POS" and random.random() < 0.05:
                order["city"] = merchant_city
        return order

    def send(self, order: dict, anomaly: str | None = None, event_time: datetime | None = None,
             missing: str | None = None) -> str | None:
        """Gửi một lệnh: kiểm tra thẻ, trạng thái, số dư rồi ghi trong MỘT transaction.

        Luôn ghi lệnh vào payments.payment_orders (thành công hoặc thất bại kèm lý do); thành
        công thì ghi thêm bút toán và đổi số dư. anomaly là nhãn ghi vào sim.ground_truth.
        event_time khác giờ hiện tại khi lệnh đến muộn, còn sổ cái luôn ghi theo giờ hiện tại.
        Trả về payment_id, hoặc None nếu không tạo được lệnh (khách không có thẻ)."""
        # Lấy thông tin từ tờ lệnh và tạo mã lệnh mới.
        account_id, channel, amount = order["account_id"], order["channel"], order["amount"]
        to_account = order["to_account"]
        payment_id, posted = f"PAY-{uuid.uuid4().hex}", now()
        card_id = None

        # Từ đây: hoặc ghi được TẤT CẢ, hoặc không ghi gì.
        with self.conn.transaction():
            # Lock in id order so that two transfers cannot deadlock.
            # Bước 1: gọi lock() giữ chỗ tài khoản gửi (và nhận), đồng thời đọc số dư, trạng thái.
            # Giữ chỗ để không lệnh nào khác tiêu cùng số tiền đó.
            locked = {i: self.lock(i) for i in sorted({account_id, to_account or account_id})}
            balance, status = locked[account_id]
            reason = None
            # Bước 2: kênh dùng thẻ thì tìm thẻ. Không có thẻ thì bỏ lệnh.
            if channel in ("CARD_POS", "CARD_ECOM", "ATM"):
                card = self.one(
                    """SELECT card_id, status FROM core.cards WHERE account_id = %s
                        ORDER BY (status = 'ACTIVE') DESC, card_id LIMIT 1""", (account_id,))
                if card is None:
                    return None                 # this customer has no card
                card_id = card[0]
                if card[1] != "ACTIVE":
                    reason = "CARD_BLOCKED" if card[1] == "BLOCKED" else "CARD_EXPIRED"
            # Bước 3: xét từ chối. reason = None nghĩa là được; có chữ nghĩa là thất bại.
            # Thứ tự xét: tài khoản khóa, người nhận khóa, thiếu tiền, lỗi mạng (0,5%).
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
            # Bước 4: xác định bên gửi, bên nhận (lương là tiền từ ngoài đi vào).
            from_account, receiver = ((None, account_id) if channel == "SALARY"
                                      else (account_id, to_account))
            # Bước 5: gọi record_order() ghi tờ lệnh. Thất bại CŨNG ghi.
            self.record_order(payment_id, event_time or posted, channel, reason, amount,
                              order["customer_id"], order["city"], from_account, receiver,
                              card_id, order["bank"], order["counterparty"], order["merchant"],
                              order["mcc"], purpose=PURPOSE[channel], missing=missing)
            # SALARY is money coming in: only the receiver's ledger row is written.
            # Bước 6: chỉ khi thành công, gọi post() để đổi số dư và ghi sổ cái.
            if reason is None:
                if channel == "SALARY":
                    self.post(account_id, "CREDIT", "SALARY", amount, posted, payment_id)
                else:
                    kind = {"ATM": "WITHDRAWAL", "INTERNAL_TRANSFER": "TRANSFER",
                            "INTERBANK_247": "TRANSFER"}.get(channel, "PAYMENT")
                    self.post(account_id, "DEBIT", kind, amount, posted, payment_id)
                    # Chuyển nội bộ thì gọi post() lần nữa để cộng tiền cho người nhận.
                    if to_account:
                        self.post(to_account, "CREDIT", "TRANSFER", amount, posted, payment_id)
            # Bước 7: nếu đây là lệnh bất thường cố ý thì ghi đáp án vào sim.ground_truth.
            if anomaly:
                self.conn.execute(
                    "INSERT INTO sim.ground_truth (payment_id, anomaly_type) VALUES (%s, %s)",
                    (payment_id, anomaly))
        self.stats["payment_failed" if reason else "payment_ok"] += 1
        return payment_id

    def payment(self) -> None:
        """Tạo một lệnh thanh toán ngẫu nhiên, bình thường."""
        if not self.pool:
            return
        # Bước 1: bốc một tài khoản, ai chăm giao dịch dễ trúng hơn.
        account = random.choices(self.pool, self.weights)[0]
        # Bước 2: bốc kênh (QR, ATM...) theo tỷ lệ trong CHANNELS, rồi gọi draft() để
        # ĐIỀN TỜ LỆNH: số tiền bao nhiêu, trả cho ai. Chưa ghi gì vào database.
        order = self.draft(account, random.choices(list(CHANNELS), list(CHANNELS.values()))[0])
        # Bước 3: gọi send() để XỬ LÝ tờ lệnh: kiểm tra, ghi database, chuyển tiền.
        if order:
            self.send(order)

    # ---------- anomalies ----------

    def pick_account(self, needs_card: bool = False) -> tuple | None:
        """Chọn một tài khoản còn tiền để lệnh bất thường có cơ hội thành công."""
        # Điều kiện thêm khi cần khách có thẻ.
        card = """AND EXISTS (SELECT 1 FROM core.cards k
                               WHERE k.account_id = a.account_id AND k.status = 'ACTIVE')"""
        # Bốc ngẫu nhiên một tài khoản còn ít nhất 5 triệu.
        return self.one(
            f"""SELECT a.account_id, a.customer_id, c.segment, p.home_city
                  FROM core.accounts a
                  JOIN core.customers c USING (customer_id)
                  JOIN sim.customer_profile p USING (customer_id)
                 WHERE a.status = 'ACTIVE' AND c.status = 'ACTIVE' AND a.balance >= 5000000
                   {card if needs_card else ""}
                 ORDER BY random() LIMIT 1""")

    def anomaly(self, kind: str | None = None) -> None:
        """Sinh một tình huống bất thường và ghi đáp án vào sim.ground_truth.

        Chỉ lệnh bất thường được gắn nhãn: với DUPLICATE là bản lặp, với IMPOSSIBLE_TRAVEL là
        lệnh ở thành phố xa, với RAPID_FIRE là mọi lệnh trong chùm."""
        # Bước 1: bốc một trong 6 loại.
        kind = kind or random.choice(ANOMALIES)
        # Bước 2: gọi pick_account() chọn nạn nhân.
        account = self.pick_account(needs_card=kind == "IMPOSSIBLE_TRAVEL")
        if account is None:
            return
        _, customer_id, segment, home_city = account
        usual = monthly_income(customer_id, segment) / 25
        # Bước 3: gọi draft() điền một tờ lệnh BÌNH THƯỜNG.
        channel = {"LARGE_AMOUNT": "INTERBANK_247",
                   "IMPOSSIBLE_TRAVEL": "CARD_POS"}.get(kind, "QR")
        order = self.draft(account, channel)

        # Bước 4: sửa tờ lệnh cho khác thường, rồi gọi send() như mọi lệnh.
        if kind == "LARGE_AMOUNT":
            # Số tiền gấp 10-50 lần thói quen.
            order["amount"] = money(usual * random.uniform(10, 50))
            self.send(order, kind)
        elif kind == "RAPID_FIRE":
            # Gửi liền 5-10 lệnh nhỏ.
            for _ in range(random.randint(5, 10)):
                order = self.draft(account, channel)
                order["amount"] = money(usual * random.uniform(0.05, 0.3))
                self.send(order, kind)
        # Quẹt ở nơi ở (không gắn nhãn), rồi quẹt ở miền khác (gắn nhãn).
        elif kind == "IMPOSSIBLE_TRAVEL":
            regions = dict(CITIES)
            order["city"] = home_city
            self.send(order)
            order = self.draft(account, channel)
            order["city"] = random.choice(
                [city for city, region in CITIES if region != regions[home_city]])
            self.send(order, kind)
        # Gửi một tờ lệnh hai lần; lần thứ hai gắn nhãn.
        elif kind == "DUPLICATE":
            self.send(order)
            self.send(order, kind)
        # Bỏ trống một trường.
        elif kind == "MISSING_VALUE":
            self.send(order, kind, missing=random.choice(["device_id", "ip_address", "geo_city"]))
        # Giờ xảy ra lùi về 2-72 giờ trước.
        elif kind == "LATE_ARRIVING":
            self.send(order, kind, event_time=now() - timedelta(hours=random.uniform(2, 72)))
        self.stats[f"anomaly_{kind.lower()}"] += 1

    # ---------- customers, accounts, cards ----------

    def new_customer(self) -> None:
        """Thêm một khách mới kèm tài khoản, thẻ ghi nợ, địa chỉ và khoản nộp tiền đầu tiên."""
        # Bước 1: bốc chi nhánh, phân khúc, bịa địa chỉ (thư viện Faker).
        branch_id, city = random.choice(self.branches)
        segment = random.choices(SEGMENTS, SEGMENT_WEIGHTS)[0]
        address, when = self.fake.street_address(), now()
        with self.conn.transaction():
            # Bước 2: tạo khách.
            customer_id = self.one(
                """INSERT INTO core.customers
                       (name, dob, phone, address, city, segment, status)
                   VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE') RETURNING customer_id""",
                (self.fake.name(), self.fake.date_of_birth(minimum_age=18, maximum_age=75),
                 f"09{random.randrange(10**8):08d}", address, city, segment))[0]
            # Bước 3: tạo mức hoạt động (cho simulator) và dòng lịch sử địa chỉ đầu tiên.
            self.conn.execute(
                "INSERT INTO sim.customer_profile VALUES (%s, %s, FALSE, %s)",
                (customer_id, round(random.betavariate(2, 2), 3), city))
            self.conn.execute(
                """INSERT INTO core.customer_address_history
                       (customer_id, address, city, valid_from) VALUES (%s, %s, %s, %s)""",
                (customer_id, address, city, when))
            # Bước 4: mở tài khoản, rồi phát thẻ ghi nợ.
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
            # Bước 5: gọi post() cho khách nộp tiền lần đầu.
            self.post(account_id, "CREDIT", "CASH_DEPOSIT",
                      money(MONTHLY_INCOME[segment] * random.uniform(0.5, 2)), when)
        self.stats["new_customer"] += 1

    def change_profile(self) -> None:
        """Một khách ngẫu nhiên đổi segment, hoặc đổi địa chỉ (đóng dòng lịch sử cũ, mở dòng mới)."""
        # Bốc một khách đang hoạt động.
        row = self.one("""SELECT customer_id FROM core.customers WHERE status = 'ACTIVE'
                           ORDER BY random() LIMIT 1""")
        if row is None:
            return
        customer_id, when = row[0], now()
        with self.conn.transaction():
            # 50% đổi phân khúc.
            if random.random() < 0.5:
                self.conn.execute("UPDATE core.customers SET segment = %s WHERE customer_id = %s",
                                  (random.choices(SEGMENTS, SEGMENT_WEIGHTS)[0], customer_id))
            else:
                # 50% chuyển nhà: sửa khách, đóng dòng địa chỉ cũ, thêm dòng mới.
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
        # 60% đụng vào thẻ: khóa một thẻ đang mở, hoặc mở một thẻ đang khóa.
        if random.random() < 0.6:
            self.conn.execute(
                """UPDATE core.cards SET status = CASE status WHEN 'ACTIVE' THEN 'BLOCKED'
                                                             ELSE 'ACTIVE' END
                    WHERE card_id = (SELECT c.card_id FROM core.cards c
                                       JOIN core.accounts a USING (account_id)
                                      WHERE c.status <> 'EXPIRED' AND a.status = 'ACTIVE'
                                        AND (c.status = 'BLOCKED') = %s
                                      ORDER BY random() LIMIT 1)""", (random.random() < 0.5,))
        # 40% làm tương tự với tài khoản.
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
            # Bước 1: tìm một tài khoản phụ, không vướng vay hay tiết kiệm.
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
            # Bước 2: còn tiền thì gọi post() rút sạch.
            if balance > 0:
                self.post(account_id, "DEBIT", "WITHDRAWAL", balance, now())
            # Bước 3: đóng tài khoản và khóa thẻ của nó.
            self.conn.execute("UPDATE core.accounts SET status = 'CLOSED' WHERE account_id = %s",
                              (account_id,))
            self.conn.execute(
                """UPDATE core.cards SET status = 'BLOCKED'
                    WHERE account_id = %s AND status = 'ACTIVE'""", (account_id,))
        self.stats["close_account"] += 1

    def delete_card(self) -> None:
        """Xóa hẳn một thẻ đã khóa và chưa từng dùng (hiếm).

        Có mục đích để sau này CDC có sự kiện DELETE để bắt."""
        # Xóa một thẻ đang khóa mà chưa từng dùng.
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
            # Người đang rời bỏ: giảm thêm 2% mức hoạt động.
            self.conn.execute(
                """UPDATE sim.customer_profile SET activity_level = activity_level * 0.98
                    WHERE churning""")
            # Chọn thêm một người mới bắt đầu rời bỏ: giảm ngay một nửa.
            self.conn.execute(
                """UPDATE sim.customer_profile SET churning = TRUE,
                          activity_level = activity_level * 0.5
                    WHERE customer_id = (SELECT customer_id FROM sim.customer_profile
                                          WHERE NOT churning ORDER BY random() LIMIT 1)""")
        self.stats["start_churn"] += 1

    # ---------- loans and deposits ----------

    def pick_borrower(self) -> tuple | None:
        """Chọn ngẫu nhiên một tài khoản đang hoạt động để vay hoặc gửi tiết kiệm."""
        # Bốc một tài khoản và phân khúc của chủ nó.
        return self.one(
            """SELECT a.account_id, c.segment
                 FROM core.accounts a JOIN core.customers c USING (customer_id)
                WHERE a.status = 'ACTIVE' AND c.status = 'ACTIVE'
                ORDER BY random() LIMIT 1""")

    def new_loan(self) -> None:
        """Mở khoản vay mới: ghi khoản vay, giải ngân vào tài khoản, đặt kỳ trả nợ đầu tiên."""
        # Bước 1: gọi pick_borrower() chọn người vay.
        row = self.pick_borrower()
        if row is None:
            return
        account_id, segment = row
        # Bước 2: quyết định kỳ hạn, lãi suất, số tiền (3-12 tháng lương của phân khúc).
        when, term = now(), random.choice([12, 24, 36, 60])
        rate = bank_loan_rate(when, term)    # bám theo biểu lãi suất của API
        principal = money(MONTHLY_INCOME[segment] * random.uniform(3, 12))
        with self.conn.transaction():
            # Bước 3: tạo khoản vay.
            loan_id = self.one(
                """INSERT INTO core.loans
                       (account_id, principal, interest_rate, term_months,
                        outstanding, status, disbursed_at)
                   VALUES (%s, %s, %s, %s, %s, 'ACTIVE', %s) RETURNING loan_id""",
                (account_id, principal, rate, term, principal, when))[0]
            # Bước 4: gọi post() chuyển tiền giải ngân vào tài khoản.
            self.lock(account_id)
            self.post(account_id, "CREDIT", "LOAN_DISBURSEMENT", principal, when, loan_id=loan_id)
            # Bước 5: gọi schedule() đặt hẹn trả kỳ đầu sau 1 tháng.
            self.schedule(loan_id, add_months(when, 1), principal, rate, term)
        self.stats["new_loan"] += 1

    def schedule(self, loan_id: int, due: datetime, principal: float, rate: float,
                 term: int) -> None:
        """Thêm một kỳ trả nợ vào lịch (số tiền theo công thức trả đều hằng tháng)."""
        # Tính tiền trả góp đều mỗi tháng.
        monthly = float(rate) / 12
        amount = money(float(principal) * monthly / (1 - (1 + monthly) ** -term))
        # Ghi một kỳ CHƯA trả vào loan_payment_history.
        self.conn.execute(
            """INSERT INTO core.loan_payment_history (loan_id, due_date, amount_due)
               VALUES (%s, %s, %s)""", (loan_id, due.date(), amount))

    def new_deposit(self) -> None:
        """Mở khoản tiền gửi: khách nộp tiền mặt vào rồi chuyển vào sổ tiết kiệm có kỳ hạn."""
        # Gọi pick_borrower() chọn người gửi.
        row = self.pick_borrower()
        if row is None:
            return
        account_id, segment = row
        when, term = now(), random.choice([1, 3, 6, 12])
        amount = money(MONTHLY_INCOME[segment] * random.uniform(1, 6))
        with self.conn.transaction():
            self.lock(account_id)
            # Bước 1: gọi post() cho khách nộp tiền mặt vào tài khoản.
            self.post(account_id, "CREDIT", "CASH_DEPOSIT", amount, when)
            # Bước 2: tạo sổ tiết kiệm.
            deposit_id = self.one(
                """INSERT INTO core.deposits
                       (account_id, amount, interest_rate, term_months,
                        open_date, maturity_date, status)
                   VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE') RETURNING deposit_id""",
                (account_id, amount, bank_deposit_rate(when, term), term,
                 when.date(), add_months(when, term).date()))[0]
            # Bước 3: gọi post() chuyển tiền từ tài khoản sang sổ.
            self.post(account_id, "DEBIT", "DEPOSIT_OPEN", amount, when, deposit_id=deposit_id)
        self.stats["new_deposit"] += 1

    def daily_jobs(self) -> None:
        """Các việc theo ngày: thu nợ đến hạn, trả tiền gửi đáo hạn, đánh dấu khách ngừng hoạt động.

        Chạy lặp lại nhiều lần vẫn an toàn vì mỗi việc chỉ xử lý những gì đang đến hạn."""
        # Gọi để ngân hàng thu các kỳ nợ đến hạn.
        self.collect_installments()
        # Gọi để trả gốc và lãi các sổ tiết kiệm đáo hạn.
        self.pay_out_deposits()
        # Khách đang rời bỏ mà 30 ngày không giao dịch thì chuyển thành INACTIVE.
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
        # Bước 1: tìm các khoản vay có kỳ gần nhất đã đến hạn.
        due = self.query(
            """SELECT l.loan_id, h.repayment_id, h.amount_due, h.amount_paid
                 FROM core.loans l
                 JOIN LATERAL (SELECT * FROM core.loan_payment_history x
                                WHERE x.loan_id = l.loan_id
                                ORDER BY due_date DESC LIMIT 1) h ON TRUE
                WHERE l.status <> 'CLOSED' AND h.due_date <= current_date""")
        # Bước 2: xử lý từng khoản.
        for loan_id, repayment_id, amount_due, amount_paid in due:
            with self.conn.transaction():
                # Đọc thông tin khoản vay và đếm đã có mấy kỳ.
                account_id, outstanding, rate, term, principal, disbursed, status = self.one(
                    """SELECT account_id, outstanding, interest_rate, term_months, principal,
                              disbursed_at, status
                         FROM core.loans WHERE loan_id = %s FOR UPDATE""", (loan_id,))
                number = self.one(
                    "SELECT count(*) FROM core.loan_payment_history WHERE loan_id = %s",
                    (loan_id,))[0]
                # A borrower who is already overdue has stopped paying.
                # Khoản đang bình thường và kỳ này chưa trả thì thử trích tiền.
                if status == "ACTIVE" and amount_paid == 0:
                    balance, account_status = self.lock(account_id)
                    # Kỳ cuối thu hết dư nợ cộng lãi; kỳ khác thu đúng số đã hẹn.
                    interest = int(outstanding * rate / 12)
                    amount = int(outstanding) + interest if number >= term else int(amount_due)
                    # About 1% of installments are missed even though the money is there.
                    if account_status == "ACTIVE" and balance >= amount and random.random() > 0.01:
                        # Ngân hàng tự trích nợ: ghi thẳng sổ cái, không có payment_id.
                        # Đủ tiền: gọi settle_installment() ghi nhận đã trả.
                        outstanding, status = self.settle_installment(
                            loan_id, repayment_id, account_id, outstanding, interest, amount)
                        self.stats["repayment"] += 1
                    # Không đủ tiền, tài khoản khóa, hoặc xui (1%): quá hạn.
                    else:
                        status = "OVERDUE"
                        self.stats["overdue"] += 1
                    self.conn.execute(
                        "UPDATE core.loans SET outstanding = %s, status = %s WHERE loan_id = %s",
                        (outstanding, status, loan_id))
                # Bước 3: chưa hết nợ thì gọi schedule() hẹn kỳ tiếp theo.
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
        # Việc 1: gọi post() trừ tiền trong tài khoản.
        transaction_id = self.post(account_id, "DEBIT", "LOAN_REPAYMENT", amount, now(),
                                   payment_id=payment_id, loan_id=loan_id)
        # Việc 2: đánh dấu kỳ này đã trả, nối với dòng sổ cái vừa ghi.
        self.conn.execute(
            """UPDATE core.loan_payment_history
                  SET paid_date = current_date, amount_due = %s, amount_paid = %s,
                      transaction_id = %s
                WHERE repayment_id = %s""", (amount, amount, transaction_id, repayment_id))
        # Việc 3: dư nợ chỉ giảm phần gốc (số trả trừ lãi).
        outstanding -= max(min(amount - interest, outstanding), 0)
        return outstanding, "CLOSED" if outstanding == 0 else "ACTIVE"

    def repay_loan(self) -> None:
        """Khách chủ động trả kỳ nợ sắp đến hạn (trong 10 ngày tới) qua kênh thanh toán.

        Khác với việc ngân hàng tự trích nợ: ở đây có một lệnh trong payments.payment_orders
        (purpose = LOAN_REPAYMENT, kèm loan_id). Thành công thì ghi sổ cái kèm payment_id và
        trả kỳ đó, rồi đặt kỳ kế tiếp. Thiếu tiền hoặc tài khoản bị khóa thì chỉ ghi lệnh
        thất bại, kỳ nợ giữ nguyên để lần trích tự động xử lý."""
        # Bước 1: tìm một kỳ sắp đến hạn trong 10 ngày.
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
        # Bước 2: tạo mã lệnh, chọn kênh khách dùng để trả.
        payment_id, when = f"PAY-{uuid.uuid4().hex}", now()
        channel = random.choices(list(REPAY_CHANNELS), list(REPAY_CHANNELS.values()))[0]
        with self.conn.transaction():
            # Bước 3: đọc khoản vay, chủ vay, số kỳ đã có.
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
            # Bước 4: gọi lock() rồi xét có trả được không.
            balance, account_status = self.lock(account_id)
            reason = None
            if account_status != "ACTIVE":
                reason = "ACCOUNT_BLOCKED"
            elif balance < amount:
                reason = "INSUFFICIENT_FUNDS"
            # Bước 5: gọi record_order() ghi tờ lệnh, kể cả thất bại.
            self.record_order(payment_id, when, channel, reason, amount, customer_id, city,
                              account_id, purpose="LOAN_REPAYMENT", loan_id=loan_id)
            if reason is None:
                # Bước 6: thành công thì gọi settle_installment() ghi nhận đã trả.
                outstanding, status = self.settle_installment(
                    loan_id, repayment_id, account_id, outstanding, interest, amount, payment_id)
                self.conn.execute(
                    "UPDATE core.loans SET outstanding = %s, status = %s WHERE loan_id = %s",
                    (outstanding, status, loan_id))
                # Bước 7: còn nợ thì gọi schedule() hẹn kỳ tiếp.
                if status != "CLOSED" and number < term:
                    self.schedule(loan_id, add_months(disbursed, number + 1),
                                  principal, rate, term)
        self.stats["repay_loan_failed" if reason else "repay_loan_ok"] += 1

    def pay_out_deposits(self) -> None:
        """Trả gốc và lãi cho các khoản tiền gửi đã đến ngày đáo hạn rồi đóng khoản đó."""
        # Tìm các sổ đã đến ngày đáo hạn.
        matured = self.query(
            """SELECT deposit_id, account_id, amount, interest_rate, term_months
                 FROM core.deposits WHERE status = 'ACTIVE' AND maturity_date <= current_date""")
        for deposit_id, account_id, amount, rate, term in matured:
            with self.conn.transaction():
                self.lock(account_id)
                # Gọi post() trả gốc cộng lãi vào tài khoản.
                self.post(account_id, "CREDIT", "DEPOSIT_PAYOUT",
                          int(amount) + int(amount * rate * term / 12), now(),
                          deposit_id=deposit_id)
                # Đánh dấu sổ đã tất toán.
                self.conn.execute(
                    "UPDATE core.deposits SET status = 'MATURED' WHERE deposit_id = %s",
                    (deposit_id,))
            self.stats["deposit_payout"] += 1


def run(bank: Bank, tps: float, speed: float, duration: float | None) -> None:
    """Vòng lặp chính: đến lúc nào thì gọi sự kiện tương ứng của Bank.

    Mỗi loại sự kiện có nhịp riêng, khoảng cách giữa hai lần là ngẫu nhiên nên
    dữ liệu không đều tăm tắp. Ngoài ra: việc theo ngày và làm mới danh sách
    tài khoản mỗi phút, in thống kê mỗi 10 giây. Nhận Ctrl+C để dừng êm."""
    # ---- PHẦN 1: chuẩn bị để dừng êm khi bấm Ctrl+C ----
    stop = False

    def request_stop(*_: object) -> None:
        """Nhận Ctrl+C hoặc SIGTERM: chỉ bật cờ dừng, sự kiện đang làm dở vẫn xong trọn vẹn."""
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    # event name -> events per second
    # ---- PHẦN 2: lập lịch ----
    # rates: mỗi việc xảy ra bao nhiêu lần MỘT GIÂY.
    #   "payment" lấy từ --tps; các việc còn lại lấy từ PER_MINUTE, nhân --speed, chia 60.
    rates = {"payment": tps, **{name: n * speed / 60 for name, n in PER_MINUTE.items()}}
    started = time.monotonic()
    # schedule: giờ hẹn kế tiếp của từng việc, ví dụ {"payment": 12.3, "new_loan": 250.0}.
    # expovariate = khoảng chờ ngẫu nhiên, lúc ngắn lúc dài quanh mức trung bình.
    schedule = {name: started + random.expovariate(rate) for name, rate in rates.items() if rate > 0}
    next_daily, next_refresh, next_report = started, started + 60, started + 10

    # ---- PHẦN 3: vòng lặp. Mỗi vòng xem việc nào đã đến giờ thì làm ----
    while not stop and (duration is None or time.monotonic() - started < duration):
        clock = time.monotonic()
        if clock >= next_daily:
            # Mỗi phút gọi daily_jobs() để NGÂN HÀNG làm phần việc của mình:
            # thu nợ đến hạn, trả sổ tiết kiệm đáo hạn, đánh dấu khách đã ngừng giao dịch.
            bank.daily_jobs()
            next_daily = clock + 60
        if clock >= next_refresh:
            # Mỗi phút gọi refresh_pool() để đọc lại danh sách tài khoản, vì trong phút vừa qua
            # có thể có khách mới, tài khoản vừa bị khóa, khách vừa giảm hoạt động.
            bank.refresh_pool()
            next_refresh = clock + 60
        if clock >= next_report:
            # Mỗi 10 giây in bảng đếm đã làm được bao nhiêu việc.
            print(dict(sorted(bank.stats.items())), flush=True)
            next_report = clock + 10
        # Duyệt từng việc trong lịch.
        for name, at in schedule.items():
            if clock >= at:
                # DÒNG QUAN TRỌNG NHẤT. getattr(bank, name)() = "gọi hàm của bank có tên là name".
                # name là gì thì gọi hàm đó:
                #
                #   name              gọi hàm                    để làm gì
                #   payment           bank.payment()             một khách trả tiền / chuyển tiền / rút tiền
                #   new_customer      bank.new_customer()        có khách mới đến mở tài khoản
                #   change_profile    bank.change_profile()      khách đổi địa chỉ hoặc đổi phân khúc
                #   toggle_block      bank.toggle_block()        khóa hoặc mở khóa thẻ, tài khoản
                #   close_account     bank.close_account()       khách đóng bớt một tài khoản
                #   delete_card       bank.delete_card()         xóa hẳn một thẻ bỏ đi
                #   start_churn       bank.start_churn()         một khách bắt đầu rời bỏ dần
                #   new_loan          bank.new_loan()            khách vay tiền
                #   new_deposit       bank.new_deposit()         khách gửi tiết kiệm
                #   repay_loan        bank.repay_loan()          khách tự trả một kỳ nợ
                #   anomaly           bank.anomaly()             cố tình tạo giao dịch bất thường
                getattr(bank, name)()
                # Never queue up a backlog after a slow step.
                # Làm xong thì hẹn giờ lần sau cho việc đó.
                schedule[name] = max(at, clock - 1) + random.expovariate(rates[name])
        # Ngủ đến giờ hẹn gần nhất (tối đa 0,5 giây) để không chạy vòng lặp vô ích.
        time.sleep(max(0.0, min(min(schedule.values(), default=clock + 0.5) - time.monotonic(), 0.5)))

    print("stopped:", dict(sorted(bank.stats.items())))


def main() -> None:
    """Đọc tham số, kết nối database, giữ khóa chạy một bản duy nhất rồi chạy vòng lặp."""
    # Bước 1: đọc tham số dòng lệnh (--tps, --speed, --duration).
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tps", type=float, default=2, help="payments per second")
    parser.add_argument("--speed", type=float, default=1, help="multiplier for the rarer events")
    parser.add_argument("--duration", type=float, help="stop after this many seconds")
    args = parser.parse_args()

    # Bước 2: lấy địa chỉ database từ biến môi trường.
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        parser.error("set the DATABASE_URL environment variable")

    # Bước 3: kết nối, và xí chỗ để không ai chạy bản thứ hai cùng lúc.
    with psycopg.connect(dsn, autocommit=True) as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
            raise SystemExit("another db_writer is already running")
        # Bước 4: tạo "ngân hàng". Lệnh này chạy Bank.__init__, tức là đọc sẵn cửa hàng,
        # chi nhánh và danh sách tài khoản vào bộ nhớ.
        bank = Bank(conn)
        if not bank.branches:
            raise SystemExit("the database is empty: run seed.py first")
        # Bước 5: mở cửa. Từ đây chương trình nằm trong run() cho tới khi dừng.
        run(bank, args.tps, args.speed, args.duration)


if __name__ == "__main__":
    main()
