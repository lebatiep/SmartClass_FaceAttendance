from __future__ import annotations

import asyncio
import csv
import hmac
import io
import ipaddress
import os
import time
import urllib.parse
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import bulk_importer
from backend import database as db
from backend.network_guard import (
    blocked_wifi_tracker,
    derive_school_cidr,
    discover_local_wan_cidrs,
    extract_client_ip,
    merge_cidrs,
    verify_school_wifi,
)
from backend.vision_engine import BankingVisionEngine, VisionWorkerPool, decode_base64_image
from backend.waiting_room import VirtualWaitingRoom

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"

# Mã PIN bảo vệ trang Quản trị Giảng viên (có thể đặt biến môi trường SMARTCLASS_TEACHER_PIN)
TEACHER_PIN = os.getenv("SMARTCLASS_TEACHER_PIN", "12345667")

vision_pool = VisionWorkerPool()
vision_engine: BankingVisionEngine = vision_pool.primary
waiting_room = VirtualWaitingRoom(max_concurrent=15, admitted_ttl_seconds=45.0)


class LiveBoardSocketHub:
    """
    Kênh WebSocket đẩy dữ liệu Realtime cho Ứng dụng Giảng viên:
    Hỗ trợ cơ chế gom nhịp (Throttle 1.0s/lần) để khi 300-500 sinh viên điểm danh dồn dập,
    màn hình Giảng viên vẫn cập nhật mượt mà đúng 1 lần/giây thay vì bắn 500 request liên tiếp.
    """

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._last_sent_at: float = 0.0
        self._pending_task: asyncio.Task[None] | None = None
        self._latest_payload: dict[str, Any] | None = None

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._connections.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        if not self._connections:
            return
        self._last_sent_at = time.monotonic()
        for ws in list(self._connections):
            try:
                await ws.send_json(payload)
            except Exception:
                self.disconnect(ws)

    async def broadcast_throttled(
        self, payload: dict[str, Any], min_interval: float = 1.0
    ) -> None:
        if not self._connections:
            return
        self._latest_payload = payload
        elapsed = time.monotonic() - self._last_sent_at
        if elapsed >= min_interval:
            await self.broadcast(payload)
            return

        if self._pending_task is None or self._pending_task.done():
            delay = max(0.05, min_interval - elapsed)
            self._pending_task = asyncio.create_task(self._flush_after(delay))

    async def _flush_after(self, delay: float) -> None:
        await asyncio.sleep(delay)
        if self._latest_payload is not None:
            payload = self._latest_payload
            self._latest_payload = None
            await self.broadcast(payload)


ws_hub = LiveBoardSocketHub()


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    sweeper = asyncio.create_task(
        waiting_room.background_sweeper_loop(
            on_change_callback=lambda: ws_hub.broadcast_throttled(
                {"event": "QUEUE_PROGRESSED"}, min_interval=1.0
            )
        )
    )
    try:
        yield
    finally:
        sweeper.cancel()


app = FastAPI(
    title="SmartClass Split-Role Face Attendance System",
    version="3.1.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def disable_safari_stale_cache(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path in ("/", "/checkin", "/enroll", "/teacher") or path.endswith((".js", ".css", ".html")):
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.exception_handler(Exception)
async def global_json_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    """Đảm bảo mọi lỗi bất ngờ luôn trả về chuẩn JSON, không bao giờ làm Safari văng lỗi parse HTML/Text."""
    return JSONResponse(
        status_code=500,
        content={"detail": f"Lỗi xử lý máy chủ: {exc}"},
    )


# -------------------------
# Helpers & Teacher Auth Guard
# -------------------------
def _base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    )
    return f"{proto}://{host}".rstrip("/")


def _resolve_active_settings(client_ip: str) -> dict[str, Any]:
    cfg = db.get_settings()
    if cfg["allowed_cidr"] == "AUTO":
        ip_obj = ipaddress.ip_address(client_ip)
        if not ip_obj.is_loopback:
            derived = derive_school_cidr(client_ip)
            cfg = db.update_settings(school_ip=client_ip, allowed_cidr=derived)
        else:
            cfg = dict(cfg)
            cfg["allowed_cidr"] = "LOCAL_AND_LAN"
    return cfg


def _verify_and_track_wifi(request: Request, cfg: dict[str, Any]) -> dict[str, Any]:
    client_ip = extract_client_ip(request)
    res = verify_school_wifi(
        client_ip=client_ip,
        allowed_cidr=cfg["allowed_cidr"],
        require_wifi_match=bool(cfg["require_wifi_match"]),
    )
    if not res["allowed"]:
        blocked_wifi_tracker.record(client_ip, request.headers.get("user-agent", ""))
    return res


