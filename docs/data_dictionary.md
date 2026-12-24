# Data dictionary – FinBank source database

Nguồn tham chiếu: `source_system/postgres/migrations/sql/`. Sơ đồ quan hệ: [`erd.md`](erd.md).
Khi schema đổi (migration mới), cập nhật lại file này.

## Cách đọc

- **NULL:** `có` nghĩa là cột được để trống.
- **Khóa:** `PK` khóa chính, `FK → bảng` khóa ngoại, `UK` duy nhất.
- **Grain:** một dòng của bảng đại diện cho cái gì.
- Tiền là `numeric(18,2)`, đơn vị VND. Lãi suất là số thập phân theo năm (`0.0950` = 9,5%).
- Thời gian `timestamptz` lưu theo UTC.
- Mọi bảng `core.*` có hai cột sau, không lặp lại trong từng bảng:

| Cột | Kiểu | NULL | Ý nghĩa |
|---|---|---|---|
| `created_at` | timestamptz | không | Lúc tạo bản ghi (mặc định `now()`; dữ liệu seed ghi theo thời điểm nghiệp vụ) |
| `updated_at` | timestamptz | không | Lúc sửa gần nhất (trigger `core.set_updated_at` tự cập nhật khi UPDATE) |

## Schema `core`

### `core.branches`

Grain: một chi nhánh.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `branch_id` | integer | không | PK | Mã chi nhánh |
| `branch_name` | text | không | UK | Tên chi nhánh |
| `city` | text | không | | Tỉnh, thành đặt chi nhánh |
| `region` | text | không | | `NORTH`, `CENTRAL`, `SOUTH` |

### `core.customers`

Grain: một khách hàng, giữ trạng thái hiện tại.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `customer_id` | bigint | không | PK | Mã khách hàng |
| `name` | text | không | | Họ tên (dữ liệu giả) |
| `dob` | date | không | | Ngày sinh |
| `phone` | text | không | | Số điện thoại, không duy nhất |
| `address` | text | không | | Địa chỉ hiện tại |
| `city` | text | không | | Tỉnh, thành hiện tại |
| `segment` | text | không | | `MASS` phổ thông, `AFFLUENT` khá giả, `VIP`, `SME` doanh nghiệp nhỏ và vừa |
| `status` | text | không | | `ACTIVE`, `INACTIVE` ngừng giao dịch từ 30 ngày và đang rời bỏ, `CLOSED` đã đóng mọi tài khoản |

### `core.customer_address_history`

Grain: một khoảng thời gian khách ở một địa chỉ.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `history_id` | bigint | không | PK | |
| `customer_id` | bigint | không | FK → `customers` | |
| `address` | text | không | | Địa chỉ trong khoảng này |
| `city` | text | không | | Tỉnh, thành trong khoảng này |
| `valid_from` | timestamptz | không | | Bắt đầu hiệu lực |
| `valid_to` | timestamptz | có | | Hết hiệu lực, phải lớn hơn `valid_from`. NULL là địa chỉ hiện tại |

### `core.accounts`

Grain: một tài khoản. Thẻ, khoản vay, tiền gửi nối với khách và chi nhánh qua bảng này.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `account_id` | bigint | không | PK | |
| `customer_id` | bigint | không | FK → `customers` | Chủ tài khoản |
| `branch_id` | integer | không | FK → `branches` | Chi nhánh quản lý |
| `type` | text | không | | `CURRENT` thanh toán, `SAVINGS` tiết kiệm |
| `currency` | char(3) | không | | Mặc định `VND` |
| `balance` | numeric(18,2) | không | | Số dư hiện tại, ≥ 0, bằng tổng CREDIT trừ tổng DEBIT trong `transactions` |
| `status` | text | không | | `ACTIVE`, `BLOCKED` tạm khóa, `CLOSED` đã đóng (số dư bằng 0) |
| `opened_at` | timestamptz | không | | Ngày mở |

### `core.cards`

Grain: một thẻ.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `card_id` | bigint | không | PK | |
| `account_id` | bigint | không | FK → `accounts` | Tài khoản gắn thẻ |
| `card_type` | text | không | | `DEBIT`, `CREDIT`, `PREPAID` |
| `status` | text | không | | `ACTIVE`, `BLOCKED`, `EXPIRED` |
| `expiry_date` | date | không | | Ngày hết hạn (phát hành cộng 60 tháng) |

