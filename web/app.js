/**
 * MINT Job Hunt AI — HITL Dashboard Frontend (Azure Static Web Apps ready).
 * Strictly zero secrets embedded; HMAC approval signing happens server-side
 * via POST /runs/{thread_id}/approval-challenge.
 */

const state = {
  checkpoint: null,
  resumeVersion: null,
  emailVersion: null,
};

const $ = (id) => document.getElementById(id);

function apiBase() {
  return $("api-base").value.trim().replace(/\/+$/, "");
}

function userId() {
  return $("user-id").value.trim() || "tanishka";
}

function userApiKey() {
  const val = $("byok-key").value.trim();
  return val || null;
}

function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function checkHealth() {
  const badge = $("health-badge");
  try {
    const res = await fetch(`${apiBase()}/health`);
    if (res.ok) {
      badge.textContent = "API Online";
      badge.className = "badge badge-ok";
      return;
    }
  } catch {
    // Handled below
  }
  badge.textContent = "API Offline";
  badge.className = "badge badge-err";
}

function appendSseEvent(evt) {
  const list = $("sse-log");
  if (list.querySelector(".empty")) list.innerHTML = "";
  const li = document.createElement("li");
  li.innerHTML = `<strong>#${evt.seq} · ${escapeHtml(evt.stage)}</strong> <span class="badge badge-muted">${escapeHtml(evt.status)}</span><div>${escapeHtml(evt.message)}</div>`;
  list.appendChild(li);
  list.scrollTop = list.scrollHeight;
}

function renderCheckpoint(cp) {
  state.checkpoint = cp;
  state.resumeVersion = cp.resume_artifact ? cp.resume_artifact.version : null;
  state.emailVersion = cp.email_draft ? cp.email_draft.version : null;

  const statusPill = $("dag-status-pill");
  statusPill.textContent = cp.status;
  statusPill.className =
    cp.status === "APPROVED"
      ? "badge badge-ok"
      : cp.status === "AWAITING_APPROVAL"
        ? "badge badge-warn"
        : "badge badge-err";

  // Tab 1: JobSpec & CompanyBrief
  if (cp.job_spec) {
    const spec = cp.job_spec;
    const match = cp.job_result ? cp.job_result.match_score : 0;
    const skills = (spec.required_skills || [])
      .map((s) => `<span class="pill">${escapeHtml(s)}</span>`)
      .join("");
    $("job-summary-card").className = "card";
    $("job-summary-card").innerHTML = `
      <div class="section-header">
        <h3>${escapeHtml(spec.title)} — ${escapeHtml(spec.company)}</h3>
        <span class="badge badge-ok">CV Match: ${match}%</span>
      </div>
      <p>${escapeHtml(spec.location)} · ${escapeHtml(spec.remote_policy)} · ${escapeHtml(spec.seniority)}</p>
      <div class="pill-row">${skills}</div>
    `;
  }

  if (cp.company_brief) {
    const b = cp.company_brief;
    const renderMetric = (label, claim) =>
      claim
        ? `<div class="metric-box"><strong>${label}</strong><div>${escapeHtml(claim.claim)}</div><a href="${escapeHtml(claim.source_url)}" target="_blank" rel="noopener">Source</a></div>`
        : `<div class="metric-box"><strong>${label}</strong><div class="empty-card">Not found in public sources</div></div>`;
    const renderList = (title, items) =>
      `<h4>${title}</h4><ul>${(items || [])
        .map(
          (i) =>
            `<li>${escapeHtml(i.claim)} (<a href="${escapeHtml(i.source_url)}" target="_blank" rel="noopener">source</a>)</li>`,
        )
        .join("")}</ul>`;

    const card = $("company-brief-card");
    card.className = "card";
    card.innerHTML = `
      <div class="section-header">
        <h3>Company Brief (${escapeHtml(b.company)})</h3>
        <span class="badge ${b.verifier_report?.passed ? "badge-ok" : "badge-warn"}">Grounded Sources: ${(b.source_urls || []).length}</span>
      </div>
      <p>${escapeHtml(b.summary)}</p>
      <div class="metric-grid">
        ${renderMetric("Company Size", b.company_size)}
        ${renderMetric("Annual Turnover", b.turnover)}
        ${renderMetric("Avg Fresher Package", b.average_fresher_package)}
      </div>
      ${renderList("Tech Stack", b.tech_stack)}
      ${renderList("Recent News", b.recent_news)}
      ${renderList("Engineering Culture", b.culture_notes)}
    `;
  }

  // Tab 2: Contacts
  if (cp.contact_list && cp.contact_list.contacts?.length) {
    $("contacts-list").className = "card";
    $("contacts-list").innerHTML = cp.contact_list.contacts
      .map(
        (c) => `
        <div class="metric-box" style="margin-bottom:8px;">
          <strong>${escapeHtml(c.name)}</strong> (${escapeHtml(c.contact_role)}) — Score: ${c.relevance_score}%
          <div>${escapeHtml(c.role_title)} · <a href="${escapeHtml(c.profile_url)}" target="_blank" rel="noopener">Profile</a></div>
          <div class="hint">${escapeHtml(c.relevance_reason)}</div>
        </div>`,
      )
      .join("");
  }

  // Tab 3 & 4: Resume & Email Previews
  renderResumeArtifact(cp.resume_artifact);
  renderEmailDraft(cp.email_draft);
  updateHitlBar();
  refreshVersionSelectors();
}

