/**
 * teacher.js — EduPlus Teacher Dashboard Logic
 * Mock data only. No real backend, solver, or authentication.
 */
(function () {
  "use strict";

// ─── AUTH GUARD ───────────────────────────────────────────────────────────────
const _teacherUser = (() => {
  try {
    const u = JSON.parse(sessionStorage.getItem('eduplus_user') || 'null');
    if (!u) { window.location.href = 'index.html?reason=session_expired'; return null; }
    if (u.role !== 'teacher') { window.location.href = 'index.html?reason=unauthorized'; return null; }
    return u;
  } catch (_) { window.location.href = 'index.html?reason=session_expired'; return null; }
})();
if (_teacherUser) {
  const tName = _teacherUser.full_name || _teacherUser.name || _teacherUser.email || 'Teacher';
  document.getElementById('sidebar-username').textContent = tName;
  document.getElementById('sidebar-avatar').textContent =
    tName.split(' ').map(p => p[0]).join('').slice(0, 2).toUpperCase();
}

const D = window.EduPlusData;
const { MOCK_TIMETABLE_VALID, TEACHERS, SUBJECTS, ROOMS, TIME_SLOTS, DAYS, DEMO_REQUESTS } = D;

const TEACHER_ID = _teacherUser?.teacherId || 'TCH005';
const TEACHER    = TEACHERS.find(t => t.id === TEACHER_ID);
const SUBJECT_MAP = {};
SUBJECTS.forEach(s => { SUBJECT_MAP[s.id] = s; });
const ROOM_MAP = {};
ROOMS.forEach(r => { ROOM_MAP[r.id] = r; });

const LUNCH_SLOT = 'TS6';
const DAYS_ORDER = DAYS;

let _liveTeacherSessions = null;

async function initTeacherLiveTimetable() {
  if (!window.EduPlusAPI) return;
  try {
    const isLive = await window.EduPlusAPI.isBackendLive();
    if (!isLive) return;

    const versions = await window.EduPlusAPI.getVersions({ limit: 10 });
    if (!versions || versions.length === 0) return;

    const targetVer = versions.find(v => v.status === 'published') || versions[0];
    const detail = await window.EduPlusAPI.getVersion(targetVer.id);

    const teachersRes = await window.EduPlusAPI.getTeachers(null, 1, 100).catch(() => ({ items: [] }));
    const teacherObj = (teachersRes.items || []).find(t =>
      t.email === _teacherUser?.email ||
      t.name?.toLowerCase().includes('arjun') ||
      t.id === TEACHER_ID
    );
    const matchId = teacherObj ? teacherObj.id : TEACHER_ID;

    const matched = (detail.sessions || []).filter(s =>
      s.teacher_id === matchId || (teacherObj && s.teacher_name === teacherObj.name)
    );

    if (matched.length > 0) {
      _liveTeacherSessions = matched.map(s => ({
        id: s.assignment_id,
        day: s.day_name,
        slot: `TS${s.slot_index || 1}`,
        slot_index: s.slot_index,
        subjectId: s.subject_id,
        subjectName: s.subject_name || s.subject_code || s.subject_id,
        subjectShort: s.subject_code || s.subject_name || s.subject_id,
        teacherId: s.teacher_id,
        roomId: s.room_id,
        roomName: s.room_name || s.room_id,
        type: s.session_type,
        targetGroup: `${s.target_group_type}: ${s.target_group_id}`,
      }));
      renderTeacherGrid(_teacherViewFilter);
    }
  } catch (err) {
    console.warn('[Teacher Dashboard] Failed fetching live timetable:', err);
  }
}

document.addEventListener('DOMContentLoaded', () => {
  initTeacherLiveTimetable();
  loadLiveTeacherRequests();
});
if (document.readyState === 'complete' || document.readyState === 'interactive') {
  initTeacherLiveTimetable();
  loadLiveTeacherRequests();
}

// ─── PANEL NAVIGATION ─────────────────────────────────────────────────────────
const PANEL_TITLES = {
  'my-timetable':  'My Timetable',
  'today':         "Today's Classes",
  'submit-request': 'Submit Request',
  'my-requests':   'My Requests',
  'teacher-query': 'Submit Query',
  'notifications': 'Notifications',
};

function showPanel(name) {
  document.querySelectorAll('.panel').forEach(p => { p.classList.add('hidden'); p.classList.remove('active'); });
  document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));
  const panel = document.getElementById(`panel-${name}`);
  const nav   = document.getElementById(`nav-${name}`);
  if (panel) { panel.classList.remove('hidden'); panel.classList.add('active'); }
  if (nav)   nav.classList.add('active');
  document.getElementById('topbar-title').textContent = PANEL_TITLES[name] || name;
  if (name === 'my-timetable') renderTeacherGrid('all');
  if (name === 'today')        renderTodaySessions();
  if (name === 'my-requests')  renderMyRequests();
  if (name === 'notifications') renderNotifications({ markSeen: true });
  if (name === 'teacher-query') loadLiveTeacherQueries();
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

// ─── TEACHER TIMETABLE GRID ──────────────────────────────────────────────────
let _teacherViewFilter = 'all';

function setTeacherView(filter) {
  _teacherViewFilter = filter;
  ['all','practical','lecture'].forEach(f => {
    const btn = document.getElementById(`view-${f}-btn`);
    if (btn) {
      btn.className = `btn btn-sm ${f === filter ? 'btn-primary' : 'btn-secondary'}`;
    }
  });
  renderTeacherGrid(filter);
}

function renderTeacherGrid(filter) {
  const grid = document.getElementById('teacher-tt-grid');
  if (!grid) return;

  // Get sessions for this teacher (live if available, else mock fallback)
  const baseSessions = _liveTeacherSessions || MOCK_TIMETABLE_VALID.sessions.filter(s => s.teacherId === TEACHER_ID && !s.hidden);
  const mySessions = baseSessions.filter(s => {
    if (filter === 'practical' && s.type !== 'practical') return false;
    if (filter === 'lecture'   && s.type !== 'lecture')   return false;
    return true;
  });

  // Build map
  const sessionMap = {};
  DAYS.forEach(day => { sessionMap[day] = {}; TIME_SLOTS.forEach(ts => { sessionMap[day][ts.id] = null; }); });
  mySessions.forEach(s => { if (sessionMap[s.day]) sessionMap[s.day][s.slot] = s; });

  let html = '';
  html += `<div class="tt-header-cell" role="columnheader">Time</div>`;
  DAYS.forEach(d => { html += `<div class="tt-header-cell" role="columnheader">${d}</div>`; });

  TIME_SLOTS.forEach(ts => {
    const isLunch = ts.id === LUNCH_SLOT;
    html += `<div class="tt-time-cell" role="rowheader">${ts.label}</div>`;
    DAYS.forEach(day => {
      const s = sessionMap[day]?.[ts.id];
      if (!s) {
        if (isLunch) {
          html += `<div class="tt-cell lunch-cell" role="cell"><div class="tt-lunch-label">🍽 Lunch</div></div>`;
        } else {
          html += `<div class="tt-cell" role="cell" style="background: var(--gray-50);"></div>`;
        }
        return;
      }
      const subj = SUBJECT_MAP[s.subjectId];
      const room = ROOM_MAP[s.roomId];
      const css  = s.type === 'practical' ? 'session-practical' : 'session-lecture';
      html += `<div class="tt-cell" role="cell">
        <div class="tt-session ${css}" tabindex="0" aria-label="${subj?.shortName} ${s.type} ${day} ${ts.label}">
          <div class="tt-session-type">${s.type === 'practical' ? '⚗ Lab' : '📖 Lecture'}</div>
          <div class="tt-session-code">${subj?.shortName || s.subjectId}</div>
          <div class="tt-session-teacher">${s.targetGroup?.includes('/') ? s.targetGroup.split('/')[1] : s.targetGroup}</div>
          <div class="tt-session-room">${room?.name || s.roomId}</div>
        </div>
      </div>`;
    });
  });
  grid.innerHTML = html;
}

// ─── TODAY'S SESSIONS (Wednesday for demo) ────────────────────────────────────
function renderTodaySessions() {
  const container = document.getElementById('today-sessions-list');
  if (!container) return;
  document.getElementById('today-date-label').textContent =
    new Date().toLocaleDateString('en-IN', { weekday:'long', day:'numeric', month:'long', year:'numeric' });

  const todaySessions = MOCK_TIMETABLE_VALID.sessions
    .filter(s => s.day === 'Wednesday' && s.teacherId === TEACHER_ID && !s.hidden)
    .sort((a, b) => TIME_SLOTS.findIndex(t => t.id === a.slot) - TIME_SLOTS.findIndex(t => t.id === b.slot));

  if (todaySessions.length === 0) {
    container.innerHTML = `<div class="empty-state"><div class="empty-state-icon">📭</div><div class="empty-state-title">No sessions today</div></div>`;
    return;
  }

  container.innerHTML = todaySessions.map(s => {
    const subj = SUBJECT_MAP[s.subjectId];
    const room = ROOM_MAP[s.roomId];
    const ts   = TIME_SLOTS.find(t => t.id === s.slot);
    return `
      <div class="today-class-item">
        <div class="today-class-time">${ts?.label || s.slot}</div>
        <div class="today-class-info">
          <div class="today-class-name">${subj?.name || s.subjectId}</div>
          <div class="today-class-sub">
            ${s.type === 'practical' ? `⚗ Lab Practical · ${s.targetGroup?.split('/')[1] || ''} · ` : `📖 ${s.type.charAt(0).toUpperCase() + s.type.slice(1)} · `}
            ${room?.name || s.roomId}
          </div>
        </div>
        <span class="badge ${s.type === 'practical' ? 'badge-success' : 'badge-brand'}">${s.type}</span>
      </div>`;
  }).join('');
}

// ─── REQUEST FORM ─────────────────────────────────────────────────────────────
// Escape untrusted text before placing it in innerHTML.
function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, ch => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
  ));
}

