-- meta: trạng thái của ingestion (đã lấy đến đâu, đã tạo file nào). Không được ingest.

CREATE SCHEMA meta;

-- Mỗi lần chạy một bộ dữ liệu.
CREATE TABLE meta.runs (
    run_id      UUID PRIMARY KEY,
    dataset     TEXT NOT NULL,             -- dạng <nguồn>.<tên>, ví dụ postgres.transactions
    status      TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED')),
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    error       TEXT
);

-- Catalog file thô. Chỉ file có trong bảng này mới được coi là dữ liệu hợp lệ.
CREATE TABLE meta.files (
    file_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id      UUID NOT NULL REFERENCES meta.runs,
    dataset     TEXT NOT NULL,
    path        TEXT NOT NULL UNIQUE,      -- đường dẫn tính từ STORAGE_URI
    row_count   BIGINT NOT NULL CHECK (row_count >= 0),
    byte_size   BIGINT NOT NULL CHECK (byte_size >= 0),
    sha256      CHAR(64) NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Mốc đã lấy đến đâu. Nội dung value tùy phương pháp (watermark, cursor, ngày...).
CREATE TABLE meta.checkpoints (
    dataset     TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    run_id      UUID NOT NULL REFERENCES meta.runs,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
