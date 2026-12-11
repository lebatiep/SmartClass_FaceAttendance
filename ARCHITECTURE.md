# Kiến trúc Hệ thống & Phần Lõi AI eKYC — USTH SmartClass Face Attendance

Tài liệu này mô tả chi tiết **Kiến trúc Tổng thể 4 Tầng**, **Kiến trúc Phần Lõi AI eKYC & Chống giả mạo 4 Cổng**, **Luồng Điều phối Phòng chờ Ticketbox Lớp đông**, và **Thiết kế Cơ sở Dữ liệu Sinh trắc học**.

---

## 1. Kiến trúc Tổng thể Hệ thống (Overall System Architecture)

![Sơ đồ Kiến trúc Tổng thể](docs/diagrams/overall_architecture.svg)

### Sơ đồ Luồng Kiến trúc Tổng thể (Mermaid)

```mermaid
flowchart TB
    subgraph ClientTier["TẦNG 1: THIẾT BỊ & GIAO DIỆN NGƯỜI DÙNG (USTH ERP UI)"]
        StudentApp["App Điểm danh Sinh viên (/)\nstudent.html + MediaPipe 3D Mesh\nKhung Oval + Color Flash"]
        EnrollApp["Cổng Đăng ký Mặt Đầu kỳ (/enroll)\nenroll.html + QR Token động\nQuét 3 góc mặt & Khóa hồ sơ"]
        TeacherApp["Cổng Quản trị Giảng viên (/teacher)\nteacher.html + PIN Auth\nChiếu QR + Đối chiếu 2 ảnh + Xuất Excel"]
    end

    subgraph EdgeTier["TẦNG 2: TRUYỀN TẢI HTTPS, KHÓA WI-FI & ĐIỀU TIẾT LƯU LƯỢNG"]
        Tunnel["Cloudflare HTTPS Quick Tunnel\n(cloudflared.exe - SSL cho Camera iOS/Android)"]
        WifiGuard["Bộ Khóa Mạng Wi-Fi Trường\n(network_guard.py - CIDR /24 & /64)"]
        Ticketbox["Phòng Chờ Ảo Ticketbox\n(waiting_room.py - FIFO RAM, K=15 luồng, TTL 45s)"]
    end

    subgraph AppTier["TẦNG 3: ĐIỀU PHỐI ỨNG DỤNG & ĐA LUỒNG AI (FASTAPI BACKEND)"]
        FastAPICore["FastAPI Core & Auth Guard\n(main.py)"]
        WsHub["LiveBoardSocketHub\n(WebSocket gom nhịp 1.0s/lần)"]
        WorkerPool["VisionWorkerPool\n(vision_engine.py - Đa nhân CPU asyncio.to_thread)"]
        BulkEngine["Bulk Importer & Exporter\n(bulk_importer.py - Excel OOXML / RapidOCR / ZIP)"]
    end

    subgraph DataTier["TẦNG 4: LƯU TRỮ SINH TRẮC & TRỌNG SỐ MÔ HÌNH"]
        SQLiteDB[("SQLite WAL Database\n(data/smartclass.db)")]
        PhotoVault[("Kho Ảnh Đối Chiếu Bảo Mật\n(data/photos/profiles & checkins)")]
        OnnxModels[("Trọng Số AI ONNX\n(models/YuNet + SFace + MiniFASNetV2)")]
    end

    StudentApp -->|"HTTPS REST"| Tunnel
    EnrollApp -->|"HTTPS REST"| Tunnel
    TeacherApp <-->|"HTTPS REST + WebSocket"| Tunnel

    Tunnel -->|"CF-Connecting-IP"| WifiGuard
    WifiGuard -->|"Hợp lệ mạng trường"| Ticketbox
    Ticketbox -->|"Cấp slot ADMITTED"| FastAPICore
    TeacherApp -->|"X-Teacher-Pin"| FastAPICore

    FastAPICore --> WorkerPool
    FastAPICore --> BulkEngine
    FastAPICore --> WsHub
    WsHub -.->|"Đẩy tin Realtime"| TeacherApp

    WorkerPool --> OnnxModels
    WorkerPool --> SQLiteDB
    WorkerPool --> PhotoVault
    BulkEngine --> WorkerPool
    BulkEngine --> SQLiteDB
    BulkEngine --> PhotoVault
```

