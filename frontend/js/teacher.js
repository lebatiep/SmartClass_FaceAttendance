let teacherPin = sessionStorage.getItem("smartclass_teacher_pin") || "";
let activeSocket = null;
let currentEnrollmentOpen = true;
let activeQrMode = "checkin"; // 'checkin' | 'enroll'
let latestQrUrls = { checkin: "", enroll: "" };
let selectedBulkFiles = [];
let allStudentsCache = [];
let lastDashLoadAt = 0;
let dashThrottleTimer = null;
const selectedStudentIds = new Set();

function refreshIcons() {
  if (window.lucide) window.lucide.createIcons();
}

function stripVietnamese(str) {
  return String(str || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/đ/g, "d")
    .replace(/Đ/g, "D")
    .toLowerCase();
}

function renderQr(containerId, text) {
  const el = document.getElementById(containerId);
  if (!el || !text || typeof window.qrcode !== "function") return;
  const qr = window.qrcode(0, "M");
  qr.addData(text);
  qr.make();
  el.innerHTML = qr.createSvgTag({ cellSize: 6, margin: 1 });
}

function photoUrl(relPath) {
  if (!relPath) return "";
  return `/api/teacher/photos/${relPath}?pin=${encodeURIComponent(teacherPin)}&t=${Date.now()}`;
}

async function teacherFetch(url, options = {}) {
  const headers = {
    ...(options.headers || {}),
    "X-Teacher-Pin": teacherPin,
  };
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(url, { ...options, headers });
  if (resp.status === 401) {
    sessionStorage.removeItem("smartclass_teacher_pin");
    teacherPin = "";
    showLoginView("Mã PIN không chính xác hoặc đã hết phiên.");
    throw new Error("Unauthorized");
  }
  return resp;
}

// -------------------------
// Navigation & View States
// -------------------------
function switchSection(sectionName) {
  ["live", "roster", "settings"].forEach((name) => {
    document
      .getElementById(`section-${name}`)
      .classList.toggle("hidden", name !== sectionName);
  });

  document.querySelectorAll(".nav-tab").forEach((btn) => {
    const isActive = btn.dataset.nav === sectionName;
    btn.className = isActive
      ? "nav-tab usth-nav-item active"
      : "nav-tab usth-nav-item";
  });

  const drawer = document.getElementById("mobile-menu-drawer");
  if (drawer) drawer.classList.add("hidden");
  refreshIcons();
}

document.querySelectorAll(".nav-tab").forEach((btn) => {
  btn.addEventListener("click", () => switchSection(btn.dataset.nav));
});

document.querySelectorAll("[data-mobile-nav]").forEach((btn) => {
  btn.addEventListener("click", () => switchSection(btn.dataset.mobileNav));
});

const mobileDrawer = document.getElementById("mobile-menu-drawer");
document.getElementById("btn-open-mobile-menu")?.addEventListener("click", () => {
  mobileDrawer?.classList.remove("hidden");
});
document.getElementById("btn-close-mobile-menu")?.addEventListener("click", () => {
  mobileDrawer?.classList.add("hidden");
});
mobileDrawer?.addEventListener("click", (e) => {
  if (e.target === mobileDrawer) mobileDrawer.classList.add("hidden");
});
document.getElementById("btn-mobile-logout")?.addEventListener("click", () => {
  mobileDrawer?.classList.add("hidden");
  document.getElementById("btn-logout")?.click();
});

function showLoginView(errMsg = "") {
  document.getElementById("login-view").classList.remove("hidden");
  document.getElementById("dashboard-view").classList.add("hidden");
  const errBox = document.getElementById("login-error");
  if (errMsg) {
    errBox.textContent = errMsg;
    errBox.classList.remove("hidden");
  } else {
    errBox.classList.add("hidden");
  }
  refreshIcons();
}

function showDashboardView() {
  document.getElementById("login-view").classList.add("hidden");
  document.getElementById("dashboard-view").classList.remove("hidden");
  refreshIcons();
}

function scheduleThrottledDashboardLoad() {
  const now = Date.now();
  const elapsed = now - lastDashLoadAt;
  if (elapsed >= 1000) {
    lastDashLoadAt = now;
    loadDashboard();
    return;
  }
  if (!dashThrottleTimer) {
    dashThrottleTimer = setTimeout(() => {
      dashThrottleTimer = null;
      lastDashLoadAt = Date.now();
      loadDashboard();
    }, Math.max(100, 1000 - elapsed));
  }
}