def get_active_teacher_pin() -> str:
    return db.get_teacher_pin(code_default=TEACHER_PIN)


def require_teacher_pin(
    x_teacher_pin: str | None = Header(default=None),
    pin: str | None = Query(default=None),
) -> None:
    candidate = (x_teacher_pin or pin or "").strip()
    active_pin = get_active_teacher_pin()
    if not candidate or not hmac.compare_digest(candidate, active_pin):
        raise HTTPException(
            status_code=401,
            detail="Mã PIN Giảng viên không chính xác.",
        )


# -------------------------
# Pydantic Schemas
# -------------------------
class TeacherLoginRequest(BaseModel):
    pin: str


class TeacherChangePinRequest(BaseModel):
    current_pin: str
    new_pin: str = Field(..., min_length=4, max_length=64)


class StudentCreateRequest(BaseModel):
    student_id: str = Field(..., min_length=3, max_length=32)
    full_name: str = Field(..., min_length=2, max_length=100)
    class_code: str = Field(default="ICT-K23", max_length=32)


class LockProfileRequest(BaseModel):
    locked: bool


class StudentBulkDeleteRequest(BaseModel):
    student_ids: list[str] = Field(..., min_length=1)


class StudentExportRequest(BaseModel):
    format: str = Field(default="zip", pattern="^(zip|xlsx)$")
    student_ids: list[str] | None = None
    class_filter: str | None = None
    search_query: str | None = None


class EnrollmentSubmitRequest(BaseModel):
    enroll_token: str
    student_id: str
    full_name: str | None = None
    class_code: str | None = None
    center_image: str
    left_image: str
    right_image: str


class TeacherWifiUpdateRequest(BaseModel):
    campus_name: str = Field(default="Điểm danh Khuôn viên Trường", max_length=120)
    custom_cidr: str | None = None
    lock_to_current_ip: bool = True
    require_wifi_match: bool = True
    attendance_open: bool = True
    probe_multi_wan: bool = False


class TeacherAllowCidrRequest(BaseModel):
    cidr: str = Field(..., min_length=3, max_length=256)


class TeacherEnrollmentGateRequest(BaseModel):
    enrollment_open: bool
    rotate_token: bool = False


class QueueJoinRequest(BaseModel):
    student_id: str = Field(..., min_length=2, max_length=32)


class TeacherQueueConfigRequest(BaseModel):
    max_concurrent: int = Field(default=15, ge=1, le=100)


class TeacherCrowdSimRequest(BaseModel):
    count: int = Field(default=90, ge=1, le=500)
    max_concurrent: int = Field(default=5, ge=1, le=50)
    clear: bool = False


class AttendanceVerifyRequest(BaseModel):
    student_id: str
    queue_ticket: str | None = None
    challenge_log: str = Field(default="3D_LIVENESS")
    neutral_image: str
    action_image: str
    red_flash_image: str
    blue_flash_image: str


# -------------------------
# 3 Distinct Web App Entry Pages
# -------------------------
@app.get("/", include_in_schema=False)
@app.get("/checkin", include_in_schema=False)
async def serve_student_checkin_app() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "student.html")


@app.get("/enroll", include_in_schema=False)
async def serve_first_day_enroll_app() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "enroll.html")


@app.get("/teacher", include_in_schema=False)
async def serve_teacher_dashboard_app() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "teacher.html")


# -------------------------
# Public Student APIs (NO secrets / NO teacher controls exposed)
# -------------------------
@app.get("/api/student/status")
async def api_student_status(request: Request) -> dict[str, Any]:
    """API dành riêng cho App Sinh viên quét điểm danh (không bao giờ trả về enroll_token)."""
    client_ip = extract_client_ip(request)
    cfg = _resolve_active_settings(client_ip)
    wifi_res = _verify_and_track_wifi(request, cfg)
    if not wifi_res["allowed"]:
        await ws_hub.broadcast_throttled({"event": "WIFI_BLOCKED_ATTEMPT"}, min_interval=1.0)
    return {
        "campus_name": cfg["campus_name"],
        "attendance_open": bool(cfg["attendance_open"]),
        "today": db.local_today_str(),
        "client_ip": client_ip,
        "wifi_check": wifi_res,
        "queue": waiting_room.get_room_metrics(),
    }