### Giải thích 4 Tầng Kiến trúc
1. **Tầng Giao diện (USTH ERP Client Tier):** Tách biệt hoàn toàn 3 cổng theo vai trò (`/` cho sinh viên điểm danh hàng ngày, `/enroll` có `enroll_token` cho buổi học đầu kỳ, và `/teacher` bảo vệ bằng PIN cho giảng viên). Sinh viên không thể truy cập chéo sang bất kỳ API hay giao diện quản trị nào.
2. **Tầng Biên & Kiểm soát Mạng (Edge & Traffic Control Tier):**
   - `cloudflared.exe` cung cấp kênh `HTTPS` tức thời để trình duyệt Safari trên iPhone / Chrome trên Android cấp quyền Camera trước, đồng thời giữ nguyên IP thực qua `CF-Connecting-IP`.
   - `network_guard.py` đối chiếu IP thiết bị với dải Subnet Wi-Fi trường (`/24` IPv4 hoặc `/64` IPv6) của máy giảng viên, chặn hành vi điểm danh hộ từ xa qua 4G/5G.
   - `waiting_room.py` (`VirtualWaitingRoom`) giới hạn tối đa `K` thiết bị (mặc định `15`) bật Camera và gửi ảnh AI đồng thời, xếp hàng FIFO siêu nhẹ trong RAM (`~100 bytes/vé`) cho lớp học 200–500 sinh viên.
3. **Tầng Điều phối & Xử lý Song song (FastAPI & AI Worker Tier):**
   - `VisionWorkerPool` nhân bản nhiều thực thể `BankingVisionEngine` chạy song song trên các luồng CPU độc lập qua `asyncio.to_thread`, không bao giờ làm nghẽn vòng lặp bất đồng bộ của FastAPI.
   - `LiveBoardSocketHub` gom nhịp cập nhật WebSocket tối đa `1 lần/giây` (throttling), giúp bảng Giảng viên mượt mà ngay cả khi hàng trăm sinh viên hoàn tất điểm danh dồn dập.
4. **Tầng Lưu trữ (Biometric & File Storage Tier):**
   - SQLite vận hành ở chế độ **WAL (Write-Ahead Logging)** cho phép đọc/ghi đồng thời tốc độ cao, lưu thứ tự gốc của lớp (`import_order`) và khóa bảo vệ hồ sơ khuôn mặt (`is_face_locked`).

---

## 2. Kiến trúc Phần Lõi AI eKYC & Chống Giả Mạo 4 Cổng (Core Vision Pipeline)

![Sơ đồ Phần Lõi AI eKYC](docs/diagrams/core_ekyc_pipeline.svg)

### Sơ đồ Luồng Xử lý Lõi AI eKYC (Mermaid)

