from __future__ import annotations

import asyncio
import base64
import os
import queue
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from download_models import MODELS_DIR, ensure_models

try:
    import onnxruntime as ort
except ImportError:
    ort = None  # type: ignore[assignment]


# Ngưỡng chuẩn theo benchmark chính thức của OpenCV SFace (Cosine Similarity trên LFW là 0.363)
SFACE_MATCH_THRESHOLD = 0.38
SFACE_TEMPORAL_CONSISTENCY_THRESHOLD = 0.36
LIVENESS_PASS_THRESHOLD = 0.75


@dataclass
class FaceQualityReport:
    ok: bool
    reason: str
    bbox: np.ndarray | None
    face_row: np.ndarray | None
    sharpness: float
    brightness: float
    area_ratio: float
    quality_score: float


def decode_base64_image(data_url_or_b64: str) -> np.ndarray:
    if not data_url_or_b64:
        raise ValueError("Dữ liệu ảnh trống.")
    raw_b64 = data_url_or_b64.split(",", 1)[-1].strip()
    img_bytes = base64.b64decode(raw_b64)
    buf = np.frombuffer(img_bytes, dtype=np.uint8)
    bgr = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if bgr is None or bgr.size == 0:
        raise ValueError("Không thể giải mã khung hình từ camera.")
    return bgr


