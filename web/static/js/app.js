let currentProject = null;
let currentSettings = {};
let productionPollingTimer = null;
let etaCountdownTimer = null;
let liveEtaSeconds = null;
let liveElapsedSeconds = 0;
let liveIsPaused = false;
let lastKnownStoryboardCount = 0;
let lastPreviewTimestamp = null;
let latestQuotaData = null;
let quotaResetSeconds = 0;
let quotaCountdownTimer = null;
let promptQueueItems = [];
let queuePaused = false;
let draggedQueueId = null;
let lastActiveQueueProjectId = null;

// Initialize on page load
document.addEventListener("DOMContentLoaded", () => {
  loadProjectsList();
  checkBrowserSessions();
  refreshGeminiQuota();
  loadPromptQueue();
  setInterval(loadPromptQueue, 4000);
});

async function refreshGeminiQuota() {
  try {
    const res = await fetch("/api/gemini/quota");
    if (!res.ok) return;
    const q = await res.json();
    renderGeminiQuota(q);
  } catch (err) {
    console.warn("Quota fetch error:", err);
  }
}

async function syncGeminiQuotaFromWindow() {
  showUiToast("🔄 Checking open Gemini window for limit/reset notice…", "info", 2500);
  try {
    const res = await fetch("/api/gemini/quota/sync", { method: "POST" });
    const data = await res.json();
    if (data.quota) renderGeminiQuota(data.quota);
    if (data.limit_detected) {
      showUiToast(`⛔ Limit synced from Gemini: ${data.message}`, "warning", 6500);
      return;
    }
    // If Gemini showed a limit in another window/profile, allow 1-click mark as 0 left
    const markRes = await fetch("/api/gemini/quota/mark-limit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: "Gemini window reported waiting for limit reset." })
    });
    const markData = await markRes.json();
    if (markData.quota) renderGeminiQuota(markData.quota);
    showUiToast("⛔ Marked Gemini quota as 0 left with 24h reset countdown.", "warning", 5500);
  } catch (err) {
    showUiToast(`Quota sync error: ${err.message || err}`, "error");
  }
}

function ensureQuotaTicker() {
  if (quotaCountdownTimer) return;
  quotaCountdownTimer = setInterval(() => {
    if (!latestQuotaData) return;
    if (quotaResetSeconds > 0) {
      quotaResetSeconds -= 1;
      updateQuotaCountdownText();
      if (quotaResetSeconds === 0) {
        refreshGeminiQuota();
      }
    }
  }, 1000);
}

function updateQuotaCountdownText() {
  if (!latestQuotaData) return;
  const rem = latestQuotaData.estimated_remaining ?? "--";
  const used = latestQuotaData.used_last_24h ?? 0;
  const limit = latestQuotaData.daily_limit ?? 10;
  const hit = Boolean(latestQuotaData.limit_hit_recently);
  const resetStr = quotaResetSeconds > 0 ? formatDuration(quotaResetSeconds) : "Ready";

  const pill = document.getElementById("headerQuotaPill");
  if (pill) {
    const baseText = hit
      ? `🎞️ Quota: Limit Hit (${used}/${limit})`
      : `🎞️ Quota: ~${rem} left (${used}/${limit})`;
    pill.innerText = quotaResetSeconds > 0 ? `${baseText} • Reset ${resetStr}` : baseText;
  }

  const resetEl = document.getElementById("liveQuotaReset");
  if (resetEl) {
    resetEl.innerText = quotaResetSeconds > 0 ? `Reset in ${resetStr}` : "Full quota window ready";
  }
}

function renderGeminiQuota(q) {
  if (!q) return;
  latestQuotaData = q;
  quotaResetSeconds = Number(q.reset_in_seconds ?? q.next_slot_in_seconds ?? 0) || 0;

  const rem = q.estimated_remaining ?? "--";
  const used = q.used_last_24h ?? 0;
  const limit = q.daily_limit ?? 10;
  const hit = Boolean(q.limit_hit_recently);

  const pill = document.getElementById("headerQuotaPill");
  if (pill) {
    pill.style.borderColor = hit || rem === 0 ? "var(--danger)" : (rem <= 2 ? "var(--warning)" : "var(--success)");
    pill.style.color = hit || rem === 0 ? "#fca5a5" : (rem <= 2 ? "#fcd34d" : "#6ee7b7");
    const resetMsg = quotaResetSeconds > 0 ? ` Next slot resets in ${formatDuration(quotaResetSeconds)}.` : "";
    pill.title = `${q.source_note || ""}${resetMsg} Click to edit daily limit.`;
  }

  const chip = document.getElementById("liveQuotaChip");
  if (chip) {
    chip.innerText = hit ? `Limit Hit (${used}/${limit})` : `~${rem} left (${used}/${limit})`;
    chip.style.color = hit || rem === 0 ? "var(--danger)" : (rem <= 2 ? "var(--warning)" : "var(--success)");
  }

  updateQuotaCountdownText();
  ensureQuotaTicker();
}

// Tab navigation
function switchTab(tabId) {
  document.querySelectorAll(".tab-pane").forEach(p => p.classList.remove("active"));
  document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
  
  const pane = document.getElementById(tabId);
  if (pane) pane.classList.add("active");
  
  const activeBtn = Array.from(document.querySelectorAll(".tab-btn")).find(b => b.getAttribute("onclick").includes(tabId));
  if (activeBtn) activeBtn.classList.add("active");
}

// Modal handling
function openModal(id) {
  document.getElementById(id).classList.add("open");
  if (id === "settingsModal") loadSettings();
}

async function loadSettings() {
  try {
    const res = await fetch("/api/settings");
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    currentSettings = data;
    document.getElementById("settingOpenAIKey").value = data.openai_api_key || "";
    document.getElementById("settingSearchKey").value = data.search_provider_api_key || "";
    document.getElementById("settingOutputFolder").value = data.output_folder || "";
    const quotaLimitEl = document.getElementById("settingGeminiDailyLimit");
    if (quotaLimitEl) quotaLimitEl.value = data.gemini_daily_video_limit || 10;
  } catch (err) {
    alert(`Could not load settings: ${err.message || err}`);
  }
}

async function saveSettings() {
  const updated = {
    ...currentSettings,
    openai_api_key: document.getElementById("settingOpenAIKey").value.trim(),
    search_provider_api_key: document.getElementById("settingSearchKey").value.trim(),
    output_folder: document.getElementById("settingOutputFolder").value.trim(),
    gemini_daily_video_limit: Math.max(1, parseInt(document.getElementById("settingGeminiDailyLimit")?.value || "10", 10) || 10)
  };
  try {
    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updated)
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    currentSettings = data;
    closeModal("settingsModal");
    refreshGeminiQuota();
    alert("Settings saved.");
  } catch (err) {
    alert(`Could not save settings: ${err.message || err}`);
  }
}

function closeModal(id) {
  document.getElementById(id).classList.remove("open");
}

// Check Browser connection status
async function checkBrowserSessions() {
  try {
    const res = await fetch("/api/browser/status");
    const data = await res.json();
    if (data.chatgpt) {
      document.getElementById("chatgptProfilePath").innerText = data.chatgpt.profile_path;
    }
    if (data.gemini) {
      document.getElementById("geminiProfilePath").innerText = data.gemini.profile_path;
    }
  } catch (err) {
    console.error("Error checking browser sessions", err);
  }
}

async function launchLogin(target) {
  try {
    const res = await fetch("/api/browser/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target })
    });
    const data = await res.json();
    alert(data.message || `Launched login window for ${target}`);
  } catch (err) {
    alert("Failed to launch login session: " + err);
  }
}