```mermaid
flowchart TD
    subgraph ClientEdge["PHẦN A: EDGE AI 3D TRÊN ĐIỆN THOẠI (ekyc_core.js)"]
        StartCam["Nhận vé ADMITTED (TTL 45s)\nMở Camera trước 640x480"]
        Mesh3D["MediaPipe Face Landmarker (GPU/WASM)\n478 điểm 3D + 52 Blendshapes"]
        CheckTrack{"Đúng 1 mặt ở tâm Oval?\nĐộ nhô mũi ΔZ >= 0.018?\nLiên tục không mất dấu > 320ms?"}
        Chal12["Thực hiện 2 Thử thách 3D Ngẫu nhiên\n(BLINK / SMILE / TURN_LEFT / TURN_RIGHT)\n-> Chụp action_image"]
        FlashSeq["Đánh sáng màn hình Color Flash 2 pha\nChính diện -> neutral_image\nĐỏ #FF1744 (280ms) -> red_flash_image\nXanh #00E5FF (280ms) -> blue_flash_image"]
    end

    subgraph ServerCore["PHẦN B: NHÂN THỊ GIÁC MÁY TÍNH SERVER (BankingVisionEngine)"]
        Gate1{"CỔNG 1: YuNet ONNX & Quality Gate\n4 frame đều đúng 1 mặt?\nDiện tích >= 4.5% | Sáng [42..238]\nĐộ nét Laplacian >= 35.0?"}
        Gate2{"CỔNG 2: Đồng nhất Chuỗi Thời gian\nBiến thiên chuyển động Δ >= 1.2?\nCosine(emb_neutral, emb_action) >= 0.36?"}
        Gate3{"CỔNG 3: Passive Anti-Spoofing & Flash\nPhổ 2D FFT Moiré + HoughLinesP + MiniFAS\nFlash Score >= 0.40\nLiveness >= 0.75?"}
        Gate4{"CỔNG 4: So khớp Danh tính SFace 128D\nSo khớp đa góc (center/left/right/centroid)\n0.75*Sim(neutral) + 0.25*Sim(action) >= 0.38?"}
    end

    Reject["TỪ CHỐI & CẢNH BÁO GIAN LẬN\nGiải phóng ngay vé Phòng chờ Ticketbox"]
    Accept["XÁC THỰC THÀNH CÔNG (VERIFIED)\nGhi attendance_logs + Lưu ảnh đối chiếu\nGiải phóng vé + Đẩy WebSocket Realtime"]

    StartCam --> Mesh3D --> CheckTrack
    CheckTrack -->|"Sai / Rời mặt"| Reject
    CheckTrack -->|"Đạt chuẩn 3D"| Chal12 --> FlashSeq
    FlashSeq -->|"POST 4 ảnh JPEG"| Gate1

    Gate1 -->|"Không đạt"| Reject
    Gate1 -->|"Đạt"| Gate2
    Gate2 -->|"Ảnh tĩnh / Tráo mặt"| Reject
    Gate2 -->|"Cùng 1 người thật"| Gate3
    Gate3 -->|"Phát hiện màn hình / Ảnh in"| Reject
    Gate3 -->|"Người thật (Liveness >= 0.75)"| Gate4
    Gate4 -->|"Sai danh tính (< 0.38)"| Reject
    Gate4 -->|"Khớp hồ sơ (>= 0.38)"| Accept
```

### Công thức Toán học & Ngưỡng Quyết định tại Phần Lõi
1. **Độ nhô Sống mũi 3D trên Trình duyệt (`analyzeFace3D`):**
   $$\Delta Z_{\text{nose}} = \frac{Z_{\text{cheek\_left}} + Z_{\text{cheek\_right}}}{2} - Z_{\text{nose\_tip}} \ge 0.018$$
   Chặn hành vi cầm một bức ảnh chân dung phẳng nghiêng trái/phải trước camera để đánh lừa thử thách xoay đầu.
2. **Kiểm tra Đồng nhất Danh tính Xuyên Chuỗi (`Temporal Identity Consistency`):**
   $$S_{\text{temporal}} = \frac{\mathbf{v}_{\text{neutral}} \cdot \mathbf{v}_{\text{action}}}{\|\mathbf{v}_{\text{neutral}}\|_2 \, \|\mathbf{v}_{\text{action}}\|_2} \ge 0.36$$
   Đảm bảo người vừa thực hiện cử động 3D và người xuất hiện ở khung chụp chính diện cuối cùng là **cùng một sinh viên**, triệt tiêu thủ thuật nhờ người khác chớp mắt rồi đưa ảnh thẻ vào giây cuối.
3. **Điểm Chống Giả Mạo Tổng hợp (`Liveness Score`):**
   $$L = 0.40 \cdot T_{\text{neutral}} + 0.30 \cdot T_{\text{action}} + 0.30 \cdot F_{\text{flash}} \ge 0.75$$
   Trong đó $T$ kết hợp phân tích phổ tần số **2D Fast Fourier Transform (FFT)** dò vân giao thoa **Moiré** của màn hình điện thoại, biến đổi **HoughLinesP** dò cạnh viền cứng của khung ảnh/điện thoại (cùng trọng số `MiniFASNetV2.onnx` nếu được nạp), và $F_{\text{flash}}$ đo độ dịch chuyển sắc độ Đỏ – Xanh lam phản xạ trên da mặt thật trừ đi hệ số lóa gương mặt kính (*Specular Glare*).