function connectTeacherSocket() {
  if (activeSocket) {
    activeSocket.close();
    activeSocket = null;
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  activeSocket = new WebSocket(
    `${proto}//${location.host}/ws/teacher?pin=${encodeURIComponent(teacherPin)}`
  );
  activeSocket.onmessage = () => {
    scheduleThrottledDashboardLoad();
  };
}

function openPhotoModal({ title, meta, refSrc, checkinSrc }) {
  document.getElementById("modal-student-title").textContent = title;
  document.getElementById("modal-student-meta").textContent = meta;

  const refImg = document.getElementById("modal-ref-img");
  const chkImg = document.getElementById("modal-checkin-img");

  refImg.src = refSrc || checkinSrc || "";
  chkImg.src = checkinSrc || refSrc || "";

  document.getElementById("photo-modal").classList.remove("hidden");
}

// -------------------------
// Dashboard Data Loader
// -------------------------
async function parseTeacherJson(resp) {
  const raw = await resp.text();
  if (!raw) return {};
  try {
    return JSON.parse(raw);
  } catch (_) {
    if (
      resp.status === 530 ||
      raw.toLowerCase().includes("<!doctype") ||
      raw.includes("1033") ||
      raw.includes("Cloudflare")
    ) {
      throw new Error(
        "Cửa sổ Server đen (run_iphone_demo.bat) đang tắt hoặc link Cloudflare cũ trên trình duyệt đã hết hạn! Hãy bật lại run_iphone_demo.bat để mở tab mới."
      );
    }
    throw new Error(`Phản hồi máy chủ không hợp lệ (HTTP ${resp.status}).`);
  }
}

async function loadDashboard() {
  try {
    const res = await teacherFetch("/api/teacher/dashboard");
    const data = await parseTeacherJson(res);
    const s = data.settings;
    const students = data.students || [];
    const attendance = data.attendance || [];

    showDashboardView();

    // Header & KPIs
    document.getElementById("dash-campus-title").textContent = s.campus_name;
    document.getElementById("teacher-ip-text").textContent = `IP máy hiện tại: ${data.teacher_ip}`;
    document.getElementById("today-label").textContent = data.today;
    document.getElementById("kpi-present").textContent = `${attendance.length} sinh viên`;
    const bellBadge = document.getElementById("nav-bell-badge");
    if (bellBadge) bellBadge.textContent = String(attendance.length);

    const enrolledTotal = students.filter((st) => st.vector_count > 0).length;
    document.getElementById("kpi-enrolled").textContent = `${enrolledTotal} / ${students.length}`;

    // Phòng chờ Ticketbox KPI
    const q = data.queue || { active_scanners: 0, max_concurrent: 15, waiting_total: 0 };
    document.getElementById("kpi-queue-text").textContent =
      `${q.active_scanners} / ${q.max_concurrent} luồng • ${q.waiting_total} chờ`;
    document.getElementById("cfg-max-concurrent").value = String(q.max_concurrent);

    const wifiText = s.require_wifi_match
      ? `Đang khóa (${s.allowed_cidr})`
      : "Đang mở tự do mọi mạng";
    document.getElementById("kpi-wifi").textContent = wifiText;
    document.getElementById("dash-wifi-summary").textContent = s.require_wifi_match
      ? `Đang khóa cứng theo dải mạng Wi-Fi trường: ${s.allowed_cidr}`
      : "Đang tắt kiểm tra Wi-Fi (cho phép điểm danh từ mọi mạng)";

    renderBlockedWifiAttempts(data.blocked_attempts || []);

    document.getElementById("cfg-campus-name").value = s.campus_name;
    document.getElementById("cfg-require-wifi").checked = Boolean(s.require_wifi_match);

    // QR Codes
    latestQrUrls.checkin = data.checkin_qr_url;
    latestQrUrls.enroll = data.enroll_qr_url;

    renderQr("qr-checkin-box", data.checkin_qr_url);
    document.getElementById("url-checkin-text").textContent = data.checkin_qr_url;

    currentEnrollmentOpen = Boolean(s.enrollment_open);
    const enrollBadge = document.getElementById("enroll-gate-badge");
    const toggleGateBtn = document.getElementById("btn-toggle-enroll-gate");
    const qrEnrollBox = document.getElementById("qr-enroll-box");

    renderQr("qr-enroll-box", data.enroll_qr_url);
    if (currentEnrollmentOpen) {
      enrollBadge.className = "usth-status-ok";
      enrollBadge.textContent = "Đang mở cho sinh viên đăng ký";
      toggleGateBtn.textContent = "Đóng cổng đăng ký";
      toggleGateBtn.className = "px-4 py-1.5 rounded-full text-xs font-semibold bg-[#e31e24] text-white hover:bg-red-700 transition";
      qrEnrollBox.style.opacity = "1";
      document.getElementById("url-enroll-text").textContent = data.enroll_qr_url;
    } else {
      enrollBadge.className = "usth-status-muted";
      enrollBadge.textContent = "Cổng đăng ký đầu kỳ đã đóng";
      toggleGateBtn.textContent = "Mở lại cổng đăng ký";
      toggleGateBtn.className = "usth-btn-primary px-4 py-1.5 text-xs";
      qrEnrollBox.style.opacity = "0.25";
      document.getElementById("url-enroll-text").textContent = "Liên kết cũ đã bị vô hiệu hóa.";
    }

    renderAttendanceTable(attendance);

    allStudentsCache = students;
    const validSet = new Set(allStudentsCache.map((st) => st.student_id));
    for (const sid of Array.from(selectedStudentIds)) {
      if (!validSet.has(sid)) selectedStudentIds.delete(sid);
    }
    populateClassFilterDropdown(allStudentsCache);
    applyStudentSearchAndRender();
  } catch (_) {}
}

// -------------------------
// Live Attendance Table with Photo Pairs
// -------------------------
function renderBlockedWifiAttempts(attempts) {
  const hintBtn = document.getElementById("kpi-wifi-blocked-hint");
  const box = document.getElementById("blocked-wifi-box");
  const listEl = document.getElementById("blocked-wifi-list");
  if (!box || !listEl) return;

  if (!attempts || !attempts.length) {
    box.classList.add("hidden");
    listEl.innerHTML = "";
    if (hintBtn) hintBtn.classList.add("hidden");
    return;
  }

  if (hintBtn) {
    hintBtn.textContent = `Có ${attempts.length} dải IP khác vừa bị chặn (Bấm để duyệt thêm)`;
    hintBtn.classList.remove("hidden");
    hintBtn.onclick = () => switchSection("settings");
  }

  box.classList.remove("hidden");
  listEl.innerHTML = attempts
    .map(
      (item) => `
      <div class="bg-white rounded-lg border border-amber-200 px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs">
        <div class="min-w-0">
          <p class="font-bold text-slate-900">
            IP: <span class="font-mono text-[#20328f]">${escapeHtml(item.client_ip)}</span>
            <span class="text-slate-400 font-normal">&rarr; Dải gợi ý:</span>
            <span class="font-mono text-amber-800">${escapeHtml(item.suggested_cidr)}</span>
          </p>
          <p class="text-[11px] text-slate-500 mt-0.5">
            ${escapeHtml(item.device_hint || "Thiết bị")} &bull; Lúc ${escapeHtml(item.last_seen || "--")} (${item.count || 1} lần thử)
          </p>
        </div>
        <button
          type="button"
          class="btn-allow-extra-cidr usth-btn-outline h-8 px-3 text-[11px] font-bold shrink-0"
          data-cidr="${escapeHtml(item.suggested_cidr)}"
        >
          + Gộp dải này
        </button>
      </div>`
    )
    .join("");

  listEl.querySelectorAll(".btn-allow-extra-cidr").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const cidr = btn.dataset.cidr;
      if (!cidr) return;
      btn.disabled = true;
      try {
        const res = await teacherFetch("/api/teacher/wifi/allow-cidr", {
          method: "POST",
          body: JSON.stringify({ cidr }),
        });
        if (!res.ok) {
          const err = await parseTeacherJson(res).catch(() => ({}));
          alert(err.detail || "Không thể gộp dải IP.");
          btn.disabled = false;
          return;
        }
        const toast = document.getElementById("wifi-toast");
        if (toast) {
          toast.textContent = `Đã gộp thêm cổng Wi-Fi ${cidr} vào danh sách hợp lệ.`;
          toast.classList.remove("hidden");
          setTimeout(() => toast.classList.add("hidden"), 3500);
        }
        loadDashboard();
      } catch (_) {
        btn.disabled = false;
      }
    });
  });
}
function renderAttendanceTable(records) {
  const tbody = document.getElementById("attendance-tbody");
  document.getElementById("checkin-counter").textContent = `${records.length} SV`;

  if (!records.length) {
    tbody.innerHTML = `
      <tr>
        <td colspan="5" class="py-12 px-4 text-center text-slate-400 text-sm">
          <div class="flex flex-col items-center gap-1.5">
            <i data-lucide="inbox" class="w-8 h-8 text-slate-300"></i>
            <span>Không có dữ liệu điểm danh hôm nay</span>
          </div>
        </td>
      </tr>`;
    refreshIcons();
    return;
  }

  tbody.innerHTML = records
    .map((r, idx) => {
      const timeStr = (r.checked_in_at || "").split("T")[1]?.slice(0, 8) || r.checked_in_at;
      const chkSrc = photoUrl(r.checkin_photo_rel_path);
      const refSrc = photoUrl(r.avatar_rel_path);

      const photoCell = chkSrc
        ? `<button type="button" class="photo-compare-trigger inline-flex items-center gap-2 group" data-idx="${idx}" title="Bấm phóng to đối chiếu">
             <img src="${chkSrc}" alt="Hôm nay" class="w-11 h-11 rounded-xl object-cover ring-2 ring-[#16a34a] group-hover:scale-105 transition" />
             ${
               refSrc
                 ? `<img src="${refSrc}" alt="Ảnh gốc" class="w-9 h-9 rounded-lg object-cover border border-[#bfd0f2] opacity-85 group-hover:opacity-100 transition" />`
                 : ""
             }
           </button>`
        : `<span class="inline-flex items-center justify-center w-11 h-11 rounded-xl bg-slate-100 text-[11px] text-slate-400">Không ảnh</span>`;

      return `
        <tr class="transition">
          <td>${photoCell}</td>
          <td>
            <p class="font-bold text-[#20328f]">${r.full_name}</p>
            <p class="text-xs text-slate-500"><span class="font-semibold text-[#e31e24]">${r.student_id}</span> &bull; ${r.class_code}</p>
          </td>
          <td>
            <span class="usth-status-ok">
              ${(r.liveness_score * 100).toFixed(0)}% người thật
            </span>
          </td>
          <td class="font-semibold text-slate-700">${r.similarity_score}</td>
          <td class="text-right text-xs font-medium text-slate-600 tabular-nums">${timeStr}</td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll(".photo-compare-trigger").forEach((btn) => {
    btn.addEventListener("click", () => {
      const r = records[Number(btn.dataset.idx)];
      const timeStr = (r.checked_in_at || "").split("T")[1]?.slice(0, 8) || r.checked_in_at;
      openPhotoModal({
        title: `${r.full_name} (${r.student_id})`,
        meta: `Giờ điểm danh: ${timeStr} • Người thật: ${(r.liveness_score * 100).toFixed(1)}% • Độ khớp: ${r.similarity_score}`,
        refSrc: photoUrl(r.avatar_rel_path),
        checkinSrc: photoUrl(r.checkin_photo_rel_path),
      });
    });
  });
}

// -------------------------
// Student Roster, Search & Portable Export
// -------------------------
let rosterToastTimer = null;
function showRosterToast(msg, isError = false) {
  const el = document.getElementById("roster-toast");
  if (!el) return;
  el.textContent = msg;
  el.className = isError
    ? "rounded-xl px-4 py-2.5 text-xs font-semibold bg-red-50 border border-red-200 text-[#e31e24]"
    : "rounded-xl px-4 py-2.5 text-xs font-semibold bg-[#e7f9ed] border border-emerald-200 text-[#16a34a]";
  el.classList.remove("hidden");
  if (rosterToastTimer) clearTimeout(rosterToastTimer);
  rosterToastTimer = setTimeout(() => el.classList.add("hidden"), 3500);
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function highlightMssvMatch(sid, rawQuery) {
  const cleanSid = String(sid || "");
  const q = String(rawQuery || "").trim().toUpperCase();
  if (!q) return escapeHtml(cleanSid);
  const idx = cleanSid.toUpperCase().indexOf(q);
  if (idx < 0) return escapeHtml(cleanSid);
  const before = escapeHtml(cleanSid.slice(0, idx));
  const match = escapeHtml(cleanSid.slice(idx, idx + q.length));
  const after = escapeHtml(cleanSid.slice(idx + q.length));
  return `${before}<mark class="bg-amber-200 text-[#e31e24] px-0.5 rounded font-extrabold">${match}</mark>${after}`;
}

function populateClassFilterDropdown(students) {
  const sel = document.getElementById("filter-class-select");
  const prev = sel.value || "ALL";
  const counts = {};
  for (const st of students) {
    const c = (st.class_code || "DEFAULT").toUpperCase();
    counts[c] = (counts[c] || 0) + 1;
  }
  const classes = Object.keys(counts).sort();
  sel.innerHTML =
    `<option value="ALL">Tất cả các lớp (${students.length})</option>` +
    classes.map((c) => `<option value="${c}">${c} (${counts[c]})</option>`).join("");
  sel.value = classes.includes(prev) ? prev : "ALL";

  const attExportSel = document.getElementById("attendance-export-class");
  if (attExportSel) {
    const prevAtt = attExportSel.value || "ALL";
    attExportSel.innerHTML =
      `<option value="ALL">Tất cả lớp (thứ tự import)</option>` +
      classes.map((c) => `<option value="${c}">Lớp ${c} (${counts[c]} SV)</option>`).join("");
    attExportSel.value = classes.includes(prevAtt) ? prevAtt : "ALL";
  }
}

function getFilteredStudents() {
  const mssvInput = document.getElementById("quick-mssv-input");
  const mssvQuery = stripVietnamese((mssvInput ? mssvInput.value : "").trim());
  const clearMssvBtn = document.getElementById("btn-clear-mssv");
  if (clearMssvBtn) {
    clearMssvBtn.classList.toggle("hidden", !mssvQuery);
  }

  const q = stripVietnamese(document.getElementById("search-student-input").value.trim());
  const cls = document.getElementById("filter-class-select").value || "ALL";

  // Gán STT thứ tự import gốc trong phạm vi lớp đang xem (1, 2, 3...)
  const classBaseList = allStudentsCache.filter(
    (st) => cls === "ALL" || (st.class_code || "").toUpperCase() === cls
  );
  const sttBySid = new Map();
  classBaseList.forEach((st, index) => {
    sttBySid.set(st.student_id, index + 1);
  });

  return classBaseList
    .filter((st) => {
      if (mssvQuery && !stripVietnamese(st.student_id).includes(mssvQuery)) {
        return false;
      }
      if (!q) return true;
      return (
        stripVietnamese(st.student_id).includes(q) ||
        stripVietnamese(st.full_name).includes(q) ||
        stripVietnamese(st.class_code).includes(q)
      );
    })
    .map((st) => ({
      ...st,
      _importStt: sttBySid.get(st.student_id) || 1,
    }));
}

function applyStudentSearchAndRender() {
  const filtered = getFilteredStudents();
  const rawMssvQuery = (document.getElementById("quick-mssv-input")?.value || "").trim();
  document.getElementById("roster-count").textContent = `${filtered.length} / ${allStudentsCache.length}`;

  const summaryEl = document.getElementById("selection-summary");
  const clearBtn = document.getElementById("btn-clear-selection");
  const selectAllChk = document.getElementById("chk-select-all");
  const bulkDelBtn = document.getElementById("btn-delete-selected");
  const bulkDelLabel = document.getElementById("btn-delete-selected-label");

  if (selectedStudentIds.size > 0) {
    summaryEl.innerHTML = `Đã chọn <strong class="text-[#20328f]">${selectedStudentIds.size} sinh viên</strong>`;
    clearBtn.classList.remove("hidden");
    if (bulkDelBtn && bulkDelLabel) {
      bulkDelLabel.textContent = `Xóa đã chọn (${selectedStudentIds.size})`;
      bulkDelBtn.classList.remove("hidden");
    }
  } else {
    summaryEl.textContent = `Sẽ xuất ${filtered.length} SV đang hiển thị`;
    clearBtn.classList.add("hidden");
    if (bulkDelBtn) bulkDelBtn.classList.add("hidden");
  }

  selectAllChk.checked =
    filtered.length > 0 && filtered.every((st) => selectedStudentIds.has(st.student_id));

  const tbody = document.getElementById("students-tbody");
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="py-12 text-center text-slate-400">Không tìm thấy sinh viên nào khớp mã hoặc bộ lọc</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((st, idx) => {
      const enrolled = st.vector_count > 0;
      const locked = Number(st.is_face_locked) === 1;
      const checked = selectedStudentIds.has(st.student_id);
      const refSrc = photoUrl(st.avatar_rel_path);

      const avatarHtml = refSrc
        ? `<img src="${refSrc}" alt="${escapeHtml(st.student_id)}" data-idx="${idx}" class="roster-avatar w-10 h-10 rounded-xl object-cover border border-[#bfd0f2] cursor-pointer hover:scale-105 transition" />`
        : `<span class="inline-flex items-center justify-center w-10 h-10 rounded-xl bg-slate-100 text-xs text-slate-400">--</span>`;

      const lockBtnHtml = enrolled
        ? `<button type="button" class="btn-lock px-3 py-1 rounded-full text-xs font-semibold border transition ${
            locked
              ? "usth-btn-outline"
              : "bg-amber-50 border-amber-300 text-amber-700 hover:bg-amber-100"
          }" data-sid="${escapeHtml(st.student_id)}" data-locked="${locked ? 1 : 0}">
            ${locked ? "Mở khóa" : "Khóa"}
          </button>`
        : "";

      const deleteBtnHtml = `
        <button
          type="button"
          class="btn-delete-student inline-flex items-center gap-1 px-3 py-1 rounded-full text-xs font-semibold border border-[#e31e24]/45 text-[#e31e24] bg-white hover:bg-red-50 transition"
          data-sid="${escapeHtml(st.student_id)}"
          data-name="${escapeHtml(st.full_name)}"
          title="Xóa sinh viên khỏi lớp"
        >
          <span>Xóa</span>
        </button>`;

      return `
        <tr class="${checked ? "bg-[#eef3fb]" : ""} transition">
          <td class="text-center">
            <input type="checkbox" class="chk-student-row w-4 h-4 rounded border-slate-400 text-[#20328f]" data-sid="${escapeHtml(st.student_id)}" ${checked ? "checked" : ""} />
          </td>
          <td class="text-center font-semibold text-slate-500 tabular-nums">${st._importStt}</td>
          <td>${avatarHtml}</td>
          <td class="font-bold text-[#20328f]">${highlightMssvMatch(st.student_id, rawMssvQuery)}</td>
          <td class="font-medium text-slate-800">${escapeHtml(st.full_name)}</td>
          <td>
            <span class="px-2.5 py-0.5 rounded-md bg-[#eef3fb] text-[#20328f] text-xs font-semibold">${escapeHtml(st.class_code)}</span>
          </td>
          <td class="text-center">
            ${
              enrolled
                ? `<span class="usth-status-ok">Đã có Face ID</span>`
                : `<span class="usth-status-muted">Chưa có ảnh</span>`
            }
          </td>
          <td class="text-center">
            <div class="inline-flex items-center justify-center gap-1.5">
              ${lockBtnHtml}
              ${deleteBtnHtml}
            </div>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll(".chk-student-row").forEach((chk) => {
    chk.addEventListener("change", () => {
      if (chk.checked) selectedStudentIds.add(chk.dataset.sid);
      else selectedStudentIds.delete(chk.dataset.sid);
      applyStudentSearchAndRender();
    });
  });

  tbody.querySelectorAll(".roster-avatar").forEach((imgEl) => {
    imgEl.addEventListener("click", () => {
      const st = filtered[Number(imgEl.dataset.idx)];
      const src = photoUrl(st.avatar_rel_path);
      openPhotoModal({
        title: `${st.full_name} (${st.student_id})`,
        meta: `Lớp: ${st.class_code} • STT lớp: #${st._importStt} • Hồ sơ gốc đã lưu`,
        refSrc: src,
        checkinSrc: src,
      });
    });
  });

  tbody.querySelectorAll(".btn-lock").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sid = btn.dataset.sid;
      const nextLocked = btn.dataset.locked !== "1";
      await teacherFetch(`/api/teacher/students/${encodeURIComponent(sid)}/lock`, {
        method: "POST",
        body: JSON.stringify({ locked: nextLocked }),
      });
      loadDashboard();
    });
  });

  tbody.querySelectorAll(".btn-delete-student").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sid = btn.dataset.sid;
      const name = btn.dataset.name || sid;
      if (!confirm(`Bạn có chắc muốn xóa sinh viên ${name} (${sid}) khỏi danh sách lớp?`)) {
        return;
      }
      const res = await teacherFetch(`/api/teacher/students/${encodeURIComponent(sid)}`, {
        method: "DELETE",
      });
      if (res.ok) {
        selectedStudentIds.delete(sid);
        showRosterToast(`Đã xóa sinh viên ${name} (${sid}).`);
        loadDashboard();
      } else {
        const err = await parseTeacherJson(res).catch(() => ({}));
        showRosterToast(err.detail || "Không thể xóa sinh viên.", true);
      }
    });
  });
}