// Fetch Projects List
async function loadProjectsList() {
  try {
    const res = await fetch("/api/projects");
    const projects = await res.json();
    
    document.getElementById("statTotalProjects").innerText = projects.length;
    
    const container = document.getElementById("projectsList");
    container.innerHTML = "";
    
    if (projects.length === 0) {
      container.innerHTML = "<p class='text-muted'>No projects created yet. Enter a topic above to begin!</p>";
      return;
    }

    let approvedAssetsCount = 0;
    let pendingApprovalsCount = 0;

    projects.forEach(p => {
      const card = document.createElement("div");
      card.className = "project-item-card";
      card.onclick = () => loadProjectDetails(p.id);
      const vidCount = p.video_count || 0;
      const totalSc = (p.storyboard || []).length;
      const statusPill = p.has_final_video
        ? `<span class="badge-green" style="font-size:0.7rem; padding:2px 6px;">✅ Final Video Ready</span>`
        : (vidCount > 0
          ? `<span class="badge-yellow" style="font-size:0.7rem; padding:2px 6px;">🎬 ${vidCount}/${totalSc || '?'} clips</span>`
          : `<span style="font-size:0.7rem; color:var(--text-muted);">No clips yet</span>`);

      card.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:start; gap:8px;">
          <h4 style="font-size:1rem; margin-bottom:0.4rem;">${escapeHtml(p.title)}</h4>
          <div style="display:flex; align-items:center; gap:6px;">
            <span class="badge-green" style="font-size:0.7rem; padding:2px 6px;">${p.language}</span>
            <button class="btn btn-outline btn-sm" style="padding:1px 6px; font-size:0.7rem;" title="Delete project folder" onclick="deleteProjectById('${p.id}', event)">🗑️</button>
          </div>
        </div>
        <p style="font-size:0.8rem; color:var(--text-muted); margin-bottom:0.65rem;">${escapeHtml(p.idea.substring(0, 90))}...</p>
        <div style="font-size:0.75rem; color:var(--text-muted); display:flex; justify-content:space-between; align-items:center;">
          <span>⏱️ ${p.duration} • 📐 ${p.aspect_ratio}</span>
          ${statusPill}
        </div>
      `;
      container.appendChild(card);

      if (p.assets) {
        approvedAssetsCount += p.assets.filter(a => a.approved).length;
        pendingApprovalsCount += p.assets.filter(a => !a.approved).length;
      }
    });

    document.getElementById("statApprovedAssets").innerText = approvedAssetsCount;
    document.getElementById("statPendingApprovals").innerText = pendingApprovalsCount;

    // Load first project if none loaded
    if (!currentProject && projects.length > 0) {
      loadProjectDetails(projects[0].id);
    }
  } catch (err) {
    console.error("Failed loading projects list", err);
  }
}

// Load a specific project into the workspace
async function loadProjectDetails(projectId) {
  try {
    const res = await fetch(`/api/projects/${projectId}`);
    const data = await res.json();
    currentProject = data;
    lastKnownStoryboardCount = (data.storyboard || []).length;
    lastPreviewTimestamp = null;
    renderProjectWorkspace(data);
    renderLiveProductionCard(data);
    // Always fetch fresh production snapshot (scenes_progress + live Gemini screenshot)
    try {
      const snapRes = await fetch(`/api/projects/${encodeURIComponent(projectId)}/production-status`);
      if (snapRes.ok) {
        const snap = await snapRes.json();
        currentProject.production = snap.production || currentProject.production;
        renderLiveProductionCard(currentProject, snap.scenes_progress || []);
      }
    } catch (e) {
      console.warn("Initial snapshot load:", e);
    }
    if (["queued", "researching", "generating", "waiting_for_login", "assembling", "voiceover", "muxing", "finalizing"].includes(data.production?.status)) {
      startProductionPolling(data.id);
    }
  } catch (err) {
    console.error("Error loading project:", err);
  }
}

// Render active project data across all tabs
function renderProjectWorkspace(proj) {
  document.getElementById("currentProjectTitle").innerText = proj.title;
  document.getElementById("currentProjectId").innerText = `ID: ${proj.id} | Folder: Documentary_Projects/${proj.id}`;
  const productionEl = document.getElementById("productionStatusMessage");
  if (productionEl) productionEl.innerText = proj.production?.message || "Full production starts automatically after project generation.";
  const completedCount = (proj.generation_jobs || []).filter(j => (j.status || "").includes("Completed")).length;
  const statScenesEl = document.getElementById("statCompletedScenes");
  if (statScenesEl) statScenesEl.innerText = completedCount;

  // Update Checkpoints Bar
  updateCheckpointsUI(proj.checkpoints);

  // Tab 1: Research
  document.getElementById("researchSummaryText").value = proj.research?.summary || "";
  renderSources(proj.research?.sources || []);

  // Tab 2: Script
  document.getElementById("hindiScriptText").value = proj.script?.hindi_script || "";
  document.getElementById("englishScriptText").value = proj.script?.english_script || "";

  // Tab 3: Archival Assets
  renderAssets(proj.assets || []);

  // Tab 4: Storyboard
  renderStoryboard(proj.storyboard || []);

  // Tab 5: Subtitles
  document.getElementById("subtitlesSrtText").value = proj.subtitles_srt || "";

  // Tab 6: Generation Jobs & Language Selectors
  const supportedLangs = ["English", "Hindi", "Arabic", "Hinglish"];
  const voSelect = document.getElementById("voiceoverLanguageSelect");
  const subSelect = document.getElementById("subtitleLanguageSelect");
  const defaultLang = supportedLangs.includes(proj.language) ? proj.language : "Hindi";
  if (voSelect) voSelect.value = supportedLangs.includes(proj.selected_voiceover_language) ? proj.selected_voiceover_language : defaultLang;
  if (subSelect) subSelect.value = supportedLangs.includes(proj.selected_subtitle_language) ? proj.selected_subtitle_language : defaultLang;
  renderJobs(proj.generation_jobs || []);

  // Tab 7: Facebook Package
  if (proj.facebook_package) {
    document.getElementById("fbTitle").value = proj.facebook_package.title || "";
    const seoDescEl = document.getElementById("fbSeoDescription");
    if (seoDescEl) seoDescEl.value = proj.facebook_package.seo_description || proj.facebook_package.caption || "";
    const seoKwEl = document.getElementById("fbSeoKeywords");
    if (seoKwEl) seoKwEl.value = proj.facebook_package.seo_keywords || "";
    document.getElementById("fbCaption").value = proj.facebook_package.caption || "";
    document.getElementById("fbHashtags").value = proj.facebook_package.hashtags || "";
    document.getElementById("fbPinnedComment").value = proj.facebook_package.pinned_comment || "";
    document.getElementById("fbThumbnailText").value = proj.facebook_package.thumbnail_text || "";
    document.getElementById("fbThumbnailPrompt").value = proj.facebook_package.thumbnail_prompt || "";
  }

  // Tab 8: Logs
  renderLogs(proj.logs || []);
}

function updateCheckpointsUI(cps) {
  if (!cps) return;
  const setStep = (id, approved) => {
    const el = document.getElementById(id);
    if (!el) return;
    if (approved) {
      el.className = "checkpoint-step completed";
      el.innerHTML = `<span class="step-circle">✓</span> ${el.innerText.replace(/[0-9✓]/, '').trim()}`;
    } else {
      el.className = "checkpoint-step active";
    }
  };
  setStep("cp1", cps.checkpoint_1_research_approved);
  setStep("cp2", cps.checkpoint_2_script_approved);
  setStep("cp3", cps.checkpoint_3_assets_approved);
  setStep("cp4", cps.checkpoint_4_storyboard_approved);
  setStep("cp5", cps.checkpoint_5_generation_approved);

  // Compute Current Stage Index & Progress Bar
  let currentStage = 1;
  let stageName = "Stage 1 of 5: Topic Research & Fact Verification";
  let stageDesc = "The AI is drafting research and source references for human review.";
  let percentage = 20;

  if (cps.checkpoint_5_generation_approved) {
    currentStage = 5;
    percentage = 100;
    stageName = "Stage 5 of 5: Completed & Final Packaging";
    stageDesc = "All scenes have been generated, watermarks cropped, and video publishing packages are finalized.";
  } else if (cps.checkpoint_4_storyboard_approved) {
    currentStage = 5;
    percentage = 85;
    stageName = "Stage 5 of 5: Video Generation & Watermark Cropping";
    stageDesc = "Generating scenes on Gemini, auto-cropping watermarks, and producing clean final footage.";
  } else if (cps.checkpoint_3_assets_approved) {
    currentStage = 4;
    percentage = 65;
    stageName = "Stage 4 of 5: Storyboard & Gemini Prompts";
    stageDesc = "Reviewing visual directions, camera movements, and Gemini production-ready scene prompts.";
  } else if (cps.checkpoint_2_script_approved) {
    currentStage = 3;
    percentage = 45;
    stageName = "Stage 3 of 5: Archival Footage & Copyright Verification";
    stageDesc = "Verifying licensing (GREEN/YELLOW/RED) on historical photographs, newsreels, and public archives.";
  } else if (cps.checkpoint_1_research_approved) {
    currentStage = 2;
    percentage = 30;
    stageName = "Stage 2 of 5: Documentary Scriptwriting";
    stageDesc = "Crafting conversational Hindi narration, storytelling hooks, and scene pacing.";
  }

  // Update Progress Banner DOM
  const titleEl = document.getElementById("currentStageName");
  const descEl = document.getElementById("currentStageDesc");
  const fillEl = document.getElementById("stageProgressFill");
  const percentEl = document.getElementById("stagePercentage");

  if (titleEl) titleEl.innerText = stageName;
  if (descEl) descEl.innerText = stageDesc;
  if (fillEl) fillEl.style.width = `${percentage}%`;
  if (percentEl) percentEl.innerText = `${percentage}%`;

  // Update Stepper Nodes
  for (let i = 1; i <= 5; i++) {
    const node = document.getElementById(`stepNode${i}`);
    if (node) {
      node.classList.remove("active", "completed");
      if (i < currentStage || (i === 5 && percentage === 100)) {
        node.classList.add("completed");
      } else if (i === currentStage) {
        node.classList.add("active");
      }
    }
  }
}

function renderSources(sources) {
  const container = document.getElementById("sourcesContainer");
  container.innerHTML = "";
  if (sources.length === 0) {
    container.innerHTML = "<p class='text-muted'>No external sources linked yet.</p>";
    return;
  }
  sources.forEach(s => {
    const item = document.createElement("div");
    item.className = "source-item";
    item.innerHTML = `
      <h5>${escapeHtml(s.title || s.fact || 'Historical Record')}</h5>
      <a href="${s.source_url || s.url || '#'}" target="_blank" class="source-url">🔗 ${s.source_url || s.url || 'Archival Reference'}</a>
      <div style="font-size:0.75rem; color:var(--text-muted); margin-top:4px;">Status: <span class="badge-green">${s.verification_status || 'Verified Record'}</span></div>
    `;
    container.appendChild(item);
  });
}

function renderAssets(assets) {
  const container = document.getElementById("assetsGrid");
  container.innerHTML = "";
  if (assets.length === 0) {
    container.innerHTML = "<p class='text-muted'>No verified archival asset records are available.</p>";
    return;
  }
  assets.forEach((a, idx) => {
    const card = document.createElement("div");
    card.className = "asset-card";
    const badgeClass = a.license_type === "GREEN" ? "badge-green" : a.license_type === "YELLOW" ? "badge-yellow" : "badge-red";
    
    card.innerHTML = `
      <div>
        <span class="asset-badge ${badgeClass}">${a.license_type}: ${escapeHtml(a.license)}</span>
        <div class="asset-title">${escapeHtml(a.title)}</div>
        <div class="asset-details">
          <div><strong>Origin/Date:</strong> ${escapeHtml(a.date || 'Historic')}</div>
          <div><strong>Creator/Archive:</strong> ${escapeHtml(a.creator || 'Archive')}</div>
          <div><strong>Attribution:</strong> ${a.attribution_required ? 'Required' : 'Not mandatory'}</div>
          <div><strong>Commercial Use:</strong> ${a.commercial_use_permitted ? 'Permitted' : 'Flagged / Needs Clearance'}</div>
          ${a.personality_rights_flag ? '<div style="color:var(--warning)">⚠️ Recognizable persons: Personality rights check recommended</div>' : ''}
          <div style="margin-top:6px;"><a href="${a.source_url}" target="_blank" class="source-url">🔗 View Original Archival Record</a></div>
        </div>
      </div>
      <div style="display:flex; justify-content:space-between; align-items:center; margin-top:1rem; border-top:1px solid var(--border-color); padding-top:0.75rem;">
        <span style="font-size:0.8rem; font-weight:600; color:${a.approved ? 'var(--success)' : 'var(--text-muted)'};">
          ${a.approved ? '✓ Approved for Video' : 'Pending Human Approval'}
        </span>
        <button class="btn ${a.approved ? 'btn-outline' : 'btn-success'} btn-sm" onclick="toggleAssetApproval(${idx})">
          ${a.approved ? 'Revoke Approval' : 'Approve Asset'}
        </button>
      </div>
    `;
    container.appendChild(card);
  });
}

function renderStoryboard(storyboard) {
  const container = document.getElementById("storyboardScenesContainer");
  container.innerHTML = "";
  if (storyboard.length === 0) {
    container.innerHTML = "<p class='text-muted'>No storyboard scenes generated yet.</p>";
    return;
  }
  storyboard.forEach((scene, idx) => {
    const card = document.createElement("div");
    card.className = "scene-card";
    card.innerHTML = `
      <div class="scene-header">
        <span>Scene ${scene.scene_number}: ${escapeHtml(scene.on_screen_text || '')}</span>
        <span class="text-mono">${scene.start_time} - ${scene.end_time}</span>
      </div>
      <label style="font-size:0.85rem;"><strong>Narration:</strong></label>
      <textarea class="form-textarea storyboard-narration" data-scene-index="${idx}" rows="3">${escapeHtml(scene.narration)}</textarea>
      <div style="font-size:0.85rem; color:var(--text-muted);"><strong>Visual Direction:</strong> ${escapeHtml(scene.visual_description)}</div>
      <div style="font-size:0.85rem; color:var(--text-muted); margin-top:4px;"><strong>Camera Movement:</strong> ${escapeHtml(scene.camera_movement || 'Cinematic tracking')}</div>
      <div style="font-size:0.85rem; color:var(--text-muted); margin-top:4px;"><strong>Audio Cues:</strong> 🎵 ${escapeHtml(scene.background_music || '')} | 🔊 ${escapeHtml(scene.sound_effects || '')}</div>
      <div class="scene-prompt-box">
        <label style="font-size:0.75rem; font-weight:bold; color:var(--primary); text-transform:uppercase;">Gemini Video Production Prompt:</label>
        <textarea class="form-textarea text-mono storyboard-prompt" data-scene-index="${idx}" rows="4">${escapeHtml(scene.gemini_prompt)}</textarea>
      </div>
    `;
    container.appendChild(card);
  });
}

function renderJobs(jobs) {
  const container = document.getElementById("jobsListContainer");
  container.innerHTML = "";
  if (jobs.length === 0) {
    container.innerHTML = "<p class='text-muted'>Generation queue empty. Approve storyboard to queue scenes.</p>";
    return;
  }
  
  let tableHtml = `
    <table style="width:100%; border-collapse:collapse; font-size:0.85rem;">
      <thead>
        <tr style="border-bottom:1px solid var(--border-color); text-align:left; color:var(--text-muted);">
          <th style="padding:8px;">Scene</th>
          <th style="padding:8px; min-width:200px;">Status</th>
          <th style="padding:8px;">Prompt Preview</th>
          <th style="padding:8px;">Actions</th>
        </tr>
      </thead>
      <tbody>
  `;
  
  jobs.forEach(j => {
    let statusColor = "var(--text-muted)";
    if (j.status === "Approved") statusColor = "var(--warning)";
    if (j.status.includes("Generat") || j.status.includes("generat")) statusColor = "var(--primary)";
    if (j.status.includes("Completed")) statusColor = "var(--success)";
    if (j.status === "Failed") statusColor = "var(--danger)";
    
    tableHtml += `
      <tr style="border-bottom:1px solid var(--border-color);" id="job-row-scene-${j.scene_number}">
        <td style="padding:8px; font-weight:bold;">Scene ${j.scene_number}</td>
        <td style="padding:8px;" id="job-status-scene-${j.scene_number}">
          <span style="color:${statusColor}; font-weight:600;">● ${j.status}</span>
        </td>
        <td style="padding:8px; max-width:300px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(j.prompt)}</td>
        <td style="padding:8px;">
          <div style="display:flex; gap:5px; flex-wrap:wrap;">
            <button class="btn btn-primary btn-sm" onclick="sendSceneToGeminiApp(${j.scene_number})" title="Auto-inject prompt into Gemini via Playwright">🤖 Auto-Generate</button>
            <button class="btn btn-outline btn-sm" onclick="autoImportDownloadedVideo(${j.scene_number})" title="Import manually downloaded video from Downloads folder">📥 Import</button>
            <button class="btn btn-outline btn-sm" onclick="cropSceneWatermark(${j.scene_number})" title="Crop bottom watermark & delete watermarked file">✂️ Crop</button>
          </div>
        </td>
      </tr>
    `;
  });
  
  tableHtml += `</tbody></table>`;
  container.innerHTML = tableHtml;
}

function renderLogs(logs) {
  const consoleEl = document.getElementById("logsContainer");
  consoleEl.innerHTML = logs.map(l => `<div><span style="color:var(--text-muted);">${l.timestamp}</span>: ${escapeHtml(l.message)}</div>`).join("");
  consoleEl.scrollTop = consoleEl.scrollHeight;
}

// ── Generation Status Polling ─────────────────────────────────────────────
let _pollingTimers = {};  // { "proj_scene_N": intervalId }

function startPollingScene(projectId, sceneNumber) {
  const key = `${projectId}_scene_${sceneNumber}`;
  if (_pollingTimers[key]) return;  // already polling

  console.log(`[poll] Starting status poll for scene ${sceneNumber}`);
  _pollingTimers[key] = setInterval(async () => {
    try {
      const res = await fetch(`/api/projects/${projectId}/scene/${sceneNumber}/generation-status`);
      const data = await res.json();
      const status = data.status || "";
      const msg = data.gemini_text ? `Gemini: ${data.gemini_text}` : (data.message || "");

      // Update the status cell in the jobs table
      updateSceneStatusInUI(sceneNumber, status, msg);

      if (status === "completed" || status === "completed_raw") {
        clearInterval(_pollingTimers[key]);
        delete _pollingTimers[key];
        loadProjectDetails(projectId);
      } else if (status === "error") {
        clearInterval(_pollingTimers[key]);
        delete _pollingTimers[key];
        loadProjectDetails(projectId);
      }
    } catch (err) {
      console.warn("[poll] Scene status check failed:", err);
    }
  }, 4000);  // poll every 4 seconds
}

function stopPollingScene(projectId, sceneNumber) {
  const key = `${projectId}_scene_${sceneNumber}`;
  if (_pollingTimers[key]) {
    clearInterval(_pollingTimers[key]);
    delete _pollingTimers[key];
  }
}

function formatDuration(totalSeconds) {
  if (totalSeconds === null || totalSeconds === undefined || Number.isNaN(totalSeconds)) return "--:--";
  const sec = Math.max(0, Math.round(totalSeconds));
  const hrs = Math.floor(sec / 3600);
  const mins = Math.floor((sec % 3600) / 60);
  const rem = sec % 60;
  if (hrs > 0) return `${hrs}h ${String(mins).padStart(2, "0")}m ${String(rem).padStart(2, "0")}s`;
  if (mins > 0) return `${mins}m ${String(rem).padStart(2, "0")}s`;
  return `${rem}s`;
}

function ensureEtaTicker() {
  if (etaCountdownTimer) return;
  etaCountdownTimer = setInterval(() => {
    if (!currentProject || liveIsPaused) return;
    const st = currentProject.production?.status;
    if (!["queued", "researching", "generating", "assembling", "voiceover", "muxing", "finalizing"].includes(st)) {
      return;
    }
    if (typeof liveEtaSeconds === "number" && liveEtaSeconds > 1) {
      liveEtaSeconds -= 1;
    }
    liveElapsedSeconds += 1;
    const etaEl = document.getElementById("liveEtaValue");
    const elapsedEl = document.getElementById("liveElapsedValue");
    if (etaEl && typeof liveEtaSeconds === "number") {
      etaEl.innerText = `~${formatDuration(liveEtaSeconds)}`;
    }
    if (elapsedEl) {
      elapsedEl.innerText = `Elapsed: ${formatDuration(liveElapsedSeconds)}`;
    }
  }, 1000);
}

function renderLiveProductionCard(proj, scenesProgress = null) {
  const card = document.getElementById("liveProductionCard");
  if (!card || !proj) return;
  const prod = proj.production || {};
  const status = prod.status || "idle";
  card.style.display = "block";

  const pill = document.getElementById("liveStatusPill");
  const headline = document.getElementById("liveProdHeadline");
  const detail = document.getElementById("liveProdDetail");
  const etaEl = document.getElementById("liveEtaValue");
  const elapsedEl = document.getElementById("liveElapsedValue");
  const curSceneEl = document.getElementById("liveCurrentScene");
  const compScenesEl = document.getElementById("liveCompletedScenes");
  const pctEl = document.getElementById("liveProgressPct");
  const fillEl = document.getElementById("liveProgressFill");
  const folderEl = document.getElementById("liveOutputFolder");
  const actionBox = document.getElementById("liveActionBox");
  const actionText = document.getElementById("liveActionText");
  const completeBox = document.getElementById("liveCompleteBox");
  const finalPathEl = document.getElementById("liveFinalVideoPath");

  const totalScenes = prod.total_scenes || (proj.storyboard || []).length || 0;
  const completedScenes = prod.completed_scenes || 0;
  const currentScene = prod.current_scene || prod.scene_number;
  const pct = prod.progress_percent ?? (status === "completed" ? 100 : 0);

  pill.className = "live-status-pill";
  liveIsPaused = false;

  if (status === "completed") {
    pill.classList.add("is-success");
    pill.innerText = "COMPLETED";
    headline.innerText = "Documentary Production Finished";
    liveEtaSeconds = 0;
  } else if (status === "waiting_for_login") {
    pill.classList.add("is-warning");
    pill.innerText = "PERMISSION / SIGN-IN NEEDED";
    headline.innerText = "Please Sign In to Google Gemini Once";
    liveIsPaused = true;
  } else if (status === "error") {
    pill.classList.add("is-danger");
    pill.innerText = "STOPPED";
    headline.innerText = "Pipeline Stopped — Action Needed";
    liveIsPaused = true;
  } else if (status === "researching" || status === "queued") {
    pill.innerText = "STAGE 1: RESEARCH & SCRIPT";
    headline.innerText = "Researching Topic & Planning Documentary Scenes…";
  } else if (status === "generating") {
    pill.innerText = currentScene ? `STAGE 2: SCENE ${currentScene} OF ${totalScenes}` : "STAGE 2: GENERATING SCENES";
    headline.innerText = currentScene
      ? `Generating Scene ${currentScene} of ${totalScenes}${prod.scene_title ? ` — ${prod.scene_title}` : ""}`
      : "Generating Video Scenes in Gemini…";
  } else if (["assembling", "voiceover", "muxing", "finalizing"].includes(status)) {
    pill.innerText = "STAGE 3: VOICEOVER, SUBTITLES & MERGE";
    headline.innerText = "Combining All Scenes + Burning Hindi Voiceover & Subtitles…";
  } else {
    pill.innerText = "READY";
    headline.innerText = proj.title || "Project Ready";
  }

  detail.innerText = prod.message || "Ready.";
  const gemLinkWrap = document.getElementById("liveGeminiLinkWrap");
  const gemLink = document.getElementById("liveGeminiLink");
  const gemTextEl = document.getElementById("liveGeminiText");
  if (gemLinkWrap && gemLink) {
    if (["generating", "researching", "waiting_for_login", "error"].includes(status)) {
      gemLinkWrap.style.display = "flex";
      gemLink.href = prod.gemini_url || "https://gemini.google.com/app";
      gemLink.style.display = prod.gemini_url ? "inline-flex" : "none";
      if (gemTextEl) {
        gemTextEl.innerText = prod.gemini_text ? `Gemini says: "${prod.gemini_text}"` : "";
      }
    } else {
      gemLinkWrap.style.display = "none";
    }
  }
  if (typeof prod.estimated_seconds_remaining === "number") {
    liveEtaSeconds = prod.estimated_seconds_remaining;
    etaEl.innerText = status === "completed" ? "Done!" : `~${formatDuration(liveEtaSeconds)}`;
  } else if (status === "waiting_for_login") {
    etaEl.innerText = "Paused";
  } else {
    etaEl.innerText = status === "completed" ? "Done!" : "--:--";
  }

  if (typeof prod.elapsed_seconds === "number") {
    liveElapsedSeconds = prod.elapsed_seconds;
  }
  elapsedEl.innerText = `Elapsed: ${formatDuration(liveElapsedSeconds)}`;

  curSceneEl.innerText = currentScene
    ? `Scene ${currentScene} / ${totalScenes || "?"}`
    : (status === "researching" ? "Planning…" : (["assembling", "voiceover", "muxing", "finalizing"].includes(status) ? "Final Merge" : (status === "completed" ? "All Done" : "—")));
  compScenesEl.innerText = `${completedScenes} / ${totalScenes}`;
  pctEl.innerText = `${pct}%`;
  fillEl.style.width = `${pct}%`;
  folderEl.innerText = prod.video_folder || `Documentary_Projects/${proj.id}/video`;

  if (status === "waiting_for_login" || status === "error") {
    actionBox.style.display = "flex";
    actionText.innerText = prod.message || "Please sign in or retry production.";
    document.getElementById("btnOpenGeminiChrome").style.display = "inline-flex";
    document.getElementById("btnResumeProd").style.display = status === "error" ? "inline-flex" : "none";
  } else {
    actionBox.style.display = "none";
  }

  if (status === "completed" && prod.final_video_path) {
    completeBox.style.display = "block";
    finalPathEl.innerText = prod.final_video_path;
    const seoBox = document.getElementById("liveSeoBox");
    const seoText = document.getElementById("liveSeoText");
    const seoVal = proj.facebook_package?.seo_description || proj.facebook_package?.caption || "";
    if (seoBox && seoText && seoVal) {
      seoBox.style.display = "block";
      seoText.innerText = seoVal;
    } else if (seoBox) {
      seoBox.style.display = "none";
    }
    const player = document.getElementById("liveFinalVideoPlayer");
    if (player && prod.final_video_filename) {
      const videoUrl = `/api/projects/${encodeURIComponent(proj.id)}/video/${encodeURIComponent(prod.final_video_filename)}`;
      if (player.getAttribute("src") !== videoUrl) {
        player.setAttribute("src", videoUrl);
      }
    }
  } else {
    completeBox.style.display = "none";
  }

  ensureEtaTicker();
  renderVisualScenePipeline(proj, scenesProgress);
}

function renderVisualScenePipeline(proj, scenesProgress) {
  const grid = document.getElementById("liveVisualGrid");
  const cardsEl = document.getElementById("liveSceneCardsContainer");
  const summaryEl = document.getElementById("liveScenesSummary");
  const imgEl = document.getElementById("liveGeminiPreviewImg");
  const placeholderEl = document.getElementById("livePreviewPlaceholder");
  const tsEl = document.getElementById("livePreviewTimestamp");
  if (!grid || !cardsEl) return;

  const prod = proj.production || {};
  const scenes = Array.isArray(scenesProgress) && scenesProgress.length > 0
    ? scenesProgress
    : (proj.storyboard || []).map((sc, idx) => ({
        scene_number: sc.scene_number || idx + 1,
        title: sc.on_screen_text || `Scene ${idx + 1}`,
        prompt_preview: (sc.gemini_prompt || "").slice(0, 140),
        dispatcher_step: "queued",
        task_status: "queued",
        has_video: false,
      }));

  const shouldShowGrid = scenes.length > 0 || prod.has_preview || ["researching", "generating", "waiting_for_login", "error"].includes(prod.status);
  grid.style.display = shouldShowGrid ? "grid" : "none";

  // Refresh live Gemini screenshot preview if updated
  if (prod.has_preview && prod.preview_ts && imgEl) {
    if (lastPreviewTimestamp !== prod.preview_ts) {
      lastPreviewTimestamp = prod.preview_ts;
      imgEl.src = `/api/projects/${encodeURIComponent(proj.id)}/gemini-preview?t=${prod.preview_ts}`;
    }
    imgEl.style.display = "block";
    if (placeholderEl) placeholderEl.style.display = "none";
    if (tsEl) {
      const dt = new Date(prod.preview_ts);
      tsEl.innerText = `Captured ${dt.toLocaleTimeString()}`;
    }
  } else if (imgEl) {
    imgEl.style.display = "none";
    if (placeholderEl) placeholderEl.style.display = "block";
    if (tsEl) tsEl.innerText = "Waiting for capture…";
  }

  if (summaryEl) {
    const doneCount = scenes.filter(s => s.has_video).length;
    summaryEl.innerText = scenes.length > 0 ? `${doneCount} of ${scenes.length} videos saved` : "Planning scenes via Gemini…";
  }

  if (scenes.length === 0) {
    cardsEl.innerHTML = `<div class="text-muted" style="font-size:0.84rem; padding:0.75rem;">Gemini is writing the documentary script and scene prompts now…</div>`;
    return;
  }

  const stepOrder = ["ready", "enabling_video", "typing_prompt", "sending", "prompt_sent", "generating", "downloading", "cropping", "completed"];
  const stepIdx = (s) => stepOrder.indexOf(s || "queued");

  cardsEl.innerHTML = scenes.map(s => {
    const idx = stepIdx(s.dispatcher_step);
    const isErr = s.task_status === "error" || s.dispatcher_step === "error";
    const isDone = Boolean(s.has_video) || s.task_status === "completed";
    const isActive = Boolean(s.is_active) || ["launching", "navigating", "ready", "enabling_video", "typing_prompt", "sending", "generating", "downloading", "processing"].includes(s.task_status);

    const cardCls = isDone ? "scene-pipe-card is-done" : (isErr ? "scene-pipe-card is-error" : (isActive ? "scene-pipe-card is-active" : "scene-pipe-card"));

    const s1Class = isDone || idx >= stepIdx("typing_prompt") ? "pipe-step done" : (isActive && idx < stepIdx("typing_prompt") ? "pipe-step active" : "pipe-step");
    const promptedOk = isDone || idx >= stepIdx("prompt_sent") || Boolean(s.prompted_at);
    const s2Class = promptedOk ? "pipe-step done" : (isActive && ["typing_prompt", "sending"].includes(s.dispatcher_step) ? "pipe-step active" : (isErr && !promptedOk ? "pipe-step error" : "pipe-step"));
    const s3Class = isDone || idx >= stepIdx("downloading") ? "pipe-step done" : (s.task_status === "generating" ? "pipe-step active" : (isErr && promptedOk ? "pipe-step error" : "pipe-step"));
    const s4Class = isDone ? "pipe-step done" : (["downloading", "cropping"].includes(s.dispatcher_step) ? "pipe-step active" : "pipe-step");

    const promptBadge = s.prompted_at ? `2. Prompted ✓ (${s.prompted_at})` : (s2Class.includes("active") ? "2. Prompting Gemini…" : "2. Prompt to Gemini");
    const renderBadge = isDone ? "3. Rendered ✓" : (s.task_status === "generating" ? `3. Rendering (${s.elapsed_seconds || 0}s)` : "3. Gemini Render");
    const saveBadge = isDone ? `4. Clean Video ✓ (${s.video_size_mb || 0} MB)` : (s4Class.includes("active") ? "4. Downloading & Cropping…" : "4. Save & Crop");

    const linkHtml = s.gemini_url ? `<a href="${s.gemini_url}" target="_blank" style="color:#a5b4fc; text-decoration:none;">🔗 Gemini Chat</a>` : "";
    const statusText = s.gemini_text || s.message || "";

    return `
      <div class="${cardCls}">
        <div class="scene-pipe-head">
          <span class="scene-pipe-title">Scene ${s.scene_number}: ${escapeHtml(s.title)}</span>
          ${linkHtml}
        </div>
        <div class="scene-pipe-steps">
          <span class="${s1Class}">1. Tools Ready</span>
          <span class="${s2Class}">${promptBadge}</span>
          <span class="${s3Class}">${renderBadge}</span>
          <span class="${s4Class}">${saveBadge}</span>
        </div>
        ${statusText ? `<div class="scene-pipe-meta"><span>${escapeHtml(statusText.slice(0, 140))}</span></div>` : ""}
      </div>
    `;
  }).join("");
}

function startProductionPolling(projectId) {
  if (productionPollingTimer) clearInterval(productionPollingTimer);
  const poll = async () => {
    try {
      const res = await fetch(`/api/projects/${encodeURIComponent(projectId)}/production-status`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
      const production = data.production || {};
      const newStoryboardCount = data.storyboard_count || 0;

      if (currentProject?.id === projectId) {
        currentProject.production = production;
        currentProject.generation_jobs = data.generation_jobs || currentProject.generation_jobs;

        // If planning just finished and populated storyboard, fetch full project so tabs sync cleanly
        if (newStoryboardCount > 0 && lastKnownStoryboardCount === 0) {
          lastKnownStoryboardCount = newStoryboardCount;
          const fullRes = await fetch(`/api/projects/${encodeURIComponent(projectId)}`);
          if (fullRes.ok) {
            currentProject = await fullRes.json();
            renderProjectWorkspace(currentProject);
          }
        }

        const statusEl = document.getElementById("productionStatusMessage");
        if (statusEl) statusEl.innerText = production.message || production.status || "";
        const completedCount = (currentProject.generation_jobs || []).filter(j => (j.status || "").includes("Completed")).length;
        const statScenesEl = document.getElementById("statCompletedScenes");
        if (statScenesEl) statScenesEl.innerText = completedCount;

        renderJobs(currentProject.generation_jobs || []);
        renderLiveProductionCard(currentProject, data.scenes_progress || []);
        if (data.gemini_quota) renderGeminiQuota(data.gemini_quota);
      }
      if (["completed", "error"].includes(production.status)) {
        clearInterval(productionPollingTimer);
        productionPollingTimer = null;
        if (currentProject?.id === projectId && production.status === "completed") {
          const fullRes = await fetch(`/api/projects/${encodeURIComponent(projectId)}`);
          if (fullRes.ok) {
            currentProject = await fullRes.json();
            renderProjectWorkspace(currentProject);
            renderLiveProductionCard(currentProject, data.scenes_progress || []);
          }
          loadProjectsList();
        }
      }
    } catch (err) {
      console.warn("Production status check failed:", err);
    }
  };
  poll();
  productionPollingTimer = setInterval(poll, 3000);
}

async function deleteProjectById(projectId, event) {
  if (event) event.stopPropagation();
  if (!confirm(`Delete project "${projectId}" and its folder?`)) return;
  try {
    const res = await fetch(`/api/projects/${encodeURIComponent(projectId)}`, { method: "DELETE" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Delete failed");
    if (currentProject?.id === projectId) {
      currentProject = null;
      const card = document.getElementById("liveProductionCard");
      if (card) card.style.display = "none";
    }
    loadProjectsList();
  } catch (err) {
    alert(`Could not delete project: ${err.message || err}`);
  }
}

async function openOutputFolder() {
  if (!currentProject) return;
  try {
    await fetch(`/api/projects/${encodeURIComponent(currentProject.id)}/open-output-folder`, { method: "POST" });
  } catch (err) {
    console.error("Failed opening folder:", err);
  }
}

async function openGeminiChromeWindow() {
  if (!currentProject) return;
  try {
    const res = await fetch(`/api/projects/${encodeURIComponent(currentProject.id)}/open-gemini-chrome`, { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not open Gemini Chrome window");
  } catch (err) {
    alert(`Could not open Chrome: ${err.message || err}`);
  }
}

function toggleVideoPreview() {
  const wrap = document.getElementById("liveVideoPreviewWrap");
  if (!wrap) return;
  wrap.style.display = wrap.style.display === "none" ? "block" : "none";
}

async function runFullProduction() {
  if (!currentProject) return;
  try {
    const res = await fetch(`/api/projects/${encodeURIComponent(currentProject.id)}/run-production`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force_retry: true })
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    startProductionPolling(currentProject.id);
  } catch (err) {
    alert(`Could not start full production: ${err.message || err}`);
  }
}

function updateSceneStatusInUI(sceneNumber, status, message) {
  // Target the specific status cell by its ID (set in renderJobs)
  const statusCell = document.getElementById(`job-status-scene-${sceneNumber}`);
  if (statusCell) {
    let color = "var(--primary)";
    if (status.includes("completed")) color = "var(--success)";
    if (status === "error") color = "var(--danger)";
    statusCell.innerHTML = `<span style="color:${color}; font-weight:600;">● ${status}: ${(message || "").substring(0, 80)}</span>`;
  }
}

// Auto-Import Downloaded Video from Gemini & Crop Watermark
async function autoImportDownloadedVideo(sceneNumber = 1) {
  if (!currentProject) return;
  // Try to get the right scene number from jobs if sceneNumber is 1
  if (sceneNumber === 1 && currentProject.generation_jobs) {
    const pendingJob = currentProject.generation_jobs.find(j => !j.status.includes("Completed"));
    if (pendingJob) sceneNumber = pendingJob.scene_number;
  }
  try {
    const res = await fetch(`/api/projects/${currentProject.id}/auto-import-scene/${sceneNumber}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ search_window_seconds: 600 })
    });
    const data = await res.json();
    if (data.success) {
      alert(`🎉 ${data.message}`);
      loadProjectDetails(currentProject.id);
    } else {
      alert("Download Note: " + data.error);
    }
  } catch (err) {
    alert("Auto-import error: " + err);
  }
}

