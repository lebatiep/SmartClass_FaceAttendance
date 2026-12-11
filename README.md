# SmartClass eKYC — Hệ thống Điểm danh Khuôn mặt Chống giả mạo & Khóa Wi-Fi Trường

Ứng dụng Web điểm danh sinh viên mang nhận diện chuẩn **Cổng Học vụ ERP USTH**, tích hợp **eKYC Ngân hàng số** (chống ảnh tĩnh, màn hình điện thoại phát lại và tráo ảnh giây cuối), kết hợp **Khóa mạng Wi-Fi Trường**, **Phòng chờ ảo kiểu Ticketbox chịu tải 200–500 sinh viên đồng thời**, và **Nhập/Xuất hàng loạt hồ sơ bảo toàn thứ tự danh sách lớp**.

---

## Sơ đồ Kiến trúc Tổng thể & Phần Lõi AI eKYC

> Xem đặc tả kiến trúc chi tiết, công thức toán học 4 cổng kiểm định, Sequence Diagram và ERD đầy đủ trong **[ARCHITECTURE.md](ARCHITECTURE.md)**.

### 1. Kiến trúc Tổng thể 4 Tầng
![Sơ đồ Kiến trúc Tổng thể](docs/diagrams/overall_architecture.svg)

### 2. Kiến trúc Phần Lõi AI eKYC & Chống Giả Mạo 4 Cổng
![Sơ đồ Phần Lõi AI eKYC](docs/diagrams/core_ekyc_pipeline.svg)

---

## Điểm nổi bật của Hệ thống

### 1. Phân tách độc lập 3 Ứng dụng theo Vai trò
- **App Điểm danh Sinh viên (`/` — `frontend/student.html`):** Giao diện di động 3 bước tối giản, vừa khít một màn hình điện thoại không cần cuộn trang, không lộ bất kỳ menu quản trị nào.
- **Link QR Đăng ký Mặt Đầu kỳ (`/enroll?token=...` — `frontend/enroll.html`):** Chỉ mở khi quét đúng mã QR bí mật do Giảng viên chiếu ở buổi học đầu tiên (có thể đóng sổ hoặc hủy link cũ ngay sau buổi đầu).
- **Cổng Quản trị Giảng viên (`/teacher` — `frontend/teacher.html`):** Bảo vệ bằng Mã PIN Giảng viên, giao diện sáng thoáng chia 3 phân khu (*Điểm danh Hôm nay*, *Danh sách Sinh viên*, *Mạng Wi-Fi Trường*), đối chiếu trực tiếp **Ảnh chụp điểm danh hôm nay** cạnh **Ảnh thẻ gốc**, phóng to QR toàn màn hình cho máy chiếu.

### 2. Chống giả mạo Sinh trắc học 4 lớp (Banking-Grade Liveness)
1. **Khóa cổng mạng Wi-Fi Trường (`backend/network_guard.py`):** Tự động ghim subnet `/24` (IPv4) hoặc `/64` (IPv6) của mạng Wi-Fi trường; tự động chặn sinh viên bật 4G/5G hoặc ngồi ở nhà điểm danh từ xa.
2. **Thử thách Cử động 3D Ngẫu nhiên trên Trình duyệt (`frontend/js/ekyc_core.js`):** Dùng **MediaPipe Face Landmarker (478 điểm 3D + 52 Blendshapes)** chạy trực tiếp trên GPU/WASM điện thoại, yêu cầu 2 hành động ngẫu nhiên (*Chớp mắt, Mỉm cười, Quay trái, Quay phải*) kết hợp đo độ nhô sống mũi 3D để chặn hành vi cầm bức ảnh phẳng nghiêng qua lại.
3. **Continuous Tracking (Chống tráo ảnh giây cuối):** Mất dấu khuôn mặt quá `320ms` hoặc xuất hiện `>= 2 người` trong khung hình sẽ lập tức hủy phiên; đồng thời so khớp vector khuôn mặt xuyên suốt giữa frame cử động và frame chính diện cuối.
4. **Screen Color Flash + Phổ tần số 2D FFT (`backend/vision_engine.py`):** Đánh sáng màn hình 2 pha màu (**Đỏ `#FF1744`** $\rightarrow$ **Xanh `#00E5FF`**) đo phản xạ màu trên da thật, phát hiện đốm lóa mặt kính điện thoại và phân tích phổ Fourier bắt sóng sọc Moiré màn hình phát lại (tích hợp sẵn hook cho `MiniFASNetV2.onnx`).