function renderResumeArtifact(art) {
  if (!art) return;
  const bullets = (art.draft?.bullets || [])
    .map((b) => `• ${b.text} [${(b.source_chunk_ids || []).join(", ")}]`)
    .join("\n");
  $("resume-preview").textContent =
    `Version: v${art.version} | Verifier Passed: ${art.verifier_report?.passed}\n` +
    `PDF Blob: ${art.blob_url}\n\n` +
    `SUMMARY:\n${art.draft?.professional_summary || ""}\n\n` +
    `VERIFIED BULLETS:\n${bullets}`;
}

function renderEmailDraft(draft) {
  if (!draft) return;
  $("email-preview").textContent =
    `Version: v${draft.version} | Words: ${draft.verifier_report?.word_count} / 149 | Verifier Passed: ${draft.verifier_report?.passed}\n` +
    `Subject: ${draft.subject}\n\n${draft.body}`;
}

function updateHitlBar() {
  const cp = state.checkpoint;
  $("hitl-thread").textContent = cp ? cp.thread_id : "—";
  $("hitl-contact").textContent = cp ? cp.selected_contact_id : "—";
  $("hitl-resume-v").textContent = state.resumeVersion ? `v${state.resumeVersion}` : "—";
  $("hitl-email-v").textContent = state.emailVersion ? `v${state.emailVersion}` : "—";
  $("approve-btn").disabled = !(cp && state.resumeVersion && state.emailVersion);
}

async function refreshVersionSelectors() {
  const cp = state.checkpoint;
  if (!cp) return;
  try {
    const rRes = await fetch(
      `${apiBase()}/jobs/${encodeURIComponent(cp.job_id)}/resume/versions?user_id=${encodeURIComponent(userId())}`,
    );
    if (rRes.ok) {
      const rList = await rRes.json();
      $("resume-version-select").innerHTML = rList
        .map((v) => `<option value="${v.version}" ${v.version === state.resumeVersion ? "selected" : ""}>v${v.version}</option>`)
        .join("");
    }
    const eRes = await fetch(
      `${apiBase()}/jobs/${encodeURIComponent(cp.job_id)}/email/${encodeURIComponent(cp.selected_contact_id)}/versions?user_id=${encodeURIComponent(userId())}`,
    );
    if (eRes.ok) {
      const eList = await eRes.json();
      $("email-version-select").innerHTML = eList
        .map((v) => `<option value="${v.version}" ${v.version === state.emailVersion ? "selected" : ""}>v${v.version}</option>`)
        .join("");
    }
  } catch {
    // Ignore transient refresh errors
  }
}

