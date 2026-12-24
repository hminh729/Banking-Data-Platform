# ERD – FinBank source database

Nguồn tham chiếu: `source_system/postgres/migrations/sql/0001_initial_schema.sql`.
Khi schema đổi (migration mới), cập nhật lại file này.
Mô tả từng cột: [`data_dictionary.md`](data_dictionary.md).

Có 3 schema nghiệp vụ và simulator, cùng schema `meta` của ingestion (không nối với ba schema kia, mô tả ở [`data_dictionary.md`](data_dictionary.md)):

| Schema | Vai trò | Ingest |
|---|---|---|
| `core` | core banking: khách hàng, tài khoản, thẻ, sổ cái, khoản vay, tiền gửi | có |
| `payments` | hệ thống thanh toán: lệnh thanh toán, cửa hàng. Nguồn của file CSV | có |
| `sim` | trạng thái nội bộ của simulator | không |

Quy ước:
- Mermaid không cho dấu chấm trong tên bảng nên `payments.payment_orders` được viết là `payments_payment_orders`, tương tự với `sim_*`.
- Mọi bảng `core.*` có thêm `created_at`, `updated_at` (trigger `core.set_updated_at`), lược bỏ ở sơ đồ cho gọn.
- Tiền là `numeric(18,2)` (VND), lãi suất là số thập phân theo năm (`0.095` = 9,5%).
- Đầu `o|` / `o{` là phía tùy chọn (0..1 / 0..*), `||` là đúng 1, `|{` là 1..*.

## Sơ đồ

