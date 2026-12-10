import {
  FaceLandmarker,
  FilesetResolver,
} from "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.14/vision_bundle.mjs";

let faceLandmarker = null;
let activeStream = null;
let scanLoopId = null;

export const CHALLENGES = [
  { id: "BLINK", label: "Hãy CHỚP MẮT tự nhiên 1 lần" },
  { id: "SMILE", label: "Hãy MỈM CƯỜI nhẹ" },
  { id: "TURN_LEFT", label: "Quay mặt nhẹ sang TRÁI (~15°)" },
  { id: "TURN_RIGHT", label: "Quay mặt nhẹ sang PHẢI (~15°)" },
];

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/**
 * Đọc JSON an toàn trên iPhone Safari:
 * Tránh lỗi "The string did not match the expected pattern" khi Safari gặp trang lỗi HTML
 * (ví dụ link Cloudflare Tunnel cũ hết hạn trả về mã 1033/530 hoặc lỗi mạng).
 */
export async function safeFetchJson(url, options = {}) {
  let resp;
  try {
    resp = await fetch(url, options);
  } catch (netErr) {
    throw new Error(
      "Không kết nối được tới máy chủ. Hãy kiểm tra Server trên PC hoặc quét lại mã QR mới."
    );
  }

  const rawText = await resp.text();
  let data = null;
  if (rawText) {
    try {
      data = JSON.parse(rawText);
    } catch (_) {
      // Phản hồi không phải JSON (thường là HTML từ Cloudflare Tunnel đã đóng)
      if (
        resp.status === 530 ||
        rawText.includes("1033") ||
        rawText.includes("Cloudflare Tunnel")
      ) {
        throw new Error(
          "Link QR cũ trên iPhone đã hết hạn do Server vừa khởi động lại. Vui lòng dùng Camera iPhone quét lại mã QR mới trên màn hình PC!"
        );
      }
      if (resp.status === 413) {
        throw new Error("Ảnh tải lên quá lớn (HTTP 413). Vui lòng thử lại.");
      }
      throw new Error(
        `Máy chủ trả về phản hồi không hợp lệ (HTTP ${resp.status}). Vui lòng quét lại mã QR mới trên màn hình PC.`
      );
    }
  }

  if (!resp.ok) {
    const detail =
      (data && (data.detail || data.message || data.reason)) ||
      `Yêu cầu thất bại (HTTP ${resp.status}).`;
    const err = new Error(detail);
    err.status = resp.status;
    throw err;
  }

  return data || {};
}

export function formatSafariError(stageLabel, err) {
  const msg = (err && err.message) || String(err);
  if (msg.includes("expected pattern")) {
    return `${stageLabel}: Link hoặc dữ liệu phiên trên Safari không còn khớp (hãy tải lại trang hoặc quét lại mã QR mới trên màn hình PC).`;
  }
  return `${stageLabel}: ${msg}`;
}

export function pickTwoRandomChallenges() {
  const pool = [...CHALLENGES];
  for (let i = pool.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [pool[i], pool[j]] = [pool[j], pool[i]];
  }
  return [pool[0], pool[1]];
}

export async function ensureFaceLandmarker(promptEl) {
  if (faceLandmarker) return faceLandmarker;
  if (promptEl) {
    promptEl.textContent = "Đang nạp mô hình 3D Face Mesh (~2 giây)...";
  }

  const wasmRoot = "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.14/wasm";
  const modelUrl =
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task";

  try {
    const visionGpu = await FilesetResolver.forVisionTasks(wasmRoot);
    faceLandmarker = await FaceLandmarker.createFromOptions(visionGpu, {
      baseOptions: { modelAssetPath: modelUrl, delegate: "GPU" },
      outputFaceBlendshapes: true,
      runningMode: "VIDEO",
      numFaces: 2,
    });
  } catch (_) {
    // Tạo mới hoàn toàn FilesetResolver khi chuyển sang CPU để tránh xung đột bộ nhớ WASM trên iOS WebKit
    const visionCpu = await FilesetResolver.forVisionTasks(wasmRoot);
    faceLandmarker = await FaceLandmarker.createFromOptions(visionCpu, {
      baseOptions: { modelAssetPath: modelUrl, delegate: "CPU" },
      outputFaceBlendshapes: true,
      runningMode: "VIDEO",
      numFaces: 2,
    });
  }
  return faceLandmarker;
}

export function setScanLoop(id) {
  scanLoopId = id;
}

export function clearScanLoop() {
  if (scanLoopId) {
    cancelAnimationFrame(scanLoopId);
    scanLoopId = null;
  }
}

export function getActiveStream() {
  return activeStream;
}