// Generate Human-Paced Multilingual Neural Voiceover Narration
async function generateProjectVoiceover() {
  if (!currentProject) {
    showUiToast("Please select or generate a project first.", "warning");
    return;
  }
  const voLang = document.getElementById("voiceoverLanguageSelect")?.value || currentProject.language || "Hindi";
  setGenerationFeedback(`🎙️ Generating human-paced ${voLang} voiceover with natural pauses & word stress…`, "info");
  showUiToast(`🎙️ Generating ${voLang} voiceover…`, "info", 3500);
  try {
    const res = await fetch(`/api/projects/${currentProject.id}/generate-voiceover`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ voiceover_language: voLang })
    });
    const data = await res.json();
    if (data.success) {
      const msg = `🎙️ ${voLang} voiceover ready (${data.audio_filename || "voiceover.mp3"}, ${Math.round(data.duration || 0)}s)!`;
      setGenerationFeedback(msg, "success");
      showUiToast(msg, "success", 6000);
    } else {
      const msg = `Voiceover note: ${data.error || "Could not generate voiceover."}`;
      setGenerationFeedback(msg, "warning");
      showUiToast(msg, "warning", 6000);
    }
  } catch (err) {
    const msg = `Voiceover error: ${err.message || err}`;
    setGenerationFeedback(msg, "error");
    showUiToast(msg, "error", 6000);
  }
}

