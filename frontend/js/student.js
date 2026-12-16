import {
  analyzeFace3D,
  captureVideoFrame,
  clearScanLoop,
  ensureFaceLandmarker,
  formatSafariError,
  getActiveStream,
  isVideoFrameReady,
  pickTwoRandomChallenges,
  safeFetchJson,
  setScanLoop,
  sleep,
  startCamera,
  stopCamera,
} from "/js/ekyc_core.js";

const canvas = document.getElementById("capture-canvas");
const flashOverlay = document.getElementById("flash-overlay");
const videoEl = document.getElementById("checkin-video");
const startBtn = document.getElementById("btn-start-scan");

const viewInput = document.getElementById("view-step-input");
const viewQueue = document.getElementById("view-step-queue");
const viewCamera = document.getElementById("view-step-camera");
const viewResult = document.getElementById("view-step-result");

let currentQueueTicket = null;
let queuePollTimer = null;
let slotCountdownTimer = null;

function clearQueueTimers() {
  if (queuePollTimer) {
    clearInterval(queuePollTimer);
    queuePollTimer = null;
  }
  if (slotCountdownTimer) {
    clearInterval(slotCountdownTimer);
    slotCountdownTimer = null;
  }
}

async function releaseCurrentTicket() {
  clearQueueTimers();
  if (!currentQueueTicket) return;
  const tid = currentQueueTicket;
  currentQueueTicket = null;
  try {
    await fetch(`/api/queue/leave/${encodeURIComponent(tid)}`, { method: "POST" });
  } catch (_) {}
}

function showView(target) {
  [viewInput, viewQueue, viewCamera, viewResult].forEach((el) => el.classList.add("hidden"));
  target.classList.remove("hidden");
  if (window.lucide) window.lucide.createIcons();
}

function showResultScreen({ ok, title, subtitle, studentName, studentId, livenessText }) {
  clearQueueTimers();
  currentQueueTicket = null;
  stopCamera(flashOverlay);
  document.getElementById("result-icon-ok").classList.toggle("hidden", !ok);
  document.getElementById("result-icon-err").classList.toggle("hidden", ok);
  document.getElementById("result-title").textContent = title;
  document.getElementById("result-subtitle").textContent = subtitle;

  const metaCard = document.getElementById("result-meta-card");
  if (ok) {
    metaCard.classList.remove("hidden");
    document.getElementById("res-student-name").textContent = studentName || "--";
    document.getElementById("res-student-id").textContent = studentId || "--";
    document.getElementById("res-liveness").textContent = livenessText || "--";
    document.getElementById("btn-scan-again").textContent = "Hoàn tất";
  } else {
    metaCard.classList.add("hidden");
    document.getElementById("btn-scan-again").textContent = "Thử quét lại";
  }
  showView(viewResult);
}

