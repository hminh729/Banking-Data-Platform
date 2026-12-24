"""Seed the FinBank source database with consistent historical data.

    docker compose down -v
    docker compose up -d --wait
    uv run --env-file .env alembic upgrade head
    uv run --env-file .env python source_system/data_generator/seed.py --customers 1000

Usage:
    export DATABASE_URL=postgresql://user:password@localhost:5432/finbank
    uv run python source_system/data_generator/seed.py --customers 1000     # small run for checking
    uv run python source_system/data_generator/seed.py --customers 100000   # full size, about 200k accounts

Rules kept by construction:
  * every account balance equals sum(CREDIT) - sum(DEBIT) of its transactions;
  * balances never go negative;
  * loan outstanding equals principal minus the principal part actually repaid;
  * every loan and deposit movement carries its loan_id / deposit_id, and a paid installment
    points to the ledger row that paid it.

Everything runs in one database transaction: it either loads fully or not at all.
"""

from __future__ import annotations

import argparse
import calendar
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from faker import Faker

# Lãi suất thị trường nằm cùng chỗ với API (external_apis/rates.py) để dữ liệu ngân hàng bám theo
# đúng biểu lãi suất mà API /interest-rates công bố.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "external_apis"))
from rates import deposit_rate, loan_rate, month_index  # noqa: E402

NOW = datetime.now(timezone.utc)

CITIES = [
    ("Ha Noi", "NORTH"), ("Hai Phong", "NORTH"), ("Quang Ninh", "NORTH"),
    ("Da Nang", "CENTRAL"), ("Hue", "CENTRAL"), ("Nha Trang", "CENTRAL"),
    ("Ho Chi Minh", "SOUTH"), ("Can Tho", "SOUTH"), ("Binh Duong", "SOUTH"),
]
SEGMENTS = ["MASS", "AFFLUENT", "VIP", "SME"]
SEGMENT_WEIGHTS = [75, 18, 4, 3]
MONTHLY_INCOME = {"MASS": 12e6, "AFFLUENT": 45e6, "VIP": 180e6, "SME": 300e6}
MCCS = ["5411", "5812", "5814", "5541", "5912", "5311", "4900", "7832"]

# Status mix. Accounts with a loan or a running deposit are never closed or blocked.
CUSTOMER_CLOSE_RATE = 0.03    # the customer leaves and every account is closed
SECONDARY_CLOSE_RATE = 0.04   # only one extra account is closed
ACCOUNT_BLOCK_RATE = 0.025
CARD_BLOCK_RATE = 0.03
DELINQUENT_LOAN_RATE = 0.07   # borrower stops paying at some point
INACTIVE_AFTER = timedelta(days=30)   # churning customer with no activity for this long
ACTIVITY_TYPES = {"SALARY", "PAYMENT", "TRANSFER", "WITHDRAWAL"}

# Listed in foreign key order: loans and deposits before the ledger, the ledger before the
# installments that point to it.
COLUMNS = {
    "customers": "customer_id name dob phone address city segment status created_at updated_at",
    "customer_address_history": "customer_id address city valid_from created_at updated_at",
    "accounts": "account_id customer_id branch_id type currency balance status opened_at created_at updated_at",
    "cards": "card_id account_id card_type status expiry_date created_at updated_at",
    "loans": "loan_id account_id principal interest_rate term_months "
             "outstanding status disbursed_at created_at updated_at",
    "deposits": "deposit_id account_id amount interest_rate term_months "
                "open_date maturity_date status created_at updated_at",
    "transactions": "transaction_id account_id loan_id deposit_id direction type amount "
                    "balance_after txn_time created_at updated_at",
    "loan_payment_history": "loan_id transaction_id due_date paid_date amount_due amount_paid "
                            "created_at updated_at",
}


def add_months(value: datetime, months: int) -> datetime:
    index = value.month - 1 + months
    year, month = value.year + index // 12, index % 12 + 1
    return value.replace(year=year, month=month,
                         day=min(value.day, calendar.monthrange(year, month)[1]))


def random_time(start: datetime, end: datetime) -> datetime:
    return start + timedelta(seconds=random.uniform(0, max((end - start).total_seconds(), 1)))