document.getElementById("quick-mssv-input")?.addEventListener("input", applyStudentSearchAndRender);
document.getElementById("btn-clear-mssv")?.addEventListener("click", () => {
  const inp = document.getElementById("quick-mssv-input");
  if (inp) {
    inp.value = "";
    inp.focus();
  }
  applyStudentSearchAndRender();
});

document.getElementById("search-student-input").addEventListener("input", applyStudentSearchAndRender);
document.getElementById("filter-class-select").addEventListener("change", applyStudentSearchAndRender);

document.getElementById("btn-delete-selected")?.addEventListener("click", async () => {
  const ids = Array.from(selectedStudentIds);
  if (!ids.length) return;
  if (!confirm(`Bạn có chắc muốn xóa ${ids.length} sinh viên đã chọn khỏi danh sách?`)) {
    return;
  }
  const res = await teacherFetch("/api/teacher/students/bulk-delete", {
    method: "POST",
    body: JSON.stringify({ student_ids: ids }),
  });
  if (res.ok) {
    selectedStudentIds.clear();
    showRosterToast(`Đã xóa ${ids.length} sinh viên đã chọn.`);
    loadDashboard();
  } else {
    const err = await parseTeacherJson(res).catch(() => ({}));
    showRosterToast(err.detail || "Không thể xóa hàng loạt.", true);
  }
});