async function checkStudentWifiStatus() {
  const pill = document.getElementById("network-pill");
  const dot = document.getElementById("network-dot");
  const pillText = document.getElementById("network-pill-text");
  const alertBox = document.getElementById("wifi-alert-box");
  const alertText = document.getElementById("wifi-alert-text");

  try {
    const data = await safeFetchJson("/api/student/status");
    const wf = data.wifi_check;
    const q = data.queue;

    document.getElementById("campus-title").textContent = data.campus_name;

    if (!data.attendance_open) {
      pill.className = "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-red-50 text-red-700 border border-red-200";
      dot.className = "w-2 h-2 rounded-full bg-red-500";
      pillText.textContent = "Đang tạm đóng";
      alertBox.className = "rounded-xl p-3.5 text-sm mb-5 bg-red-50 border border-red-200 text-red-700 flex items-start gap-2.5";
      alertText.textContent = "Cổng điểm danh hiện đang tạm đóng bởi Giảng viên.";
      startBtn.disabled = true;
      return;
    }

    if (wf.allowed) {
      pill.className = "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-[#e7f9ed] text-[#16a34a] border border-emerald-200";
      dot.className = "w-2 h-2 rounded-full bg-[#16a34a]";
      pillText.textContent = "Wi-Fi Trường Hợp lệ";
      alertBox.className = "rounded-xl p-3.5 text-sm mb-5 bg-[#e7f9ed] border border-emerald-200 text-emerald-900 flex items-start gap-2.5";
      const queueHint =
        q && q.waiting_total > 0
          ? ` (Hiện có ${q.waiting_total} SV đang xếp hàng chờ lượt)`
          : "";
      alertText.textContent = `Đã xác nhận kết nối mạng trường. Sẵn sàng điểm danh ngày ${data.today}${queueHint}.`;
      startBtn.disabled = false;
    } else {
      pill.className = "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-red-50 text-red-700 border border-red-200";
      dot.className = "w-2 h-2 rounded-full bg-red-500";
      pillText.textContent = "Chưa vào Wi-Fi Trường";
      alertBox.className = "rounded-xl p-3.5 text-sm mb-5 bg-red-50 border border-red-200 text-red-700 flex items-start gap-2.5";
      alertText.textContent = `${wf.reason} (Nếu đã vào đúng Wi-Fi trường có nhiều đường truyền, hãy báo Giảng viên bấm "+ Gộp dải này" cho IP ${wf.client_ip} trên màn hình quản trị).`;
      startBtn.disabled = true;
    }
  } catch (err) {
    pill.className = "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-red-50 text-red-700 border border-red-200";
    dot.className = "w-2 h-2 rounded-full bg-red-500";
    pillText.textContent = "Mất kết nối";
    alertText.textContent = err.message;
  }
}

// ============================================================================
// Bước 1 -> Phòng chờ Ticketbox (nếu đông) -> Bước 2: Mở Camera Oval
// ============================================================================
async function requestQueueSlotAndStart() {
  const studentId = document.getElementById("student-id").value.trim().toUpperCase();
  const inputErr = document.getElementById("input-error");

  inputErr.classList.add("hidden");
  if (!studentId) {
    inputErr.textContent = "Vui lòng nhập Mã số sinh viên (MSSV) trước khi tiếp tục.";
    inputErr.classList.remove("hidden");
    return;
  }

  startBtn.disabled = true;

  try {
    const ticket = await safeFetchJson("/api/queue/join", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ student_id: studentId }),
    });

    currentQueueTicket = ticket.ticket_id;

    // Nạp trước mô hình 3D trong lúc chờ hoặc trước khi mở camera
    ensureFaceLandmarker().catch(() => {});

    if (ticket.status === "ADMITTED") {
      startBtn.disabled = false;
      await launchAdmittedCameraFlow(studentId, ticket.slot_remaining_seconds || 45);
      return;
    }

    // Nếu lớp đang có > max_concurrent sinh viên quét cùng lúc -> Vào Phòng chờ Ticketbox
    startBtn.disabled = false;
    enterTicketboxWaitingView(studentId, ticket);
  } catch (err) {
    startBtn.disabled = false;
    inputErr.textContent = err.message;
    inputErr.classList.remove("hidden");
  }
}

