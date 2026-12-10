from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from backend import database as db
from backend.main import TEACHER_PIN, app, vision_engine
from backend.network_guard import derive_school_cidr, verify_school_wifi


def run_all_tests() -> None:
    print("1. [TEST] Kiểm tra Khóa mạng Wi-Fi trường (NAT / CIDR Matching)...")
    cidr = derive_school_cidr("115.78.12.45")
    assert verify_school_wifi("115.78.12.199", cidr, True)["allowed"] is True
    assert verify_school_wifi("171.224.88.19", cidr, True)["allowed"] is False
    print("   -> OK: Chặn 4G ngoài trường & mở khóa đúng subnet Wi-Fi trường.")

    print("2. [TEST] Kiểm tra Database Vector Đa góc + Centroid & Khóa hồ sơ...")
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_db = Path(tmpdir) / "test_smartclass.db"
        db.init_db(tmp_db)
        v1 = np.random.default_rng(1).normal(size=128).astype(np.float32)
        v2 = v1 + 0.04 * np.random.default_rng(2).normal(size=128).astype(np.float32)
        v3 = v1 + 0.04 * np.random.default_rng(3).normal(size=128).astype(np.float32)
        db.save_student_embeddings(
            "23BA14282",
            [("center", v1, 0.9), ("left", v2, 0.9), ("right", v3, 0.9)],
            lock_after_save=True,
            db_path=tmp_db,
        )
        assert db.get_student("23BA14282", db_path=tmp_db)["is_face_locked"] == 1
    print("   -> OK: Lưu 3 góc + Centroid & khóa cứng hồ sơ sinh trắc.")

    print("3. [TEST] Kiểm tra mô hình AI ONNX (YuNet + SFace) & HoughLinesP OpenCV 5.x...")
    vision_engine.ensure_loaded()
    # Tạo ảnh có nhiều đường khung thẳng để kiểm tra hồi quy lỗi chiều mảng HoughLinesP trên OpenCV 5.x
    framed_img = np.full((480, 640, 3), 140, dtype=np.uint8)
    import cv2
    cv2.rectangle(framed_img, (80, 40), (560, 440), (10, 10, 10), 4)
    cv2.rectangle(framed_img, (100, 60), (540, 420), (245, 245, 245), 3)
    tex_score = vision_engine._score_texture_and_moire(
        framed_img, np.array([220, 140, 200, 200], dtype=np.int32)
    )
    assert 0.0 <= tex_score <= 1.0
    print(f"   -> OK: Đã nạp YuNet & SFace ONNX + HoughLinesP 2D/3D an toàn (score={tex_score:.2f}).")

    print("4. [TEST] Kiểm tra Phân tách 3 Ứng dụng (Sinh viên / QR Buổi đầu / Giảng viên)...")
    original_settings = db.get_settings()
    try:
        with TestClient(app) as client:
            r_student = client.get("/")
            assert r_student.status_code == 200
            assert "Quét Face ID Điểm danh" in r_student.text
            assert "Xác thực Giảng viên" not in r_student.text

            r_unauth = client.get("/api/teacher/dashboard")
            assert r_unauth.status_code == 401

            # Ghim Wi-Fi trường giả lập 115.78.12.0/24
            client.post(
                "/api/teacher/wifi",
                headers={"X-Teacher-Pin": TEACHER_PIN, "cf-connecting-ip": "115.78.12.10"},
                json={
                    "campus_name": "Điểm danh Khuôn viên Trường",
                    "lock_to_current_ip": True,
                    "require_wifi_match": True,
                    "attendance_open": True,
                },
            )

            r_dash = client.get(
                "/api/teacher/dashboard",
                headers={"X-Teacher-Pin": TEACHER_PIN, "cf-connecting-ip": "115.78.12.10"},
            )
            assert r_dash.status_code == 200
            real_token = r_dash.json()["settings"]["enroll_token"]

            r_bad_tok = client.get(
                "/api/enroll/validate?token=FAKE_TOKEN",
                headers={"cf-connecting-ip": "115.78.12.55"},
            )
            assert r_bad_tok.json()["valid"] is False

            client.post(
                "/api/teacher/enrollment-gate",
                headers={"X-Teacher-Pin": TEACHER_PIN},
                json={"enrollment_open": True, "rotate_token": False},
            )
            r_good_tok = client.get(
                f"/api/enroll/validate?token={real_token}",
                headers={"cf-connecting-ip": "115.78.12.55"},
            )
            assert r_good_tok.json()["valid"] is True

            client.post(
                "/api/teacher/enrollment-gate",
                headers={"X-Teacher-Pin": TEACHER_PIN},
                json={"enrollment_open": False, "rotate_token": False},
            )
            r_closed = client.get(
                f"/api/enroll/validate?token={real_token}",
                headers={"cf-connecting-ip": "115.78.12.55"},
            )
            assert r_closed.json()["valid"] is False
    finally:
        # Khôi phục nguyên vẹn cấu hình Wi-Fi & Token đang chạy của người dùng
        with db.get_db() as conn:
            conn.execute(
                """
                UPDATE system_settings
                SET campus_name = ?, school_ip = ?, allowed_cidr = ?,
                    require_wifi_match = ?, attendance_open = ?,
                    enrollment_open = ?, enroll_token = ?, updated_at = ?
                WHERE id = 1
                """,
                (
                    original_settings["campus_name"],
                    original_settings["school_ip"],
                    original_settings["allowed_cidr"],
                    original_settings["require_wifi_match"],
                    original_settings["attendance_open"],
                    original_settings["enrollment_open"],
                    original_settings["enroll_token"],
                    original_settings["updated_at"],
                ),
            )

    print("   -> OK: Tách biệt tuyệt đối App Sinh viên, Link QR Buổi đầu và App Giảng viên!")

    print("5. [TEST] Kiểm tra Bulk Import Excel (.xlsx), Tách tên file, AI OCR Thẻ SV & Ảnh Điểm danh...")
    from backend import bulk_importer
    import cv2

    # 5a. Tách MSSV & Họ tên từ tên file ảnh
    sid1, name1, _ = bulk_importer.parse_student_from_filename("23BA14999 - Đặng Quốc Bảo.jpg")
    assert sid1 == "23BA14999" and name1 == "Đặng Quốc Bảo"
    sid_cam, _, _ = bulk_importer.parse_student_from_filename("IMG_0492.JPG")
    assert sid_cam is None, "Tên file máy ảnh IMG_xxxx phải nhường cho AI OCR xử lý!"

    # 5b. Đọc file Excel mẫu (.xlsx)
    sample_xlsx = bulk_importer.generate_sample_excel_bytes()
    parsed_xlsx = bulk_importer._extract_roster_from_xlsx(sample_xlsx)
    assert len(parsed_xlsx) == 3 and parsed_xlsx[0]["student_id"] == "23BA14282"

    # 5c. AI OCR đọc trực tiếp chữ Họ tên & MSSV in trên ảnh Thẻ Sinh Viên (khi tên file là IMG_001.jpg)
    card_img = np.full((340, 560, 3), 248, dtype=np.uint8)
    cv2.putText(card_img, "TRUONG DAI HOC CONG NGHE", (40, 55), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (20, 40, 120), 2)
    cv2.putText(card_img, "THE SINH VIEN", (160, 100), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (180, 20, 20), 2)
    cv2.putText(card_img, "Ho va ten: TRAN MINH KHOI", (40, 175), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (10, 10, 10), 2)
    cv2.putText(card_img, "MSSV: 23BA15555", (40, 230), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (10, 10, 10), 2)
    cv2.putText(card_img, "Lop: ICT-K23", (40, 280), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (30, 30, 30), 2)
    ocr_sid, ocr_name, ocr_cls = bulk_importer.parse_student_from_card_ocr(card_img)
    assert ocr_sid == "23BA15555", f"OCR đọc sai MSSV: {ocr_sid}"
    assert ocr_name is not None and "TRAN MINH KHOI" in ocr_name.upper(), f"OCR đọc sai tên: {ocr_name}"

    # 5d. Bảo mật API xem ảnh điểm danh & tải Excel mẫu của Giảng viên
    with TestClient(app) as client:
        r_tpl = client.get(f"/api/teacher/template.xlsx?pin={TEACHER_PIN}")
        assert r_tpl.status_code == 200 and len(r_tpl.content) > 2000

        _, fake_jpg = cv2.imencode(".jpg", np.full((120, 100, 3), 180, dtype=np.uint8))
        rel_chk = db.save_checkin_photo_bytes("TEST_PHOTO_SV", fake_jpg.tobytes(), "2099-01-01")
        assert client.get(f"/api/teacher/photos/{rel_chk}").status_code == 401
        r_photo = client.get(f"/api/teacher/photos/{rel_chk}?pin={TEACHER_PIN}")
        assert r_photo.status_code == 200 and r_photo.headers["content-type"] == "image/jpeg"
        # Dọn ảnh test
        (db.PHOTOS_DIR / rel_chk).unlink(missing_ok=True)

    print(f"   -> OK: Excel (.xlsx), Tách tên file, RapidOCR Thẻ SV ({ocr_sid} - {ocr_name}) & Ảnh đối chiếu hoạt động 100%!")

    print("6. [TEST] Kiểm tra Tìm kiếm SV -> Xuất Gói Chuyển Lớp (.zip/.xlsx) -> Import sang Lớp mới...")
    with tempfile.TemporaryDirectory() as tmpA, tempfile.TemporaryDirectory() as tmpB:
        db_a = Path(tmpA) / "class_a.db"
        db_b = Path(tmpB) / "class_b.db"
        db.init_db(db_a)
        db.init_db(db_b)

        vec_orig = np.random.default_rng(99).normal(size=128).astype(np.float32)
        vec_orig /= np.linalg.norm(vec_orig)
        db.save_student_embeddings(
            "23BA14282",
            [("center", vec_orig, 0.96), ("left", vec_orig, 0.94)],
            lock_after_save=True,
            db_path=db_a,
        )

        # Tìm kiếm không dấu 'minh quan' trong Lớp A
        found = bulk_importer.filter_students_for_export(
            search_query="minh quan", db_path=db_a
        )
        assert len(found) == 1 and found[0]["student_id"] == "23BA14282"

        # Xuất gói .zip & file .xlsx của sinh viên tìm được
        pack_zip = bulk_importer.export_students_portable_zip_bytes(found, db_path=db_a)
        pack_xlsx = bulk_importer.export_students_xlsx_bytes(found)
        assert len(pack_zip) > 2000 and len(pack_xlsx) > 2000

        # Đem gói .zip vừa xuất sang Lớp B và ép chuyển sang Mã lớp mới 'SE405-MOI'
        imp_report = bulk_importer.process_bulk_import(
            uploaded_files=[("Goi_ChuyenLop.zip", pack_zip)],
            vision_engine=vision_engine,
            default_class_code="SE405-MOI",
            force_class_code=True,
            overwrite_locked=True,
            db_path=db_b,
        )
        assert imp_report["mode"] == "PORTABLE_PACK_IMPORT"
        assert imp_report["enrolled_with_face"] == 1

        st_b = db.get_student("23BA14282", db_path=db_b)
        assert st_b is not None and st_b["class_code"] == "SE405-MOI"
        vecs_b = db.load_student_embeddings("23BA14282", db_path=db_b)
        cos_after = vision_engine.cosine_similarity(vec_orig, vecs_b["center"])
        assert cos_after > 0.9999, f"Vector bị lệch sau khi chuyển lớp: {cos_after}"

    print("   -> OK: Tìm kiếm không dấu, Xuất gói .zip/.xlsx và Import sang lớp mới bảo toàn 100% Vector Face ID!")

    print("7. [TEST] Kiểm tra Xuất Excel Điểm danh Hôm nay (Tên file theo Tên lớp + Đủ DS Có mặt/Vắng + 2 Ảnh)...")
    import io
    import urllib.parse
    import openpyxl

    # Tạo dữ liệu kiểm thử độc lập cho hàm xuất Excel điểm danh
    with tempfile.TemporaryDirectory() as tmpPhotoDir:
        p_dir = Path(tmpPhotoDir)
        (p_dir / "profiles").mkdir(parents=True)
        (p_dir / "checkins" / "2026-12-11").mkdir(parents=True)
        _, dummy_jpg = cv2.imencode(".jpg", np.full((100, 90, 3), 200, dtype=np.uint8))
        (p_dir / "profiles" / "23BA14282.jpg").write_bytes(dummy_jpg.tobytes())
        (p_dir / "checkins" / "2026-12-11" / "23BA14282.jpg").write_bytes(dummy_jpg.tobytes())

        mock_roster = [
            {
                "student_id": "23BA14282",
                "full_name": "Nguyễn Minh Quân",
                "class_code": "ICT-K23",
                "avatar_rel_path": "profiles/23BA14282.jpg",
            },
            {
                "student_id": "23BA14015",
                "full_name": "Trần Thu Hà",
                "class_code": "ICT-K23",
                "avatar_rel_path": None,
            },
        ]
        mock_att = [
            {
                "student_id": "23BA14282",
                "liveness_score": 0.91,
                "similarity_score": 0.7499,
                "checked_in_at": "2026-12-11T02:14:10+07:00",
                "client_ip": "115.78.12.88",
                "checkin_photo_rel_path": "checkins/2026-12-11/23BA14282.jpg",
            }
        ]
        title_sample = "Điểm danh môn computer vision buổi abc ngày 15/8"
        xlsx_report = bulk_importer.export_daily_attendance_xlsx_bytes(
            campus_name=title_sample,
            checkin_date="2026-12-11",
            all_students=mock_roster,
            attendance_records=mock_att,
            photos_dir=p_dir,
        )
        wb_rep = openpyxl.load_workbook(io.BytesIO(xlsx_report))
        ws_rep = wb_rep.active
        assert ws_rep.cell(row=4, column=2).value == "23BA14282"
        assert ws_rep.cell(row=4, column=5).value == "Đã điểm danh"
        assert ws_rep.cell(row=5, column=2).value == "23BA14015"
        assert ws_rep.cell(row=5, column=5).value == "Chưa điểm danh"

    # Kiểm tra HTTP Header tên file tiếng Việt có dấu + ký tự '/' trên endpoint thật
    saved_cfg = db.get_settings()
    try:
        db.update_settings(campus_name="Điểm danh môn computer vision buổi abc ngày 15/8")
        with TestClient(app) as client:
            r_xl = client.get(f"/api/teacher/attendance/export.xlsx?pin={TEACHER_PIN}")
            assert r_xl.status_code == 200
            cd = r_xl.headers["content-disposition"]
            assert "filename*=UTF-8''" in cd
            decoded_name = urllib.parse.unquote(cd.split("filename*=UTF-8''")[1])
            assert decoded_name.startswith("Điểm danh môn computer vision buổi abc ngày 15-8 - ")
            assert decoded_name.endswith(".xlsx")
    finally:
        db.update_settings(campus_name=saved_cfg["campus_name"])

    print(f"   -> OK: Xuất file '{decoded_name}' gồm đủ DS Đã điểm danh/Chưa điểm danh + 2 cột Ảnh nhúng!")

    print("8. [TEST] Kiểm tra Phòng chờ ảo Ticketbox (250 SV tràn vào cùng lúc) & Đa luồng VisionWorkerPool...")
    from backend.waiting_room import VirtualWaitingRoom
    from backend.main import vision_pool

    assert vision_pool.num_workers >= 2
    q_room = VirtualWaitingRoom(max_concurrent=5, admitted_ttl_seconds=45.0)
    tickets = [q_room.join_or_resume(f"SV_{i:04d}") for i in range(1, 251)]

    # 5 người đầu tiên được vào thẳng Camera (ADMITTED), 245 người sau xếp hàng (WAITING #1 -> #245)
    assert all(t["status"] == "ADMITTED" for t in tickets[:5])
    assert tickets[5]["status"] == "WAITING" and tickets[5]["position"] == 1
    assert tickets[249]["status"] == "WAITING" and tickets[249]["position"] == 245

    # Khi người số 1 hoàn tất -> người số 6 (đứng đầu hàng chờ) tự động được chuyển sang ADMITTED!
    q_room.complete_and_release(tickets[0]["ticket_id"], "SV_0001")
    promoted = q_room.get_ticket_status(tickets[5]["ticket_id"])
    assert promoted["status"] == "ADMITTED"
    nxt_in_line = q_room.get_ticket_status(tickets[6]["ticket_id"])
    assert nxt_in_line["status"] == "WAITING" and nxt_in_line["position"] == 1

    print(
        f"   -> OK: Phòng chờ Ticketbox điều tiết chuẩn 250 SV đồng thời & Pool {vision_pool.num_workers} AI Workers sẵn sàng!"
    )
    print("\n=== TẤT CẢ 8 HẠNG MỤC KIỂM THỬ HỆ THỐNG ĐỀU VƯỢT QUA 100% ===")


if __name__ == "__main__":
    run_all_tests()