export function stopCamera(flashOverlayEl) {
  clearScanLoop();
  if (activeStream) {
    activeStream.getTracks().forEach((t) => t.stop());
    activeStream = null;
  }
  if (flashOverlayEl) {
    flashOverlayEl.classList.add("hidden");
  }
}

export async function startCamera(videoEl, flashOverlayEl) {
  stopCamera(flashOverlayEl);
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    throw new Error(
      "Trình duyệt chưa cấp quyền Camera (Trên iPhone vui lòng mở bằng Safari qua link HTTPS từ mã QR)."
    );
  }

  const constraintCandidates = [
    { video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } }, audio: false },
    { video: { facingMode: "user" }, audio: false },
    { video: true, audio: false },
  ];

  let lastErr = null;
  for (const constraints of constraintCandidates) {
    try {
      activeStream = await navigator.mediaDevices.getUserMedia(constraints);
      break;
    } catch (err) {
      lastErr = err;
    }
  }
  if (!activeStream) {
    throw lastErr || new Error("Không thể truy cập Camera trước.");
  }

  videoEl.setAttribute("playsinline", "true");
  videoEl.setAttribute("webkit-playsinline", "true");
  videoEl.muted = true;
  videoEl.srcObject = activeStream;
  await videoEl.play();

  // Chờ tới khi iOS Safari thực sự giải mã xong khung hình đầu tiên (readyState >= 2)
  let retries = 0;
  while (
    (videoEl.readyState < 2 || !videoEl.videoWidth || !videoEl.videoHeight) &&
    retries < 60
  ) {
    await sleep(50);
    retries++;
  }
  if (!videoEl.videoWidth || !videoEl.videoHeight) {
    throw new Error("Camera iPhone chưa sẵn sàng khung hình. Vui lòng bấm Quét lại.");
  }
}

export function isVideoFrameReady(videoEl) {
  return (
    Boolean(videoEl) &&
    videoEl.readyState >= 2 &&
    videoEl.videoWidth > 0 &&
    videoEl.videoHeight > 0
  );
}

export function captureVideoFrame(videoEl, canvasEl, quality = 0.85) {
  const srcW = videoEl.videoWidth || 640;
  const srcH = videoEl.videoHeight || 480;
  // Giới hạn chiều lớn nhất 640px để tránh tràn bộ nhớ Canvas iOS Safari và gửi qua Cloudflare siêu nhanh
  const maxDim = 640;
  const scale = Math.min(1, maxDim / Math.max(srcW, srcH));
  const targetW = Math.max(160, Math.round(srcW * scale));
  const targetH = Math.max(120, Math.round(srcH * scale));

  canvasEl.width = targetW;
  canvasEl.height = targetH;
  const ctx = canvasEl.getContext("2d");
  ctx.drawImage(videoEl, 0, 0, targetW, targetH);
  return canvasEl.toDataURL("image/jpeg", quality);
}

export function analyzeFace3D(landmarks, blendshapesCategories) {
  let minX = 1, maxX = 0, minY = 1, maxY = 0;
  for (const pt of landmarks) {
    if (pt.x < minX) minX = pt.x;
    if (pt.x > maxX) maxX = pt.x;
    if (pt.y < minY) minY = pt.y;
    if (pt.y > maxY) maxY = pt.y;
  }
  const faceW = maxX - minX;
  const faceH = maxY - minY;
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;

  const centered =
    cx > 0.28 && cx < 0.72 &&
    cy > 0.22 && cy < 0.76 &&
    faceW > 0.20 && faceW < 0.76 &&
    faceH > 0.24 && faceH < 0.86;

  const cheekA = landmarks[234];
  const cheekB = landmarks[454];
  const nose = landmarks[1];

  const minXCheek = cheekA.x < cheekB.x ? cheekA : cheekB;
  const maxXCheek = cheekA.x < cheekB.x ? cheekB : cheekA;

  const spanX = Math.max(maxXCheek.x - minXCheek.x, 0.001);
  const yawRatio = (nose.x - minXCheek.x) / spanX;

  const avgCheekZ = (minXCheek.z + maxXCheek.z) / 2;
  const noseProtrusion3D = avgCheekZ - nose.z;

  const bs = {};
  if (blendshapesCategories) {
    for (const item of blendshapesCategories) {
      bs[item.categoryName] = item.score;
    }
  }

  const blinkScore = ((bs.eyeBlinkLeft || 0) + (bs.eyeBlinkRight || 0)) / 2;
  const smileScore = ((bs.mouthSmileLeft || 0) + (bs.mouthSmileRight || 0)) / 2;

  return {
    centered,
    faceW,
    yawRatio,
    noseProtrusion3D,
    blinkScore,
    smileScore,
  };
}