// Backend timestamps are naive UTC (no "Z"); append it so the browser converts
// to the viewer's local time correctly (e.g. IST) instead of misreading it.
function parseServerDate(value) {
  if (!value) return null;
  const str = String(value);
  return new Date(/([zZ]|[+-]\d{2}:?\d{2})$/.test(str) ? str : str + 'Z');
}
function formatWhen(value) {
  const d = parseServerDate(value);
  if (!d || isNaN(d)) return '';
  return d.toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

// Map a backend TeacherRequestOut into the shape the UI renders.
function mapSavedRequest(saved) {
  const typeLabel = saved.request_type.charAt(0).toUpperCase() + saved.request_type.slice(1);
  return {
    id: saved.id,
    type: saved.request_type,
    submittedBy: saved.teacher_id,
    submitterName: saved.teacher_name || _teacherUser?.name || 'Teacher',
    subject: `${typeLabel}${saved.day_name ? ' — ' + saved.day_name : ''}`,
    details: saved.reason,
    reviewComment: saved.review_comment || '',
    status: saved.status,
    submittedAt: saved.created_at,
    reviewedAt: saved.status !== 'pending' ? saved.updated_at : null,
    priority: 'normal',
  };
}

let _myRequests = DEMO_REQUESTS
  .filter(r => r.submittedBy === TEACHER_ID)
  .map(r => ({ ...r, reviewedAt: r.status !== 'pending' ? (r.approvedAt || r.submittedAt) : null, reviewedBy: r.approvedBy || null }));

const reqForm = document.getElementById('request-form');
if (reqForm) {
  reqForm.addEventListener('submit', function(e) {
    e.preventDefault();
    const type    = document.getElementById('req-type').value;
    const session = document.getElementById('req-session').value;
    const reason  = document.getElementById('req-reason').value.trim();
    const errorDiv = document.getElementById('req-form-error');
    const errText  = document.getElementById('req-error-text');
    errorDiv.classList.add('hidden');

    if (!type || !session || reason.length < 20) {
      errorDiv.classList.remove('hidden');
      errText.textContent = !type ? 'Please select a request type.'
        : !session ? 'Please select an affected session.'
        : 'Please provide a more detailed reason (minimum 20 characters).';
      return;
    }

    const allowedTypes = ['availability', 'reschedule', 'substitution', 'cancellation'];
    const apiType = allowedTypes.includes(type) ? type : 'reschedule';

    if (window.EduPlusAPI && window.EduPlusAPI.getStoredToken()) {
      const fullReason = `[${session}] ${reason}`;
      if (fullReason.length > 1000) {
        errorDiv.classList.remove('hidden');
        errText.textContent = 'Reason is too long (maximum ~1000 characters including the session label).';
        return;
      }
      window.EduPlusAPI.submitTeacherRequest({
        request_type: apiType,
        reason: fullReason,
      }).then((saved) => {
        _myRequests.unshift(mapSavedRequest(saved));
        reqForm.reset();
        showToast('Request submitted to coordinator & persisted to backend.', 'success');
        renderMyRequests();
        renderNotifications();
      }).catch((err) => {
        showToast(`Failed to submit request: ${esc(err.message)}`, 'error');
      });
      return;
    }

    const newReq = {
      id: `REQ${Date.now()}`,
      type,
      submittedBy: TEACHER_ID,
      submitterName: TEACHER?.name || 'Prof. Arjun Mehta',
      subject: `${type.charAt(0).toUpperCase() + type.slice(1)}: ${session}`,
      details: reason,
      status: 'pending',
      submittedAt: new Date().toISOString(),
      priority: 'normal',
    };
    _myRequests.unshift(newReq);
    reqForm.reset();
    showToast('Request submitted (offline demo mode).', 'info');
    renderMyRequests();
  });
}

async function loadLiveTeacherRequests() {
  if (!window.EduPlusAPI || !window.EduPlusAPI.getStoredToken()) return;
  try {
    const items = await window.EduPlusAPI.getTeacherRequests();
    // In live mode the server is the source of truth, including "no requests".
    if (Array.isArray(items)) {
      _myRequests.length = 0;
      items.forEach(saved => _myRequests.push(mapSavedRequest(saved)));
      renderMyRequests();
      renderNotifications();
    }
  } catch (err) {
    console.warn('[Teacher Dashboard] Failed loading live requests:', err);
  }
}

function renderMyRequests() {
  const card = document.getElementById('my-requests-card');
  if (!card) return;
  if (_myRequests.length === 0) {
    card.innerHTML = `<div class="card-body"><div class="empty-state"><div class="empty-state-icon">📭</div><div class="empty-state-title">No requests submitted yet</div></div></div>`;
    return;
  }
  card.innerHTML = _myRequests.map(r => `
    <div class="request-item">
      <div class="request-dot dot-${esc(r.status)}"></div>
      <div style="flex:1;">
        <div style="display:flex; gap:6px; align-items:center;">
          <span class="badge ${r.type === 'reschedule' ? 'badge-brand' : r.type === 'substitution' ? 'badge-info' : 'badge-error'}">${esc(r.type)}</span>
        </div>
        <div class="request-subject">${esc(r.subject)}</div>
        <div class="request-details">${esc(r.details)}</div>
        ${r.reviewComment ? `<div class="request-details"><em>Review note:</em> ${esc(r.reviewComment)}</div>` : ''}
        <div class="request-meta">
          <span>🕒 ${esc(formatWhen(r.submittedAt))}</span>
        </div>
        <div style="margin-top: 8px;">
          <span class="status-pill ${r.status === 'approved' ? 'status-published' : r.status === 'rejected' ? 'status-diagnostic' : 'status-pending'}">
            <span class="status-dot"></span> ${esc(r.status.charAt(0).toUpperCase() + r.status.slice(1))}
          </span>
        </div>
      </div>
    </div>`).join('');
}

// ─── QUERY FORM ───────────────────────────────────────────────────────────────
// Live mode: queries are saved to the backend and answered by the department
// coordinator. Offline demo mode keeps the original local-only confirmation.
let _myQueries = [];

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
  return { id: q.id, category: q.category, query: q.message, status: q.status,
           response: q.response || '', submittedAt: q.created_at };
}

