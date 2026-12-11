from __future__ import annotations

import base64
import csv
import io
import json
import re
import threading
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import openpyxl
from openpyxl.drawing.image import Image as OpenpyxlImage
from openpyxl.styles import Alignment, Font, PatternFill

from backend import database as db
from backend.vision_engine import BankingVisionEngine

try:
    from rapidocr_onnxruntime import RapidOCR
except ImportError:
    RapidOCR = None  # type: ignore[assignment,misc]


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

# Các từ khóa tiêu đề trên thẻ sinh viên cần loại trừ khi dò dòng Họ tên bằng OCR
CARD_HEADER_STOPWORDS = (
    "TRUONG",
    "DAI HOC",
    "HOC VIEN",
    "CAO DANG",
    "UNIVERSITY",
    "COLLEGE",
    "INSTITUTE",
    "THE SINH VIEN",
    "SINH VIEN",
    "STUDENT",
    "CARD",
    "KHOA",
    "FACULTY",
    "NGANH",
    "MAJOR",
    "NGAY SINH",
    "SINH NGAY",
    "DOB",
    "BIRTH",
    "NIEN KHOA",
    "COURSE",
    "HAN SU DUNG",
    "VALID",
    "BO GIAO DUC",
    "CONG HOA",
    "DOC LAP",
)

_ocr_lock = threading.Lock()
_ocr_instance: Any = None


def _get_ocr() -> Any:
    global _ocr_instance
    if RapidOCR is None:
        return None
    if _ocr_instance is None:
        with _ocr_lock:
            if _ocr_instance is None:
                _ocr_instance = RapidOCR()
    return _ocr_instance


def strip_accents(text: str) -> str:
    norm = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in norm if unicodedata.category(ch) != "Mn")


def normalize_header_key(text: str) -> str:
    ascii_str = strip_accents(str(text or "")).lower()
    return re.sub(r"[^a-z0-9]", "", ascii_str)


def decode_image_bytes(raw_bytes: bytes) -> np.ndarray:
    buf = np.frombuffer(raw_bytes, dtype=np.uint8)
    bgr = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if bgr is None or bgr.size == 0:
        raise ValueError("Không thể đọc định dạng file ảnh.")
    return bgr


def filter_students_for_export(
    student_ids: list[str] | None = None,
    class_filter: str | None = None,
    search_query: str | None = None,
    db_path: Path = db.DB_PATH,
) -> list[dict[str, Any]]:
    """Lọc sinh viên để xuất hồ sơ: theo danh sách tích chọn cụ thể, hoặc theo bộ lọc Lớp + Tìm kiếm tên/MSSV không dấu."""
    all_students = db.list_students(db_path=db_path)
    if student_ids:
        wanted = {s.strip().upper() for s in student_ids if s.strip()}
        return [st for st in all_students if st["student_id"].upper() in wanted]

    filtered = all_students
    if class_filter and class_filter.strip() and class_filter.strip().upper() != "ALL":
        target_cls = class_filter.strip().upper()
        filtered = [st for st in filtered if st["class_code"].upper() == target_cls]

    if search_query and search_query.strip():
        q_norm = strip_accents(search_query.strip()).lower()
        filtered = [
            st
            for st in filtered
            if q_norm in strip_accents(st["student_id"]).lower()
            or q_norm in strip_accents(st["full_name"]).lower()
            or q_norm in strip_accents(st["class_code"]).lower()
        ]
    return filtered