4. **Đối chiếu Danh tính Đa góc & Vector Trọng tâm (`Multi-Pose + Centroid Matching`):**
   $$\mathbf{v}_{\text{centroid}} = \frac{\sum_{p} \hat{\mathbf{v}}_p}{\left\|\sum_{p} \hat{\mathbf{v}}_p\right\|_2}, \quad S_{\text{match}} = \max_{p \in \{\text{poses}, \text{centroid}\}} \left(0.75 \cdot \cos(\mathbf{v}_{\text{neutral}}, \mathbf{v}_p) + 0.25 \cdot \cos(\mathbf{v}_{\text{action}}, \mathbf{v}_p)\right) \ge 0.38$$

---

## 3. Sơ đồ Tuần tự Điều tiết Phòng chờ Ticketbox Lớp đông (Sequence Diagram)

```mermaid
sequenceDiagram
    autonumber
    actor SV as Điện thoại Sinh viên
    participant Guard as NetworkGuard & Queue
    participant Pool as VisionWorkerPool
    participant DB as SQLite WAL & Photos
    actor GV as Màn hình Giảng viên

    SV->>Guard: GET /api/student/status
    Guard-->>SV: Xác nhận đúng Subnet Wi-Fi Trường
    SV->>Guard: POST /api/queue/join (MSSV)
    alt Đang đầy K=15 luồng quét
        Guard-->>SV: status = WAITING (#vị trí, ETA giây)
        loop Mỗi 1.0 giây
            SV->>Guard: GET /api/queue/status/{ticket_id}
        end
        Guard-->>SV: status = ADMITTED (Giữ slot 45s)
    else Còn trống luồng Camera
        Guard-->>SV: status = ADMITTED ngay lập tức
    end

    Note over SV: Mở Camera Oval -> 2 Thử thách 3D -> Color Flash Đỏ/Xanh
    SV->>Pool: POST /api/attendance/verify (4 Frames + ticket_id)
    Pool->>Pool: Kiểm định 4 Cổng (YuNet -> Temporal -> FFT/Flash -> SFace)
    Pool->>DB: Lưu attendance_logs + Ảnh checkins/YYYY-MM-DD/MSSV.jpg
    Pool->>Guard: complete_and_release(ticket_id) -> Mở cửa cho SV kế tiếp
    Pool-->>SV: Biên lai Điểm danh thành công (% Người thật & Độ khớp)
    Pool--)GV: WebSocket Throttled (1.0s) -> Cập nhật cặp ảnh đối chiếu Realtime
```

---

## 4. Sơ đồ Cơ sở dữ liệu (Database ERD)

Hệ thống sử dụng **SQLite (chế độ WAL)** lưu trữ vector nhị phân `float32` 128 chiều chuẩn hóa L2 kèm cột `import_order` bảo toàn 100% thứ tự danh sách sinh viên lúc giảng viên import vào lớp.

