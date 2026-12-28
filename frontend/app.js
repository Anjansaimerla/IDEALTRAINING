const API_BASE = "";

const LOCKED_SUBJECTS = ["Python", "C", "C++", "Java", "DSA", "Data Analysis"];

const state = {
  token: sessionStorage.getItem("it_token") || null,
  user: null,
  studentExams: [],
  pendingExamForInstructions: null,
  adminExams: [],
  adminStudents: [],
  adminAccessRows: [],
  adminLeaderboardRows: [],
  adminLogRows: [],
  adminTop50: { r1: [], r2: [], r3: [], fulltime: [] },
  activeTop50Key: "r1",
  adminBankQuestions: [],
  activeArena: null,
  timerInterval: null,
  monitorInterval: null,
  timerSeconds: 0,
  pendingRosterFile: null,
};

function $(id) {
  return document.getElementById(id);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(msg, type = "info") {
  const container = $("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }

  const res = await fetch(`${API_BASE}${path}`, { cache: "no-store", ...options, headers });
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const err = await res.json();
      if (err.detail) detail = err.detail;
    } catch (_) {}
    throw new Error(detail);
  }
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) return res.json();
  return res;
}

function getAcademicCycleYear(now = new Date()) {
  const currentYear = now.getFullYear();
  const currentMonth = now.getMonth() + 1;
  return currentMonth >= 3 ? currentYear : currentYear - 1;
}

function computeCohortFromSelectedYear(selectedYear) {
  const yr = Number(selectedYear);
  if (!Number.isInteger(yr) || yr < 1 || yr > 4) {
    return { cohortStart: null, studyYear: null, status: "Select Year" };
  }
  const cycleYear = getAcademicCycleYear();
  const cohortStart = cycleYear - (yr - 1);
  return { cohortStart, studyYear: yr, status: "Active" };
}

// --- Auth Gateway ---

function switchAuthTab(mode) {
  const isLogin = mode === "login";
  $("tab-login").classList.toggle("active", isLogin);
  $("tab-register").classList.toggle("active", !isLogin);
  $("login-form").classList.toggle("hidden", !isLogin);
  $("register-form").classList.toggle("hidden", isLogin);
}

function updateAcademicYearPreview() {
  const selectedYear = $("reg-year")?.value || "";
  const { cohortStart, studyYear, status } = computeCohortFromSelectedYear(selectedYear);
  const pill = $("preview-status-pill");
  if (!studyYear) {
    $("preview-joining").textContent = "--";
    $("preview-study-year").textContent = "--";
    pill.textContent = "Select Year";
    pill.className = "pill pill-muted";
    return;
  }
  $("preview-joining").textContent = `${cohortStart} Cohort`;
  $("preview-study-year").textContent = `Year ${studyYear}`;
  pill.textContent = status;
  pill.className = "pill pill-success";
}

function updatePasswordCounter() {
  const len = $("reg-password").value.length;
  const counter = $("reg-pass-counter");
  counter.textContent = `${len}/8`;
  counter.classList.toggle("limit", len >= 8);
}

async function handleLogin(e) {
  e.preventDefault();
  try {
    const data = await apiFetch("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({
        identifier: $("login-identifier").value.trim(),
        password: $("login-password").value,
      }),
    });
    state.token = data.access_token;
    state.user = data.user;
    sessionStorage.setItem("it_token", state.token);
    showToast(`Signed in as ${data.user.name}`, "success");
    renderApp();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function handleRegister(e) {
  e.preventDefault();
  const current_year = Number($("reg-year").value);
  if (!Number.isInteger(current_year) || current_year < 1 || current_year > 4) {
    return showToast("Please select your Current Academic Year (1–4).", "error");
  }
  const password = $("reg-password").value;
  const confirm_password = $("reg-confirm").value;
  if (password.length > 8) return showToast("Password must be at most 8 characters.", "error");
  if (password !== confirm_password) return showToast("Password and Confirm Password do not match.", "error");

  try {
    const data = await apiFetch("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({
        name: $("reg-name").value.trim(),
        reg_no: $("reg-no").value.trim().toUpperCase(),
        branch: $("reg-branch").value.trim().toUpperCase(),
        sec: $("reg-sec").value.trim().toUpperCase(),
        current_year,
        password,
        confirm_password,
      }),
    });
    state.token = data.access_token;
    state.user = data.user;
    sessionStorage.setItem("it_token", state.token);
    showToast("Registration complete. Welcome to IDEAL TRAINING!", "success");
    renderApp();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function logout() {
  stopArenaTimer();
  stopMonitorPolling();
  state.token = null;
  state.user = null;
  state.activeArena = null;
  state.pendingExamForInstructions = null;
  sessionStorage.removeItem("it_token");
  sessionStorage.removeItem("it_cbt_active");
  localStorage.removeItem("it_token");
  $("app-shell").classList.add("hidden");
  $("admin-portal").classList.add("hidden");
  $("student-portal").classList.add("hidden");
  $("auth-view").classList.remove("hidden");
  $("login-password").value = "";
}

async function restoreSession() {
  localStorage.removeItem("it_token");
  if (!state.token) return;
  try {
    state.user = await apiFetch("/api/auth/me");
    renderApp();
  } catch (_) {
    logout();
  }
}

function renderApp() {
  if (!state.user) return;
  $("auth-view").classList.add("hidden");
  $("app-shell").classList.remove("hidden");

  const isAdmin = state.user.role === "admin";
  $("topbar-role-badge").textContent = isAdmin ? "Admin Control Center" : "Candidate CBT Portal";
  $("topbar-user-info").innerHTML = isAdmin
    ? `<span class="mono">admin</span>`
    : `<span class="mono tabular">${escapeHtml(state.user.reg_no)}</span> · ${escapeHtml(state.user.name)} · Year <span class="mono tabular">${state.user.calculated_year ?? state.user.study_status}</span>`;

  $("admin-portal").classList.toggle("hidden", !isAdmin);
  $("student-portal").classList.toggle("hidden", isAdmin);

  if (isAdmin) loadAdminDashboard();
  else {
    loadStudentDashboard().then(() => {
      const savedCbt = sessionStorage.getItem("it_cbt_active");
      if (savedCbt) {
        try {
          const parsed = JSON.parse(savedCbt);
          const isTrulyInProgress = state.studentExams.some(
            (ex) => ex.exam_id === parsed.examId && ex.in_progress
          );
          if (parsed && parsed.examId && parsed.userId === state.user.id && isTrulyInProgress) {
            startExamArena(parsed.examId, true);
          } else {
            sessionStorage.removeItem("it_cbt_active");
          }
        } catch (_) {
          sessionStorage.removeItem("it_cbt_active");
        }
      }
    });
  }
}

// --- STUDENT PORTAL & NTA JEE MAIN CBT ---

async function loadStudentDashboard() {
  renderStudentFunnel();
  await Promise.all([loadStudentExams(), loadStudentSubmissions(), loadStudentLeaderboard()]);
}

function renderStudentFunnel() {
  const u = state.user;
  $("student-training-badge").innerHTML = u.full_training_status
    ? `<span class="pill pill-success">Full Training Selected</span>`
    : `<span class="pill pill-accent">Active Round ${u.current_unlocked_round}</span>`;

  const steps = [
    { round: 1, title: "Round 1 · Easy", desc: "Initial 3-section placement screening" },
    { round: 2, title: "Round 2 · Intermediate", desc: "Intermediate technical & aptitude CBT" },
    { round: 3, title: "Round 3 · Hard", desc: "Final screening assessment" },
    { round: 4, title: "Full Training", desc: "Shortlisted for final placement batch" },
  ];

  $("student-funnel-stepper").innerHTML = steps
    .map((s) => {
      let cls = "funnel-step";
      let pill = `<span class="pill pill-muted">Locked</span>`;
      if (s.round <= 3) {
        if (u.full_training_status || u.current_unlocked_round > s.round) {
          cls += " completed";
          pill = `<span class="pill pill-success">Qualified</span>`;
        } else if (u.current_unlocked_round === s.round) {
          cls += " unlocked";
          pill = `<span class="pill pill-accent">Unlocked</span>`;
        }
      } else if (u.full_training_status) {
        cls += " completed";
        pill = `<span class="pill pill-success">Selected</span>`;
      }
      return `
        <div class="${cls}">
          <div class="funnel-step-top">
            <span class="funnel-step-title">${s.title}</span>
            ${pill}
          </div>
          <p class="funnel-step-desc">${s.desc}</p>
        </div>
      `;
    })
    .join("");
}

async function loadStudentExams() {
  try {
    const exams = await apiFetch("/api/student/exams");
    state.studentExams = exams;
    const grid = $("student-exams-grid");

    const filter = $("stu-lb-exam-filter");
    const prevVal = filter.value;
    filter.innerHTML =
      `<option value="">Global (All Rounds)</option>` +
      exams.map((ex) => `<option value="${ex.exam_id}">${escapeHtml(ex.title)} (R${ex.round_number})</option>`).join("");
    filter.value = prevVal;

    if (!exams.length) {
      grid.innerHTML = `
        <div class="card">
          <h3 class="card-title">No Active Exams Assigned</h3>
          <p class="card-sub">Your portal is gated by the Administrator. Once you are added to an active round, it will appear here.</p>
        </div>
      `;
      return;
    }

    grid.innerHTML = exams
      .map((ex) => {
        let statusPill = `<span class="pill pill-accent">Ready</span>`;
        let btnLabel = "Proceed to Instructions";
        if (ex.is_finished) {
          statusPill = `<span class="pill pill-muted">Exam Finished</span>`;
          btnLabel = "Exam Finished";
        } else if (ex.is_qualified) {
          statusPill = `<span class="pill pill-success">Completed &amp; Qualified</span>`;
          btnLabel = "Completed";
        } else if (!ex.is_round_unlocked) {
          statusPill = `<span class="pill pill-muted">Locked (Round ${ex.round_number})</span>`;
          btnLabel = "Locked";
        } else if (!ex.questions_ready) {
          statusPill = `<span class="pill pill-warning">Awaiting Questions</span>`;
          btnLabel = "Unavailable";
        } else if (ex.attempts_remaining <= 0) {
          statusPill = `<span class="pill pill-danger">No Attempts Left</span>`;
          btnLabel = "Attempts Exhausted";
        } else if (ex.in_progress) {
          statusPill = `<span class="pill pill-warning">In Progress</span>`;
          btnLabel = "Resume Exam";
        }

        return `
          <div class="card exam-card">
            <div>
              <div class="admin-exam-top">
                <span class="pill pill-muted">${escapeHtml(ex.subject)} · R${ex.round_number} (${ex.difficulty})</span>
                ${statusPill}
              </div>
              <h3 class="card-title mt-1">${escapeHtml(ex.title)}</h3>
              <p class="card-sub mono tabular">Apt: ${ex.aptitude_count} · Soft: ${ex.soft_skills_count} · ${escapeHtml(ex.subject)}: ${ex.subject_count} · ${ex.duration_minutes}m</p>
            </div>

            <div class="exam-stats">
              <div>
                <span class="metric-caption">Cutoff</span>
                <span class="exam-stat-val mono tabular">${ex.qualification_mark}%</span>
              </div>
              <div>
                <span class="metric-caption">Attempts</span>
                <span class="exam-stat-val mono tabular">${ex.attempts_used}/${ex.max_attempts}</span>
              </div>
              <div>
                <span class="metric-caption">Best Score</span>
                <span class="exam-stat-val mono tabular">${ex.best_score}%</span>
              </div>
            </div>

            <button
              class="btn btn-primary btn-full start-exam-btn"
              data-exam-id="${ex.exam_id}"
              ${ex.can_start ? "" : "disabled"}
            >
              ${ex.can_start ? btnLabel : btnLabel}
            </button>
          </div>
        `;
      })
      .join("");

    grid.querySelectorAll(".start-exam-btn").forEach((btn) => {
      btn.addEventListener("click", () => openExamInstructions(Number(btn.dataset.examId)));
    });
  } catch (err) {
    showToast(err.message, "error");
  }
}

function openExamInstructions(examId) {
  const ex = state.studentExams.find((e) => e.exam_id === examId);
  if (!ex) return;
  if (ex.in_progress) {
    startExamArena(examId, true);
    return;
  }
  state.pendingExamForInstructions = ex;

  $("stu-tab-exams").classList.add("hidden");
  $("stu-instructions-view").classList.remove("hidden");
  $("inst-exam-title").textContent = `General Instructions — ${ex.title}`;
  $("inst-subject-name").textContent = ex.subject;
  $("inst-marks").textContent = `+${ex.marks_per_question}`;
  $("inst-duration").textContent = `${ex.duration_minutes}`;
  $("inst-agree-check").checked = false;
  $("inst-begin-btn").disabled = true;
}

function closeExamInstructions() {
  state.pendingExamForInstructions = null;
  $("stu-instructions-view").classList.add("hidden");
  $("stu-tab-exams").classList.remove("hidden");
}

async function beginExamFromInstructions() {
  const ex = state.pendingExamForInstructions;
  if (!ex) return;
  await startExamArena(ex.exam_id);
}