### `core.transactions`

Grain: một bút toán trên một tài khoản (sổ cái). Một thanh toán thành công sinh 1–2 dòng, lệnh thất bại không có dòng nào.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `transaction_id` | bigint | không | PK | |
| `account_id` | bigint | không | FK → `accounts` | Tài khoản bị ghi |
| `payment_id` | text | có | FK → `payment_orders`, UK cùng `direction` | Lệnh sinh ra bút toán. NULL với nghiệp vụ nội bộ và toàn bộ dữ liệu seed |
| `loan_id` | bigint | có | FK → `loans` | Khoản vay liên quan. Không đi cùng `deposit_id` |
| `deposit_id` | bigint | có | FK → `deposits` | Khoản tiền gửi liên quan |
| `direction` | text | không | | `DEBIT` tiền ra, `CREDIT` tiền vào |
| `type` | text | không | | `CASH_DEPOSIT` nộp tiền mặt, `WITHDRAWAL` rút, `TRANSFER` chuyển khoản, `PAYMENT` thanh toán, `SALARY` lương, `FEE` phí, `LOAN_DISBURSEMENT` giải ngân, `LOAN_REPAYMENT` trả nợ, `DEPOSIT_OPEN` mở sổ tiết kiệm, `DEPOSIT_PAYOUT` tất toán gốc và lãi |
| `amount` | numeric(18,2) | không | | Giá trị bút toán, luôn > 0; chiều tiền nằm ở `direction` |
| `balance_after` | numeric(18,2) | không | | Số dư tài khoản ngay sau bút toán, ≥ 0 |
| `txn_time` | timestamptz | không | | Thời điểm ghi sổ |

### `core.loans`

Grain: một khoản vay.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `loan_id` | bigint | không | PK | |
| `account_id` | bigint | không | FK → `accounts` | Tài khoản nhận giải ngân và trả nợ |
| `principal` | numeric(18,2) | không | | Gốc vay ban đầu, > 0 |
| `interest_rate` | numeric(6,4) | không | | Lãi suất năm, ≥ 0 |
| `term_months` | integer | không | | Kỳ hạn theo tháng, > 0 |
| `outstanding` | numeric(18,2) | không | | Dư nợ gốc còn lại, ≥ 0 |
| `status` | text | không | | `ACTIVE`, `OVERDUE` có kỳ quá hạn chưa trả, `CLOSED` đã trả hết |
| `disbursed_at` | timestamptz | không | | Ngày giải ngân |

### `core.loan_payment_history`

Grain: một kỳ trả nợ của một khoản vay. Kỳ kế tiếp được tạo dần, không sinh trước cả lịch.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `repayment_id` | bigint | không | PK | |
| `loan_id` | bigint | không | FK → `loans`, UK cùng `due_date` | |
| `transaction_id` | bigint | có | FK → `transactions` | Bút toán đã trả kỳ này. NULL khi chưa trả |
| `due_date` | date | không | | Ngày đến hạn |
| `paid_date` | date | có | | Ngày trả. NULL khi chưa trả |
| `amount_due` | numeric(18,2) | không | | Số phải trả (gốc và lãi), > 0 |
| `amount_paid` | numeric(18,2) | không | | Số đã trả, ≥ 0, mặc định 0 |

### `core.deposits`

Grain: một khoản tiền gửi có kỳ hạn.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `deposit_id` | bigint | không | PK | |
| `account_id` | bigint | không | FK → `accounts` | Tài khoản nguồn tiền và nhận tất toán |
| `amount` | numeric(18,2) | không | | Tiền gốc, > 0 |
| `interest_rate` | numeric(6,4) | không | | Lãi suất năm, ≥ 0 |
| `term_months` | integer | không | | Kỳ hạn theo tháng, > 0 |
| `open_date` | date | không | | Ngày gửi |
| `maturity_date` | date | không | | Ngày đáo hạn, sau `open_date` |
| `status` | text | không | | `ACTIVE`, `MATURED` đã đáo hạn và trả, `WITHDRAWN_EARLY` rút trước hạn (generator chưa sinh) |