document.getElementById("chk-select-all").addEventListener("change", (e) => {
  const filtered = getFilteredStudents();
  for (const st of filtered) {
    if (e.target.checked) selectedStudentIds.add(st.student_id);
    else selectedStudentIds.delete(st.student_id);
  }
  applyStudentSearchAndRender();
});

document.getElementById("btn-clear-selection").addEventListener("click", () => {
  selectedStudentIds.clear();
  applyStudentSearchAndRender();
});

async function triggerPortableExport(format) {
  const btn =
    format === "zip"
      ? document.getElementById("btn-export-pack-zip")
      : document.getElementById("btn-export-roster-xlsx");
  const origHtml = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = "Đang xuất...";

  try {
    const visibleIds = getFilteredStudents().map((st) => st.student_id);
    const payload = {
      format,
      student_ids: selectedStudentIds.size > 0 ? Array.from(selectedStudentIds) : visibleIds,
      class_filter: document.getElementById("filter-class-select").value || "ALL",
      search_query: document.getElementById("search-student-input").value.trim() || null,
    };

    const resp = await teacherFetch("/api/teacher/students/export", {
      method: "POST",
      body: JSON.stringify(payload),
    });

    if (!resp.ok) {
      const errJson = await resp.json();
      throw new Error(errJson.detail || "Không thể xuất hồ sơ.");
    }

    const disposition = resp.headers.get("Content-Disposition") || "";
    const match = disposition.match(/filename="([^"]+)"/);
    const filename = match ? match[1] : `HoSo_SinhVien.${format}`;

    const blob = await resp.blob();
    const dlUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = dlUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(dlUrl);
  } catch (err) {
    alert(err.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = origHtml;
    refreshIcons();
  }
}