### 3. Phòng chờ ảo kiểu Ticketbox & Đa luồng AI Worker (Quy mô 200 – 500 SV)
- **`VirtualWaitingRoom` (`backend/waiting_room.py`):** Điều tiết tối đa `K` luồng mở Camera & gửi ảnh AI đồng thời (mặc định `15 luồng`, tùy chỉnh trực tiếp trên giao diện). Khi hàng trăm sinh viên vào cùng một giây, các máy vượt ngưỡng nhận số thứ tự xếp hàng realtime, tự thu hồi vé treo sau `45 giây` và tự động bung Camera ngay khi đến lượt.
- **`VisionWorkerPool` (`backend/vision_engine.py`):** Nhân bản nhiều mô hình **OpenCV YuNet + SFace ONNX** chạy song song đa nhân CPU qua `asyncio.to_thread` kết hợp gom nhịp WebSocket `1 giây/lần`.

### 4. Quản lý Danh sách Lớp Hàng loạt & Di chuyển Hồ sơ Liên lớp (`backend/bulk_importer.py`)
- **Nhập hàng loạt 3 trong 1:**
  1. Tải file Excel (`.xlsx`/`.csv`) có ảnh chèn trực tiếp trong ô (*Google Sheets / Excel `Insert image in cell`*) hoặc chọn kèm hàng trăm file ảnh rời / file `.zip`.
  2. Kéo-thả hàng trăm file ảnh thẻ đặt tên `MSSV - Họ tên.jpg` (không cần Excel).
  3. Kéo-thả ảnh chụp nguyên chiếc **Thẻ Sinh Viên vật lý** (`IMG_001.jpg`...) để **AI OCR (`RapidOCR ONNX`)** tự đọc chữ `Họ và tên` + `MSSV` in trên thẻ và cắt khuôn mặt tạo Face ID.
- **Tìm kiếm không dấu & Xuất Gói Chuyển Lớp (`.zip` / `.xlsx`):** Tích chọn sinh viên xuất ra gói di động bảo toàn 100% Ảnh gốc và Vector Face ID 128 chiều để nạp sang lớp học khác trong `0.1 giây`.
- **Báo cáo Điểm danh Excel có Ảnh nhúng:** Xuất file `.xlsx` mang tên `<Tên lớp học> - <Ngày>.xlsx` chứa toàn bộ danh sách lớp (*Đã điểm danh / Chưa điểm danh*) kèm 2 cột **Ảnh thẻ gốc** và **Ảnh chính diện điểm danh hôm đó** đặt cạnh nhau.

---

## Cấu trúc Thư mục

```text
SmartClass_FaceAttendance/
├── ARCHITECTURE.md            # Đặc tả CSDL (SQLite WAL & hướng nâng cấp PostgreSQL pgvector)
├── requirements.txt           # Danh sách thư viện Python (tương thích Python 3.10 - 3.14+)
├── download_models.py         # Tự động tải trọng số ONNX chính thức (YuNet + SFace)
├── run_server.bat             # Khởi chạy nhanh trên máy cục bộ (http://localhost:8000)
├── run_iphone_demo.bat        # 1-click mở Server + HTTPS Cloudflare Tunnel để quét bằng iPhone
├── run_iphone_demo.py         # Trình quản lý tiến trình Server & HTTPS Tunnel tự động
├── simulate_crowd.py          # Script Benchmark tải 300 sinh viên tràn vào phòng chờ cùng lúc
├── test_pipeline.py           # Bộ kiểm thử tự động 8 hạng mục toàn hệ thống
├── backend/
│   ├── main.py                # FastAPI Routes, Phân quyền PIN Giảng viên & Throttled WebSocket
│   ├── database.py            # Lưu trữ SQLite WAL, Vector L2-Centroid & Khóa bảo vệ hồ sơ
│   ├── vision_engine.py       # YuNet + SFace ONNX, Color Flash, FFT Anti-Spoofing & Worker Pool
│   ├── waiting_room.py        # Phòng chờ ảo Ticketbox điều tiết lưu lượng lớn
│   ├── bulk_importer.py       # Nhập/Xuất Excel nhúng ảnh, Gói chuyển lớp .zip & RapidOCR Thẻ SV
│   └── network_guard.py       # Kiểm tra cổng NAT / CIDR mạng Wi-Fi trường
└── frontend/
    ├── student.html           # Ứng dụng Điểm danh Sinh viên (Mobile Wizard + Phòng chờ Ticketbox)
    ├── enroll.html            # Trang Đăng ký 3 Góc Mặt Đầu kỳ (Bảo vệ bằng QR Token riêng)
    ├── teacher.html           # Cổng Quản trị Giảng viên (Tailwind CSS + Lucide Icons)
    ├── css/styles.css         # Design Tokens & Khung Camera Oval eKYC
    └── js/                    # Logic MediaPipe 3D Face Mesh, Queue Polling & Quản trị
```

