/* SiteScore frontend — vanilla JS, talks to the stdlib backend. */
const api = {
  async get(path) {
    const res = await fetch(path);
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || res.statusText);
    return res.json();
  },
  async post(path, body = {}) {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || res.statusText);
    return res.json();
  },
};

let selectedId = null;
let selectedProject = null;
let currentUser = null;
let authMode = "login";
let cachedProjects = [];
let cachedReports = [];
let currentPage = "dashboard";

/* ---------- Theme: Light / Dark / System, persisted ---------- */
function applyTheme(choice) {
  const resolved = choice === "system"
    ? (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")
    : choice;
  document.documentElement.setAttribute("data-theme", resolved);
  document.documentElement.dataset.themeChoice = choice;
  try { localStorage.setItem("sitescore-theme", choice); } catch (e) {}
  document.querySelectorAll(".theme-btn").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.themeChoice === choice)));
}
function initTheme() {
  let saved = "light";
  try { saved = localStorage.getItem("sitescore-theme") || "light"; } catch (e) {}
  applyTheme(saved);
  document.querySelectorAll(".theme-btn").forEach((b) =>
    b.addEventListener("click", () => applyTheme(b.dataset.themeChoice)));
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    const choice = document.documentElement.dataset.themeChoice || "light";
    if (choice === "system") applyTheme("system");
  });
}

/* ---------- Sub-pages: hash routing, no reload ---------- */
const PAGES = ["dashboard", "projects", "reports", "profile", "admin"];
function showPage(page) {
  if (!PAGES.includes(page)) page = "dashboard";
  if (page === "admin" && !(currentUser && currentUser.is_admin)) page = "dashboard";
  currentPage = page;
  PAGES.forEach((p) => { const el = $("page-" + p); if (el) el.hidden = p !== page; });
  document.querySelectorAll(".nav-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.page === page));
  if (location.hash !== "#/" + page) history.replaceState(null, "", "#/" + page);
  if (page === "reports") loadReports();
  if (page === "profile") loadProfile();
  if (page === "admin") loadAdmin();
  window.scrollTo({ top: 0, behavior: "smooth" });
}
function pageFromHash() {
  const m = (location.hash || "").match(/^#\/(\w+)/);
  return m && PAGES.includes(m[1]) ? m[1] : "dashboard";
}

function setAuthMode(mode) {
  authMode = mode;
  const isRegister = mode === "register";
  $("authTitle").textContent = isRegister ? "Create your account" : "Sign in";
  $("authSubmit").textContent = isRegister ? "Create account" : "Sign in";
  
/* ---------- Guest audit (no login) ---------- */
$("guestForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("guestBtn"), box = $("guestResult");
  btn.disabled = true; box.hidden = true;
  $("guestStatus").textContent = "Auditing… fetching the site and running 27 checks (can take ~15 seconds).";
  try {
    const d = await api.post("/api/guest/audit", { url: $("guestUrl").value.trim() });
    const fails = d.results.filter((r) => r.status === "fail");
    const passes = d.results.filter((r) => r.status === "pass");
    const cats = Object.entries(d.category_scores || {}).map(([c, v]) =>
      `<div class="cat-bar-row"><span class="cat-name">${esc(c)}</span><span class="bar"><span class="bar-fill" style="width:${v}%"></span></span><span class="cat-pct">${v}%</span></div>`).join("");
    box.innerHTML = `
      <div class="score-card">
        <div class="grade-circle ${gradeClass(d.grade)}">${esc(d.grade)}</div>
        <div class="score-info">
          <div class="score-num">${esc(d.score)}<span class="score-of">/100</span></div>
          <div class="muted small">${esc(d.url)} · HTTP ${esc(d.http_status)} · ${esc(d.response_time_ms)} ms · ${d.passed} passed, ${d.failed} failed of ${d.total} checks</div>
          <div class="category-bars">${cats}</div>
        </div>
      </div>
      ${fails.length ? `<h3>Fix these (${fails.length})</h3><ul class="case-list">${fails.map((r) =>
        `<li><span class="badge sev-${esc(r.severity)}">${esc(r.severity)}</span> <strong>${esc(r.title)}</strong>
         <span class="cat">${esc(r.details)}${r.fix ? " — Fix: " + esc(r.fix) : ""}</span></li>`).join("")}</ul>` : "<p>Every check passed.</p>"}
      ${passes.length ? `<h3>Passed (${passes.length})</h3><p class="muted small">${passes.map((r) => "✓ " + esc(r.title)).join(" · ")}</p>` : ""}
      <p class="muted small">Want this saved with history and bulk tests? Create a free account below.</p>`;
    box.hidden = false;
    $("guestStatus").textContent = "";
    box.scrollIntoView({ behavior: "smooth" });
  } catch (err) {
    $("guestStatus").textContent = err.message;
  } finally { btn.disabled = false; }
});

$("authToggle").textContent = isRegister ? "Already have an account? Sign in" : "No account? Create one";
  $("authNameField").hidden = !isRegister;
  $("authMsg").textContent = "";
}

function showLoggedIn(user) {
  currentUser = user;
  $("landing").hidden = true;
  $("authCard").hidden = true;
  $("dashboard").hidden = false;
  $("mainNav").hidden = false;
  $("navAdmin").hidden = !user.is_admin;
  $("userChip").hidden = false;
  $("userChip").textContent = user.name + (user.is_admin ? " · Admin" : "");
  $("logoutBtn").hidden = false;
  $("showAuthBtn").hidden = true;
  $("settingsName").value = user.name || "";
  showPage(pageFromHash());
}

function showLoggedOut() {
  currentUser = null;
  selectedId = null;
  selectedProject = null;
  cachedProjects = [];
  cachedReports = [];
  $("landing").hidden = false;
  $("authCard").hidden = false;
  $("dashboard").hidden = true;
  $("mainNav").hidden = true;
  $("userChip").hidden = true;
  $("logoutBtn").hidden = true;
  $("showAuthBtn").hidden = false;
  setAuthMode("login");
}

async function checkAuth() {
  try {
    const d = await api.get("/api/auth/me");
    return d.user || null;
  } catch (e) {
    return null;
  }
}

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));
const timeOf = (iso) => (iso || "").slice(11, 19);
const gradeClass = (g) => "grade-" + String(g || "F").toLowerCase();

