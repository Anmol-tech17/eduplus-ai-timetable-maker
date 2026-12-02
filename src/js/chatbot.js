/**
 * chatbot.js — Persistent, Role-Aware AI Assistant Drawer
 * Shared across Admin, Coordinator, Teacher, and Student dashboards.
 * Talks exclusively to /api/v1/assistant/* endpoints with strict RBAC & XSS escaping.
 */
(function () {
  "use strict";

  let _conversationId = null;
  let _userRole = "student";
  let _providerName = "mock";
  let _busy = false;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
    ));
  }

  function formatMdLite(text) {
    const safe = esc(text || "");
    return safe
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\n/g, "<br>");
  }

  function quickPromptsForRole(role) {
    if (role === "admin" || role === "coordinator") {
      return [
        "Move Prof. Arjun Mehta's Monday afternoon lecture to Tuesday morning.",
        "Try to give Division A a free period on Wednesday.",
        "Reduce consecutive lectures for Prof. Arjun Mehta.",
        "Can we move all practical sessions to the afternoon?",
        "Dr. Priya Sharma, Prof. Arjun Mehta, Prof. Vikram Singh, and Dr. Sanjay Patel are unavailable for the next three days. Please reschedule their lectures or cancel them if no suitable slot is available.",
      ];
    }
    if (role === "teacher") {
      return [
        "Show my classes this week.",
        "I am unavailable tomorrow. Can you reschedule my lectures?",
        "I have an emergency and cannot take my 2 PM lecture.",
        "Can my Thursday practical be moved to Friday?",
      ];
    }
    return [
      "Show me Prof. Arjun Mehta's timetable.",
      "When do we have Machine Learning this week?",
      "Where is our next lecture?",
      "Do we have practicals on Thursday?",
      "Has tomorrow's lecture been rescheduled?",
      "I think our Wednesday schedule has too many consecutive lectures.",
    ];
  }

  function buildStructuredCard(msg) {
    const p = msg.structured_payload;
    if (!p) return "";
    let html = "";

    if (p.type === "timetable_preview" || (Array.isArray(p.sessions) && p.sessions.length > 0)) {
      const rows = (p.sessions || []).slice(0, 12);
      html += `<div class="ai-structured-card">
        <div style="font-weight:700; margin-bottom:6px; color:var(--brand-700);">
          📅 ${esc(p.version_label || "Timetable Preview")} (${p.sessions.length} session${p.sessions.length === 1 ? "" : "s"})
        </div>
        <div class="table-wrapper">
          <table style="width:100%; font-size:11px; border-collapse:collapse;">
            <thead><tr><th align="left">Day</th><th align="left">Time</th><th align="left">Subject</th><th align="left">Room</th><th align="left">Group</th></tr></thead>
            <tbody>
              ${rows.map((s) => `<tr>
                <td>${esc(s.day_name)}</td>
                <td>${esc(s.slot_label || s.slot_code)}</td>
                <td><strong>${esc(s.subject_code)}</strong></td>
                <td>${esc(s.room_name)}</td>
                <td>${esc(s.group_label)}</td>
              </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </div>`;
    }

    if (p.type === "schedule_change_proposal") {
      const c = p.counts || {};
      html += `<div class="ai-structured-card">
        <div style="font-weight:700; color:var(--brand-700); margin-bottom:4px;">⚖ Proposed Timetable v${esc(p.proposed_version_number)}</div>
        <div>Moved: <strong>${esc(c.moved ?? 0)}</strong> &bull; Unchanged: <strong>${esc(c.unchanged ?? 0)}</strong> &bull; Hard Violations: <strong>${esc(p.hard_violations)}</strong></div>
        ${(p.diffs || []).slice(0, 6).map((d) => `<div style="margin-top:4px; padding:4px; background:#fff; border-radius:4px;">
          [${esc(d.change_type)}] ${esc(d.day_a || "-")} TS${esc(d.slot_a || "-")} → ${esc(d.day_b || "-")} TS${esc(d.slot_b || "-")}
        </div>`).join("")}
      </div>`;
    }

    if (p.counts && Array.isArray(p.resolutions)) {
      const c = p.counts;
      html += `<div class="ai-structured-card">
        <div style="font-weight:700; color:var(--brand-700); margin-bottom:4px;">🩺 Absence Rescheduling Proposal</div>
        <div>Unchanged: <strong>${esc(c.unchanged)}</strong> &bull; Rescheduled: <strong>${esc(c.moved_rescheduled)}</strong> &bull; Substituted: <strong>${esc(c.substituted)}</strong> &bull; Proposed Cancelled: <strong style="color:var(--error-500);">${esc(c.proposed_cancelled)}</strong></div>
        <div style="margin-top:6px; max-height:160px; overflow-y:auto;">
          ${p.resolutions.slice(0, 10).map((r) => `<div style="margin-bottom:4px; padding:4px; background:#fff; border-radius:4px;">
            <span class="badge ${r.outcome === "proposed_cancelled" ? "badge-error" : "badge-success"}">${esc(r.outcome.toUpperCase())}</span>
            <strong>${esc(r.original?.subject_code)}</strong> (${esc(r.original?.day_name)} ${esc(r.original?.slot_label)})
            ${r.proposed ? `→ ${esc(r.proposed.day_name)} ${esc(r.proposed.slot_label)} (${esc(r.proposed.teacher_name)})` : `— ${esc(r.reason)}`}
          </div>`).join("")}
        </div>
      </div>`;
    }

    if (p.type === "teacher_request_proposal" && Array.isArray(p.affected_sessions) && p.affected_sessions.length > 0) {
      html += `<div class="ai-structured-card">
        <div style="font-weight:700; color:var(--brand-700);">Impacted Personal Sessions (${p.affected_sessions.length})</div>
        ${p.affected_sessions.map((s) => `<div>• ${esc(s.day_name)} ${esc(s.slot_label)} — ${esc(s.subject_code)} (${esc(s.group_label)})</div>`).join("")}
      </div>`;
    }

    if (msg.action_status === "pending_confirmation") {
      const canPublish = _userRole === "admin";
      html += `<div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:8px;" id="ai-actions-${esc(msg.id)}">
        <button class="btn btn-success btn-sm" onclick="EduPlusChatbot.confirmAction('${esc(msg.id)}','accept',${canPublish})">
          ✓ ${msg.intent === "absence_reschedule" ? "Approve &amp; Publish" : msg.intent === "schedule_change" ? (canPublish ? "Accept &amp; Publish" : "Submit Proposal") : "Confirm &amp; Submit"}
        </button>
        <button class="btn btn-danger btn-sm" onclick="EduPlusChatbot.confirmAction('${esc(msg.id)}','reject',false)">✕ Reject</button>
      </div>`;
    } else if (msg.action_status === "applied") {
      html += `<div style="margin-top:6px;"><span class="badge badge-success">✓ Applied</span></div>`;
    } else if (msg.action_status === "rejected") {
      html += `<div style="margin-top:6px;"><span class="badge badge-error">✕ Rejected</span></div>`;
    }

    return html;
  }

  function renderMessages(messages) {
    const container = document.getElementById("ai-drawer-messages");
    if (!container) return;
    if (!messages || messages.length === 0) {
      const chips = quickPromptsForRole(_userRole);
      container.innerHTML = `
        <div class="ai-msg assistant">
          <strong>Hello! I am your persistent EduPlus AI Assistant.</strong><br>
          Ask questions or request changes tailored to your <strong>${esc(_userRole)}</strong> role.
        </div>
        <div style="display:flex; flex-direction:column; gap:6px;">
          <div style="font-size:11px; font-weight:700; color:var(--gray-500);">Suggested prompts:</div>
          ${chips.map((q) => `<button type="button" class="ai-chip" onclick="EduPlusChatbot.usePrompt(this.dataset.p)" data-p="${esc(q)}">${esc(q)}</button>`).join("")}
        </div>
      `;
      return;
    }

    container.innerHTML = messages.map((m) => `
      <div class="ai-msg ${m.sender === "user" ? "user" : "assistant"}">
        <div>${formatMdLite(m.content)}</div>
        ${m.sender === "assistant" ? buildStructuredCard(m) : ""}
      </div>
    `).join("");
    container.scrollTop = container.scrollHeight;
  }

  function updateProviderBadge(providerName, isAvailable = true, modelName = null, configuredProvider = null) {
    const badge = document.getElementById("ai-drawer-provider");
    if (!badge) return;
    const pStr = String(providerName || "");
    const isGemini = /^gemini\b/i.test(pStr) && isAvailable;
    if (isGemini) {
      const label = modelName ? `gemini (${modelName})` : pStr;
      badge.textContent = `Gemini Live — ${label}`;
    } else if (pStr === "deterministic-db-router") {
      const cfgGemini = /^gemini\b/i.test(String(configuredProvider || ""));
      badge.textContent = cfgGemini
        ? `${configuredProvider} (Turn: Deterministic DB Lookup)`
        : "Deterministic DB Lookup";
    } else {
      badge.textContent = "Fallback Engine (Deterministic)";
    }
  }

  async function refreshHistory() {
    if (!window.EduPlusAPI || !window.EduPlusAPI.getStoredToken()) return;
    try {
      const st = await window.EduPlusAPI.getAssistantStatus();
      _userRole = st.role || _userRole;
      _providerName = st.provider || "mock";
      updateProviderBadge(_providerName, st.is_available !== false, st.model_name);

      const convs = await window.EduPlusAPI.listConversations();
      if (Array.isArray(convs) && convs.length > 0) {
        _conversationId = convs[0].id;
        const msgs = await window.EduPlusAPI.getConversationMessages(_conversationId);
        renderMessages(msgs);
      } else {
        renderMessages([]);
      }
    } catch (err) {
      console.warn("[Chatbot] Offline or unauthenticated:", err);
    }
  }

  async function sendMessage(text) {
    const prompt = (text || "").trim();
    if (!prompt || _busy) return;
    if (!window.EduPlusAPI || !window.EduPlusAPI.getStoredToken()) {
      alert("Please sign in with the live backend running to use the AI Assistant.");
      return;
    }

    const input = document.getElementById("ai-drawer-input");
    const sendBtn = document.getElementById("ai-drawer-send");
    _busy = true;
    if (sendBtn) sendBtn.disabled = true;

    try {
      const res = await window.EduPlusAPI.sendAssistantChat(prompt, _conversationId);
      _conversationId = res.conversation_id;
      if (res.provider_used) {
        updateProviderBadge(res.provider_used, true, null, res.configured_provider || _providerName);
      }
      if (input) input.value = "";
      const msgs = await window.EduPlusAPI.getConversationMessages(_conversationId);
      renderMessages(msgs);
    } catch (err) {
      const container = document.getElementById("ai-drawer-messages");
      if (container) {
        container.innerHTML += `<div class="ai-msg assistant" style="border-color:var(--error-500); color:var(--error-500);">Error: ${esc(err.message)}</div>`;
      }
    } finally {
      _busy = false;
      if (sendBtn) sendBtn.disabled = false;
    }
  }

  async function confirmAction(messageId, decision, publishImmediately) {
    try {
      await window.EduPlusAPI.confirmAssistantAction(messageId, decision, publishImmediately);
      const msgs = await window.EduPlusAPI.getConversationMessages(_conversationId);
      renderMessages(msgs);
      if (typeof window.loadTimetableVersions === "function") window.loadTimetableVersions();
      if (typeof window.loadLiveRequests === "function") window.loadLiveRequests();
      if (typeof window.loadLiveTeacherRequests === "function") window.loadLiveTeacherRequests();
      if (typeof window.loadLiveStudentQueries === "function") window.loadLiveStudentQueries();
    } catch (err) {
      alert(`Action failed: ${err.message}`);
    }
  }

  async function startNewChat() {
    if (!window.EduPlusAPI || !window.EduPlusAPI.getStoredToken()) return;
    const conv = await window.EduPlusAPI.createConversation("AI Assistant Chat");
    _conversationId = conv.id;
    renderMessages([]);
  }

  function injectWidget() {
    if (document.getElementById("eduplus-ai-drawer")) return;
    try {
      const stored = JSON.parse(sessionStorage.getItem("eduplus_user") || "null");
      if (stored && stored.role) _userRole = stored.role;
    } catch (_) {}

    const wrap = document.createElement("div");
    wrap.innerHTML = `
      <button type="button" class="ai-fab" id="eduplus-ai-fab" onclick="EduPlusChatbot.toggle(true)" aria-label="Open AI Assistant">
        🤖 AI Assistant
      </button>
      <aside class="ai-drawer" id="eduplus-ai-drawer" aria-label="Persistent AI Assistant">
        <div class="ai-drawer-header">
          <div>
            <div style="font-weight:700; font-size:15px;">🤖 EduPlus AI Assistant</div>
            <div style="font-size:11px; opacity:0.85;" id="ai-drawer-provider">Checking provider…</div>
          </div>
          <div style="display:flex; gap:6px; align-items:center;">
            <button type="button" class="btn btn-sm" style="background:rgba(255,255,255,0.15); color:#fff;" onclick="EduPlusChatbot.newChat()">+ New</button>
            <button type="button" class="btn btn-sm" style="background:rgba(255,255,255,0.15); color:#fff;" onclick="EduPlusChatbot.toggle(false)" aria-label="Close AI Assistant">✕</button>
          </div>
        </div>
        <div class="ai-drawer-messages" id="ai-drawer-messages"></div>
        <form class="ai-drawer-footer" id="ai-drawer-form">
          <div style="display:flex; gap:8px;">
            <input type="text" class="form-input" id="ai-drawer-input" placeholder="Ask a question or request a change…" style="flex:1;" />
            <button type="submit" class="btn btn-primary" id="ai-drawer-send">Send</button>
          </div>
        </form>
      </aside>
    `;
    document.body.appendChild(wrap);

    const form = document.getElementById("ai-drawer-form");
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const inp = document.getElementById("ai-drawer-input");
      sendMessage(inp ? inp.value : "");
    });

    refreshHistory();
  }

  window.EduPlusChatbot = {
    toggle(open) {
      const el = document.getElementById("eduplus-ai-drawer");
      if (!el) return;
      el.classList.toggle("open", open !== undefined ? open : !el.classList.contains("open"));
      if (el.classList.contains("open")) refreshHistory();
    },
    usePrompt(text) {
      const inp = document.getElementById("ai-drawer-input");
      if (inp) { inp.value = text; inp.focus(); }
    },
    confirmAction,
    newChat: startNewChat,
    refresh: refreshHistory,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", injectWidget);
  } else {
    injectWidget();
  }
})();