// Burn Voiceover and Synchronized Multilingual Subtitles onto Video
async function burnVoiceoverAndSubtitles() {
  if (!currentProject) {
    showUiToast("Please select or generate a project first.", "warning");
    return;
  }
  const voLang = document.getElementById("voiceoverLanguageSelect")?.value || currentProject.language || "Hindi";
  const subLang = document.getElementById("subtitleLanguageSelect")?.value || voLang;
  setGenerationFeedback(`✨ Burning ${voLang} voiceover and ${subLang} subtitles into final video…`, "info");
  showUiToast(`✨ Burning ${voLang} voiceover + ${subLang} subtitles…`, "info", 3500);
  try {
    const res = await fetch(`/api/projects/${currentProject.id}/burn-voice-subtitles`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        voiceover_language: voLang,
        subtitle_language: subLang
      })
    });
    const data = await res.json();
    if (data.success) {
      const archiveName = data.archive_filename || "final_documentary_with_audio.mp4";
      const msg = `✨ Done! Saved ${voLang} voiceover + ${subLang} subtitles to ${archiveName} (and final_documentary_with_audio.mp4).`;
      setGenerationFeedback(msg, "success");
      showUiToast(`✨ ${voLang} + ${subLang} video ready (${archiveName})!`, "success", 7000);
      loadProjectDetails(currentProject.id);
    } else {
      const msg = `Burn note: ${data.error || "Could not burn voiceover and subtitles."}`;
      setGenerationFeedback(msg, "warning");
      showUiToast(msg, "warning", 6500);
    }
  } catch (err) {
    const msg = `Burn error: ${err.message || err}`;
    setGenerationFeedback(msg, "error");
    showUiToast(msg, "error", 6500);
  }
}