async function loadStats() {
  try {
    const s = await api.get("/api/stats");
    $("statRuns").textContent = s.total_runs;
    $("statPassRate").textContent = s.pass_rate + "%";
    $("statPassed").textContent = s.passed;
    $("statFailures").textContent = s.open_failures;
    $("statAvgScore").textContent = s.avg_score != null
      ? s.avg_score + (s.avg_grade ? ` (${s.avg_grade})` : "") : "–";
    return s;
  } catch (e) { console.error(e); return null; }
}

function renderProjects(list) {
  const el = $("projectList");
  $("projectSearchEmpty").hidden = list.length > 0 || !cachedProjects.length;
  if (!cachedProjects.length) {
    el.innerHTML = '<p class="muted">No projects yet — create one above, or use Quick test on the Dashboard.</p>';
    return;
  }
  if (!list.length) { el.innerHTML = ""; return; }
  el.innerHTML = list.map((p) => `
    <button class="project-item ${p.id === selectedId ? "selected" : ""}" data-id="${p.id}">
      <strong>${esc(p.name)}</strong><br>
      <span class="p-url">${esc(p.target_url)}</span>
      <div class="p-meta">${p.test_case_count} cases · ${p.run_count} runs
        ${p.last_run ? `· last: ${p.last_run.passed}✓ / ${p.last_run.failed}✗${p.last_run.score != null ? ` · ${p.last_run.score} (${p.last_run.grade})` : ""}` : ""}</div>
    </button>`).join("");
  el.querySelectorAll(".project-item").forEach((btn) =>
    btn.addEventListener("click", () => selectProject(Number(btn.dataset.id))));
}