async function runDagStream() {
  $("sse-log").innerHTML = "";
  $("hitl-result").textContent = "";
  $("run-dag-btn").disabled = true;
  $("dag-status-pill").textContent = "STREAMING";
  $("dag-status-pill").className = "badge badge-warn";

  const body = {
    user_id: userId(),
    url: $("job-url").value.trim(),
    raw_html_override: $("job-html").value.trim() || null,
    user_api_key: userApiKey(),
  };

  try {
    const res = await fetch(`${apiBase()}/runs/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let eventName = "message";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";

      for (const line of lines) {
        if (line.startsWith("event:")) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          const payload = JSON.parse(line.slice(5).trim());
          if (eventName === "progress") appendSseEvent(payload);
          else if (eventName === "checkpoint") renderCheckpoint(payload);
          else if (eventName === "error") {
            $("hitl-result").textContent = `Error: ${payload.message}`;
          }
        }
      }
    }
  } catch (err) {
    $("hitl-result").textContent = `Stream error: ${err.message}`;
  } finally {
    $("run-dag-btn").disabled = false;
  }
}

function appendChat(logId, role, text) {
  const log = $(logId);
  const div = document.createElement("div");
  div.className = `chat-msg ${role}`;
  div.textContent = text;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

async function sendResumeRefine() {
  const cp = state.checkpoint;
  const msg = $("resume-chat-input").value.trim();
  if (!cp || !msg) return;
  $("resume-chat-input").value = "";
  appendChat("resume-chat-log", "user", msg);

  const res = await fetch(`${apiBase()}/jobs/${encodeURIComponent(cp.job_id)}/resume/refine`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: userId(), message: msg, user_api_key: userApiKey() }),
  });
  const data = await res.json();
  appendChat("resume-chat-log", "assistant", data.reply || JSON.stringify(data));
  if (data.artifact) {
    state.resumeVersion = data.current_version;
    renderResumeArtifact(data.artifact);
    updateHitlBar();
    refreshVersionSelectors();
  }
}

async function sendEmailRefine() {
  const cp = state.checkpoint;
  const msg = $("email-chat-input").value.trim();
  if (!cp || !msg) return;
  $("email-chat-input").value = "";
  appendChat("email-chat-log", "user", msg);

  const res = await fetch(
    `${apiBase()}/jobs/${encodeURIComponent(cp.job_id)}/email/${encodeURIComponent(cp.selected_contact_id)}/refine`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_id: userId(), message: msg, user_api_key: userApiKey() }),
    },
  );
  const data = await res.json();
  appendChat("email-chat-log", "assistant", data.reply || JSON.stringify(data));
  if (data.draft) {
    state.emailVersion = data.current_version;
    renderEmailDraft(data.draft);
    updateHitlBar();
    refreshVersionSelectors();
  }
}

async function approveHitl() {
  const cp = state.checkpoint;
  if (!cp) return;
  $("hitl-result").textContent = "Requesting server-signed approval challenge...";

  const challengeRes = await fetch(
    `${apiBase()}/runs/${encodeURIComponent(cp.thread_id)}/approval-challenge`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        contact_id: cp.selected_contact_id,
        resume_version: state.resumeVersion,
        email_version: state.emailVersion,
      }),
    },
  );
  if (!challengeRes.ok) {
    $("hitl-result").textContent = "Failed to obtain approval challenge.";
    return;
  }
  const signedPayload = await challengeRes.json();

  const approveRes = await fetch(`${apiBase()}/approve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(signedPayload),
  });
  const result = await approveRes.json();
  if (approveRes.ok) {
    $("dag-status-pill").textContent = result.status;
    $("dag-status-pill").className = "badge badge-ok";
    $("hitl-result").textContent =
      `APPROVED (${result.event.event_id}) · already_approved=${result.already_approved}`;
  } else {
    $("hitl-result").textContent = `Rejected (${approveRes.status}): ${result.detail?.message || "Error"}`;
  }
}

// Tabs wiring
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

$("run-dag-btn").addEventListener("click", runDagStream);
$("resume-chat-send").addEventListener("click", sendResumeRefine);
$("email-chat-send").addEventListener("click", sendEmailRefine);
$("approve-btn").addEventListener("click", approveHitl);
$("api-base").addEventListener("change", checkHealth);

$("resume-revert-btn").addEventListener("click", async () => {
  const cp = state.checkpoint;
  const v = Number($("resume-version-select").value);
  if (!cp || !v) return;
  const res = await fetch(`${apiBase()}/jobs/${encodeURIComponent(cp.job_id)}/resume/revert`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: userId(), version: v }),
  });
  const data = await res.json();
  if (data.artifact) {
    state.resumeVersion = data.current_version;
    renderResumeArtifact(data.artifact);
    updateHitlBar();
  }
});

$("email-revert-btn").addEventListener("click", async () => {
  const cp = state.checkpoint;
  const v = Number($("email-version-select").value);
  if (!cp || !v) return;
  const res = await fetch(
    `${apiBase()}/jobs/${encodeURIComponent(cp.job_id)}/email/${encodeURIComponent(cp.selected_contact_id)}/revert`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_id: userId(), version: v }),
    },
  );
  const data = await res.json();
  if (data.draft) {
    state.emailVersion = data.current_version;
    renderEmailDraft(data.draft);
    updateHitlBar();
  }
});

checkHealth();