// ── Automated Drag-and-Drop Prompt Queue ────────────────────────────────────
async function loadPromptQueue() {
  try {
    const res = await fetch("/api/queue");
    if (!res.ok) return;
    const data = await res.json();
    promptQueueItems = data.items || [];
    queuePaused = !!data.paused;
    renderPromptQueue();

    const runningItem = promptQueueItems.find(it => it.status === "running" && it.project_id);
    if (runningItem && runningItem.project_id !== lastActiveQueueProjectId) {
      lastActiveQueueProjectId = runningItem.project_id;
      loadProjectDetails(runningItem.project_id);
    }
  } catch (err) {
    console.warn("Queue fetch error:", err);
  }
}

function renderPromptQueue() {
  const listEl = document.getElementById("promptQueueList");
  const badgeEl = document.getElementById("queueSummaryBadge");
  const pauseBtn = document.getElementById("btnToggleQueuePause");
  if (!listEl) return;

  const remainingCount = promptQueueItems.filter(it => it.status === "queued" || it.status === "running").length;
  const doneCount = promptQueueItems.filter(it => it.status === "completed").length;
  if (badgeEl) {
    badgeEl.textContent = `${remainingCount} remaining · ${doneCount} completed`;
  }
  if (pauseBtn) {
    pauseBtn.textContent = queuePaused ? "▶ Resume Queue" : "⏸ Pause Queue";
  }

  if (!promptQueueItems.length) {
    listEl.innerHTML = `<div class="queue-empty-state">No prompts queued yet. Paste a prompt above, choose Dub &amp; Sub languages, and click <strong>ADD TO QUEUE</strong>.</div>`;
    return;
  }

  listEl.innerHTML = promptQueueItems.map((it, idx) => {
    const isQueued = it.status === "queued";
    const dragAttrs = isQueued
      ? `draggable="true" ondragstart="onQueueDragStart(event, '${it.id}')" ondragover="onQueueDragOver(event)" ondragleave="onQueueDragLeave(event)" ondrop="onQueueDrop(event, '${it.id}')" ondragend="onQueueDragEnd(event)"`
      : "";
    const openBtn = it.project_id
      ? `<button type="button" class="btn btn-outline btn-sm" onclick="loadProjectDetails('${it.project_id}')">Open</button>`
      : "";
    const removeBtn = it.status !== "running"
      ? `<button type="button" class="btn btn-outline btn-sm" onclick="removeQueueItem('${it.id}')" title="Remove from queue">✕</button>`
      : "";

    return `
      <div class="queue-item ${isQueued ? "is-draggable" : ""}" data-queue-id="${it.id}" ${dragAttrs}>
        <span class="queue-drag-handle" title="${isQueued ? "Drag to reorder" : "Locked while running"}">${isQueued ? "⋮⋮" : "•"}</span>
        <span class="queue-order-num">#${idx + 1}</span>
        <div class="queue-item-body">
          <div class="queue-item-prompt" title="${escapeHtml(it.prompt || "")}">${escapeHtml(it.prompt || "")}</div>
          <div class="queue-item-badges">
            <span class="queue-lang-chip">🎙️ Dub: ${escapeHtml(it.voiceover_language || "Hindi")}</span>
            <span class="queue-lang-chip">💬 Sub: ${escapeHtml(it.subtitle_language || "Hindi")}</span>
            <span class="queue-lang-chip">${escapeHtml(it.duration || "3-5 minutes")}</span>
            <span class="queue-lang-chip">${escapeHtml(it.aspect_ratio || "9:16")}</span>
            ${it.message ? `<span class="text-muted">${escapeHtml(it.message)}</span>` : ""}
          </div>
        </div>
        <span class="queue-status-pill ${escapeHtml(it.status || "queued")}">${escapeHtml(it.status || "queued")}</span>
        ${openBtn}
        ${removeBtn}
      </div>
    `;
  }).join("");
}