class BankingVisionEngine:
    """
    Pipeline Thị giác máy tính 4 lớp cho eKYC Điểm danh:
    1. YuNet ONNX Face Detection + Quality Gate (đúng 1 mặt, đủ độ sáng, không nhòe, đủ kích thước).
    2. Passive Anti-Spoofing:
       - Tích hợp MiniFASNetV2.onnx (nếu có trong thư mục models/) trên vùng cắt rộng 2.7x.
       - Phân tích phổ tần số 2D FFT phát hiện vân sóng Moiré màn hình điện thoại & viền khung cứng.
       - Phân tích phản xạ vi sai Color Flash (màn hình đánh đèn Đỏ vs Xanh lam) & phát hiện đốm lóa mặt kính (Specular Glare).
    3. Multi-Frame Motion & Temporal Identity Consistency:
       - Chặn ảnh tĩnh bơm lặp lại và chặn tráo ảnh vào giây cuối.
    4. SFace ONNX 128D L2-Normalized Embedding & Cosine Matching.
    """

    def __init__(self, models_dir: Path = MODELS_DIR) -> None:
        self.models_dir = models_dir
        self._lock = threading.Lock()
        self._detector: Any = None
        self._recognizer: Any = None
        self._minifas_session: Any = None
        self._initialized = False

    def ensure_loaded(self) -> None:
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            paths = ensure_models(self.models_dir)
            # Đọc trực tiếp byte buffer qua pathlib để tương thích 100% với đường dẫn tiếng Việt có dấu trên Windows
            yunet_buf = np.frombuffer(
                paths["face_detection_yunet_2023mar.onnx"].read_bytes(), dtype=np.uint8
            )
            sface_buf = np.frombuffer(
                paths["face_recognition_sface_2021dec.onnx"].read_bytes(), dtype=np.uint8
            )
            empty_cfg = np.empty(0, dtype=np.uint8)

            self._detector = cv2.FaceDetectorYN.create(
                "onnx",
                yunet_buf,
                empty_cfg,
                (320, 320),
                0.72,
                0.3,
                10,
            )
            self._recognizer = cv2.FaceRecognizerSF.create(
                "onnx",
                sface_buf,
                empty_cfg,
            )

            # Tự động nạp MiniFASNetV2.onnx nếu người dùng đặt thêm vào thư mục models/
            minifas_path = self.models_dir / "MiniFASNetV2.onnx"
            if ort is not None and minifas_path.exists():
                self._minifas_session = ort.InferenceSession(
                    minifas_path.read_bytes(),
                    providers=["CPUExecutionProvider"],
                )

            self._initialized = True

    def detect_and_check_quality(
        self,
        bgr: np.ndarray,
        min_area_ratio: float = 0.045,
        min_sharpness: float = 35.0,
    ) -> FaceQualityReport:
        self.ensure_loaded()
        h, w = bgr.shape[:2]
        if h < 120 or w < 120:
            return FaceQualityReport(
                False, "Độ phân giải camera quá thấp.", None, None, 0.0, 0.0, 0.0, 0.0
            )

        with self._lock:
            self._detector.setInputSize((w, h))
            _, faces = self._detector.detect(bgr)

        if faces is None or len(faces) == 0:
            return FaceQualityReport(
                False,
                "Không tìm thấy khuôn mặt rõ ràng trong khung Oval.",
                None,
                None,
                0.0,
                0.0,
                0.0,
                0.0,
            )

        if len(faces) > 1:
            return FaceQualityReport(
                False,
                f"Phát hiện {len(faces)} khuôn mặt trong khung hình! Chỉ cho phép 1 sinh viên tự quét.",
                None,
                None,
                0.0,
                0.0,
                0.0,
                0.0,
            )

        face_row = faces[0]
        x, y, fw, fh = face_row[:4].astype(int)
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(w, x + fw), min(h, y + fh)
        if x1 - x0 < 50 or y1 - y0 < 50:
            return FaceQualityReport(
                False,
                "Khuôn mặt quá nhỏ. Vui lòng đưa mặt lại gần khung Oval hơn.",
                None,
                None,
                0.0,
                0.0,
                0.0,
                0.0,
            )

        area_ratio = float((x1 - x0) * (y1 - y0)) / float(w * h)
        if area_ratio < min_area_ratio:
            return FaceQualityReport(
                False,
                "Khuôn mặt hơi xa camera. Vui lòng tiến gần hơn vào khung Oval.",
                None,
                None,
                0.0,
                0.0,
                area_ratio,
                0.0,
            )

        face_crop = bgr[y0:y1, x0:x1]
        gray = cv2.cvtColor(face_crop, cv2.COLOR_BGR2GRAY)
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        brightness = float(np.mean(gray))

        if brightness < 42.0:
            return FaceQualityReport(
                False,
                "Khuôn mặt quá tối hoặc ngược sáng. Vui lòng hướng mặt về phía ánh sáng.",
                None,
                None,
                sharpness,
                brightness,
                area_ratio,
                0.0,
            )
        if brightness > 238.0:
            return FaceQualityReport(
                False,
                "Khuôn mặt bị cháy sáng mạnh. Vui lòng tránh đèn rọi thẳng vào camera.",
                None,
                None,
                sharpness,
                brightness,
                area_ratio,
                0.0,
            )
        if sharpness < min_sharpness:
            return FaceQualityReport(
                False,
                "Ảnh bị nhòe do rung tay. Vui lòng giữ yên điện thoại trong 1 giây.",
                None,
                None,
                sharpness,
                brightness,
                area_ratio,
                0.0,
            )

        norm_sharp = min(sharpness / 180.0, 1.0)
        norm_light = max(0.0, 1.0 - abs(brightness - 135.0) / 115.0)
        quality_score = round(0.6 * norm_sharp + 0.4 * norm_light, 4)

        return FaceQualityReport(
            True,
            "OK",
            np.array([x0, y0, x1 - x0, y1 - y0], dtype=np.int32),
            face_row,
            round(sharpness, 2),
            round(brightness, 2),
            round(area_ratio, 4),
            quality_score,
        )

    def extract_embedding(self, bgr: np.ndarray, face_row: np.ndarray) -> np.ndarray:
        self.ensure_loaded()
        with self._lock:
            aligned = self._recognizer.alignCrop(bgr, face_row)
            feat = self._recognizer.feature(aligned)
        vec = np.asarray(feat, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vec))
        if norm < 1e-8:
            raise ValueError("Không thể trích xuất vector đặc trưng khuôn mặt.")
        return vec / norm

    def encode_portrait_jpeg(
        self,
        bgr: np.ndarray,
        bbox: np.ndarray | None = None,
        expand_scale: float = 1.75,
        max_side: int = 360,
    ) -> bytes:
        """Cắt gọn khung chân dung quanh khuôn mặt và nén JPEG trong RAM (tương thích 100% đường dẫn Unicode)."""
        crop = self._expand_crop(bgr, bbox, scale=expand_scale) if bbox is not None else bgr
        if crop.size == 0:
            crop = bgr
        ch, cw = crop.shape[:2]
        if max(ch, cw) > max_side:
            ratio = max_side / float(max(ch, cw))
            crop = cv2.resize(crop, (max(60, int(cw * ratio)), max(60, int(ch * ratio))))
        ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        if not ok:
            raise ValueError("Không thể mã hóa ảnh chân dung JPEG.")
        return buf.tobytes()

    def extract_id_card_face(self, bgr: np.ndarray) -> tuple[np.ndarray, bytes, float]:
        """
        Trích xuất vector SFace 128D & ảnh chân dung từ Ảnh thẻ 3x4 hoặc Ảnh chụp nguyên Thẻ Sinh Viên:
        - Tự động nâng/hạ kích thước ảnh quá lớn (>1600px) để YuNet bắt chuẩn cả ảnh 3x4 nhỏ nằm góc thẻ nhựa.
        - Nếu trên thẻ có huy hiệu mờ nhỏ, tự động chọn khuôn mặt chính có diện tích lớn nhất.
        """
        self.ensure_loaded()
        h, w = bgr.shape[:2]
        work_img = bgr
        if max(h, w) > 1400:
            scale = 1400.0 / float(max(h, w))
            work_img = cv2.resize(bgr, (int(w * scale), int(h * scale)))
        elif max(h, w) < 240:
            scale = 320.0 / float(max(h, w))
            work_img = cv2.resize(bgr, (int(w * scale), int(h * scale)))

        wh, ww = work_img.shape[:2]
        with self._lock:
            self._detector.setInputSize((ww, wh))
            _, faces = self._detector.detect(work_img)

        if faces is None or len(faces) == 0:
            raise ValueError("Không tìm thấy khuôn mặt rõ trên ảnh thẻ.")

        # Chọn khuôn mặt có diện tích lớn nhất trên ảnh thẻ
        best_face = max(faces, key=lambda r: float(r[2]) * float(r[3]))
        x, y, fw, fh = best_face[:4].astype(int)
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(ww, x + fw), min(wh, y + fh)
        if (x1 - x0) < 28 or (y1 - y0) < 28:
            raise ValueError("Khuôn mặt trên ảnh thẻ quá nhỏ hoặc bị che khuất.")

        emb = self.extract_embedding(work_img, best_face)
        bbox = np.array([x0, y0, x1 - x0, y1 - y0], dtype=np.int32)
        avatar_jpg = self.encode_portrait_jpeg(work_img, bbox=bbox, expand_scale=1.8, max_side=320)
        conf = round(float(best_face[-1]), 4)
        return emb, avatar_jpg, conf

    @staticmethod
    def cosine_similarity(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
        a = np.asarray(vec_a, dtype=np.float32).reshape(-1)
        b = np.asarray(vec_b, dtype=np.float32).reshape(-1)
        denom = float(np.linalg.norm(a) * np.linalg.norm(b))
        if denom < 1e-8:
            return 0.0
        return float(np.dot(a, b) / denom)

    @staticmethod
    def _expand_crop(bgr: np.ndarray, bbox: np.ndarray, scale: float = 2.7) -> np.ndarray:
        h, w = bgr.shape[:2]
        x, y, bw, bh = bbox
        cx = x + bw / 2.0
        cy = y + bh / 2.0
        side = max(bw, bh) * scale
        x0 = int(max(0, round(cx - side / 2.0)))
        y0 = int(max(0, round(cy - side / 2.0)))
        x1 = int(min(w, round(cx + side / 2.0)))
        y1 = int(min(h, round(cy + side / 2.0)))
        return bgr[y0:y1, x0:x1]

    def _score_texture_and_moire(self, bgr: np.ndarray, bbox: np.ndarray) -> float:
        """
        Phân tích phổ tần số Fourier (FFT) & cấu trúc vi mô da mặt:
        - Màn hình điện thoại/iPad phát lại tạo ra các đỉnh phổ cao tần cục bộ (Moiré pixel grid)
          hoặc dải màu bệt/lóa phẳng.
        - Vùng mở rộng 2.7x kiểm tra cạnh thẳng sắc gắt của viền điện thoại hoặc mép giấy in.
        """
        x, y, bw, bh = bbox
        face = bgr[y : y + bh, x : x + bw]
        gray = cv2.resize(cv2.cvtColor(face, cv2.COLOR_BGR2GRAY), (128, 128))

        # 1. Phổ 2D FFT tìm đỉnh bất thường ở dải trung-cao tần (vân sọc màn hình)
        f_float = gray.astype(np.float32) / 255.0
        window = np.outer(np.hanning(128), np.hanning(128))
        fft_mag = np.log1p(np.abs(np.fft.fftshift(np.fft.fft2(f_float * window))))

        yy, xx = np.ogrid[:128, :128]
        r = np.sqrt((xx - 64) ** 2 + (yy - 64) ** 2)
        ring_mask = (r >= 22) & (r <= 56)
        ring_vals = fft_mag[ring_mask]
        # Nếu có sóng Moiré tuần hoàn, đỉnh cực đại trong vành tần số cao sẽ vọt lên xa trung vị
        peak_ratio = float(np.percentile(ring_vals, 99.5) / (np.median(ring_vals) + 1e-5))
        moire_score = float(np.clip(1.35 - 0.18 * max(0.0, peak_ratio - 2.1), 0.15, 1.0))

        # 2. Kiểm tra cạnh viền thiết bị (viền bezel điện thoại / mép giấy thẳng tắp quanh mặt 2.7x)
        wide_crop = self._expand_crop(bgr, bbox, scale=2.7)
        wide_gray = cv2.resize(cv2.cvtColor(wide_crop, cv2.COLOR_BGR2GRAY), (192, 192))
        edges = cv2.Canny(wide_gray, 75, 175)
        # Khoét bỏ vùng mặt ở tâm để chỉ xét viền xung quanh
        edges[48:144, 48:144] = 0
        lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=46, minLineLength=68, maxLineGap=6)
        rect_frame_penalty = 0.0
        if lines is not None:
            # Tương thích cả OpenCV 4.x (N, 1, 4) lẫn OpenCV 5.x (N, 4)
            flat_lines = np.asarray(lines).reshape(-1, 4)
            if len(flat_lines) >= 4:
                horiz_edges = 0
                vert_edges = 0
                for ln in flat_lines:
                    dx = abs(int(ln[2]) - int(ln[0]))
                    dy = abs(int(ln[3]) - int(ln[1]))
                    if dy < 7:
                        horiz_edges += 1
                    elif dx < 7:
                        vert_edges += 1
                # Chỉ phạt khi có đồng thời cả cặp cạnh ngang & dọc bao quanh (khung viền điện thoại / mép giấy)
                if horiz_edges >= 2 and vert_edges >= 2:
                    rect_frame_penalty = min(0.16, 0.025 * (horiz_edges + vert_edges))

        # 3. Độ tự nhiên của dải sắc độ da (tránh ảnh giấy in nhợt bệt hoặc cháy lóa màn hình)
        ycrcb = cv2.cvtColor(face, cv2.COLOR_BGR2YCrCb)
        cr_std = float(np.std(ycrcb[:, :, 1]))
        cb_std = float(np.std(ycrcb[:, :, 2]))
        chroma_score = 1.0 if (3.2 <= cr_std <= 32.0 and 2.5 <= cb_std <= 30.0) else 0.55

        combined = 0.55 * moire_score + 0.45 * chroma_score - rect_frame_penalty

        # Nếu có thêm trọng số MiniFASNetV2.onnx, hòa trộn điểm trực tiếp
        if self._minifas_session is not None:
            try:
                inp_img = cv2.resize(wide_crop, (80, 80)).astype(np.float32)
                inp_tensor = np.transpose(inp_img, (2, 0, 1))[np.newaxis, ...]
                inp_name = self._minifas_session.get_inputs()[0].name
                logits = self._minifas_session.run(None, {inp_name: inp_tensor})[0][0]
                exp_l = np.exp(logits - np.max(logits))
                probs = exp_l / np.sum(exp_l)
                # Class 1 trong MiniFASNet chuẩn là Real Face
                fas_real_prob = float(probs[1]) if len(probs) >= 2 else float(probs[0])
                combined = 0.65 * fas_real_prob + 0.35 * combined
            except Exception:
                pass

        return float(np.clip(combined, 0.0, 1.0))

    @staticmethod
    def _score_color_flash(
        red_bgr: np.ndarray,
        red_bbox: np.ndarray,
        blue_bgr: np.ndarray,
        blue_bbox: np.ndarray,
    ) -> tuple[float, str]:
        """
        Kiểm tra phản xạ ánh sáng màn hình Color Flash (Đỏ #FF1744 -> Xanh lam #00E5FF):
        - Phát hiện đốm lóa mặt kính sắc cạnh (Specular Screen Glare) nếu giơ màn hình điện thoại khác.
        - Đo phản xạ màu vi sai (ΔR - ΔB) trên sống mũi/trán 3D của da người thật.
        """

        def central_face_roi(img: np.ndarray, box: np.ndarray) -> np.ndarray:
            x, y, bw, bh = box
            rx0 = x + int(0.22 * bw)
            ry0 = y + int(0.18 * bh)
            rx1 = x + int(0.78 * bw)
            ry1 = y + int(0.78 * bh)
            return img[ry0:ry1, rx0:rx1]

        roi_red = central_face_roi(red_bgr, red_bbox)
        roi_blue = central_face_roi(blue_bgr, blue_bbox)
        if roi_red.size == 0 or roi_blue.size == 0:
            return 0.5, "ROI trống"

        # 1. Kiểm tra đốm lóa gương trên kính điện thoại (vùng bão hòa trắng gắt nhưng viền sắc cạnh)
        hsv_red = cv2.cvtColor(roi_red, cv2.COLOR_BGR2HSV)
        hsv_blue = cv2.cvtColor(roi_blue, cv2.COLOR_BGR2HSV)
        glare_red = float(np.mean((hsv_red[:, :, 2] > 250) & (hsv_red[:, :, 1] < 20)))
        glare_blue = float(np.mean((hsv_blue[:, :, 2] > 250) & (hsv_blue[:, :, 1] < 20)))
        max_glare = max(glare_red, glare_blue)
        if max_glare > 0.14:
            return 0.25, "Phát hiện lóa kính phẳng bất thường (nghi ngờ giơ màn hình điện thoại)."

        # 2. Tính độ dịch chuyển kênh màu Đỏ - Xanh lam trên da mặt giữa 2 pha đánh đèn
        # BGR order in OpenCV: [:, :, 2] = Red, [:, :, 0] = Blue
        diff_red_phase = float(np.mean(roi_red[:, :, 2].astype(np.float32) - roi_red[:, :, 0].astype(np.float32)))
        diff_blue_phase = float(np.mean(roi_blue[:, :, 2].astype(np.float32) - roi_blue[:, :, 0].astype(np.float32)))
        chromatic_shift = diff_red_phase - diff_blue_phase

        # Trong phòng học rất sáng, phản xạ màn hình có thể nhẹ (shift ~ 0.8 - 3.0),
        # trong phòng vừa/tối phản xạ rất rõ (shift > 4.0). Nếu âm sâu hoặc bằng 0 tuyệt đối -> đáng ngờ.
        if chromatic_shift >= 2.2:
            score = min(1.0, 0.84 + 0.02 * chromatic_shift)
            note = f"Phản xạ ánh sáng 3D tự nhiên (Δ={chromatic_shift:.2f})"
        elif chromatic_shift >= 0.2:
            score = 0.78 + 0.03 * chromatic_shift
            note = f"Phản xạ ánh sáng nhẹ do môi trường sáng mạnh (Δ={chromatic_shift:.2f})"
        else:
            score = max(0.45, 0.70 + 0.05 * chromatic_shift)
            note = f"Phản xạ màu màn hình thấp (Δ={chromatic_shift:.2f})"

        return round(float(score), 4), note

    def verify_attendance_sequence(
        self,
        neutral_bgr: np.ndarray,
        action_bgr: np.ndarray,
        red_flash_bgr: np.ndarray,
        blue_flash_bgr: np.ndarray,
        enrolled_embeddings: dict[str, np.ndarray],
    ) -> dict[str, Any]:
        """
        Kiểm định chuỗi 4 khung hình liên tiếp gửi lên từ Khung Oval eKYC:
        - Khung 1 (action_bgr): Chụp đúng khoảnh khắc sinh viên hoàn thành thử thách cử động 3D.
        - Khung 2 (neutral_bgr): Chụp chính diện rõ nét trước khi đánh đèn.
        - Khung 3 & 4 (red_flash_bgr, blue_flash_bgr): Chụp trong 2 pha đánh sáng màu màn hình.
        """
        frames = [
            ("Khung chính diện", neutral_bgr),
            ("Khung thử thách cử động", action_bgr),
            ("Khung Flash Đỏ", red_flash_bgr),
            ("Khung Flash Xanh", blue_flash_bgr),
        ]

        reports: list[FaceQualityReport] = []
        for idx, (label, frm) in enumerate(frames):
            # Khung lúc đang chớp mắt/quay đầu cho phép độ nhòe chuyển động nhẹ hơn một chút
            min_sharp = 22.0 if idx > 0 else 35.0
            rep = self.detect_and_check_quality(frm, min_sharpness=min_sharp)
            if not rep.ok:
                return {
                    "accepted": False,
                    "stage": "QUALITY_AND_TRACKING",
                    "reason": f"{label}: {rep.reason}",
                }
            reports.append(rep)

        neutral_rep, action_rep, red_rep, blue_rep = reports

        # 1. Chống bơm 1 bức ảnh tĩnh lặp đi lặp lại qua API
        g_neutral = cv2.resize(cv2.cvtColor(neutral_bgr, cv2.COLOR_BGR2GRAY), (160, 160)).astype(np.float32)
        g_action = cv2.resize(cv2.cvtColor(action_bgr, cv2.COLOR_BGR2GRAY), (160, 160)).astype(np.float32)
        frame_motion_diff = float(np.mean(np.abs(g_neutral - g_action)))
        if frame_motion_diff < 1.2:
            return {
                "accepted": False,
                "stage": "STATIC_INJECTION_BLOCKED",
                "reason": "Phát hiện luồng ảnh tĩnh bất động (không có biến thiên cơ mặt thực giữa các khung hình).",
            }

        # 2. Chống tráo ảnh phút chót: Người làm động tác ở action_bgr PHẢI là cùng 1 người với neutral_bgr
        assert neutral_rep.face_row is not None and action_rep.face_row is not None
        emb_neutral = self.extract_embedding(neutral_bgr, neutral_rep.face_row)
        emb_action = self.extract_embedding(action_bgr, action_rep.face_row)

        cross_sim = self.cosine_similarity(emb_neutral, emb_action)
        if cross_sim < SFACE_TEMPORAL_CONSISTENCY_THRESHOLD:
            return {
                "accepted": False,
                "stage": "IDENTITY_SWAP_BLOCKED",
                "reason": (
                    f"Phát hiện dấu hiệu tráo đổi khuôn mặt giữa lúc làm thử thách và lúc chụp cuối "
                    f"(độ đồng nhất chuỗi = {cross_sim:.2f} < {SFACE_TEMPORAL_CONSISTENCY_THRESHOLD})."
                ),
            }

        # 3. Chấm điểm Passive Anti-Spoofing trên nhiều frame + Color Flash
        assert neutral_rep.bbox is not None and action_rep.bbox is not None
        assert red_rep.bbox is not None and blue_rep.bbox is not None

        tex_neutral = self._score_texture_and_moire(neutral_bgr, neutral_rep.bbox)
        tex_action = self._score_texture_and_moire(action_bgr, action_rep.bbox)
        flash_score, flash_note = self._score_color_flash(
            red_flash_bgr, red_rep.bbox, blue_flash_bgr, blue_rep.bbox
        )

        liveness_score = round(
            0.40 * tex_neutral + 0.30 * tex_action + 0.30 * flash_score, 4
        )
        if liveness_score < LIVENESS_PASS_THRESHOLD or flash_score < 0.40:
            return {
                "accepted": False,
                "stage": "ANTI_SPOOFING_REJECTED",
                "liveness_score": liveness_score,
                "flash_score": flash_score,
                "reason": (
                    f"Cảnh báo giả mạo sinh trắc (Điểm người thật = {liveness_score:.2f} < {LIVENESS_PASS_THRESHOLD}). "
                    f"{flash_note}"
                ),
            }

        # 4. Đối chiếu danh tính với Hồ sơ khuôn mặt gốc đã khóa của sinh viên
        scores_by_pose: dict[str, float] = {}
        for pose_label, ref_vec in enrolled_embeddings.items():
            s_main = self.cosine_similarity(emb_neutral, ref_vec)
            s_act = self.cosine_similarity(emb_action, ref_vec)
            scores_by_pose[pose_label] = round(0.75 * s_main + 0.25 * s_act, 4)

        best_pose = max(scores_by_pose, key=scores_by_pose.get)  # type: ignore[arg-type]
        centroid_sim = scores_by_pose.get("centroid", 0.0)
        best_sim = max(centroid_sim, scores_by_pose[best_pose])

        if best_sim < SFACE_MATCH_THRESHOLD:
            return {
                "accepted": False,
                "stage": "FACE_MISMATCH",
                "liveness_score": liveness_score,
                "flash_score": flash_score,
                "similarity_score": round(best_sim, 4),
                "reason": (
                    f"Khuôn mặt không khớp với hồ sơ sinh viên đã đăng ký "
                    f"(Độ khớp = {best_sim:.2f}, yêu cầu >= {SFACE_MATCH_THRESHOLD})."
                ),
            }

        checkin_jpg = self.encode_portrait_jpeg(
            neutral_bgr, bbox=neutral_rep.bbox, expand_scale=1.8, max_side=360
        )

        return {
            "accepted": True,
            "stage": "VERIFIED",
            "liveness_score": liveness_score,
            "flash_score": flash_score,
            "similarity_score": round(best_sim, 4),
            "matched_pose": best_pose,
            "cross_frame_consistency": round(cross_sim, 4),
            "flash_note": flash_note,
            "checkin_jpeg": checkin_jpg,
        }