@app.post("/api/queue/join")
async def api_queue_join(
    payload: QueueJoinRequest, request: Request
) -> dict[str, Any]:
    """
    Xin cấp số thứ tự vào Phòng chờ ảo kiểu Ticketbox trước khi mở Camera:
    - Gói tin chỉ ~120 bytes JSON, xử lý được hàng ngàn sinh viên xin số cùng lúc.
    - Kiểm tra nhanh Wi-Fi trường + MSSV hợp lệ ngay từ cửa để sinh viên không phải xếp hàng oan nếu gõ sai mã.
    """
    client_ip = extract_client_ip(request)
    cfg = _resolve_active_settings(client_ip)
    if not bool(cfg["attendance_open"]):
        raise HTTPException(
            status_code=403,
            detail="Cổng điểm danh hiện đang tạm đóng bởi Giảng viên.",
        )

    wifi_res = _verify_and_track_wifi(request, cfg)
    if not wifi_res["allowed"]:
        await ws_hub.broadcast_throttled({"event": "WIFI_BLOCKED_ATTEMPT"}, min_interval=1.0)
        raise HTTPException(status_code=403, detail=wifi_res["reason"])

    sid = payload.student_id.strip().upper()
    student = db.get_student(sid)
    if student is None:
        raise HTTPException(
            status_code=404,
            detail=f"MSSV {sid} không có trong danh sách lớp. Vui lòng kiểm tra lại mã số.",
        )

    if not db.load_student_embeddings(sid):
        raise HTTPException(
            status_code=400,
            detail=f"MSSV {sid} chưa có dữ liệu khuôn mặt gốc. Vui lòng đăng ký mặt đầu kỳ trước.",
        )

    ticket_info = waiting_room.join_or_resume(sid)
    await ws_hub.broadcast_throttled({"event": "QUEUE_UPDATED"}, min_interval=1.0)
    return ticket_info


@app.get("/api/queue/status/{ticket_id}")
async def api_queue_status(ticket_id: str) -> dict[str, Any]:
    return waiting_room.get_ticket_status(ticket_id)


@app.post("/api/queue/leave/{ticket_id}")
async def api_queue_leave(ticket_id: str) -> dict[str, Any]:
    waiting_room.leave_queue(ticket_id)
    await ws_hub.broadcast_throttled({"event": "QUEUE_UPDATED"}, min_interval=1.0)
    return {"ok": True}


@app.get("/api/enroll/validate")
async def api_validate_enrollment_link(
    token: str, request: Request
) -> dict[str, Any]:
    """Kiểm tra Link QR Đăng ký Mặt Đầu kỳ có đang mở bởi Giảng viên & đúng Wi-Fi trường không."""
    client_ip = extract_client_ip(request)
    cfg = _resolve_active_settings(client_ip)

    wifi_res = _verify_and_track_wifi(request, cfg)
    if not wifi_res["allowed"]:
        await ws_hub.broadcast_throttled({"event": "WIFI_BLOCKED_ATTEMPT"}, min_interval=1.0)

    token_ok = bool(token) and hmac.compare_digest(token.strip(), cfg["enroll_token"])
    gate_open = bool(cfg["enrollment_open"])

    if not gate_open:
        return {
            "valid": False,
            "reason": "Cổng đăng ký khuôn mặt đầu kỳ hiện đang ĐÓNG bởi Giảng viên.",
            "wifi_check": wifi_res,
        }
    if not token_ok:
        return {
            "valid": False,
            "reason": "Đường link QR đăng ký không hợp lệ hoặc đã được Giảng viên làm mới.",
            "wifi_check": wifi_res,
        }
    if not wifi_res["allowed"]:
        return {
            "valid": False,
            "reason": wifi_res["reason"],
            "wifi_check": wifi_res,
        }

    return {
        "valid": True,
        "campus_name": cfg["campus_name"],
        "reason": "Link đăng ký khuôn mặt đầu kỳ hợp lệ.",
        "wifi_check": wifi_res,
    }


@app.get("/api/enroll/lookup")
async def api_lookup_enrollment_student(
    token: str, student_id: str, request: Request
) -> dict[str, Any]:
    """Tra cứu tự động Họ tên & Lớp từ Mã số sinh viên trước khi bật Camera quét 3 góc."""
    client_ip = extract_client_ip(request)
    cfg = _resolve_active_settings(client_ip)

    if not bool(cfg["enrollment_open"]):
        raise HTTPException(
            status_code=403,
            detail="Cổng đăng ký khuôn mặt đầu kỳ hiện đang ĐÓNG bởi Giảng viên.",
        )
    if not token or not hmac.compare_digest(token.strip(), cfg["enroll_token"]):
        raise HTTPException(
            status_code=403,
            detail="Mã QR đăng ký đầu kỳ không hợp lệ hoặc đã được Giảng viên làm mới.",
        )

    wifi_res = _verify_and_track_wifi(request, cfg)
    if not wifi_res["allowed"]:
        await ws_hub.broadcast_throttled({"event": "WIFI_BLOCKED_ATTEMPT"}, min_interval=1.0)
        raise HTTPException(status_code=403, detail=wifi_res["reason"])

    sid = student_id.strip().upper()
    if not sid:
        raise HTTPException(status_code=400, detail="Vui lòng nhập Mã số sinh viên (MSSV).")

    student = db.get_student(sid)
    if student is None:
        raise HTTPException(
            status_code=404,
            detail=f"MSSV {sid} chưa có trong danh sách lớp học phần. Vui lòng kiểm tra lại mã số hoặc báo Giảng viên bổ sung.",
        )
    if int(student["is_face_locked"]) == 1:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Hồ sơ khuôn mặt của {student['full_name']} ({sid}) đã được KHÓA bảo vệ. "
                "Nếu cần đăng ký lại, vui lòng báo Giảng viên mở khóa trên trang quản trị."
            ),
        )

    return {
        "ok": True,
        "student_id": student["student_id"],
        "full_name": student["full_name"],
        "class_code": student["class_code"],
    }


