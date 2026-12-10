from __future__ import annotations

import asyncio
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any


@dataclass
class QueueTicket:
    ticket_id: str
    student_id: str
    ticket_number: int
    status: str  # "WAITING" | "ADMITTED" | "COMPLETED"
    joined_at: float
    last_seen_at: float
    admitted_at: float | None = None
    expires_at: float | None = None
    is_simulated: bool = False
    sim_finish_at: float | None = None


class VirtualWaitingRoom:
    """
    Hệ thống Phòng chờ ảo kiểu Ticketbox (Token-Bucket / Slot Admission Queue):
    - Giới hạn tối đa `max_concurrent` thiết bị được mở Camera & gửi ảnh AI cùng 1 thời điểm.
    - Các sinh viên vượt ngưỡng được xếp vào hàng đợi FIFO siêu nhẹ trong RAM (~100 bytes/người).
    - Tự động thu hồi vé treo (Slot TTL 45s khi đã vào Camera, hoặc 15s nếu tắt trình duyệt lúc đang chờ)
      và đẩy người kế tiếp vào ngay lập tức.
    """

    def __init__(
        self,
        max_concurrent: int = 15,
        admitted_ttl_seconds: float = 45.0,
        waiting_heartbeat_timeout: float = 15.0,
        avg_scan_duration_seconds: float = 4.5,
    ) -> None:
        self._lock = threading.Lock()
        self.max_concurrent = max(1, int(max_concurrent))
        self.admitted_ttl_seconds = admitted_ttl_seconds
        self.waiting_heartbeat_timeout = waiting_heartbeat_timeout
        self.avg_scan_duration_seconds = avg_scan_duration_seconds

        self._sequence_counter = 0
        self._active: dict[str, QueueTicket] = {}
        self._waiting: OrderedDict[str, QueueTicket] = OrderedDict()
        self._student_to_ticket: dict[str, str] = {}
        self._total_completed_today = 0

    def _sweep_and_promote_locked(self, now: float) -> bool:
        """Dọn các vé hết hạn / rớt mạng và tự động mở cửa cho người đứng đầu hàng chờ."""
        changed = False

        # 1. Thu hồi các slot đang ở trong Camera đã quá hạn TTL (45s) hoặc bot giả lập đã quét xong
        for tid in list(self._active.keys()):
            tk = self._active[tid]
            expired_real = tk.expires_at is not None and now >= tk.expires_at
            done_sim = tk.is_simulated and tk.sim_finish_at is not None and now >= tk.sim_finish_at
            if expired_real or done_sim:
                del self._active[tid]
                if self._student_to_ticket.get(tk.student_id) == tid:
                    del self._student_to_ticket[tk.student_id]
                if done_sim:
                    self._total_completed_today += 1
                changed = True

        # 2. Loại bỏ các vé đang xếp hàng nhưng đã đóng tab Safari (không ping quá 15s)
        for tid in list(self._waiting.keys()):
            tk = self._waiting[tid]
            if not tk.is_simulated and (now - tk.last_seen_at) > self.waiting_heartbeat_timeout:
                del self._waiting[tid]
                if self._student_to_ticket.get(tk.student_id) == tid:
                    del self._student_to_ticket[tk.student_id]
                changed = True

        # 3. Đẩy người đứng đầu hàng chờ vào các slot trống
        while len(self._active) < self.max_concurrent and self._waiting:
            next_tid, next_tk = self._waiting.popitem(last=False)
            next_tk.status = "ADMITTED"
            next_tk.admitted_at = now
            next_tk.expires_at = now + self.admitted_ttl_seconds
            if next_tk.is_simulated:
                # Sinh viên ảo trong chế độ Demo Ticketbox mất 1.2 - 2.4s để hoàn tất lượt quét
                next_tk.sim_finish_at = now + 1.6
            self._active[next_tid] = next_tk
            changed = True

        return changed

    def _format_ticket_response_locked(self, tk: QueueTicket, now: float) -> dict[str, Any]:
        if tk.status == "ADMITTED":
            rem = max(0.0, (tk.expires_at or now) - now)
            return {
                "ticket_id": tk.ticket_id,
                "ticket_number": tk.ticket_number,
                "student_id": tk.student_id,
                "status": "ADMITTED",
                "position": 0,
                "ahead_count": 0,
                "estimated_wait_seconds": 0,
                "slot_remaining_seconds": round(rem, 1),
                "active_scanners": len(self._active),
                "max_concurrent": self.max_concurrent,
                "waiting_total": len(self._waiting),
            }

        # Đếm vị trí chính xác trong OrderedDict
        ahead = 0
        found = False
        for tid in self._waiting.keys():
            if tid == tk.ticket_id:
                found = True
                break
            ahead += 1

        if not found:
            return {
                "ticket_id": tk.ticket_id,
                "ticket_number": tk.ticket_number,
                "student_id": tk.student_id,
                "status": "EXPIRED",
                "position": 0,
                "ahead_count": 0,
                "estimated_wait_seconds": 0,
                "slot_remaining_seconds": 0,
                "active_scanners": len(self._active),
                "max_concurrent": self.max_concurrent,
                "waiting_total": len(self._waiting),
            }

        # Ước tính thời gian chờ dựa trên số luồng xử lý song song
        est_sec = max(
            1,
            int(round(((ahead + 1) / float(self.max_concurrent)) * self.avg_scan_duration_seconds)),
        )
        return {
            "ticket_id": tk.ticket_id,
            "ticket_number": tk.ticket_number,
            "student_id": tk.student_id,
            "status": "WAITING",
            "position": ahead + 1,
            "ahead_count": ahead,
            "estimated_wait_seconds": est_sec,
            "slot_remaining_seconds": 0,
            "active_scanners": len(self._active),
            "max_concurrent": self.max_concurrent,
            "waiting_total": len(self._waiting),
        }

    def join_or_resume(self, student_id: str) -> dict[str, Any]:
        sid = student_id.strip().upper()
        now = time.monotonic()
        with self._lock:
            self._sweep_and_promote_locked(now)

            # Nếu sinh viên này đang có vé còn sống -> trả về đúng vị trí hiện tại (chống F5 mất chỗ hoặc nhân đôi vé)
            existing_tid = self._student_to_ticket.get(sid)
            if existing_tid:
                if existing_tid in self._active:
                    tk = self._active[existing_tid]
                    tk.last_seen_at = now
                    return self._format_ticket_response_locked(tk, now)
                if existing_tid in self._waiting:
                    tk = self._waiting[existing_tid]
                    tk.last_seen_at = now
                    return self._format_ticket_response_locked(tk, now)
                del self._student_to_ticket[sid]

            self._sequence_counter += 1
            tid = secrets.token_urlsafe(12)

            if len(self._active) < self.max_concurrent and not self._waiting:
                tk = QueueTicket(
                    ticket_id=tid,
                    student_id=sid,
                    ticket_number=self._sequence_counter,
                    status="ADMITTED",
                    joined_at=now,
                    last_seen_at=now,
                    admitted_at=now,
                    expires_at=now + self.admitted_ttl_seconds,
                )
                self._active[tid] = tk
            else:
                tk = QueueTicket(
                    ticket_id=tid,
                    student_id=sid,
                    ticket_number=self._sequence_counter,
                    status="WAITING",
                    joined_at=now,
                    last_seen_at=now,
                )
                self._waiting[tid] = tk
                # Kích hoạt promote ngay nếu còn slot trống
                self._sweep_and_promote_locked(now)

            self._student_to_ticket[sid] = tid
            return self._format_ticket_response_locked(tk, now)

    def get_ticket_status(self, ticket_id: str) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            self._sweep_and_promote_locked(now)
            if ticket_id in self._active:
                tk = self._active[ticket_id]
                tk.last_seen_at = now
                return self._format_ticket_response_locked(tk, now)
            if ticket_id in self._waiting:
                tk = self._waiting[ticket_id]
                tk.last_seen_at = now
                return self._format_ticket_response_locked(tk, now)

            return {
                "ticket_id": ticket_id,
                "ticket_number": 0,
                "student_id": "",
                "status": "EXPIRED",
                "position": 0,
                "ahead_count": 0,
                "estimated_wait_seconds": 0,
                "slot_remaining_seconds": 0,
                "active_scanners": len(self._active),
                "max_concurrent": self.max_concurrent,
                "waiting_total": len(self._waiting),
            }

    def validate_for_verification(self, ticket_id: str | None, student_id: str) -> tuple[bool, str]:
        """
        Kiểm tra vé hợp lệ trước khi cho chạy AI xác thực khuôn mặt:
        - Nếu phòng đang vắng (không ai xếp hàng và còn dư slot), linh hoạt tự cấp lượt để không gây phiền.
        - Nếu đang có hàng đợi đông, bắt buộc phải có `ticket_id` đang ở trạng thái ADMITTED.
        """
        sid = student_id.strip().upper()
        now = time.monotonic()
        with self._lock:
            self._sweep_and_promote_locked(now)

            if ticket_id and ticket_id in self._active:
                tk = self._active[ticket_id]
                if tk.student_id == sid:
                    return True, "OK"
                return False, "Vé xếp hàng không khớp với Mã số sinh viên đang quét."

            if ticket_id and ticket_id in self._waiting:
                return False, "Chưa đến lượt quét của bạn. Vui lòng chờ tới lượt trên màn hình phòng chờ."

            # Nếu phòng đang hoàn toàn rảnh (không có ai chờ và còn chỗ trống) -> cho qua trực tiếp
            if not self._waiting and len(self._active) < self.max_concurrent:
                return True, "OK"

            return (
                False,
                "Phiên quét của bạn đã hết thời gian giữ chỗ (45 giây) khi lớp đang đông. Vui lòng lấy lượt mới.",
            )

    def complete_and_release(self, ticket_id: str | None, student_id: str | None = None) -> None:
        now = time.monotonic()
        with self._lock:
            if ticket_id and ticket_id in self._active:
                tk = self._active.pop(ticket_id)
                if self._student_to_ticket.get(tk.student_id) == ticket_id:
                    del self._student_to_ticket[tk.student_id]
                self._total_completed_today += 1
            elif student_id:
                sid = student_id.strip().upper()
                tid = self._student_to_ticket.get(sid)
                if tid and tid in self._active:
                    self._active.pop(tid, None)
                    del self._student_to_ticket[sid]
                    self._total_completed_today += 1

            self._sweep_and_promote_locked(now)

    def leave_queue(self, ticket_id: str) -> None:
        now = time.monotonic()
        with self._lock:
            tk = self._active.pop(ticket_id, None) or self._waiting.pop(ticket_id, None)
            if tk and self._student_to_ticket.get(tk.student_id) == ticket_id:
                del self._student_to_ticket[tk.student_id]
            self._sweep_and_promote_locked(now)

    def set_max_concurrent(self, limit: int) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            self.max_concurrent = max(1, min(100, int(limit)))
            self._sweep_and_promote_locked(now)
            return self.get_room_metrics_locked(now)

    def inject_simulated_crowd(self, count: int = 80, max_concurrent_demo: int | None = 6) -> dict[str, Any]:
        """
        Bơm `count` sinh viên ảo vào hàng chờ để Giảng viên / Sinh viên demo trực tiếp cảnh xếp hàng Ticketbox
        ngay tại nhà chỉ với 1 chiếc điện thoại!
        """
        now = time.monotonic()
        with self._lock:
            if max_concurrent_demo is not None:
                self.max_concurrent = max(1, min(50, int(max_concurrent_demo)))
            self._sweep_and_promote_locked(now)

            for i in range(max(1, min(500, count))):
                self._sequence_counter += 1
                tid = f"sim_{secrets.token_hex(6)}"
                sid = f"SIM{self._sequence_counter:04d}"
                tk = QueueTicket(
                    ticket_id=tid,
                    student_id=sid,
                    ticket_number=self._sequence_counter,
                    status="WAITING",
                    joined_at=now,
                    last_seen_at=now,
                    is_simulated=True,
                )
                self._waiting[tid] = tk

            # Đẩy lấp đầy các slot active đầu tiên với thời gian hoàn thành lệch pha tự nhiên
            idx = 0
            while len(self._active) < self.max_concurrent and self._waiting:
                next_tid, next_tk = self._waiting.popitem(last=False)
                next_tk.status = "ADMITTED"
                next_tk.admitted_at = now
                next_tk.expires_at = now + self.admitted_ttl_seconds
                if next_tk.is_simulated:
                    next_tk.sim_finish_at = now + 0.6 + (idx % self.max_concurrent) * 0.28
                self._active[next_tid] = next_tk
                idx += 1

            return self.get_room_metrics_locked(now)

    def clear_simulated_crowd(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            for tid in list(self._active.keys()):
                if self._active[tid].is_simulated:
                    del self._active[tid]
            for tid in list(self._waiting.keys()):
                if self._waiting[tid].is_simulated:
                    del self._waiting[tid]
            self._sweep_and_promote_locked(now)
            return self.get_room_metrics_locked(now)

    def get_room_metrics_locked(self, now: float) -> dict[str, Any]:
        sim_count = sum(1 for t in self._active.values() if t.is_simulated) + sum(
            1 for t in self._waiting.values() if t.is_simulated
        )
        return {
            "active_scanners": len(self._active),
            "max_concurrent": self.max_concurrent,
            "waiting_total": len(self._waiting),
            "simulated_remaining": sim_count,
            "completed_sessions": self._total_completed_today,
        }

    def get_room_metrics(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            self._sweep_and_promote_locked(now)
            return self.get_room_metrics_locked(now)

    async def background_sweeper_loop(self, on_change_callback=None) -> None:
        """Vòng lặp nền mỗi 0.6s tự động giải phóng vé treo / sinh viên ảo và cập nhật hàng đợi."""
        while True:
            await asyncio.sleep(0.6)
            now = time.monotonic()
            changed = False
            with self._lock:
                if self._active or self._waiting:
                    changed = self._sweep_and_promote_locked(now)
            if changed and on_change_callback is not None:
                try:
                    await on_change_callback()
                except Exception:
                    pass