document.getElementById("btn-export-pack-zip").addEventListener("click", () => triggerPortableExport("zip"));
document.getElementById("btn-export-roster-xlsx").addEventListener("click", () => triggerPortableExport("xlsx"));

// -------------------------
// Bulk Import Modal Logic
// -------------------------
const bulkModal = document.getElementById("bulk-modal");
const bulkInput = document.getElementById("bulk-files-input");
const bulkDropzone = document.getElementById("bulk-dropzone");
const bulkInfo = document.getElementById("bulk-selected-info");
const bulkBtn = document.getElementById("btn-run-bulk-import");
const bulkResultBox = document.getElementById("bulk-result-box");

document.getElementById("btn-open-bulk-modal").addEventListener("click", () => {
  bulkResultBox.classList.add("hidden");
  bulkModal.classList.remove("hidden");
});
document.getElementById("btn-close-bulk-modal").addEventListener("click", () => {
  bulkModal.classList.add("hidden");
});

function updateSelectedFilesList(fileList) {
  selectedBulkFiles = Array.from(fileList || []);
  if (!selectedBulkFiles.length) {
    bulkInfo.textContent = "Hỗ trợ .xlsx, .csv, .zip, .jpg, .png (chọn nhiều tệp cùng lúc)";
    bulkBtn.disabled = true;
    return;
  }
  const preview = selectedBulkFiles.slice(0, 2).map((f) => f.name).join(", ");
  const extra = selectedBulkFiles.length > 2 ? ` (+${selectedBulkFiles.length - 2} tệp khác)` : "";
  bulkInfo.innerHTML = `<strong class="text-blue-600">Đã chọn ${selectedBulkFiles.length} tệp:</strong> ${preview}${extra}`;
  bulkBtn.disabled = false;
}