class VisionWorkerPool:
    """
    Pool đa luồng chứa nhiều instance ONNX độc lập chạy song song trên nhiều nhân CPU:
    - Tránh nghẽn `threading.Lock()` đơn luồng khi 200-500 sinh viên quét cùng lúc.
    - Chạy qua `asyncio.to_thread` để không bao giờ khóa Event Loop của FastAPI / Phòng chờ ảo.
    """

    def __init__(self, num_workers: int | None = None, models_dir: Path = MODELS_DIR) -> None:
        cpu_cores = os.cpu_count() or 4
        self.num_workers = num_workers or min(4, max(2, cpu_cores // 2))
        self.models_dir = models_dir
        self._pool: queue.Queue[BankingVisionEngine] = queue.Queue()
        self._created = 0
        self._create_lock = threading.Lock()

        # Khởi tạo sẵn 1 worker chính; các worker phụ tự nhân bản khi có tải đồng thời cao
        primary = BankingVisionEngine(models_dir=models_dir)
        self._primary = primary
        self._pool.put(primary)
        self._created = 1

    @property
    def primary(self) -> BankingVisionEngine:
        return self._primary

    def _acquire_worker(self) -> BankingVisionEngine:
        try:
            return self._pool.get_nowait()
        except queue.Empty:
            with self._create_lock:
                if self._created < self.num_workers:
                    self._created += 1
                    w = BankingVisionEngine(models_dir=self.models_dir)
                    w.ensure_loaded()
                    return w
            return self._pool.get()

    def _release_worker(self, worker: BankingVisionEngine) -> None:
        self._pool.put(worker)

    def _sync_verify(
        self,
        neutral_b64: str,
        action_b64: str,
        red_b64: str,
        blue_b64: str,
        enrolled_embeddings: dict[str, np.ndarray],
    ) -> dict[str, Any]:
        neutral_bgr = decode_base64_image(neutral_b64)
        action_bgr = decode_base64_image(action_b64)
        red_bgr = decode_base64_image(red_b64)
        blue_bgr = decode_base64_image(blue_b64)

        worker = self._acquire_worker()
        try:
            worker.ensure_loaded()
            return worker.verify_attendance_sequence(
                neutral_bgr=neutral_bgr,
                action_bgr=action_bgr,
                red_flash_bgr=red_bgr,
                blue_flash_bgr=blue_bgr,
                enrolled_embeddings=enrolled_embeddings,
            )
        finally:
            self._release_worker(worker)

    async def verify_attendance_async(
        self,
        neutral_b64: str,
        action_b64: str,
        red_b64: str,
        blue_b64: str,
        enrolled_embeddings: dict[str, np.ndarray],
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._sync_verify,
            neutral_b64,
            action_b64,
            red_b64,
            blue_b64,
            enrolled_embeddings,
        )
