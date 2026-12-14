import {
  analyzeFace3D,
  captureVideoFrame,
  ensureFaceLandmarker,
  formatSafariError,
  getActiveStream,
  isVideoFrameReady,
  safeFetchJson,
  setScanLoop,
  startCamera,
  stopCamera,
} from "/js/ekyc_core.js";

const canvas = document.getElementById("capture-canvas");
const videoEl = document.getElementById("enroll-video");
const params = new URLSearchParams(location.search);
const enrollToken = params.get("token") || "";

const closedCard = document.getElementById("gate-closed-card");
const formCard = document.getElementById("enroll-step-form");
const cameraCard = document.getElementById("enroll-step-camera");
const doneCard = document.getElementById("enroll-step-done");

function showEnrollView(target) {
  [closedCard, formCard, cameraCard, doneCard].forEach((el) => el.classList.add("hidden"));
  target.classList.remove("hidden");
  if (window.lucide) window.lucide.createIcons();
}

function setPoseChipState(chipEl, state) {
  if (state === "done") {
    chipEl.className = "py-1.5 px-2 rounded-lg border border-emerald-200 bg-[#e7f9ed] text-[#16a34a]";
  } else if (state === "active") {
    chipEl.className = "py-1.5 px-2 rounded-lg border border-[#bfd0f2] bg-[#dce6f9] text-[#20328f]";
  } else {
    chipEl.className = "py-1.5 px-2 rounded-lg border border-slate-200 bg-slate-50 text-slate-400";
  }
}

function showDoneState({ ok, title, message }) {
  stopCamera();
  document.getElementById("done-icon-ok").classList.toggle("hidden", !ok);
  document.getElementById("done-icon-err").classList.toggle("hidden", ok);
  document.getElementById("done-title").textContent = title;
  document.getElementById("done-message").textContent = message;
  document.getElementById("btn-go-checkin").classList.toggle("hidden", !ok);
  document.getElementById("btn-retry-enroll").classList.toggle("hidden", ok);
  showEnrollView(doneCard);
}

async function validateGate() {
  const pill = document.getElementById("network-pill");
  const dot = document.getElementById("network-dot");
  const pillText = document.getElementById("network-pill-text");

  try {
    const data = await safeFetchJson(
      `/api/enroll/validate?token=${encodeURIComponent(enrollToken)}`
    );

    if (!data.valid) {
      pill.className = "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-red-50 text-red-700 border border-red-200";
      dot.className = "w-2 h-2 rounded-full bg-red-500";
      pillText.textContent = "Cổng đã khóa";
      document.getElementById("gate-closed-reason").textContent = data.reason;
      showEnrollView(closedCard);
      return;
    }

    pill.className = "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-[#e7f9ed] text-[#16a34a] border border-emerald-200";
    dot.className = "w-2 h-2 rounded-full bg-[#16a34a]";
    pillText.textContent = "Đang mở đăng ký";
    showEnrollView(formCard);
  } catch (err) {
    pill.className = "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-red-50 text-red-700 border border-red-200";
    dot.className = "w-2 h-2 rounded-full bg-red-500";
    pillText.textContent = "Lỗi kết nối";
    document.getElementById("gate-closed-reason").textContent = err.message;
    showEnrollView(closedCard);
  }
}