async function loadProjects() {
  const { projects } = await api.get("/api/projects");
  cachedProjects = projects || [];
  const q = ($("projectSearch").value || "").trim().toLowerCase();
  renderProjects(q ? cachedProjects.filter((p) =>
    (p.name + " " + p.target_url).toLowerCase().includes(q)) : cachedProjects);
}

async function selectProject(id) {
  selectedId = id;
  selectedProject = await api.get(`/api/projects/${id}`);
  $("detailEmpty").hidden = true;
  $("detail").hidden = false;
  $("dName").textContent = selectedProject.name;
  const link = $("dUrl");
  link.textContent = selectedProject.target_url;
  link.href = selectedProject.target_url;
  $("dReq").textContent = selectedProject.requirements || "(no requirements given)";
  renderCases(selectedProject.test_cases || []);
  renderLog(selectedProject.agent_logs || []);
  await loadRuns(id);
  loadProjects();
}

function renderCases(cases) {
  $("caseCount").textContent = `(${cases.length})`;
  $("caseList").innerHTML = cases.length
    ? cases.map((c) => `<li><span class="badge sev-${esc(c.severity)}">${esc(c.severity)}</span>
        <strong>${esc(c.title)}</strong>
        <span class="cat">${esc(c.category)} — expects: ${esc(c.expected)}</span></li>`).join("")
    : '<li class="muted">No test cases yet — click “Generate test cases”.</li>';
}

function renderLog(logs) {
  const box = $("agentLog");
  if (!logs.length) {
    box.innerHTML = '<p class="muted">No agent activity yet. Run the suite to watch the agents work.</p>';
    return;
  }
  const ordered = [...logs].reverse();
  box.innerHTML = ordered.map((l) => `
    <div class="log-line"><span class="log-time">${esc(timeOf(l.created_at))}</span>
      <span class="badge-agent agent-${esc(l.agent)}">${esc(l.agent)}</span>
      ${esc(l.message)}</div>`).join("");
  box.scrollTop = box.scrollHeight;
}

