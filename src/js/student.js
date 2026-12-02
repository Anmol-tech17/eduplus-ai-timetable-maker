/**
 * student.js — EduPlus Student Dashboard Logic
 * Mock data only. No real backend, solver, ML model, or authentication connected.
 */
(function () {
  "use strict";

  // ─── AUTH GUARD ───────────────────────────────────────────────────────────────
  const _studentUser = (() => {
    try {
      const u = JSON.parse(sessionStorage.getItem('eduplus_user') || 'null');
      if (!u) { window.location.href = 'index.html?reason=session_expired'; return null; }
      if (u.role !== 'student') { window.location.href = 'index.html?reason=unauthorized'; return null; }
      return u;
    } catch (_) { window.location.href = 'index.html?reason=session_expired'; return null; }
  })();
  if (_studentUser) {
    const sName = _studentUser.full_name || _studentUser.name || _studentUser.email || 'Student';
    document.getElementById('sidebar-username').textContent = sName;
    document.getElementById('sidebar-avatar').textContent =
      sName.split(' ').map(p => p[0]).join('').slice(0, 2).toUpperCase();
  }

  const D = window.EduPlusData;
  const { MOCK_TIMETABLE_VALID, SUBJECTS, ROOMS, TIME_SLOTS, DAYS, ENROLLMENT_GROUPS } = D;

  // Student's context from mock user
  const STUDENT_DIV = _studentUser?.division || 'A';
  const STUDENT_YEAR = _studentUser?.year || 3;
  const STUDENT_BATCH = _studentUser?.batch || 'B1';
  const STUDENT_ELECTIVE_GROUP = 'EG_CV'; // Sneha Patel is in CV group

  const SUBJECT_MAP = {};
  SUBJECTS.forEach(s => { SUBJECT_MAP[s.id] = s; });
  const TEACHER_MAP_S = {};
  D.TEACHERS.forEach(t => { TEACHER_MAP_S[t.id] = t; });
  const ROOM_MAP_S = {};
  ROOMS.forEach(r => { ROOM_MAP_S[r.id] = r; });

  const LUNCH_SLOT = 'TS6';

  let _liveStudentSessions = null;

  // Escape untrusted text before placing it in innerHTML.
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, ch => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
    ));
  }

  // Backend timestamps are naive UTC (no "Z"); append it for correct local display.
  function parseServerDate(value) {
    if (!value) return null;
    const str = String(value);
    return new Date(/([zZ]|[+-]\d{2}:?\d{2})$/.test(str) ? str : str + 'Z');
  }
  function formatWhen(value) {
    const d = parseServerDate(value);
    if (!d || isNaN(d)) return '';
    return d.toLocaleString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
  }

  // ─── LIVE NOTICES ─────────────────────────────────────────────────────────────
  // Real notices = timetable versions published for this student's scope. Students
  // can only ever receive published versions from the API. Session-level
  // cancellation/substitution notices have no backend yet, so none are invented.
  const NOTICE_SEEN_KEY = `eduplus_notice_seen_${_studentUser?.id || _studentUser?.email || 'student'}`;
  function getNoticeSeenAt() {
    try { const v = localStorage.getItem(NOTICE_SEEN_KEY); return v ? new Date(v) : null; } catch (_) { return null; }
  }
  function markNoticesSeen() {
    try { localStorage.setItem(NOTICE_SEEN_KEY, new Date().toISOString()); } catch (_) { /* ignore */ }
  }

  let _liveNoticeVersions = null; // null = backend not connected (demo notices stay visible)
  let _studentServerNotifications = [];

  function renderLiveNotices(opts = {}) {
    if (_liveNoticeVersions === null) return;
    const demo = document.getElementById('student-notices-demo');
    const live = document.getElementById('student-notices-live');
    const body = document.getElementById('student-notices-live-body');
    if (!live || !body) return;
    if (demo) demo.classList.add('hidden');
    live.classList.remove('hidden');

    const published = _liveNoticeVersions
      .filter(v => v.status === 'published')
      .sort((a, b) => parseServerDate(b.published_at || b.created_at) - parseServerDate(a.published_at || a.created_at));

    const seenAt = getNoticeSeenAt();
    const unread = Math.max(
      _studentServerNotifications.filter(n => !n.is_read).length,
      published.filter(v => !seenAt || parseServerDate(v.published_at || v.created_at) > seenAt).length
    );

    if (published.length === 0 && _studentServerNotifications.length === 0) {
      body.innerHTML = `<div class="empty-state"><div class="empty-state-icon">📢</div><div class="empty-state-title">No published timetable yet</div><div class="empty-state-desc">You'll see an update here as soon as your timetable is published.</div></div>`;
    } else {
      const notifHtml = _studentServerNotifications.map(n => `
      <div class="announcement" role="note">
        <span style="font-size:16px">🔔</span>
        <div>
          <strong>${esc(n.title)}:</strong> ${esc(n.message)}
          <br /><span style="font-size: var(--text-xs); color: var(--gray-500);">${esc(formatWhen(n.created_at))}</span>
        </div>
      </div>`).join('');

      const pubHtml = published.map(v => `
      <div class="announcement" role="note">
        <span style="font-size:16px">📅</span>
        <div>
          <strong>Timetable published:</strong> ${esc(v.label || `Version ${v.version_number}`)} — Semester ${esc(v.semester)}, ${esc(v.academic_year_code)}.
          <br /><span style="font-size: var(--text-xs); color: var(--gray-500);">Published: ${esc(formatWhen(v.published_at || v.created_at))}</span>
        </div>
      </div>`).join('');

      body.innerHTML = notifHtml + pubHtml;
    }

    // The in-card "N new" pill reflects what was unread when the panel opened.
    const newBadge = document.getElementById('student-notices-new-badge');
    if (newBadge) { newBadge.textContent = `${unread} new`; newBadge.classList.toggle('hidden', unread === 0); }

    // Opening the panel marks everything as read; background refreshes do not.
    if (opts.markSeen) {
      markNoticesSeen();
      if (window.EduPlusAPI && window.EduPlusAPI.getStoredToken() && _studentServerNotifications.some(n => !n.is_read)) {
        _studentServerNotifications.forEach(n => { n.is_read = true; });
        window.EduPlusAPI.markAllNotificationsRead().catch(() => { });
      }
    }

    // Sidebar badge + home shortcut reflect unread state AFTER any mark-as-read.
    const seenNow = getNoticeSeenAt();
    const unreadNow = Math.max(
      _studentServerNotifications.filter(n => !n.is_read).length,
      published.filter(v => !seenNow || parseServerDate(v.published_at || v.created_at) > seenNow).length
    );
    const navBadge = document.getElementById('student-notices-nav-badge');
    if (navBadge) { navBadge.textContent = unreadNow; navBadge.style.display = unreadNow > 0 ? '' : 'none'; }
    const homeBtn = document.getElementById('btn-view-notices');
    if (homeBtn) homeBtn.textContent = unreadNow > 0 ? `📢 View Notices (${unreadNow} new)` : '📢 View Notices';
  }

  async function initStudentLiveTimetable() {
    if (!window.EduPlusAPI) return;
    try {
      const isLive = await window.EduPlusAPI.isBackendLive();
      if (!isLive) return;

      const [versions, notifs] = await Promise.all([
        window.EduPlusAPI.getVersions({ limit: 10 }),
        window.EduPlusAPI.getNotifications().catch(() => []),
      ]);
      _liveNoticeVersions = Array.isArray(versions) ? versions : [];
      _studentServerNotifications = Array.isArray(notifs) ? notifs : [];
      renderLiveNotices();
      if (!versions || versions.length === 0) return;

      const targetVer = versions.find(v => v.status === 'published') || versions[0];
      const detail = await window.EduPlusAPI.getVersion(targetVer.id);

      if (detail.sessions && detail.sessions.length > 0) {
        _liveStudentSessions = detail.sessions.map(s => ({
          id: s.assignment_id,
          day: s.day_name,
          slot: `TS${s.slot_index || 1}`,
          slot_index: s.slot_index,
          subjectId: s.subject_id,
          subjectName: s.subject_name || s.subject_code || s.subject_id,
          subjectShort: s.subject_code || s.subject_name || s.subject_id,
          teacherId: s.teacher_id,
          teacherName: s.teacher_name || s.teacher_id,
          roomId: s.room_id,
          roomName: s.room_name || s.room_id,
          type: s.session_type,
          targetGroup: s.target_group_type === 'batch' ? `DIV_${STUDENT_YEAR}${STUDENT_DIV}/${STUDENT_BATCH}` : `DIV_${STUDENT_YEAR}${STUDENT_DIV}`,
        }));
        renderStudentGrid();
      }
    } catch (err) {
      console.warn('[Student Dashboard] Failed fetching live timetable:', err);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    initStudentLiveTimetable();
  });
  if (document.readyState === 'complete' || document.readyState === 'interactive') {
    initStudentLiveTimetable();
  }

  // ─── PANEL NAVIGATION ─────────────────────────────────────────────────────────
  const PANEL_TITLES = {
    'student-home': 'Overview',
    'student-timetable': 'My Timetable',
    'student-today': "Today's Classes",
    'student-notices': 'Notices',
    'student-query': 'Submit Query',
  };

  function showPanel(name) {
    document.querySelectorAll('.panel').forEach(p => { p.classList.add('hidden'); p.classList.remove('active'); });
    document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));
    const panel = document.getElementById(`panel-${name}`);
    const nav = document.getElementById(`nav-${name}`);
    if (panel) { panel.classList.remove('hidden'); panel.classList.add('active'); }
    if (nav) nav.classList.add('active');
    document.getElementById('topbar-title').textContent = PANEL_TITLES[name] || name;
    if (name === 'student-timetable') renderStudentGrid();
    if (name === 'student-today') renderStudentToday();
    if (name === 'student-home') renderStudentHome();
    if (name === 'student-notices') renderLiveNotices({ markSeen: true });
    if (name === 'student-query') loadLiveStudentQueries();
  }

  async function signOut() {
    if (window.EduPlusAPI) {
      await window.EduPlusAPI.logout();
    } else {
      sessionStorage.removeItem('eduplus_user');
      sessionStorage.removeItem('eduplus_token');
    }
    window.location.href = 'index.html';
  }

  // ─── TOAST ───────────────────────────────────────────────────────────────────
  function showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.setAttribute('role', 'alert');
    const icons = { success: '✓', error: '✕', info: 'ℹ', warning: '⚠' };
    toast.innerHTML = `<span>${icons[type] || 'ℹ'}</span><span>${message}</span>`;
    container.appendChild(toast);
    requestAnimationFrame(() => toast.classList.add('show'));
    setTimeout(() => { toast.classList.remove('show'); setTimeout(() => toast.remove(), 350); }, 4000);
  }

  // ─── SESSION FILTER FOR STUDENT ───────────────────────────────────────────────
  // Student sees: whole-division sessions (DIV_3A), their batch sessions (DIV_3A/B1),
  // and their elective group (EG_CV).
  function isSessionForStudent(session) {
    if (session.hidden) return false;
    const tg = session.targetGroup;
    if (!tg) return false;
    if (tg === `DIV_${STUDENT_YEAR}${STUDENT_DIV}`) return true;
    if (tg === `DIV_${STUDENT_YEAR}${STUDENT_DIV}/${STUDENT_BATCH}`) return true;
    if (tg === STUDENT_ELECTIVE_GROUP) return true;
    return false;
  }

  function sessionCSSForStudent(session) {
    if (session.targetGroup === STUDENT_ELECTIVE_GROUP) return 'session-elective';
    if (session.targetGroup?.includes('/')) return 'session-practical';
    if (session.type === 'tutorial') return 'session-tutorial';
    return 'session-lecture';
  }

  function targetGroupBadge(session) {
    const tg = session.targetGroup;
    if (tg === STUDENT_ELECTIVE_GROUP) return `<span style="font-size:9px;background:rgba(139,92,246,0.15);color:#5b21b6;border-radius:3px;padding:1px 4px;">CV</span>`;
    if (tg?.includes('/')) return `<span style="font-size:9px;background:rgba(16,185,129,0.15);color:#065f46;border-radius:3px;padding:1px 4px;">B1</span>`;
    return `<span style="font-size:9px;background:rgba(34,85,164,0.1);color:#1a3a6e;border-radius:3px;padding:1px 4px;">Div A</span>`;
  }

  // ─── STUDENT TIMETABLE GRID ───────────────────────────────────────────────────
  function renderStudentGrid() {
    const grid = document.getElementById('student-tt-grid');
    if (!grid) return;

    const baseSessions = _liveStudentSessions || MOCK_TIMETABLE_VALID.sessions;
    const mySessions = baseSessions.filter(isSessionForStudent);

    // Build session map
    const sessionMap = {};
    DAYS.forEach(day => { sessionMap[day] = {}; TIME_SLOTS.forEach(ts => { sessionMap[day][ts.id] = []; }); });
    mySessions.forEach(s => { if (sessionMap[s.day]) sessionMap[s.day][s.slot].push(s); });

    let html = '';
    html += `<div class="tt-header-cell" role="columnheader">Time</div>`;
    DAYS.forEach(d => { html += `<div class="tt-header-cell" role="columnheader">${d}</div>`; });

    TIME_SLOTS.forEach(ts => {
      const isLunch = ts.id === LUNCH_SLOT;
      html += `<div class="tt-time-cell" role="rowheader">${ts.label}</div>`;
      DAYS.forEach(day => {
        const slotSessions = sessionMap[day][ts.id] || [];
        if (slotSessions.length === 0) {
          if (isLunch) {
            html += `<div class="tt-cell lunch-cell" role="cell"><div class="tt-lunch-label">🍽 Lunch</div></div>`;
          } else {
            html += `<div class="tt-cell" role="cell" style="background: var(--gray-50);"></div>`;
          }
          return;
        }
        const inner = slotSessions.map(s => {
          const subj = SUBJECT_MAP[s.subjectId];
          const teacher = TEACHER_MAP_S[s.teacherId];
          const room = ROOM_MAP_S[s.roomId];
          const css = sessionCSSForStudent(s);
          return `<div class="tt-session ${css}" tabindex="0" aria-label="${subj?.shortName} ${day} ${ts.label}">
          <div class="tt-session-type">${s.type === 'practical' ? '⚗ Lab' : s.type === 'tutorial' ? '✏ Tut' : '📖 Lec'}</div>
          <div class="tt-session-code">${subj?.shortName || s.subjectId} ${targetGroupBadge(s)}</div>
          <div class="tt-session-teacher">${teacher?.shortName || ''}</div>
          <div class="tt-session-room">${room?.name || s.roomId}</div>
        </div>`;
        }).join('');
        html += `<div class="tt-cell" role="cell">${inner}</div>`;
      });
    });
    grid.innerHTML = html;
  }

  // ─── STUDENT TODAY (Wednesday) ────────────────────────────────────────────────
  function renderStudentToday() {
    const container = document.getElementById('student-today-list');
    if (!container) return;
    const todaySessions = MOCK_TIMETABLE_VALID.sessions
      .filter(s => s.day === 'Wednesday' && isSessionForStudent(s))
      .sort((a, b) => TIME_SLOTS.findIndex(t => t.id === a.slot) - TIME_SLOTS.findIndex(t => t.id === b.slot));

    container.innerHTML = todaySessions.map(s => {
      const subj = SUBJECT_MAP[s.subjectId];
      const teacher = TEACHER_MAP_S[s.teacherId];
      const room = ROOM_MAP_S[s.roomId];
      const ts = TIME_SLOTS.find(t => t.id === s.slot);
      const groupLabel = s.targetGroup === STUDENT_ELECTIVE_GROUP ? '(CV Elective)' : s.targetGroup?.includes('/') ? `(Batch ${STUDENT_BATCH})` : '(Division A)';
      return `
      <div class="today-class-item">
        <div class="today-class-time">${ts?.label || s.slot}</div>
        <div class="today-class-info">
          <div class="today-class-name">${subj?.name || s.subjectId} <span style="font-size: var(--text-xs); color: var(--gray-500);">${groupLabel}</span></div>
          <div class="today-class-sub">${s.type === 'practical' ? '⚗ Lab Practical · ' : '📖 ' + s.type.charAt(0).toUpperCase() + s.type.slice(1) + ' · '}${room?.name || s.roomId} · ${teacher?.shortName || ''}</div>
        </div>
        <span class="badge ${s.type === 'practical' ? 'badge-success' : s.targetGroup === STUDENT_ELECTIVE_GROUP ? 'badge-neutral' : 'badge-brand'}" style="${s.targetGroup === STUDENT_ELECTIVE_GROUP ? 'background:#f3e8ff;color:#5b21b6;' : ''}">${s.type}</span>
      </div>`;
    }).join('');
  }

  // ─── STUDENT HOME — OVERVIEW ──────────────────────────────────────────────────
  function renderStudentHome() {
    renderStudentHomeSessions();
    renderStudentSubjects();
  }

  function renderStudentHomeSessions() {
    const container = document.getElementById('student-home-today');
    if (!container) return;
    const todaySessions = MOCK_TIMETABLE_VALID.sessions
      .filter(s => s.day === 'Wednesday' && isSessionForStudent(s))
      .sort((a, b) => TIME_SLOTS.findIndex(t => t.id === a.slot) - TIME_SLOTS.findIndex(t => t.id === b.slot))
      .slice(0, 4);
    container.innerHTML = todaySessions.map(s => {
      const subj = SUBJECT_MAP[s.subjectId];
      const ts = TIME_SLOTS.find(t => t.id === s.slot);
      const room = ROOM_MAP_S[s.roomId];
      return `
      <div class="today-class-item">
        <div class="today-class-time">${ts?.label || s.slot}</div>
        <div class="today-class-info">
          <div class="today-class-name">${subj?.shortName || s.subjectId}</div>
          <div class="today-class-sub">${room?.name || s.roomId}</div>
        </div>
        <span class="badge ${s.type === 'practical' ? 'badge-success' : 'badge-brand'}" style="font-size:9px;">${s.type}</span>
      </div>`;
    }).join('');
  }

  function renderStudentSubjects() {
    const container = document.getElementById('student-subjects-list');
    if (!container) return;
    // Year 3 subjects plus elective
    const studentSubjects = SUBJECTS.filter(s => s.year === STUDENT_YEAR);
    container.innerHTML = studentSubjects.map(s => {
      const isMyElective = s.id === 'SUB305'; // CV
      const isOtherElective = s.elective && !isMyElective;
      return `
      <div style="display:flex; align-items:center; justify-content:space-between; padding: 6px 0; border-bottom: 1px solid var(--gray-100);">
        <div>
          <div style="font-size: var(--text-sm); font-weight: 600; color: ${isOtherElective ? 'var(--gray-400)' : 'var(--gray-900)'};">${s.name}</div>
          <div style="font-size: var(--text-xs); color: var(--gray-400);">${s.code} &bull; ${s.credits}</div>
        </div>
        ${isMyElective ? `<span class="badge badge-neutral" style="background:#f3e8ff;color:#5b21b6;">Your Elective</span>` :
          isOtherElective ? `<span class="badge badge-neutral" style="opacity:0.5;">Other Elective</span>` :
            `<span class="badge badge-brand">Enrolled</span>`}
      </div>`;
    }).join('');
  }

  // ─── QUERY FORM ───────────────────────────────────────────────────────────────
  // Live mode: queries are saved to the backend and answered by the department
  // coordinator. Offline demo mode keeps local demo data only.
  let _studentQueries = D.DEMO_STUDENT_QUERIES.map(q => ({
    id: q.id, category: q.category, query: q.query, status: 'pending',
    response: '', submittedAt: q.submittedAt,
    note: q.mockNote || 'Demo data (backend offline).',
  }));

  function queryHistoryItemHtml(q) {
    const answered = q.status === 'answered';
    const when = formatWhen(q.submittedAt);
    return `
    <div style="padding: 8px 0; border-bottom: 1px solid var(--gray-100);">
      <div style="display:flex; justify-content: space-between; align-items:flex-start; gap: 8px;">
        <div style="font-size: var(--text-xs); color: var(--gray-700); line-height: 1.5; flex:1; white-space: pre-wrap;">${esc(q.query)}</div>
        <span class="status-pill ${answered ? 'status-published' : 'status-pending'}" style="flex-shrink:0; font-size: 9px;">
          <span class="status-dot"></span> ${answered ? 'Answered' : 'Pending'}
        </span>
      </div>
      ${answered && q.response ? `
        <div style="margin-top: 6px; padding: 8px; border-radius: 6px; background: var(--gray-50); font-size: var(--text-xs); color: var(--gray-700); white-space: pre-wrap;"><strong>Reply:</strong> ${esc(q.response)}</div>` : ''}
      <div style="font-size: 10px; color: var(--gray-400); margin-top: 4px;">${esc(when)}${q.note ? ` &bull; <em>${esc(q.note)}</em>` : ''}</div>
    </div>`;
  }

  function mapSavedQuery(q) {
    return {
      id: q.id, category: q.category, query: q.message, status: q.status,
      response: q.response || '', submittedAt: q.created_at, note: ''
    };
  }

  async function loadLiveStudentQueries() {
    if (!window.EduPlusAPI || !window.EduPlusAPI.getStoredToken()) return;
    try {
      const items = await window.EduPlusAPI.getQueries();
      _studentQueries = (Array.isArray(items) ? items : []).map(mapSavedQuery);
      renderQueryHistory();
    } catch (err) {
      console.warn('[Student Dashboard] Failed loading queries:', err);
    }
  }

  const sqForm = document.getElementById('student-query-form');
  if (sqForm) {
    sqForm.addEventListener('submit', async function (e) {
      e.preventDefault();
      const text = document.getElementById('sq-text').value.trim();
      const cat = document.getElementById('sq-category').value;
      const btn = document.getElementById('sq-submit-btn');
      document.getElementById('sq-success').classList.add('hidden');
      if (!text) { showToast('Please enter your question.', 'error'); return; }

      const live = window.EduPlusAPI && window.EduPlusAPI.getStoredToken();
      if (!live) {
        // Offline demo mode (original behaviour).
        _studentQueries.unshift({
          id: `SQ${Date.now()}`, category: cat, query: text, status: 'pending', response: '',
          submittedAt: new Date().toISOString(), note: 'Demo data (backend offline).',
        });
        document.getElementById('sq-success').classList.remove('hidden');
        sqForm.reset();
        renderQueryHistory();
        return;
      }

      if (!cat) { showToast('Please select a query category.', 'error'); return; }
      if (text.length < 5) { showToast('Please enter your question (at least 5 characters).', 'error'); return; }
      if (text.length > 1000) { showToast('Your question is too long (maximum 1000 characters).', 'error'); return; }

      btn.disabled = true;
      try {
        const saved = await window.EduPlusAPI.submitQuery({ category: cat, message: text });
        _studentQueries.unshift(mapSavedQuery(saved));
        document.getElementById('sq-success').classList.remove('hidden');
        sqForm.reset();
        renderQueryHistory();
      } catch (err) {
        showToast(`Failed to submit query: ${esc(err.message)}`, 'error');
      } finally {
        btn.disabled = false;
      }
    });
  }

  function renderQueryHistory() {
    const container = document.getElementById('sq-history');
    if (!container) return;
    if (_studentQueries.length === 0) { container.innerHTML = ''; return; }
    container.innerHTML = `
    <div style="font-size: var(--text-xs); font-weight: 700; color: var(--gray-500); text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 8px;">Your Queries</div>
    ${_studentQueries.map(queryHistoryItemHtml).join('')}`;
  }

  // ─── KEYBOARD NAV ─────────────────────────────────────────────────────────────
  document.querySelectorAll('.nav-item').forEach(item => {
    item.addEventListener('keypress', e => { if (e.key === 'Enter' || e.key === ' ') item.click(); });
  });

  // ─── INIT ─────────────────────────────────────────────────────────────────────
  renderStudentHome();
  renderStudentGrid();
  renderStudentToday();
  renderQueryHistory();
  loadLiveStudentQueries();

  // ─── EXPOSE TO WINDOW ────────────────────────────────────────────────────────
  window.showPanel = showPanel;
  window.signOut = signOut;
  window.showToast = showToast;
  window.renderStudentHome = renderStudentHome;
  window.renderStudentGrid = renderStudentGrid;
  window.renderStudentToday = renderStudentToday;
  window.renderQueryHistory = renderQueryHistory;
  window.loadLiveStudentQueries = loadLiveStudentQueries;
})();
