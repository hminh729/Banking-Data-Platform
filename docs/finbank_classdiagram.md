# FinBank – Class diagram

Khớp với class diagram `finbank` trong Visual Paradigm (riêng `meta` chưa có trong đó). Chi tiết khóa và giá trị cho phép: xem [`docs/erd.md`](erd.md).
Mọi bảng `core.*` có thêm `created_at`, `updated_at` (lược bỏ cho gọn).

Đường nối `A "m1" --> "m2" B`: `m1` là số bản ghi của A ứng với một bản ghi của B, `m2` là số bản ghi của B ứng với một bản ghi của A.

```mermaid
classDiagram
    direction LR

    namespace core {
        class branches {
            +int branch_id
            +text branch_name
            +text city
            +text region
        }
        class customers {
            +bigint customer_id
            +text name
            +date dob
            +text phone
            +text address
            +text city
            +text segment
            +text status
        }
        class customer_address_history {
            +bigint history_id
            +bigint customer_id
            +text address
            +text city
            +timestamptz valid_from
            +timestamptz valid_to
        }
        class accounts {
            +bigint account_id
            +bigint customer_id
            +int branch_id
            +text type
            +char currency
            +numeric balance
            +text status
            +timestamptz opened_at
        }
        class cards {
            +bigint card_id
            +bigint account_id
            +text card_type
            +text status
            +date expiry_date
        }
        class transactions {
            +bigint transaction_id
            +bigint account_id
            +text payment_id
            +bigint loan_id
            +bigint deposit_id
            +text direction
            +text type
            +numeric amount
            +numeric balance_after
            +timestamptz txn_time
        }
        class loans {
            +bigint loan_id
            +bigint account_id
            +numeric principal
            +numeric interest_rate
            +int term_months
            +numeric outstanding
            +text status
            +timestamptz disbursed_at
        }
        class loan_payment_history {
            +bigint repayment_id
            +bigint loan_id
            +bigint transaction_id
            +date due_date
            +date paid_date
            +numeric amount_due
            +numeric amount_paid
        }
        class deposits {
            +bigint deposit_id
            +bigint account_id
            +numeric amount
            +numeric interest_rate
            +int term_months
            +date open_date
            +date maturity_date
            +text status
        }
    }

    namespace payments {
        class payment_orders {
            +bigint seq
            +text payment_id
            +timestamptz event_time
            +text channel
            +text purpose
            +text status
            +text failure_reason
            +bigint from_account_id
            +bigint to_account_id
            +bigint card_id
            +bigint loan_id
            +text counterparty_bank
            +text counterparty_name
            +text merchant_id
            +char mcc
            +numeric amount
            +char currency
            +numeric fx_rate
            +numeric fee
            +text device_id
            +inet ip_address
            +text geo_city
            +text description
        }
        class merchants {
            +text merchant_id
            +text name
            +char mcc
            +text city
        }
    }

    namespace sim {
        class ground_truth {
            +bigint ground_truth_id
            +text payment_id
            +text anomaly_type
        }
        class export_state {
            +bigint batch_id
            +bigint from_seq
            +bigint to_seq
            +text file_name
            +boolean done
        }
        class customer_profile {
            +bigint customer_id
            +numeric activity_level
            +boolean churning
            +text home_city
        }
    }

    namespace meta {
        class runs {
            +uuid run_id
            +text dataset
            +text status
            +timestamptz started_at
            +timestamptz finished_at
            +text error
        }
        class files {
            +bigint file_id
            +uuid run_id
            +text dataset
            +text path
            +bigint row_count
            +bigint byte_size
            +char sha256
            +timestamptz created_at
            +timestamptz verified_at
            +jsonb verified_upto
            +date data_date
        }
        class checkpoints {
            +text dataset
            +jsonb value
            +uuid run_id
            +timestamptz updated_at
        }
    }

    files "0..*" --> "1" runs
    checkpoints "0..*" --> "1" runs
    accounts "1..*" --> "1" branches
    accounts "0..*" --> "1" customers
    customers "1" --> "0..*" customer_address_history
    accounts "1" --> "0..*" cards
    accounts "1" --> "0..*" transactions
    loans "0..*" --> "1" accounts
    accounts "1" --> "0..*" deposits
    loan_payment_history "0..*" --> "1" loans
    customer_profile "0..1" --> "1" customers
    payment_orders "0..*" --> "0..1" merchants
    payment_orders "0..*" --> "0..1" accounts
    payment_orders "0..*" --> "0..1" cards
    payment_orders "0..1" --> "0..2" transactions
    ground_truth "0..*" --> "1" payment_orders
    export_state "0..1" --> "0..*" payment_orders
    payment_orders "0..*" --> "0..1" loans
    transactions "0..*" --> "0..1" loans
    transactions "0..*" --> "0..1" deposits
    loan_payment_history "0..1" --> "0..1" transactions
```
