# Catalog dữ liệu thô

Mô tả các bộ dữ liệu trong `landing/`. Người phụ trách tất cả: `hminh` (ghi trong
`ingestion/config/*.toml`). Danh sách từng file: bảng `meta.files`. Ý nghĩa cột:
[`data_dictionary.md`](data_dictionary.md).

Đường dẫn: `landing/<nguồn>/<bộ>/dt=YYYY-MM-DD/<bộ>_<giờ UTC>_<mã chạy>_<phần>.<đuôi>`.

| Bộ dữ liệu | Một dòng hoặc một file là | Khóa | Cách lấy | `dt=` là | Định dạng |
|---|---|---|---|---|---|
| `postgres.transactions` | Một dòng sổ cái | `transaction_id` | cursor | ngày giao dịch | `.csv.gz` |
| `postgres.accounts` | Một tài khoản và số dư lúc lấy | `account_id` | watermark | ngày ingest | `.csv.gz` |
| `postgres.cards` | Một thẻ | `card_id` | watermark | ngày ingest | `.csv.gz` |
| `postgres.customers` | Một khách hàng | `customer_id` | watermark | ngày ingest | `.csv.gz` |
| `postgres.customer_address_history` | Một giai đoạn địa chỉ | `history_id` | watermark | ngày ingest | `.csv.gz` |
| `postgres.loans` | Một khoản vay | `loan_id` | watermark | ngày ingest | `.csv.gz` |
| `postgres.loan_payment_history` | Một kỳ trả nợ | `repayment_id` | watermark | ngày ingest | `.csv.gz` |
| `postgres.deposits` | Một khoản tiền gửi | `deposit_id` | watermark | ngày ingest | `.csv.gz` |
| `postgres.branches` | Một chi nhánh | `branch_id` | full | ngày ingest | `.csv.gz` |
| `postgres.merchants` | Một cửa hàng | `merchant_id` | full | ngày ingest | `.csv.gz` |
| `payments.payment_orders` | Một lệnh thanh toán, kể cả thất bại | `payment_id` | file mới | ngày ingest | `.csv` |
| `api.fx_rates` | Một file = tỷ giá lúc 00:00 UTC của một ngày | `as_of`, `currency` | theo ngày | ngày tỷ giá | `.json` |
| `api.interest_rates` | Một file = biểu lãi suất một tháng | `date`, `product`, `term_months` | theo tháng | ngày đầu tháng | `.json` |
| `api.macro_indicators` | Một file = chỉ số một tháng | `month` | theo tháng | ngày đầu tháng | `.json` |

## Quy tắc cho bên đọc

- Chỉ đọc file có trong `meta.files`. Thư mục `rejected/` chứa dòng hỏng, không phải dữ liệu.
- Một khóa có thể xuất hiện nhiều lần: lấy bản ở file có `file_id` lớn nhất.
- Bảng `full`: lấy file của lần chạy thành công mới nhất.
- Dòng bị xóa ở nguồn (thẻ) vẫn còn trong file cho đến khi có CDC.
- `customers` và `customer_address_history` chứa thông tin cá nhân (giả lập): họ tên, điện thoại, địa chỉ.