async function addPromptToQueue() {
  const ideaEl = document.getElementById("documentaryIdea");
  const prompt = (ideaEl?.value || "").trim();
  if (!prompt) {
    showUiToast("Please paste a documentary prompt first.", "warning");
    return;
  }
  const voLang = document.getElementById("docLanguage")?.value || "Hindi";
  const subLang = document.getElementById("docSubtitleLanguage")?.value || voLang;
  const duration = document.getElementById("docDuration")?.value || "3-5 minutes";
  const aspectRatio = document.getElementById("docAspectRatio")?.value || "9:16";
  const style = document.getElementById("docStyle")?.value || "Historical documentary";

  try {
    const res = await fetch("/api/queue/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt,
        voiceover_language: voLang,
        subtitle_language: subLang,
        duration,
        aspect_ratio: aspectRatio,
        style
      })
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showUiToast(data.error || "Could not add prompt to queue.", "error");
      return;
    }
    if (ideaEl) ideaEl.value = "";
    promptQueueItems = data.items || [];
    renderPromptQueue();
    showUiToast(`➕ Added to queue (Dub: ${voLang}, Sub: ${subLang}). Paste your next prompt anytime!`, "success", 4500);
    loadPromptQueue();
  } catch (err) {
    showUiToast(`Queue add error: ${err.message || err}`, "error");
  }
}

async function toggleQueuePause() {
  const endpoint = queuePaused ? "/api/queue/resume" : "/api/queue/pause";
  try {
    const res = await fetch(endpoint, { method: "POST" });
    const data = await res.json();
    if (data.success) {
      queuePaused = !!data.paused;
      promptQueueItems = data.items || promptQueueItems;
      renderPromptQueue();
      showUiToast(queuePaused ? "⏸ Prompt queue paused." : "▶ Prompt queue resumed.", "info");
    }
  } catch (err) {
    showUiToast(`Queue toggle error: ${err.message || err}`, "error");
  }
}

async function removeQueueItem(itemId) {
  try {
    const res = await fetch(`/api/queue/${encodeURIComponent(itemId)}`, { method: "DELETE" });
    const data = await res.json();
    if (data.success) {
      promptQueueItems = data.items || [];
      renderPromptQueue();
      showUiToast("Removed prompt from queue.", "info", 3000);
    } else {
      showUiToast(data.error || "Could not remove item.", "warning");
    }
  } catch (err) {
    showUiToast(`Remove error: ${err.message || err}`, "error");
  }
}

async function clearFinishedQueue() {
  try {
    const res = await fetch("/api/queue/clear-finished", { method: "POST" });
    const data = await res.json();
    if (data.success) {
      promptQueueItems = data.items || [];
      renderPromptQueue();
      showUiToast(`Cleared ${data.removed || 0} finished item(s).`, "info", 3000);
    }
  } catch (err) {
    showUiToast(`Clear error: ${err.message || err}`, "error");
  }
}

function onQueueDragStart(e, itemId) {
  draggedQueueId = itemId;
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/plain", itemId);
  e.currentTarget.classList.add("dragging");
}

function onQueueDragOver(e) {
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
  e.currentTarget.classList.add("drag-over");
}

function onQueueDragLeave(e) {
  e.currentTarget.classList.remove("drag-over");
}

async function onQueueDrop(e, targetId) {
  e.preventDefault();
  e.currentTarget.classList.remove("drag-over");
  if (!draggedQueueId || draggedQueueId === targetId) return;

  const fromIdx = promptQueueItems.findIndex(it => it.id === draggedQueueId);
  const toIdx = promptQueueItems.findIndex(it => it.id === targetId);
  if (fromIdx === -1 || toIdx === -1) return;
  if (promptQueueItems[fromIdx].status !== "queued" || promptQueueItems[toIdx].status !== "queued") return;

  const moved = promptQueueItems.splice(fromIdx, 1)[0];
  promptQueueItems.splice(toIdx, 0, moved);
  renderPromptQueue();

  try {
    const res = await fetch("/api/queue/reorder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ordered_ids: promptQueueItems.map(it => it.id) })
    });
    const data = await res.json();
    if (data.success && Array.isArray(data.items)) {
      promptQueueItems = data.items;
      renderPromptQueue();
      showUiToast("Queue order updated.", "success", 2500);
    }
  } catch (err) {
    showUiToast(`Reorder error: ${err.message || err}`, "error");
  }
}