bulkInput.addEventListener("change", () => updateSelectedFilesList(bulkInput.files));
bulkDropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  bulkDropzone.classList.add("border-blue-500", "bg-blue-50/50");
});
bulkDropzone.addEventListener("dragleave", () => {
  bulkDropzone.classList.remove("border-blue-500", "bg-blue-50/50");
});
bulkDropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  bulkDropzone.classList.remove("border-blue-500", "bg-blue-50/50");
  if (e.dataTransfer?.files?.length) updateSelectedFilesList(e.dataTransfer.files);
});

bulkBtn.addEventListener("click", async () => {
  if (!selectedBulkFiles.length) return;
  bulkBtn.disabled = true;
  const origText = bulkBtn.textContent;
  bulkBtn.textContent = `Đang xử lý ${selectedBulkFiles.length} tệp...`;
  bulkResultBox.classList.add("hidden");

  try {
    const formData = new FormData();
    for (const f of selectedBulkFiles) formData.append("files", f);
    formData.append("default_class_code", document.getElementById("bulk-default-class").value.trim() || "ICT-K23");
    formData.append("force_class_code", document.getElementById("bulk-force-class").checked ? "true" : "false");
    formData.append("overwrite_locked", document.getElementById("bulk-overwrite-locked").checked ? "true" : "false");

    const res = await teacherFetch("/api/teacher/bulk-import", {
      method: "POST",
      body: formData,
    });
    const out = await parseTeacherJson(res);
    if (!res.ok) throw new Error(out.detail || "Tải lên hàng loạt thất bại.");

    const r = out.report;
    const errNote =
      r.errors && r.errors.length
        ? `<p class="mt-1 text-amber-700">Lưu ý (${r.errors.length}): ${r.errors.slice(0, 3).join(" | ")}</p>`
        : "";

    bulkResultBox.className = "rounded-xl p-3.5 text-xs mb-4 bg-emerald-50 border border-emerald-200 text-emerald-800";
    bulkResultBox.innerHTML = `
      <p class="font-bold">Hoàn tất xử lý ${r.total_records} hồ sơ!</p>
      <p class="mt-0.5">Đã nạp Face ID &amp; khóa bảo vệ: <strong>${r.enrolled_with_face} sinh viên</strong></p>
      ${r.roster_only_no_photo ? `<p>Đã thêm tên (chưa có ảnh): ${r.roster_only_no_photo} SV</p>` : ""}
      ${errNote}
    `;
    bulkResultBox.classList.remove("hidden");
    bulkInput.value = "";
    updateSelectedFilesList([]);
    loadDashboard();
  } catch (err) {
    bulkResultBox.className = "rounded-xl p-3.5 text-xs mb-4 bg-red-50 border border-red-200 text-red-700";
    bulkResultBox.textContent = err.message;
    bulkResultBox.classList.remove("hidden");
    bulkBtn.disabled = false;
  } finally {
    bulkBtn.textContent = origText;
  }
});

