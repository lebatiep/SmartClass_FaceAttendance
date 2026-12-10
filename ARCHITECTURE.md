# Thiết kế Cơ sở dữ liệu & Luồng Bảo mật eKYC Điểm danh

## 1. Sơ đồ Cơ sở dữ liệu (ERD)

Hệ thống hiện sử dụng **SQLite (chế độ WAL)** lưu trữ vector nhị phân `float32` chuẩn hóa L2 để bạn chạy ngay không cần cài đặt dịch vụ ngoài. Bên dưới là cấu trúc bảng kèm bản quy đổi tương đương sang **PostgreSQL + `pgvector`** khi triển khai quy mô toàn trường.

### Bảng `students` (Hồ sơ sinh viên & Khóa sinh trắc)
| Cột | Kiểu (SQLite / Postgres) | Mô tả |
| :--- | :--- | :--- |
| `student_id` | `TEXT PRIMARY KEY` | Mã số sinh viên (VD: `23BA14282`) |
| `full_name` | `TEXT NOT NULL` | Họ và tên sinh viên |
| `class_code` | `TEXT NOT NULL` | Mã lớp hành chính / học phần |
| `is_face_locked` | `INTEGER DEFAULT 0` | `1` = Đã khóa hồ sơ mặt đầu kỳ (chặn tự ý đổi mặt) |
| `enrolled_at` | `TEXT` | Thời điểm hoàn tất thu thập 3 góc mặt |

### Bảng `face_embeddings` (Vector khuôn mặt đa góc + Centroid)
| Cột | Kiểu (SQLite / Postgres) | Mô tả |
| :--- | :--- | :--- |
| `id` | `INTEGER PRIMARY KEY` | Khóa chính tự tăng |
| `student_id` | `TEXT REFERENCES students` | Khóa ngoại tới sinh viên |
| `pose_label` | `TEXT NOT NULL` | `center`, `left`, `right`, hoặc `centroid` |
| `embedding` | `BLOB` / `vector(128)` | Vector đặc trưng chuẩn hóa L2 (`SFace 128D` hoặc `ArcFace 512D`) |
| `quality_score` | `REAL` | Điểm chất lượng ảnh gốc (độ nét & độ sáng) |

### Bảng `attendance_sessions` (Phiên điểm danh trên máy trường)
| Cột | Kiểu | Mô tả |
| :--- | :--- | :--- |
| `session_id` | `TEXT PRIMARY KEY` | Mã phiên ngắn (VD: `CS401-A203`) |
| `course_name` | `TEXT NOT NULL` | Tên môn học |
| `room_name` | `TEXT NOT NULL` | Phòng học |
| `teacher_ip` | `TEXT NOT NULL` | IP mạng của máy giảng viên lúc mở phiên |
| `allowed_cidr` | `TEXT NOT NULL` | Dải IP Wi-Fi trường cho phép (VD: `115.78.12.0/24`) |
| `require_wifi_match` | `INTEGER DEFAULT 1` | Bật/tắt bắt buộc trùng mạng Wi-Fi trường |
| `totp_secret` | `TEXT NOT NULL` | Khóa bí mật HMAC sinh mã QR xoay vòng mỗi 10 giây |
| `is_active` | `INTEGER DEFAULT 1` | Trạng thái phiên (`1` = đang mở, `0` = đã đóng) |
| `created_at` | `TEXT NOT NULL` | Thời gian mở phiên |

### Bảng `attendance_records` (Nhật ký điểm danh & Điểm chống giả mạo)
| Cột | Kiểu | Mô tả |
| :--- | :--- | :--- |
| `id` | `INTEGER PRIMARY KEY` | Khóa chính |
| `session_id` | `TEXT REFERENCES attendance_sessions` | Phiên điểm danh |
| `student_id` | `TEXT REFERENCES students` | MSSV điểm danh |
| `client_ip` | `TEXT NOT NULL` | Địa chỉ IP thực tế của thiết bị sinh viên |
| `liveness_score` | `REAL NOT NULL` | Điểm chống giả mạo tổng hợp (`0.0 - 1.0`, yêu cầu `>= 0.78`) |
| `flash_score` | `REAL NOT NULL` | Điểm phản xạ ánh sáng màn hình Color Flash |
| `similarity_score` | `REAL NOT NULL` | Độ tương đồng Cosine với hồ sơ gốc (`SFace >= 0.38`) |
| `challenge_log` | `TEXT` | Chuỗi thử thách 3D đã vượt qua (VD: `BLINK+TURN_LEFT`) |
| `checked_in_at` | `TEXT NOT NULL` | Thời điểm ghi nhận (Unique theo `session_id, student_id`) |

---

## 2. Bản nâng cấp lên PostgreSQL + `pgvector` (Khi deploy cấp trường)

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE face_embeddings (
    id BIGSERIAL PRIMARY KEY,
    student_id VARCHAR(32) REFERENCES students(student_id) ON DELETE CASCADE,
    pose_label VARCHAR(16) NOT NULL,
    embedding vector(128) NOT NULL, -- Đổi thành vector(512) nếu dùng ArcFace r50
    quality_score FLOAT NOT NULL
);

CREATE INDEX ON face_embeddings USING hnsw (embedding vector_cosine_ops);
```
