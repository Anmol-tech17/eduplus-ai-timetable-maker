/**
 * admin.js — EduPlus Admin Dashboard Logic
 * Fully integrated with FastAPI backend and Google OR-Tools CP-SAT scheduling engine.
 * Gracefully falls back to demo mock data if the backend is offline.
 */
(function () {
  "use strict";

  // ─── AUTH GUARD (ADMIN & COORDINATOR ROLE-AWARE) ────────────────────────────
  const _adminUser = (() => {
    try {
      const u = JSON.parse(sessionStorage.getItem('eduplus_user') || 'null');
      if (!u) { window.location.href = 'index.html?reason=session_expired'; return null; }
      if (u.role !== 'admin' && u.role !== 'coordinator') {
        window.location.href = 'index.html?reason=unauthorized';
        return null;
      }
      return u;
    } catch (_) { window.location.href = 'index.html?reason=session_expired'; return null; }
  })();
  const _isAdmin = _adminUser?.role === 'admin';
  const _canApprove = _isAdmin || Boolean(_adminUser?.can_approve_timetable);

  if (_adminUser) {
    const displayName = _adminUser.full_name || _adminUser.name || _adminUser.email || 'User';
    const usernameEl = document.getElementById('sidebar-username');
    const avatarEl = document.getElementById('sidebar-avatar');
    const roleEl = document.getElementById('sidebar-role-label');
    if (usernameEl) usernameEl.textContent = displayName;
    if (roleEl) roleEl.textContent = _isAdmin ? 'Administrator' : 'Timetable Coordinator';
    if (avatarEl) {
      avatarEl.textContent = displayName
        .split(' ')
        .map(p => p[0])
        .join('')
        .slice(0, 2)
        .toUpperCase();
    }
    // Hide admin-only navigation section for coordinators (backend still enforces 403)
    const adminNav = document.getElementById('nav-admin-section');
    if (adminNav && !_isAdmin) {
      adminNav.style.display = 'none';
    }
  }

  // ─── DATA & FALLBACK ALIASES ────────────────────────────────────────────────
  const D = window.EduPlusData || {};
  const {
    TEACHERS = [],
    ROOMS = [],
    SUBJECTS = [],
    ENROLLMENT_GROUPS = [],
    MOCK_TIMETABLE_VALID = { id: 'mock-valid', sessions: [], conflicts: [] },
    MOCK_TIMETABLE_CONFLICT = { id: 'mock-conflict', sessions: [], conflicts: [] },
    DEMO_REQUESTS = [],
    TIME_SLOTS = [
      { id: "TS1", label: "08:00 – 09:00", index: 1 },
      { id: "TS2", label: "09:00 – 10:00", index: 2 },
      { id: "TS3", label: "10:00 – 11:00", index: 3 },
      { id: "TS4", label: "11:00 – 12:00", index: 4 },
      { id: "TS5", label: "12:00 – 13:00", index: 5 },
      { id: "TS6", label: "13:00 – 14:00", index: 6 },
      { id: "TS7", label: "14:00 – 15:00", index: 7 },
      { id: "TS8", label: "15:00 – 16:00", index: 8 },
      { id: "TS9", label: "16:00 – 17:00", index: 9 },
      { id: "TS10", label: "17:00 – 18:00", index: 10 },
    ],
    DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
    SUMMARY_STATS = { totalDivisions: 10, totalTeachers: 12, totalRooms: 17, pendingRequests: 2, totalSessions: 27 },
  } = D;

  // ─── LIVE STATE ─────────────────────────────────────────────────────────────
  let _isBackendLive = false;
  let _departments = [];
  let _academicYears = [];
  let _divisions = [];
  let _subjects = [];
  let _teachers = [];
  let _rooms = [];
  let _versions = [];
  let _activeVersion = null; // Full TimetableVersionDetail
  let _selectedCandidateId = null;
  let _pinnedSessionIds = new Set();

  let _currentFilterTeacher = '';
  let _currentFilterRoom = '';
  let _currentFilterYear = '3';
  let _currentFilterDivision = 'A';

  const LUNCH_SLOT = 'TS6';

  // ─── PANEL NAVIGATION ───────────────────────────────────────────────────────
  const PANEL_TITLES = {
    overview: 'Dashboard',
    timetable: 'Timetable Grid',
    generate: 'Generate & Validate',
    conflicts: 'Conflict Report',
    compare: 'Version Comparison & Localized Repair',
    absences: 'Absence Rescheduler',
    data: 'Institutional Data & CSV Import',
    teachers: 'Teachers',
    rooms: 'Rooms & Labs',
    requests: 'Request Inbox',
    queries: 'Query Inbox',
    users: 'Users & Roles',
    audit: 'Audit Logs',
  };

  function showPanel(name) {
    if ((name === 'users' || name === 'audit') && !_isAdmin) {
      showToast('Access denied: Administrator privileges required.', 'error');
      return;
    }

    document.querySelectorAll('.panel').forEach(p => {
      p.classList.add('hidden');
      p.classList.remove('active');
    });
    document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));

    const panel = document.getElementById(`panel-${name}`);
    const navEl = document.getElementById(`nav-${name}`);
    if (panel) {
      panel.classList.remove('hidden');
      panel.classList.add('active');
    }
    if (navEl) navEl.classList.add('active');

    const titleEl = document.getElementById('topbar-title');
    if (titleEl) titleEl.textContent = PANEL_TITLES[name] || name;

    // Render panel content
    if (name === 'timetable') renderCurrentTimetableGrid();
    if (name === 'conflicts') renderConflictPanel();
    if (name === 'compare') renderComparePanel();
    if (name === 'absences') renderAbsencePanel();
    if (name === 'data') loadDataOverview();
    if (name === 'teachers') renderTeachers();
    if (name === 'rooms') renderRooms();
    if (name === 'requests') renderRequests();
    if (name === 'queries') loadLiveQueries();
    if (name === 'generate') renderGeneratePanel();
    if (name === 'users') loadAdminUsers();
    if (name === 'audit') loadAuditLogs();
  }

  // ─── SIGN OUT (SERVER-SIDE TOKEN REVOCATION) ────────────────────────────────
  async function signOut() {
    if (window.EduPlusAPI) {
      await window.EduPlusAPI.logout();
    } else {
      sessionStorage.removeItem('eduplus_user');
      sessionStorage.removeItem('eduplus_token');
    }
    window.location.href = 'index.html';
  }

  // ─── TOAST NOTIFICATIONS ────────────────────────────────────────────────────
  function showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.setAttribute('role', 'alert');
    const icons = { success: '✓', error: '✕', info: 'ℹ', warning: '⚠' };
    toast.innerHTML = `<span>${icons[type] || 'ℹ'}</span><span>${message}</span>`;
    container.appendChild(toast);
    requestAnimationFrame(() => toast.classList.add('show'));
    setTimeout(() => {
      toast.classList.remove('show');
      setTimeout(() => toast.remove(), 350);
    }, 4500);
  }

  // ─── MODAL ──────────────────────────────────────────────────────────────────
  function openModal(title, bodyHTML) {
    const titleEl = document.getElementById('modal-title');
    const bodyEl = document.getElementById('modal-body');
    const modalEl = document.getElementById('session-modal');
    if (titleEl) titleEl.textContent = title;
    if (bodyEl) bodyEl.innerHTML = bodyHTML;
    if (modalEl) modalEl.classList.add('open');
  }
  function closeModal(id) {
    const el = document.getElementById(id);
    if (el) el.classList.remove('open');
  }

  // ─── BACKEND CONNECTIVITY & BOOTSTRAP ────────────────────────────────────────
  async function initBackendConnection() {
    const statusBadge = document.getElementById('backend-status-badge');
    const banner = document.getElementById('backend-connection-banner');
    const bannerText = document.getElementById('connection-banner-text');
    const bannerIcon = document.getElementById('connection-banner-icon');

    try {
      const isLive = await window.EduPlusAPI.isBackendLive();
      if (isLive) {
        _isBackendLive = true;
        if (statusBadge) {
          statusBadge.className = 'badge badge-live';
          statusBadge.innerHTML = '● Live Backend (FastAPI + CP-SAT)';
        }
        if (banner) {
          banner.className = 'proto-banner alert-success';
          banner.style.background = '#f0fdf4';
          banner.style.borderColor = '#86efac';
        }
        if (bannerIcon) bannerIcon.textContent = '⚡';
        if (bannerText) {
          bannerText.innerHTML = `<strong>Live Backend Connected:</strong> FastAPI backend operational on PostgreSQL (Port 5433). CP-SAT constraint engine and validation rules A01–C02 ready.`;
        }

        // Fetch academic data in parallel
        await loadAcademicMetadata();
        await loadTimetableVersions();
        await checkAIStatus();
        await loadLiveRequests();
        await loadLiveQueries();
      } else {
        markOfflineMode();
      }
    } catch (err) {
      console.warn('[EduPlus] Backend check failed, running in fallback mode:', err);
      markOfflineMode();
    }
  }

  function markOfflineMode() {
    _isBackendLive = false;
    const statusBadge = document.getElementById('backend-status-badge');
    const banner = document.getElementById('backend-connection-banner');
    const bannerText = document.getElementById('connection-banner-text');
    const bannerIcon = document.getElementById('connection-banner-icon');

    if (statusBadge) {
      statusBadge.className = 'badge badge-warning';
      statusBadge.innerHTML = '⚠ Backend Offline (Demo Mock)';
    }
    if (banner) {
      banner.className = 'proto-banner alert-warning';
    }
    if (bannerIcon) bannerIcon.textContent = '⚠';
    if (bannerText) {
      bannerText.innerHTML = `<strong>Backend Offline:</strong> FastAPI is currently not reachable at ${window.EduPlusAPI.baseUrl}. Displaying cached prototype demo data.`;
    }
  }

  async function loadAcademicMetadata() {
    try {
      const [deptRes, teachersRes, roomsRes, subjectsRes, yearsRes] = await Promise.all([
        window.EduPlusAPI.getDepartments(1, 10).catch(() => ({ items: [] })),
        window.EduPlusAPI.getTeachers(null, 1, 100).catch(() => ({ items: [] })),
        window.EduPlusAPI.getRooms().catch(() => []),
        window.EduPlusAPI.getSubjects().catch(() => []),
        window.EduPlusAPI.getAcademicYears().catch(() => []),
      ]);

      _departments = deptRes.items || [];
      _teachers = teachersRes.items || [];
      _rooms = Array.isArray(roomsRes) ? roomsRes : (roomsRes.items || []);
      _subjects = Array.isArray(subjectsRes) ? subjectsRes : (subjectsRes.items || []);
      _academicYears = Array.isArray(yearsRes) ? yearsRes : (yearsRes.items || []);

      // Populate department select in generate panel
      const deptSel = document.getElementById('param-department');
      if (deptSel && _departments.length > 0) {
        deptSel.innerHTML = _departments.map(d => `<option value="${d.id}">${d.name} (${d.code})</option>`).join('');
      }

      // Populate academic year select in generate panel
      const aySel = document.getElementById('param-year');
      if (aySel && _academicYears.length > 0) {
        aySel.innerHTML = _academicYears.map(y => `<option value="${y.id}">${y.label || `Year ${y.year_number}`}</option>`).join('');
      }

      // Populate filter dropdowns on timetable grid
      populateGridFilterOptions();
    } catch (err) {
      console.warn('[EduPlus] Metadata load failed:', err);
    }
  }

  function populateGridFilterOptions() {
    const teacherSel = document.getElementById('filter-teacher');
    const roomSel = document.getElementById('filter-room');

    if (teacherSel) {
      teacherSel.innerHTML = '<option value="">All Teachers</option>';
      const tList = _teachers.length > 0 ? _teachers : TEACHERS;
      tList.forEach(t => {
        const opt = document.createElement('option');
        opt.value = t.id;
        opt.textContent = t.short_name || t.shortName || t.name;
        teacherSel.appendChild(opt);
      });
    }

    if (roomSel) {
      roomSel.innerHTML = '<option value="">All Rooms</option>';
      const rList = _rooms.length > 0 ? _rooms : ROOMS;
      rList.forEach(r => {
        const opt = document.createElement('option');
        opt.value = r.id;
        opt.textContent = r.name;
        roomSel.appendChild(opt);
      });
    }
  }

  // ─── TIMETABLE VERSIONS LIFECYCLE ───────────────────────────────────────────
  async function loadTimetableVersions() {
    try {
      const versions = await window.EduPlusAPI.getVersions({ limit: 50 });
      _versions = Array.isArray(versions) ? versions : [];

      const countBadge = document.getElementById('version-count-badge');
      if (countBadge) countBadge.textContent = `${_versions.length} saved`;

      updateVersionDropdowns();

      if (_versions.length > 0) {
        // Find latest published or candidate version
        const published = _versions.find(v => v.status === 'published');
        const selected = published || _versions[0];
        await selectActiveVersion(selected.id);
      } else {
        _activeVersion = null;
        renderCurrentTimetableGrid();
      }
    } catch (err) {
      console.warn('[EduPlus] Failed loading versions:', err);
    }
  }

  function updateVersionDropdowns() {
    const filterVerSel = document.getElementById('filter-version');
    const compASel = document.getElementById('compare-version-a');
    const compBSel = document.getElementById('compare-version-b');
    const repairSel = document.getElementById('repair-source-version');

    const optionsHTML = _versions.map(v => {
      const dateStr = new Date(v.created_at).toLocaleDateString('en-IN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
      const repairTag = v.is_repair ? ' [REPAIR]' : '';
      return `<option value="${v.id}">v${v.version_number}: ${v.label} (${v.status.toUpperCase()}${repairTag}) — ${dateStr}</option>`;
    }).join('');

    if (filterVerSel) filterVerSel.innerHTML = optionsHTML || '<option value="">No versions in DB</option>';
    if (compASel) compASel.innerHTML = optionsHTML || '<option value="">No versions</option>';
    if (compBSel) {
      compBSel.innerHTML = optionsHTML || '<option value="">No versions</option>';
      if (compBSel.options.length > 1) compBSel.selectedIndex = 1;
    }
    if (repairSel) repairSel.innerHTML = optionsHTML || '<option value="">No versions</option>';
  }

  async function selectActiveVersion(versionId) {
    if (!versionId) return;
    try {
      const detail = await window.EduPlusAPI.getVersion(versionId);
      _activeVersion = detail;
      _selectedCandidateId = versionId;

      // Update dropdown selection
      const filterVerSel = document.getElementById('filter-version');
      if (filterVerSel && filterVerSel.value !== versionId) {
        filterVerSel.value = versionId;
      }

      // Update header pills
      const ttPill = document.getElementById('topbar-tt-pill');
      const ttLabel = document.getElementById('topbar-tt-label');
      const gridPill = document.getElementById('grid-status-pill');
      const gridText = document.getElementById('grid-status-text');
      const gridSource = document.getElementById('grid-source-badge');

      const isPub = detail.status === 'published';
      const statusText = `v${detail.version_number} — ${detail.status.toUpperCase()}`;

      if (ttLabel) ttLabel.textContent = statusText;
      if (ttPill) ttPill.className = `status-pill ${isPub ? 'status-published' : 'status-diagnostic'}`;
      if (gridText) gridText.textContent = statusText;
      if (gridPill) gridPill.className = `status-pill ${isPub ? 'status-published' : 'status-diagnostic'}`;
      if (gridSource) {
        gridSource.textContent = `Live DB (${detail.total_sessions} sessions)`;
        gridSource.className = 'badge badge-live';
      }

      // Update conflict badges
      const conflictBadge = document.getElementById('conflict-count-badge');
      if (conflictBadge) conflictBadge.textContent = detail.hard_violations || 0;

      renderCurrentTimetableGrid();
      renderCandidateList();
      renderValidationResultView();
    } catch (err) {
      console.error('[EduPlus] Error fetching version detail:', err);
      showToast(`Failed loading timetable version: ${err.message}`, 'error');
    }
  }

  async function onVersionSelected(versionId) {
    if (!versionId) return;
    await selectActiveVersion(versionId);
  }

  // ─── TIMETABLE GRID RENDERER ────────────────────────────────────────────────
  function sessionCSSClass(type, targetGroup) {
    if (type === 'practical') return 'session-practical';
    if (type === 'tutorial') return 'session-tutorial';
    if (targetGroup && (targetGroup.startsWith('EG_') || ['SUB305', 'SUB306', 'SUB307'].includes(targetGroup))) {
      return 'session-elective';
    }
    return 'session-lecture';
  }

  function renderCurrentTimetableGrid() {
    const grid = document.getElementById('tt-grid');
    if (!grid) return;

    // Use live active version sessions if available, else mock data
    let sessions = [];
    let isLiveGrid = false;
    let isConflict = false;

    if (_isBackendLive && _activeVersion && _activeVersion.sessions) {
      isLiveGrid = true;
      sessions = _activeVersion.sessions.map(s => {
        // Normalise slot code: s.slot_index (1..10) -> "TS" + s.slot_index
        const slotCode = s.slot_index ? `TS${s.slot_index}` : (s.slot || 'TS1');
        return {
          id: s.assignment_id || s.id,
          assignment_id: s.assignment_id,
          day: s.day_name || s.day,
          slot: slotCode,
          slot_index: s.slot_index,
          subjectId: s.subject_id || s.subjectId,
          subjectName: s.subject_name || s.subjectId,
          subjectCode: s.subject_code || s.subject_name || s.subjectId,
          teacherId: s.teacher_id || s.teacherId,
          teacherName: s.teacher_name || s.teacherId,
          roomId: s.room_id || s.roomId,
          roomName: s.room_name || s.roomId,
          type: s.session_type || s.type,
          targetGroup: s.target_group_id || s.targetGroup,
          duration: s.duration_slots || 1,
          isFrozen: !!s.is_frozen || _pinnedSessionIds.has(s.assignment_id),
        };
      });
      isConflict = (_activeVersion.hard_violations || 0) > 0;
    } else {
      sessions = MOCK_TIMETABLE_VALID.sessions;
      isConflict = false;
    }

    const ft = _currentFilterTeacher;
    const fr = _currentFilterRoom;

    // Filter notice
    const filterNotice = document.getElementById('filter-notice');
    if (ft || fr) {
      if (filterNotice) filterNotice.classList.remove('hidden');
      const tText = ft ? `Teacher filter active` : '';
      const rText = fr ? `Room filter active` : '';
      const noticeText = document.getElementById('filter-notice-text');
      if (noticeText) noticeText.textContent = `Showing filtered sessions (${[tText, rText].filter(Boolean).join(', ')}).`;
    } else if (filterNotice) {
      filterNotice.classList.add('hidden');
    }

    // Build map: day -> slot -> [sessions]
    const sessionMap = {};
    DAYS.forEach(day => {
      sessionMap[day] = {};
      TIME_SLOTS.forEach(ts => {
        sessionMap[day][ts.id] = [];
      });
    });

    const filtered = sessions.filter(s => {
      if (s.hidden) return false;
      if (ft && s.teacherId !== ft && s.teacherName !== ft) return false;
      if (fr && s.roomId !== fr && s.roomName !== fr) return false;
      return true;
    });

    filtered.forEach(s => {
      if (sessionMap[s.day] && sessionMap[s.day][s.slot] !== undefined) {
        sessionMap[s.day][s.slot].push(s);
      }
    });

    // Render HTML table
    let html = '';
    html += `<div class="tt-header-cell" role="columnheader">Time</div>`;
    DAYS.forEach(d => {
      html += `<div class="tt-header-cell" role="columnheader">${d}</div>`;
    });

    TIME_SLOTS.forEach(ts => {
      const isLunch = ts.id === LUNCH_SLOT;
      html += `<div class="tt-time-cell" role="rowheader" aria-label="${ts.label}">${ts.label}</div>`;

      DAYS.forEach(day => {
        const slotSessions = sessionMap[day][ts.id] || [];

        if (isLunch && slotSessions.length === 0) {
          html += `<div class="tt-cell lunch-cell" role="cell" aria-label="Lunch break"><div class="tt-lunch-label">🍽 Lunch</div></div>`;
          return;
        }

        if (slotSessions.length === 0) {
          html += `<div class="tt-cell" role="cell"></div>`;
          return;
        }

        const inner = slotSessions.map((s, idx) => {
          const cssClass = sessionCSSClass(s.type, s.targetGroup);
          const pinBadge = s.isFrozen ? `<span title="Pinned session (frozen during repair)" style="font-size:10px;">📌</span> ` : '';
          const labBadge = s.type === 'practical'
            ? `<div class="tt-session-type">⚗ Lab ${s.targetGroup ? String(s.targetGroup).slice(-2) : ''}</div>`
            : `<div class="tt-session-type">${s.type === 'tutorial' ? '✏ Tutorial' : '📖 Lecture'}</div>`;

          const dispSubj = s.subjectCode || s.subjectName || s.subjectId;
          const dispTeacher = s.teacherName || s.teacherId;
          const dispRoom = s.roomName || s.roomId;

          return `
            <div class="tt-session ${cssClass}"
                 role="button" tabindex="0"
                 onclick="showLiveSessionModal('${s.id || idx}', '${day}', '${ts.id}')"
                 aria-label="${dispSubj} ${s.type}">
              ${labBadge}
              <div class="tt-session-code">${pinBadge}${dispSubj}</div>
              <div class="tt-session-teacher">${dispTeacher}</div>
              <div class="tt-session-room">${dispRoom}</div>
            </div>`;
        }).join('');

        html += `<div class="tt-cell" role="cell">${inner}</div>`;
      });
    });

    grid.innerHTML = html;

    const gridNotice = document.getElementById('grid-mode-notice-text');
    if (gridNotice) {
      gridNotice.innerHTML = isLiveGrid
        ? '<strong>Live DB Timetable Version:</strong> Click any session cell to inspect or pin it before localized repair. Filter by Teacher or Room above.'
        : '<strong>Offline Demo Timetable:</strong> Backend is disconnected. Start the FastAPI server to inspect live CP-SAT versions.';
    }
  }

  function showLiveSessionModal(sessionId, day, slotId) {
    if (!_activeVersion || !_activeVersion.sessions) {
      // Fallback to mock session modal
      showSessionModal(sessionId, 'mock');
      return;
    }

    const s = _activeVersion.sessions.find(x => x.assignment_id === sessionId || x.id === sessionId);
    if (!s) return;

    const ts = TIME_SLOTS.find(t => t.id === slotId || t.index === s.slot_index);
    const isFrozen = s.is_frozen || _pinnedSessionIds.has(s.assignment_id);

    const bodyHTML = `
      <table style="font-size: var(--text-sm); width:100%;">
        <tr><td style="padding:6px 0; color:var(--gray-500); width:140px;">Subject</td><td style="font-weight:600;">${s.subject_name || s.subject_code || s.subject_id}</td></tr>
        <tr><td style="padding:6px 0; color:var(--gray-500);">Session Type</td><td><span class="badge ${s.session_type === 'practical' ? 'badge-success' : s.session_type === 'tutorial' ? 'badge-info' : 'badge-brand'}">${s.session_type}</span></td></tr>
        <tr><td style="padding:6px 0; color:var(--gray-500);">Teacher</td><td style="font-weight:600;">${s.teacher_name || s.teacher_id}</td></tr>
        <tr><td style="padding:6px 0; color:var(--gray-500);">Room</td><td style="font-weight:600;">${s.room_name || s.room_id}</td></tr>
        <tr><td style="padding:6px 0; color:var(--gray-500);">Target Group</td><td style="font-weight:600; font-family: var(--font-mono); font-size: var(--text-xs);">${s.target_group_type}: ${s.target_group_id}</td></tr>
        <tr><td style="padding:6px 0; color:var(--gray-500);">Day & Time</td><td style="font-weight:600;">${s.day_name}, ${ts?.label || `Slot ${s.slot_index}`}</td></tr>
        <tr><td style="padding:6px 0; color:var(--gray-500);">Freeze / Pin Status</td><td><span class="badge ${isFrozen ? 'badge-orange' : 'badge-neutral'}">${isFrozen ? '📌 Frozen (Pinned)' : 'Free to Reschedule'}</span></td></tr>
        <tr><td style="padding:6px 0; color:var(--gray-500);">Assignment ID</td><td style="font-family: var(--font-mono); font-size: 11px; color: var(--gray-400);">${s.assignment_id}</td></tr>
      </table>
      <div style="margin-top: 16px; display:flex; gap: 8px;">
        <button class="btn btn-sm ${isFrozen ? 'btn-secondary' : 'btn-orange'}" onclick="toggleSessionPin('${s.assignment_id}')">
          ${isFrozen ? '🔓 Unpin Session' : '📌 Pin Session (Preserve During Repair)'}
        </button>
      </div>
    `;

    openModal(`Session Details — ${s.day_name} ${ts?.label || ''}`, bodyHTML);
  }

  function toggleSessionPin(assignmentId) {
    if (_pinnedSessionIds.has(assignmentId)) {
      _pinnedSessionIds.delete(assignmentId);
      showToast('Session unpinned.', 'info');
    } else {
      _pinnedSessionIds.add(assignmentId);
      showToast('Session pinned! It will be preserved during localized repair.', 'success');
    }
    closeModal('session-modal');
    renderCurrentTimetableGrid();
  }

  // ─── FILTER CONTROLS ────────────────────────────────────────────────────────
  function applyFilters() {
    _currentFilterTeacher = document.getElementById('filter-teacher').value;
    _currentFilterRoom = document.getElementById('filter-room').value;
    _currentFilterYear = document.getElementById('filter-year').value;
    _currentFilterDivision = document.getElementById('filter-division').value;
    renderCurrentTimetableGrid();
  }

  function resetFilters() {
    const ft = document.getElementById('filter-teacher');
    const fr = document.getElementById('filter-room');
    const fy = document.getElementById('filter-year');
    const fd = document.getElementById('filter-division');

    if (ft) ft.value = '';
    if (fr) fr.value = '';
    if (fy) fy.value = '3';
    if (fd) fd.value = 'A';

    _currentFilterTeacher = '';
    _currentFilterRoom = '';
    _currentFilterYear = '3';
    _currentFilterDivision = 'A';
    renderCurrentTimetableGrid();
  }

  // ─── GENERATE PANEL & SOLVER INVOCATION ─────────────────────────────────────
  function renderGeneratePanel() {
    renderCandidateList();
    renderValidationResultView();
    updateApprovalControls();
  }

  function renderCandidateList() {
    const container = document.getElementById('candidates-container');
    if (!container) return;

    if (!_isBackendLive || _versions.length === 0) {
      container.innerHTML = `
        <div class="version-card ${_selectedCandidateId === 'valid' ? 'selected' : ''}" onclick="selectCandidate('valid')">
          <div>
            <div class="version-num">Candidate 1 (Mock)</div>
            <div class="version-meta">Status: COMPLETE &bull; 27 sessions &bull; 0 violations</div>
          </div>
          <span class="status-pill status-published"><span class="status-dot"></span> Valid</span>
        </div>
        <div class="version-card ${_selectedCandidateId === 'conflict' ? 'selected' : ''}" onclick="selectCandidate('conflict')">
          <div>
            <div class="version-num">Candidate 2 (Mock Diagnostic)</div>
            <div class="version-meta">Status: INCOMPLETE &bull; 3 hard violations</div>
          </div>
          <span class="status-pill status-diagnostic"><span class="status-dot"></span> Diagnostic</span>
        </div>`;
      return;
    }

    container.innerHTML = _versions.map(v => {
      const isSelected = _activeVersion && _activeVersion.id === v.id;
      const dateStr = new Date(v.created_at).toLocaleDateString('en-IN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
      const hardViol = v.hard_violations || 0;
      const isPub = v.status === 'published';

      return `
        <div class="version-card ${isSelected ? 'selected' : ''}"
             onclick="selectActiveVersion('${v.id}')"
             role="button" tabindex="0"
             aria-label="Version ${v.version_number}">
          <div>
            <div class="version-num">Version ${v.version_number}: ${v.label}</div>
            <div class="version-meta">${v.total_sessions || 0} sessions &bull; ${hardViol} hard violations &bull; ${dateStr}</div>
          </div>
          <span class="status-pill ${isPub ? 'status-published' : hardViol === 0 ? 'status-published' : 'status-diagnostic'}">
            <span class="status-dot"></span> ${v.status.toUpperCase()}
          </span>
        </div>`;
    }).join('');
  }

  function renderValidationResultView() {
    const subtitle = document.getElementById('validation-subtitle');
    const chip = document.getElementById('validation-status-chip');
    const body = document.getElementById('validation-body');
    const gate = document.getElementById('publish-gate-panel');
    const pubBtn = document.getElementById('btn-publish');

    if (!_activeVersion) {
      if (subtitle) subtitle.textContent = 'No active version selected';
      if (chip) chip.innerHTML = '<span class="badge badge-neutral">No selection</span>';
      if (body) body.innerHTML = '<p class="text-muted">Click "Generate New Timetable" to trigger the CP-SAT engine.</p>';
      if (gate) gate.innerHTML = '';
      if (pubBtn) pubBtn.disabled = true;
      return;
    }

    const v = _activeVersion;
    const hardCount = v.hard_violations || (v.violations ? v.violations.filter(x => x.level === 'A').length : 0);
    const softCount = v.violations ? v.violations.filter(x => x.level !== 'A').length : 0;
    const isOptimal = hardCount === 0;

    if (subtitle) subtitle.textContent = `v${v.version_number}: ${v.label}`;

    if (chip) {
      chip.innerHTML = isOptimal
        ? `<span class="solver-status solver-feasible">✓ 0 Hard Violations</span>`
        : `<span class="solver-status solver-infeasible">⛔ ${hardCount} Hard Violations</span>`;
    }

    if (body) {
      body.innerHTML = `
        <div class="alert ${isOptimal ? 'alert-success' : 'alert-error'}" style="margin-bottom:12px;">
          <span class="alert-icon">${isOptimal ? '✓' : '⛔'}</span>
          <span>
            <strong>${isOptimal ? 'Valid & Publication Eligible' : 'Violations Detected'}</strong>: 
            ${v.total_sessions} scheduled sessions. ${hardCount} Level A violations. ${softCount} soft quality warnings.
          </span>
        </div>
        <table style="font-size: var(--text-xs); width:100%;">
          <tr><td style="color:var(--gray-500);padding:4px 0;">Version ID</td><td style="font-family:var(--font-mono); font-size:10px;">${v.id}</td></tr>
          <tr><td style="color:var(--gray-500);padding:4px 0;">Status</td><td style="font-weight:700;">${v.status.toUpperCase()}</td></tr>
          <tr><td style="color:var(--gray-500);padding:4px 0;">Total Sessions</td><td style="font-weight:600;">${v.total_sessions}</td></tr>
          <tr><td style="color:var(--gray-500);padding:4px 0;">Hard Violations (Level A)</td><td style="font-weight:700; color: ${hardCount === 0 ? 'var(--success-500)' : 'var(--error-500)'};">${hardCount}</td></tr>
          <tr><td style="color:var(--gray-500);padding:4px 0;">Soft Warnings (Level B/C)</td><td style="font-weight:600;">${softCount}</td></tr>
          <tr><td style="color:var(--gray-500);padding:4px 0;">Is Localized Repair</td><td>${v.is_repair ? '<span class="badge badge-orange">Yes (Pinned Base)</span>' : 'Standard'}</td></tr>
        </table>
      `;
    }

    if (gate) {
      if (!isOptimal) {
        gate.innerHTML = `
          <div class="publish-gate" style="margin-top: 12px;" role="alert">
            <div class="publish-gate-title">🔒 Publication Blocked — Level A Violations</div>
            <p style="font-size: var(--text-xs); color: #7f1d1d; margin-top:4px;">
              Hard constraints cannot be relaxed or published. Run localized repair to resolve remaining conflicts.
            </p>
          </div>`;
      } else {
        gate.innerHTML = '';
      }
    }

    if (pubBtn) {
      pubBtn.disabled = !isOptimal;
      pubBtn.style.opacity = isOptimal ? '1' : '0.5';
    }
  }

  async function triggerRealGeneration(options = {}) {
    if (!_isBackendLive) {
      simulateGenerate();
      return;
    }

    const btn = document.getElementById('btn-generate-new');
    const icon = document.getElementById('gen-btn-icon');
    const text = document.getElementById('gen-btn-text');

    const deptId = document.getElementById('param-department')?.value || (_departments[0]?.id);
    const ayId = document.getElementById('param-year')?.value;
    const label = document.getElementById('param-label')?.value || 'AY2026-27 Sem 5 - Automated Schedule';
    const timeout = parseInt(document.getElementById('param-timeout')?.value || '30', 10);
    const checkSoft = document.getElementById('param-check-soft')?.checked ?? true;
    const confirmedConstraints = options.confirmed_constraints || _pendingConfirmedConstraints || null;

    if (!deptId) {
      showToast('Please select a department.', 'warning');
      return;
    }

    btn.classList.add('loading');
    btn.disabled = true;
    if (icon) icon.innerHTML = '<span class="spinner">⟳</span>';
    if (text) text.textContent = 'Solving with CP-SAT…';

    try {
      const payload = {
        department_id: deptId,
        academic_year_ids: ayId ? [ayId] : null,
        label: label,
        academic_year_code: "2026-27",
        semester: 1,
        time_limit_seconds: Math.max(5, Math.min(300, timeout)),
        check_soft_constraints: checkSoft,
        confirmed_constraints: confirmedConstraints,
      };

      const result = await window.EduPlusAPI.generateTimetable(payload);

      showToast(`CP-SAT solver finished in ${result.solver_time_ms}ms with status ${result.status}! (${result.total_sessions} sessions)`, 'success');
      _pendingConfirmedConstraints = null;

      // Refresh versions list and select the new one
      await loadTimetableVersions();
      if (result.version_id) {
        await selectActiveVersion(result.version_id);
      }
    } catch (err) {
      console.error('[EduPlus] Generation failed:', err);
      showToast(`Generation failed: ${err.message}`, 'error');
    } finally {
      btn.classList.remove('loading');
      btn.disabled = false;
      if (icon) icon.textContent = '⚙';
      if (text) text.textContent = 'Generate New Timetable';
    }
  }

  async function publishCurrentCandidate() {
    if (!_isBackendLive) {
      simulatePublish();
      return;
    }

    if (!_activeVersion) {
      showToast('No active version selected for publication.', 'warning');
      return;
    }

    if ((_activeVersion.hard_violations || 0) > 0) {
      showToast('Cannot publish version with unresolved Level A hard violations.', 'error');
      return;
    }

    try {
      const updated = await window.EduPlusAPI.publishVersion(_activeVersion.id);
      showToast(`Timetable Version ${updated.version_number} (${updated.label}) published successfully!`, 'success');
      await loadTimetableVersions();
      await selectActiveVersion(_activeVersion.id);
    } catch (err) {
      console.error('[EduPlus] Publish failed:', err);
      showToast(`Publish failed: ${err.message}`, 'error');
    }
  }

  async function revalidateActiveVersion() {
    if (!_isBackendLive || !_activeVersion) {
      showToast('Backend is offline or no active version loaded.', 'warning');
      return;
    }

    try {
      const res = await window.EduPlusAPI.validateTimetable({
        version_id: _activeVersion.id,
        check_soft: true,
      });

      showToast(`Re-validated v${_activeVersion.version_number}: ${res.hard_violations} hard, ${res.soft_violations} soft violations.`, res.hard_violations === 0 ? 'success' : 'warning');

      await selectActiveVersion(_activeVersion.id);
      showPanel('conflicts');
    } catch (err) {
      console.error('[EduPlus] Validation failed:', err);
      showToast(`Validation failed: ${err.message}`, 'error');
    }
  }

  // ─── CONFLICT REPORT PANEL ──────────────────────────────────────────────────
  function renderConflictPanel() {
    const list = document.getElementById('conflict-list');
    const summary = document.getElementById('conflict-summary');
    if (!list || !summary) return;

    let violations = [];
    if (_isBackendLive && _activeVersion && _activeVersion.violations) {
      violations = _activeVersion.violations;
    } else {
      // Mock diagnostic fallback
      violations = (MOCK_TIMETABLE_CONFLICT.conflicts || []).map(c => ({
        rule_id: c.ruleId,
        level: c.level,
        severity: c.severity,
        description: c.description,
        affected_session_ids: c.affectedSessions || [],
        affected_entity_ids: [],
        suggestion: c.note || null,
      }));
    }

    const errors = violations.filter(v => v.level === 'A' || v.severity === 'error');
    const warnings = violations.filter(v => v.level !== 'A' && v.severity !== 'error');

    // Summary panel
    summary.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-size: var(--text-sm); font-weight:600;">Hard Violations (Level A)</span>
        <span class="badge ${errors.length > 0 ? 'badge-error' : 'badge-success'}">${errors.length}</span>
      </div>
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span style="font-size: var(--text-sm); font-weight:600;">Policy &amp; Quality Warnings (Level B/C)</span>
        <span class="badge badge-warning">${warnings.length}</span>
      </div>
      <div class="divider" style="margin: 8px 0;"></div>
      ${errors.length > 0 ? `
        <div class="publish-gate">
          <div class="publish-gate-title">🔒 Publication Blocked</div>
          <ul class="publish-gate-reasons">
            ${errors.map(e => `<li>${e.rule_id}: ${e.description}</li>`).join('')}
          </ul>
          <div style="font-size: var(--text-xs); color: #7f1d1d; margin-top: 4px;">
            Level A violations must be resolved before publication.
          </div>
        </div>` : `
        <div class="alert alert-success" style="margin-top: 8px;">
          <span>✓ No hard violations. Schedule satisfies all institutional constraints.</span>
        </div>`
      }
    `;

    // Violations list
    if (violations.length === 0) {
      list.innerHTML = `
        <div class="alert alert-success" role="note">
          <span class="alert-icon">✓</span>
          <div>
            <strong>0 Conflicts Detected:</strong> The active timetable version satisfies all Level A hard constraints and Level B/C policies.
          </div>
        </div>`;
      return;
    }

    list.innerHTML = violations.map(v => {
      const isHard = v.level === 'A' || v.severity === 'error';
      return `
        <div class="conflict-item ${isHard ? 'conflict-error' : 'conflict-warning'}" role="article">
          <div class="conflict-header">
            <div>
              <div class="conflict-rule">Rule ${v.rule_id} &bull; Level ${v.level}</div>
              <div class="conflict-title">${isHard ? '⛔' : '⚠'} ${v.rule_id} — ${isHard ? 'Hard Constraint Violation' : 'Policy Warning'}</div>
            </div>
            <span class="badge ${isHard ? 'badge-error' : 'badge-warning'}">
              ${isHard ? 'Blocking' : 'Soft'}
            </span>
          </div>
          <div class="conflict-desc">${v.description}</div>
          ${v.suggestion ? `<div style="font-size: var(--text-xs); color: var(--gray-600); margin-top: 6px; font-style: italic;">💡 Suggestion: ${v.suggestion}</div>` : ''}
          ${(v.affected_session_ids && v.affected_session_ids.length > 0) ? `
            <div style="font-size: 10px; color: var(--gray-500); margin-top: 6px; font-family: var(--font-mono);">
              Affected sessions: ${v.affected_session_ids.join(', ')}
            </div>` : ''}
        </div>`;
    }).join('');
  }

  // ─── VERSION COMPARISON & DIFF ENGINE ───────────────────────────────────────
  function renderComparePanel() {
    updateVersionDropdowns();
  }

  async function runVersionComparison() {
    const verA = document.getElementById('compare-version-a')?.value;
    const verB = document.getElementById('compare-version-b')?.value;

    if (!verA || !verB) {
      showToast('Please select both Version A and Version B to compare.', 'warning');
      return;
    }

    if (verA === verB) {
      showToast('Version A and Version B are the same version.', 'info');
    }

    const btn = document.getElementById('btn-run-compare');
    if (btn) btn.disabled = true;

    try {
      const comp = await window.EduPlusAPI.compareVersions(verA, verB, true);

      // Show stats cards
      const statsContainer = document.getElementById('compare-stats');
      const diffCard = document.getElementById('compare-diff-card');
      const diffSubtitle = document.getElementById('compare-diff-subtitle');
      const tbody = document.getElementById('compare-diff-tbody');

      if (statsContainer) statsContainer.style.display = 'grid';
      if (diffCard) diffCard.style.display = 'block';

      document.getElementById('diff-added-count').textContent = comp.added;
      document.getElementById('diff-moved-count').textContent = comp.moved;
      document.getElementById('diff-removed-count').textContent = comp.removed;
      document.getElementById('diff-unchanged-count').textContent = comp.unchanged;

      if (diffSubtitle) {
        diffSubtitle.textContent = `Version A: ${comp.total_sessions_a} sessions ➔ Version B: ${comp.total_sessions_b} sessions (${comp.diffs.length} total changes)`;
      }

      if (tbody) {
        if (!comp.diffs || comp.diffs.length === 0) {
          tbody.innerHTML = `<tr><td colspan="5" style="text-align:center; padding: 24px; color: var(--gray-500);">No session differences found between these two versions.</td></tr>`;
        } else {
          tbody.innerHTML = comp.diffs.map(d => {
            const badgeClass = d.change_type === 'added' ? 'diff-added'
              : d.change_type === 'removed' ? 'diff-removed'
              : d.change_type === 'moved' ? 'diff-moved' : 'diff-same';

            return `
              <tr>
                <td><span class="diff-badge ${badgeClass}">${d.change_type.toUpperCase()}</span></td>
                <td><code style="font-size:11px;">${d.assignment_id}</code> (${d.session_type})</td>
                <td><code>${d.teacher_id}</code></td>
                <td>${d.day_a ? `${d.day_a} Slot ${d.slot_a} (${d.room_a})` : '—'}</td>
                <td>${d.day_b ? `<strong>${d.day_b} Slot ${d.slot_b}</strong> (${d.room_b})` : '—'}</td>
              </tr>`;
          }).join('');
        }
      }

      showToast(`Comparison complete: ${comp.added} added, ${comp.moved} moved, ${comp.removed} removed.`, 'success');
    } catch (err) {
      console.error('[EduPlus] Comparison failed:', err);
      showToast(`Comparison failed: ${err.message}`, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ─── LOCALIZED REPAIR ───────────────────────────────────────────────────────
  async function runLocalizedRepair() {
    const sourceVerId = document.getElementById('repair-source-version')?.value;
    const label = document.getElementById('repair-label')?.value || 'AY2026-27 Sem 5 - Repaired Schedule';

    if (!sourceVerId) {
      showToast('Please select a source version to repair.', 'warning');
      return;
    }

    const btn = document.getElementById('btn-run-repair');
    if (btn) {
      btn.disabled = true;
      btn.textContent = 'Repairing with CP-SAT…';
    }

    try {
      const payload = {
        source_version_id: sourceVerId,
        label: label,
        affected_assignment_ids: null, // solver repairs unfrozen while preserving pinned
        time_limit_seconds: 45,
      };

      const result = await window.EduPlusAPI.repairTimetable(payload);

      showToast(`Localized repair complete! Created new repair version in ${result.solver_time_ms}ms with status ${result.status}.`, 'success');

      await loadTimetableVersions();
      if (result.version_id) {
        await selectActiveVersion(result.version_id);
        showPanel('timetable');
      }
    } catch (err) {
      console.error('[EduPlus] Repair failed:', err);
      showToast(`Localized repair failed: ${err.message}`, 'error');
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = '🔧 Run Localized Repair';
      }
    }
  }

  // ─── TEACHERS & ROOMS TABLES ────────────────────────────────────────────────
  function renderTeachers() {
    const tbody = document.getElementById('teachers-tbody');
    if (!tbody || tbody.children.length > 0) return;

    const tList = _teachers.length > 0 ? _teachers : TEACHERS;
    tbody.innerHTML = tList.map(t => {
      const specs = t.specializations || [];
      return `
        <tr>
          <td><code style="font-size: var(--text-xs); color: var(--gray-500);">${t.id}</code></td>
          <td><strong>${t.name}</strong></td>
          <td>${t.designation || 'Faculty'}</td>
          <td>${specs.map(s => `<span class="badge badge-neutral" style="margin-right:2px;">${s}</span>`).join('') || '<span class="text-muted">—</span>'}</td>
          <td><span class="badge badge-brand">${t.weekly_workload_cap || 16} hrs cap</span></td>
        </tr>`;
    }).join('');
  }

  function renderRooms() {
    const classroomsTbody = document.getElementById('classrooms-tbody');
    const labsTbody = document.getElementById('labs-tbody');

    const rList = _rooms.length > 0 ? _rooms : ROOMS;

    if (classroomsTbody && classroomsTbody.children.length === 0) {
      const classrooms = rList.filter(r => r.type === 'classroom');
      classroomsTbody.innerHTML = classrooms.map(r => `
        <tr>
          <td><code style="font-size: var(--text-xs);">${r.id}</code></td>
          <td>${r.name}</td>
          <td>${r.capacity}</td>
          <td>Floor ${r.floor || 1}</td>
          <td><span class="badge badge-brand">Classroom</span></td>
        </tr>`).join('');
    }

    if (labsTbody && labsTbody.children.length === 0) {
      const labs = rList.filter(r => r.type === 'laboratory');
      labsTbody.innerHTML = labs.map(r => `
        <tr>
          <td><code style="font-size: var(--text-xs);">${r.id}</code></td>
          <td>${r.name}</td>
          <td>${r.capacity}</td>
          <td>Floor ${r.floor || 1}</td>
          <td><span class="badge badge-orange">Laboratory</span></td>
        </tr>`).join('');
    }
  }

  function showRoomTab(tab) {
    ['classrooms', 'labs'].forEach(t => {
      const panel = document.getElementById(`rooms-tab-${t}`);
      const btn = document.getElementById(`tab-${t}`);
      if (panel) {
        panel.classList.toggle('active', t === tab);
        panel.classList.toggle('hidden', t !== tab);
      }
      if (btn) {
        btn.classList.toggle('active', t === tab);
        btn.setAttribute('aria-selected', String(t === tab));
      }
    });
  }

  // ─── REQUEST INBOX ──────────────────────────────────────────────────────────
  // Live mode: reads/reviews real teacher requests via /api/v1/requests (the
  // backend enforces department isolation for coordinators). Demo mode (backend
  // offline) keeps the original local-only behaviour.
  let _requests = [...DEMO_REQUESTS];
  let _requestsAreLive = false;
  let _reviewInFlight = false;

  // Escape user-supplied text before it goes into innerHTML (teacher-typed
  // reasons are untrusted and are displayed to admins/coordinators).
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, ch => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
    ));
  }

  // Backend timestamps are naive UTC (no "Z"); without it the browser would
  // read them as local time and show the wrong hour.
  function parseServerDate(value) {
    if (!value) return null;
    const str = String(value);
    return new Date(/([zZ]|[+-]\d{2}:?\d{2})$/.test(str) ? str : str + 'Z');
  }

  function formatRequestDate(value) {
    const d = parseServerDate(value);
    if (!d || isNaN(d)) return '';
    return d.toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  }

  function normalizeLiveRequest(r) {
    const when = [r.day_name, r.time_slot_code].filter(Boolean).join(' · ');
    const typeLabel = r.request_type.charAt(0).toUpperCase() + r.request_type.slice(1);
    return {
      id: r.id,
      type: r.request_type,
      submitterName: r.teacher_name || 'Unknown teacher',
      subject: typeLabel + (when ? ` — ${when}` : ''),
      details: r.reason,
      status: r.status,
      reviewComment: r.review_comment || '',
      submittedAt: r.created_at,
    };
  }

  function updateRequestsBanner() {
    const text = document.getElementById('requests-mode-text');
    const banner = document.getElementById('requests-mode-banner');
    if (!text) return;
    if (_requestsAreLive) {
      if (banner) banner.className = 'alert alert-success';
      text.innerHTML = '<strong>Live requests.</strong> Approve/Reject is saved to the backend and recorded in the audit log. ' +
        'The decision is shown to the teacher; to actually move a session, use <em>Version Comparison &amp; Repair</em>.';
    } else {
      if (banner) banner.className = 'alert alert-info';
      text.innerHTML = '<strong>Demo requests only.</strong> The backend is not connected, so Approve/Reject here update local demo state only.';
    }
  }

  async function loadLiveRequests() {
    if (!_isBackendLive || !window.EduPlusAPI) return;
    try {
      const items = await window.EduPlusAPI.getTeacherRequests();
      _requests = (Array.isArray(items) ? items : []).map(normalizeLiveRequest);
      _requestsAreLive = true;
      updateRequestsBanner();
      renderRequests();
    } catch (err) {
      console.warn('[EduPlus] Failed loading live teacher requests:', err);
      showToast(`Could not load teacher requests: ${esc(err.message)}`, 'error');
    }
  }

  function renderRequests() {
    const list = document.getElementById('requests-list');
    const pending = _requests.filter(r => r.status === 'pending');

    const badge = document.getElementById('request-count-badge');
    if (badge) badge.textContent = pending.length;
    const statReq = document.getElementById('stat-requests');
    if (statReq) statReq.textContent = pending.length;
    const reviewBtn = document.getElementById('btn-review-requests');
    if (reviewBtn) reviewBtn.textContent = `📬 Review Teacher Requests (${pending.length} pending)`;

    if (!list) return;

    if (_requests.length === 0) {
      list.innerHTML = `<div class="card-body"><div class="empty-state"><div class="empty-state-icon">📭</div><div class="empty-state-title">No teacher requests yet</div></div></div>`;
      return;
    }

    // Pending first; otherwise keep server order (newest first).
    const ordered = [..._requests].sort((a, b) => (a.status === 'pending' ? 0 : 1) - (b.status === 'pending' ? 0 : 1));

    list.innerHTML = ordered.map(r => `
      <div class="request-item" id="req-item-${esc(r.id)}">
        <div class="request-dot dot-${esc(r.status)}"></div>
        <div style="flex:1;">
          <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
            <span class="request-type-badge badge ${r.type === 'reschedule' ? 'badge-brand' : 'badge-info'}">${esc(r.type)}</span>
            <span style="font-size: var(--text-xs); color: var(--gray-500);">from ${esc(r.submitterName)}</span>
            ${r.submittedAt ? `<span style="font-size: var(--text-xs); color: var(--gray-400);">🕒 ${esc(formatRequestDate(r.submittedAt))}</span>` : ''}
          </div>
          <div class="request-subject">${esc(r.subject)}</div>
          <div class="request-details">${esc(r.details)}</div>
          ${r.status === 'pending' ? `
            <div style="display:flex; gap: 8px; margin-top: 10px;">
              <button class="btn btn-success btn-sm" onclick="handleRequest('${esc(r.id)}','approved')">✓ Approve</button>
              <button class="btn btn-danger btn-sm" onclick="handleRequest('${esc(r.id)}','rejected')">✕ Reject</button>
            </div>` : `
            <div style="margin-top: 8px;">
              <span class="status-pill ${r.status === 'approved' ? 'status-published' : 'status-diagnostic'}">
                <span class="status-dot"></span> ${esc(r.status.toUpperCase())}
              </span>
              ${r.reviewComment ? `<div class="request-details" style="margin-top:6px;"><em>Review note:</em> ${esc(r.reviewComment)}</div>` : ''}
            </div>`
          }
        </div>
      </div>`).join('');
  }

  async function handleRequest(id, action) {
    const req = _requests.find(r => String(r.id) === String(id));
    if (!req) return;

    // Demo mode: original local-only behaviour.
    if (!_requestsAreLive) {
      req.status = action;
      renderRequests();
      showToast(`Request "${esc(req.subject)}" ${action}.`, action === 'approved' ? 'success' : 'warning');
      return;
    }

    if (_reviewInFlight) return;
    const promptText = action === 'rejected'
      ? 'Reason for rejecting (optional, shown to the teacher):'
      : 'Note for the teacher (optional):';
    const input = window.prompt(promptText, '');
    if (input === null) return; // user cancelled
    const comment = input.trim();
    if (comment.length > 500) {
      showToast('Review note must be 500 characters or fewer.', 'error');
      return;
    }

    _reviewInFlight = true;
    try {
      await window.EduPlusAPI.reviewTeacherRequest(id, action, comment || null);
      showToast(`Request ${action}.`, action === 'approved' ? 'success' : 'warning');
    } catch (err) {
      // e.g. 409 if another reviewer already handled it, 403 if out of department.
      showToast(`Could not ${action === 'approved' ? 'approve' : 'reject'} request: ${esc(err.message)}`, 'error');
    } finally {
      _reviewInFlight = false;
      await loadLiveRequests(); // always resync with the server
    }
  }

  // ─── QUERY INBOX ────────────────────────────────────────────────────────────
  // Questions from teachers/students, answered by a coordinator (own department)
  // or an admin. Needs the live backend; there is no offline demo data.
  let _queries = [];
  let _queryInFlight = false;

  async function loadLiveQueries() {
    if (!_isBackendLive || !window.EduPlusAPI) { renderQueries(); return; }
    try {
      const items = await window.EduPlusAPI.getQueries();
      _queries = Array.isArray(items) ? items : [];
      renderQueries();
    } catch (err) {
      console.warn('[EduPlus] Failed loading queries:', err);
      showToast(`Could not load queries: ${esc(err.message)}`, 'error');
    }
  }

  function renderQueries() {
    const list = document.getElementById('queries-list');
    const open = _queries.filter(q => q.status === 'open');
    const badge = document.getElementById('query-count-badge');
    if (badge) badge.textContent = open.length;
    if (!list) return;

    if (!_isBackendLive) {
      list.innerHTML = `<div class="card-body"><div class="empty-state"><div class="empty-state-icon">🔌</div><div class="empty-state-title">Backend not connected</div><div class="empty-state-desc">Teacher and student queries are only available when the backend is running.</div></div></div>`;
      return;
    }
    if (_queries.length === 0) {
      list.innerHTML = `<div class="card-body"><div class="empty-state"><div class="empty-state-icon">📭</div><div class="empty-state-title">No queries yet</div></div></div>`;
      return;
    }

    const ordered = [..._queries].sort((a, b) => (a.status === 'open' ? 0 : 1) - (b.status === 'open' ? 0 : 1));
    list.innerHTML = ordered.map(q => `
      <div class="request-item" id="query-item-${esc(q.id)}">
        <div class="request-dot dot-${q.status === 'open' ? 'pending' : 'approved'}"></div>
        <div style="flex:1;">
          <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
            <span class="request-type-badge badge ${q.submitter_role === 'teacher' ? 'badge-brand' : 'badge-info'}">${esc(q.submitter_role)}</span>
            <span class="badge">${esc(q.category)}</span>
            <span style="font-size: var(--text-xs); color: var(--gray-500);">from ${esc(q.submitter_name || 'Unknown')}</span>
            <span style="font-size: var(--text-xs); color: var(--gray-400);">🕒 ${esc(formatRequestDate(q.created_at))}</span>
          </div>
          <div class="request-details" style="white-space: pre-wrap;">${esc(q.message)}</div>
          ${q.status === 'open' ? `
            <div style="margin-top: 10px;">
              <button class="btn btn-primary btn-sm" onclick="answerQuery('${esc(q.id)}')">✎ Answer</button>
            </div>` : `
            <div style="margin-top: 8px;">
              <span class="status-pill status-published"><span class="status-dot"></span> ANSWERED</span>
              <div class="request-details" style="margin-top:6px; white-space: pre-wrap;"><em>Reply:</em> ${esc(q.response || '')}</div>
            </div>`}
        </div>
      </div>`).join('');
  }

  async function answerQuery(id) {
    if (!_isBackendLive || _queryInFlight) return;
    const input = window.prompt('Your reply (shown to the person who asked):', '');
    if (input === null) return; // cancelled
    const text = input.trim();
    if (!text) { showToast('Reply cannot be empty.', 'error'); return; }
    if (text.length > 2000) { showToast('Reply must be 2000 characters or fewer.', 'error'); return; }

    _queryInFlight = true;
    try {
      await window.EduPlusAPI.respondToQuery(id, text);
      showToast('Reply sent.', 'success');
    } catch (err) {
      // e.g. 409 if someone else already answered, 403 if out of department.
      showToast(`Could not send reply: ${esc(err.message)}`, 'error');
    } finally {
      _queryInFlight = false;
      await loadLiveQueries(); // always resync with the server
    }
  }

  // ─── LEGACY / FALLBACK SIMULATION STUBS ──────────────────────────────────────
  function selectCandidate(which) {
    _selectedCandidateId = which;
    const candValid = document.getElementById('candidate-valid');
    const candConflict = document.getElementById('candidate-conflict');
    if (candValid) candValid.classList.toggle('selected', which === 'valid');
    if (candConflict) candConflict.classList.toggle('selected', which === 'conflict');

    const subtitle = document.getElementById('validation-subtitle');
    const chip = document.getElementById('validation-status-chip');
    const body = document.getElementById('validation-body');
    const pubBtn = document.getElementById('btn-publish');

    if (which === 'valid') {
      if (subtitle) subtitle.textContent = 'Candidate 1 — Valid';
      if (chip) chip.innerHTML = '<span class="solver-status solver-feasible">✓ All checks passed</span>';
      if (body) {
        body.innerHTML = `
          <div class="alert alert-success" style="margin-bottom:12px;">
            <span>✓ Candidate passes all checks. 27 sessions placed. 0 hard violations.</span>
          </div>`;
      }
      if (pubBtn) pubBtn.disabled = false;
    } else {
      if (subtitle) subtitle.textContent = 'Candidate 2 — Diagnostic';
      if (chip) chip.innerHTML = '<span class="solver-status solver-infeasible">⛔ Violations found</span>';
      if (body) {
        body.innerHTML = `
          <div class="alert alert-error" style="margin-bottom:12px;">
            <span>⛔ Candidate contains 3 hard violations (Level A).</span>
          </div>`;
      }
      if (pubBtn) pubBtn.disabled = true;
    }
  }

  function simulateGenerate() {
    const btn = document.getElementById('btn-generate-new');
    const icon = document.getElementById('gen-btn-icon');
    const text = document.getElementById('gen-btn-text');
    if (btn) btn.classList.add('loading');
    if (icon) icon.innerHTML = '<span class="spinner">⟳</span>';
    if (text) text.textContent = 'Simulating…';

    setTimeout(() => {
      if (btn) btn.classList.remove('loading');
      if (icon) icon.textContent = '⚙';
      if (text) text.textContent = 'Generate New Timetable';
      showToast('Mock candidate loaded (backend offline).', 'info');
      selectCandidate('valid');
    }, 1200);
  }

  function simulatePublish() {
    showToast('Mock publish complete (backend offline).', 'info');
  }

  // ─── OVERVIEW STATS ─────────────────────────────────────────────────────────
  function initOverview() {
    const divEl = document.getElementById('stat-divisions');
    const tchrEl = document.getElementById('stat-teachers');
    const rmEl = document.getElementById('stat-rooms');
    const sessEl = document.getElementById('overview-sessions');

    if (divEl) divEl.textContent = SUMMARY_STATS.totalDivisions;
    if (tchrEl) tchrEl.textContent = SUMMARY_STATS.totalTeachers;
    if (rmEl) rmEl.textContent = SUMMARY_STATS.totalRooms;
    if (sessEl) sessEl.textContent = SUMMARY_STATS.totalSessions;
  }

  // ─── PHASE 5: AI NATURAL-LANGUAGE SCHEDULING ASSISTANT ──────────────────────
  let _lastInterpretedResponse = null;
  let _pendingConfirmedConstraints = null;

  async function checkAIStatus() {
    const badge = document.getElementById('ai-status-badge');
    if (!badge) return;
    try {
      if (!_isBackendLive) {
        badge.textContent = 'AI: Offline Demo Mode';
        badge.className = 'badge badge-neutral';
        return;
      }
      const status = await window.EduPlusAPI.getAIStatus();
      if (status && status.is_available) {
        badge.textContent = `AI: ${status.provider.includes('gemini') ? 'Gemini Online' : 'Active (Local Grounded)'}`;
        badge.className = 'badge badge-brand';
      } else {
        badge.textContent = 'AI: Standby';
        badge.className = 'badge badge-neutral';
      }
    } catch (_) {
      badge.textContent = 'AI: Standby';
      badge.className = 'badge badge-neutral';
    }
  }

  function setAIPrompt(text) {
    const textarea = document.getElementById('ai-prompt-input');
    if (textarea) {
      textarea.value = text;
      textarea.focus();
    }
  }

  function clearAIPrompt() {
    const textarea = document.getElementById('ai-prompt-input');
    if (textarea) textarea.value = '';
    const preview = document.getElementById('ai-preview-container');
    if (preview) {
      preview.style.display = 'none';
      preview.innerHTML = '';
    }
    _lastInterpretedResponse = null;
    _pendingConfirmedConstraints = null;
  }

  async function interpretAIPrompt() {
    const input = document.getElementById('ai-prompt-input');
    const prompt = input?.value?.trim();
    if (!prompt) {
      showToast('Please enter a scheduling instruction.', 'warning');
      return;
    }

    const btn = document.getElementById('btn-ai-interpret');
    const origHtml = btn ? btn.innerHTML : '';
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner">⟳</span> Interpreting…';
    }

    const deptId = document.getElementById('param-department')?.value || (_departments[0]?.id);
    const ayId = document.getElementById('param-year')?.value;

    try {
      const response = await window.EduPlusAPI.interpretPrompt(prompt, deptId, ayId);
      _lastInterpretedResponse = response;
      renderAIInterpretationPreview(response);
    } catch (err) {
      console.error('[EduPlus AI] Interpretation failed:', err);
      showToast(`AI Interpretation failed: ${err.message}`, 'error');
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
    }
  }

  function renderAIInterpretationPreview(data) {
    const container = document.getElementById('ai-preview-container');
    if (!container) return;

    if (!data.constraints || data.constraints.length === 0) {
      container.style.display = 'block';
      container.innerHTML = `
        <div class="alert alert-info" style="font-size: var(--text-sm);">
          <strong>No constraints detected.</strong> ${data.summary || 'Try phrasing with specific teacher names or time slots.'}
        </div>
      `;
      return;
    }

    let constraintsHtml = '';
    data.constraints.forEach((c, idx) => {
      const levelBadge = c.level === 'HARD'
        ? '<span class="badge badge-error">Level A (Hard)</span>'
        : '<span class="badge badge-brand">Level C (Soft)</span>';

      const statusBadge = !c.is_supported
        ? '<span class="badge badge-warning">Unsupported Policy</span>'
        : c.is_ambiguous
        ? '<span class="badge badge-warning">Ambiguous Entity</span>'
        : '<span class="badge badge-success">Grounded &amp; Supported</span>';

      const isChecked = c.is_supported && !c.is_ambiguous ? 'checked' : 'disabled';

      constraintsHtml += `
        <div style="padding: 10px; border: 1px solid var(--gray-200); border-radius: var(--radius-md); background: #ffffff; display: flex; flex-direction: column; gap: 6px;">
          <div style="display: flex; justify-content: space-between; align-items: center;">
            <div style="display: flex; align-items: center; gap: 8px;">
              <input type="checkbox" id="ai-c-check-${idx}" data-idx="${idx}" ${isChecked} style="cursor: pointer;" />
              <label for="ai-c-check-${idx}" style="font-weight: 600; font-size: var(--text-sm); cursor: pointer;">
                ${c.target_name ? c.target_name : c.category.replace(/_/g, ' ').toUpperCase()}
              </label>
            </div>
            <div style="display: flex; gap: 4px;">
              ${levelBadge}
              ${statusBadge}
            </div>
          </div>
          <p style="font-size: var(--text-xs); color: var(--gray-700); margin: 0;">${c.description}</p>
          ${c.support_rationale ? `<p style="font-size: var(--text-xs); color: var(--orange-600); margin: 0; background: var(--orange-100); padding: 4px 8px; border-radius: 4px;">ℹ ${c.support_rationale}</p>` : ''}
          ${c.clarification_needed ? `<p style="font-size: var(--text-xs); color: var(--warning-600); margin: 0;">⚠ ${c.clarification_needed}</p>` : ''}
        </div>
      `;
    });

    let clarificationsHtml = '';
    if (data.clarifications && data.clarifications.length > 0) {
      data.clarifications.forEach((q) => {
        clarificationsHtml += `
          <div class="alert alert-warning" style="margin-top: 8px; font-size: var(--text-xs);">
            <strong>Clarification Required:</strong> ${q.message}
            ${q.options && q.options.length > 0 ? `<div style="margin-top: 4px;">Suggestions: <em>${q.options.join(', ')}</em></div>` : ''}
          </div>
        `;
      });
    }

    container.style.display = 'block';
    container.innerHTML = `
      <div style="background: var(--gray-50); border: 1px solid var(--gray-300); border-radius: var(--radius-md); padding: 12px; display: flex; flex-direction: column; gap: 10px;">
        <div style="display: flex; justify-content: space-between; align-items: center;">
          <span style="font-size: var(--text-xs); font-weight: 700; text-transform: uppercase; color: var(--gray-600);">Interpreted Constraints (${data.constraints.length})</span>
          <span class="badge ${data.can_apply ? 'badge-success' : 'badge-warning'}">${data.can_apply ? 'Ready to Apply' : 'Action Required'}</span>
        </div>
        <div style="display: flex; flex-direction: column; gap: 8px;">
          ${constraintsHtml}
        </div>
        ${clarificationsHtml}
        <div style="margin-top: 4px;">
          <button
            type="button"
            class="btn btn-generate w-full"
            id="btn-ai-apply-generate"
            onclick="applyConfirmedConstraintsAndGenerate()"
            ${!data.can_apply ? 'disabled' : ''}
          >
            <span>⚙ Apply Confirmed Constraints &amp; Solve</span>
          </button>
          <p class="form-hint" style="text-align: center; margin-top: 6px; font-size: var(--text-xs);">
            Constraints will be passed to CP-SAT as hard bounds or soft weights and validated deterministically.
          </p>
        </div>
      </div>
    `;
  }

  async function applyConfirmedConstraintsAndGenerate() {
    if (!_lastInterpretedResponse || !_lastInterpretedResponse.constraints) return;

    const confirmed = [];
    _lastInterpretedResponse.constraints.forEach((c, idx) => {
      const checkbox = document.getElementById(`ai-c-check-${idx}`);
      if (checkbox && checkbox.checked) {
        confirmed.push(c);
      }
    });

    if (confirmed.length === 0) {
      showToast('No constraints were selected.', 'warning');
      return;
    }

    _pendingConfirmedConstraints = confirmed;
    showToast(`Injecting ${confirmed.length} AI-extracted constraint(s) into CP-SAT solver…`, 'info');
    await triggerRealGeneration({ confirmed_constraints: confirmed });
  }

  async function explainActiveCandidate() {
    if (!_currentCandidate && !_activeVersion) {
      showToast('Select or generate a candidate version first.', 'warning');
      return;
    }

    const versionId = _currentCandidate?.id || _activeVersion?.id;
    const card = document.getElementById('ai-explanation-card');
    const body = document.getElementById('ai-explanation-body');
    const btn = document.getElementById('btn-ai-explain-results');

    if (!card || !body) return;

    card.style.display = 'block';
    body.innerHTML = '<div style="display: flex; align-items: center; gap: 8px;"><span class="spinner">⟳</span> Generating grounded AI analysis…</div>';
    if (btn) btn.disabled = true;

    try {
      const res = await window.EduPlusAPI.explainTimetable({
        explanation_type: "generation",
        version_id: versionId,
      });

      let insightsHtml = '';
      if (res.key_insights && res.key_insights.length > 0) {
        insightsHtml = `
          <div style="margin-top: 10px;">
            <strong style="font-size: var(--text-xs); color: var(--gray-700); text-transform: uppercase;">Key Insights:</strong>
            <ul style="margin: 6px 0 0 18px; font-size: var(--text-xs); color: var(--gray-700); line-height: 1.5;">
              ${res.key_insights.map(i => `<li>${i}</li>`).join('')}
            </ul>
          </div>
        `;
      }

      let recsHtml = '';
      if (res.actionable_recommendations && res.actionable_recommendations.length > 0) {
        recsHtml = `
          <div style="margin-top: 10px; background: var(--brand-50); border-left: 3px solid var(--brand-500); padding: 8px 12px; border-radius: 4px;">
            <strong style="font-size: var(--text-xs); color: var(--brand-700); text-transform: uppercase;">Institutional Recommendations:</strong>
            <ul style="margin: 6px 0 0 18px; font-size: var(--text-xs); color: var(--brand-900); line-height: 1.5;">
              ${res.actionable_recommendations.map(r => `<li>${r}</li>`).join('')}
            </ul>
          </div>
        `;
      }

      body.innerHTML = `
        <div style="font-size: var(--text-sm); line-height: 1.5; color: var(--gray-800);">
          ${res.summary_markdown.replace(/\n/g, '<br/>')}
        </div>
        ${insightsHtml}
        ${recsHtml}
        <div style="margin-top: 12px; font-size: 11px; color: var(--gray-500); text-align: right;">
          Generated by: ${res.provider_used} (Grounded in solver telemetry &amp; validation rules)
        </div>
      `;
    } catch (err) {
      body.innerHTML = `<div class="alert alert-error" style="font-size: var(--text-sm);">Failed to generate AI explanation: ${err.message}</div>`;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function runVersionComparisonWithAI() {
    await runVersionComparison();

    const vA = document.getElementById('compare-version-a')?.value;
    const vB = document.getElementById('compare-version-b')?.value;
    if (!vA || !vB || vA === vB) return;

    const container = document.getElementById('ai-diff-container');
    const body = document.getElementById('ai-diff-body');
    if (!container || !body) return;

    container.style.display = 'block';
    body.innerHTML = '<div style="display: flex; align-items: center; gap: 8px;"><span class="spinner">⟳</span> AI analyzing schedule diff &amp; operational shifts…</div>';

    try {
      const res = await window.EduPlusAPI.explainTimetable({
        explanation_type: "comparison",
        version_a_id: vA,
        version_b_id: vB,
      });

      let insightsHtml = '';
      if (res.key_insights && res.key_insights.length > 0) {
        insightsHtml = `
          <ul style="margin: 6px 0 0 18px; font-size: var(--text-xs); color: var(--gray-700); line-height: 1.5;">
            ${res.key_insights.map(i => `<li>${i}</li>`).join('')}
          </ul>
        `;
      }

      body.innerHTML = `
        <div style="font-size: var(--text-sm); line-height: 1.5; color: var(--gray-800);">
          ${res.summary_markdown.replace(/\n/g, '<br/>')}
        </div>
        ${insightsHtml}
      `;
    } catch (err) {
      body.innerHTML = `<div class="alert alert-error" style="font-size: var(--text-sm);">AI comparison explanation failed: ${err.message}</div>`;
    }
  }

  // ─── PHASE 6: APPROVAL WORKFLOW, USERS & AUDIT LOGS ─────────────────────────
  function updateApprovalControls() {
    const stageBadge = document.getElementById('approval-stage-badge');
    const metaInfo = document.getElementById('approval-meta-info');
    const btnSubmit = document.getElementById('btn-submit-approval');
    const btnApprove = document.getElementById('btn-approve-version');
    const btnReject = document.getElementById('btn-reject-version');
    const btnPublish = document.getElementById('btn-publish');

    if (!_activeVersion) {
      if (stageBadge) stageBadge.textContent = 'No version selected';
      if (btnSubmit) btnSubmit.disabled = true;
      if (btnApprove) btnApprove.disabled = true;
      if (btnReject) btnReject.disabled = true;
      if (btnPublish) btnPublish.disabled = true;
      return;
    }

    const st = _activeVersion.status || 'draft';
    const hardViol = _activeVersion.hard_violations || 0;

    if (stageBadge) {
      const labelMap = {
        draft: 'Draft',
        candidate: 'Candidate',
        pending_approval: 'Pending Approval',
        approved: 'Approved',
        rejected: 'Rejected',
        published: 'Published',
        archived: 'Archived',
      };
      stageBadge.textContent = labelMap[st] || st;
      stageBadge.className = `badge ${
        st === 'published' || st === 'approved' ? 'badge-success' :
        st === 'pending_approval' ? 'badge-orange' :
        st === 'rejected' ? 'badge-error' : 'badge-brand'
      }`;
    }

    if (metaInfo) {
      let info = `Version v${_activeVersion.version_number} &bull; Status: <strong>${st.replace('_', ' ')}</strong>`;
      if (_activeVersion.approval_comment) {
        info += `<div style="margin-top:4px; color: var(--gray-700);">Review note: <em>${_activeVersion.approval_comment}</em></div>`;
      }
      metaInfo.innerHTML = info;
    }

    if (btnSubmit) {
      btnSubmit.disabled = !(hardViol === 0 && (st === 'candidate' || st === 'rejected' || st === 'draft'));
    }
    if (btnApprove) {
      btnApprove.style.display = _canApprove ? '' : 'none';
      btnApprove.disabled = !(_canApprove && hardViol === 0 && st === 'pending_approval');
    }
    if (btnReject) {
      btnReject.style.display = _canApprove ? '' : 'none';
      btnReject.disabled = !(_canApprove && st === 'pending_approval');
    }
    if (btnPublish) {
      btnPublish.disabled = !(_canApprove && hardViol === 0 && st === 'approved');
      btnPublish.title = !_canApprove
        ? 'Requires Approver or Admin permission'
        : st !== 'approved'
        ? 'Version must be submitted and approved before publication'
        : '';
    }
  }

  async function submitCurrentForApproval() {
    if (!_isBackendLive || !_activeVersion) return;
    const comment = document.getElementById('approval-comment-input')?.value?.trim() || null;
    try {
      const updated = await window.EduPlusAPI.submitVersionForApproval(_activeVersion.id, comment);
      showToast(`Version v${updated.version_number} submitted for approval.`, 'success');
      await loadTimetableVersions();
      await selectActiveVersion(_activeVersion.id);
    } catch (err) {
      showToast(`Submission failed: ${err.message}`, 'error');
    }
  }

  async function approveCurrentCandidate() {
    if (!_isBackendLive || !_activeVersion) return;
    const comment = document.getElementById('approval-comment-input')?.value?.trim() || null;
    try {
      const updated = await window.EduPlusAPI.approveVersion(_activeVersion.id, comment);
      showToast(`Version v${updated.version_number} approved! Ready for publication.`, 'success');
      await loadTimetableVersions();
      await selectActiveVersion(_activeVersion.id);
    } catch (err) {
      showToast(`Approval failed: ${err.message}`, 'error');
    }
  }

  async function rejectCurrentCandidate() {
    if (!_isBackendLive || !_activeVersion) return;
    const comment = document.getElementById('approval-comment-input')?.value?.trim() || 'Needs revision';
    try {
      const updated = await window.EduPlusAPI.rejectVersion(_activeVersion.id, comment);
      showToast(`Version v${updated.version_number} rejected.`, 'warning');
      await loadTimetableVersions();
      await selectActiveVersion(_activeVersion.id);
    } catch (err) {
      showToast(`Rejection failed: ${err.message}`, 'error');
    }
  }

  async function loadAdminUsers() {
    const tbody = document.getElementById('users-table-body');
    if (!tbody || !_isAdmin) return;
    if (!_isBackendLive) {
      tbody.innerHTML = '<tr><td colspan="5" class="text-muted">Backend offline — user management requires live API.</td></tr>';
      return;
    }
    tbody.innerHTML = '<tr><td colspan="5" class="text-muted">Loading users…</td></tr>';
    try {
      const res = await window.EduPlusAPI.getUsers(1, 50);
      const items = res.items || [];
      if (items.length === 0) {
        tbody.innerHTML = '<tr><td colspan="5" class="text-muted">No users found.</td></tr>';
        return;
      }
      tbody.innerHTML = items.map(u => {
        const isSelf = _adminUser && u.id === _adminUser.id;
        return `
          <tr>
            <td><strong>${u.full_name || '—'}</strong><div class="text-xs text-muted">${u.email}</div></td>
            <td><span class="badge ${u.role === 'admin' ? 'badge-orange' : u.role === 'coordinator' ? 'badge-brand' : 'badge-neutral'}">${u.role}</span></td>
            <td>${u.can_approve_timetable ? '<span class="badge badge-success">Can Approve</span>' : '<span class="text-xs text-muted">Standard</span>'}</td>
            <td><span class="badge ${u.is_active ? 'badge-success' : 'badge-error'}">${u.is_active ? 'Active' : 'Inactive'}</span></td>
            <td style="display:flex; gap:6px;">
              ${u.role === 'coordinator' ? `<button class="btn btn-secondary btn-sm" onclick="toggleUserApproval('${u.id}', ${!u.can_approve_timetable})">${u.can_approve_timetable ? 'Revoke Approver' : 'Grant Approver'}</button>` : ''}
              ${!isSelf ? `<button class="btn btn-secondary btn-sm" onclick="toggleUserActive('${u.id}', ${!u.is_active})">${u.is_active ? 'Deactivate' : 'Activate'}</button>` : '<span class="text-xs text-muted">Current user</span>'}
            </td>
          </tr>
        `;
      }).join('');
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="5" class="text-error">Error loading users: ${err.message}</td></tr>`;
    }
  }

  async function handleCreateUser(event) {
    event.preventDefault();
    if (!_isAdmin || !_isBackendLive) return;
    const payload = {
      full_name: document.getElementById('new-user-name')?.value?.trim(),
      email: document.getElementById('new-user-email')?.value?.trim(),
      password: document.getElementById('new-user-password')?.value,
      role: document.getElementById('new-user-role')?.value,
      can_approve_timetable: document.getElementById('new-user-can-approve')?.checked || false,
      department_id: _departments[0]?.id || _adminUser?.department_id || null,
    };
    try {
      await window.EduPlusAPI.createUser(payload);
      showToast(`User ${payload.email} created successfully.`, 'success');
      document.getElementById('create-user-form')?.reset();
      await loadAdminUsers();
    } catch (err) {
      showToast(`Create user failed: ${err.message}`, 'error');
    }
  }

  async function toggleUserApproval(userId, allow) {
    try {
      await window.EduPlusAPI.updateUser(userId, { can_approve_timetable: allow });
      showToast(`Approval permission ${allow ? 'granted' : 'revoked'}.`, 'success');
      await loadAdminUsers();
    } catch (err) {
      showToast(`Update failed: ${err.message}`, 'error');
    }
  }

  async function toggleUserActive(userId, active) {
    try {
      await window.EduPlusAPI.updateUser(userId, { is_active: active });
      showToast(`User account ${active ? 'activated' : 'deactivated'}.`, 'success');
      await loadAdminUsers();
    } catch (err) {
      showToast(`Update failed: ${err.message}`, 'error');
    }
  }

  async function loadAuditLogs() {
    const tbody = document.getElementById('audit-table-body');
    if (!tbody || !_isAdmin) return;
    if (!_isBackendLive) {
      tbody.innerHTML = '<tr><td colspan="5" class="text-muted">Backend offline — audit logs require live API.</td></tr>';
      return;
    }
    tbody.innerHTML = '<tr><td colspan="5" class="text-muted">Loading audit logs…</td></tr>';
    try {
      const res = await window.EduPlusAPI.getAuditLogs(1, 50);
      const items = res.items || [];
      if (items.length === 0) {
        tbody.innerHTML = '<tr><td colspan="5" class="text-muted">No audit events recorded yet.</td></tr>';
        return;
      }
      tbody.innerHTML = items.map(log => {
        const ts = new Date(log.created_at).toISOString().replace('T', ' ').slice(0, 19);
        const detailStr = log.payload ? JSON.stringify(log.payload).slice(0, 90) : '—';
        return `
          <tr>
            <td style="font-family: monospace; font-size: 11px;">${ts}</td>
            <td>${log.actor_email || '<span class="text-muted">Anonymous</span>'}</td>
            <td><span class="badge badge-brand">${log.action}</span></td>
            <td><span class="text-xs">${log.entity_type}</span></td>
            <td style="font-size: 11px; color: var(--gray-600);">${detailStr}</td>
          </tr>
        `;
      }).join('');
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="5" class="text-error">Error loading audit logs: ${err.message}</td></tr>`;
    }
  }

  // ─── INIT EXECUTION ─────────────────────────────────────────────────────────
  document.addEventListener('DOMContentLoaded', () => {
    initOverview();
    initBackendConnection();
  });

  // Also execute immediately in case script loaded after DOMContentLoaded
  if (document.readyState === 'complete' || document.readyState === 'interactive') {
    initOverview();
    initBackendConnection();
  }

  // ─── EXPOSE FUNCTIONS TO WINDOW ─────────────────────────────────────────────
  window.showPanel = showPanel;
  window.signOut = signOut;
  window.showToast = showToast;
  window.openModal = openModal;
  window.closeModal = closeModal;
  window.showLiveSessionModal = showLiveSessionModal;
  window.toggleSessionPin = toggleSessionPin;
  window.applyFilters = applyFilters;
  window.resetFilters = resetFilters;
  window.onVersionSelected = onVersionSelected;
  window.selectActiveVersion = selectActiveVersion;
  window.triggerRealGeneration = triggerRealGeneration;
  window.publishCurrentCandidate = publishCurrentCandidate;
  window.revalidateActiveVersion = revalidateActiveVersion;
  window.runVersionComparison = runVersionComparison;
  window.runLocalizedRepair = runLocalizedRepair;
  window.renderConflictPanel = renderConflictPanel;
  window.renderTeachers = renderTeachers;
  window.renderRooms = renderRooms;
  window.showRoomTab = showRoomTab;
  window.renderRequests = renderRequests;
  window.handleRequest = handleRequest;
  window.loadLiveRequests = loadLiveRequests;
  window.answerQuery = answerQuery;
  window.loadLiveQueries = loadLiveQueries;
  window.selectCandidate = selectCandidate;
  window.simulateGenerate = simulateGenerate;
  window.simulatePublish = simulatePublish;

  // Phase 5 AI Assistant bindings
  window.setAIPrompt = setAIPrompt;
  window.clearAIPrompt = clearAIPrompt;
  window.interpretAIPrompt = interpretAIPrompt;
  window.applyConfirmedConstraintsAndGenerate = applyConfirmedConstraintsAndGenerate;
  window.explainActiveCandidate = explainActiveCandidate;
  window.runVersionComparisonWithAI = runVersionComparisonWithAI;
  window.checkAIStatus = checkAIStatus;

  // ─── DATA OVERVIEW, CSV IMPORT & ABSENCE RESCHEDULER ────────────────────────
  let _dataOverviewCache = null;
  let _activeDataTab = 'teachers';
  let _lastImportPreview = null;

  function _activeDeptId() {
    return document.getElementById('param-department')?.value || (_departments[0]?.id) || (_dataOverviewCache?.department?.id);
  }

  async function loadDataOverview() {
    if (!_isBackendLive || !window.EduPlusAPI) return;
    try {
      const data = await window.EduPlusAPI.getDataOverview(_activeDeptId());
      _dataOverviewCache = data;
      const banner = document.getElementById('data-origin-banner');
      const bText = document.getElementById('data-origin-banner-text');
      if (bText) bText.textContent = data.data_origin_banner;
      if (banner) banner.className = data.department.is_demo_data ? 'alert alert-warning' : 'alert alert-success';
      renderDatasetValidation(data.validation);
      renderDataCounts(data.validation.counts);
      renderDataTab();
    } catch (err) {
      showToast(`Failed loading data overview: ${esc(err.message)}`, 'error');
    }
  }

  async function runPreGenValidation() {
    if (!_isBackendLive || !window.EduPlusAPI) return;
    try {
      const val = await window.EduPlusAPI.validateDataset(_activeDeptId());
      renderDatasetValidation(val);
      showToast(val.is_ready ? 'Dataset validated: ready for CP-SAT generation!' : `Dataset has ${val.errors.length} error(s).`, val.is_ready ? 'success' : 'error');
    } catch (err) {
      showToast(`Validation error: ${esc(err.message)}`, 'error');
    }
  }

  function renderDatasetValidation(val) {
    const badge = document.getElementById('dataset-ready-badge');
    const body = document.getElementById('dataset-validation-body');
    if (!body || !val) return;
    if (badge) {
      badge.textContent = val.is_ready ? 'READY' : `${val.errors.length} ERROR(S)`;
      badge.className = `badge ${val.is_ready ? 'badge-success' : 'badge-error'}`;
    }
    let html = '';
    if (val.errors && val.errors.length > 0) {
      html += val.errors.map(e => `<div class="alert alert-error" style="margin-bottom:6px; font-size:var(--text-xs);">✕ <strong>${esc(e.code)}:</strong> ${esc(e.message)}</div>`).join('');
    } else {
      html += `<div class="alert alert-success" style="margin-bottom:6px; font-size:var(--text-xs);">✓ All required working days, slots, rooms, capacities, and teacher workload caps pass pre-generation validation.</div>`;
    }
    if (val.warnings && val.warnings.length > 0) {
      html += val.warnings.map(w => `<div class="alert alert-warning" style="margin-bottom:6px; font-size:var(--text-xs);">⚠ <strong>${esc(w.code)}:</strong> ${esc(w.message)}</div>`).join('');
    }
    body.innerHTML = html;
  }

  function renderDataCounts(counts) {
    const el = document.getElementById('data-counts-grid');
    if (!el || !counts) return;
    el.innerHTML = Object.entries(counts).map(([k, v]) => `
      <div style="padding:8px; background:var(--gray-50); border:1px solid var(--gray-200); border-radius:var(--radius-md); text-align:center;">
        <div style="font-size:18px; font-weight:800; color:var(--brand-700);">${esc(v)}</div>
        <div style="font-size:10px; color:var(--gray-500); text-transform:uppercase;">${esc(k.replace(/_/g, ' '))}</div>
      </div>
    `).join('');
  }

  function showDataTab(tab, btn) {
    _activeDataTab = tab;
    document.querySelectorAll('#panel-data .subtab-btn').forEach(b => b.classList.remove('active'));
    if (btn) btn.classList.add('active');
    renderDataTab();
  }

  function renderDataTab() {
    const container = document.getElementById('data-records-table');
    if (!container || !_dataOverviewCache) return;
    const d = _dataOverviewCache;
    const tag = (isDemo) => isDemo ? '<span class="badge-demo">DEMO DATA</span>' : '<span class="badge badge-success">CUSTOM</span>';

    if (_activeDataTab === 'teachers') {
      container.innerHTML = `<table><thead><tr><th>Name</th><th>Short</th><th>Designation</th><th>Cap</th><th>Email</th><th>Qualifications</th><th>Origin</th></tr></thead><tbody>` +
        d.teachers.map(t => `<tr><td><strong>${esc(t.name)}</strong></td><td>${esc(t.short_name)}</td><td>${esc(t.designation)}</td><td>${esc(t.weekly_workload_cap)}h</td><td>${esc(t.email)}</td><td>${esc(t.qualifications.map(q => q.subject_code + '(' + q.level[0].toUpperCase() + ')').join(', ') || '—')}</td><td>${tag(t.is_demo_data)}</td></tr>`).join('') +
        `</tbody></table>`;
    } else if (_activeDataTab === 'subjects') {
      container.innerHTML = `<table><thead><tr><th>Code</th><th>Name</th><th>Year</th><th>L-T-P</th><th>Elective</th><th>Origin</th></tr></thead><tbody>` +
        d.subjects.map(s => `<tr><td><strong>${esc(s.code)}</strong></td><td>${esc(s.name)}</td><td>Year ${esc(s.year_number)}</td><td>${esc(s.ltp_credits)}</td><td>${s.is_elective ? 'Yes' : 'No'}</td><td>${tag(s.is_demo_data)}</td></tr>`).join('') +
        `</tbody></table>`;
    } else if (_activeDataTab === 'rooms') {
      container.innerHTML = `<table><thead><tr><th>Name</th><th>Type</th><th>Capacity</th><th>Floor</th><th>Origin</th></tr></thead><tbody>` +
        d.rooms.map(r => `<tr><td><strong>${esc(r.name)}</strong></td><td>${esc(r.type)}</td><td>${esc(r.capacity)}</td><td>${esc(r.floor)}</td><td>${tag(r.is_demo_data)}</td></tr>`).join('') +
        `</tbody></table>`;
    } else if (_activeDataTab === 'divisions') {
      container.innerHTML = `<table><thead><tr><th>Year</th><th>Division</th><th>Strength</th><th>Batches</th><th>Origin</th></tr></thead><tbody>` +
        d.divisions.map(dv => `<tr><td>Year ${esc(dv.year_number)}</td><td><strong>Div ${esc(dv.name)}</strong></td><td>${esc(dv.strength)}</td><td>${esc(dv.batches.map(b => b.name + '(' + b.capacity + ')').join(', '))}</td><td>${tag(dv.is_demo_data)}</td></tr>`).join('') +
        `</tbody></table>`;
    } else if (_activeDataTab === 'assignments') {
      container.innerHTML = `<table><thead><tr><th>Division</th><th>Subject</th><th>Teacher</th><th>Type</th><th>Group</th><th>Weekly</th><th>Origin</th></tr></thead><tbody>` +
        d.assignments.map(a => `<tr><td>${esc(a.division_name)}</td><td><strong>${esc(a.subject_code)}</strong></td><td>${esc(a.teacher_name)}</td><td>${esc(a.session_type)}</td><td>${esc(a.batch_name)}</td><td>${esc(a.weekly_count)}x ${esc(a.duration_hours)}h</td><td>${tag(a.is_demo_data)}</td></tr>`).join('') +
        `</tbody></table>`;
    } else if (_activeDataTab === 'holidays') {
      container.innerHTML = `
        <div style="margin-bottom:10px;"><strong>Active Working Days:</strong> ${esc(d.working_days.filter(w => w.is_active).map(w => w.day_name).join(', '))}</div>
        <div style="margin-bottom:10px;"><strong>Time Slots:</strong> ${esc(d.time_slots.map(s => s.slot_code + ' (' + s.label + ')').join(' | '))}</div>
        <table><thead><tr><th>Holiday Date</th><th>Name</th><th>Full Day</th></tr></thead><tbody>` +
        (d.holidays.length ? d.holidays.map(h => `<tr><td>${esc(h.holiday_date)}</td><td>${esc(h.name)}</td><td>${h.is_full_day ? 'Yes' : 'Partial'}</td></tr>`).join('') : '<tr><td colspan="3" class="text-muted">No holidays configured.</td></tr>') +
        `</tbody></table>`;
    }
  }

  async function loadCsvTemplate() {
    if (!_isBackendLive || !window.EduPlusAPI) return;
    const et = document.getElementById('import-entity-type')?.value || 'teachers';
    const res = await window.EduPlusAPI.getImportTemplate(et);
    const ta = document.getElementById('import-csv-text');
    if (ta) ta.value = res.csv_template;
    showToast(`Loaded sample CSV template for ${et}.`, 'info');
  }

  async function previewCsvImport() {
    if (!_isBackendLive || !window.EduPlusAPI) return;
    const deptId = _activeDeptId();
    const et = document.getElementById('import-entity-type')?.value || 'teachers';
    const fileInput = document.getElementById('import-file-input');
    const csvText = document.getElementById('import-csv-text')?.value || '';
    const out = document.getElementById('import-preview-result');
    const btnCommit = document.getElementById('btn-commit-import');

    try {
      let res;
      if (fileInput && fileInput.files && fileInput.files[0]) {
        res = await window.EduPlusAPI.uploadImportFile(deptId, et, fileInput.files[0]);
      } else {
        res = await window.EduPlusAPI.previewImport({ department_id: deptId, entity_type: et, csv_text: csvText });
      }
      _lastImportPreview = res;
      if (btnCommit) btnCommit.disabled = !res.can_commit;
      if (out) {
        out.innerHTML = `
          <div class="alert ${res.error_count === 0 ? 'alert-success' : 'alert-error'}" style="font-size:var(--text-xs); margin-bottom:6px;">
            Total: <strong>${res.total_rows}</strong> &bull; Valid: <strong>${res.valid_count}</strong> &bull; Duplicates: <strong>${res.duplicate_count}</strong> &bull; Errors: <strong>${res.error_count}</strong>
          </div>
          ${res.rows.filter(r => r.errors.length > 0).map(r => `<div style="font-size:11px; color:var(--error-500);">Row ${r.row_number}: ${esc(r.errors.join('; '))}</div>`).join('')}
        `;
      }
    } catch (err) {
      showToast(`Preview failed: ${esc(err.message)}`, 'error');
    }
  }

  async function commitCsvImport() {
    if (!_lastImportPreview || !_lastImportPreview.can_commit) return;
    try {
      const rows = _lastImportPreview.rows.map(r => r.data);
      const res = await window.EduPlusAPI.commitImport({
        department_id: _activeDeptId(),
        entity_type: _lastImportPreview.entity_type,
        rows,
      });
      showToast(`Imported ${res.inserted} record(s) (skipped ${res.skipped_duplicates} duplicate(s)).`, 'success');
      document.getElementById('btn-commit-import').disabled = true;
      _lastImportPreview = null;
      await loadAcademicMetadata();
      await loadDataOverview();
    } catch (err) {
      showToast(`Import commit failed: ${esc(err.message)}`, 'error');
    }
  }

  async function addInstitutionalHoliday() {
    const hdate = document.getElementById('hol-date')?.value;
    const hname = document.getElementById('hol-name')?.value?.trim();
    if (!hdate || !hname) { showToast('Enter both holiday date and name.', 'warning'); return; }
    try {
      await window.EduPlusAPI.createHoliday({ department_id: _activeDeptId(), holiday_date: hdate, name: hname, is_full_day: true });
      showToast('Holiday saved.', 'success');
      await loadDataOverview();
    } catch (err) {
      showToast(`Failed saving holiday: ${esc(err.message)}`, 'error');
    }
  }

  function renderAbsencePanel() {
    const box = document.getElementById('absence-teacher-list');
    if (!box) return;
    const teachers = _teachers.length ? _teachers : [];
    if (!teachers.length) {
      box.innerHTML = '<span class="text-muted">No teachers loaded yet.</span>';
      return;
    }
    box.innerHTML = teachers.map(t => `
      <label style="font-size:var(--text-xs); display:flex; align-items:center; gap:6px;">
        <input type="checkbox" class="absence-teacher-cb" value="${esc(t.id)}" />
        <span><strong>${esc(t.name)}</strong> (${esc(t.short_name)})</span>
      </label>
    `).join('');
  }

  async function runAbsenceReschedulePlan() {
    if (!_isBackendLive || !window.EduPlusAPI) return;
    const teacherIds = [...document.querySelectorAll('.absence-teacher-cb:checked')].map(el => el.value);
    const days = [...document.querySelectorAll('#absence-days-list input:checked')].map(el => el.value);
    const reason = document.getElementById('absence-reason')?.value?.trim() || 'Faculty unavailable';
    const allowSub = document.getElementById('absence-allow-sub')?.checked ?? true;
    const out = document.getElementById('absence-proposal-result');

    if (!teacherIds.length || !days.length) {
      showToast('Select at least one teacher and one day.', 'warning');
      return;
    }
    const btn = document.getElementById('btn-run-absence-plan');
    if (btn) btn.disabled = true;
    try {
      const plan = await window.EduPlusAPI.createAbsencePlan({
        department_id: _activeDeptId(),
        unavailable_teacher_ids: teacherIds,
        unavailable_days: days,
        reason,
        allow_substitution: allowSub,
      });
      if (!out) return;
      if (plan.status === 'no_impact') {
        out.innerHTML = `<div class="alert alert-info">${esc(plan.message)}</div>`;
        return;
      }
      const c = plan.counts;
      const canApprove = _isAdmin || (_currentUser && _currentUser.can_approve_timetable);
      out.innerHTML = `
        <div class="alert alert-info" style="margin-bottom:10px; font-size:var(--text-xs);">
          Source: <strong>${esc(plan.source_version_label)}</strong> &bull; Unchanged: <strong>${c.unchanged}</strong> &bull; Rescheduled: <strong>${c.moved_rescheduled}</strong> &bull; Substituted: <strong>${c.substituted}</strong> &bull; Proposed Cancelled: <strong style="color:var(--error-500);">${c.proposed_cancelled}</strong> &bull; Hard Violations: <strong>${plan.hard_violations}</strong>
        </div>
        <div style="max-height:260px; overflow-y:auto; display:flex; flex-direction:column; gap:6px; margin-bottom:12px;">
          ${plan.resolutions.map(r => `
            <div style="padding:8px; border:1px solid var(--gray-200); border-radius:6px; font-size:var(--text-xs);">
              <span class="badge ${r.outcome === 'proposed_cancelled' ? 'badge-error' : 'badge-success'}">${esc(r.outcome.toUpperCase())}</span>
              <strong>${esc(r.original.subject_code)}</strong> (${esc(r.original.teacher_name)}, ${esc(r.original.day_name)} ${esc(r.original.slot_label)}, ${esc(r.original.group_label)})
              <div style="color:var(--gray-600); margin-top:4px;">${esc(r.reason)}</div>
            </div>
          `).join('')}
        </div>
        ${canApprove ? `
          <div style="display:flex; gap:8px;">
            <button class="btn btn-success btn-sm" onclick="approveAbsenceProposalUI('${esc(plan.proposal_id)}')">✓ Approve, Publish &amp; Notify Affected Users</button>
            <button class="btn btn-danger btn-sm" onclick="rejectAbsenceProposalUI('${esc(plan.proposal_id)}')">✕ Reject</button>
          </div>` : `<div class="alert alert-warning" style="font-size:var(--text-xs);">Candidate proposal saved. Admin/Approver authorization required to publish.</div>`}
      `;
    } catch (err) {
      showToast(`Absence analysis failed: ${esc(err.message)}`, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function approveAbsenceProposalUI(proposalId) {
    try {
      const res = await window.EduPlusAPI.approveAbsencePlan(proposalId, 'Approved in Admin Absence Rescheduler');
      showToast(`Published v${res.version_number} & sent ${res.notified_users_count} targeted notifications!`, 'success');
      await loadTimetableVersions();
    } catch (err) {
      showToast(`Approval failed: ${esc(err.message)}`, 'error');
    }
  }

  async function rejectAbsenceProposalUI(proposalId) {
    try {
      await window.EduPlusAPI.rejectAbsencePlan(proposalId, 'Rejected in Admin Absence Rescheduler');
      showToast('Absence proposal rejected.', 'info');
    } catch (err) {
      showToast(`Rejection failed: ${esc(err.message)}`, 'error');
    }
  }

  // Phase 6 Approval, Users & Audit bindings
  window.submitCurrentForApproval = submitCurrentForApproval;
  window.approveCurrentCandidate = approveCurrentCandidate;
  window.rejectCurrentCandidate = rejectCurrentCandidate;
  window.loadAdminUsers = loadAdminUsers;
  window.handleCreateUser = handleCreateUser;
  window.toggleUserApproval = toggleUserApproval;
  window.toggleUserActive = toggleUserActive;
  window.loadAuditLogs = loadAuditLogs;
  window.loadDataOverview = loadDataOverview;
  window.runPreGenValidation = runPreGenValidation;
  window.showDataTab = showDataTab;
  window.loadCsvTemplate = loadCsvTemplate;
  window.previewCsvImport = previewCsvImport;
  window.commitCsvImport = commitCsvImport;
  window.addInstitutionalHoliday = addInstitutionalHoliday;
  window.renderAbsencePanel = renderAbsencePanel;
  window.runAbsenceReschedulePlan = runAbsenceReschedulePlan;
  window.approveAbsenceProposalUI = approveAbsenceProposalUI;
  window.rejectAbsenceProposalUI = rejectAbsenceProposalUI;
})();