@app.post("/api/enroll/submit")
async def api_submit_enrollment(
    payload: EnrollmentSubmitRequest, request: Request
) -> dict[str, Any]:
    client_ip = extract_client_ip(request)
    cfg = _resolve_active_settings(client_ip)

    if not bool(cfg["enrollment_open"]):
        raise HTTPException(
            status_code=403,
            detail="Giảng viên đã đóng cổng đăng ký khuôn mặt đầu kỳ.",
        )
    if not hmac.compare_digest(payload.enroll_token.strip(), cfg["enroll_token"]):
        raise HTTPException(
            status_code=403,
            detail="Mã QR đăng ký đầu kỳ không hợp lệ hoặc đã hết hiệu lực.",
        )

    wifi_res = _verify_and_track_wifi(request, cfg)
    if not wifi_res["allowed"]:
        await ws_hub.broadcast_throttled({"event": "WIFI_BLOCKED_ATTEMPT"}, min_interval=1.0)
        raise HTTPException(status_code=403, detail=wifi_res["reason"])

    sid = payload.student_id.strip().upper()
    student = db.get_student(sid)
    if student is None:
        if not payload.full_name:
            raise HTTPException(
                status_code=404,
                detail=f"MSSV {sid} chưa có trong danh sách lớp học phần. Vui lòng kiểm tra lại mã số hoặc báo Giảng viên bổ sung.",
            )
        student = db.upsert_student(
            student_id=sid,
            full_name=payload.full_name,
            class_code=payload.class_code or "ICT-K23",
        )

    if int(student["is_face_locked"]) == 1:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Hồ sơ khuôn mặt của {sid} đã được KHÓA bảo vệ. "
                "Nếu cần đăng ký lại, vui lòng báo Giảng viên mở khóa trên trang quản trị."
            ),
        )

    pose_inputs = [
        ("center", "Góc chính diện", payload.center_image),
        ("left", "Góc nghiêng trái", payload.left_image),
        ("right", "Góc nghiêng phải", payload.right_image),
    ]

    extracted: list[tuple[str, Any, float]] = []
    center_avatar_jpg: bytes | None = None
    for pose_key, pose_title, b64_img in pose_inputs:
        try:
            bgr = decode_base64_image(b64_img)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"{pose_title}: {exc}") from exc

        rep = vision_engine.detect_and_check_quality(bgr, min_sharpness=30.0)
        if not rep.ok or rep.face_row is None or rep.bbox is None:
            raise HTTPException(status_code=400, detail=f"{pose_title}: {rep.reason}")

        tex_score = vision_engine._score_texture_and_moire(bgr, rep.bbox)
        if tex_score < 0.62:
            raise HTTPException(
                status_code=400,
                detail=f"{pose_title}: Phát hiện dấu hiệu màn hình/ảnh in giả mạo lúc đăng ký (score={tex_score:.2f}).",
            )

        if pose_key == "center":
            center_avatar_jpg = vision_engine.encode_portrait_jpeg(
                bgr, bbox=rep.bbox, expand_scale=1.8, max_side=320
            )

        vec = vision_engine.extract_embedding(bgr, rep.face_row)
        extracted.append((pose_key, vec, rep.quality_score))

    sim_cl = vision_engine.cosine_similarity(extracted[0][1], extracted[1][1])
    sim_cr = vision_engine.cosine_similarity(extracted[0][1], extracted[2][1])
    if min(sim_cl, sim_cr) < 0.34:
        raise HTTPException(
            status_code=400,
            detail="Ba góc mặt chụp không đồng nhất một người. Vui lòng tự quét lại nơi đủ sáng.",
        )

    avatar_rel = (
        db.save_profile_photo_bytes(sid, center_avatar_jpg)
        if center_avatar_jpg
        else None
    )
    db.save_student_embeddings(
        sid, extracted, lock_after_save=True, avatar_rel_path=avatar_rel
    )
    await ws_hub.broadcast({"event": "STUDENT_ENROLLED", "student_id": sid})
    return {
        "ok": True,
        "student_id": sid,
        "full_name": student["full_name"],
        "message": f"Đăng ký thành công 3 góc mặt & khóa hồ sơ cho {student['full_name']} ({sid}).",
    }