function renderScore(run) {
  const card = $("scoreCard");
  if (!run || run.score == null) { card.hidden = true; return; }
  card.hidden = false;
  const grade = (run.grade || "F").toLowerCase();
  const circle = $("scoreGrade");
  circle.textContent = run.grade;
  circle.className = "grade-circle grade-" + grade;
  void circle.offsetWidth;
  circle.style.animation = "none";
  void circle.offsetWidth;
  circle.style.animation = "";
  const scoreEl = $("scoreValue");
  const target = Number(run.score) || 0;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduceMotion) {
    scoreEl.textContent = target;
  } else {
    const started = performance.now();
    const step = (now) => {
      const t = Math.min((now - started) / 700, 1);
      scoreEl.textContent = Math.round(target * (1 - Math.pow(1 - t, 3)));
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  $("scoreMeta").textContent = `Run #${run.id} — ${run.passed} passed, ${run.failed} failed of ${run.total}`;
  const cats = run.category_scores || {};
  $("categoryBars").innerHTML = Object.keys(cats).length
    ? Object.entries(cats).sort().map(([cat, pct]) => `
      <div class="cat-bar-row"><span class="cat-name">${esc(cat)}</span>
        <div class="bar"><div class="bar-fill" data-pct="${pct}" style="width:0%"></div></div>
        <span class="cat-pct">${pct}%</span></div>`).join("")
    : "";
  requestAnimationFrame(() => requestAnimationFrame(() => {
    document.querySelectorAll("#categoryBars .bar-fill").forEach((fill) => {
      fill.style.width = (fill.dataset.pct || 0) + "%";
    });
  }));
}

function renderRun(run) {
  renderScore(run);
  $("runSummary").innerHTML = run
    ? `<strong>Run #${run.id}</strong> — ${esc(run.status)} · ${run.passed} passed, ${run.failed} failed of ${run.total} · started ${esc(run.started_at || "")}${run.score != null ? ` · <strong>Score ${run.score}/100 (Grade ${run.grade})</strong>` : ""}`
    : "No runs yet.";
  const table = $("resultsTable");
  if (!run || !run.results || !run.results.length) { table.hidden = true; return; }
  table.hidden = false;
  $("resultsBody").innerHTML = run.results.map((r, i) => `
    <tr class="result-row" style="animation-delay:${Math.min(i * 25, 300)}ms"><td>${esc(r.test_case_title)}</td>
      <td><span class="badge sev-${esc(r.severity)}">${esc(r.severity)}</span></td>
      <td><span class="badge ${r.status}">${r.status.toUpperCase()}</span></td>
      <td>${esc(r.details)}</td>
      <td class="fix-cell">${r.status === "fail" && r.fix ? esc(r.fix) : ""}</td></tr>`).join("");
}

async function loadRuns(projectId) {
  const { runs } = await api.get(`/api/projects/${projectId}/runs`);
  $("historyBody").innerHTML = runs.length
    ? runs.map((r) => `<tr><td>#${r.id}</td><td>${esc(r.started_at || "")}</td>
        <td>${esc(r.status)}</td><td>${r.passed}</td><td>${r.failed}</td>
        <td><button class="btn" data-run="${r.id}">View</button></td></tr>`).join("")
    : '<tr><td colspan="6" class="muted">No runs yet.</td></tr>';
  $("historyBody").querySelectorAll("[data-run]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      const run = await api.get(`/api/projects/${projectId}/runs/${btn.dataset.run}`);
      renderRun(run);
      renderLog(run.agent_logs || []);
    }));
  if (runs.length) {
    const latest = await api.get(`/api/projects/${projectId}/runs/${runs[0].id}`);
    renderRun(latest);
    renderLog(latest.agent_logs && latest.agent_logs.length
      ? latest.agent_logs
      : (selectedProject ? selectedProject.agent_logs : []));
  } else {
    renderRun(null);
  }
}

/* ---------- Reports page ---------- */
function renderReports() {
  const filter = $("reportProjectFilter").value;
  const sort = $("reportSort").value;
  let runs = cachedReports.filter((r) => !filter || String(r.project_id) === filter);
  if (sort === "oldest") runs = [...runs].reverse();
  else if (sort === "score-desc") runs = [...runs].sort((a, b) => (b.score ?? -1) - (a.score ?? -1));
  else if (sort === "score-asc") runs = [...runs].sort((a, b) => (a.score ?? 999) - (b.score ?? 999));
  $("reportsEmpty").hidden = runs.length > 0;
  $("reportsTable").hidden = !runs.length;
  $("reportsBody").innerHTML = runs.map((r) => `
    <tr><td><strong>${esc(r.project_name || "")}</strong><br><span class="muted small">${esc(r.target_url || "")}</span></td>
      <td>#${r.id}</td><td>${esc(r.started_at || "")}</td>
      <td>${r.score != null ? r.score + "/100" : "–"}</td>
      <td>${r.grade ? `<span class="grade-pill ${gradeClass(r.grade)}">${esc(r.grade)}</span>` : "–"}</td>
      <td>${r.passed}</td><td>${r.failed}</td>
      <td><button class="btn small" data-report="${r.project_id}">View</button></td></tr>`).join("");
  $("reportsBody").querySelectorAll("[data-report]").forEach((b) =>
    b.addEventListener("click", () => window.open(`/api/projects/${b.dataset.report}/report`, "_blank")));
}
async function loadReports() {
  try {
    const { runs } = await api.get("/api/reports");
    cachedReports = runs || [];
    const sel = $("reportProjectFilter");
    const cur = sel.value;
    const projects = [...new Map(cachedReports.map((r) => [r.project_id, r.project_name])).entries()];
    sel.innerHTML = '<option value="">All projects</option>' + projects.map(([id, name]) =>
      `<option value="${id}">${esc(name)}</option>`).join("");
    sel.value = cur;
    renderReports();
    // Dashboard latest run
    const latest = cachedReports[0];
    $("latestRunCard").innerHTML = latest
      ? `<p><strong>${esc(latest.project_name || "")}</strong> — Run #${latest.id}</p>
         <p class="muted small">${esc(latest.started_at || "")} · ${latest.passed} passed / ${latest.failed} failed of ${latest.total}</p>
         <p>${latest.score != null ? `<span class="grade-pill ${gradeClass(latest.grade)}">Grade ${esc(latest.grade)}</span> <strong>${latest.score}/100</strong>` : "No score yet."}</p>`
      : '<p class="muted">No runs yet — run your first test from Projects or Quick test above.</p>';
  } catch (e) { console.error(e); }
}