```mermaid
erDiagram
    STUDENTS ||--o{ FACE_EMBEDDINGS : "sở hữu đa góc"
    STUDENTS ||--o{ ATTENDANCE_LOGS : "ghi nhận theo ngày"

    STUDENTS {
        TEXT student_id PK "Mã số sinh viên (VD: 23BA14282)"
        TEXT full_name "Họ và tên sinh viên"
        TEXT class_code "Mã lớp học phần"
        INTEGER is_face_locked "1 = Khóa bảo vệ hồ sơ mặt"
        TEXT enrolled_at "Thời gian đăng ký Face ID"
        TEXT avatar_rel_path "Đường dẫn ảnh thẻ/hồ sơ gốc"
        INTEGER import_order "Thứ tự gốc khi import danh sách lớp"
    }

    FACE_EMBEDDINGS {
        INTEGER id PK "Khóa chính tự tăng"
        TEXT student_id FK "Tham chiếu STUDENTS"
        TEXT pose_label "center | left | right | id_card | centroid"
        BLOB embedding "Vector 128D float32 chuẩn hóa L2"
        INTEGER dim "Số chiều vector (128)"
        REAL quality_score "Điểm chất lượng ảnh gốc"
        TEXT created_at "Thời điểm trích xuất"
    }

    ATTENDANCE_LOGS {
        INTEGER id PK "Khóa chính tự tăng"
        TEXT checkin_date "Ngày điểm danh (YYYY-MM-DD)"
        TEXT student_id FK "Unique cùng checkin_date"
        TEXT client_ip "IP thực tế trên Wi-Fi trường"
        REAL liveness_score "Điểm người thật (>= 0.75)"
        REAL flash_score "Điểm phản xạ Color Flash"
        REAL similarity_score "Độ khớp Cosine SFace (>= 0.38)"
        TEXT challenge_log "Nhật ký thử thách 3D đã vượt qua"
        TEXT checked_in_at "Giờ ghi nhận ISO-8601"
        TEXT checkin_photo_rel_path "Ảnh chụp chính diện lúc điểm danh"
    }

    SYSTEM_SETTINGS {
        INTEGER id PK "Singleton id = 1"
        TEXT campus_name "Tên học phần hiển thị"
        TEXT school_ip "IP máy giảng viên ghim mẫu"
        TEXT allowed_cidr "Dải mạng Wi-Fi trường cho phép"
        INTEGER require_wifi_match "1 = Bắt buộc đúng Wi-Fi trường"
        INTEGER attendance_open "1 = Đang mở điểm danh"
        INTEGER enrollment_open "1 = Đang mở cổng đăng ký đầu kỳ"
        TEXT enroll_token "Token bí mật cho QR buổi đầu"
        TEXT updated_at "Thời điểm cập nhật cấu hình"
    }
```

### Bản quy đổi lên PostgreSQL + `pgvector` (Khi triển khai quy mô toàn trường)

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE students (
    student_id VARCHAR(32) PRIMARY KEY,
    full_name VARCHAR(120) NOT NULL,
    class_code VARCHAR(32) NOT NULL,
    is_face_locked BOOLEAN NOT NULL DEFAULT FALSE,
    enrolled_at TIMESTAMPTZ,
    avatar_rel_path TEXT,
    import_order INTEGER NOT NULL
);