function renderTeacherQueryHistory() {
  const c = document.getElementById('tq-history');
  if (!c) return;
  if (_myQueries.length === 0) { c.innerHTML = ''; return; }
  c.innerHTML = `<div style="font-size: var(--text-xs); font-weight: 700; color: var(--gray-500); text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 8px;">Your Queries</div>` +
    _myQueries.map(queryHistoryItemHtml).join('');
}

async function loadLiveTeacherQueries() {
  if (!window.EduPlusAPI || !window.EduPlusAPI.getStoredToken()) return;
  try {
    const items = await window.EduPlusAPI.getQueries();
    _myQueries = (Array.isArray(items) ? items : []).map(mapSavedQuery);
    renderTeacherQueryHistory();
  } catch (err) {
    console.warn('[Teacher Dashboard] Failed loading queries:', err);
  }
}

const tqForm = document.getElementById('teacher-query-form');
if (tqForm) {
  tqForm.addEventListener('submit', async function(e) {
    e.preventDefault();
    const text = document.getElementById('tq-text').value.trim();
    const category = document.getElementById('tq-category').value;
    const success = document.getElementById('tq-success');
    const btn = document.getElementById('tq-submit-btn');
    success.classList.add('hidden');

    const live = window.EduPlusAPI && window.EduPlusAPI.getStoredToken();
    if (!live) {
      // Offline demo mode (original behaviour).
      if (!text) return;
      success.classList.remove('hidden');
      document.getElementById('tq-text').value = '';
      document.getElementById('tq-category').value = '';
      return;
    }

    if (!category) { showToast('Please select a query category.', 'error'); return; }
    if (text.length < 5) { showToast('Please enter your question (at least 5 characters).', 'error'); return; }
    if (text.length > 1000) { showToast('Your question is too long (maximum 1000 characters).', 'error'); return; }

    btn.disabled = true;
    try {
      const saved = await window.EduPlusAPI.submitQuery({ category, message: text });
      _myQueries.unshift(mapSavedQuery(saved));
      tqForm.reset();
      success.classList.remove('hidden');
      renderTeacherQueryHistory();
    } catch (err) {
      showToast(`Failed to submit query: ${esc(err.message)}`, 'error');
    } finally {
      btn.disabled = false;
    }
  });
}