```mermaid
erDiagram
    branches ||--|{ accounts : "branch_id"
    customers ||--o{ accounts : "customer_id"
    customers ||--o{ customer_address_history : "customer_id"
    customers ||--o| sim_customer_profile : "customer_id"
    accounts ||--o{ cards : "account_id"
    accounts ||--o{ transactions : "account_id"
    accounts ||--o{ loans : "account_id"
    accounts ||--o{ deposits : "account_id"
    loans ||--o{ loan_payment_history : "loan_id"
    transactions |o--o| loan_payment_history : "transaction_id"
    loans |o--o{ transactions : "loan_id"
    deposits |o--o{ transactions : "deposit_id"
    payments_payment_orders |o--o{ transactions : "payment_id (0..2 dòng sổ cái)"
    accounts |o--o{ payments_payment_orders : "from_account_id"
    accounts |o--o{ payments_payment_orders : "to_account_id"
    cards |o--o{ payments_payment_orders : "card_id"
    payments_merchants |o--o{ payments_payment_orders : "merchant_id"
    loans |o--o{ payments_payment_orders : "loan_id"
    sim_export_state |o--o{ payments_payment_orders : "batch_id"
    payments_payment_orders ||--o{ sim_ground_truth : "payment_id"

    branches {
        int branch_id PK
        text branch_name UK
        text city
        text region "NORTH | CENTRAL | SOUTH"
    }
    customers {
        bigint customer_id PK
        text name
        date dob
        text phone
        text address
        text city
        text segment "MASS | AFFLUENT | VIP | SME"
        text status "ACTIVE | INACTIVE | CLOSED"
    }
    customer_address_history {
        bigint history_id PK
        bigint customer_id FK
        text address
        text city
        timestamptz valid_from
        timestamptz valid_to "NULL = địa chỉ hiện tại"
    }
    accounts {
        bigint account_id PK
        bigint customer_id FK
        int branch_id FK
        text type "CURRENT | SAVINGS"
        char currency "VND"
        numeric balance "balance >= 0; CLOSED thì = 0"
        text status "ACTIVE | BLOCKED | CLOSED"
        timestamptz opened_at
    }
    cards {
        bigint card_id PK
        bigint account_id FK
        text card_type "DEBIT | CREDIT | PREPAID"
        text status "ACTIVE | BLOCKED | EXPIRED"
        date expiry_date
    }
    transactions {
        bigint transaction_id PK
        bigint account_id FK
        text payment_id FK "NULL nếu là nghiệp vụ nội bộ"
        bigint loan_id FK "NULL nếu không liên quan khoản vay"
        bigint deposit_id FK "NULL nếu không liên quan tiền gửi"
        text direction "DEBIT | CREDIT"
        text type "TRANSFER | PAYMENT | SALARY | WITHDRAWAL | LOAN_REPAYMENT ..."
        numeric amount "> 0"
        numeric balance_after ">= 0"
        timestamptz txn_time
    }
    loans {
        bigint loan_id PK
        bigint account_id FK
        numeric principal
        numeric interest_rate
        int term_months
        numeric outstanding
        text status "ACTIVE | OVERDUE | CLOSED"
        timestamptz disbursed_at
    }
    loan_payment_history {
        bigint repayment_id PK
        bigint loan_id FK "UK cùng due_date"
        bigint transaction_id FK "NULL cho đến khi trả"
        date due_date
        date paid_date "NULL = chưa trả"
        numeric amount_due
        numeric amount_paid
    }
    deposits {
        bigint deposit_id PK
        bigint account_id FK
        numeric amount
        numeric interest_rate
        int term_months
        date open_date
        date maturity_date
        text status "ACTIVE | MATURED | WITHDRAWN_EARLY"
    }
    payments_merchants {
        text merchant_id PK
        text name
        char mcc
        text city
    }
    payments_payment_orders {
        text payment_id PK
        bigint seq UK "mốc để xuất CSV"
        timestamptz event_time
        text channel "QR | CARD_POS | CARD_ECOM | ATM | SALARY ..."
        text purpose "LOAN_REPAYMENT | BILL | TRANSFER | SALARY | PURCHASE"
        text status "SUCCESS | FAILED | PENDING | REVERSED"
        text failure_reason
        bigint from_account_id FK
        bigint to_account_id FK
        bigint card_id FK
        text merchant_id FK
        bigint loan_id FK
        bigint batch_id FK
        text counterparty_bank
        text counterparty_name
        char mcc
        numeric amount "> 0"
        char currency
        numeric fx_rate
        numeric fee
        text device_id
        inet ip_address
        text geo_city
        text description
    }
    sim_customer_profile {
        bigint customer_id PK, FK
        numeric activity_level "0..1"
        boolean churning
        text home_city
    }
    sim_export_state {
        bigint batch_id PK
        bigint from_seq "seq đầu của lô"
        bigint to_seq "seq cuối của lô"
        text file_name UK
        boolean done
    }
    sim_ground_truth {
        bigint ground_truth_id PK
        text payment_id FK "UK cùng anomaly_type"
        text anomaly_type "LARGE_AMOUNT | DUPLICATE | LATE_ARRIVING ..."
    }
```

## Ghi chú thiết kế

- **`transactions` là sổ cái theo tài khoản.** Một thanh toán thành công sinh 1–2 dòng (DEBIT bên gửi, CREDIT bên nhận). Nghiệp vụ nội bộ (giải ngân, trích nợ tự động, tất toán) ghi thẳng, `payment_id` là NULL. `UNIQUE (payment_id, direction)` chống ghi trùng.
- **`payment_orders` ghi mọi lệnh, kể cả thất bại.** Lệnh thất bại không có dòng nào trong `transactions`.
- **`loan_id` / `deposit_id` trong `transactions`** chỉ được có một (CHECK), dùng để truy vết dòng tiền của một khoản vay hay một sổ tiết kiệm.
- **`sim_export_state` – `payments_payment_orders`:** mỗi lô CSV (`batch_id`) phủ dải `seq` từ `from_seq` đến `to_seq`. Cột `batch_id` của lệnh được gán khi lô đó được xuất.
- **Chi nhánh và khách hàng chỉ nối vào `accounts`.** Thẻ, khoản vay, tiền gửi thuộc về khách và chi nhánh qua tài khoản.
