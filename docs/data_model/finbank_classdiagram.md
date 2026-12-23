# FinBank – Class diagram (chỉ thực thể, không quan hệ)

Nguồn: `source_system/postgres/migrations/sql/0001_initial_schema.sql`.
Mọi bảng `core.*` có thêm `created_at`, `updated_at` (lược bỏ cho gọn).

```mermaid
classDiagram
    direction LR

    namespace core {
        class branches {
            +int branch_id PK
            +text branch_name UK
            +text city
            +text region
        }
        class customers {
            +bigint customer_id PK
            +text name
            +date dob
            +text phone
            +text address
            +text city
            +text segment
            +text status
            +int branch_id FK
        }
        class customer_address_history {
            +bigint history_id PK
            +bigint customer_id FK
            +text address
            +text city
            +timestamptz valid_from
            +timestamptz valid_to
        }
        class accounts {
            +bigint account_id PK
            +bigint customer_id FK
            +int branch_id FK
            +text type
            +char currency
            +numeric balance
            +text status
            +timestamptz opened_at
        }
        class cards {
            +bigint card_id PK
            +bigint customer_id FK
            +bigint account_id FK
            +text card_type
            +text status
            +date expiry_date
        }
        class transactions {
            +bigint transaction_id PK
            +bigint account_id FK
            +text payment_id
            +text direction
            +text type
            +numeric amount
            +numeric balance_after
            +timestamptz txn_time
        }
        class loans {
            +bigint loan_id PK
            +bigint customer_id FK
            +bigint account_id FK
            +int branch_id FK
            +numeric principal
            +numeric interest_rate
            +int term_months
            +numeric outstanding
            +text status
            +timestamptz disbursed_at
        }
        class loan_payment_history {
            +bigint repayment_id PK
            +bigint loan_id FK
            +date due_date
            +date paid_date
            +numeric amount_due
            +numeric amount_paid
        }
        class deposits {
            +bigint deposit_id PK
            +bigint customer_id FK
            +bigint account_id FK
            +int branch_id FK
            +numeric amount
            +numeric interest_rate
            +int term_months
            +date open_date
            +date maturity_date
            +text status
        }
    }

    namespace sim {
        class merchants {
            +text merchant_id PK
            +text name
            +char mcc
            +text city
        }
        class customer_profile {
            +bigint customer_id PK
            +numeric activity_level
            +boolean churning
            +text home_city
        }
        class payment_orders {
            +bigint seq PK
            +text payment_id UK
            +timestamptz event_time
            +text channel
            +text status
            +text failure_reason
            +bigint from_account_id
            +bigint to_account_id
            +bigint card_id
            +text counterparty_bank
            +text counterparty_name
            +text merchant_id FK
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
        class export_state {
            +bigint batch_id PK
            +bigint from_seq
            +bigint to_seq
            +text file_name UK
            +boolean done
        }
        class ground_truth {
            +bigint ground_truth_id PK
            +text payment_id
            +text anomaly_type
        }
    }
```