async function runEnrollmentFlow() {
  const studentId = document.getElementById("enroll-student-id").value.trim().toUpperCase();
  const formErr = document.getElementById("form-error");
  const startBtn = document.getElementById("btn-start-enroll");

  formErr.classList.add("hidden");
  if (!studentId) {
    formErr.textContent = "Vui lòng nhập Mã số sinh viên (MSSV).";
    formErr.classList.remove("hidden");
    return;
  }

  // Tra cứu tự động Họ tên & Lớp từ danh sách học phần trước khi bật Camera
  startBtn.disabled = true;
  let studentInfo;
  try {
    studentInfo = await safeFetchJson(
      `/api/enroll/lookup?token=${encodeURIComponent(enrollToken)}&student_id=${encodeURIComponent(studentId)}`
    );
  } catch (err) {
    formErr.textContent = err.message;
    formErr.classList.remove("hidden");
    startBtn.disabled = false;
    return;
  }
  startBtn.disabled = false;

  const nameEl = document.getElementById("resolved-student-name");
  const metaEl = document.getElementById("resolved-student-meta");
  if (nameEl) nameEl.textContent = studentInfo.full_name || studentId;
  if (metaEl) metaEl.textContent = `${studentInfo.student_id} • ${studentInfo.class_code || ""}`;

  const promptEl = document.getElementById("enroll-prompt");
  const badgeEl = document.getElementById("enroll-step-badge");
  const progressEl = document.getElementById("enroll-progress");
  const chipCenter = document.getElementById("pose-chip-center");
  const chipLeft = document.getElementById("pose-chip-left");
  const chipRight = document.getElementById("pose-chip-right");

  setPoseChipState(chipCenter, "active");
  setPoseChipState(chipLeft, "idle");
  setPoseChipState(chipRight, "idle");
  progressEl.style.width = "15%";
  showEnrollView(cameraCard);

  let landmarker;
  try {
    badgeEl.textContent = "Chuẩn bị...";
    landmarker = await ensureFaceLandmarker(promptEl);
    await startCamera(videoEl);
  } catch (err) {
    showDoneState({
      ok: false,
      title: "Không thể bật Camera",
      message: formatSafariError("Thiết bị", err),
    });
    return;
  }

  const captured = { center: null, left: null, right: null };
  let step = "CENTER";
  let hold = 0;
  let lastVideoTime = -1;

  const submitPoses = async () => {
    stopCamera();
    badgeEl.textContent = "Đang lưu...";
    promptEl.textContent = "Đang tạo hồ sơ Face ID và khóa bảo vệ...";
    progressEl.style.width = "95%";

    try {
      const out = await safeFetchJson("/api/enroll/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          enroll_token: enrollToken,
          student_id: studentId,
          center_image: captured.center,
          left_image: captured.left,
          right_image: captured.right,
        }),
      });

      showDoneState({
        ok: true,
        title: "Đăng ký hoàn tất",
        message: out.message,
      });
    } catch (err) {
      showDoneState({
        ok: false,
        title: "Đăng ký chưa thành công",
        message: err.message,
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
        showDoneState({
          ok: false,
          title: "Gián đoạn phân tích 3D",
          message: formatSafariError("Face Mesh", detErr),
        });
        return;
      }

      const count = det.faceLandmarks ? det.faceLandmarks.length : 0;
      if (count !== 1) {
        hold = 0;
        promptEl.textContent =
          count === 0
            ? "Đưa mặt vào giữa khung Oval"
            : "Vui lòng đứng một mình trong khung hình";
        setScanLoop(requestAnimationFrame(loop));
        return;
      }

      const m = analyzeFace3D(
        det.faceLandmarks[0],
        det.faceBlendshapes?.[0]?.categories
      );

      if (step === "CENTER") {
        badgeEl.textContent = "Góc 1/3";
        promptEl.textContent = "Nhìn thẳng chính diện vào camera";
        if (m.centered && m.yawRatio > 0.44 && m.yawRatio < 0.56 && m.blinkScore < 0.2) {
          hold++;
          if (hold >= 10) {
            captured.center = captureVideoFrame(videoEl, canvas);
            setPoseChipState(chipCenter, "done");
            setPoseChipState(chipLeft, "active");
            step = "LEFT";
            hold = 0;
            progressEl.style.width = "45%";
          }
        } else {
          hold = 0;
        }
      } else if (step === "LEFT") {
        badgeEl.textContent = "Góc 2/3";
        promptEl.textContent = "Quay mặt nhẹ sang bên trái (~15°)";
        if (m.yawRatio > 0.61 && m.yawRatio < 0.84) {
          hold++;
          if (hold >= 8) {
            captured.left = captureVideoFrame(videoEl, canvas);
            setPoseChipState(chipLeft, "done");
            setPoseChipState(chipRight, "active");
            step = "RIGHT";
            hold = 0;
            progressEl.style.width = "75%";
          }
        } else {
          hold = 0;
        }
      } else if (step === "RIGHT") {
        badgeEl.textContent = "Góc 3/3";
        promptEl.textContent = "Quay mặt nhẹ sang bên phải (~15°)";
        if (m.yawRatio < 0.39 && m.yawRatio > 0.16) {
          hold++;
          if (hold >= 8) {
            captured.right = captureVideoFrame(videoEl, canvas);
            setPoseChipState(chipRight, "done");
            submitPoses();
            return;
          }
        } else {
          hold = 0;
        }
      }
    }
    setScanLoop(requestAnimationFrame(loop));
  };

  setScanLoop(requestAnimationFrame(loop));
}

document.getElementById("btn-start-enroll").addEventListener("click", runEnrollmentFlow);
document.getElementById("btn-back-form").addEventListener("click", () => {
  stopCamera();
  showEnrollView(formCard);
});
document.getElementById("btn-retry-enroll").addEventListener("click", () => {
  showEnrollView(formCard);
});

(function initEnrollApp() {
  if (window.lucide) window.lucide.createIcons();
  try {
    localStorage.removeItem("smartclass_mssv");
  } catch (_) {}
  const sidEl = document.getElementById("enroll-student-id");
  if (sidEl) sidEl.value = "";
  validateGate();
})();