function onQueueDragEnd(e) {
  draggedQueueId = null;
  document.querySelectorAll(".queue-item").forEach(el => {
    el.classList.remove("dragging", "drag-over");
  });
}

// Non-blocking UI feedback helpers (inline banner + toast)
function showUiToast(message, type = "info", durationMs = 5500) {
  const container = document.getElementById("uiToastContainer");
  if (!container) return;
  const toast = document.createElement("div");
  toast.className = `ui-toast ${type}`;
  const textSpan = document.createElement("span");
  textSpan.textContent = message;
  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "inline-feedback-close";
  closeBtn.setAttribute("aria-label", "Dismiss");
  closeBtn.textContent = "×";
  closeBtn.onclick = () => toast.remove();
  toast.appendChild(textSpan);
  toast.appendChild(closeBtn);
  container.appendChild(toast);
  if (durationMs > 0) {
    setTimeout(() => {
      if (toast.isConnected) toast.remove();
    }, durationMs);
  }
}

function setGenerationFeedback(message, type = "info") {
  const box = document.getElementById("generationActionFeedback");
  const textEl = document.getElementById("generationActionFeedbackText");
  if (!box || !textEl) return;
  box.className = `inline-action-feedback ${type}`;
  textEl.textContent = message;
  box.style.display = "flex";
}

function dismissGenerationFeedback() {
  const box = document.getElementById("generationActionFeedback");
  if (box) box.style.display = "none";
}

// Assemble All Scene Clips into Full Documentary
async function assembleFinalDocumentary() {
  if (!currentProject) {
    showUiToast("Please select or generate a project first.", "warning");
    return;
  }
  setGenerationFeedback("🎬 Merging all scene clips into final_documentary.mp4…", "info");
  showUiToast("🎬 Merging scene clips…", "info", 3000);
  try {
    const res = await fetch(`/api/projects/${currentProject.id}/assemble-final-video`, {
      method: "POST"
    });
    const data = await res.json();
    if (data.success) {
      const msg = `🎉 Documentary assembled! ${data.message} (Saved to Documentary_Projects/${currentProject.id}/video/final_documentary.mp4)`;
      setGenerationFeedback(msg, "success");
      showUiToast("🎉 Scenes merged into final_documentary.mp4!", "success", 6500);
      loadProjectDetails(currentProject.id);
    } else {
      const msg = `Assembly note: ${data.error || "Could not merge scenes."}`;
      setGenerationFeedback(msg, "warning");
      showUiToast(msg, "warning", 6500);
    }
  } catch (err) {
    const msg = `Error during video assembly: ${err.message || err}`;
    setGenerationFeedback(msg, "error");
    showUiToast(msg, "error", 6500);
  }
}

// Focus / Switch to external desktop app window
async function focusDesktopApp(target) {
  const targetUrl = (target === "chatgpt") ? "https://chatgpt.com/" : "https://gemini.google.com/app";
  const appWin = window.open(targetUrl, `_blank_${target}`);
  if (appWin) {
    appWin.focus();
  }

  try {
    const res = await fetch("/api/desktop-bridge/focus", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target })
    });
  } catch (err) {
    console.error(err);
  }
}

// Desktop App Launch & Automation Handlers
async function launchDesktopApp(target, promptText = "") {
  // 1. Immediately copy prompt into system clipboard in browser context
  if (promptText) {
    try {
      await navigator.clipboard.writeText(promptText);
    } catch (clipErr) {
      console.warn("Browser clipboard write:", clipErr);
    }
  }

  // 2. Open the desktop app or dedicated standalone window directly in user's session
  const targetUrl = (target === "chatgpt") ? "https://chatgpt.com/" : "https://gemini.google.com/app";
  const appWindow = window.open(targetUrl, `_blank_${target}`);
  if (appWindow) {
    appWindow.focus();
  }

  // 3. Notify backend bridge to perform any OS-level app activation
  try {
    const res = await fetch("/api/desktop-bridge/launch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target, prompt_text: promptText })
    });
    const data = await res.json();
    console.log("Desktop Bridge response:", data);
  } catch (err) {
    console.error("Desktop Bridge error:", err);
  }
}

async function sendProjectToChatGPTApp() {
  const idea = document.getElementById("documentaryIdea")?.value.trim() || currentProject?.idea || "Traditional Indian Farming documentary";
  const lang = document.getElementById("docLanguage")?.value || currentProject?.language || "Hindi";
  const dur = document.getElementById("docDuration")?.value || currentProject?.duration || "3-5 minutes";
  
  const formattedPrompt = `Please research and write an authoritative, engaging documentary production package for:
Topic: ${idea}
Language: ${lang}
Duration: ${dur}

Requirements:
1. Historical research & fact-checked sources with direct URLs.
2. Natural storytelling Hindi narration script.
3. 5 to 6 scenes with visual descriptions, camera movement, audio cues, and Gemini video generation prompts.
4. Synchronized SRT subtitles in Hindi Unicode.
5. Facebook caption, hashtags, and thumbnail text.

Please output the complete response now.`;

  await launchDesktopApp("chatgpt", formattedPrompt);
}

async function sendSceneToGeminiApp(sceneNumber) {
  if (!currentProject) {
    alert("No project loaded. Generate a project first.");
    return;
  }

  // Show immediate feedback in UI
  updateSceneStatusInUI(sceneNumber, "queued", "Sending to Gemini dispatcher…");

  try {
    const res = await fetch(`/api/projects/${currentProject.id}/send-scene-to-gemini`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scene_number: sceneNumber })
    });
    const data = await res.json();

    if (data.success) {
      updateSceneStatusInUI(sceneNumber, "launched", data.message || "Gemini window opened — submitting prompt…");
      // Start polling every 4s for live Gemini status & completion
      startPollingScene(currentProject.id, sceneNumber);
    } else {
      updateSceneStatusInUI(sceneNumber, "error", data.error || "Dispatch failed");
    }
  } catch (err) {
    alert("Gemini dispatch error: " + err);
  }
}

// Crop Watermark Action for Scene
async function cropSceneWatermark(sceneNumber, options = {}) {
  const { silent = false } = options;
  if (!currentProject) return { success: false, error: "No project selected." };
  const cropPercent = parseFloat(document.getElementById("watermarkCropPercent")?.value || 6.0);
  if (!silent) {
    setGenerationFeedback(`✂️ Cropping watermark from Scene ${sceneNumber} (${cropPercent}%)…`, "info");
  }

  try {
    const res = await fetch(`/api/projects/${currentProject.id}/crop-watermark`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scene_number: sceneNumber,
        crop_percent: cropPercent,
        delete_original: true
      })
    });
    const data = await res.json();
    if (data.success) {
      if (!silent) {
        const msg = `✂️ Scene ${sceneNumber}: ${data.message}`;
        setGenerationFeedback(msg, "success");
        showUiToast(msg, "success", 4500);
        loadProjectDetails(currentProject.id);
      }
      return { success: true, message: data.message };
    } else {
      if (!silent) {
        const msg = `Watermark crop note (Scene ${sceneNumber}): ${data.error}`;
        setGenerationFeedback(msg, "warning");
        showUiToast(msg, "warning", 5000);
      }
      return { success: false, error: data.error };
    }
  } catch (err) {
    const errMsg = err.message || String(err);
    if (!silent) {
      const msg = `Error executing watermark crop (Scene ${sceneNumber}): ${errMsg}`;
      setGenerationFeedback(msg, "error");
      showUiToast(msg, "error", 5500);
    }
    return { success: false, error: errMsg };
  }
}

async function cropAllWatermarks() {
  if (!currentProject || !currentProject.generation_jobs) {
    showUiToast("Please select or generate a project first.", "warning");
    return;
  }
  const jobs = currentProject.generation_jobs;
  if (jobs.length === 0) {
    setGenerationFeedback("No scenes found in queue to crop.", "warning");
    showUiToast("No scenes found in queue.", "warning");
    return;
  }

  let croppedCount = 0;
  let skippedCount = 0;
  for (let i = 0; i < jobs.length; i++) {
    const j = jobs[i];
    setGenerationFeedback(`✂️ Auto-cropping watermarks: Scene ${j.scene_number} (${i + 1}/${jobs.length})…`, "info");
    const result = await cropSceneWatermark(j.scene_number, { silent: true });
    if (result.success) {
      croppedCount += 1;
    } else {
      skippedCount += 1;
    }
  }

  const summary = `✂️ Auto-Crop Complete: ${croppedCount} scene(s) cropped` + (skippedCount > 0 ? `, ${skippedCount} skipped/not ready.` : ".");
  const tone = croppedCount > 0 ? "success" : "warning";
  setGenerationFeedback(summary, tone);
  showUiToast(summary, tone, 6000);
  if (croppedCount > 0) {
    loadProjectDetails(currentProject.id);
  }
}

async function startGenerationWorkflow() {
  if (!currentProject) {
    alert("Please select or generate a project first.");
    return;
  }
  const jobs = currentProject.generation_jobs || [];
  if (jobs.length === 0) {
    alert("No scenes found in queue. Please approve the storyboard first.");
    return;
  }

  // Find the first scene that hasn't completed yet
  const pendingJob = jobs.find(j => !j.status.includes("Completed")) || jobs[0];
  await sendSceneToGeminiApp(pendingJob.scene_number);
}