async function startExamArena(examId, isResume = false) {
  try {
    const data = await apiFetch(`/api/student/exams/${examId}/start`);
    const qStates = {};
    const answers = {};
    (data.questions || []).forEach((q) => {
      qStates[q.id] = "not-visited";
      answers[q.id] = "";
    });

    let firstSection =
      (data.sections || []).find((s) => (data.questions || []).some((q) => q.section === s.key))?.key || "Aptitude";
    let firstIdx = 0;

    if (data.draft_state && typeof data.draft_state === "object") {
      Object.assign(qStates, data.draft_state.q_states || {});
      Object.assign(answers, data.draft_state.answers || {});
      if (data.draft_state.active_section) firstSection = data.draft_state.active_section;
      if (typeof data.draft_state.active_index === "number") firstIdx = data.draft_state.active_index;
    } else if (isResume) {
      try {
        const saved = JSON.parse(sessionStorage.getItem("it_cbt_active") || "{}");
        if (saved.examId === examId) {
          Object.assign(qStates, saved.qStates || {});
          Object.assign(answers, saved.answers || {});
          if (saved.activeSection) firstSection = saved.activeSection;
          if (typeof saved.activeIndexInSection === "number") firstIdx = saved.activeIndexInSection;
        }
      } catch (_) {}
    }

    state.activeArena = {
      ...data,
      activeSection: firstSection,
      activeIndexInSection: firstIdx,
      qStates,
      answers,
    };
    persistCbtSession();

    $("stu-instructions-view").classList.add("hidden");
    $("stu-tab-exams").classList.add("hidden");
    $("student-funnel-card").classList.add("hidden");
    $("student-subnav").classList.add("hidden");
    $("stu-exam-arena").classList.remove("hidden");

    const initials = (state.user.name || "IT")
      .split(" ")
      .map((w) => w[0])
      .join("")
      .slice(0, 2)
      .toUpperCase();
    $("arena-cand-photo").textContent = initials;
    $("arena-cand-name").textContent = state.user.name;
    $("arena-cand-reg").textContent = state.user.reg_no || "--";
    $("arena-round-pill").textContent = `Round ${data.round_number} · ${data.difficulty}`;
    $("arena-subject-pill").textContent = data.subject;
    $("arena-attempt-pill").textContent = `Attempt ${data.attempt_number}/${data.max_attempts}`;
    $("arena-cutoff-pill").textContent = `Cutoff: ${data.qualification_mark}%`;
    $("arena-marking-pill").textContent = `+${data.marks_per_question} Marks | 0 Negative Marking`;
    $("arena-title").textContent = `${data.title}`;

    let remainingSec = (data.duration_minutes || 30) * 60;
    if (data.started_at) {
      const elapsedSec = Math.floor((Date.now() - Date.parse(data.started_at)) / 1000);
      remainingSec = remainingSec - Math.max(0, elapsedSec);
    }
    renderCbtArena();
    enableCbtLockdown();
    if (remainingSec <= 0) {
      $("arena-timer").textContent = "00:00:00";
      showToast("Time expired — auto-submitting CBT assessment.", "info");
      await submitExamArena(true);
      return;
    }
    startArenaCountdown(remainingSec);
  } catch (err) {
    sessionStorage.removeItem("it_cbt_active");
    showToast(err.message, "error");
  }
}

function persistCbtSession(syncToServer = false, useKeepalive = false) {
  if (!state.activeArena) return;
  sessionStorage.setItem(
    "it_cbt_active",
    JSON.stringify({
      userId: state.user?.id || null,
      examId: state.activeArena.exam_id,
      activeSection: state.activeArena.activeSection,
      activeIndexInSection: state.activeArena.activeIndexInSection,
      qStates: state.activeArena.qStates,
      answers: state.activeArena.answers,
    })
  );
  if (syncToServer && state.token) {
    saveExamProgressToServer(useKeepalive);
  }
}