/* ---------- Profile page ---------- */
async function loadProfile() {
  try {
    const d = await api.get("/api/profile");
    $("profileName").textContent = d.user.name;
    $("profileEmail").textContent = d.user.email;
    $("profileSince").textContent = (d.user.created_at || "").slice(0, 10) || "–";
    $("profileProjects").textContent = d.total_projects;
    $("profileRuns").textContent = d.total_runs;
    $("profileBest").textContent = d.best_score != null ? d.best_score + "/100" : "–";
    $("profileAvg").textContent = d.avg_score != null ? d.avg_score + "/100" : "–";
    $("profileEmpty").hidden = d.total_projects > 0;
    $("settingsName").value = d.user.name || "";
  } catch (e) { console.error(e); }
}

/* ---------- Admin page (admin only) ---------- */
async function loadAdmin() {
  if (!(currentUser && currentUser.is_admin)) return;
  try {
    const s = await api.get("/api/admin/stats");
    $("adminTotalUsers").textContent = s.total_users;
    $("adminTotalProjects").textContent = s.total_projects;
    $("adminTotalRuns").textContent = s.total_runs;
    $("adminAvgScore").textContent = s.avg_score != null ? s.avg_score : "–";
    const { users } = await api.get("/api/admin/users");
    $("adminUsersEmpty").hidden = users.length > 0;
    $("adminUsersTable").hidden = !users.length;
    $("adminUsersBody").innerHTML = users.map((u) => `
      <tr><td><strong>${esc(u.name)}</strong>${u.email === "demo@careerplus.plus" ? ' <span class="muted small">(demo)</span>' : ""}</td>
        <td>${esc(u.email)}</td><td>${esc((u.created_at || "").slice(0, 10))}</td>
        <td>${u.project_count}</td>
        <td>${u.is_admin ? "Yes" : "No"}</td>
        <td>${u.id === currentUser.id ? '<span class="muted small">you</span>' : `
          ${u.is_admin
            ? `<button class="btn small" data-admin="${u.id}" data-action="remove-admin">Remove admin</button>`
            : `<button class="btn small" data-admin="${u.id}" data-action="make-admin">Make admin</button>`}
          <button class="btn small danger" data-admin="${u.id}" data-action="delete">Delete</button>`}</td></tr>`).join("");
    $("adminUsersBody").querySelectorAll("[data-admin]").forEach((b) =>
      b.addEventListener("click", async () => {
        const id = b.dataset.admin, action = b.dataset.action;
        if (action === "delete" && !confirm("Delete this user and all their projects? This cannot be undone.")) return;
        try {
          await api.post(`/api/admin/users/${id}/${action}`);
          await loadAdmin();
        } catch (err) { alert(err.message); }
      }));
  } catch (e) {
    $("adminUsersBody").innerHTML = '<tr><td colspan="6" class="muted">Could not load admin data: ' + esc(e.message) + "</td></tr>";
  }
}

/* ---------- Wire up ---------- */
document.querySelectorAll(".nav-btn").forEach((b) =>
  b.addEventListener("click", () => showPage(b.dataset.page)));
