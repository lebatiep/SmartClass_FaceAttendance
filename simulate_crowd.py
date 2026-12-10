from __future__ import annotations

import asyncio
import random
import time

from backend.waiting_room import VirtualWaitingRoom


async def run_300_students_benchmark(
    total_students: int = 300,
    max_concurrent_slots: int = 20,
) -> None:
    """
    Kịch bản Benchmark chịu tải 300 sinh viên tràn vào điểm danh trong cùng 1 giây:
    Mô phỏng mỗi sinh viên xin số thứ tự -> xếp hàng chờ tới lượt -> mở Camera & AI xử lý (~0.15s - 0.30s trong bài đo tốc độ).
    """
    print("=" * 72)
    print(
        f"  BENCHMARK PHÒNG CHỜ TICKETBOX: {total_students} SINH VIÊN ĐỒNG THỜI (TỐI ĐA {max_concurrent_slots} LUỒNG)"
    )
    print("=" * 72)

    room = VirtualWaitingRoom(max_concurrent=max_concurrent_slots, admitted_ttl_seconds=45.0)
    peak_active_observed = 0
    peak_waiting_observed = 0
    admitted_order: list[int] = []
    t_start = time.perf_counter()

    async def virtual_student_task(idx: int) -> float:
        nonlocal peak_active_observed, peak_waiting_observed
        sid = f"23BA{10000 + idx}"
        t0 = time.perf_counter()

        ticket = room.join_or_resume(sid)
        tid = ticket["ticket_id"]

        metrics = room.get_room_metrics()
        peak_active_observed = max(peak_active_observed, metrics["active_scanners"])
        peak_waiting_observed = max(peak_waiting_observed, metrics["waiting_total"])

        while ticket["status"] == "WAITING":
            await asyncio.sleep(0.05)
            ticket = room.get_ticket_status(tid)

        assert ticket["status"] == "ADMITTED", f"Vé bị lỗi trạng thái: {ticket}"
        admitted_order.append(ticket["ticket_number"])

        metrics = room.get_room_metrics()
        peak_active_observed = max(peak_active_observed, metrics["active_scanners"])

        # Mô phỏng thời gian gửi 4 ảnh & chạy AI Worker Pool
        await asyncio.sleep(random.uniform(0.08, 0.16))
        room.complete_and_release(tid, sid)
        return time.perf_counter() - t0

    tasks = [asyncio.create_task(virtual_student_task(i)) for i in range(1, total_students + 1)]
    durations = await asyncio.gather(*tasks)
    total_elapsed = time.perf_counter() - t_start

    assert len(admitted_order) == total_students
    assert peak_active_observed <= max_concurrent_slots, (
        f"Vi phạm giới hạn luồng: {peak_active_observed} > {max_concurrent_slots}"
    )

    print(f"  • Tổng số sinh viên tràn vào cùng lúc : {total_students} SV")
    print(f"  • Hoàn tất thành công (0% rớt mạng)   : {len(admitted_order)}/{total_students} SV (100%)")
    print(f"  • Số luồng Camera/AI đồng thời tối đa : {peak_active_observed}/{max_concurrent_slots} luồng (An toàn tuyệt đối)")
    print(f"  • Đỉnh hàng chờ Ticketbox ghi nhận    : {peak_waiting_observed} SV đang xếp hàng")
    print(f"  • Thời gian chờ trung bình / 1 SV     : {sum(durations) / len(durations):.2f} giây")
    print(f"  • Tổng thời gian giải quyết cả lớp    : {total_elapsed:.2f} giây")
    print(f"  • Thông lượng xử lý (Throughput)      : {total_students / total_elapsed:.1f} SV / giây")
    print("=" * 72)


if __name__ == "__main__":
    asyncio.run(run_300_students_benchmark())