document.getElementById("btn-download-template").addEventListener("click", () => {
  window.open(`/api/teacher/template.xlsx?pin=${encodeURIComponent(teacherPin)}`, "_blank");
});

// -------------------------
// QR Switcher, Fullscreen Projector & Other Controls
// -------------------------
document.getElementById("btn-mode-checkin").addEventListener("click", () => {
  activeQrMode = "checkin";
  document.getElementById("btn-mode-checkin").className = "py-2 px-3 rounded-full bg-[#20328f] text-white shadow-sm transition";
  document.getElementById("btn-mode-enroll").className = "py-2 px-3 rounded-full text-slate-600 hover:text-[#20328f] transition";
  document.getElementById("panel-qr-checkin").classList.remove("hidden");
  document.getElementById("panel-qr-enroll").classList.add("hidden");
});

document.getElementById("btn-mode-enroll").addEventListener("click", () => {
  activeQrMode = "enroll";
  document.getElementById("btn-mode-enroll").className = "py-2 px-3 rounded-full bg-[#20328f] text-white shadow-sm transition";
  document.getElementById("btn-mode-checkin").className = "py-2 px-3 rounded-full text-slate-600 hover:text-[#20328f] transition";
  document.getElementById("panel-qr-enroll").classList.remove("hidden");
  document.getElementById("panel-qr-checkin").classList.add("hidden");
});

document.getElementById("btn-fullscreen-qr").addEventListener("click", () => {
  const isEnroll = activeQrMode === "enroll";
  const url = isEnroll ? latestQrUrls.enroll : latestQrUrls.checkin;
  document.getElementById("fs-qr-badge").textContent = isEnroll
    ? "Buổi học đầu tiên"
    : "Điểm danh hàng ngày";
  document.getElementById("fs-qr-title").textContent = isEnroll
    ? "Đăng ký Khuôn mặt Đầu kỳ"
    : document.getElementById("dash-campus-title").textContent;
  document.getElementById("fs-qr-url").textContent = url;
  renderQr("fs-qr-box", url);
  document.getElementById("qr-fullscreen-modal").classList.remove("hidden");
});

document.getElementById("btn-close-fs-qr").addEventListener("click", () => {
  document.getElementById("qr-fullscreen-modal").classList.add("hidden");
});

document.getElementById("btn-close-modal").addEventListener("click", () => {
  document.getElementById("photo-modal").classList.add("hidden");
});
document.getElementById("photo-modal").addEventListener("click", (e) => {
  if (e.target.id === "photo-modal") document.getElementById("photo-modal").classList.add("hidden");
});

async function submitTeacherLogin() {
  const pin = document.getElementById("teacher-pin-input").value.trim();
  if (!pin) {
    showLoginView("Vui lòng nhập mã PIN quản trị.");
    return;
  }
  const res = await fetch("/api/teacher/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pin }),
  });
  if (!res.ok) {
    showLoginView("Mã PIN quản trị không chính xác. Vui lòng thử lại.");
    return;
  }
  teacherPin = pin;
  sessionStorage.setItem("smartclass_teacher_pin", pin);
  document.getElementById("teacher-pin-input").value = "";
  await loadDashboard();
  connectTeacherSocket();
}

document.getElementById("btn-login").addEventListener("click", submitTeacherLogin);
document.getElementById("teacher-pin-input")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    submitTeacherLogin();
  }
});

document.getElementById("btn-logout").addEventListener("click", () => {
  sessionStorage.removeItem("smartclass_teacher_pin");
  teacherPin = "";
  if (activeSocket) activeSocket.close();
  showLoginView();
});

document.getElementById("btn-toggle-enroll-gate").addEventListener("click", async () => {
  await teacherFetch("/api/teacher/enrollment-gate", {
    method: "POST",
    body: JSON.stringify({ enrollment_open: !currentEnrollmentOpen, rotate_token: false }),
  });
  loadDashboard();
});

document.getElementById("btn-rotate-enroll-qr").addEventListener("click", async () => {
  await teacherFetch("/api/teacher/enrollment-gate", {
    method: "POST",
    body: JSON.stringify({ enrollment_open: true, rotate_token: true }),
  });
  loadDashboard();
});

document.getElementById("btn-save-wifi").addEventListener("click", async () => {
  const campusName = document.getElementById("cfg-campus-name").value.trim();
  const customCidr = document.getElementById("cfg-custom-cidr").value.trim();
  const reqWifi = document.getElementById("cfg-require-wifi").checked;
  const toast = document.getElementById("wifi-toast");

  const res = await teacherFetch("/api/teacher/wifi", {
    method: "POST",
    body: JSON.stringify({
      campus_name: campusName,
      custom_cidr: customCidr || null,
      lock_to_current_ip: true,
      require_wifi_match: reqWifi,
      attendance_open: true,
      probe_multi_wan: !customCidr,
    }),
  });
  if (!res.ok) {
    const err = await parseTeacherJson(res).catch(() => ({}));
    alert(err.detail || "Lỗi cấu hình Wi-Fi.");
    return;
  }
  toast.textContent = "Đã lưu và ghim mạng Wi-Fi trường thành công.";
  toast.classList.remove("hidden");
  setTimeout(() => toast.classList.add("hidden"), 3000);
  loadDashboard();
});