function enterTicketboxWaitingView(studentId, initialTicket) {
  clearQueueTimers();
  showView(viewQueue);

  const initialPosition = Math.max(1, initialTicket.position || 1);

  const renderTicketState = (tk) => {
    document.getElementById("queue-position-num").textContent = `#${tk.position}`;
    document.getElementById("queue-ticket-tag").textContent = `Số thứ tự phát hành: #${tk.ticket_number} • MSSV: ${studentId}`;
    document.getElementById("queue-ahead-text").textContent = `${tk.ahead_count} sinh viên`;
    document.getElementById("queue-eta-text").textContent = `~${tk.estimated_wait_seconds} giây`;
    document.getElementById("queue-active-info").textContent =
      `Đang mở ${tk.active_scanners}/${tk.max_concurrent} luồng Camera đồng thời`;

    const pct = Math.min(
      96,
      Math.max(10, Math.round(((initialPosition - tk.position + 0.4) / initialPosition) * 100))
    );
    document.getElementById("queue-progress-bar").style.width = `${pct}%`;
  };

  renderTicketState(initialTicket);

  queuePollTimer = setInterval(async () => {
    if (!currentQueueTicket) {
      clearQueueTimers();
      return;
    }
    try {
      const tk = await safeFetchJson(
        `/api/queue/status/${encodeURIComponent(currentQueueTicket)}`
      );
      if (tk.status === "ADMITTED") {
        clearQueueTimers();
        document.getElementById("queue-progress-bar").style.width = "100%";
        await launchAdmittedCameraFlow(studentId, tk.slot_remaining_seconds || 45);
        return;
      }
      if (tk.status === "EXPIRED") {
        clearQueueTimers();
        showResultScreen({
          ok: false,
          title: "Phiên xếp hàng đã hết hạn",
          subtitle: "Kết nối bị gián đoạn quá lâu. Vui lòng bấm lấy lượt mới.",
        });
        return;
      }
      renderTicketState(tk);
    } catch (_) {
      // Giữ nguyên vị trí trên màn hình nếu mạng Wi-Fi chập chờn 1 nhịp
    }
  }, 1000);
}