// ─── NOTIFICATIONS ────────────────────────────────────────────────────────────
// Notifications are derived from real data: a notification appears when a
// coordinator/admin has reviewed one of this teacher's requests. "New" means
// reviewed since the teacher last opened this panel (tracked per teacher in
// localStorage; if storage is unavailable everything simply counts as new).
const NOTIF_SEEN_KEY = `eduplus_notif_seen_${_teacherUser?.id || _teacherUser?.email || TEACHER_ID}`;

function getNotifSeenAt() {
  try {
    const v = localStorage.getItem(NOTIF_SEEN_KEY);
    return v ? new Date(v) : null;
  } catch (_) { return null; }
}
function markNotificationsSeen() {
  try { localStorage.setItem(NOTIF_SEEN_KEY, new Date().toISOString()); } catch (_) { /* ignore */ }
}

let _serverNotifications = [];

async function loadLiveTeacherNotifications() {
  if (!window.EduPlusAPI || !window.EduPlusAPI.getStoredToken()) return;
  try {
    const items = await window.EduPlusAPI.getNotifications();
    _serverNotifications = Array.isArray(items) ? items : [];
    renderNotifications();
  } catch (err) {
    console.warn('[Teacher Dashboard] Failed loading notifications:', err);
  }
}

function reviewedNotifications() {
  return _myRequests
    .filter(r => r.status !== 'pending' && r.reviewedAt)
    .sort((a, b) => parseServerDate(b.reviewedAt) - parseServerDate(a.reviewedAt));
}