@app.post("/api/attendance/verify")
async def api_verify_attendance(
    payload: AttendanceVerifyRequest, request: Request
) -> dict[str, Any]:
    client_ip = extract_client_ip(request)
    cfg = _resolve_active_settings(client_ip)

    if not bool(cfg["attendance_open"]):
        raise HTTPException(
            status_code=403,
            detail="Cổng điểm danh hiện đang tạm đóng bởi Giảng viên.",
        )

    wifi_check = _verify_and_track_wifi(request, cfg)
    if not wifi_check["allowed"]:
        await ws_hub.broadcast_throttled({"event": "WIFI_BLOCKED_ATTEMPT"}, min_interval=1.0)
        raise HTTPException(status_code=403, detail=wifi_check["reason"])

    sid = payload.student_id.strip().upper()
    valid_ticket, ticket_reason = waiting_room.validate_for_verification(
        payload.queue_ticket, sid
    )
    if not valid_ticket:
        raise HTTPException(status_code=429, detail=ticket_reason)

    try:
        student = db.get_student(sid)
        if student is None:
            raise HTTPException(
                status_code=404, detail=f"MSSV {sid} không có trong danh sách lớp."
            )

        enrolled_vectors = db.load_student_embeddings(sid)
        if not enrolled_vectors:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"MSSV {sid} chưa đăng ký khuôn mặt đầu kỳ. "
                    "Vui lòng quét Mã QR Đăng ký Đầu kỳ do Giảng viên cấp trước."
                ),
            )

        try:
            verdict = await vision_pool.verify_attendance_async(
                neutral_b64=payload.neutral_image,
                action_b64=payload.action_image,
                red_b64=payload.red_flash_image,
                blue_b64=payload.blue_flash_image,
                enrolled_embeddings=enrolled_vectors,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not verdict["accepted"]:
            raise HTTPException(status_code=400, detail=verdict["reason"])

        checkin_jpg: bytes | None = verdict.pop("checkin_jpeg", None)
        checkin_photo_rel = (
            db.save_checkin_photo_bytes(sid, checkin_jpg) if checkin_jpg else None
        )

        try:
            record = db.record_daily_attendance(
                student_id=sid,
                client_ip=client_ip,
                liveness_score=verdict["liveness_score"],
                flash_score=verdict["flash_score"],
                similarity_score=verdict["similarity_score"],
                challenge_log=payload.challenge_log,
                checkin_photo_rel_path=checkin_photo_rel,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        # Giải phóng slot ngay khi xử lý xong để đẩy người kế tiếp trong hàng chờ vào Camera
        waiting_room.complete_and_release(payload.queue_ticket, sid)

    await ws_hub.broadcast_throttled({"event": "NEW_CHECKIN"}, min_interval=1.0)
    return {
        "ok": True,
        "message": f"Điểm danh thành công: {record['full_name']} ({sid})",
        "record": record,
        "diagnostics": verdict,
    }


# -------------------------
# Protected Teacher App APIs (Require Teacher PIN)
# -------------------------
@app.post("/api/teacher/login")
async def api_teacher_login(payload: TeacherLoginRequest) -> dict[str, Any]:
    if not hmac.compare_digest(payload.pin.strip(), get_active_teacher_pin()):
        raise HTTPException(status_code=401, detail="Mã PIN Giảng viên không đúng.")
    return {"ok": True}


@app.post("/api/teacher/change-pin", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_change_pin(payload: TeacherChangePinRequest) -> dict[str, Any]:
    if os.getenv("SMARTCLASS_TEACHER_PIN", "").strip():
        raise HTTPException(
            status_code=400,
            detail="Hệ thống đang khóa mã PIN cứng qua biến môi trường SMARTCLASS_TEACHER_PIN.",
        )
    active_pin = get_active_teacher_pin()
    if not hmac.compare_digest(payload.current_pin.strip(), active_pin):
        raise HTTPException(status_code=400, detail="Mã PIN hiện tại không chính xác.")
    new_pin = payload.new_pin.strip()
    if len(new_pin) < 4:
        raise HTTPException(status_code=400, detail="Mã PIN mới phải có ít nhất 4 ký tự.")
    db.update_teacher_pin(new_pin)
    return {"ok": True, "message": "Đã cập nhật mã PIN quản trị mới thành công."}


@app.get("/api/teacher/dashboard", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_dashboard(request: Request) -> dict[str, Any]:
    client_ip = extract_client_ip(request)
    cfg = _resolve_active_settings(client_ip)
    # Nếu trước đó test localhost bị lưu LOCAL_AND_LAN, khi Giảng viên mở qua HTTPS Tunnel (IP Public) thì tự đồng bộ sang dải Wi-Fi (kèm quét đa cổng WAN) của Giảng viên
    ip_obj = ipaddress.ip_address(client_ip)
    if cfg["allowed_cidr"] == "LOCAL_AND_LAN" and not ip_obj.is_loopback and not ip_obj.is_private:
        probed = await asyncio.to_thread(discover_local_wan_cidrs)
        primary = derive_school_cidr(client_ip)
        merged = merge_cidrs(primary, *probed)
        cfg = db.update_settings(
            school_ip=client_ip,
            allowed_cidr=merged,
        )
    base = _base_url(request)
    today = db.local_today_str()

    checkin_qr_url = f"{base}/"
    enroll_qr_url = f"{base}/enroll?token={cfg['enroll_token']}"
    safe_cfg = {k: v for k, v in cfg.items() if k not in ("teacher_pin", "last_code_pin")}

    return {
        "today": today,
        "teacher_ip": client_ip,
        "settings": safe_cfg,
        "checkin_qr_url": checkin_qr_url,
        "enroll_qr_url": enroll_qr_url,
        "students": db.list_students(),
        "attendance": db.list_daily_attendance(today),
        "queue": waiting_room.get_room_metrics(),
        "ai_workers": vision_pool.num_workers,
        "blocked_attempts": blocked_wifi_tracker.list_unallowed(cfg["allowed_cidr"]),
    }


@app.post("/api/teacher/queue/config", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_queue_config(payload: TeacherQueueConfigRequest) -> dict[str, Any]:
    metrics = waiting_room.set_max_concurrent(payload.max_concurrent)
    await ws_hub.broadcast_throttled({"event": "QUEUE_CONFIG_UPDATED"}, min_interval=0.5)
    return {"ok": True, "queue": metrics}


@app.post("/api/teacher/queue/simulate", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_queue_simulate(payload: TeacherCrowdSimRequest) -> dict[str, Any]:
    if payload.clear:
        metrics = waiting_room.clear_simulated_crowd()
    else:
        metrics = waiting_room.inject_simulated_crowd(
            count=payload.count,
            max_concurrent_demo=payload.max_concurrent,
        )
    await ws_hub.broadcast_throttled({"event": "QUEUE_SIM_UPDATED"}, min_interval=0.5)
    return {"ok": True, "queue": metrics}


@app.post("/api/teacher/wifi", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_update_wifi(
    payload: TeacherWifiUpdateRequest, request: Request
) -> dict[str, Any]:
    client_ip = extract_client_ip(request)
    cur = db.get_settings()
    try:
        if payload.custom_cidr and payload.custom_cidr.strip():
            allowed_cidr = derive_school_cidr(client_ip, payload.custom_cidr.strip())
            school_ip = client_ip
        elif payload.lock_to_current_ip or cur["allowed_cidr"] == "AUTO":
            primary_cidr = derive_school_cidr(client_ip)
            if payload.probe_multi_wan:
                probed = await asyncio.to_thread(discover_local_wan_cidrs)
                allowed_cidr = merge_cidrs(primary_cidr, *probed)
            else:
                allowed_cidr = primary_cidr
            school_ip = client_ip
        else:
            allowed_cidr = cur["allowed_cidr"]
            school_ip = cur["school_ip"]
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Dải mạng CIDR không hợp lệ: {exc}"
        ) from exc

    updated = db.update_settings(
        campus_name=payload.campus_name,
        school_ip=school_ip,
        allowed_cidr=allowed_cidr,
        require_wifi_match=payload.require_wifi_match,
        attendance_open=payload.attendance_open,
    )
    await ws_hub.broadcast({"event": "SETTINGS_UPDATED"})
    return {"ok": True, "settings": updated}


@app.post("/api/teacher/wifi/allow-cidr", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_allow_extra_cidr(
    payload: TeacherAllowCidrRequest, request: Request
) -> dict[str, Any]:
    """Gộp thêm 1 dải cổng WAN phụ của trường vào danh sách Wi-Fi hợp lệ mà không ghi đè cổng chính."""
    cur = db.get_settings()
    try:
        merged = merge_cidrs(cur["allowed_cidr"], payload.cidr.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Dải IP/CIDR bổ sung không hợp lệ: {exc}"
        ) from exc

    updated = db.update_settings(allowed_cidr=merged)
    await ws_hub.broadcast({"event": "SETTINGS_UPDATED"})
    return {"ok": True, "settings": updated}


@app.post("/api/teacher/wifi/scan-wan", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_scan_multi_wan(request: Request) -> dict[str, Any]:
    """Quét nhanh nhiều đường truyền Internet (Multi-WAN & IPv4/IPv6) trên Wi-Fi máy giảng viên và gộp vào danh sách."""
    client_ip = extract_client_ip(request)
    cur = db.get_settings()
    probed = await asyncio.to_thread(discover_local_wan_cidrs)
    primary = derive_school_cidr(client_ip)
    merged = merge_cidrs(cur["allowed_cidr"], primary, *probed)
    updated = db.update_settings(allowed_cidr=merged)
    await ws_hub.broadcast({"event": "SETTINGS_UPDATED"})
    return {
        "ok": True,
        "discovered_cidrs": probed,
        "allowed_cidr": updated["allowed_cidr"],
        "settings": updated,
    }


@app.post("/api/teacher/enrollment-gate", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_enrollment_gate(
    payload: TeacherEnrollmentGateRequest, request: Request
) -> dict[str, Any]:
    updated = db.update_settings(
        enrollment_open=payload.enrollment_open,
        rotate_enroll_token=payload.rotate_token,
    )
    base = _base_url(request)
    await ws_hub.broadcast({"event": "ENROLLMENT_GATE_UPDATED"})
    return {
        "ok": True,
        "settings": updated,
        "enroll_qr_url": f"{base}/enroll?token={updated['enroll_token']}",
    }


@app.post("/api/teacher/students", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_upsert_student(payload: StudentCreateRequest) -> dict[str, Any]:
    st = db.upsert_student(
        student_id=payload.student_id,
        full_name=payload.full_name,
        class_code=payload.class_code,
    )
    await ws_hub.broadcast({"event": "ROSTER_UPDATED"})
    return {"student": st}


@app.delete(
    "/api/teacher/students/{student_id}",
    dependencies=[Depends(require_teacher_pin)],
)
async def api_teacher_delete_student(student_id: str) -> dict[str, Any]:
    ok = db.delete_student(student_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Không tìm thấy sinh viên cần xóa.")
    await ws_hub.broadcast({"event": "ROSTER_UPDATED"})
    return {"ok": True, "deleted": 1, "student_id": student_id.strip().upper()}


@app.post(
    "/api/teacher/students/bulk-delete",
    dependencies=[Depends(require_teacher_pin)],
)
async def api_teacher_bulk_delete_students(
    payload: StudentBulkDeleteRequest,
) -> dict[str, Any]:
    deleted = db.delete_students(payload.student_ids)
    await ws_hub.broadcast({"event": "ROSTER_UPDATED"})
    return {"ok": True, "deleted": deleted}


@app.get("/api/teacher/template.xlsx", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_excel_template() -> Response:
    xlsx_bytes = bulk_importer.generate_sample_excel_bytes()
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="Mau_DanhSach_SinhVien.xlsx"'
        },
    )


@app.post("/api/teacher/bulk-import", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_bulk_import(
    files: list[UploadFile] = File(...),
    default_class_code: str = Form(default="ICT-K23"),
    force_class_code: bool = Form(default=False),
    overwrite_locked: bool = Form(default=True),
) -> dict[str, Any]:
    raw_items: list[tuple[str, bytes]] = []
    for uf in files:
        content = await uf.read()
        if content:
            raw_items.append((uf.filename or "upload.bin", content))

    if not raw_items:
        raise HTTPException(status_code=400, detail="Chưa chọn file nào để tải lên.")

    try:
        report = bulk_importer.process_bulk_import(
            uploaded_files=raw_items,
            vision_engine=vision_engine,
            default_class_code=default_class_code.strip().upper() or "ICT-K23",
            force_class_code=force_class_code,
            overwrite_locked=overwrite_locked,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await ws_hub.broadcast({"event": "ROSTER_UPDATED"})
    return {"ok": True, "report": report}


@app.post("/api/teacher/students/export", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_export_students(payload: StudentExportRequest) -> Response:
    matched = bulk_importer.filter_students_for_export(
        student_ids=payload.student_ids,
        class_filter=payload.class_filter,
        search_query=payload.search_query,
    )
    if not matched:
        raise HTTPException(
            status_code=404,
            detail="Không có sinh viên nào khớp điều kiện tìm kiếm/tích chọn để xuất.",
        )

    day_tag = db.local_today_str()
    cls_tag = (
        db.sanitize_sid_filename(payload.class_filter)
        if payload.class_filter and payload.class_filter.upper() != "ALL"
        else "DanhSach"
    )

    if payload.format == "xlsx":
        xlsx_data = bulk_importer.export_students_xlsx_bytes(matched, embed_photos=True)
        fname = f"HoSo_SinhVien_{cls_tag}_{len(matched)}SV_{day_tag}.xlsx"
        return Response(
            content=xlsx_data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    zip_data = bulk_importer.export_students_portable_zip_bytes(matched)
    fname = f"Goi_ChuyenLop_{cls_tag}_{len(matched)}SV_{day_tag}.zip"
    return Response(
        content=zip_data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get(
    "/api/teacher/photos/{photo_rel_path:path}",
    dependencies=[Depends(require_teacher_pin)],
)
async def api_teacher_get_photo(photo_rel_path: str) -> Response:
    base_photos = db.PHOTOS_DIR.resolve()
    target = (base_photos / photo_rel_path).resolve()
    if not target.is_relative_to(base_photos) or not target.is_file():
        raise HTTPException(status_code=404, detail="Không tìm thấy ảnh.")
    return Response(
        content=target.read_bytes(),
        media_type="image/jpeg",
        headers={"Cache-Control": "no-cache"},
    )


@app.post(
    "/api/teacher/students/{student_id}/lock",
    dependencies=[Depends(require_teacher_pin)],
)
async def api_teacher_lock_student(
    student_id: str, payload: LockProfileRequest
) -> dict[str, Any]:
    ok = db.set_face_lock(student_id, payload.locked)
    if not ok:
        raise HTTPException(status_code=404, detail="Không tìm thấy MSSV.")
    await ws_hub.broadcast({"event": "ROSTER_UPDATED"})
    return {"ok": True, "student_id": student_id.upper(), "is_face_locked": payload.locked}


@app.delete("/api/teacher/attendance/today", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_clear_today() -> dict[str, Any]:
    deleted = db.clear_daily_attendance()
    await ws_hub.broadcast({"event": "ATTENDANCE_CLEARED"})
    return {"ok": True, "deleted": deleted}


@app.get("/api/teacher/attendance/export.xlsx", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_export_xlsx(
    class_code: str | None = Query(default=None),
) -> Response:
    today = db.local_today_str()
    cfg = db.get_settings()
    campus_title = cfg["campus_name"]

    # Danh sách sinh viên đã được sắp xếp chuẩn theo đúng thứ tự import gốc (import_order ASC)
    all_students = db.list_students()
    if class_code and class_code.strip() and class_code.strip().upper() != "ALL":
        target_cls = class_code.strip().upper()
        all_students = [
            st for st in all_students if str(st.get("class_code") or "").upper() == target_cls
        ]
    records = db.list_daily_attendance(today)

    xlsx_bytes = bulk_importer.export_daily_attendance_xlsx_bytes(
        campus_name=campus_title,
        checkin_date=today,
        all_students=all_students,
        attendance_records=records,
    )

    # Tên file = <Tên lớp học / cổng điểm danh hiển thị trên điện thoại> + <Ngày điểm danh>.xlsx
    vn_filename = f"{bulk_importer.sanitize_windows_filename(campus_title)} - {today}.xlsx"
    ascii_fallback = (
        bulk_importer.strip_accents(vn_filename)
        .encode("ascii", errors="ignore")
        .decode("ascii")
        or f"DiemDanh_{today}.xlsx"
    )
    utf8_quoted = urllib.parse.quote(vn_filename)

    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{utf8_quoted}'
            )
        },
    )


@app.get("/api/teacher/attendance/export.csv", dependencies=[Depends(require_teacher_pin)])
async def api_teacher_export_csv() -> Response:
    today = db.local_today_str()
    records = db.list_daily_attendance(today)

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Ngày",
            "MSSV",
            "Họ và tên",
            "Lớp",
            "IP Wi-Fi",
            "Điểm Liveness",
            "Điểm Color Flash",
            "Độ khớp Face ID",
            "Thử thách 3D",
            "Thời gian đến trường",
        ]
    )
    for r in records:
        writer.writerow(
            [
                r["checkin_date"],
                r["student_id"],
                r["full_name"],
                r["class_code"],
                r["client_ip"],
                r["liveness_score"],
                r["flash_score"],
                r["similarity_score"],
                r["challenge_log"],
                r["checked_in_at"],
            ]
        )

    filename = f"DiemDanh_DenTruong_{today}.csv"
    return Response(
        content=buf.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.websocket("/ws/teacher")
async def teacher_websocket(websocket: WebSocket, pin: str = Query(default="")) -> None:
    if not hmac.compare_digest(pin.strip(), get_active_teacher_pin()):
        await websocket.close(code=1008)
        return
    await ws_hub.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_hub.disconnect(websocket)


# Phục vụ các tài nguyên tĩnh CSS/JS
app.mount("/css", StaticFiles(directory=str(FRONTEND_DIR / "css")), name="css")
app.mount("/js", StaticFiles(directory=str(FRONTEND_DIR / "js")), name="js")