## Schema `payments`

Không có `created_at`, `updated_at`.

### `payments.merchants`

Grain: một cửa hàng nhận thanh toán.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `merchant_id` | text | không | PK | Dạng `M00001` |
| `name` | text | không | | Tên cửa hàng |
| `mcc` | char(4) | không | | Mã ngành hàng (Merchant Category Code) |
| `city` | text | không | | Tỉnh, thành |

### `payments.payment_orders`

Grain: một lệnh thanh toán, kể cả thất bại. Chỉ `db_writer.py` sinh dữ liệu cho bảng này.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `payment_id` | text | không | PK | Dạng `PAY-<uuid>` |
| `seq` | bigint | không | UK | Số tăng dần, là mốc xuất CSV |
| `event_time` | timestamptz | không | | Thời điểm phát lệnh |
| `channel` | text | không | | `INTERNAL_TRANSFER`, `INTERBANK_247`, `QR`, `BILL_PAY`, `CARD_POS`, `CARD_ECOM`, `ATM`, `SALARY` |
| `purpose` | text | có | | `LOAN_REPAYMENT`, `BILL`, `TRANSFER`, `SALARY`, `PURCHASE`. NULL với `ATM` |
| `status` | text | không | | `SUCCESS`, `FAILED`, `PENDING`, `REVERSED` (generator mới sinh hai giá trị đầu) |
| `failure_reason` | text | có | | Lý do thất bại, ví dụ `INSUFFICIENT_FUNDS`, `ACCOUNT_BLOCKED`, `CARD_BLOCKED`, `CARD_EXPIRED`, `RECIPIENT_UNAVAILABLE`, `TIMEOUT` |
| `from_account_id` | bigint | có | FK → `accounts` | Bên gửi. NULL khi người gửi ở ngoài ngân hàng (lương) |
| `to_account_id` | bigint | có | FK → `accounts` | Bên nhận. NULL khi người nhận ở ngoài ngân hàng hoặc rút ATM |
| `card_id` | bigint | có | FK → `cards` | Thẻ đã dùng |
| `merchant_id` | text | có | FK → `merchants` | Cửa hàng nhận |
| `loan_id` | bigint | có | FK → `loans` | Có giá trị khi lệnh dùng để trả nợ |
| `batch_id` | bigint | có | FK → `sim.export_state` | Đợt CSV đã xuất lệnh này. NULL khi chưa xuất |
| `counterparty_bank` | text | có | | Ngân hàng đối tác |
| `counterparty_name` | text | có | | Tên người hoặc công ty đối tác |
| `mcc` | char(4) | có | | Ngành hàng tại thời điểm giao dịch |
| `amount` | numeric(18,2) | không | | > 0 |
| `currency` | char(3) | không | | Mặc định `VND` |
| `fx_rate` | numeric(18,6) | không | | Tỷ giá quy đổi, mặc định 1 |
| `fee` | numeric(18,2) | không | | Phí, mặc định 0 |
| `device_id` | text | có | | Thiết bị phát lệnh |
| `ip_address` | inet | có | | Địa chỉ IP |
| `geo_city` | text | có | | Tỉnh, thành nơi phát lệnh |
| `description` | text | có | | Nội dung |

## Schema `sim`

Trạng thái nội bộ của simulator, **không ingest**.

### `sim.customer_profile`

Grain: một khách hàng.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `customer_id` | bigint | không | PK, FK → `customers` | |
| `activity_level` | numeric(4,3) | không | | Mức hoạt động từ 0 đến 1 |
| `churning` | boolean | không | | Khách đang rời bỏ dần |
| `home_city` | text | không | | Nơi ở, dùng để sinh vị trí giao dịch |

### `sim.export_state`

Grain: một đợt xuất CSV.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `batch_id` | bigint | không | PK | |
| `from_seq` | bigint | không | | `seq` đầu của đợt |
| `to_seq` | bigint | không | | `seq` cuối của đợt, ≥ `from_seq` |
| `file_name` | text | không | UK | Tên file CSV |
| `done` | boolean | không | | Đã ghi file xong |

### `sim.ground_truth`