// Generate Project Action — Single-Step Hands-Free Pipeline
async function handleGenerateProject() {
  const idea = document.getElementById("documentaryIdea").value.trim();
  if (!idea) {
    alert("Please paste your documentary prompt or topic first.");
    return;
  }

  const btn = document.getElementById("btnGenerateProject");
  btn.disabled = true;
  btn.innerHTML = "⚡ STARTING PIPELINE...";

  const payload = {
    idea,
    language: document.getElementById("docLanguage").value,
    duration: document.getElementById("docDuration").value,
    aspect_ratio: document.getElementById("docAspectRatio").value,
    style: document.getElementById("docStyle").value
  };

  try {
    const res = await fetch("/api/projects/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    currentProject = data;
    lastKnownStoryboardCount = (data.storyboard || []).length;
    renderProjectWorkspace(data);
    renderLiveProductionCard(data);
    loadProjectsList();
    startProductionPolling(data.id);
    document.getElementById("liveProductionCard")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (err) {
    alert("Could not start documentary pipeline: " + (err.message || err));
  } finally {
    btn.disabled = false;
    btn.innerHTML = `<span class="btn-icon">⚡</span> CREATE &amp; AUTO-PRODUCE VIDEO`;
  }
}

async function refreshAssets() {
  if (!currentProject) {
    alert("Please select or generate a project first.");
    return;
  }
  try {
    const res = await fetch(`/api/projects/${encodeURIComponent(currentProject.id)}/scan-assets`, { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    currentProject.assets = data.assets || [];
    renderAssets(currentProject.assets);
    alert(data.message || "Asset scan completed.");
  } catch (err) {
    alert(`Asset scan failed: ${err.message || err}`);
  }
}

// Checkpoint Approvals with Auto-Advance to Next Stage
async function approveCheckpoint(number) {
  if (!currentProject) return;
  try {
    const res = await fetch(`/api/projects/${currentProject.id}/checkpoint/${number}/approve`, { method: "POST" });
    const data = await res.json();
    currentProject = data;
    renderProjectWorkspace(data);

    // Auto-advance to the corresponding next tab for seamless sequential flow
    const nextTabMap = {
      1: "scriptTab",       // After approving Research -> Script
      2: "assetsTab",       // After approving Script -> Assets
      3: "storyboardTab",   // After approving Assets -> Storyboard
      4: "generationTab",   // After approving Storyboard -> Video Generation
      5: "publishingTab"    // After approving Generation -> Facebook Package
    };
    const nextTab = nextTabMap[number];
    if (nextTab) {
      switchTab(nextTab);
    }

    // When storyboard is approved (checkpoint 4), auto-dispatch Scene 1 to Gemini
    if (number === 4) {
      const firstJob = (currentProject.generation_jobs && currentProject.generation_jobs.length > 0)
        ? currentProject.generation_jobs[0]
        : null;
      if (firstJob) {
        const shouldStart = confirm(
          `✅ Storyboard approved! Ready to generate ${currentProject.generation_jobs.length} scenes on Gemini.\n\n` +
          `Click OK to automatically dispatch Scene ${firstJob.scene_number} to Gemini now.\n` +
          `(A Chrome window will open with your Gemini session and inject the prompt automatically)`
        );
        if (shouldStart) {
          await sendSceneToGeminiApp(firstJob.scene_number);
        }
      }
    }

  } catch (err) {
    alert("Approval error: " + err);
  }
}

// Asset approval toggle
async function toggleAssetApproval(idx) {
  if (!currentProject || !currentProject.assets) return;
  currentProject.assets[idx].approved = !currentProject.assets[idx].approved;
  await saveProjectData();
  renderAssets(currentProject.assets);
}

async function saveProjectData() {
  if (!currentProject) return;
  const res = await fetch(`/api/projects/${encodeURIComponent(currentProject.id)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(currentProject)
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `Save failed (${res.status})`);
  currentProject = data;
  return data;
}

async function saveResearchEdits() {
  if (!currentProject) return;
  currentProject.research = currentProject.research || {};
  currentProject.research.summary = document.getElementById("researchSummaryText").value;
  try { await saveProjectData(); alert("Research notes saved."); }
  catch (err) { alert(`Could not save research: ${err.message || err}`); }
}

async function saveScriptEdits() {
  if (!currentProject) return;
  currentProject.script = currentProject.script || {};
  currentProject.script.hindi_script = document.getElementById("hindiScriptText").value;
  currentProject.script.english_script = document.getElementById("englishScriptText").value;
  try { await saveProjectData(); alert("Script saved."); }
  catch (err) { alert(`Could not save script: ${err.message || err}`); }
}

async function saveStoryboardEdits() {
  if (!currentProject) return;
  document.querySelectorAll(".storyboard-narration").forEach(el => {
    const scene = currentProject.storyboard[Number(el.dataset.sceneIndex)];
    if (scene) scene.narration = el.value;
  });
  document.querySelectorAll(".storyboard-prompt").forEach(el => {
    const scene = currentProject.storyboard[Number(el.dataset.sceneIndex)];
    if (scene) scene.gemini_prompt = el.value;
  });
  currentProject.prompts = (currentProject.storyboard || []).map(scene => ({
    scene_number: scene.scene_number,
    prompt: scene.gemini_prompt,
    duration: `${scene.start_time || ""} to ${scene.end_time || ""}`
  }));
  try { await saveProjectData(); alert("Storyboard narration and prompts saved."); }
  catch (err) { alert(`Could not save storyboard: ${err.message || err}`); }
}

async function saveSubtitles() {
  if (!currentProject) return;
  currentProject.subtitles_srt = document.getElementById("subtitlesSrtText").value;
  try { await saveProjectData(); alert("Subtitles saved."); }
  catch (err) { alert(`Could not save subtitles: ${err.message || err}`); }
}

function reSyncSubtitles(shiftSeconds) {
  const box = document.getElementById("subtitlesSrtText");
  const toMs = stamp => {
    const [clock, millis] = stamp.split(",");
    const [h, m, s] = clock.split(":").map(Number);
    return ((h * 3600 + m * 60 + s) * 1000) + Number(millis);
  };
  const fromMs = ms => {
    ms = Math.max(0, Math.round(ms));
    const h = Math.floor(ms / 3600000); ms %= 3600000;
    const m = Math.floor(ms / 60000); ms %= 60000;
    const s = Math.floor(ms / 1000); ms %= 1000;
    return `${String(h).padStart(2,"0")}:${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")},${String(ms).padStart(3,"0")}`;
  };
  box.value = box.value.replace(/(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})/g,
    (_, start, end) => `${fromMs(toMs(start) + shiftSeconds * 1000)} --> ${fromMs(toMs(end) + shiftSeconds * 1000)}`);
}

function downloadSRT() {
  const text = document.getElementById("subtitlesSrtText").value;
  const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `${currentProject?.id || "subtitles"}.srt`;
  link.click();
  URL.revokeObjectURL(link.href);
}

async function saveFacebookPackage() {
  if (!currentProject) return;
  currentProject.facebook_package = {
    ...(currentProject.facebook_package || {}),
    title: document.getElementById("fbTitle").value,
    seo_description: document.getElementById("fbSeoDescription")?.value || "",
    seo_keywords: document.getElementById("fbSeoKeywords")?.value || "",
    caption: document.getElementById("fbCaption").value,
    hashtags: document.getElementById("fbHashtags").value,
    pinned_comment: document.getElementById("fbPinnedComment").value,
    thumbnail_text: document.getElementById("fbThumbnailText").value,
    thumbnail_prompt: document.getElementById("fbThumbnailPrompt").value
  };
  try { await saveProjectData(); alert("Publishing package saved."); }
  catch (err) { alert(`Could not save publishing package: ${err.message || err}`); }
}

async function generateFacebookSeo() {
  if (!currentProject) return;
  try {
    const res = await fetch(`/api/projects/${encodeURIComponent(currentProject.id)}/generate-seo-facebook`, { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to generate SEO description");
    currentProject.facebook_package = data.facebook_package;
    renderProjectWorkspace(currentProject);
    renderLiveProductionCard(currentProject);
  } catch (err) {
    alert(`SEO generation error: ${err.message || err}`);
  }
}

async function copyFacebookSeoDescription() {
  const pkg = currentProject?.facebook_package || {};
  const text = pkg.seo_description || pkg.caption || document.getElementById("fbSeoDescription")?.value || "";
  if (!text) return;
  try { await navigator.clipboard.writeText(text); alert("Positive SEO Facebook Page description copied!"); }
  catch (err) { alert(`Could not copy: ${err.message || err}`); }
}

async function copyPublishingText() {
  const pkg = currentProject?.facebook_package || {};
  const content = [pkg.title, pkg.seo_description || pkg.caption, pkg.seo_keywords ? `Keywords: ${pkg.seo_keywords}` : "", pkg.hashtags, `Pinned comment: ${pkg.pinned_comment}`, `Thumbnail: ${pkg.thumbnail_text}`, pkg.thumbnail_prompt].filter(Boolean).join("\n\n");
  try { await navigator.clipboard.writeText(content); alert("Publishing package copied."); }
  catch (err) { alert(`Could not copy publishing package: ${err.message || err}`); }
}

async function refreshLogs() {
  if (!currentProject) return;
  try {
    const res = await fetch(`/api/projects/${encodeURIComponent(currentProject.id)}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    currentProject.logs = data.logs || [];
    renderLogs(currentProject.logs);
  } catch (err) { alert(`Could not refresh logs: ${err.message || err}`); }
}

async function retryScene(sceneNumber) {
  await sendSceneToGeminiApp(sceneNumber);
}

function escapeHtml(text) {
  if (!text) return "";
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