CREATE TABLE face_embeddings (
    id BIGSERIAL PRIMARY KEY,
    student_id VARCHAR(32) REFERENCES students(student_id) ON DELETE CASCADE,
    pose_label VARCHAR(16) NOT NULL,
    embedding vector(128) NOT NULL,
    quality_score FLOAT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX ON face_embeddings USING hnsw (embedding vector_cosine_ops);
```

---

## 5. Nguồn Trọng số Mô hình AI, Cơ sở Khoa học & Tài liệu Tham khảo (Model Provenance & Academic Citations)

Hệ thống kết hợp **các mô hình học sâu tiền huấn luyện nguồn mở chính thức (Pretrained Weights)** với **các thuật toán xử lý tín hiệu số & thị giác máy tính cổ điển tự cài đặt**. Toàn bộ nguồn gốc trọng số, bài báo gốc và giấy phép sử dụng được liệt kê minh bạch dưới đây:

### 5.1. Các Trọng số Mô hình AI Tiền huấn luyện (Pretrained Model Weights)

| Thành phần trong Lõi | Tệp trọng số / Gói sử dụng | Nguồn cung cấp chính thức | Bài báo Khoa học Gốc (Academic Reference) | Giấy phép |
| :--- | :--- | :--- | :--- | :--- |
| **1. Phát hiện khuôn mặt & 5 điểm mốc**<br>(`cv2.FaceDetectorYN`) | `face_detection_yunet_2023mar.onnx`<br>*(~227 KB)* | **OpenCV Zoo**<br>`github.com/opencv/opencv_zoo`<br>*(Mirror: HuggingFace `opencv/face_detection_yunet`)* | W. Wu, H. Peng, S. Yu, *"YuNet: A Tiny Millisecond-level Face Detector"*, Machine Intelligence Research (MIR), 2023. | MIT / Apache-2.0 |
| **2. Trích xuất Vector 128D & Xác minh danh tính**<br>(`cv2.FaceRecognizerSF`) | `face_recognition_sface_2021dec.onnx`<br>*(~36.9 MB)* | **OpenCV Zoo**<br>`github.com/opencv/opencv_zoo`<br>*(Mirror: HuggingFace `opencv/face_recognition_sface`)* | Y. Zhong, W. Deng *et al.*, *"SFace: Sigmoid-Constrained Hypersphere Loss for Robust Face Recognition"*, IEEE Transactions on Image Processing (TIP), Vol. 30, pp. 2587–2598, 2021. | Apache-2.0 |
| **3. Lưới khuôn mặt 3D & Biểu cảm trên Trình duyệt**<br>(`FaceLandmarker` GPU/WASM) | `face_landmarker.task` *(Float16 v1)*<br>`@mediapipe/tasks-vision@0.10.14` | **Google AI Edge / MediaPipe**<br>`storage.googleapis.com/mediapipe-models` | Y. Kartynnik, A. Ablavatski, I. Grishchenko, M. Grundmann (Google Research), *"Real-time Facial Surface Geometry from Monocular Video on Mobile GPUs"*, CVPR Workshop, 2019. | Apache-2.0 |
| **4. Chống giả mạo học sâu mở rộng (Tùy chọn cắm thêm)** | `MiniFASNetV2.onnx`<br>*(Crop `2.7x`, Input `80x80`)* | **Minivision-AI**<br>`github.com/minivision-ai/Silent-Face-Anti-Spoofing` | Minivision Technology, *"Silent-Face-Anti-Spoofing (MiniFASNetV2 Fourier-assisted Liveness)"*, Open-Source Release. | Apache-2.0 |
| **5. Đọc chữ OCR trên Thẻ Sinh Viên vật lý (Tùy chọn)** | `rapidocr_onnxruntime` *(PP-OCRv3/v4 ONNX)* | **RapidAI / Baidu PaddleOCR**<br>`github.com/RapidAI/RapidOCR` | Y. Du *et al.*, *"PP-OCRv3: More Attempts for the Improvement of Ultra Lightweight OCR System"*, Baidu Research, arXiv:2206.03001. | Apache-2.0 |

> **Căn cứ chọn ngưỡng khớp danh tính SFace (`0.38`):** Theo tài liệu benchmark chính thức của **OpenCV Zoo** trên bộ dữ liệu chuẩn **LFW (Labeled Faces in the Wild)**, mô hình `SFace` có ngưỡng quyết định Cosine Similarity chuẩn là **`0.363`** (đạt độ chính xác `99.60%`). Trong dự án này, phần lõi nâng ngưỡng xác thực danh tính lên **`0.38`** (`SFACE_MATCH_THRESHOLD`) để giảm tối đa tỷ lệ nhận nhầm (FAR), và dùng ngưỡng **`0.36`** (`SFACE_TEMPORAL_CONSISTENCY_THRESHOLD`) để kiểm tra tính đồng nhất khuôn mặt giữa khung cử động và khung chính diện.

---

### 5.2. Các Thuật toán & Cơ chế Phần Lõi Tự Thiết kế / Cài đặt (Self-Implemented Core Modules)

Các mô-đun dưới đây **không dùng trọng số học sâu bên ngoài** mà được tự thiết kế và cài đặt trực tiếp bằng Toán học & Xử lý ảnh số (`NumPy` + `OpenCV`) trong `backend/vision_engine.py`, `frontend/js/ekyc_core.js`, `backend/waiting_room.py` và `backend/network_guard.py`:

1. **Phân tích Phổ tần số 2D FFT phát hiện vân sóng Moiré màn hình (`_score_texture_and_moire`):**
   - Nhân cửa sổ 2D Hanning ($128 \times 128$), biến đổi Fourier nhanh `np.fft.fft2`, đo tỷ lệ đỉnh phổ phân vị `99.5%` so với trung vị trên vành tần số trung–cao ($22 \le r \le 56$) kết hợp kiểm tra phương sai sắc độ da không gian màu `YCrCb`.
   - *Cơ sở lý thuyết tham khảo:* K. Patel, H. Han, A. K. Jain, *"Secure Face Unlock: Spoof Detection on Smartphones"* (Moiré pattern & frequency-domain screen replay detection), IEEE Transactions on Information Forensics and Security (TIFS), 2016.
2. **Phát hiện Khung viền Điện thoại / Thẻ cứng quanh Mặt (`Canny + Probabilistic Hough Transform`):**
   - Dùng `cv2.Canny` + `cv2.HoughLinesP` trên vùng biên mở rộng `2.7x` (đã khoét rỗng vùng mặt trung tâm) để phạt điểm khi xuất hiện đồng thời cặp cạnh thẳng ngang và dọc vuông góc bao quanh khuôn mặt.
3. **Thử thách Phản xạ Quang học Màn hình 2 Pha Màu (`Active Screen Color Flash — #FF1744 / #00E5FF`):**
   - Tự cài đặt hàm `_score_color_flash` đo độ dịch chuyển sắc độ vi sai $\Delta_{\text{chromatic}} = \overline{(R - B)}_{\text{red}} - \overline{(R - B)}_{\text{blue}}$ trên vùng trán – sống mũi và lọc hiện tượng phản xạ gương trên mặt kính phẳng (*Specular Screen Glare* trong không gian `HSV`: $V > 250, S < 20$).
   - *Cơ sở lý thuyết tham khảo:* D. Tang *et al.*, *"Face Flashing: a Secure Liveness Detection Protocol based on Light Reflections"*, Network and Distributed System Security Symposium (NDSS), 2018.
4. **Vector Trọng tâm Đa góc (`L2-Normalized Multi-Pose Centroid`) & Chống Tráo Ảnh Giây Cuối (`Temporal Identity Consistency`):**
   - Tự cài đặt cơ chế tổng hợp vector trung bình chuẩn hóa $L_2$ từ 3 góc quét đầu kỳ (`center`, `left`, `right`) và đối chiếu chéo vector giữa khung đang làm thử thách cử động (`action_image`) với khung chính diện cuối (`neutral_image`).
5. **Hệ thống Điều phối & Bảo mật Lớp học:**
   - `VirtualWaitingRoom` (Phòng chờ ảo kiểu Ticketbox FIFO RAM kèm cơ chế tự thu hồi vé treo `TTL 45s` / `Heartbeat 15s`).
   - `network_guard.py` (Khóa dải mạng CIDR `/24` IPv4 & `/64` IPv6 theo cổng Wi-Fi thực tế của giảng viên).
   - Hệ thống giao diện Web thiết kế dựa trên cảm hứng nhận diện thị giác của **Cổng Học vụ ERP — Trường Đại học Khoa học và Công nghệ Hà Nội (USTH)** (`erp.usth.edu.vn`).

---

### 5.3. Thư viện Hạ tầng & Công cụ Nguồn mở (Third-Party Libraries & Tools)

- **Backend & Thị giác máy tính:** [FastAPI](https://fastapi.tiangolo.com/) (MIT), [Uvicorn](https://www.uvicorn.org/) (BSD-3), [OpenCV (`opencv-python-headless`)](https://opencv.org/) (Apache-2.0), [NumPy](https://numpy.org/) (BSD-3), [OpenPyXL](https://openpyxl.readthedocs.io/) (MIT), [Pillow](https://python-pillow.org/) (MIT-CMU).
- **Frontend:** [Tailwind CSS](https://tailwindcss.com/) (MIT), [Lucide Icons](https://lucide.dev/) (ISC), [`qrcode-generator`](https://github.com/kazuhikoarase/qrcode-generator) của Kazuhiko Arase (MIT), phông chữ [Be Vietnam Pro](https://fonts.google.com/specimen/Be+Vietnam+Pro) (SIL Open Font License 1.1).
- **Hạ tầng HTTPS di động:** [Cloudflare Tunnel (`cloudflared`)](https://github.com/cloudflare/cloudflared) (Apache-2.0).