def bank_loan_rate(when: datetime, term: int) -> float:
    """Lãi suất cho vay của ngân hàng: mức thị trường của tháng đó, cộng biên theo từng khách."""
    return round(loan_rate(month_index(when.year, when.month), term)
                 + random.uniform(-0.005, 0.02), 4)


def bank_deposit_rate(when: datetime, term: int) -> float:
    """Lãi suất tiền gửi của ngân hàng: mức thị trường của tháng đó, cộng chênh lệch nhỏ."""
    return round(deposit_rate(month_index(when.year, when.month), term)
                 + random.uniform(-0.002, 0.006), 4)


def money(value: float) -> int:
    """Round to 1,000 VND."""
    return max(int(round(value / 1000.0)) * 1000, 1000)


def copy_rows(cur: psycopg.Cursor, table: str, rows: list[tuple]) -> None:
    columns = ", ".join(COLUMNS[table].split())
    with cur.copy(f"COPY core.{table} ({columns}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)


def monthly_income(customer_id: int, segment: str) -> float:
    """Thu nhập tháng của một khách, suy ra từ mã khách.

    seed.py và db_writer.py cùng dùng hàm này nên lương không đổi mức khi chuyển từ
    lịch sử sang dữ liệu mới."""
    return MONTHLY_INCOME[segment] * random.Random(customer_id).lognormvariate(0, 0.3)


class Seeder:
    def __init__(self, months: int, spend_per_month: int, fake: Faker) -> None:
        self.start = add_months(NOW, -months)
        self.spend_per_month = spend_per_month
        self.fake = fake
        self.next_id = {"account": 1, "card": 1, "loan": 1, "deposit": 1, "transaction": 1}
        self.rows: dict[str, list] = {table: [] for table in COLUMNS}
        self.profiles: list[tuple] = []

    def take_id(self, kind: str) -> int:
        value = self.next_id[kind]
        self.next_id[kind] += 1
        return value

    def add_customer(self, customer_id: int, branches: list[tuple]) -> None:
        branch_id, city = random.choice(branches)
        segment = random.choices(SEGMENTS, SEGMENT_WEIGHTS)[0]
        joined = random_time(NOW - timedelta(days=5 * 365), NOW - timedelta(days=30))
        address = self.fake.street_address()
        churning = random.random() < 0.08
        activity = random.betavariate(2, 2)

        accounts = []
        for index in range(random.choices([1, 2, 3, 4], [35, 40, 18, 7])[0]):
            opened = joined if index == 0 else random_time(joined, NOW)
            accounts.append({
                "id": self.take_id("account"), "balance": 0, "opened": opened,
                "type": "CURRENT" if index == 0 else random.choice(["CURRENT", "SAVINGS"]),
                "last": opened, "status": "ACTIVE", "end": None, "last_activity": None,
            })
        main = accounts[0]
        history_start = max(self.start, main["opened"])

        events: list[tuple] = []
        loans = self.plan_loan(main, segment, history_start, events)
        deposit_maturity = self.plan_deposit(main, segment, history_start, events)
        closed_at = self.decide_fates(accounts, history_start, bool(loans), deposit_maturity)
        churning = churning or closed_at is not None

        if random.random() < 0.85:
            self.add_card(main, "DEBIT")
        if segment != "MASS" and random.random() < 0.5:
            self.add_card(main, "CREDIT")

        events += self.cash_events(
            customer_id, accounts, segment, activity, churning, history_start, closed_at)

        # Apply everything in time order so that running balances are correct.
        events.sort(key=lambda event: event[0])
        for when, _, account, action in events:
            action(when, account)

        status, changed = "ACTIVE", joined
        if closed_at is not None:
            status, changed = "CLOSED", closed_at
        elif churning:
            last = max((a["last_activity"] for a in accounts if a["last_activity"]), default=joined)
            if NOW - last >= INACTIVE_AFTER:
                status, changed = "INACTIVE", last + INACTIVE_AFTER

        self.rows["customers"].append((
            customer_id, self.fake.name(),
            self.fake.date_of_birth(minimum_age=18, maximum_age=75),
            f"09{random.randrange(10**8):08d}", address, city, segment, status,
            joined, changed))
        self.rows["customer_address_history"].append(
            (customer_id, address, city, joined, joined, joined))
        self.profiles.append((customer_id, round(activity, 3), churning, city))

        for account in accounts:
            self.rows["accounts"].append((
                account["id"], customer_id, branch_id, account["type"], "VND",
                account["balance"], account["status"], account["opened"],
                account["opened"], account["end"] or account["last"]))
        for loan in loans:
            self.finish_loan(loan)

    def decide_fates(self, accounts: list[dict], history_start: datetime, has_loan: bool,
                     deposit_maturity: datetime | None) -> datetime | None:
        """Pick which accounts get closed or blocked, and when.

        Returns the closing time if the whole customer leaves, otherwise None.
        """
        main = accounts[0]
        latest = NOW - timedelta(days=1)
        main_busy = has_loan or (deposit_maturity is not None and deposit_maturity > NOW)

        def earliest(account: dict) -> datetime:
            value = max(account["opened"], history_start) + timedelta(days=30)
            if account is main and deposit_maturity is not None:
                value = max(value, deposit_maturity + timedelta(days=1))
            return value

        if not main_busy and random.random() < CUSTOMER_CLOSE_RATE:
            lower = max(earliest(account) for account in accounts)
            if lower < latest:
                closed_at = random_time(lower, latest)
                for account in accounts:
                    account["status"], account["end"] = "CLOSED", closed_at
                return closed_at

        for account in accounts:
            if account is main and main_busy:
                continue
            roll = random.random()
            if roll < ACCOUNT_BLOCK_RATE:
                status = "BLOCKED"
            elif account is not main and roll < ACCOUNT_BLOCK_RATE + SECONDARY_CLOSE_RATE:
                status = "CLOSED"
            else:
                continue
            if earliest(account) < latest:
                account["status"] = status
                account["end"] = random_time(earliest(account), latest)
        return None

    def add_card(self, account: dict, card_type: str) -> None:
        issued = account["opened"]
        expiry = add_months(issued, 60).date()
        status, changed = "ACTIVE", issued
        if expiry < NOW.date():
            status, changed = "EXPIRED", add_months(issued, 60)
        elif account["end"] is not None:
            status, changed = "BLOCKED", account["end"]
        elif random.random() < CARD_BLOCK_RATE:
            status, changed = "BLOCKED", random_time(issued, NOW)
        self.rows["cards"].append((
            self.take_id("card"), account["id"], card_type, status,
            expiry, issued, changed))

    def post(self, when: datetime, account: dict, direction: str, kind: str, amount: int,
             loan_id: int | None = None, deposit_id: int | None = None) -> int | None:
        """Write one ledger entry and return its transaction_id.

        Returns None if the account cannot afford it. payment_id stays NULL: seeded history
        is core banking data and never went through the payment system.
        """
        if direction == "DEBIT" and amount > account["balance"]:
            return None
        account["balance"] += amount if direction == "CREDIT" else -amount
        account["last"] = when
        if kind in ACTIVITY_TYPES:
            account["last_activity"] = when
        transaction_id = self.take_id("transaction")
        self.rows["transactions"].append(
            (transaction_id, account["id"], loan_id, deposit_id, direction, kind, amount,
             account["balance"], when, when, when))
        return transaction_id

    def entry(self, when: datetime, account: dict, direction: str, kind: str, amount: int,
              loan_id: int | None = None, deposit_id: int | None = None) -> tuple:
        return (when, random.random(), account,
                lambda t, a: self.post(t, a, direction, kind, amount, loan_id, deposit_id))

    def cash_events(self, customer_id: int, accounts: list[dict], segment: str, activity: float,
                    churning: bool, history_start: datetime,
                    closed_at: datetime | None) -> list[tuple]:
        income = monthly_income(customer_id, segment)
        events = [self.entry(a["opened"] if a["opened"] > self.start else history_start,
                             a, "CREDIT", "CASH_DEPOSIT", money(income * random.uniform(0.5, 2)))
                  for a in accounts]
        # Activity fades out over the four months before the customer leaves.
        churn_end = closed_at or NOW
        churn_start = churn_end - timedelta(days=120)
        month = history_start
        while month < NOW:
            next_month = add_months(month, 1)
            main = accounts[0]
            keep = 1.0
            if churning and month >= churn_start:
                keep = max(0.0, (churn_end - month).days / 120 - 0.25)

            payday = month + timedelta(days=random.uniform(1, 5))
            if payday < (main["end"] or NOW) and random.random() < keep:
                events.append(self.entry(payday, main, "CREDIT", "SALARY", money(income)))

            for _ in range(int(self.spend_per_month * (0.3 + 1.4 * activity) * keep)):
                account = random.choice(accounts)
                if account["opened"] >= next_month:    # not opened yet in this month
                    continue
                when = random_time(max(month, account["opened"]), next_month)
                if when >= (account["end"] or NOW) or when < account["opened"]:
                    continue
                kind = random.choices(["PAYMENT", "TRANSFER", "WITHDRAWAL"], [60, 25, 15])[0]
                amount = money(income / 25 * random.lognormvariate(0, 0.9))
                events.append(self.entry(when, account, "DEBIT", kind, amount))
            month = next_month

        # A closed account is emptied by a final withdrawal.
        def empty(when: datetime, account: dict) -> None:
            if account["balance"] > 0:
                self.post(when, account, "DEBIT", "WITHDRAWAL", account["balance"])

        events += [(a["end"], 2.0, a, empty) for a in accounts if a["status"] == "CLOSED"]
        return events

    def plan_loan(self, account: dict, segment: str,
                  history_start: datetime, events: list[tuple]) -> list[dict]:
        latest = NOW - timedelta(days=45)
        if history_start >= latest or random.random() >= 0.2:
            return []
        disbursed = random_time(history_start, latest)
        term = random.choice([12, 24, 36, 60])
        rate = bank_loan_rate(disbursed, term)
        principal = money(MONTHLY_INCOME[segment] * random.uniform(3, 12))
        monthly = rate / 12
        installment = money(principal * monthly / (1 - (1 + monthly) ** -term))
        loan = {
            "id": self.take_id("loan"), "account": account["id"],
            "principal": principal, "rate": rate, "term": term,
            "outstanding": principal, "disbursed": disbursed, "last": disbursed,
            "overdue": False,
        }
        events.append(self.entry(disbursed, account, "CREDIT", "LOAN_DISBURSEMENT", principal,
                                 loan_id=loan["id"]))
        stops_paying = (random_time(disbursed, NOW - timedelta(days=15))
                        if random.random() < DELINQUENT_LOAN_RATE else None)

        def repay(due: datetime, final: bool):
            def action(when: datetime, acc: dict) -> None:
                interest = int(loan["outstanding"] * monthly)
                payoff = loan["outstanding"] + interest
                # The last installment clears whatever rounding left over.
                amount = payoff if final else min(installment, payoff)
                if amount <= 0:
                    return
                skipped = stops_paying is not None and when >= stops_paying
                transaction_id = None
                if when <= NOW and not skipped:
                    transaction_id = self.post(when, acc, "DEBIT", "LOAN_REPAYMENT", amount,
                                               loan_id=loan["id"])
                paid = transaction_id is not None
                if paid:
                    loan["outstanding"] -= max(min(amount - interest, loan["outstanding"]), 0)
                    loan["last"] = when
                elif when <= NOW:
                    loan["overdue"] = True
                self.rows["loan_payment_history"].append((
                    loan["id"], transaction_id, due.date(), when.date() if paid else None,
                    amount, amount if paid else 0, when if paid else disbursed,
                    when if paid else disbursed))
            return action

        for number in range(1, term + 1):
            due = add_months(disbursed, number)
            events.append((due, 1.0, account, repay(due, number == term)))
            if due > NOW:        # keep exactly one upcoming, unpaid installment
                break
        return [loan]

    def finish_loan(self, loan: dict) -> None:
        status = "CLOSED" if loan["outstanding"] == 0 else "OVERDUE" if loan["overdue"] else "ACTIVE"
        self.rows["loans"].append((
            loan["id"], loan["account"], loan["principal"],
            loan["rate"], loan["term"], loan["outstanding"], status, loan["disbursed"],
            loan["disbursed"], loan["last"]))

    def plan_deposit(self, account: dict, segment: str,
                     history_start: datetime, events: list[tuple]) -> datetime | None:
        """Returns the maturity time of the planned deposit, if any."""
        if random.random() >= 0.25:
            return None
        opened = random_time(history_start, NOW - timedelta(days=1))
        term = random.choice([1, 3, 6, 12])
        rate = bank_deposit_rate(opened, term)
        amount = money(MONTHLY_INCOME[segment] * random.uniform(1, 6))
        maturity = add_months(opened, term)
        deposit_id = self.take_id("deposit")

        # The customer brings the money in just before opening the deposit.
        events.append((opened, -2.0, account,
                       lambda t, a: self.post(t, a, "CREDIT", "CASH_DEPOSIT", amount)))
        events.append((opened, -1.0, account,
                       lambda t, a: self.post(t, a, "DEBIT", "DEPOSIT_OPEN", amount,
                                              deposit_id=deposit_id)))
        matured = maturity <= NOW
        if matured:
            payout = amount + int(amount * rate * term / 12)
            events.append(self.entry(maturity, account, "CREDIT", "DEPOSIT_PAYOUT", payout,
                                     deposit_id=deposit_id))

        self.rows["deposits"].append((
            deposit_id, account["id"], amount, rate, term,
            opened.date(), maturity.date(), "MATURED" if matured else "ACTIVE",
            opened, maturity if matured else opened))
        return maturity

    def flush(self, cur: psycopg.Cursor) -> None:
        for table in COLUMNS:          # COLUMNS is listed in foreign key order
            copy_rows(cur, table, self.rows[table])
            self.rows[table].clear()
        with cur.copy("COPY sim.customer_profile "
                      "(customer_id, activity_level, churning, home_city) FROM STDIN") as copy:
            for row in self.profiles:
                copy.write_row(row)
        self.profiles.clear()


def seed_branches(cur: psycopg.Cursor, count: int) -> list[tuple]:
    branches = []
    for branch_id in range(1, count + 1):
        city, region = CITIES[(branch_id - 1) % len(CITIES)]
        cur.execute(
            "INSERT INTO core.branches (branch_id, branch_name, city, region) VALUES (%s, %s, %s, %s)",
            (branch_id, f"FinBank {city} {branch_id:02d}", city, region))
        branches.append((branch_id, city))
    return branches


def seed_merchants(cur: psycopg.Cursor, fake: Faker, count: int) -> None:
    cur.executemany(
        "INSERT INTO payments.merchants (merchant_id, name, mcc, city) VALUES (%s, %s, %s, %s)",
        [(f"M{number:05d}", fake.company(), random.choice(MCCS), random.choice(CITIES)[0])
         for number in range(1, count + 1)])


def reset_sequences(cur: psycopg.Cursor) -> None:
    """Explicit ids were inserted, so move each identity sequence past them."""
    for table, column in [("branches", "branch_id"), ("customers", "customer_id"),
                          ("accounts", "account_id"), ("cards", "card_id"),
                          ("loans", "loan_id"), ("deposits", "deposit_id"),
                          ("transactions", "transaction_id")]:
        cur.execute(
            f"SELECT setval(pg_get_serial_sequence('core.{table}', '{column}'), "
            f"COALESCE(MAX({column}), 0) + 1, false) FROM core.{table}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--customers", type=int, default=1000)
    parser.add_argument("--branches", type=int, default=50)
    parser.add_argument("--merchants", type=int, default=500)
    parser.add_argument("--months", type=int, default=12, help="length of the history")
    parser.add_argument("--spend-per-month", type=int, default=3,
                        help="average outgoing transactions per customer per month")
    parser.add_argument("--chunk", type=int, default=2000, help="customers per COPY batch")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        parser.error("set the DATABASE_URL environment variable")

    random.seed(args.seed)
    Faker.seed(args.seed)
    fake = Faker("vi_VN")

    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT EXISTS (SELECT 1 FROM core.branches)")
        if cur.fetchone()[0]:
            raise SystemExit("core.branches is not empty: seed only an empty database")

        branches = seed_branches(cur, args.branches)
        seed_merchants(cur, fake, args.merchants)
        seeder = Seeder(args.months, args.spend_per_month, fake)
        for customer_id in range(1, args.customers + 1):
            seeder.add_customer(customer_id, branches)
            if customer_id % args.chunk == 0:
                seeder.flush(cur)
                print(f"{customer_id}/{args.customers} customers")
        seeder.flush(cur)
        reset_sequences(cur)
    print("done")


if __name__ == "__main__":
    main()