function updateNotificationBadge() {
  const badge = document.querySelector('#nav-notifications .nav-item-badge');
  if (!badge) return;
  const seenAt = getNotifSeenAt();
  const unreadReqs = reviewedNotifications().filter(r => !seenAt || parseServerDate(r.reviewedAt) > seenAt).length;
  const unreadSrv = _serverNotifications.filter(n => !n.is_read).length;
  const unread = Math.max(unreadSrv, unreadReqs);
  badge.textContent = unread;
  badge.style.display = unread > 0 ? '' : 'none';
}

function renderNotifications(opts = {}) {
  const card = document.getElementById('notifications-card');
  if (!card) return;
  const items = reviewedNotifications();
  const seenAt = getNotifSeenAt();
  const unread = Math.max(
    _serverNotifications.filter(n => !n.is_read).length,
    items.filter(r => !seenAt || parseServerDate(r.reviewedAt) > seenAt).length
  );

  if (items.length === 0 && _serverNotifications.length === 0) {
    card.innerHTML = `<div class="card-body"><div class="empty-state"><div class="empty-state-icon">🔔</div><div class="empty-state-title">No notifications yet</div><div class="empty-state-desc">You'll be notified here when a coordinator reviews a request or timetable updates are published.</div></div></div>`;
  } else {
    const srvHtml = _serverNotifications.map(n => `
      <div class="request-item">
        <div class="request-dot ${n.is_read ? 'dot-approved' : 'dot-pending'}"></div>
        <div>
          <div class="request-type-badge badge badge-info">${esc(n.notification_type.replace(/_/g, ' '))}</div>
          <div class="request-subject">${esc(n.title)}</div>
          <div class="request-details">${esc(n.message)}</div>
          <div class="request-meta"><span>🕒 ${esc(formatWhen(n.created_at))}</span></div>
        </div>
      </div>`).join('');

    const reqHtml = items.map(r => {
      const approved = r.status === 'approved';
      return `
      <div class="request-item">
        <div class="request-dot dot-${esc(r.status)}"></div>
        <div>
          <div class="request-type-badge badge ${approved ? 'badge-success' : 'badge-error'}">${approved ? 'Approved' : 'Rejected'}</div>
          <div class="request-subject">${esc(r.subject)}</div>
          <div class="request-details">${esc(approved ? 'Your request has been approved.' : 'Your request was not approved.')}${r.reviewComment ? ' ' + esc(r.reviewComment) : ''}</div>
          <div class="request-meta"><span>🕒 ${esc(formatWhen(r.reviewedAt))}</span>${r.reviewedBy ? `<span>Reviewed by ${esc(r.reviewedBy)}</span>` : ''}</div>
        </div>
      </div>`;
    }).join('');

    card.innerHTML = `
      <div class="card-header"><div class="card-title">Notifications</div>${unread > 0 ? `<span class="badge badge-error">${unread} new</span>` : ''}</div>
      <div class="card-body">
        ${srvHtml}
        ${_serverNotifications.length === 0 ? reqHtml : ''}
      </div>`;
  }

  // Opening the panel marks everything as read; background refreshes do not.
  if (opts.markSeen) {
    markNotificationsSeen();
    if (window.EduPlusAPI && window.EduPlusAPI.getStoredToken() && _serverNotifications.some(n => !n.is_read)) {
      _serverNotifications.forEach(n => { n.is_read = true; });
      window.EduPlusAPI.markAllNotificationsRead().catch(() => {});
    }
  }
  updateNotificationBadge();
}

// ─── KEYBOARD NAV ─────────────────────────────────────────────────────────────
document.querySelectorAll('.nav-item').forEach(item => {
  item.addEventListener('keypress', e => { if (e.key === 'Enter' || e.key === ' ') item.click(); });
});

// ─── INIT ─────────────────────────────────────────────────────────────────────
renderTeacherGrid('all');
renderTodaySessions();
renderMyRequests();
renderNotifications();
loadLiveTeacherQueries();
loadLiveTeacherNotifications();

  // ─── EXPOSE TO WINDOW ────────────────────────────────────────────────────────
  window.showPanel = showPanel;
  window.signOut = signOut;
  window.showToast = showToast;
  window.setTeacherView = setTeacherView;
  window.renderTeacherGrid = renderTeacherGrid;
  window.renderTodaySessions = renderTodaySessions;
  window.renderMyRequests = renderMyRequests;
  window.renderNotifications = renderNotifications;
  window.loadLiveTeacherRequests = loadLiveTeacherRequests;
})();