async function launchAdmittedCameraFlow(studentId, slotSeconds) {
  const promptEl = document.getElementById("oval-prompt");
  const badgeEl = document.getElementById("step-badge");
  const borderEl = document.getElementById("oval-border");
  const progressEl = document.getElementById("scan-progress");

  document.getElementById("scanning-mssv-tag").textContent = studentId;
  showView(viewCamera);

  // Đồng hồ giữ lượt quét 45 giây khi lớp đông
  let remainSec = Math.ceil(slotSeconds || 45);
  clearQueueTimers();
  slotCountdownTimer = setInterval(() => {
    remainSec--;
    if (remainSec <= 0) {
      clearQueueTimers();
      releaseCurrentTicket();
      showResultScreen({
        ok: false,
        title: "Hết thời gian giữ lượt (45 giây)",
        subtitle: "Hệ thống đã nhường lượt Camera cho bạn kế tiếp trong hàng chờ. Vui lòng bấm quét lại.",
      });
    }
  }, 1000);

  let landmarker;
  try {
    badgeEl.textContent = "Chuẩn bị...";
    landmarker = await ensureFaceLandmarker(promptEl);
  } catch (err) {
    await releaseCurrentTicket();
    showResultScreen({
      ok: false,
      title: "Không thể nạp AI 3D",
      subtitle: formatSafariError("Mô hình nhận diện", err),
    });
    return;
  }

  try {
    badgeEl.textContent = "Mở Camera...";
    promptEl.textContent = "Đang mở camera trước...";
    await startCamera(videoEl, flashOverlay);
  } catch (err) {
    await releaseCurrentTicket();
    showResultScreen({
      ok: false,
      title: "Chưa mở được Camera",
      subtitle: formatSafariError("Quyền truy cập Camera", err),
    });
    return;
  }

  const [chal1, chal2] = pickTwoRandomChallenges();
  let stage = "ALIGN";
  let alignHold = 0;
  let lostFaceSince = null;
  let blinkArmed = false;
  let actionFrameB64 = null;
  let lastVideoTime = -1;

  borderEl.setAttribute("stroke", "#20328f");
  progressEl.style.width = "15%";

  const evaluateChallenge = (chalId, m) => {
    if (m.noseProtrusion3D < 0.018) return false;
    if (chalId === "BLINK") {
      if (m.blinkScore < 0.16) blinkArmed = true;
      if (blinkArmed && m.blinkScore > 0.44) {
        blinkArmed = false;
        return true;
      }
      return false;
    }
    if (chalId === "SMILE") return m.smileScore > 0.46;
    if (chalId === "TURN_LEFT") return m.yawRatio > 0.63;
    if (chalId === "TURN_RIGHT") return m.yawRatio < 0.37;
    return false;
  };

  const finishWithFlash = async () => {
    clearScanLoop();
    clearQueueTimers();
    badgeEl.textContent = "Bước 4/4";
    promptEl.textContent = "Giữ yên mặt trong 1 giây...";
    progressEl.style.width = "85%";

    let neutralB64, redB64, blueB64;
    try {
      neutralB64 = captureVideoFrame(videoEl, canvas);

      flashOverlay.style.backgroundColor = "#FF1744";
      flashOverlay.classList.remove("hidden");
      await sleep(280);
      redB64 = captureVideoFrame(videoEl, canvas);

      flashOverlay.style.backgroundColor = "#00E5FF";
      await sleep(280);
      blueB64 = captureVideoFrame(videoEl, canvas);
    } catch (capErr) {
      flashOverlay.classList.add("hidden");
      await releaseCurrentTicket();
      showResultScreen({
        ok: false,
        title: "Gián đoạn chụp hình",
        subtitle: formatSafariError("Camera", capErr),
      });
      return;
    }

    flashOverlay.classList.add("hidden");
    stopCamera(flashOverlay);

    badgeEl.textContent = "Đang xác thực";
    promptEl.textContent = "Đang đối chiếu hồ sơ khuôn mặt...";
    progressEl.style.width = "96%";

    const submittedTicket = currentQueueTicket;
    currentQueueTicket = null;

    try {
      const out = await safeFetchJson("/api/attendance/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          student_id: studentId,
          queue_ticket: submittedTicket,
          challenge_log: `${chal1.id}+${chal2.id}+COLOR_FLASH`,
          neutral_image: neutralB64,
          action_image: actionFrameB64 || neutralB64,
          red_flash_image: redB64,
          blue_flash_image: blueB64,
        }),
      });

      const d = out.diagnostics;
      const rec = out.record || {};
      showResultScreen({
        ok: true,
        title: "Điểm danh thành công",
        subtitle: "Hệ thống đã ghi nhận sự có mặt của bạn tại trường.",
        studentName: rec.full_name,
        studentId: rec.student_id || studentId,
        livenessText: `${(d.liveness_score * 100).toFixed(1)}% (Độ khớp: ${d.similarity_score})`,
      });
    } catch (err) {
      showResultScreen({
        ok: false,
        title: "Chưa thể xác nhận",
        subtitle: err.message,
      });
    }
  };

  const loop = () => {
    if (!getActiveStream()) return;
    if (!isVideoFrameReady(videoEl)) {
      setScanLoop(requestAnimationFrame(loop));
      return;
    }

    const nowMs = performance.now();
    if (videoEl.currentTime !== lastVideoTime) {
      lastVideoTime = videoEl.currentTime;
      let det;
      try {
        det = landmarker.detectForVideo(videoEl, nowMs);
      } catch (detErr) {
        releaseCurrentTicket();
        showResultScreen({
          ok: false,
          title: "Lỗi phân tích khung hình",
          subtitle: formatSafariError("3D Face Mesh", detErr),
        });
        return;
      }

      const count = det.faceLandmarks ? det.faceLandmarks.length : 0;

      if (count > 1) {
        releaseCurrentTicket();
        showResultScreen({
          ok: false,
          title: "Phát hiện nhiều khuôn mặt",
          subtitle: "Vui lòng đứng một mình trong khung hình khi điểm danh.",
        });
        return;
      }

      if (count === 0) {
        if (stage !== "ALIGN") {
          if (!lostFaceSince) lostFaceSince = nowMs;
          if (nowMs - lostFaceSince > 320) {
            releaseCurrentTicket();
            showResultScreen({
              ok: false,
              title: "Khuôn mặt rời khỏi khung",
              subtitle: "Phiên quét đã tự động hủy để đảm bảo tính liên tục. Vui lòng thử lại.",
            });
            return;
          }
        } else {
          promptEl.textContent = "Đưa khuôn mặt vào giữa khung Oval";
        }
        setScanLoop(requestAnimationFrame(loop));
        return;
      }

      lostFaceSince = null;
      const m = analyzeFace3D(
        det.faceLandmarks[0],
        det.faceBlendshapes?.[0]?.categories
      );

      if (stage === "ALIGN") {
        badgeEl.textContent = `Bước 1/4 (${remainSec}s)`;
        if (!m.centered) {
          alignHold = 0;
          promptEl.textContent =
            m.faceW <= 0.20
              ? "Đưa điện thoại lại gần mặt hơn"
              : "Căn khuôn mặt nằm gọn trong khung Oval";
        } else {
          alignHold++;
          promptEl.textContent = "Giữ yên khuôn mặt...";
          if (alignHold >= 10) {
            stage = "CHAL_1";
            blinkArmed = false;
            progressEl.style.width = "38%";
          }
        }
      } else if (stage === "CHAL_1") {
        badgeEl.textContent = `Bước 2/4 (${remainSec}s)`;
        promptEl.textContent = chal1.label;
        if (evaluateChallenge(chal1.id, m)) {
          actionFrameB64 = captureVideoFrame(videoEl, canvas);
          stage = "CHAL_2";
          blinkArmed = false;
          borderEl.setAttribute("stroke", "#0284c7");
          progressEl.style.width = "64%";
        }
      } else if (stage === "CHAL_2") {
        badgeEl.textContent = `Bước 3/4 (${remainSec}s)`;
        promptEl.textContent = chal2.label;
        if (evaluateChallenge(chal2.id, m)) {
          if (!actionFrameB64) actionFrameB64 = captureVideoFrame(videoEl, canvas);
          stage = "RECENTER";
          alignHold = 0;
          borderEl.setAttribute("stroke", "#059669");
          progressEl.style.width = "78%";
        }
      } else if (stage === "RECENTER") {
        badgeEl.textContent = `Bước 4/4 (${remainSec}s)`;
        promptEl.textContent = "Nhìn thẳng vào camera...";
        if (m.centered && m.yawRatio > 0.43 && m.yawRatio < 0.57 && m.blinkScore < 0.22) {
          alignHold++;
          if (alignHold >= 6) {
            stage = "FLASH";
            finishWithFlash();
            return;
          }
        }
      }
    }
    setScanLoop(requestAnimationFrame(loop));
  };

  setScanLoop(requestAnimationFrame(loop));
}

startBtn.addEventListener("click", requestQueueSlotAndStart);

document.getElementById("btn-leave-queue").addEventListener("click", async () => {
  await releaseCurrentTicket();
  showView(viewInput);
});

document.getElementById("btn-cancel-camera").addEventListener("click", async () => {
  stopCamera(flashOverlay);
  await releaseCurrentTicket();
  showView(viewInput);
});

document.getElementById("btn-scan-again").addEventListener("click", (e) => {
  if (e.currentTarget.textContent.trim() === "Hoàn tất") {
    document.getElementById("student-id").value = "";
  }
  showView(viewInput);
  checkStudentWifiStatus();
});

window.addEventListener("pagehide", () => {
  if (currentQueueTicket && navigator.sendBeacon) {
    navigator.sendBeacon(`/api/queue/leave/${encodeURIComponent(currentQueueTicket)}`);
  }
});

(function initStudentApp() {
  if (window.lucide) window.lucide.createIcons();
  try {
    localStorage.removeItem("smartclass_mssv");
  } catch (_) {}
  const sidEl = document.getElementById("student-id");
  if (sidEl) sidEl.value = "";
  checkStudentWifiStatus();
})();