window.addEventListener("hashchange", () => { if (currentUser) showPage(pageFromHash()); });
$("latestRunLink").addEventListener("click", () => showPage("reports"));
$("reportProjectFilter").addEventListener("change", renderReports);
$("reportSort").addEventListener("change", renderReports);
$("projectSearch").addEventListener("input", () => {
  const q = $("projectSearch").value.trim().toLowerCase();
  renderProjects(q ? cachedProjects.filter((p) => (p.name + " " + p.target_url).toLowerCase().includes(q)) : cachedProjects);
});

$("authToggle").addEventListener("click", () => {
  setAuthMode(authMode === "login" ? "register" : "login");
});
$("showAuthBtn").addEventListener("click", () => {
  $("authCard").hidden = false;
  $("authCard").scrollIntoView({ behavior: "smooth" });
  $("authEmail").focus();
});
$("landingGetStarted").addEventListener("click", () => {
  $("authCard").hidden = false;
  $("authCard").scrollIntoView({ behavior: "smooth" });
  $("authEmail").focus();
});
$("authForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("authSubmit");
  btn.disabled = true;
  $("authMsg").textContent = "Please wait…";
  try {
    const path = authMode === "register" ? "/api/auth/register" : "/api/auth/login";
    const body = { email: $("authEmail").value.trim(), password: $("authPassword").value };
    if (authMode === "register") body.name = $("authName").value.trim();
    const data = await api.post(path, body);
    e.target.reset();
    setAuthMode("login");
    showLoggedIn(data.user);
    await loadStats();
    await loadProjects();
    await loadReports();
    if (cachedProjects.length) await selectProject(cachedProjects[0].id);
  } catch (err) {
    $("authMsg").textContent = err.message;
  } finally { btn.disabled = false; }
});
$("logoutBtn").addEventListener("click", async () => {
  try { await api.post("/api/auth/logout"); } catch (e) {}
  showLoggedOut();
});
$("settingsNameForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const data = await api.post("/api/auth/change-name", { name: $("settingsName").value.trim() });
    currentUser = data.user;
    $("userChip").textContent = data.user.name + (data.user.is_admin ? " · Admin" : "");
    $("settingsMsg").textContent = "Name saved.";
    await loadProfile();
  } catch (err) { $("settingsMsg").textContent = err.message; }
});
$("settingsPasswordForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api.post("/api/auth/change-password", {
      current_password: $("currentPassword").value,
      new_password: $("newPassword").value,
    });
    e.target.reset();
    $("settingsPassMsg").textContent = "Password changed.";
  } catch (err) { $("settingsPassMsg").textContent = err.message; }
});
$("deleteAccountBtn").addEventListener("click", async () => {
  if (!confirm("Delete your SiteScore account and ALL your projects, runs and results? This cannot be undone.")) return;
  if (!confirm("Are you really sure? Type OK in your head — this is your last chance.")) return;
  try {
    await api.post("/api/auth/delete-account");
    $("deleteAccountMsg").textContent = "Account deleted.";
    showLoggedOut();
  } catch (err) { $("deleteAccountMsg").textContent = err.message; }
});
$("createForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = e.target.querySelector("button[type=submit]");
  btn.disabled = true;
  try {
    const project = await api.post("/api/projects", {
      name: $("fName").value.trim(),
      target_url: $("fUrl").value.trim(),
      requirements: $("fReq").value,
    });
    e.target.reset();
    await loadStats();
    await loadProjects();
    await selectProject(project.id);
    await api.post(`/api/projects/${project.id}/generate`);
    await selectProject(project.id);
  } catch (err) {
    alert("Could not create project: " + err.message);
  } finally { btn.disabled = false; }
});
$("quickForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const url = $("quickUrl").value.trim();
  if (!url) return;
  const btn = e.target.querySelector("button[type=submit]");
  btn.disabled = true;
  $("quickStatus").textContent = "Testing — this takes a few seconds…";
  try {
    const data = await api.post("/api/bulk", { urls: [url], requirements: "" });
    const r = data.results && data.results[0];
    if (r && r.status === "completed") {
      $("quickStatus").textContent = `Done — Score ${r.score}/100 (Grade ${r.grade}). Opening project…`;
      await loadStats(); await loadProjects(); await loadReports();
      showPage("projects");
      await selectProject(r.project_id);
    } else {
      $("quickStatus").textContent = "Test failed: " + ((r && r.error) || "unknown error");
    }
  } catch (err) {
    $("quickStatus").textContent = "Test failed: " + err.message;
  } finally { btn.disabled = false; }
});
$("generateBtn").addEventListener("click", async () => {
  if (!selectedId) return;
  $("generateBtn").disabled = true;
  try {
    await api.post(`/api/projects/${selectedId}/generate`);
    await selectProject(selectedId);
  } catch (err) { alert("Generate failed: " + err.message); }
  finally { $("generateBtn").disabled = false; }
});
$("runBtn").addEventListener("click", async () => {
  if (!selectedId) return;
  $("runBtn").disabled = true;
  $("runBtn").classList.add("is-running");
  $("runStatus").textContent = "Agents are working — fetching, crawling, verifying…";
  renderLog([{ agent: "Planner", message: "Run started…", created_at: new Date().toISOString() }]);
  try {
    const run = await api.post(`/api/projects/${selectedId}/run`);
    renderRun(run);
    renderLog(run.agent_logs || []);
    $("runStatus").textContent = `Done: ${run.passed} passed, ${run.failed} failed.`;
    await loadStats();
    await loadProjects();
    await loadRuns(selectedId);
    await loadReports();
  } catch (err) {
    $("runStatus").textContent = "Run failed: " + err.message;
    alert("Run failed: " + err.message);
  } finally { $("runBtn").disabled = false; $("runBtn").classList.remove("is-running"); }
});
$("exportBtn").addEventListener("click", () => {
  if (selectedId) window.open(`/api/projects/${selectedId}/export`, "_blank");
});
$("reportBtn").addEventListener("click", () => {
  if (selectedId) window.open(`/api/projects/${selectedId}/report`, "_blank");
});
$("bulkForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const urls = $("bulkUrls").value.split("\n").map((u) => u.trim()).filter(Boolean);
  if (!urls.length) { alert("Enter at least one URL."); return; }
  if (urls.length > 5) { alert("Bulk test supports up to 5 URLs."); return; }
  const btn = e.target.querySelector("button[type=submit]");
  btn.disabled = true;
  $("bulkStatus").textContent = "Testing " + urls.length + " URL(s) — this can take a few seconds each…";
  $("bulkResults").innerHTML = "";
  try {
    const data = await api.post("/api/bulk", { urls, requirements: $("bulkReq").value });
    $("bulkResults").innerHTML = data.results.map((r) => r.status === "completed"
      ? `<div class="bulk-result"><strong>${esc(r.url)}</strong><br>
           Score <strong>${r.score}/100</strong> · Grade <span class="grade-tag">${esc(r.grade)}</span> ·
           ${r.passed} passed / ${r.failed} failed of ${r.total}
           <button class="btn" data-pid="${r.project_id}">Open project</button></div>`
      : `<div class="bulk-result"><strong>${esc(r.url)}</strong><br>Failed: ${esc(r.error || "failed")}</div>`
    ).join("");
    $("bulkResults").querySelectorAll("[data-pid]").forEach((b) =>
      b.addEventListener("click", () => selectProject(Number(b.dataset.pid))));
    $("bulkStatus").textContent = "Done — " + data.count + " URL(s) tested.";
    await loadStats();
    await loadProjects();
    await loadReports();
  } catch (err) {
    $("bulkStatus").textContent = "Bulk test failed: " + err.message;
  } finally { btn.disabled = false; }
});

// Boot
initTheme();
(async () => {
  const user = await checkAuth();
  if (!user) { showLoggedOut(); return; }
  showLoggedIn(user);
  await loadStats();
  await loadProjects();
  await loadReports();
  if (cachedProjects.length) await selectProject(cachedProjects[0].id);
})();