Grain: một nhãn bất thường của một lệnh thanh toán. `db_writer.py` ghi nhãn trong cùng transaction với lệnh.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `ground_truth_id` | bigint | không | PK | |
| `payment_id` | text | không | FK → `payment_orders`, UK cùng `anomaly_type` | |
| `anomaly_type` | text | không | | `LARGE_AMOUNT`, `RAPID_FIRE`, `IMPOSSIBLE_TRAVEL`, `DUPLICATE`, `MISSING_VALUE`, `LATE_ARRIVING` |

Cách `db_writer.py` sinh từng loại (mỗi lần chọn ngẫu nhiên một loại, khoảng 2 lần mỗi phút khi `--speed 1`, trên tài khoản còn ít nhất 5 triệu):

| Loại | Cách sinh | Lệnh được gắn nhãn |
|---|---|---|
| `LARGE_AMOUNT` | Chuyển liên ngân hàng, gấp 10–50 lần mức chi thường của khách (thu nhập tháng / 25). Không đủ số dư thì lệnh `FAILED` | lệnh đó |
| `RAPID_FIRE` | 5–10 lệnh QR số tiền nhỏ liên tiếp từ một tài khoản | cả chùm |
| `IMPOSSIBLE_TRAVEL` | Quẹt thẻ tại nơi ở, ngay sau đó quẹt ở thành phố thuộc miền khác | lệnh thứ hai |
| `DUPLICATE` | Hai lệnh QR giống nội dung, khác `payment_id` | lệnh thứ hai |
| `MISSING_VALUE` | Để trống một trong `device_id`, `ip_address`, `geo_city` | lệnh đó |
| `LATE_ARRIVING` | `event_time` lùi 2–72 giờ; sổ cái ghi theo giờ nhận | lệnh đó |

Lưu ý khi đánh giá bộ phát hiện: lệnh bình thường cũng có nhiễu, ví dụ khoảng 5% lệnh `CARD_POS` mang thành phố của cửa hàng thay vì nơi ở.

## Schema `meta`

Trạng thái của ingestion (`ingestion/`), **không ingest**. Migration `0002`.

### `meta.runs`

Grain: một lần chạy của một bộ dữ liệu.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `run_id` | uuid | không | PK | |
| `dataset` | text | không | | `<nguồn>.<tên>`, ví dụ `postgres.transactions` |
| `status` | text | không | | `RUNNING`, `SUCCESS`, `FAILED` |
| `started_at` | timestamptz | không | | |
| `finished_at` | timestamptz | có | | NULL khi đang chạy |
| `error` | text | có | | Lỗi của lần chạy `FAILED` |

### `meta.files`

Grain: một file thô đã lưu xong. Đây là catalog: file không có ở đây thì không được coi là dữ liệu.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `file_id` | bigint | không | PK | |
| `run_id` | uuid | không | FK → `runs` | |
| `dataset` | text | không | | |
| `path` | text | không | UK | Đường dẫn tính từ `STORAGE_URI` |
| `row_count` | bigint | không | | ≥ 0 |
| `byte_size` | bigint | không | | ≥ 0 |
| `sha256` | char(64) | không | | Mã kiểm tra nội dung file |
| `created_at` | timestamptz | không | | |
| `verified_at` | timestamptz | có | | Lúc file được `verify` đối chiếu khớp; NULL = chưa |
| `data_date` | date | có | | Ngày của dữ liệu trong file (`transactions`, API), trùng với `dt=`; NULL = `dt=` là ngày ingest |
| `verified_upto` | jsonb | có | | Đã đối chiếu nguồn đến đâu: `{"key": N}` (cursor) hoặc `{"time": T}` (watermark); bảng full để NULL |

### `meta.checkpoints`

Grain: một bộ dữ liệu.

| Cột | Kiểu | NULL | Khóa | Ý nghĩa và ràng buộc |
|---|---|---|---|---|
| `dataset` | text | không | PK | |
| `value` | jsonb | không | | Mốc đã lấy đến đâu, tùy phương pháp |
| `run_id` | uuid | không | FK → `runs` | Lần chạy dời mốc gần nhất |
| `updated_at` | timestamptz | không | | |
