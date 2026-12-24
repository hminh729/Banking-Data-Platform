-- Ngày của dữ liệu trong file, với bộ dữ liệu chia thư mục theo ngày (transactions, API).

ALTER TABLE meta.files
    ADD COLUMN data_date DATE;     -- NULL = không chia theo ngày dữ liệu