function saveExamProgressToServer(useKeepalive = false) {
  if (!state.activeArena || !state.token) return;
  const payload = JSON.stringify({
    answers: state.activeArena.answers || {},
    q_states: state.activeArena.qStates || {},
    active_section: state.activeArena.activeSection,
    active_index: state.activeArena.activeIndexInSection || 0,
  });
  fetch(`${API_BASE}/api/student/exams/${state.activeArena.exam_id}/progress`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${state.token}`,
    },
    body: payload,
    keepalive: useKeepalive,
  })
    .then(async (res) => {
      if (res.status === 403 && !useKeepalive && state.activeArena) {
        exitExamArena();
        showToast("Your exam access was canceled or ended by the administrator.", "error");
        await loadStudentDashboard();
      }
    })
    .catch(() => {});
}

function getSectionQuestions(sectionKey) {
  if (!state.activeArena) return [];
  return (state.activeArena.questions || []).filter((q) => q.section === sectionKey);
}

function getActiveQuestion() {
  if (!state.activeArena) return null;
  const list = getSectionQuestions(state.activeArena.activeSection);
  return list[state.activeArena.activeIndexInSection] || list[0] || null;
}

function syncCurrentInputToState() {
  const q = getActiveQuestion();
  if (!q || !state.activeArena) return;
  const checkedOpt = document.querySelector('input[name="cbt-mcq-opt"]:checked');
  if (checkedOpt) {
    state.activeArena.answers[q.id] = checkedOpt.value;
    return;
  }
  const editor = $("cbt-answer-editor");
  if (editor) state.activeArena.answers[q.id] = editor.value;
}

function renderCbtArena() {
  const arena = state.activeArena;
  if (!arena) return;

  const curQ = getActiveQuestion();
  if (curQ && arena.qStates[curQ.id] === "not-visited") {
    arena.qStates[curQ.id] = "not-answered";
  }
  persistCbtSession(false, false);

  $("cbt-section-tabs").innerHTML = (arena.sections || [])
    .map((sec, idx) => {
      const count = getSectionQuestions(sec.key).length;
      const isActive = arena.activeSection === sec.key;
      return `
        <button class="cbt-sec-tab ${isActive ? "active" : ""}" data-sec="${escapeHtml(sec.key)}" type="button">
          Section ${idx + 1}: ${escapeHtml(sec.label)} <span class="mono tabular">(${count})</span>
        </button>
      `;
    })
    .join("");

  $("cbt-section-tabs").querySelectorAll(".cbt-sec-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      syncCurrentInputToState();
      arena.activeSection = btn.dataset.sec;
      arena.activeIndexInSection = 0;
      renderCbtArena();
    });
  });

  const canvas = $("cbt-question-canvas");
  const secQs = getSectionQuestions(arena.activeSection);
  if (!curQ) {
    canvas.innerHTML = `<p class="card-sub">No questions configured in this section.</p>`;
  } else {
    const savedAns = arena.answers[curQ.id] || "";
    const hasOptions = Array.isArray(curQ.options) && curQ.options.length === 4;
    canvas.innerHTML = `
      <div class="admin-exam-top">
        <strong>Question No. ${arena.activeIndexInSection + 1} of ${secQs.length}</strong>
        <span class="pill pill-success mono tabular">+${arena.marks_per_question} Marks | 0 Negative Marking</span>
      </div>
      <div class="card-sub mt-1">${escapeHtml(curQ.title)} · ${escapeHtml(curQ.section)} (${escapeHtml(curQ.difficulty)})</div>
      <p class="mt-2" style="font-size:0.96rem;font-weight:500;">${escapeHtml(curQ.statement)}</p>
      ${
        hasOptions
          ? `<div class="form-stack mt-2">
              ${curQ.options
                .map(
                  (opt, idx) => `
                  <label class="mcq-option-row ${savedAns === opt ? "selected" : ""}">
                    <input
                      type="radio"
                      name="cbt-mcq-opt"
                      value="${escapeHtml(opt)}"
                      ${savedAns === opt ? "checked" : ""}
                    />
                    <span class="mono"><strong>(${String.fromCharCode(65 + idx)})</strong></span>
                    <span>${escapeHtml(opt)}</span>
                  </label>
                `
                )
                .join("")}
            </div>`
          : `<div class="field mt-2">
              <label for="cbt-answer-editor">Your Response</label>
              <textarea id="cbt-answer-editor" class="code-editor" placeholder="Enter your answer...">${escapeHtml(savedAns)}</textarea>
            </div>`
      }
    `;
    if (hasOptions) {
      canvas.querySelectorAll('input[name="cbt-mcq-opt"]').forEach((radio) => {
        radio.addEventListener("change", () => {
          arena.answers[curQ.id] = radio.value;
          persistCbtSession(true, false);
          canvas.querySelectorAll(".mcq-option-row").forEach((lbl) => lbl.classList.remove("selected"));
          radio.closest(".mcq-option-row")?.classList.add("selected");
        });
      });
    }
  }

  // Palette Counters across entire exam
  const counts = { "not-visited": 0, "not-answered": 0, answered: 0, marked: 0, "answered-marked": 0 };
  (arena.questions || []).forEach((q) => {
    counts[arena.qStates[q.id] || "not-visited"] += 1;
  });
  $("cbt-palette-counters").innerHTML = `
    <div class="legend-item"><span class="nta-shape pal-not-visited">${counts["not-visited"]}</span> Not Visited</div>
    <div class="legend-item"><span class="nta-shape pal-not-answered">${counts["not-answered"]}</span> Not Answered</div>
    <div class="legend-item"><span class="nta-shape pal-answered">${counts.answered}</span> Answered</div>
    <div class="legend-item"><span class="nta-shape pal-marked">${counts.marked}</span> Marked</div>
    <div class="legend-item" style="grid-column: span 2;"><span class="nta-shape pal-answered-marked">${counts["answered-marked"]}</span> Answered &amp; Marked</div>
  `;

  const secObj = (arena.sections || []).find((s) => s.key === arena.activeSection);
  $("cbt-pal-section-label").textContent = secObj ? secObj.label : arena.activeSection;

  $("cbt-palette-grid").innerHTML = secQs
    .map((q, idx) => {
      const st = arena.qStates[q.id] || "not-visited";
      const isCur = idx === arena.activeIndexInSection;
      return `
        <button class="pal-btn pal-${st} ${isCur ? "current" : ""}" data-qidx="${idx}" type="button">
          ${idx + 1}
        </button>
      `;
    })
    .join("");

  $("cbt-palette-grid").querySelectorAll(".pal-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      syncCurrentInputToState();
      arena.activeIndexInSection = Number(btn.dataset.qidx);
      renderCbtArena();
    });
  });
}

function stepCbtQuestion(delta) {
  const arena = state.activeArena;
  if (!arena) return;
  const secQs = getSectionQuestions(arena.activeSection);
  const nextIdx = arena.activeIndexInSection + delta;
  if (nextIdx >= 0 && nextIdx < secQs.length) {
    arena.activeIndexInSection = nextIdx;
    return;
  }
  const secs = (arena.sections || []).map((s) => s.key);
  const curSecIdx = secs.indexOf(arena.activeSection);
  const step = delta >= 0 ? 1 : -1;
  for (let i = 1; i <= secs.length; i++) {
    const nextKey = secs[(curSecIdx + step * i + secs.length) % secs.length];
    const list = getSectionQuestions(nextKey);
    if (list.length > 0) {
      arena.activeSection = nextKey;
      arena.activeIndexInSection = delta >= 0 ? 0 : list.length - 1;
      break;
    }
  }
}

function handleCbtAction(action) {
  const arena = state.activeArena;
  const q = getActiveQuestion();
  if (!arena || !q) return;
  syncCurrentInputToState();
  const hasAnswer = Boolean((arena.answers[q.id] || "").trim());

  if (action === "clear") {
    arena.answers[q.id] = "";
    arena.qStates[q.id] = "not-answered";
    renderCbtArena();
    persistCbtSession(true, false);
    return;
  }
  if (action === "prev") {
    stepCbtQuestion(-1);
  } else if (action === "next") {
    stepCbtQuestion(1);
  } else if (action === "save-next") {
    arena.qStates[q.id] = hasAnswer ? "answered" : "not-answered";
    stepCbtQuestion(1);
  } else if (action === "mark-next") {
    arena.qStates[q.id] = hasAnswer ? "answered-marked" : "marked";
    stepCbtQuestion(1);
  }
  renderCbtArena();
  persistCbtSession(true, false);
}

function startArenaCountdown(totalSeconds) {
  stopArenaTimer();
  state.timerSeconds = Math.max(1, totalSeconds);
  const timerEl = $("arena-timer");
  const renderClock = () => {
    const hrs = String(Math.floor(state.timerSeconds / 3600)).padStart(2, "0");
    const mins = String(Math.floor((state.timerSeconds % 3600) / 60)).padStart(2, "0");
    const secs = String(state.timerSeconds % 60).padStart(2, "0");
    timerEl.textContent = `${hrs}:${mins}:${secs}`;
    timerEl.classList.toggle("warn", state.timerSeconds <= 300 && state.timerSeconds > 60);
    timerEl.classList.toggle("danger", state.timerSeconds <= 60);
  };
  renderClock();
  state.timerInterval = setInterval(() => {
    state.timerSeconds -= 1;
    if (state.timerSeconds <= 0) {
      stopArenaTimer();
      timerEl.textContent = "00:00:00";
      showToast("Time expired — auto-submitting CBT assessment.", "info");
      submitExamArena(true);
      return;
    }
    renderClock();
    if (state.timerSeconds % 5 === 0) {
      saveExamProgressToServer(false);
    }
  }, 1000);
}

function stopArenaTimer() {
  if (state.timerInterval) {
    clearInterval(state.timerInterval);
    state.timerInterval = null;
  }
}

let cbtLockdownCleanup = null;

function requestCbtFullscreen() {
  const el = document.documentElement;
  if (!document.fullscreenElement && el.requestFullscreen) {
    el.requestFullscreen().catch(() => {
      // Browser may block automatic fullscreen on page reload without user gesture; overlay prompts user
      if (state.activeArena) {
        $("cbt-fullscreen-overlay")?.classList.remove("hidden");
      }
    });
  }
}

function updateProctorPill() {
  const pill = $("cbt-proctor-pill");
  if (!pill || !state.activeArena) return;
  const v = state.activeArena.violations || 0;
  pill.textContent = `Proctored · Warnings: ${v}/3`;
  pill.classList.remove("hidden");
  pill.classList.toggle("pill-danger", v >= 2);
  pill.classList.toggle("pill-warning", v < 2);
}

function recordProctoringViolation(reason) {
  if (!state.activeArena || state.activeArena.submitting) return;
  const now = Date.now();
  if (state.activeArena.lastViolationAt && now - state.activeArena.lastViolationAt < 1200) return;
  state.activeArena.lastViolationAt = now;
  state.activeArena.violations = (state.activeArena.violations || 0) + 1;
  const v = state.activeArena.violations;
  updateProctorPill();

  if (v >= 3) {
    showToast(`${reason}. Maximum warnings (3/3) reached — auto-submitting exam.`, "error");
    state.activeArena.submitting = true;
    submitExamArena(true);
    return;
  }
  showToast(`Warning ${v}/3: ${reason}. Tab switching & exiting fullscreen are prohibited.`, "error");
}

function enableCbtLockdown() {
  disableCbtLockdown();
  if (!state.activeArena) return;
  state.activeArena.violations = state.activeArena.violations || 0;
  state.activeArena.submitting = false;
  document.body.classList.add("cbt-lockdown");
  updateProctorPill();
  requestCbtFullscreen();

  const blockAction = (e) => {
    if (!state.activeArena) return;
    e.preventDefault();
    showToast("Copy, paste, selection, and right-click are disabled during the exam.", "error");
  };

  const blockKeys = (e) => {
    if (!state.activeArena) return;
    const key = (e.key || "").toLowerCase();
    const ctrlOrCmd = e.ctrlKey || e.metaKey;
    const isDevTools =
      e.key === "F12" ||
      (ctrlOrCmd && (e.shiftKey || e.altKey) && ["i", "j", "c", "k", "u"].includes(key)) ||
      (ctrlOrCmd && ["u", "c", "v", "x", "a", "s", "p"].includes(key));
    if (isDevTools) {
      e.preventDefault();
      e.stopPropagation();
      showToast("Keyboard shortcuts and developer tools are disabled during the exam.", "error");
    }
  };

  const onVisibilityChange = () => {
    if (document.hidden && state.activeArena) {
      recordProctoringViolation("Tab switch or minimized window detected");
    }
  };

  const onWindowBlur = () => {
    if (state.activeArena && !document.hidden) {
      recordProctoringViolation("Window focus lost");
    }
  };

  const onFullscreenChange = () => {
    if (!state.activeArena) return;
    if (!document.fullscreenElement) {
      $("cbt-fullscreen-overlay")?.classList.remove("hidden");
      recordProctoringViolation("Exited fullscreen mode");
    } else {
      $("cbt-fullscreen-overlay")?.classList.add("hidden");
    }
  };

  ["copy", "cut", "paste", "contextmenu", "selectstart", "dragstart"].forEach((evt) => {
    document.addEventListener(evt, blockAction, true);
  });
  document.addEventListener("keydown", blockKeys, true);
  document.addEventListener("visibilitychange", onVisibilityChange);
  window.addEventListener("blur", onWindowBlur);
  document.addEventListener("fullscreenchange", onFullscreenChange);

  cbtLockdownCleanup = () => {
    ["copy", "cut", "paste", "contextmenu", "selectstart", "dragstart"].forEach((evt) => {
      document.removeEventListener(evt, blockAction, true);
    });
    document.removeEventListener("keydown", blockKeys, true);
    document.removeEventListener("visibilitychange", onVisibilityChange);
    window.removeEventListener("blur", onWindowBlur);
    document.removeEventListener("fullscreenchange", onFullscreenChange);
  };
}

function disableCbtLockdown() {
  if (cbtLockdownCleanup) {
    cbtLockdownCleanup();
    cbtLockdownCleanup = null;
  }
  document.body.classList.remove("cbt-lockdown");
  $("cbt-fullscreen-overlay")?.classList.add("hidden");
  $("cbt-proctor-pill")?.classList.add("hidden");
  if (document.fullscreenElement && document.exitFullscreen) {
    document.exitFullscreen().catch(() => {});
  }
}

function exitExamArena() {
  stopArenaTimer();
  disableCbtLockdown();
  state.activeArena = null;
  sessionStorage.removeItem("it_cbt_active");
  $("stu-exam-arena").classList.add("hidden");
  $("stu-instructions-view").classList.add("hidden");
  $("student-funnel-card").classList.remove("hidden");
  $("student-subnav").classList.remove("hidden");
  $("stu-tab-exams").classList.remove("hidden");
}

function openSubmitConfirmModal() {
  const arena = state.activeArena;
  if (!arena) return;
  syncCurrentInputToState();

  const summaryRows = (arena.sections || [])
    .map((sec) => {
      const qs = getSectionQuestions(sec.key);
      let ans = 0;
      let marked = 0;
      qs.forEach((q) => {
        const st = arena.qStates[q.id];
        if (st === "answered" || st === "answered-marked") ans += 1;
        if (st === "marked" || st === "answered-marked") marked += 1;
      });
      return `
        <tr>
          <td><strong>${escapeHtml(sec.label)}</strong></td>
          <td class="mono tabular">${qs.length}</td>
          <td class="mono tabular">${ans}</td>
          <td class="mono tabular">${qs.length - ans}</td>
          <td class="mono tabular">${marked}</td>
        </tr>
      `;
    })
    .join("");

  $("modal-title").textContent = "Confirm Assessment Submission";
  $("modal-sub").textContent = "Review your section-wise response summary before final submission";
  $("modal-body").innerHTML = `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr><th>Section</th><th>Total</th><th>Answered</th><th>Not Answered</th><th>Marked</th></tr>
        </thead>
        <tbody>${summaryRows}</tbody>
      </table>
    </div>
    <div class="inline-controls mt-2">
      <button id="modal-confirm-cancel" class="btn btn-ghost" type="button">Return to Test</button>
      <button id="modal-confirm-submit" class="btn btn-success" type="button">Confirm &amp; Submit Test</button>
    </div>
  `;
  $("modal-overlay").classList.remove("hidden");
  $("modal-confirm-cancel").addEventListener("click", closeModal);
  $("modal-confirm-submit").addEventListener("click", async () => {
    closeModal();
    await submitExamArena(false);
  });
}

async function submitExamArena(isAuto = false) {
  if (!state.activeArena || state.activeArena._submitting) return;
  state.activeArena._submitting = true;
  syncCurrentInputToState();
  const answers = { ...state.activeArena.answers };
  const examId = state.activeArena.exam_id;

  try {
    $("arena-submit-btn").disabled = true;
    const res = await apiFetch(`/api/student/exams/${examId}/submit`, {
      method: "POST",
      body: JSON.stringify({ answers }),
    });
    stopArenaTimer();
    exitExamArena();
    state.user = await apiFetch("/api/auth/me");
    await loadStudentDashboard();
    showPostTestScorecardModal(res);
    if (isAuto) showToast("Time expired — assessment auto-submitted.", "info");
  } catch (err) {
    if (state.activeArena) state.activeArena._submitting = false;
    showToast(err.message, "error");
  } finally {
    $("arena-submit-btn").disabled = false;
  }
}

function showPostTestScorecardModal(res) {
  const sb = res.section_breakdown || {};
  $("modal-title").textContent = "NTA-Style CBT Scorecard";
  $("modal-sub").textContent = `${state.user.name} (${state.user.reg_no}) · Marks: ${res.total_marks}/${res.max_marks} (${res.score}%) · Rank #${res.exam_rank ?? "-"}`;
  $("modal-body").innerHTML = `
    <div class="grid-3">
      ${["Aptitude", "Soft Skills", "Subject"]
        .map((sec) => {
          const info = sb[sec] || { marks: 0, max_marks: 0, correct: 0, total: 0 };
          return `
            <div class="elevated-panel">
              <span class="metric-caption">${sec}</span>
              <div class="mono tabular mt-1"><strong>${info.marks} / ${info.max_marks}</strong></div>
              <div class="card-sub mono tabular">${info.correct}/${info.total} correct</div>
            </div>
          `;
        })
        .join("")}
    </div>
    <div class="elevated-panel">
      <div><strong>Qualification Status (Cutoff ${res.qualification_mark}%):</strong> ${res.is_qualified ? `<span class="pill pill-success">Qualified (Round ${res.current_unlocked_round} Unlocked)</span>` : `<span class="pill pill-danger">Not Qualified</span>`}</div>
    </div>
  `;
  $("modal-overlay").classList.remove("hidden");
}

async function loadStudentSubmissions() {
  try {
    const subs = await apiFetch("/api/student/submissions");
    const tbody = $("student-submissions-tbody");
    if (!subs.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="card-sub">No submissions recorded yet.</td></tr>`;
      return;
    }
    tbody.innerHTML = subs
      .map(
        (s) => `
        <tr>
          <td>${escapeHtml(s.exam_title)}</td>
          <td>${escapeHtml(s.subject)}</td>
          <td class="mono tabular">R${s.round_number}</td>
          <td class="mono tabular">#${s.attempt_number}</td>
          <td class="mono tabular">${s.aptitude_score ?? 0} / ${s.soft_skills_score ?? 0} / ${s.subject_score ?? 0}</td>
          <td class="mono tabular"><strong>${s.score}%</strong></td>
          <td>${s.is_qualified ? `<span class="pill pill-success">Qualified</span>` : `<span class="pill pill-danger">Not Qualified</span>`}</td>
          <td class="mono tabular">${new Date(s.submitted_at).toLocaleString()}</td>
        </tr>
      `
      )
      .join("");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function loadStudentLeaderboard() {
  const examId = $("stu-lb-exam-filter").value;
  await renderLeaderboardInto("student-leaderboard-tbody", examId);
}

// --- ADMIN PORTAL ---

async function loadAdminDashboard() {
  await Promise.all([loadAdminStudents(), loadAdminExams()]);
  await Promise.all([loadAdminAccess(), loadAdminLeaderboard(), loadAdminTop50(), loadAdminCacheTab()]);
}

function populateFilterOptions(rows) {
  const years = [...new Set(rows.map((r) => (r.calculated_year ? String(r.calculated_year) : r.study_status)).filter(Boolean))].sort();
  const branches = [...new Set(rows.map((r) => (r.branch || "").trim()).filter(Boolean))].sort();
  const secs = [...new Set(rows.map((r) => (r.sec || "").trim()).filter(Boolean))].sort();

  ["ex", "ros", "acc", "ana"].forEach((p) => {
    const yEl = $(`${p}-f-year`);
    const bEl = $(`${p}-f-branch`);
    const sEl = $(`${p}-f-sec`);
    if (!yEl || !bEl || !sEl) return;
    const prevY = yEl.value;
    const prevB = bEl.value;
    const prevS = sEl.value;
    yEl.innerHTML = `<option value="">All Years</option>` + years.map((y) => `<option value="${escapeHtml(y)}">${/^\d+$/.test(y) ? `Year ${y}` : escapeHtml(y)}</option>`).join("");
    bEl.innerHTML = `<option value="">All Branches</option>` + branches.map((b) => `<option value="${escapeHtml(b)}">${escapeHtml(b)}</option>`).join("");
    sEl.innerHTML = `<option value="">All Sec</option>` + secs.map((s) => `<option value="${escapeHtml(s)}">Sec ${escapeHtml(s)}</option>`).join("");
    yEl.value = prevY;
    bEl.value = prevB;
    sEl.value = prevS;
  });
}

function applyFilterAndSort(rows, prefix, roundField = "current_unlocked_round") {
  const fSearch = ($(`${prefix}-f-search`)?.value || "").trim().toLowerCase();
  const fYear = $(`${prefix}-f-year`)?.value || "";
  const fBranch = $(`${prefix}-f-branch`)?.value || "";
  const fSec = $(`${prefix}-f-sec`)?.value || "";
  const fRound = $(`${prefix}-f-round`)?.value || "";
  const sortBy = $(`${prefix}-f-sort`)?.value || "reg_asc";

  let filtered = rows.filter((r) => {
    if (fSearch) {
      const regMatch = (r.reg_no || "").toLowerCase().includes(fSearch);
      const nameMatch = (r.name || "").toLowerCase().includes(fSearch);
      if (!regMatch && !nameMatch) return false;
    }
    const rYear = r.calculated_year ? String(r.calculated_year) : (r.study_status || "");
    if (fYear && rYear !== fYear) return false;
    if (fBranch && (r.branch || "").trim() !== fBranch) return false;
    if (fSec && (r.sec || "").trim() !== fSec) return false;
    if (fRound && String(r[roundField] ?? "") !== fRound) return false;
    return true;
  });

  filtered = [...filtered].sort((a, b) => {
    const regA = (a.reg_no || "").toLowerCase();
    const regB = (b.reg_no || "").toLowerCase();
    const nameA = (a.name || "").toLowerCase();
    const nameB = (b.name || "").toLowerCase();
    const yrA = Number(a.calculated_year || 99);
    const yrB = Number(b.calculated_year || 99);
    const rdA = Number(a[roundField] || 0);
    const rdB = Number(b[roundField] || 0);
    const scA = Number(a.total_score ?? a.score ?? 0);
    const scB = Number(b.total_score ?? b.score ?? 0);

    switch (sortBy) {
      case "reg_desc": return regB.localeCompare(regA);
      case "name_asc": return nameA.localeCompare(nameB);
      case "year_asc": return yrA - yrB || regA.localeCompare(regB);
      case "year_desc": return yrB - yrA || regA.localeCompare(regB);
      case "round_desc": return rdB - rdA || regA.localeCompare(regB);
      case "score_desc": return scB - scA || regA.localeCompare(regB);
      case "score_asc": return scA - scB || regA.localeCompare(regB);
      case "rank_asc": return Number(a.rank || 9999) - Number(b.rank || 9999);
      default: return regA.localeCompare(regB);
    }
  });

  return filtered;
}

function renderEligibleChecklist() {
  const checklist = $("ex-student-checklist");
  const selectedRound = Number($("ex-round")?.value || 1);
  const roundEligible = state.adminStudents.filter(
    (s) => !s.full_training_status && s.current_unlocked_round === selectedRound
  );
  const filtered = applyFilterAndSort(roundEligible, "ex");
  if (!filtered.length) {
    checklist.innerHTML = `<span class="card-sub">No eligible non-qualified students for Round ${selectedRound}.</span>`;
    updateOrchestratorPoolPreview();
    return;
  }
  const checkedSet = new Set(
    Array.from(checklist.querySelectorAll("input[type='checkbox']:checked")).map((cb) => cb.value)
  );
  checklist.innerHTML = filtered
    .map(
      (s) => `
      <label class="check-row">
        <input type="checkbox" value="${s.id}" ${checkedSet.has(String(s.id)) ? "checked" : ""} />
        <span class="mono tabular">${escapeHtml(s.reg_no)}</span>
        <span>${escapeHtml(s.name)}</span>
        <span class="pill pill-muted">${escapeHtml(s.branch || "-")}/${escapeHtml(s.sec || "-")}</span>
        <span class="pill pill-accent">R${s.current_unlocked_round}</span>
      </label>
    `
    )
    .join("");
  updateOrchestratorPoolPreview();
}

function updateOrchestratorPoolPreview() {
  const n = document.querySelectorAll("#ex-student-checklist input[type='checkbox']:checked").length;
  const a = Number($("ex-apt-count")?.value || 0);
  const s = Number($("ex-soft-count")?.value || 0);
  const x = Number($("ex-subj-count")?.value || 0);
  const nEl = $("ex-selected-n");
  const prevEl = $("ex-pool-preview");
  if (nEl) nEl.textContent = `n = ${n}`;
  if (prevEl) {
    prevEl.textContent = `Pool formula: n=${n} · Apt (n×a)=${n * a} · Soft (n×s)=${n * s} · Subj (n×x)=${n * x} · Total Unique=${n * (a + s + x)}`;
  }
}

function getOrchestratorGenOptions() {
  const mode = $("orch-gen-mode")?.value || "cache";
  const pct = Number($("orch-mix-pct")?.value || 50);
  return {
    mode,
    mix_cache_percent: Math.max(10, Math.min(90, Number.isFinite(pct) ? pct : 50)),
  };
}

function renderRosterStudentsTable() {
  const tbody = $("admin-students-tbody");
  const filtered = applyFilterAndSort(state.adminStudents, "ros");
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="card-sub">No students match the selected filters.</td></tr>`;
    return;
  }
  tbody.innerHTML = filtered
    .map(
      (s) => `
      <tr>
        <td class="mono tabular">${escapeHtml(s.reg_no)}</td>
        <td>${escapeHtml(s.name)}</td>
        <td>${escapeHtml(s.branch || "-")} / ${escapeHtml(s.sec || "-")}</td>
        <td class="mono tabular">${s.calculated_year ? `Year ${s.calculated_year}` : escapeHtml(s.study_status)}</td>
        <td>${s.is_registered ? `<span class="pill pill-success">Registered</span>` : `<span class="pill pill-warning">Pending</span>`}</td>
        <td class="mono tabular">Round ${s.current_unlocked_round}</td>
        <td>${s.full_training_status ? `<span class="pill pill-success">Full Training</span>` : `<span class="pill pill-muted">Screening</span>`}</td>
        <td><button class="btn btn-ghost btn-sm edit-student-btn" data-sid="${s.id}" type="button">Manage</button></td>
      </tr>
    `
    )
    .join("");

  tbody.querySelectorAll(".edit-student-btn").forEach((btn) => {
    btn.addEventListener("click", () => openStudentManageModal(Number(btn.dataset.sid)));
  });
}

async function loadAdminStudents() {
  try {
    const students = await apiFetch("/api/admin/students");
    state.adminStudents = students;
    populateFilterOptions(students);
    renderEligibleChecklist();
    renderRosterStudentsTable();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function openStudentManageModal(studentId) {
  const stu =
    state.adminStudents.find((s) => s.id === studentId) ||
    state.adminAccessRows.find((r) => r.student_id === studentId);
  if (!stu) return;
  const targetId = stu.id || stu.student_id;
  const currentBranch = (stu.branch || "").trim().toUpperCase();
  const branchOptions = ["CSE", "CSE(AIML)", "MEC", "ECE"];
  if (currentBranch && !branchOptions.includes(currentBranch)) {
    branchOptions.unshift(currentBranch);
  }
  const currentSec = (stu.sec || "").trim().toUpperCase();
  const secOptions = ["A", "B", "C", "D"];
  if (currentSec && !secOptions.includes(currentSec)) {
    secOptions.unshift(currentSec);
  }

  $("modal-title").textContent = `Manage Student · ${stu.reg_no}`;
  $("modal-sub").textContent = `${stu.name} (${stu.branch || "-"} / ${stu.sec || "-"})`;
  $("modal-body").innerHTML = `
    <form id="modal-student-form" class="form-stack">
      <div class="elevated-panel">
        <span class="metric-caption">Current Password</span>
        <div class="mono tabular mt-1">
          <strong>${stu.plain_password ? escapeHtml(stu.plain_password) : "Not Set / Unregistered"}</strong>
        </div>
      </div>
      <div class="grid-2">
        <div class="field">
          <label for="ms-reg-no">Registration No</label>
          <input id="ms-reg-no" type="text" value="${escapeHtml(stu.reg_no || "")}" required class="mono uppercase" />
        </div>
        <div class="field">
          <label for="ms-name">Full Name</label>
          <input id="ms-name" type="text" value="${escapeHtml(stu.name || "")}" required />
        </div>
      </div>
      <div class="grid-3">
        <div class="field">
          <label for="ms-branch">Branch</label>
          <select id="ms-branch" class="select-input" required>
            ${branchOptions
              .map(
                (b) =>
                  `<option value="${escapeHtml(b)}" ${currentBranch === b ? "selected" : ""}>${escapeHtml(b)}</option>`
              )
              .join("")}
          </select>
        </div>
        <div class="field">
          <label for="ms-sec">Section</label>
          <select id="ms-sec" class="select-input" required>
            ${secOptions
              .map(
                (s) =>
                  `<option value="${escapeHtml(s)}" ${currentSec === s ? "selected" : ""}>${escapeHtml(s)}</option>`
              )
              .join("")}
          </select>
        </div>
        <div class="field">
          <label for="ms-registered">Account Status</label>
          <select id="ms-registered" class="select-input">
            <option value="true" ${stu.is_registered ? "selected" : ""}>Active</option>
            <option value="false" ${!stu.is_registered ? "selected" : ""}>Pending</option>
          </select>
        </div>
      </div>
      <div class="field">
        <label for="ms-password">Reset Password (optional, max 8 chars)</label>
        <input id="ms-password" type="text" maxlength="8" placeholder="Leave blank to keep unchanged" class="mono" />
      </div>
      <div class="grid-3">
        <div class="field">
          <label for="ms-year">Current Academic Year</label>
          <select id="ms-year" class="select-input">
            <option value="1" ${stu.calculated_year === 1 ? "selected" : ""}>Year 1</option>
            <option value="2" ${stu.calculated_year === 2 ? "selected" : ""}>Year 2</option>
            <option value="3" ${stu.calculated_year === 3 ? "selected" : ""}>Year 3</option>
            <option value="4" ${stu.calculated_year === 4 ? "selected" : ""}>Year 4</option>
          </select>
        </div>
        <div class="field">
          <label for="ms-round">Unlocked Round</label>
          <select id="ms-round" class="select-input">
            <option value="1" ${stu.current_unlocked_round === 1 ? "selected" : ""}>Round 1 (Easy)</option>
            <option value="2" ${stu.current_unlocked_round === 2 ? "selected" : ""}>Round 2 (Intermediate)</option>
            <option value="3" ${stu.current_unlocked_round === 3 ? "selected" : ""}>Round 3 (Hard)</option>
          </select>
        </div>
        <div class="field">
          <label for="ms-training">Full Training Status</label>
          <select id="ms-training" class="select-input">
            <option value="false" ${!stu.full_training_status ? "selected" : ""}>Screening</option>
            <option value="true" ${stu.full_training_status ? "selected" : ""}>Full Training Selected</option>
          </select>
        </div>
      </div>
      <div class="inline-controls">
        <button class="btn btn-primary" type="submit">Save Changes</button>
        <button id="ms-delete-btn" class="btn btn-danger" type="button">Delete Student</button>
      </div>
    </form>
  `;
  $("modal-overlay").classList.remove("hidden");

  $("modal-student-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pw = $("ms-password").value.trim();
    const payload = {
      reg_no: $("ms-reg-no").value.trim().toUpperCase(),
      name: $("ms-name").value.trim(),
      branch: $("ms-branch").value.trim().toUpperCase(),
      sec: $("ms-sec").value.trim().toUpperCase(),
      is_registered: $("ms-registered").value === "true",
      current_year: Number($("ms-year").value),
      current_unlocked_round: Number($("ms-round").value),
      full_training_status: $("ms-training").value === "true",
    };
    if (pw) payload.new_password = pw;

    try {
      await apiFetch(`/api/admin/students/${targetId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      showToast(`Updated ${payload.reg_no}`, "success");
      closeModal();
      await Promise.all([loadAdminStudents(), loadAdminAccess(), loadAdminExams()]);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("ms-delete-btn").addEventListener("click", async () => {
    if (!confirm(`Delete student ${stu.reg_no} (${stu.name}) and all their exam records?`)) return;
    try {
      await apiFetch(`/api/admin/students/${targetId}`, { method: "DELETE" });
      showToast(`Deleted student ${stu.reg_no}`, "info");
      closeModal();
      await Promise.all([loadAdminStudents(), loadAdminAccess(), loadAdminExams()]);
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

async function handleCreateExam(e) {
  e.preventDefault();
  const checked = Array.from(
    document.querySelectorAll("#ex-student-checklist input[type='checkbox']:checked")
  ).map((cb) => Number(cb.value));

  if (!checked.length) {
    showToast("Select at least 1 student for the exam (or use Select Filtered).", "error");
    return;
  }

  const optNum = (id) => {
    const v = $(id).value.trim();
    return v === "" ? null : Number(v);
  };

  try {
    const res = await apiFetch("/api/admin/exams", {
      method: "POST",
      body: JSON.stringify({
        title: $("ex-title").value.trim(),
        subject: $("ex-subject").value,
        round_number: Number($("ex-round").value),
        qualification_mark: Number($("ex-cutoff").value),
        max_attempts: Number($("ex-attempts").value),
        aptitude_count: Number($("ex-apt-count").value),
        soft_skills_count: Number($("ex-soft-count").value),
        subject_count: Number($("ex-subj-count").value),
        marks_per_question: Number($("ex-marks-per-q").value),
        duration_minutes: Number($("ex-duration").value),
        aptitude_cutoff: optNum("ex-apt-cutoff"),
        soft_skills_cutoff: optNum("ex-soft-cutoff"),
        subject_cutoff: optNum("ex-subj-cutoff"),
        allowed_student_ids: checked,
      }),
    });
    if (res.allowed_students_count === 0) {
      showToast(
        `Created "${res.title}", but 0 students are eligible for Round ${res.round_number} yet. Grant access in Access Control before allocating questions.`,
        "info"
      );
    } else {
      showToast(`Created 3-section CBT exam "${res.title}" (${res.allowed_students_count} students)`, "success");
    }
    $("create-exam-form").reset();
    $("ex-cutoff").value = "60";
    $("ex-attempts").value = "2";
    $("ex-apt-count").value = "5";
    $("ex-soft-count").value = "5";
    $("ex-subj-count").value = "10";
    $("ex-marks-per-q").value = "4";
    $("ex-duration").value = "30";
    updateOrchestratorPoolPreview();
    await loadAdminExams();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function loadAdminExams() {
  try {
    const exams = await apiFetch("/api/admin/exams");
    state.adminExams = exams;

    const sel = $("adm-lb-exam-filter");
    const accSel = $("acc-exam-select");
    const prev = sel.value;
    const prevAcc = accSel.value;
    const examOpts = exams
      .map((ex) => `<option value="${ex.id}">${escapeHtml(ex.title)} (R${ex.round_number})</option>`)
      .join("");
    sel.innerHTML = `<option value="">Global Leaderboard (All Rounds)</option>` + examOpts;
    accSel.innerHTML = `<option value="">Account Access Only (No Exam Selected)</option>` + examOpts;
    sel.value = prev;
    accSel.value = prevAcc;
    $("adm-download-json-btn").disabled = !sel.value;

    const list = $("admin-exams-list");
    if (!exams.length) {
      list.innerHTML = `<p class="card-sub">No exams created yet. Use the form on the left to create Round 1, 2, or 3.</p>`;
      return;
    }

    list.innerHTML = exams
      .map(
        (ex) => `
        <div class="admin-exam-item">
          <div class="admin-exam-top">
            <div>
              <strong>${escapeHtml(ex.title)}</strong>
              <div class="card-sub">${escapeHtml(ex.subject)} · Round ${ex.round_number} (${ex.difficulty}) · Apt ${ex.aptitude_count} / Soft ${ex.soft_skills_count} / Subj ${ex.subject_count}</div>
            </div>
            <div class="inline-controls">
              <span class="pill pill-muted">${escapeHtml(ex.batch_tag || `Batch #${ex.batch_number || 1}`)}</span>
              ${ex.questions_ready ? `<span class="pill pill-success">Prepared</span>` : `<span class="pill pill-warning">Not Prepared</span>`}
              ${
                ex.is_finished
                  ? `<span class="pill pill-danger">Finished</span>`
                  : ex.is_active
                  ? `<span class="pill pill-accent">Active</span>`
                  : `<span class="pill pill-muted">Paused</span>`
              }
            </div>
          </div>

          <div class="exam-stats">
            <div>
              <span class="metric-caption">Cutoff</span>
              <span class="exam-stat-val mono tabular">${ex.qualification_mark}%</span>
            </div>
            <div>
              <span class="metric-caption">Duration / Marks</span>
              <span class="exam-stat-val mono tabular">${ex.duration_minutes}m · +${ex.marks_per_question}/0</span>
            </div>
            <div>
              <span class="metric-caption">Qualified / Allowed</span>
              <span class="exam-stat-val mono tabular">${ex.qualified_students_count}/${ex.allowed_students_count}</span>
            </div>
          </div>

          <div class="admin-exam-actions">
            ${
              !ex.questions_ready
                ? `<button class="btn btn-primary btn-sm prepare-exam-btn" data-eid="${ex.id}" type="button" ${ex.is_finished ? "disabled" : ""}>
                    Generate / Allocate Fresh Set
                  </button>`
                : `<button class="btn btn-primary btn-sm regenerate-exam-btn" data-eid="${ex.id}" type="button" ${ex.is_finished ? "disabled" : ""}>
                    Regenerate
                  </button>
                  <button class="btn btn-ghost btn-sm add-pool-btn" data-eid="${ex.id}" type="button" ${ex.is_finished ? "disabled" : ""}>
                    Add to Pool
                  </button>
                  <button class="btn btn-success btn-sm reuse-exam-btn" data-eid="${ex.id}" type="button">
                    + Reuse for New Batch
                  </button>`
            }
            <button class="btn btn-ghost btn-sm monitor-exam-btn" data-eid="${ex.id}" type="button">Live Monitor</button>
            <button class="btn btn-ghost btn-sm inspect-q-btn" data-eid="${ex.id}" type="button">Inspect Pool</button>
            <button class="btn btn-ghost btn-sm edit-exam-btn" data-eid="${ex.id}" type="button">Edit</button>
            <button class="btn btn-ghost btn-sm delete-exam-btn" data-eid="${ex.id}" type="button">Delete</button>
            <button class="btn btn-ghost btn-sm toggle-exam-btn" data-eid="${ex.id}" data-active="${ex.is_active}" type="button" ${ex.is_finished ? "disabled" : ""}>
              ${ex.is_active ? "Pause" : "Activate"}
            </button>
            <button class="btn btn-ghost btn-sm finish-exam-btn" data-eid="${ex.id}" type="button" ${ex.is_finished ? "disabled" : ""}>
              ${ex.is_finished ? "Finished" : "Finish Exam"}
            </button>
            <button class="btn btn-ghost btn-sm csv-exam-btn" data-eid="${ex.id}" type="button">CSV Report</button>
          </div>
        </div>
      `
      )
      .join("");

    list.querySelectorAll(".prepare-exam-btn").forEach((btn) => {
      btn.addEventListener("click", () => prepareExam(Number(btn.dataset.eid), btn));
    });
    list.querySelectorAll(".regenerate-exam-btn").forEach((btn) => {
      btn.addEventListener("click", () => regenerateExamPool(Number(btn.dataset.eid), btn));
    });
    list.querySelectorAll(".add-pool-btn").forEach((btn) => {
      btn.addEventListener("click", () => openAddToPoolModal(Number(btn.dataset.eid)));
    });
    list.querySelectorAll(".reuse-exam-btn").forEach((btn) => {
      btn.addEventListener("click", () => openReuseBatchModal(Number(btn.dataset.eid)));
    });
    list.querySelectorAll(".monitor-exam-btn").forEach((btn) => {
      btn.addEventListener("click", () => openLiveMonitorModal(Number(btn.dataset.eid)));
    });
    list.querySelectorAll(".inspect-q-btn").forEach((btn) => {
      btn.addEventListener("click", () => inspectExamQuestions(Number(btn.dataset.eid)));
    });
    list.querySelectorAll(".edit-exam-btn").forEach((btn) => {
      btn.addEventListener("click", () => openEditExamModal(Number(btn.dataset.eid)));
    });
    list.querySelectorAll(".delete-exam-btn").forEach((btn) => {
      btn.addEventListener("click", () => deleteExam(Number(btn.dataset.eid)));
    });
    list.querySelectorAll(".toggle-exam-btn").forEach((btn) => {
      btn.addEventListener("click", () =>
        toggleExamActive(Number(btn.dataset.eid), btn.dataset.active !== "true")
      );
    });
    list.querySelectorAll(".finish-exam-btn").forEach((btn) => {
      btn.addEventListener("click", () => finishExam(Number(btn.dataset.eid)));
    });
    list.querySelectorAll(".csv-exam-btn").forEach((btn) => {
      btn.addEventListener("click", () => downloadExamReport(Number(btn.dataset.eid), "csv"));
    });
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function prepareExam(examId, btn) {
  try {
    const { mode, mix_cache_percent } = getOrchestratorGenOptions();
    btn.disabled = true;
    btn.textContent = mode === "fresh" ? "Generating Fresh..." : mode === "mix" ? "Mixing Pool..." : "Allocating Cache...";
    const res = await apiFetch(`/api/admin/exams/${examId}/prepare`, {
      method: "POST",
      body: JSON.stringify({ questions_per_student: 1, delay_seconds: 0.1, mode, mix_cache_percent }),
    });
    const sc = res.section_pool_counts || {};
    showToast(
      `Prepared (${res.mode})! ${res.total_questions_in_pool} unique Qs [Apt:${sc.Aptitude || 0}, Soft:${sc["Soft Skills"] || 0}, Subj:${sc.Subject || 0}] for ${res.students_allocated} students.`,
      "success"
    );
    await Promise.all([loadAdminExams(), loadAdminCacheTab()]);
  } catch (err) {
    showToast(err.message, "error");
    await loadAdminExams();
  }
}

async function regenerateExamPool(examId, btn) {
  try {
    const { mode, mix_cache_percent } = getOrchestratorGenOptions();
    btn.disabled = true;
    btn.textContent = "Regenerating...";
    const res = await apiFetch(`/api/admin/exams/${examId}/regenerate`, {
      method: "POST",
      body: JSON.stringify({ questions_per_student: 1, delay_seconds: 0.1, mode, mix_cache_percent }),
    });
    const sc = res.section_pool_counts || {};
    showToast(
      `Regenerated (${res.mode}): ${res.total_questions_in_pool} unique Qs [Apt:${sc.Aptitude || 0}, Soft:${sc["Soft Skills"] || 0}, Subj:${sc.Subject || 0}] for ${res.students_allocated} students.`,
      "success"
    );
    await Promise.all([loadAdminExams(), loadAdminCacheTab()]);
  } catch (err) {
    showToast(err.message, "error");
    await loadAdminExams();
  }
}

async function openAddToPoolModal(examId) {
  const ex = state.adminExams.find((e) => e.id === examId);
  if (!ex) return;

  try {
    const [bankQs, currentPool] = await Promise.all([
      apiFetch(`/api/admin/questions?difficulty=${encodeURIComponent(ex.difficulty)}&limit=300`),
      apiFetch(`/api/admin/exams/${examId}/questions`),
    ]);
    const currentIds = new Set(currentPool.map((q) => q.id));
    const eligibleBank = bankQs.filter(
      (q) =>
        q.is_ready &&
        !currentIds.has(q.id) &&
        ((q.section === "Aptitude" && q.subject === "Aptitude") ||
          (q.section === "Soft Skills" && q.subject === "Soft Skills") ||
          (q.section === "Subject" && q.subject === ex.subject))
    );

    $("modal-title").textContent = `Add to Pool · ${ex.title}`;
    $("modal-sub").textContent = `${ex.subject} · Round ${ex.round_number} (${ex.difficulty}) — All additions are saved to PostgreSQL Question Bank`;
    $("modal-body").innerHTML = `
      <form id="modal-add-pool-form" class="form-stack">
        <div class="elevated-panel form-stack">
          <strong>Option 1: Pick Existing Verified Questions from Local Bank (${eligibleBank.length} available)</strong>
          <div class="checklist-box" style="max-height:170px;">
            ${
              eligibleBank.length
                ? eligibleBank
                    .map(
                      (q) => `
                  <label class="check-row">
                    <input type="checkbox" class="pool-pick-cb" value="${q.id}" />
                    <span class="pill pill-muted">${escapeHtml(q.section)}</span>
                    <span class="mono">#${q.id}</span>
                    <span>${escapeHtml(q.title)}</span>
                  </label>
                `
                    )
                    .join("")
                : `<span class="card-sub">No unused matching questions in local bank. Use Option 2 below to generate fresh ones.</span>`
            }
          </div>
        </div>

        <div class="elevated-panel form-stack">
          <strong>Option 2: Generate Fresh Questions into PostgreSQL &amp; Append to Pool</strong>
          <div class="grid-2">
            <div class="field">
              <label for="ap-gen-sec">Section</label>
              <select id="ap-gen-sec" class="select-input">
                <option value="Subject">Subject (${escapeHtml(ex.subject)})</option>
                <option value="Aptitude">Aptitude</option>
                <option value="Soft Skills">Soft Skills</option>
              </select>
            </div>
            <div class="field">
              <label for="ap-gen-cnt">Fresh Questions to Generate (0–20)</label>
              <input id="ap-gen-cnt" type="number" min="0" max="20" value="0" class="mono tabular" />
            </div>
          </div>
        </div>

        <button class="btn btn-primary" type="submit">Add Selected / Generate to Pool</button>
      </form>
    `;
    $("modal-overlay").classList.remove("hidden");

    $("modal-add-pool-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const pickedIds = Array.from(document.querySelectorAll(".pool-pick-cb:checked")).map((cb) => Number(cb.value));
      const genCnt = Number($("ap-gen-cnt").value || 0);
      const genSec = $("ap-gen-sec").value;
      if (!pickedIds.length && genCnt <= 0) {
        return showToast("Select at least 1 bank question or set Fresh Questions > 0.", "error");
      }
      try {
        const res = await apiFetch(`/api/admin/exams/${examId}/pool/add`, {
          method: "POST",
          body: JSON.stringify({
            question_ids: pickedIds.length ? pickedIds : null,
            generate_section: genCnt > 0 ? genSec : null,
            generate_count: genCnt,
          }),
        });
        showToast(`Added ${res.added_question_ids.length} question(s) to pool & PostgreSQL bank.`, "success");
        closeModal();
        await Promise.all([loadAdminExams(), loadAdminCacheTab()]);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  } catch (err) {
    showToast(err.message, "error");
  }
}

function openReuseBatchModal(examId) {
  const ex = state.adminExams.find((e) => e.id === examId);
  if (!ex) return;

  const rootId = ex.parent_exam_id || ex.id;
  const familyExams = state.adminExams.filter((e) => e.id === rootId || e.parent_exam_id === rootId);
  const alreadyAssigned = new Set(familyExams.flatMap((e) => e.allowed_student_ids || []));
  const candidateStudents = state.adminStudents.filter((s) => !alreadyAssigned.has(s.id));

  const years = [...new Set(candidateStudents.map((r) => (r.calculated_year ? String(r.calculated_year) : r.study_status)).filter(Boolean))].sort();
  const branches = [...new Set(candidateStudents.map((r) => (r.branch || "").trim()).filter(Boolean))].sort();
  const secs = [...new Set(candidateStudents.map((r) => (r.sec || "").trim()).filter(Boolean))].sort();

  $("modal-title").textContent = `Reuse Exam for New Batch · ${ex.title}`;
  $("modal-sub").textContent = `Strict Lock: ${ex.subject} · Round ${ex.round_number} (${ex.difficulty}) — Zero LLM calls`;
  $("modal-body").innerHTML = `
    <form id="modal-reuse-form" class="form-stack">
      <div class="grid-2">
        <div class="field">
          <label>Locked Subject &amp; Round</label>
          <div class="elevated-panel mono">${escapeHtml(ex.subject)} · Round ${ex.round_number} (${ex.difficulty})</div>
        </div>
        <div class="field">
          <label for="rb-title">New Batch Title (optional)</label>
          <input id="rb-title" type="text" placeholder="${escapeHtml(ex.title)} (Next Batch)" />
        </div>
      </div>

      <div class="field">
        <div class="label-row">
          <label>Select Unassigned Students (${candidateStudents.length} available)</label>
          <button id="rb-select-all" class="btn btn-ghost btn-sm" type="button">Select Filtered</button>
        </div>
        <div class="filter-bar compact">
          <input id="rb-f-search" type="text" placeholder="Search Reg No..." class="search-input mono uppercase" />
          <select id="rb-f-year" class="select-input"><option value="">All Years</option>${years.map((y) => `<option value="${escapeHtml(y)}">${/^\d+$/.test(y) ? `Year ${y}` : escapeHtml(y)}</option>`).join("")}</select>
          <select id="rb-f-branch" class="select-input"><option value="">All Branches</option>${branches.map((b) => `<option value="${escapeHtml(b)}">${escapeHtml(b)}</option>`).join("")}</select>
          <select id="rb-f-sec" class="select-input"><option value="">All Sec</option>${secs.map((s) => `<option value="${escapeHtml(s)}">Sec ${escapeHtml(s)}</option>`).join("")}</select>
        </div>
        <div id="rb-student-list" class="checklist-box" style="max-height:180px;"></div>
      </div>

      <button class="btn btn-success" type="submit" ${candidateStudents.length ? "" : "disabled"}>Create New Batch &amp; Reuse Prepared Pool</button>
    </form>
  `;
  $("modal-overlay").classList.remove("hidden");

  const renderReuseList = () => {
    const q = ($("rb-f-search").value || "").trim().toLowerCase();
    const fy = $("rb-f-year").value;
    const fb = $("rb-f-branch").value;
    const fs = $("rb-f-sec").value;
    const checked = new Set(Array.from(document.querySelectorAll(".rb-stu-cb:checked")).map((cb) => cb.value));
    const list = candidateStudents.filter((s) => {
      if (q && !(s.reg_no || "").toLowerCase().includes(q) && !(s.name || "").toLowerCase().includes(q)) return false;
      const sy = s.calculated_year ? String(s.calculated_year) : (s.study_status || "");
      if (fy && sy !== fy) return false;
      if (fb && (s.branch || "").trim() !== fb) return false;
      if (fs && (s.sec || "").trim() !== fs) return false;
      return true;
    });
    $("rb-student-list").innerHTML = list.length
      ? list
          .map(
            (s) => `
          <label class="check-row">
            <input type="checkbox" class="rb-stu-cb" value="${s.id}" ${checked.has(String(s.id)) ? "checked" : ""} />
            <span class="mono tabular">${escapeHtml(s.reg_no)}</span>
            <span>${escapeHtml(s.name)}</span>
            <span class="pill pill-muted">${escapeHtml(s.branch || "-")}/${escapeHtml(s.sec || "-")}</span>
          </label>
        `
          )
          .join("")
      : `<span class="card-sub">No unassigned students match these filters.</span>`;
  };

  renderReuseList();
  ["rb-f-search", "rb-f-year", "rb-f-branch", "rb-f-sec"].forEach((id) => {
    $(id).addEventListener(id === "rb-f-search" ? "input" : "change", renderReuseList);
  });
  $("rb-select-all").addEventListener("click", () => {
    const cbs = document.querySelectorAll(".rb-stu-cb");
    const all = Array.from(cbs).every((cb) => cb.checked);
    cbs.forEach((cb) => { cb.checked = !all; });
  });

  $("modal-reuse-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const ids = Array.from(document.querySelectorAll(".rb-stu-cb:checked")).map((cb) => Number(cb.value));
    if (!ids.length) return showToast("Select at least one unassigned student.", "error");
    try {
      const res = await apiFetch(`/api/admin/exams/${examId}/reuse`, {
        method: "POST",
        body: JSON.stringify({
          student_ids: ids,
          subject: ex.subject,
          round_number: ex.round_number,
          title: $("rb-title").value.trim() || null,
        }),
      });
      showToast(`Created ${res.batch_tag} for ${res.students_allocated} student(s) with zero LLM calls.`, "success");
      closeModal();
      await Promise.all([loadAdminExams(), loadAdminAccess(), loadAdminLeaderboard()]);
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

function stopMonitorPolling() {
  if (state.monitorInterval) {
    clearInterval(state.monitorInterval);
    state.monitorInterval = null;
  }
}

function renderLiveMonitorBody(data) {
  $("modal-title").textContent = `Live Exam Monitor · ${data.title}`;
  $("modal-sub").textContent = `${data.students.length} assigned candidate(s) · Auto-refreshing every 3.5s`;
  $("modal-body").innerHTML = data.students.length
    ? `<div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr><th>Reg No</th><th>Name</th><th>Status</th><th>Attempts</th><th>Apt / Soft / Subj</th><th>Best</th><th>Real-Time Control</th></tr>
          </thead>
          <tbody>
            ${data.students
              .map(
                (s) => `
                <tr>
                  <td class="mono tabular">${escapeHtml(s.reg_no)}</td>
                  <td>${escapeHtml(s.name)}</td>
                  <td><span class="pill ${s.live_status === "Canceled" ? "pill-danger" : s.live_status === "Submitted" ? "pill-success" : s.live_status === "In Progress" ? "pill-accent" : "pill-muted"}">${s.live_status}</span></td>
                  <td class="mono tabular">${s.attempts_used}/${s.max_attempts}</td>
                  <td class="mono tabular">${s.apt ?? 0} / ${s.soft ?? 0} / ${s.subj ?? 0}</td>
                  <td class="mono tabular"><strong>${s.best_score}%</strong></td>
                  <td>
                    <div class="inline-controls">
                      ${
                        s.is_allowed
                          ? `<button class="btn btn-accent btn-xs" data-mon-grant="${s.student_id}" type="button">+1 Attempt</button>
                             <button class="btn btn-danger btn-xs" data-mon-cancel="${s.student_id}" type="button">Cancel</button>`
                          : `<button class="btn btn-success btn-xs" data-mon-grant="${s.student_id}" type="button">Re-Grant</button>`
                      }
                    </div>
                  </td>
                </tr>
              `
              )
              .join("")}
          </tbody>
        </table>
      </div>`
    : `<p class="card-sub">No students assigned to this exam.</p>`;

  $("modal-body").querySelectorAll("[data-mon-cancel]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sid = Number(btn.dataset.monCancel);
      try {
        btn.disabled = true;
        await apiFetch(`/api/admin/exams/${data.exam_id}/students/${sid}/cancel`, { method: "POST" });
        showToast("Student exam access canceled.", "info");
        const fresh = await apiFetch(`/api/admin/exams/${data.exam_id}/monitor`);
        renderLiveMonitorBody(fresh);
        await loadAdminExams();
      } catch (err) {
        showToast(err.message, "error");
        btn.disabled = false;
      }
    });
  });

  $("modal-body").querySelectorAll("[data-mon-grant]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sid = Number(btn.dataset.monGrant);
      try {
        btn.disabled = true;
        const res = await apiFetch(`/api/admin/exams/${data.exam_id}/students/${sid}/grant`, { method: "POST" });
        showToast(`Permission granted (Attempts: ${res.attempts_used}/${res.max_attempts}).`, "success");
        const fresh = await apiFetch(`/api/admin/exams/${data.exam_id}/monitor`);
        renderLiveMonitorBody(fresh);
        await loadAdminExams();
      } catch (err) {
        showToast(err.message, "error");
        btn.disabled = false;
      }
    });
  });
}

async function openLiveMonitorModal(examId) {
  stopMonitorPolling();
  try {
    const data = await apiFetch(`/api/admin/exams/${examId}/monitor`);
    renderLiveMonitorBody(data);
    $("modal-overlay").classList.remove("hidden");
    state.monitorInterval = setInterval(async () => {
      if ($("modal-overlay").classList.contains("hidden")) {
        stopMonitorPolling();
        return;
      }
      try {
        const fresh = await apiFetch(`/api/admin/exams/${examId}/monitor`);
        renderLiveMonitorBody(fresh);
      } catch (_) {}
    }, 3500);
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function inspectExamQuestions(examId) {
  try {
    const qs = await apiFetch(`/api/admin/exams/${examId}/questions`);
    $("modal-title").textContent = `Allocated Question Pool · Exam #${examId}`;
    $("modal-sub").textContent = `${qs.length} ready & unique questions`;
    $("modal-body").innerHTML = qs.length
      ? qs
          .map(
            (q, i) => `
          <div class="elevated-panel">
            <div class="admin-exam-top">
              <strong>${i + 1}. ${escapeHtml(q.title)}</strong>
              <span class="pill pill-accent">${escapeHtml(q.section)} · ${escapeHtml(q.difficulty)}</span>
            </div>
            <p class="mt-1">${escapeHtml(q.statement)}</p>
            ${
              Array.isArray(q.options)
                ? `<div class="card-sub mt-1 mono">Options: ${q.options.map((o) => escapeHtml(o)).join(" | ")} · <strong>Ans: ${escapeHtml(q.correct_answer || "")}</strong></div>`
                : ""
            }
          </div>
        `
          )
          .join("")
      : `<p class="card-sub">No questions prepared yet. Click "Generate / Allocate Fresh Set" first.</p>`;
    $("modal-overlay").classList.remove("hidden");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function openCachedPoolModal() {
  try {
    const PAGE_SIZE = 10;
    const [stats, firstPage] = await Promise.all([
      apiFetch("/api/admin/cache/stats"),
      apiFetch(`/api/admin/questions/paged?page=1&page_size=${PAGE_SIZE}`),
    ]);
    let pageData = firstPage;
    let currentPage = 1;

    const categories = ["", ...stats.map((s) => s.category)];
    const totalFresh = stats.reduce((acc, s) => acc + (s.fresh_available || 0), 0);
    const totalCached = stats.reduce((acc, s) => acc + (s.total_cached || 0), 0);

    $("modal-title").textContent = "Cached Question Pool";
    $("modal-sub").textContent = `${totalCached} total cached in PostgreSQL · ${totalFresh} fresh (unused in exams)`;
    $("modal-body").innerHTML = `
      <div class="form-stack">
        <div class="filter-bar compact">
          <select id="cp-cat-filter" class="select-input">
            ${categories.map((c) => `<option value="${escapeHtml(c)}">${c ? escapeHtml(c) : "All Categories"}</option>`).join("")}
          </select>
          <select id="cp-diff-filter" class="select-input">
            <option value="">All Difficulties</option>
            <option value="Easy">Easy (R1)</option>
            <option value="Medium">Medium (R2)</option>
            <option value="Hard">Hard (R3)</option>
          </select>
          <select id="cp-status-filter" class="select-input">
            <option value="all">All Status</option>
            <option value="fresh">Fresh Only</option>
            <option value="used">Used in Exams</option>
          </select>
          <span id="cp-count-pill" class="pill pill-muted mono tabular"></span>
        </div>
        <div id="cp-questions-list" class="form-stack" style="max-height:55vh; overflow:auto;"></div>
        <div class="inline-controls" style="justify-content:space-between; align-items:center;">
          <button id="cp-prev-btn" class="btn btn-ghost btn-sm" type="button">Previous</button>
          <span id="cp-page-info" class="card-sub mono tabular"></span>
          <button id="cp-next-btn" class="btn btn-ghost btn-sm" type="button">Next</button>
        </div>
      </div>
    `;

    const renderList = () => {
      const items = pageData.items || [];
      $("cp-count-pill").textContent = `${pageData.total} matching · 10/page`;
      $("cp-page-info").textContent = `Page ${pageData.page} of ${pageData.total_pages}`;
      $("cp-prev-btn").disabled = pageData.page <= 1;
      $("cp-next-btn").disabled = pageData.page >= pageData.total_pages;

      $("cp-questions-list").innerHTML = items.length
        ? items
            .map((q) => {
              const src = (q.source_url || "").startsWith("offline://")
                ? "Offline"
                : (q.source_url || "").startsWith("llm://")
                ? "LLM"
                : "Bank";
              return `
                <div class="elevated-panel">
                  <div class="admin-exam-top">
                    <strong>#${q.id} · ${escapeHtml(q.title)}</strong>
                    <div class="inline-controls">
                      <span class="pill pill-muted">${escapeHtml(q.subject)}</span>
                      <span class="pill pill-accent">${escapeHtml(q.difficulty)}</span>
                      <span class="pill ${q.used_in_exams ? "pill-warning" : "pill-success"}">${q.used_in_exams ? "Used" : "Fresh"}</span>
                      <span class="pill pill-muted">${src}</span>
                    </div>
                  </div>
                  <p style="margin:6px 0 8px;">${escapeHtml(q.statement)}</p>
                  ${
                    Array.isArray(q.options)
                      ? `<ul style="margin:0 0 6px 18px; padding:0;">${q.options
                          .map((opt) =>
                            opt === q.correct_answer
                              ? `<li><strong class="text-success">${escapeHtml(opt)} (Correct)</strong></li>`
                              : `<li>${escapeHtml(opt)}</li>`
                          )
                          .join("")}</ul>`
                      : ""
                  }
                  ${q.explanation ? `<div class="card-sub">Explanation: ${escapeHtml(q.explanation)}</div>` : ""}
                </div>
              `;
            })
            .join("")
        : `<p class="card-sub">No cached questions match the selected filters.</p>`;
    };

    const loadPage = async (targetPage) => {
      currentPage = Math.max(1, targetPage);
      const cat = $("cp-cat-filter").value;
      const diff = $("cp-diff-filter").value;
      const st = $("cp-status-filter").value;
      const params = new URLSearchParams({ page: String(currentPage), page_size: String(PAGE_SIZE) });
      if (cat) params.set("subject", cat);
      if (diff) params.set("difficulty", diff);
      if (st === "fresh" || st === "used") params.set("status_filter", st);
      pageData = await apiFetch(`/api/admin/questions/paged?${params.toString()}`);
      currentPage = pageData.page;
      renderList();
      $("cp-questions-list").scrollTop = 0;
    };

    ["cp-cat-filter", "cp-diff-filter", "cp-status-filter"].forEach((id) => {
      $(id).addEventListener("change", () => loadPage(1));
    });
    $("cp-prev-btn").addEventListener("click", () => loadPage(currentPage - 1));
    $("cp-next-btn").addEventListener("click", () => loadPage(currentPage + 1));

    renderList();
    $("modal-overlay").classList.remove("hidden");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function toggleExamActive(examId, nextActive) {
  try {
    await apiFetch(`/api/admin/exams/${examId}`, {
      method: "PATCH",
      body: JSON.stringify({ is_active: nextActive }),
    });
    showToast(`Exam ${nextActive ? "activated" : "paused"}.`, "success");
    await loadAdminExams();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function finishExam(examId) {
  try {
    await apiFetch(`/api/admin/exams/${examId}/finish`, { method: "POST" });
    showToast("Exam marked as finished.", "success");
    await loadAdminExams();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function openEditExamModal(examId) {
  const ex = state.adminExams.find((e) => e.id === examId);
  if (!ex) return;

  $("modal-title").textContent = `Edit Exam · ${ex.title}`;
  $("modal-sub").textContent = `ID #${ex.id} — Changing subject or round resets question readiness`;
  $("modal-body").innerHTML = `
    <form id="modal-exam-form" class="form-stack">
      <div class="field">
        <label for="me-title">Exam Title</label>
        <input id="me-title" type="text" value="${escapeHtml(ex.title)}" required />
      </div>
      <div class="grid-2">
        <div class="field">
          <label for="me-subject">Technical Subject</label>
          <select id="me-subject" class="select-input">
            ${LOCKED_SUBJECTS.map((s) => `<option value="${s}" ${ex.subject === s ? "selected" : ""}>${s}</option>`).join("")}
          </select>
        </div>
        <div class="field">
          <label for="me-round">Round</label>
          <select id="me-round" class="select-input">
            <option value="1" ${ex.round_number === 1 ? "selected" : ""}>Round 1 (Easy)</option>
            <option value="2" ${ex.round_number === 2 ? "selected" : ""}>Round 2 (Intermediate)</option>
            <option value="3" ${ex.round_number === 3 ? "selected" : ""}>Round 3 (Hard)</option>
          </select>
        </div>
      </div>
      <div class="grid-3">
        <div class="field">
          <label for="me-apt">Aptitude Qs</label>
          <input id="me-apt" type="number" min="0" max="50" value="${ex.aptitude_count}" class="mono tabular" required />
        </div>
        <div class="field">
          <label for="me-soft">Soft Skills Qs</label>
          <input id="me-soft" type="number" min="0" max="50" value="${ex.soft_skills_count}" class="mono tabular" required />
        </div>
        <div class="field">
          <label for="me-subj">Subject Qs</label>
          <input id="me-subj" type="number" min="0" max="50" value="${ex.subject_count}" class="mono tabular" required />
        </div>
      </div>
      <div class="grid-2">
        <div class="field">
          <label for="me-cutoff">Qualification Mark (%)</label>
          <input id="me-cutoff" type="number" min="0" max="100" step="0.5" value="${ex.qualification_mark}" class="mono tabular" required />
        </div>
        <div class="field">
          <label for="me-attempts">Max Attempts</label>
          <input id="me-attempts" type="number" min="1" max="20" value="${ex.max_attempts}" class="mono tabular" required />
        </div>
      </div>
      <div class="grid-2">
        <div class="field">
          <label for="me-marks">Marks / Correct (+)</label>
          <input id="me-marks" type="number" min="1" max="100" step="0.5" value="${ex.marks_per_question}" class="mono tabular" required />
        </div>
        <div class="field">
          <label for="me-duration">Duration (mins)</label>
          <input id="me-duration" type="number" min="1" max="240" value="${ex.duration_minutes}" class="mono tabular" required />
        </div>
      </div>
      <button class="btn btn-primary" type="submit">Save Exam Changes</button>
    </form>
  `;
  $("modal-overlay").classList.remove("hidden");

  $("modal-exam-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch(`/api/admin/exams/${ex.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: $("me-title").value.trim(),
          subject: $("me-subject").value,
          round_number: Number($("me-round").value),
          aptitude_count: Number($("me-apt").value),
          soft_skills_count: Number($("me-soft").value),
          subject_count: Number($("me-subj").value),
          qualification_mark: Number($("me-cutoff").value),
          max_attempts: Number($("me-attempts").value),
          marks_per_question: Number($("me-marks").value),
          duration_minutes: Number($("me-duration").value),
        }),
      });
      showToast("Exam updated.", "success");
      closeModal();
      await Promise.all([loadAdminExams(), loadAdminAccess(), loadAdminLeaderboard()]);
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

async function deleteExam(examId) {
  const ex = state.adminExams.find((e) => e.id === examId);
  if (!window.confirm(`Delete exam "${ex ? ex.title : examId}" and all its submissions?`)) return;
  try {
    await apiFetch(`/api/admin/exams/${examId}`, { method: "DELETE" });
    showToast("Exam deleted.", "success");
    await Promise.all([loadAdminExams(), loadAdminAccess(), loadAdminLeaderboard()]);
  } catch (err) {
    showToast(err.message, "error");
  }
}

// --- Admin Question Bank & Cache Manager ---

async function loadAdminCacheTab(filterSubject = null) {
  try {
    const [stats, qs] = await Promise.all([
      apiFetch("/api/admin/cache/stats"),
      apiFetch(filterSubject ? `/api/admin/questions?subject=${encodeURIComponent(filterSubject)}` : "/api/admin/questions"),
    ]);
    state.adminBankQuestions = qs;

    $("admin-cache-stats-tbody").innerHTML = stats
      .map(
        (r) => `
        <tr>
          <td><strong>${escapeHtml(r.category)}</strong></td>
          <td><span class="pill pill-muted">${escapeHtml(r.section)}</span></td>
          <td class="mono tabular">${r.offline_bank_count ?? 0}</td>
          <td class="mono tabular">${r.total_cached}</td>
          <td class="mono tabular">${r.used_in_exams}</td>
          <td class="mono tabular"><strong>${r.fresh_available}</strong></td>
          <td><button class="btn btn-ghost btn-sm filter-bank-cat-btn" data-cat="${escapeHtml(r.category)}" type="button">View</button></td>
        </tr>
      `
      )
      .join("");

    document.querySelectorAll(".filter-bank-cat-btn").forEach((btn) => {
      btn.addEventListener("click", () => loadAdminCacheTab(btn.dataset.cat));
    });

    const bankTbody = $("admin-bank-questions-tbody");
    bankTbody.innerHTML = qs.length
      ? qs
          .map(
            (q) => `
            <tr>
              <td class="mono tabular">#${q.id}</td>
              <td>${escapeHtml(q.section)} / ${escapeHtml(q.subject)}</td>
              <td><span class="pill pill-accent">${escapeHtml(q.difficulty)}</span></td>
              <td>${escapeHtml(q.title)}</td>
              <td class="mono">${escapeHtml(q.correct_answer || "--")}</td>
              <td class="inline-controls">
                <button class="btn btn-ghost btn-sm edit-bank-q-btn" data-qid="${q.id}" type="button">Edit</button>
                <button class="btn btn-ghost btn-sm del-bank-q-btn" data-qid="${q.id}" type="button">Delete</button>
              </td>
            </tr>
          `
          )
          .join("")
      : `<tr><td colspan="6" class="card-sub">No cached questions found. Use Top Up Cache or Bulk Upload.</td></tr>`;

    bankTbody.querySelectorAll(".edit-bank-q-btn").forEach((btn) => {
      btn.addEventListener("click", () => openEditBankQuestionModal(Number(btn.dataset.qid)));
    });
    bankTbody.querySelectorAll(".del-bank-q-btn").forEach((btn) => {
      btn.addEventListener("click", () => deleteBankQuestion(Number(btn.dataset.qid)));
    });
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function handleSyncOfflineBank() {
  const btn = $("cache-seed-offline-btn");
  try {
    btn.disabled = true;
    btn.textContent = "Syncing...";
    const res = await apiFetch("/api/admin/cache/seed-offline", { method: "POST" });
    showToast(`Offline bank synced into PostgreSQL (${res.loaded_or_available} ready).`, "success");
    await loadAdminCacheTab();
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Sync Offline Bank";
  }
}

async function handleCacheTopup(e) {
  e.preventDefault();
  const btn = $("cache-topup-btn");
  try {
    btn.disabled = true;
    btn.textContent = "Generating via LLM...";
    const res = await apiFetch("/api/admin/cache/topup", {
      method: "POST",
      body: JSON.stringify({
        category: $("cache-cat-select").value,
        round_number: Number($("cache-round-select").value),
        count: Number($("cache-count-input").value),
      }),
    });
    showToast(`Added ${res.added_count} fresh ${res.category} questions to cache.`, "success");
    await loadAdminCacheTab();
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Top Up Cache via LLM";
  }
}

async function handleBulkUpload() {
  try {
    const items = JSON.parse($("bulk-json-input").value);
    if (!Array.isArray(items)) throw new Error("Input must be a JSON array.");
    const res = await apiFetch("/api/admin/questions/bulk", {
      method: "POST",
      body: JSON.stringify(items),
    });
    showToast(`Bulk upload: ${res.inserted} inserted, ${res.skipped} skipped.`, "success");
    $("bulk-json-input").value = "";
    await loadAdminCacheTab();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function openEditBankQuestionModal(qid) {
  const q = state.adminBankQuestions.find((x) => x.id === qid);
  if (!q) return;
  $("modal-title").textContent = `Edit Question #${q.id}`;
  $("modal-sub").textContent = `${q.section} / ${q.subject} (${q.difficulty})`;
  $("modal-body").innerHTML = `
    <form id="modal-bank-q-form" class="form-stack">
      <div class="field">
        <label for="mbq-title">Title</label>
        <input id="mbq-title" type="text" value="${escapeHtml(q.title)}" required />
      </div>
      <div class="field">
        <label for="mbq-stmt">Statement</label>
        <textarea id="mbq-stmt" rows="3" required>${escapeHtml(q.statement)}</textarea>
      </div>
      <div class="field">
        <label for="mbq-ans">Correct Answer (verbatim option)</label>
        <input id="mbq-ans" type="text" value="${escapeHtml(q.correct_answer || "")}" required />
      </div>
      <button class="btn btn-primary" type="submit">Save Question</button>
    </form>
  `;
  $("modal-overlay").classList.remove("hidden");
  $("modal-bank-q-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch(`/api/admin/questions/${q.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: $("mbq-title").value.trim(),
          statement: $("mbq-stmt").value.trim(),
          correct_answer: $("mbq-ans").value.trim(),
        }),
      });
      showToast("Question updated.", "success");
      closeModal();
      await loadAdminCacheTab();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

async function deleteBankQuestion(qid) {
  if (!window.confirm(`Delete cached question #${qid}?`)) return;
  try {
    await apiFetch(`/api/admin/questions/${qid}`, { method: "DELETE" });
    showToast("Question deleted.", "success");
    await loadAdminCacheTab();
  } catch (err) {
    showToast(err.message, "error");
  }
}

// --- CSV Roster Preview & Upload ---

function handleRosterFileSelected(e) {
  const file = e.target.files?.[0];
  state.pendingRosterFile = file || null;
  $("roster-upload-btn").disabled = !file;

  if (!file) {
    $("roster-preview-wrap").classList.add("hidden");
    return;
  }

  const reader = new FileReader();
  reader.onload = () => {
    const lines = String(reader.result || "")
      .split(/\r?\n/)
      .filter((l) => l.trim());
    if (lines.length < 2) return;
    const headers = lines[0].split(",").map((h) => h.trim().toLowerCase());
    const regIdx = headers.findIndex((h) => ["reg_no", "regno", "roll_no"].includes(h));
    const nameIdx = headers.findIndex((h) => ["name", "student_name"].includes(h));
    const branchIdx = headers.findIndex((h) => ["branch", "dept"].includes(h));
    const secIdx = headers.findIndex((h) => ["sec", "section"].includes(h));

    const previewRows = lines.slice(1, 9).map((line) => {
      const cols = line.split(",").map((c) => c.trim());
      const reg = cols[regIdx] || "";
      const { joiningYear, studyYear, status } = computeAcademicYear(reg);
      return `
        <tr>
          <td class="mono tabular">${escapeHtml(reg)}</td>
          <td>${escapeHtml(cols[nameIdx] || "")}</td>
          <td>${escapeHtml(cols[branchIdx] || "")}</td>
          <td>${escapeHtml(cols[secIdx] || "")}</td>
          <td class="mono tabular">${joiningYear ?? "--"}</td>
          <td class="mono tabular">${studyYear ? `Year ${studyYear}` : status}</td>
        </tr>
      `;
    });
    $("roster-preview-tbody").innerHTML = previewRows.join("");
    $("roster-preview-wrap").classList.remove("hidden");
  };
  reader.readAsText(file);
}

async function uploadRosterCsv() {
  if (!state.pendingRosterFile) return;
  const formData = new FormData();
  formData.append("file", state.pendingRosterFile);

  try {
    $("roster-upload-btn").disabled = true;
    const res = await apiFetch("/api/admin/roster/import", {
      method: "POST",
      body: formData,
    });
    showToast(`Roster imported: ${res.imported} added, ${res.updated} updated.`, "success");
    await loadAdminStudents();
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    $("roster-upload-btn").disabled = false;
  }
}

// --- Access Control, Leaderboard, Logs, Top 50 ---

async function loadAdminAccess() {
  const examId = $("acc-exam-select").value;
  $("acc-grant-filtered-btn").disabled = !examId;
  $("acc-revoke-filtered-btn").disabled = !examId;

  try {
    if (examId) {
      state.adminAccessRows = await apiFetch(`/api/admin/exams/${examId}/access`);
    } else {
      state.adminAccessRows = state.adminStudents.map((s) => ({
        student_id: s.id,
        reg_no: s.reg_no,
        name: s.name,
        branch: s.branch,
        sec: s.sec,
        calculated_year: s.calculated_year,
        study_status: s.study_status,
        is_registered: s.is_registered,
        plain_password: s.plain_password,
        current_unlocked_round: s.current_unlocked_round,
        full_training_status: s.full_training_status,
        is_allowed: null,
      }));
    }
    renderAdminAccessTable();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderAdminAccessTable() {
  const tbody = $("admin-access-tbody");
  const examId = $("acc-exam-select").value;
  const filtered = applyFilterAndSort(state.adminAccessRows, "acc");
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="card-sub">No matching student accounts.</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map(
      (r) => `
      <tr>
        <td class="mono tabular">${escapeHtml(r.reg_no || "-")}</td>
        <td>${escapeHtml(r.name)}</td>
        <td>${escapeHtml(r.branch || "-")} / ${escapeHtml(r.sec || "-")}</td>
        <td class="mono tabular">${r.calculated_year ? `Year ${r.calculated_year}` : escapeHtml(r.study_status)}</td>
        <td class="mono tabular">R${r.current_unlocked_round}</td>
        <td class="mono">${escapeHtml(r.plain_password || "--")}</td>
        <td>${r.is_registered ? `<span class="pill pill-success">Active</span>` : `<span class="pill pill-warning">Pending</span>`}</td>
        <td>
          ${
            examId
              ? r.is_allowed
                ? `<span class="pill pill-success">Allowed</span>`
                : `<span class="pill pill-danger">Revoked</span>`
              : `<span class="pill pill-muted">Select Exam</span>`
          }
        </td>
        <td class="inline-controls">
          ${
            examId
              ? `<button class="btn btn-ghost btn-sm toggle-acc-btn" data-sid="${r.student_id}" data-allowed="${r.is_allowed}" type="button">${r.is_allowed ? "Revoke" : "Grant"}</button>`
              : ""
          }
          <button class="btn btn-ghost btn-sm acc-manage-btn" data-sid="${r.student_id}" type="button">Manage Account</button>
        </td>
      </tr>
    `
    )
    .join("");

  tbody.querySelectorAll(".toggle-acc-btn").forEach((btn) => {
    btn.addEventListener("click", () =>
      updateBulkExamAccess([Number(btn.dataset.sid)], btn.dataset.allowed !== "true")
    );
  });
  tbody.querySelectorAll(".acc-manage-btn").forEach((btn) => {
    btn.addEventListener("click", () => openStudentManageModal(Number(btn.dataset.sid)));
  });
}

async function updateBulkExamAccess(studentIds, isAllowed) {
  const examId = $("acc-exam-select").value;
  if (!examId || !studentIds.length) return;
  try {
    await apiFetch(`/api/admin/exams/${examId}/access`, {
      method: "POST",
      body: JSON.stringify({ student_ids: studentIds, is_allowed: isAllowed }),
    });
    showToast(`${isAllowed ? "Granted" : "Revoked"} access for ${studentIds.length} student(s).`, "success");
    await Promise.all([loadAdminAccess(), loadAdminExams()]);
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function renderLeaderboardInto(tbodyId, examId) {
  try {
    const qs = examId ? `?exam_id=${encodeURIComponent(examId)}` : "";
    const rows = await apiFetch(`/api/leaderboard${qs}`);
    const tbody = $(tbodyId);
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="card-sub">No leaderboard entries yet.</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map(
        (r) => `
        <tr>
          <td class="mono tabular"><strong>#${r.rank}</strong></td>
          <td class="mono tabular">${escapeHtml(r.reg_no || "-")}</td>
          <td>${escapeHtml(r.name)}</td>
          <td>${escapeHtml(r.branch || "-")} / ${escapeHtml(r.sec || "-")}</td>
          <td class="mono tabular">${r.calculated_year ? `Year ${r.calculated_year}` : "-"}</td>
          <td class="mono tabular"><strong>${r.total_score}%</strong></td>
          <td class="mono tabular">${r.rounds_qualified}/3</td>
          <td>${r.full_training_status ? `<span class="pill pill-success">Full Training</span>` : `<span class="pill pill-accent">Round ${r.current_unlocked_round}</span>`}</td>
        </tr>
      `
      )
      .join("");
  } catch (err) {
    showToast(err.message, "error");
  }
}

function buildAnalysisQueryParams(includeExam = true) {
  const params = new URLSearchParams();
  const examId = includeExam ? ($("adm-lb-exam-filter")?.value || "") : "";
  const regNo = ($("ana-f-search")?.value || "").trim().toUpperCase();
  const year = $("ana-f-year")?.value || "";
  const branch = ($("ana-f-branch")?.value || "").trim().toUpperCase();
  const sec = ($("ana-f-sec")?.value || "").trim().toUpperCase();
  const subject = $("ana-f-subject")?.value || "";
  const round = $("ana-f-round")?.value || "";
  const batch = ($("ana-f-batch")?.value || "").trim();
  const qualified = $("ana-f-qualified")?.value || "";
  if (examId) params.set("exam_id", examId);
  if (regNo) params.set("reg_no", regNo);
  if (year && ["1", "2", "3", "4"].includes(year)) params.set("year", year);
  if (branch) params.set("branch", branch);
  if (sec) params.set("section", sec);
  if (subject) params.set("subject", subject);
  if (round) params.set("round_number", round);
  if (batch) params.set("batch_number", batch);
  if (qualified) params.set("qualified", qualified);
  return params;
}

async function loadAdminLeaderboard() {
  const examId = $("adm-lb-exam-filter").value;
  $("adm-download-json-btn").disabled = !examId;
  try {
    const params = buildAnalysisQueryParams(true);
    const qs = params.toString() ? `?${params.toString()}` : "";
    const [lbRows, logRows] = await Promise.all([
      apiFetch(`/api/leaderboard${qs}`),
      apiFetch(`/api/admin/logs${qs}`),
    ]);
    state.adminLeaderboardRows = lbRows;
    state.adminLogRows = logRows;
    renderFilteredAnalysis();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderFilteredAnalysis() {
  const subj = $("ana-f-subject")?.value || "";
  const batch = ($("ana-f-batch")?.value || "").trim();
  const qual = $("ana-f-qualified")?.value || "";

  const lbFiltered = applyFilterAndSort(state.adminLeaderboardRows, "ana", "current_unlocked_round");
  const lbTbody = $("admin-leaderboard-tbody");
  if (!lbFiltered.length) {
    lbTbody.innerHTML = `<tr><td colspan="8" class="card-sub">No leaderboard entries match the filters.</td></tr>`;
  } else {
    lbTbody.innerHTML = lbFiltered
      .map(
        (r) => `
        <tr>
          <td class="mono tabular"><strong>#${r.rank}</strong></td>
          <td class="mono tabular">${escapeHtml(r.reg_no || "-")}</td>
          <td>${escapeHtml(r.name)}</td>
          <td>${escapeHtml(r.branch || "-")} / ${escapeHtml(r.sec || "-")}</td>
          <td class="mono tabular">${r.calculated_year ? `Year ${r.calculated_year}` : "-"}</td>
          <td class="mono tabular"><strong>${r.total_score}%</strong></td>
          <td class="mono tabular">${r.rounds_qualified}/3</td>
          <td>${r.full_training_status ? `<span class="pill pill-success">Full Training</span>` : `<span class="pill pill-accent">Round ${r.current_unlocked_round}</span>`}</td>
        </tr>
      `
      )
      .join("");
  }

  let logFiltered = applyFilterAndSort(state.adminLogRows, "ana", "round_number");
  if (subj) logFiltered = logFiltered.filter((l) => l.subject === subj);
  if (batch) logFiltered = logFiltered.filter((l) => String(l.batch_number || 1) === batch);
  if (qual === "true") logFiltered = logFiltered.filter((l) => Boolean(l.is_qualified));
  if (qual === "false") logFiltered = logFiltered.filter((l) => !l.is_qualified);
  const logTbody = $("admin-logs-tbody");
  if (!logFiltered.length) {
    logTbody.innerHTML = `<tr><td colspan="9" class="card-sub">No exam submission logs match the filters.</td></tr>`;
  } else {
    logTbody.innerHTML = logFiltered
      .map(
        (l) => `
        <tr>
          <td class="mono tabular">${new Date(l.submitted_at).toLocaleString()}</td>
          <td class="mono tabular">${escapeHtml(l.reg_no || "-")}</td>
          <td>${escapeHtml(l.name)}</td>
          <td>${escapeHtml(l.exam_title)} (${escapeHtml(l.subject)}) · <span class="pill pill-muted">${escapeHtml(l.batch_tag || `Batch #${l.batch_number || 1}`)}</span></td>
          <td class="mono tabular">R${l.round_number}</td>
          <td class="mono tabular">#${l.attempt_number}</td>
          <td class="mono tabular">${l.aptitude_score ?? 0} / ${l.soft_skills_score ?? 0} / ${l.subject_score ?? 0}</td>
          <td class="mono tabular"><strong>${l.score}%</strong></td>
          <td>${l.is_qualified ? `<span class="pill pill-success">Qualified</span>` : `<span class="pill pill-danger">Not Qualified</span>`}</td>
        </tr>
      `
      )
      .join("");
  }
}

function buildTop50QueryParams() {
  const params = new URLSearchParams();
  const regNo = ($("top50-f-search")?.value || "").trim().toUpperCase();
  const year = $("top50-f-year")?.value || "";
  const subject = $("top50-f-subject")?.value || "";
  const branch = ($("top50-f-branch")?.value || "").trim().toUpperCase();
  const sec = ($("top50-f-sec")?.value || "").trim().toUpperCase();
  const batch = ($("top50-f-batch")?.value || "").trim();
  if (regNo) params.set("reg_no", regNo);
  if (year) params.set("year", year);
  if (subject) params.set("subject", subject);
  if (branch) params.set("branch", branch);
  if (sec) params.set("section", sec);
  if (batch) params.set("batch_number", batch);
  return params;
}

async function loadAdminTop50() {
  try {
    const params = buildTop50QueryParams();
    const qs = params.toString() ? `?${params.toString()}` : "";
    state.adminTop50 = await apiFetch(`/api/admin/analysis/top50${qs}`);
    renderAdminTop50Table();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderAdminTop50Table() {
  const rows = state.adminTop50[state.activeTop50Key] || [];
  const tbody = $("admin-top50-tbody");
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="card-sub">No qualified students in this list yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map(
      (r) => `
      <tr>
        <td class="mono tabular"><strong>#${r.rank}</strong></td>
        <td class="mono tabular">${escapeHtml(r.reg_no || "-")}</td>
        <td>${escapeHtml(r.name)}</td>
        <td>${escapeHtml(r.branch || "-")} / ${escapeHtml(r.sec || "-")}</td>
        <td class="mono tabular">${r.calculated_year ? `Year ${r.calculated_year}` : "-"}</td>
        <td class="mono tabular">${r.aptitude_score} / ${r.soft_skills_score} / ${r.subject_score}</td>
        <td class="mono tabular"><strong>${r.score}%</strong></td>
        <td><span class="pill pill-success">${escapeHtml(r.status)}</span></td>
      </tr>
    `
    )
    .join("");
}

async function downloadExamReport(examId, format = "csv") {
  try {
    const params = buildAnalysisQueryParams(false);
    if (examId) params.set("format", format);
    const qs = params.toString() ? `?${params.toString()}` : "";
    const endpoint = examId
      ? `/api/admin/exams/${examId}/report${qs}`
      : `/api/admin/report${qs}`;
    const filename = examId
      ? `ideal_training_exam_${examId}_report.${format}`
      : "ideal_training_global_report.csv";
    const res = await apiFetch(endpoint);
    const blob =
      format === "json"
        ? new Blob([JSON.stringify(res, null, 2)], { type: "application/json" })
        : await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    showToast(`${format.toUpperCase()} report downloaded.`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

function closeModal() {
  stopMonitorPolling();
  $("modal-overlay").classList.add("hidden");
}

function bindTabs(selector, prefix, onSwitch) {
  const btns = document.querySelectorAll(selector);
  btns.forEach((btn) => {
    btn.addEventListener("click", () => {
      btns.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const target = btn.dataset[prefix === "stu" ? "stuTab" : "admTab"];
      document.querySelectorAll(`#${prefix === "stu" ? "student" : "admin"}-portal .tab-panel`).forEach((p) => {
        p.classList.toggle("hidden", p.id !== `${prefix}-tab-${target}`);
      });
      if (prefix === "stu" && state.activeArena && target !== "exams") {
        $("stu-exam-arena").classList.add("hidden");
      } else if (prefix === "stu" && state.activeArena && target === "exams") {
        $("stu-tab-exams").classList.add("hidden");
        $("stu-exam-arena").classList.remove("hidden");
      }
      if (onSwitch) onSwitch(target);
    });
  });
}

function installGlobalInspectGuards() {
  document.addEventListener(
    "contextmenu",
    (e) => {
      e.preventDefault();
    },
    true
  );

  document.addEventListener(
    "keydown",
    (e) => {
      const key = (e.key || "").toLowerCase();
      const ctrlOrCmd = e.ctrlKey || e.metaKey;
      const isInspectShortcut =
        e.key === "F12" ||
        (ctrlOrCmd && (e.shiftKey || e.altKey) && ["i", "j", "c", "k", "u"].includes(key)) ||
        (ctrlOrCmd && ["u", "s"].includes(key));
      if (isInspectShortcut) {
        e.preventDefault();
        e.stopPropagation();
        showToast("Browser inspect and developer tools are disabled.", "error");
      }
    },
    true
  );

  const checkDockedDevTools = () => {
    if (!state.activeArena) return;
    const widthGap = window.outerWidth - window.innerWidth;
    const heightGap = window.outerHeight - window.innerHeight;
    if (widthGap > 180 || heightGap > 180) {
      recordProctoringViolation("Developer tools / inspect window detected");
    }
  };
  window.addEventListener("resize", checkDockedDevTools);
  setInterval(checkDockedDevTools, 2500);
}

document.addEventListener("DOMContentLoaded", () => {
  installGlobalInspectGuards();
  $("tab-login").addEventListener("click", () => switchAuthTab("login"));
  $("tab-register").addEventListener("click", () => switchAuthTab("register"));
  $("reg-year").addEventListener("change", updateAcademicYearPreview);
  $("reg-password").addEventListener("input", updatePasswordCounter);

  $("login-form").addEventListener("submit", handleLogin);
  $("register-form").addEventListener("submit", handleRegister);
  $("logout-btn").addEventListener("click", logout);

  bindTabs("[data-stu-tab]", "stu", (tab) => {
    if (tab === "analytics") loadStudentSubmissions();
    if (tab === "leaderboard") loadStudentLeaderboard();
  });
  bindTabs("[data-adm-tab]", "adm", (tab) => {
    if (tab === "analysis") loadAdminLeaderboard();
    if (tab === "roster") loadAdminStudents();
    if (tab === "access") loadAdminAccess();
    if (tab === "top50") loadAdminTop50();
    if (tab === "cache") loadAdminCacheTab();
  });

  $("inst-back-btn").addEventListener("click", closeExamInstructions);
  $("inst-agree-check").addEventListener("change", () => {
    $("inst-begin-btn").disabled = !$("inst-agree-check").checked;
  });
  $("inst-begin-btn").addEventListener("click", beginExamFromInstructions);

  $("arena-cancel-btn").addEventListener("click", exitExamArena);
  $("cbt-return-fs-btn")?.addEventListener("click", () => {
    requestCbtFullscreen();
  });
  $("arena-submit-btn").addEventListener("click", () => submitExamArena(false));
  $("cbt-prev-btn").addEventListener("click", () => handleCbtAction("prev"));
  $("cbt-next-btn").addEventListener("click", () => handleCbtAction("next"));
  $("cbt-save-next-btn").addEventListener("click", () => handleCbtAction("save-next"));
  $("cbt-clear-btn").addEventListener("click", () => handleCbtAction("clear"));
  $("cbt-mark-next-btn").addEventListener("click", () => handleCbtAction("mark-next"));

  $("stu-lb-exam-filter").addEventListener("change", loadStudentLeaderboard);
  $("stu-lb-refresh").addEventListener("click", loadStudentLeaderboard);

  $("create-exam-form").addEventListener("submit", handleCreateExam);
  $("refresh-exams-btn").addEventListener("click", loadAdminExams);
  $("refresh-students-btn").addEventListener("click", loadAdminStudents);
  $("roster-file-input").addEventListener("change", handleRosterFileSelected);
  $("roster-upload-btn").addEventListener("click", uploadRosterCsv);

  $("cache-topup-form").addEventListener("submit", handleCacheTopup);
  $("cache-refresh-btn").addEventListener("click", () => loadAdminCacheTab());
  $("cache-seed-offline-btn").addEventListener("click", handleSyncOfflineBank);
  $("bulk-upload-btn").addEventListener("click", handleBulkUpload);

  $("adm-lb-exam-filter").addEventListener("change", loadAdminLeaderboard);
  $("adm-lb-refresh").addEventListener("click", loadAdminLeaderboard);
  $("adm-download-csv-btn").addEventListener("click", () => {
    const val = $("adm-lb-exam-filter").value;
    downloadExamReport(val ? Number(val) : null, "csv");
  });
  $("adm-download-json-btn").addEventListener("click", () => {
    const val = $("adm-lb-exam-filter").value;
    if (val) downloadExamReport(Number(val), "json");
  });

  $("top50-refresh-btn").addEventListener("click", loadAdminTop50);
  document.querySelectorAll("#top50-subtabs .cbt-sec-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#top50-subtabs .cbt-sec-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.activeTop50Key = btn.dataset.top50Key;
      renderAdminTop50Table();
    });
  });

  ["year", "branch", "sec", "round", "sort"].forEach((k) => {
    $(`ex-f-${k}`).addEventListener("change", renderEligibleChecklist);
    $(`ros-f-${k}`).addEventListener("change", renderRosterStudentsTable);
    $(`acc-f-${k}`).addEventListener("change", renderAdminAccessTable);
    if (k === "sort") {
      $(`ana-f-${k}`).addEventListener("change", renderFilteredAnalysis);
    } else {
      $(`ana-f-${k}`).addEventListener("change", loadAdminLeaderboard);
    }
  });
  ["ana-f-subject", "ana-f-qualified"].forEach((id) => {
    $(id)?.addEventListener("change", loadAdminLeaderboard);
  });
  let anaTimer = null;
  const debouncedAnaLoad = () => {
    clearTimeout(anaTimer);
    anaTimer = setTimeout(loadAdminLeaderboard, 220);
  };
  $("ana-f-search").addEventListener("input", debouncedAnaLoad);
  $("ana-f-batch")?.addEventListener("input", debouncedAnaLoad);
  $("ana-f-clear")?.addEventListener("click", () => {
    ["ana-f-search", "ana-f-year", "ana-f-branch", "ana-f-sec", "ana-f-subject", "ana-f-round", "ana-f-batch", "ana-f-qualified"].forEach((id) => {
      if ($(id)) $(id).value = "";
    });
    $("ana-f-sort").value = "rank_asc";
    loadAdminLeaderboard();
  });

  let top50Timer = null;
  const debouncedTop50Load = () => {
    clearTimeout(top50Timer);
    top50Timer = setTimeout(loadAdminTop50, 220);
  };
  ["top50-f-year", "top50-f-subject"].forEach((id) => {
    $(id)?.addEventListener("change", loadAdminTop50);
  });
  ["top50-f-search", "top50-f-branch", "top50-f-sec", "top50-f-batch"].forEach((id) => {
    $(id)?.addEventListener("input", debouncedTop50Load);
  });
  $("top50-f-clear")?.addEventListener("click", () => {
    ["top50-f-search", "top50-f-year", "top50-f-subject", "top50-f-branch", "top50-f-sec", "top50-f-batch"].forEach((id) => {
      if ($(id)) $(id).value = "";
    });
    loadAdminTop50();
  });

  $("ex-f-search").addEventListener("input", renderEligibleChecklist);
  $("ros-f-search").addEventListener("input", renderRosterStudentsTable);
  $("acc-f-search").addEventListener("input", renderAdminAccessTable);

  $("ex-round").addEventListener("change", renderEligibleChecklist);
  $("ex-student-checklist").addEventListener("change", updateOrchestratorPoolPreview);
  ["ex-apt-count", "ex-soft-count", "ex-subj-count"].forEach((id) => {
    $(id).addEventListener("input", updateOrchestratorPoolPreview);
  });
  $("orch-gen-mode").addEventListener("change", () => {
    $("orch-mix-wrap").classList.toggle("hidden", $("orch-gen-mode").value !== "mix");
  });
  $("orch-view-cache-btn").addEventListener("click", openCachedPoolModal);
  $("ex-select-filtered-btn").addEventListener("click", () => {
    const cbs = document.querySelectorAll("#ex-student-checklist input[type='checkbox']");
    const allChecked = Array.from(cbs).every((cb) => cb.checked);
    cbs.forEach((cb) => { cb.checked = !allChecked; });
    updateOrchestratorPoolPreview();
  });

  $("acc-exam-select").addEventListener("change", loadAdminAccess);
  $("acc-refresh-btn").addEventListener("click", loadAdminAccess);
  $("acc-grant-filtered-btn").addEventListener("click", () => {
    const ids = applyFilterAndSort(state.adminAccessRows, "acc").map((r) => r.student_id);
    updateBulkExamAccess(ids, true);
  });
  $("acc-revoke-filtered-btn").addEventListener("click", () => {
    const ids = applyFilterAndSort(state.adminAccessRows, "acc").map((r) => r.student_id);
    updateBulkExamAccess(ids, false);
  });

  $("modal-close-btn").addEventListener("click", closeModal);
  $("modal-overlay").addEventListener("click", (e) => {
    if (e.target === $("modal-overlay")) closeModal();
  });

  // Flush in-progress CBT answers & state to PostgreSQL when tab closes or hides
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden" && state.activeArena) {
      syncCurrentInputToState();
      persistCbtSession(true, true);
    }
  });
  window.addEventListener("pagehide", () => {
    if (state.activeArena) {
      syncCurrentInputToState();
      persistCbtSession(true, true);
    }
  });

  restoreSession();
});