---

## Cài đặt & Khởi chạy Nhanh (Windows 11)

Nháy đúp trực tiếp vào **`install_requirements.bat`** để tự động cài đặt toàn bộ thư viện (tương thích cả Python 3.10 – 3.15+) và tải sẵn trọng số mô hình AI ONNX (`YuNet` + `SFace`), hoặc chạy qua dòng lệnh:

```powershell
# 1. Cài đặt tự động thư viện & tải mô hình AI
.\install_requirements.bat

# 2. Chạy kiểm thử tự động & Benchmark 300 sinh viên đồng thời
python test_pipeline.py
python simulate_crowd.py
```

### Chạy Demo thực tế với PC (Màn hình Giảng viên) + Điện thoại iPhone/Android:
Nháy đúp vào **`run_iphone_demo.bat`** (hoặc chạy `python run_iphone_demo.py`):
- Hệ thống tự tạo đường dẫn `HTTPS` bảo mật để Safari trên iPhone cấp quyền Camera trước và tự mở Cổng Giảng viên (`/teacher`, mã PIN mặc định: **`123456`**) trên trình duyệt PC.
- Đổi mã PIN Giảng viên khi triển khai thật qua biến môi trường:
  ```powershell
  $env:SMARTCLASS_TEACHER_PIN="MatKhauCuaBan"
  ```

---

## Nguồn Trọng số Mô hình AI & Tài liệu Tham khảo (Credits & Citations)

Dự án sử dụng các trọng số mô hình mở có giấy phép rõ ràng kết hợp với các thuật toán chống giả mạo tự cài đặt (chi tiết đầy đủ xem tại **[Mục 5 — ARCHITECTURE.md](ARCHITECTURE.md#5-nguồn-trọng-số-mô-hình-ai-cơ-sở-khoa-học--tài-liệu-tham-khảo-model-provenance--academic-citations)**):

- **Face Detection (`YuNet` — `face_detection_yunet_2023mar.onnx`):** Trọng số chính thức từ [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) — *W. Wu, H. Peng, S. Yu, "YuNet: A Tiny Millisecond-level Face Detector", MIR 2023* (MIT / Apache-2.0).
- **Face Verification 128D (`SFace` — `face_recognition_sface_2021dec.onnx`):** Trọng số chính thức từ [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) — *Y. Zhong, W. Deng et al., "SFace: Sigmoid-Constrained Hypersphere Loss for Robust Face Recognition", IEEE TIP 2021* (Apache-2.0). Ngưỡng Cosine chuẩn LFW `0.363` (hệ thống áp dụng `>= 0.38`).
- **Client-Side 3D Face Mesh & Blendshapes (`face_landmarker.task`):** Trọng số chính thức từ [Google AI Edge / MediaPipe](https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker) — *Y. Kartynnik et al., CVPRW 2019* (Apache-2.0).
- **Optional Plug-in FAS & Card OCR:** Tương thích trọng số `MiniFASNetV2.onnx` ([Minivision-AI Silent-Face-Anti-Spoofing](https://github.com/minivision-ai/Silent-Face-Anti-Spoofing)) và `RapidOCR` ([Baidu PaddleOCR PP-OCRv3/v4 ONNX](https://github.com/RapidAI/RapidOCR)) (Apache-2.0).
- **Thuật toán Phần Lõi tự cài đặt (`NumPy` / `OpenCV`):** Phân tích phổ tần số **2D FFT Moiré** (*tham khảo Patel et al., IEEE TIFS 2016*), dò khung viền **Canny + HoughLinesP**, phản xạ quang học màn hình **2-Phase Screen Color Flash & Specular Glare** (*tham khảo Tang et al., NDSS 2018*), **Multi-Pose L2-Centroid**, **Temporal Identity Consistency**, **Phòng chờ Ảo Ticketbox** và giao diện lấy cảm hứng từ **Cổng Học vụ ERP USTH**.
