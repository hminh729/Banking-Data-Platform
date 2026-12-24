# Banking Data Platform

Cấu trúc dự án và các quy tắc cần giữ:

@ARCHITECTURE.md

Khi cấu trúc dự án thay đổi, cập nhật file trên.

## Quy trình làm task

Áp dụng cho mọi yêu cầu làm thay đổi code, cấu hình, schema hoặc hạ tầng. Câu hỏi, giải thích và việc chỉ đọc thì trả lời luôn.

### 1. Lên plan

Đọc mục **Tiến độ** trong `ROADMAP.md`, phần của giai đoạn liên quan và code cần sửa. Chưa tạo hay sửa file nào. Đưa plan gồm:

- **Mục tiêu:** làm gì, thuộc giai đoạn và Deliverable nào.
- **Các bước:** file sẽ tạo hoặc sửa, theo thứ tự.
- **Kiểm tra:** lệnh hoặc cách chứng minh chạy đúng.
- **Rủi ro và câu hỏi:** điểm cần người dùng quyết định, việc có thể mất dữ liệu.

### 2. Chờ duyệt

Kết thúc lượt bằng câu hỏi duyệt plan. Chỉ code khi người dùng đồng ý rõ ràng. Người dùng góp ý thì sửa plan và hỏi lại.

Đang code mà phải làm khác plan đáng kể (thêm thư viện, đổi schema, đổi kiến trúc, mở rộng phạm vi) thì dừng lại và xin duyệt tiếp.

### 3. Code và kiểm tra

Làm đúng phạm vi đã duyệt, rồi chạy phần **Kiểm tra** trong plan. Lỗi hoặc bỏ qua bước nào thì nói rõ.

### 4. Đánh dấu vào roadmap

Cập nhật mục **Tiến độ** trong `ROADMAP.md` theo **Quy tắc đánh dấu**, rồi báo lại đã làm gì và còn thiếu gì. Task chưa xong cũng ghi đúng hiện trạng. Commit và push chỉ khi người dùng yêu cầu.