def export_students_xlsx_bytes(
    students: list[dict[str, Any]],
    embed_photos: bool = True,
    photos_dir: Path = db.PHOTOS_DIR,
) -> bytes:
    """Xuất file Excel (.xlsx) đầy đủ thông tin sinh viên kèm ảnh chân dung nhúng trực tiếp vào từng dòng."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "HoSoSinhVien"

    headers = [
        "MSSV",
        "Họ và tên",
        "Lớp",
        "Ảnh hồ sơ",
        "Tên file ảnh",
        "Trạng thái Face ID",
        "Ngày đăng ký",
    ]
    ws.append(headers)

    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center", horizontal="center")

    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 28
    ws.column_dimensions["C"].width = 14
    ws.column_dimensions["D"].width = 14
    ws.column_dimensions["E"].width = 30
    ws.column_dimensions["F"].width = 20
    ws.column_dimensions["G"].width = 22

    # Giữ tham chiếu BytesIO không bị GC trước khi wb.save() chạy
    img_streams: list[io.BytesIO] = []

    for idx, st in enumerate(students, start=2):
        sid = st["student_id"]
        safe_photo_name = f"{sid} - {st['full_name']}.jpg"
        has_face = int(st.get("vector_count", 0)) > 0
        status_txt = "Đã có Face ID" if has_face else "Chưa có Face ID"

        ws.append(
            [
                sid,
                st["full_name"],
                st["class_code"],
                "",
                safe_photo_name if st.get("avatar_rel_path") else "",
                status_txt,
                st.get("enrolled_at") or "",
            ]
        )
        for col_i in range(1, len(headers) + 1):
            ws.cell(row=idx, column=col_i).alignment = Alignment(vertical="center")

        rel_avatar = st.get("avatar_rel_path")
        if embed_photos and rel_avatar:
            img_file = photos_dir / rel_avatar
            if img_file.is_file():
                try:
                    bio = io.BytesIO(img_file.read_bytes())
                    img_streams.append(bio)
                    xl_img = OpenpyxlImage(bio)
                    xl_img.width = 64
                    xl_img.height = 64
                    ws.row_dimensions[idx].height = 54
                    ws.add_image(xl_img, f"D{idx}")
                except Exception:
                    pass

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def export_students_portable_zip_bytes(
    students: list[dict[str, Any]],
    db_path: Path = db.DB_PATH,
    photos_dir: Path = db.PHOTOS_DIR,
) -> bytes:
    """
    Đóng gói toàn bộ thông tin sinh viên ra 1 file .zip di động để đem sang lớp học khác Import 1 chạm:
    - DanhSach_SinhVien.xlsx (bảng Excel có nhúng sẵn ảnh)
    - photos/<MSSV> - <Họ tên>.jpg (toàn bộ ảnh hồ sơ gốc rõ nét)
    - smartclass_vectors.json (lưu nguyên vẹn 100% vector Face ID đa góc 128D không suy hao)
    """
    xlsx_data = export_students_xlsx_bytes(students, embed_photos=True, photos_dir=photos_dir)

    manifest_students: list[dict[str, Any]] = []
    out_zip = io.BytesIO()

    with zipfile.ZipFile(out_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("DanhSach_SinhVien.xlsx", xlsx_data)

        for st in students:
            sid = st["student_id"]
            clean_name = re.sub(r'[\\/:*?"<>|]+', "_", st["full_name"]).strip()
            photo_arcname = ""
            rel_avatar = st.get("avatar_rel_path")
            if rel_avatar:
                p_file = photos_dir / rel_avatar
                if p_file.is_file():
                    photo_arcname = f"photos/{sid} - {clean_name}.jpg"
                    zf.writestr(photo_arcname, p_file.read_bytes())

            # Lưu nguyên vẹn toàn bộ các góc vector Face ID (center, left, right, id_card)
            raw_vecs = db.load_student_embeddings(sid, db_path=db_path)
            encoded_poses: dict[str, str] = {}
            for pose_label, vec in raw_vecs.items():
                if pose_label == "centroid":
                    continue
                encoded_poses[pose_label] = base64.b64encode(
                    np.asarray(vec, dtype=np.float32).tobytes()
                ).decode("ascii")
            # Trường hợp chỉ có duy nhất centroid
            if not encoded_poses and "centroid" in raw_vecs:
                encoded_poses["id_card"] = base64.b64encode(
                    np.asarray(raw_vecs["centroid"], dtype=np.float32).tobytes()
                ).decode("ascii")

            manifest_students.append(
                {
                    "student_id": sid,
                    "full_name": st["full_name"],
                    "class_code": st["class_code"],
                    "is_face_locked": int(st.get("is_face_locked", 1)),
                    "photo_file": photo_arcname,
                    "pose_vectors_b64": encoded_poses,
                }
            )

        manifest = {
            "format": "SMARTCLASS_PORTABLE_PACK_V1",
            "exported_count": len(manifest_students),
            "students": manifest_students,
        }
        zf.writestr(
            "smartclass_vectors.json",
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )

    return out_zip.getvalue()


def sanitize_windows_filename(raw_title: str) -> str:
    """Làm sạch các ký tự cấm của Windows (/ \\ : * ? \" < > |) nhưng giữ nguyên tiếng Việt có dấu."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "-", (raw_title or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-_")
    return cleaned or "DiemDanh"


def export_daily_attendance_xlsx_bytes(
    campus_name: str,
    checkin_date: str,
    all_students: list[dict[str, Any]],
    attendance_records: list[dict[str, Any]],
    photos_dir: Path = db.PHOTOS_DIR,
) -> bytes:
    """
    Xuất báo cáo Excel (.xlsx) toàn bộ danh sách lớp trong ngày:
    - Hiển thị cả sinh viên Đã điểm danh lẫn Chưa điểm danh.
    - Nhúng trực tiếp cả Ảnh thẻ gốc (cột F) và Ảnh chính diện điểm danh hôm đó (cột G) vào từng dòng.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "DiemDanh"

    att_by_sid: dict[str, dict[str, Any]] = {
        str(r["student_id"]).upper(): r for r in attendance_records
    }
    present_count = sum(
        1 for st in all_students if str(st["student_id"]).upper() in att_by_sid
    )
    absent_count = max(0, len(all_students) - present_count)

    # Dòng 1 & 2: Tiêu đề lớp học / cổng điểm danh + Thống kê tổng quan
    ws.merge_cells("A1:K1")
    title_cell = ws.cell(row=1, column=1, value=f"{campus_name} — Ngày {checkin_date}")
    title_cell.font = Font(size=13, bold=True, color="0F172A")
    title_cell.alignment = Alignment(vertical="center", horizontal="left")
    ws.row_dimensions[1].height = 26

    ws.merge_cells("A2:K2")
    sub_cell = ws.cell(
        row=2,
        column=1,
        value=f"Tổng danh sách: {len(all_students)} sinh viên  |  Đã điểm danh: {present_count}  |  Chưa điểm danh: {absent_count}",
    )
    sub_cell.font = Font(size=10, italic=True, color="475569")
    sub_cell.alignment = Alignment(vertical="center", horizontal="left")
    ws.row_dimensions[2].height = 20

    # Dòng 3: Header bảng
    headers = [
        "STT",
        "MSSV",
        "Họ và tên",
        "Lớp",
        "Trạng thái điểm danh",
        "Ảnh thẻ gốc",
        "Ảnh điểm danh hôm nay",
        "Giờ điểm danh",
        "Độ tin cậy (%)",
        "Độ khớp Face ID",
        "IP Thiết bị",
    ]
    header_row = 3
    for col_idx, text in enumerate(headers, start=1):
        c = ws.cell(row=header_row, column=col_idx, value=text)
        c.fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
        c.font = Font(color="FFFFFF", bold=True, size=10)
        c.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
    ws.row_dimensions[header_row].height = 28

    col_widths = {
        "A": 7,
        "B": 15,
        "C": 26,
        "D": 13,
        "E": 20,
        "F": 14,
        "G": 16,
        "H": 16,
        "I": 15,
        "J": 15,
        "K": 22,
    }
    for col_letter, width in col_widths.items():
        ws.column_dimensions[col_letter].width = width

    present_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    present_font = Font(color="166534", bold=True)
    absent_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
    absent_font = Font(color="991B1B", bold=True)

    img_streams: list[io.BytesIO] = []

    def _embed_cell_photo(rel_path: str | None, cell_coord: str, row_num: int) -> None:
        if not rel_path:
            return
        p_file = photos_dir / rel_path
        if not p_file.is_file():
            return
        try:
            bio = io.BytesIO(p_file.read_bytes())
            img_streams.append(bio)
            xl_img = OpenpyxlImage(bio)
            xl_img.width = 64
            xl_img.height = 64
            ws.row_dimensions[row_num].height = 56
            ws.add_image(xl_img, cell_coord)
        except Exception:
            pass

    for idx, st in enumerate(all_students, start=1):
        row_num = header_row + idx
        sid = str(st["student_id"]).upper()
        rec = att_by_sid.get(sid)
        is_present = rec is not None

        time_str = ""
        liveness_pct = ""
        sim_val = ""
        ip_val = ""
        if rec is not None:
            raw_t = str(rec.get("checked_in_at") or "")
            time_str = raw_t.split("T")[1][:8] if "T" in raw_t else raw_t
            liveness_pct = f"{float(rec['liveness_score']) * 100:.1f}%"
            sim_val = f"{float(rec['similarity_score']):.4f}"
            ip_val = str(rec.get("client_ip") or "")

        row_values = [
            idx,
            sid,
            st["full_name"],
            st["class_code"],
            "Đã điểm danh" if is_present else "Chưa điểm danh",
            "",
            "",
            time_str,
            liveness_pct,
            sim_val,
            ip_val,
        ]
        for col_i, val in enumerate(row_values, start=1):
            cell = ws.cell(row=row_num, column=col_i, value=val)
            horiz = "center" if col_i in (1, 2, 4, 5, 8, 9, 10) else "left"
            cell.alignment = Alignment(vertical="center", horizontal=horiz)

        status_cell = ws.cell(row=row_num, column=5)
        if is_present:
            status_cell.fill = present_fill
            status_cell.font = present_font
        else:
            status_cell.fill = absent_fill
            status_cell.font = absent_font

        ws.row_dimensions[row_num].height = 24
        # Cột F: Ảnh thẻ / Hồ sơ gốc
        _embed_cell_photo(st.get("avatar_rel_path"), f"F{row_num}", row_num)
        # Cột G: Ảnh chính diện điểm danh ngày hôm đó
        if rec is not None:
            _embed_cell_photo(rec.get("checkin_photo_rel_path"), f"G{row_num}", row_num)

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def generate_sample_excel_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "DanhSachSinhVien"

    headers = ["MSSV", "Họ và tên", "Lớp", "Tên file ảnh thẻ (tùy chọn)"]
    ws.append(headers)

    header_fill = PatternFill(start_color="1D4ED8", end_color="1D4ED8", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font

    sample_rows = [
        ["23BA14282", "Nguyễn Minh Quân", "ICT-K23", "23BA14282.jpg"],
        ["23BA14015", "Trần Thu Hà", "ICT-K23", "23BA14015.jpg"],
        ["23BA14108", "Lê Hoàng Nam", "ICT-K23", "23BA14108.jpg"],
    ]
    for r in sample_rows:
        ws.append(r)

    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 28
    ws.column_dimensions["C"].width = 14
    ws.column_dimensions["D"].width = 28

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def parse_student_from_filename(filename: str) -> tuple[str | None, str | None, str | None]:
    """
    Tách thông minh MSSV, Họ tên (và Lớp nếu có) từ tên file ảnh:
    Hỗ trợ:
      - '23BA14282 - Nguyễn Minh Quân.jpg'
      - '23BA14282_Nguyen_Minh_Quan_ICT-K23.png'
      - 'Nguyễn Minh Quân - 20215432.jpeg'
      - '23BA14282.jpg' (chỉ có MSSV)
    """
    stem = Path(filename).stem.strip()
    if not stem:
        return None, None, None

    # Loại bỏ các tiền tố tên ảnh rác tự động của điện thoại/máy ảnh như IMG_1234, DSC_0012, Screenshot...
    upper_stem = stem.upper()
    if re.fullmatch(r"(?:IMG|DSC|PHOTO|IMAGE|PIC|SCREENSHOT|Z\d+)[\s_-]*\d+", upper_stem):
        return None, None, None

    parts = [p.strip() for p in re.split(r"[\s_\-]+", stem) if p.strip()]
    sid: str | None = None
    sid_idx: int = -1

    # Tìm token giống Mã sinh viên đại học (dài 5-16 ký tự chữ/số không dấu, chứa ít nhất 3 chữ số: VD 23BA14282, B20DCCN001, 20225102)
    for idx, tok in enumerate(parts):
        clean_tok = tok.upper()
        if (
            re.fullmatch(r"[A-Z0-9]{5,16}", clean_tok)
            and sum(ch.isdigit() for ch in clean_tok) >= 3
        ):
            sid = clean_tok
            sid_idx = idx
            break

    if sid is None:
        return None, None, None

    remaining = [p for i, p in enumerate(parts) if i != sid_idx]
    class_code: str | None = None
    name_tokens: list[str] = []

    for tok in remaining:
        # Nếu token phụ có chứa số (VD: K23, ICT23) -> khả năng là mã lớp
        if any(ch.isdigit() for ch in tok) and len(name_tokens) >= 2:
            class_code = tok.upper()
        else:
            # Tách CamelCase không dấu nếu người dùng viết liền 'NguyenMinhQuan'
            split_camel = re.sub(r"([a-z])([A-Z])", r"\1 \2", tok)
            name_tokens.append(split_camel)

    full_name = " ".join(name_tokens).strip() or None
    return sid, full_name, class_code


def parse_student_from_card_ocr(bgr: np.ndarray) -> tuple[str | None, str | None, str | None]:
    """
    Dùng AI OCR (RapidOCR ONNX) đọc trực tiếp chữ in trên Ảnh chụp Thẻ Sinh Viên
    khi tên file chỉ là IMG_0001.jpg mà thông tin Họ tên + MSSV nằm bên trong bức ảnh.
    """
    ocr = _get_ocr()
    if ocr is None:
        return None, None, None

    try:
        result, _ = ocr(bgr)
    except Exception:
        return None, None, None

    if not result:
        return None, None, None

    # Sắp xếp các dòng chữ đọc được theo tọa độ Y từ trên xuống dưới
    lines: list[str] = []
    sorted_items = sorted(result, key=lambda item: float(item[0][0][1]))
    for item in sorted_items:
        txt = str(item[1]).strip()
        if txt:
            lines.append(txt)

    full_text = "\n".join(lines)
    sid: str | None = None
    full_name: str | None = None
    class_code: str | None = None

    # 1. Tìm MSSV có nhãn đi trước (MSSV: 23BA14282, Mã SV: ..., ID: ...)
    m_sid_labeled = re.search(
        r"(?:MSSV|MÃ\s*SV|MA\s*SV|MÃ\s*SỐ\s*SV|STUDENT\s*ID|ID\s*NO|ID)\s*[:\.\-]?\s*([A-Z0-9]{5,15})",
        strip_accents(full_text).upper(),
    )
    if m_sid_labeled:
        cand = m_sid_labeled.group(1).strip()
        if any(c.isdigit() for c in cand):
            sid = cand

    # Dự phòng tìm mã định dạng MSSV đứng độc lập (tránh nhầm năm niên khóa 2023-2027 hay ngày sinh)
    if sid is None:
        for ln in lines:
            clean_ln = strip_accents(ln).upper()
            if re.search(r"\d{1,2}[/\-\.]\d{1,2}[/\-\.]\d{2,4}", clean_ln):
                continue
            if re.search(r"20\d{2}\s*[\-–]\s*20\d{2}", clean_ln):
                continue
            for m in re.finditer(r"\b([A-Z0-9]{6,15})\b", clean_ln):
                cand = m.group(1)
                if sum(c.isdigit() for c in cand) >= 4:
                    sid = cand
                    break
            if sid:
                break

    # 2. Tìm Họ và tên có nhãn đi trước (Họ và tên: Nguyễn Minh Quân / Name: ...)
    for idx, ln in enumerate(lines):
        ascii_up = strip_accents(ln).upper()
        m_name = re.match(
            r"^(?:HO\s*VA\s*TEN|HO\s*TEN|TEN\s*SV|FULL\s*NAME|NAME)\s*[:\.\-]?\s*(.*)$",
            ascii_up,
        )
        if m_name:
            # Lấy phần sau dấu ':' trên chuỗi gốc có dấu tiếng Việt
            colon_split = re.split(r"[:\-]", ln, maxsplit=1)
            tail = colon_split[1].strip() if len(colon_split) > 1 else ""
            if len(tail) >= 3 and not any(ch.isdigit() for ch in tail):
                full_name = tail
                break
            # Nếu nhãn 'Họ và tên:' nằm 1 dòng và tên thật nằm ở dòng ngay kế dưới
            if idx + 1 < len(lines):
                nxt = lines[idx + 1].strip()
                if len(nxt) >= 4 and not any(ch.isdigit() for ch in nxt):
                    full_name = nxt
                    break

        m_cls = re.match(r"^(?:LOP|MA\s*LOP|CLASS)\s*[:\.\-]?\s*([A-Z0-9\-_]{3,18})$", ascii_up)
        if m_cls and not class_code:
            class_code = m_cls.group(1).strip()

    # Dự phòng tìm dòng Họ tên người Việt (2-5 từ chữ cái, không chứa từ khóa tên Trường/Khoa/Thẻ)
    if full_name is None:
        for ln in lines:
            clean_ln = ln.strip()
            ascii_up = strip_accents(clean_ln).upper()
            if any(ch.isdigit() for ch in ascii_up):
                continue
            if any(stop in ascii_up for stop in CARD_HEADER_STOPWORDS):
                continue
            words = [w for w in re.split(r"\s+", clean_ln) if w]
            if 2 <= len(words) <= 5 and all(re.fullmatch(r"[A-Za-zÀ-ỹ\.]+", w) for w in words):
                full_name = clean_ln.title() if clean_ln.isupper() else clean_ln
                break

    return sid, full_name, class_code


def _extract_in_cell_images_ooxml(xlsx_bytes: bytes) -> dict[int, bytes]:
    """
    Đọc ảnh chèn bằng tính năng 'Insert image IN cell' (Chèn ảnh VÀO TRONG ô) của Google Sheets, Excel 365 & WPS:
    1) Chuẩn RichData (vm="1" -> xl/richData/richValueRel.xml -> xl/media/imageX.*)
    2) Chuẩn CellImages (_xlfn.DISPIMG("ID_...",1) -> xl/cellimages.xml -> xl/media/imageX.*)
    """
    row_to_img: dict[int, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
            names = set(zf.namelist())
            if "xl/worksheets/sheet1.xml" not in names:
                return row_to_img

            sheet_xml_bytes = zf.read("xl/worksheets/sheet1.xml")
            sheet_root = ET.fromstring(sheet_xml_bytes)

            # --- NHÁNH A: Chuẩn RichData (Excel 365 & Google Sheets mới) ---
            if (
                "xl/richData/richValueRel.xml" in names
                and "xl/richData/_rels/richValueRel.xml.rels" in names
            ):
                rels_root = ET.fromstring(zf.read("xl/richData/_rels/richValueRel.xml.rels"))
                rid_to_target: dict[str, str] = {}
                for rel in rels_root:
                    rid = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "")
                    if rid and target:
                        rid_to_target[rid] = "xl/" + target.lstrip("./").replace("../", "")

                rv_rel_root = ET.fromstring(zf.read("xl/richData/richValueRel.xml"))
                ordered_targets: list[str] = []
                for elem in rv_rel_root.iter():
                    for attr_name, attr_val in elem.attrib.items():
                        if attr_name.endswith("id") and attr_val in rid_to_target:
                            ordered_targets.append(rid_to_target[attr_val])

                if ordered_targets:
                    for cell_el in sheet_root.iter():
                        if not cell_el.tag.endswith("c"):
                            continue
                        vm_str = cell_el.attrib.get("vm")
                        cell_ref = cell_el.attrib.get("r", "")
                        if not vm_str or not cell_ref:
                            continue
                        m_row = re.search(r"(\d+)$", cell_ref)
                        if m_row:
                            row_num = int(m_row.group(1))
                            vm_idx = int(vm_str) - 1
                            if 0 <= vm_idx < len(ordered_targets):
                                media_path = ordered_targets[vm_idx]
                                if media_path in names:
                                    row_to_img[row_num] = zf.read(media_path)

            # --- NHÁNH B: Chuẩn xl/cellimages.xml + DISPIMG("ID_...") (Google Sheets / WPS) ---
            if (
                not row_to_img
                and "xl/cellimages.xml" in names
                and "xl/_rels/cellimages.xml.rels" in names
            ):
                c_rels = ET.fromstring(zf.read("xl/_rels/cellimages.xml.rels"))
                cid_to_media: dict[str, str] = {}
                for rel in c_rels:
                    rid = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "")
                    if rid and target:
                        cid_to_media[rid] = "xl/" + target.lstrip("./").replace("../", "")

                c_xml = ET.fromstring(zf.read("xl/cellimages.xml"))
                disp_id_to_media: dict[str, str] = {}
                for pic in c_xml.iter():
                    if pic.tag.endswith("pic"):
                        pic_name = ""
                        embed_rid = ""
                        for sub in pic.iter():
                            if sub.tag.endswith("cNvPr") and sub.attrib.get("name"):
                                pic_name = sub.attrib["name"]
                            if sub.tag.endswith("blip"):
                                for k, v in sub.attrib.items():
                                    if k.endswith("embed"):
                                        embed_rid = v
                        if pic_name and embed_rid in cid_to_media:
                            disp_id_to_media[pic_name] = cid_to_media[embed_rid]

                for cell_el in sheet_root.iter():
                    if not cell_el.tag.endswith("c"):
                        continue
                    cell_ref = cell_el.attrib.get("r", "")
                    m_row = re.search(r"(\d+)$", cell_ref)
                    if not m_row:
                        continue
                    cell_text = "".join(cell_el.itertext())
                    m_disp = re.search(r'DISPIMG\("([^"]+)"', cell_text)
                    if m_disp:
                        img_id = m_disp.group(1)
                        media_path = disp_id_to_media.get(img_id, "")
                        if media_path in names:
                            row_to_img[int(m_row.group(1))] = zf.read(media_path)

            # --- NHÁNH C: Dự phòng cho biến thể Google Sheets xuất <v>#VALUE!</v> kèm xl/media/image* ---
            if not row_to_img:
                media_files = sorted(
                    [n for n in names if n.startswith("xl/media/") and Path(n).suffix.lower() in IMAGE_EXTENSIONS],
                    key=lambda s: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)],
                )
                if media_files:
                    placeholder_rows: list[int] = []
                    for cell_el in sheet_root.iter():
                        if not cell_el.tag.endswith("c"):
                            continue
                        cell_ref = cell_el.attrib.get("r", "")
                        m_row = re.search(r"(\d+)$", cell_ref)
                        if not m_row:
                            continue
                        val_txt = "".join(cell_el.itertext()).strip()
                        if val_txt == "#VALUE!" or cell_el.attrib.get("vm"):
                            r_num = int(m_row.group(1))
                            if r_num not in placeholder_rows:
                                placeholder_rows.append(r_num)
                    for r_num, m_path in zip(placeholder_rows, media_files):
                        row_to_img[r_num] = zf.read(m_path)
    except Exception:
        pass
    return row_to_img


def _extract_roster_from_xlsx(xlsx_bytes: bytes) -> list[dict[str, Any]]:
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    ws = wb.active
    if ws is None:
        return []

    # 1. Thu thập ảnh chèn kiểu 'Insert image IN cell' (Google Sheets / Excel 365 RichData)
    embedded_by_row: dict[int, bytes] = _extract_in_cell_images_ooxml(xlsx_bytes)

    # 2. Thu thập ảnh chèn kiểu 'Insert image OVER cells' (floating drawing neo góc trên-trái tại dòng đó)
    for img in getattr(ws, "_images", []):
        try:
            anchor = getattr(img, "anchor", None)
            from_marker = getattr(anchor, "_from", None)
            if from_marker is not None:
                excel_row_1based = int(from_marker.row) + 1
                img_data = img._data()
                if img_data:
                    embedded_by_row[excel_row_1based] = img_data
        except Exception:
            continue

    rows_iter = list(ws.iter_rows(values_only=True))
    if not rows_iter:
        return []

    header_row_idx = 1
    col_map: dict[str, int] = {}
    for r_idx, row_vals in enumerate(rows_iter[:10], start=1):
        norm_cols = [normalize_header_key(v) for v in row_vals]
        has_sid = any(
            k in ("mssv", "masv", "masinhvien", "masosinhvien", "studentid", "id", "code")
            for k in norm_cols
        )
        if has_sid:
            header_row_idx = r_idx
            for c_idx, k in enumerate(norm_cols):
                if k in ("mssv", "masv", "masinhvien", "masosinhvien", "studentid", "id", "code") and "sid" not in col_map:
                    col_map["sid"] = c_idx
                elif k in ("hoten", "hovaten", "tensv", "tensinhvien", "fullname", "name", "ten") and "name" not in col_map:
                    col_map["name"] = c_idx
                elif k in ("lop", "malop", "lophoc", "class", "classcode") and "class" not in col_map:
                    col_map["class"] = c_idx
                elif any(p in k for p in ("anh", "hinh", "photo", "image", "avatar")) and "photo" not in col_map:
                    col_map["photo"] = c_idx
            break

    # Nếu file Excel không có dòng tiêu đề, mặc định cột A = MSSV, cột B = Họ tên, cột C = Lớp
    start_data_row = header_row_idx + 1
    if "sid" not in col_map:
        col_map = {"sid": 0, "name": 1, "class": 2}
        start_data_row = 1

    entries: list[dict[str, Any]] = []
    for r_idx in range(start_data_row, len(rows_iter) + 1):
        vals = rows_iter[r_idx - 1]
        if not vals:
            continue
        raw_sid = vals[col_map["sid"]] if col_map["sid"] < len(vals) else None
        if raw_sid is None or str(raw_sid).strip() == "":
            continue
        sid = str(raw_sid).strip().upper()
        # Bỏ qua nếu là số thực .0 do Excel format số (VD: 20215432.0)
        if sid.endswith(".0") and sid[:-2].isdigit():
            sid = sid[:-2]

        raw_name = (
            vals[col_map["name"]]
            if ("name" in col_map and col_map["name"] < len(vals))
            else ""
        )
        full_name = str(raw_name or "").strip() or f"Sinh viên {sid}"

        raw_cls = (
            vals[col_map["class"]]
            if ("class" in col_map and col_map["class"] < len(vals))
            else "ICT-K23"
        )
        class_code = str(raw_cls or "ICT-K23").strip().upper() or "ICT-K23"

        photo_ref = (
            str(vals[col_map["photo"]] or "").strip()
            if ("photo" in col_map and col_map["photo"] < len(vals))
            else ""
        )

        entries.append(
            {
                "student_id": sid,
                "full_name": full_name,
                "class_code": class_code,
                "photo_ref": photo_ref,
                "embedded_photo": embedded_by_row.get(r_idx),
            }
        )
    return entries


def _extract_roster_from_csv(csv_bytes: bytes) -> list[dict[str, Any]]:
    text = csv_bytes.decode("utf-8-sig", errors="replace")
    reader = list(csv.reader(io.StringIO(text)))
    if not reader:
        return []

    norm_cols = [normalize_header_key(c) for c in reader[0]]
    col_map: dict[str, int] = {}
    start_idx = 1
    for c_idx, k in enumerate(norm_cols):
        if k in ("mssv", "masv", "masinhvien", "masosinhvien", "studentid", "id", "code") and "sid" not in col_map:
            col_map["sid"] = c_idx
        elif k in ("hoten", "hovaten", "tensv", "tensinhvien", "fullname", "name", "ten") and "name" not in col_map:
            col_map["name"] = c_idx
        elif k in ("lop", "malop", "lophoc", "class", "classcode") and "class" not in col_map:
            col_map["class"] = c_idx
        elif any(p in k for p in ("anh", "hinh", "photo", "image", "avatar")) and "photo" not in col_map:
            col_map["photo"] = c_idx

    if "sid" not in col_map:
        col_map = {"sid": 0, "name": 1, "class": 2}
        start_idx = 0

    entries: list[dict[str, Any]] = []
    for vals in reader[start_idx:]:
        if not vals or col_map["sid"] >= len(vals):
            continue
        sid = vals[col_map["sid"]].strip().upper()
        if not sid:
            continue
        full_name = (
            vals[col_map["name"]].strip()
            if ("name" in col_map and col_map["name"] < len(vals))
            else ""
        ) or f"Sinh viên {sid}"
        class_code = (
            vals[col_map["class"]].strip().upper()
            if ("class" in col_map and col_map["class"] < len(vals) and vals[col_map["class"]].strip())
            else "ICT-K23"
        )
        photo_ref = (
            vals[col_map["photo"]].strip()
            if ("photo" in col_map and col_map["photo"] < len(vals))
            else ""
        )
        entries.append(
            {
                "student_id": sid,
                "full_name": full_name,
                "class_code": class_code,
                "photo_ref": photo_ref,
                "embedded_photo": None,
            }
        )
    return entries


def process_bulk_import(
    uploaded_files: list[tuple[str, bytes]],
    vision_engine: BankingVisionEngine,
    default_class_code: str = "ICT-K23",
    force_class_code: bool = False,
    overwrite_locked: bool = True,
    db_path: Path = db.DB_PATH,
) -> dict[str, Any]:
    """
    Xử lý nhập hàng loạt tốc độ cao cho hàng trăm sinh viên trong 1 lần tải lên:
    - Nếu phát hiện Gói Hồ sơ Di động (smartclass_vectors.json trong .zip) xuất từ lớp khác:
      khôi phục nguyên vẹn 100% Họ tên, MSSV, Ảnh gốc và toàn bộ Vector Face ID đa góc trong tích tắc
      (hỗ trợ chuyển sang Mã lớp mới khi force_class_code=True).
    - Tự giải nén mọi file .zip đi kèm.
    - Nếu có file Excel (.xlsx / .csv): nhập danh sách + bóc ảnh nhúng trong ô Excel + tự ghép file ảnh thẻ rời theo MSSV.
    - Nếu chỉ tải lên hàng trăm file ảnh thẻ: tách MSSV & Họ tên từ Tên file hoặc dùng AI OCR đọc trên Thẻ Sinh Viên.
    """
    roster_entries: list[dict[str, Any]] = []
    image_pool: list[tuple[str, bytes]] = []
    portable_manifests: list[tuple[dict[str, Any], dict[str, bytes]]] = []

    for fname, content in uploaded_files:
        if not fname or not content:
            continue
        ext = Path(fname).suffix.lower()
        if ext == ".json":
            try:
                parsed = json.loads(content.decode("utf-8"))
                if parsed.get("format") == "SMARTCLASS_PORTABLE_PACK_V1":
                    portable_manifests.append((parsed, {}))
            except Exception:
                pass
        elif ext == ".xlsx":
            roster_entries.extend(_extract_roster_from_xlsx(content))
        elif ext == ".csv":
            roster_entries.extend(_extract_roster_from_csv(content))
        elif ext == ".zip":
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                names_set = set(zf.namelist())
                if "smartclass_vectors.json" in names_set:
                    manifest_data = json.loads(
                        zf.read("smartclass_vectors.json").decode("utf-8")
                    )
                    zip_files_map: dict[str, bytes] = {}
                    for zinfo in zf.infolist():
                        if not zinfo.is_dir():
                            zip_files_map[zinfo.filename] = zf.read(zinfo)
                    portable_manifests.append((manifest_data, zip_files_map))
                    continue

                for zinfo in zf.infolist():
                    if zinfo.is_dir() or "__MACOSX" in zinfo.filename:
                        continue
                    zname = Path(zinfo.filename).name
                    if zname.startswith("."):
                        continue
                    zext = Path(zname).suffix.lower()
                    if zext in IMAGE_EXTENSIONS:
                        image_pool.append((zname, zf.read(zinfo)))
                    elif zext == ".xlsx":
                        roster_entries.extend(_extract_roster_from_xlsx(zf.read(zinfo)))
                    elif zext == ".csv":
                        roster_entries.extend(_extract_roster_from_csv(zf.read(zinfo)))
        elif ext in IMAGE_EXTENSIONS:
            image_pool.append((Path(fname).name, content))

    enrolled_face_count = 0
    roster_only_count = 0
    skipped_locked_count = 0
    errors: list[str] = []
    base_order = db.get_next_import_order_base(db_path=db_path)

    # ------------------------------------------------------------------
    # LUỒNG 0: GÓI HỒ SƠ DI ĐỘNG XUẤT TỪ LỚP KHÁC (KHÔI PHỤC NGUYÊN VECTOR 100%)
    # ------------------------------------------------------------------
    if portable_manifests:
        total_pack_items = 0
        for manifest_obj, zip_map in portable_manifests:
            for item in manifest_obj.get("students", []):
                row_order = base_order + total_pack_items
                total_pack_items += 1
                sid = str(item["student_id"]).strip().upper()
                full_name = str(item["full_name"]).strip()
                target_cls = (
                    default_class_code
                    if force_class_code
                    else (str(item.get("class_code") or "").strip().upper() or default_class_code)
                )

                existing = db.get_student(sid, db_path=db_path)
                db.upsert_student(
                    sid,
                    full_name,
                    target_cls,
                    import_order=row_order,
                    db_path=db_path,
                )

                pose_b64_map: dict[str, str] = item.get("pose_vectors_b64") or {}
                photo_arc = item.get("photo_file") or ""
                photo_bytes = zip_map.get(photo_arc) if photo_arc else None

                if not pose_b64_map and photo_bytes is None:
                    roster_only_count += 1
                    continue

                if existing and int(existing["is_face_locked"]) == 1 and not overwrite_locked:
                    skipped_locked_count += 1
                    continue

                avatar_rel: str | None = None
                if photo_bytes:
                    avatar_rel = db.save_profile_photo_bytes(sid, photo_bytes)

                if pose_b64_map:
                    restored_poses: list[tuple[str, np.ndarray, float]] = []
                    for p_label, b64_str in pose_b64_map.items():
                        vec = np.frombuffer(base64.b64decode(b64_str), dtype=np.float32).copy()
                        if vec.size > 0:
                            restored_poses.append((p_label, vec, 1.0))
                    if restored_poses:
                        db.save_student_embeddings(
                            sid,
                            restored_poses,
                            lock_after_save=True,
                            avatar_rel_path=avatar_rel,
                            db_path=db_path,
                        )
                        enrolled_face_count += 1
                        continue

                # Dự phòng nếu trong gói chỉ có ảnh mà không có sẵn vector
                if photo_bytes:
                    try:
                        bgr = decode_image_bytes(photo_bytes)
                        emb, avatar_jpg, conf = vision_engine.extract_id_card_face(bgr)
                        avatar_rel = db.save_profile_photo_bytes(sid, avatar_jpg)
                        db.save_student_embeddings(
                            sid,
                            [("id_card", emb, conf)],
                            lock_after_save=True,
                            avatar_rel_path=avatar_rel,
                            db_path=db_path,
                        )
                        enrolled_face_count += 1
                    except Exception as exc:
                        errors.append(f"{sid}: {exc}")

        return {
            "mode": "PORTABLE_PACK_IMPORT",
            "total_records": total_pack_items,
            "enrolled_with_face": enrolled_face_count,
            "roster_only_no_photo": roster_only_count,
            "skipped_locked": skipped_locked_count,
            "errors": errors[:30],
        }

    # ------------------------------------------------------------------
    # LUỒNG 1: CÓ FILE EXCEL / CSV (+ Ảnh nhúng hoặc Ảnh rời/ZIP đi kèm)
    # ------------------------------------------------------------------
    if roster_entries:
        # Lập chỉ mục ảnh rời theo tên file chuẩn hóa và theo MSSV tách từ tên file
        by_exact_name: dict[str, bytes] = {}
        by_parsed_sid: dict[str, bytes] = {}
        for img_name, img_bytes in image_pool:
            by_exact_name[img_name.lower()] = img_bytes
            by_exact_name[Path(img_name).stem.lower()] = img_bytes
            psid, _, _ = parse_student_from_filename(img_name)
            if psid:
                by_parsed_sid[psid.upper()] = img_bytes

        for idx, entry in enumerate(roster_entries):
            sid = entry["student_id"]
            full_name = entry["full_name"]
            cls_code = (
                default_class_code
                if force_class_code
                else (entry["class_code"] or default_class_code)
            )

            existing = db.get_student(sid, db_path=db_path)
            db.upsert_student(
                sid,
                full_name,
                cls_code,
                import_order=base_order + idx,
                db_path=db_path,
            )

            # Tìm nguồn ảnh: 1) Ảnh nhúng trong dòng Excel -> 2) Cột tên file ảnh -> 3) Tên file khớp MSSV
            photo_bytes: bytes | None = entry.get("embedded_photo")
            if photo_bytes is None and entry.get("photo_ref"):
                ref_low = Path(entry["photo_ref"]).name.lower()
                photo_bytes = by_exact_name.get(ref_low) or by_exact_name.get(
                    Path(ref_low).stem
                )
            if photo_bytes is None:
                photo_bytes = (
                    by_parsed_sid.get(sid)
                    or by_exact_name.get(sid.lower())
                )
            if photo_bytes is None:
                # Quét tìm tên file chứa MSSV ngăn cách bởi biên ký tự
                pat = re.compile(rf"(?<![A-Z0-9]){re.escape(sid)}(?![A-Z0-9])", re.IGNORECASE)
                for img_name, img_b in image_pool:
                    if pat.search(Path(img_name).stem):
                        photo_bytes = img_b
                        break

            if photo_bytes is None:
                roster_only_count += 1
                continue

            if existing and int(existing["is_face_locked"]) == 1 and not overwrite_locked:
                skipped_locked_count += 1
                continue

            try:
                bgr = decode_image_bytes(photo_bytes)
                emb, avatar_jpg, conf = vision_engine.extract_id_card_face(bgr)
                rel_avatar = db.save_profile_photo_bytes(sid, avatar_jpg)
                db.save_student_embeddings(
                    sid,
                    [("id_card", emb, conf)],
                    lock_after_save=True,
                    avatar_rel_path=rel_avatar,
                    db_path=db_path,
                )
                enrolled_face_count += 1
            except Exception as exc:
                errors.append(f"{sid} ({full_name}): {exc}")

        return {
            "mode": "EXCEL_BULK",
            "total_records": len(roster_entries),
            "enrolled_with_face": enrolled_face_count,
            "roster_only_no_photo": roster_only_count,
            "skipped_locked": skipped_locked_count,
            "errors": errors[:30],
        }

    # ------------------------------------------------------------------
    # LUỒNG 2: CHỈ UPLOAD HÀNG LOẠT ẢNH THẺ (Tách Tên File + AI OCR Thẻ)
    # ------------------------------------------------------------------
    if not image_pool:
        raise ValueError(
            "Không tìm thấy file Excel (.xlsx/.csv), file nén (.zip) hay file ảnh thẻ hợp lệ nào."
        )

    for idx, (img_name, img_bytes) in enumerate(image_pool):
        try:
            bgr = decode_image_bytes(img_bytes)
        except Exception as exc:
            errors.append(f"{img_name}: {exc}")
            continue

        sid, full_name, cls_code = parse_student_from_filename(img_name)

        # Nếu tên file thiếu MSSV hoặc thiếu Họ tên (VD: IMG_001.jpg hoặc chỉ 23BA14282.jpg mà ảnh là thẻ SV có in chữ)
        if sid is None or full_name is None:
            ocr_sid, ocr_name, ocr_cls = parse_student_from_card_ocr(bgr)
            if sid is None and ocr_sid:
                sid = ocr_sid
            if full_name is None and ocr_name:
                full_name = ocr_name
            if cls_code is None and ocr_cls:
                cls_code = ocr_cls

        if sid is None:
            errors.append(
                f"{img_name}: Không đọc được MSSV trên cả tên file lẫn chữ in trên ảnh thẻ."
            )
            continue

        existing = db.get_student(sid, db_path=db_path)
        resolved_name = (
            full_name
            or (existing["full_name"] if existing else None)
            or f"Sinh viên {sid}"
        )
        resolved_cls = (
            default_class_code
            if force_class_code
            else (
                cls_code
                or (existing["class_code"] if existing else None)
                or default_class_code
            )
        )

        if existing and int(existing["is_face_locked"]) == 1 and not overwrite_locked:
            skipped_locked_count += 1
            continue

        try:
            emb, avatar_jpg, conf = vision_engine.extract_id_card_face(bgr)
            db.upsert_student(
                sid,
                resolved_name,
                resolved_cls,
                import_order=base_order + idx,
                db_path=db_path,
            )
            rel_avatar = db.save_profile_photo_bytes(sid, avatar_jpg)
            db.save_student_embeddings(
                sid,
                [("id_card", emb, conf)],
                lock_after_save=True,
                avatar_rel_path=rel_avatar,
                db_path=db_path,
            )
            enrolled_face_count += 1
        except Exception as exc:
            errors.append(f"{img_name} ({sid}): {exc}")

    return {
        "mode": "IMAGE_CARDS_BULK",
        "total_records": len(image_pool),
        "enrolled_with_face": enrolled_face_count,
        "roster_only_no_photo": 0,
        "skipped_locked": skipped_locked_count,
        "errors": errors[:30],
    }
