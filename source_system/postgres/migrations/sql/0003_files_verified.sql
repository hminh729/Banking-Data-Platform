-- Đánh dấu file đã đối chiếu, để verify lần sau chỉ tải file mới.

ALTER TABLE meta.files
    ADD COLUMN verified_at   TIMESTAMPTZ,   -- NULL = chưa đối chiếu
    ADD COLUMN verified_upto JSONB;         -- đã đối chiếu nguồn đến đâu: {"key": N} hoặc {"time": T}