document.getElementById("btn-scan-multi-wan")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-scan-multi-wan");
  const toast = document.getElementById("wifi-toast");
  btn.disabled = true;
  const origText = btn.textContent;
  btn.textContent = "Đang quét cổng WAN...";
  try {
    const res = await teacherFetch("/api/teacher/wifi/scan-wan", { method: "POST" });
    const data = await parseTeacherJson(res);
    toast.textContent = `Đã gộp đa cổng mạng trường: ${data.allowed_cidr}`;
    toast.classList.remove("hidden");
    setTimeout(() => toast.classList.add("hidden"), 4000);
    loadDashboard();
  } catch (err) {
    alert(err.message || "Không thể quét đa cổng WAN.");
  } finally {
    btn.disabled = false;
    btn.textContent = origText;
  }
});

async function submitAddSingleStudent() {
  const sidInput = document.getElementById("new-sid");
  const nameInput = document.getElementById("new-name");
  const clsInput = document.getElementById("new-class");
  const sid = sidInput.value.trim().toUpperCase();
  const name = nameInput.value.trim();
  const cls = clsInput.value.trim().toUpperCase() || "ICT-K23";

  if (!sid || !name) {
    showRosterToast("Vui lòng nhập đầy đủ Mã sinh viên (MSSV) và Họ tên.", true);
    if (!sid) sidInput.focus();
    else nameInput.focus();
    return;
  }

  const res = await teacherFetch("/api/teacher/students", {
    method: "POST",
    body: JSON.stringify({ student_id: sid, full_name: name, class_code: cls }),
  });
  if (!res.ok) {
    const err = await parseTeacherJson(res).catch(() => ({}));
    showRosterToast(err.detail || "Không thể thêm sinh viên.", true);
    return;
  }

  sidInput.value = "";
  nameInput.value = "";
  sidInput.focus();
  showRosterToast(`Đã lưu sinh viên ${name} (${sid}) vào lớp ${cls}.`);
  loadDashboard();
}

document.getElementById("btn-add-student").addEventListener("click", submitAddSingleStudent);
["new-sid", "new-name", "new-class"].forEach((id) => {
  document.getElementById(id)?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submitAddSingleStudent();
    }
  });
});

document.getElementById("btn-reset-today").addEventListener("click", async () => {
  await teacherFetch("/api/teacher/attendance/today", { method: "DELETE" });
  loadDashboard();
});

document.getElementById("btn-save-queue-limit").addEventListener("click", async () => {
  const val = parseInt(document.getElementById("cfg-max-concurrent").value.trim(), 10) || 15;
  await teacherFetch("/api/teacher/queue/config", {
    method: "POST",
    body: JSON.stringify({ max_concurrent: Math.max(1, Math.min(100, val)) }),
  });
  loadDashboard();
});

document.getElementById("btn-change-pin")?.addEventListener("click", async () => {
  const curEl = document.getElementById("cfg-current-pin");
  const newEl = document.getElementById("cfg-new-pin");
  const toast = document.getElementById("pin-change-toast");
  const currentPin = (curEl?.value || "").trim();
  const newPin = (newEl?.value || "").trim();

  const showPinToast = (msg, ok) => {
    if (!toast) return;
    toast.textContent = msg;
    toast.className = ok
      ? "rounded-xl p-3 text-sm font-medium bg-[#e7f9ed] border border-emerald-200 text-[#16a34a]"
      : "rounded-xl p-3 text-sm font-medium bg-red-50 border border-red-200 text-red-700";
    toast.classList.remove("hidden");
  };

  if (!currentPin || newPin.length < 4) {
    showPinToast("Vui lòng nhập mã PIN hiện tại và mã PIN mới (ít nhất 4 ký tự).", false);
    return;
  }

  try {
    const resp = await teacherFetch("/api/teacher/change-pin", {
      method: "POST",
      body: JSON.stringify({ current_pin: currentPin, new_pin: newPin }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      showPinToast(data.detail || "Không thể đổi mã PIN.", false);
      return;
    }
    teacherPin = newPin;
    sessionStorage.setItem("smartclass_teacher_pin", newPin);
    if (curEl) curEl.value = "";
    if (newEl) newEl.value = "";
    connectTeacherSocket();
    showPinToast(data.message || "Đã đổi mã PIN thành công!", true);
  } catch (err) {
    showPinToast(err.message || "Lỗi kết nối máy chủ.", false);
  }
});

document.getElementById("btn-export-csv").addEventListener("click", async () => {
  const btn = document.getElementById("btn-export-csv");
  const origHtml = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = "Đang xuất Excel...";
  try {
    const cls = document.getElementById("attendance-export-class")?.value || "ALL";
    const resp = await teacherFetch(
      `/api/teacher/attendance/export.xlsx?class_code=${encodeURIComponent(cls)}`
    );
    if (!resp.ok) {
      const err = await parseTeacherJson(resp);
      throw new Error(err.detail || "Không thể xuất file Excel điểm danh.");
    }
    const disp = resp.headers.get("Content-Disposition") || "";
    const utf8Match = disp.match(/filename\*=UTF-8''([^;]+)/i);
    const asciiMatch = disp.match(/filename="([^"]+)"/i);
    const filename = utf8Match
      ? decodeURIComponent(utf8Match[1])
      : asciiMatch
      ? asciiMatch[1]
      : "DiemDanh.xlsx";

    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (err) {
    alert(err.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = origHtml;
    refreshIcons();
  }
});

(async function initTeacherApp() {
  refreshIcons();
  if (teacherPin) {
    await loadDashboard();
    connectTeacherSocket();
  } else {
    showLoginView();
  }
})();
