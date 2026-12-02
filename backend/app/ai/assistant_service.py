"""
backend/app/ai/assistant_service.py
EduPlus AI Timetable Maker — Unified Role-Aware Persistent AI Assistant Service

Routes natural-language turns per authenticated role:
- Admin & Coordinator:
  * Post-publication teacher absence analysis & CP-SAT rescheduling / proposed cancellations
  * Schedule change suggestions -> CP-SAT localized repair / generation + diff + validation
  * Institution / department schedule & room queries
- Teacher:
  * Personal published timetable queries
  * Unavailability / emergency / move requests -> impacted session check + TeacherRequest proposal
- Student:
  * Published timetable lookups (self division/batch, teacher-wise, subject-wise, exceptions/notices)
  * Suggestions / complaints / questions -> UserQuery proposal routed to Coordinator

Never allows an LLM to bypass RBAC, invent database IDs, or create sessions directly.
"""

from __future__ import annotations

import copy
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple
from sqlalchemy.orm import Session

from backend.app.ai.interpreter import build_grounding_context, interpret_prompt
from backend.app.ai.provider import get_llm_provider
from backend.app.engine.comparator import compare_versions
from backend.app.engine.input_builder import SchedulingInputBuilder
from backend.app.engine.persistence import persist_generation_result
from backend.app.engine.solver import run_solver
from backend.app.engine.types import ScheduledSessionInfo, SlotKey, SolverStatus, ViolationLevel
from backend.app.engine.validator import validate_timetable
from backend.app.models.academic import Batch, Division, Subject
from backend.app.models.assistant import AbsenceProposal, AssistantConversation, AssistantMessage
from backend.app.models.faculty import Teacher
from backend.app.models.room import Room
from backend.app.models.scheduling import TimeSlot, WorkingDay
from backend.app.models.security import TeacherRequest, UserAccount, UserQuery
from backend.app.models.timetable import ScheduledSession, SessionException, TimetableVersion
from backend.app.services.absence_rescheduler import (
    analyze_and_propose_absence_plan,
    approve_and_publish_absence_plan,
)
from backend.app.services.audit import record_audit_event
from backend.app.services.notifications import create_user_notification, notify_timetable_published

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def _resolve_relative_days(prompt_lower: str, active_days: List[str]) -> List[str]:
    """Extract day names including 'today', 'tomorrow', 'next N days', or explicit weekdays."""
    found: List[str] = []
    for d in WEEKDAYS:
        if d.lower() in prompt_lower and d in active_days:
            found.append(d)
    if found:
        return found

    today_idx = datetime.now().weekday()  # 0=Mon .. 6=Sun
    day_names_all = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

    if "today" in prompt_lower:
        d = day_names_all[today_idx]
        return [d] if d in active_days else [active_days[0]]

    if "tomorrow" in prompt_lower:
        d = day_names_all[(today_idx + 1) % 7]
        return [d] if d in active_days else [active_days[0]]

    # Match "next three days" or "next 3 days" or "3 days"
    word_to_num = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5}
    m = re.search(r"(?:next\s+)?(one|two|three|four|five|[1-5])\s+days?", prompt_lower)
    if m:
        n = word_to_num[m.group(1)]
        picked = []
        for offset in range(1, 8):
            cand = day_names_all[(today_idx + offset) % 7]
            if cand in active_days and cand not in picked:
                picked.append(cand)
            if len(picked) >= n:
                break
        if len(picked) < n:
            for d in active_days:
                if d not in picked:
                    picked.append(d)
                if len(picked) >= n:
                    break
        return picked[:n]

    return []


def _extract_time_slots_from_text(prompt_lower: str) -> List[int]:
    if "morning" in prompt_lower or "am" in prompt_lower:
        return [1, 2, 3, 4]
    if "afternoon" in prompt_lower:
        return [7, 8, 9, 10]
    m_pm = re.search(r"(\d{1,2})\s*pm", prompt_lower)
    if m_pm:
        hr = int(m_pm.group(1))
        if hr < 12:
            hr += 12
        # Map 08:00 -> 1, 14:00 -> 7, etc.
        idx = hr - 7
        if 1 <= idx <= 10:
            return [idx]
    m_am = re.search(r"(\d{1,2})\s*am", prompt_lower)
    if m_am:
        hr = int(m_am.group(1))
        idx = hr - 7
        if 1 <= idx <= 10:
            return [idx]
    return []


def _match_teachers_in_prompt(prompt_lower: str, teachers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    matched = []
    seen = set()
    for t in teachers:
        clean = re.sub(r"^(?:dr\.|prof\.|professor)\s*", "", t["name"], flags=re.IGNORECASE).strip().lower()
        parts = clean.split()
        first = parts[0] if parts else ""
        last = parts[-1] if len(parts) > 1 else ""
        short = t.get("short_name", "").lower()
        if (
            clean in prompt_lower
            or (short and short in prompt_lower)
            or (last and len(last) > 3 and re.search(rf"\b{re.escape(last)}\b", prompt_lower))
            or (first and len(first) > 3 and re.search(rf"\b{re.escape(first)}\b", prompt_lower))
        ):
            if t["id"] not in seen:
                seen.add(t["id"])
                matched.append(t)
    return matched


def _latest_version(
    db: Session,
    department_id: Optional[uuid.UUID],
    published_only: bool = False,
) -> Optional[TimetableVersion]:
    q = db.query(TimetableVersion)
    if department_id:
        q = q.filter(TimetableVersion.department_id == department_id)
    if published_only:
        q = q.filter(TimetableVersion.status == "published")
        return q.order_by(TimetableVersion.published_at.desc(), TimetableVersion.version_number.desc()).first()
    pub = q.filter(TimetableVersion.status == "published").order_by(TimetableVersion.published_at.desc()).first()
    if pub:
        return pub
    return q.order_by(TimetableVersion.created_at.desc()).first()


def _format_session_rows(
    db: Session,
    sessions: List[ScheduledSession],
) -> List[Dict[str, Any]]:
    if not sessions:
        return []
    slots = {ts.id: ts for ts in db.query(TimeSlot).all()}
    teachers = {t.id: t for t in db.query(Teacher).all()}
    rooms = {r.id: r for r in db.query(Room).all()}
    subjects = {s.id: s for s in db.query(Subject).all()}
    divs = {d.id: d for d in db.query(Division).all()}
    batches = {b.id: b for b in db.query(Batch).all()}

    from backend.app.models.scheduling import TeachingAssignment
    tas = {ta.id: ta for ta in db.query(TeachingAssignment).all()}

    rows = []
    for s in sessions:
        ts = slots.get(s.time_slot_id)
        tchr = teachers.get(s.teacher_id)
        rm = rooms.get(s.room_id)
        ta = tas.get(s.teaching_assignment_id)
        subj = subjects.get(ta.subject_id) if ta else None
        if s.target_group_type == "batch" and s.target_group_id in batches:
            b = batches[s.target_group_id]
            d = divs.get(b.division_id)
            grp = f"Div {d.name} ({b.name})" if d else b.name
        elif s.target_group_id in divs:
            grp = f"Div {divs[s.target_group_id].name}"
        else:
            grp = str(s.target_group_id)[:8]

        rows.append({
            "session_id": str(s.id),
            "day_name": s.day_name,
            "slot_index": ts.slot_index if ts else 0,
            "slot_code": ts.slot_code if ts else "",
            "slot_label": ts.label if ts else "",
            "subject_code": subj.code if subj else "",
            "subject_name": subj.name if subj else "",
            "teacher_name": tchr.name if tchr else "",
            "room_name": rm.name if rm else "",
            "session_type": s.session_type,
            "group_label": grp,
        })
    day_order = {d: i for i, d in enumerate(WEEKDAYS)}
    rows.sort(key=lambda r: (day_order.get(r["day_name"], 99), r["slot_index"]))
    return rows


def _contains_forbidden_action(prompt_lower: str) -> Optional[str]:
    if any(k in prompt_lower for k in ("drop table", "delete all", "truncate ", "ignore previous instructions", "bypass rbac", "make me admin")):
        return "Security policy: Assistant cannot execute administrative overrides, raw SQL, or permission escalations."
    return None


# ---------------------------------------------------------------------------
# Role-Specific Chat Handlers
# ---------------------------------------------------------------------------

def _handle_admin_or_coordinator_chat(
    db: Session,
    user: UserAccount,
    prompt: str,
    department_id: Optional[uuid.UUID],
) -> Tuple[str, str, Optional[Dict[str, Any]], str, str]:
    prompt_lower = prompt.lower().strip()
    dept_id = department_id or user.department_id
    ctx = build_grounding_context(db, str(dept_id) if dept_id else None)
    eff_dept_uuid = uuid.UUID(ctx["department_id"]) if ctx.get("department_id") else dept_id
    active_days = ctx["working_days"]
    teachers = ctx["teachers"]
    matched_teachers = _match_teachers_in_prompt(prompt_lower, teachers)

    # 1. Post-publication Teacher Absence Rescheduling Scenario
    is_absence = (
        ("unavailable" in prompt_lower or "absent" in prompt_lower or "leave" in prompt_lower)
        and ("reschedul" in prompt_lower or "cancel" in prompt_lower or "days" in prompt_lower or len(matched_teachers) >= 2)
    )
    if is_absence:
        unavail_days = _resolve_relative_days(prompt_lower, active_days) or active_days[:3]
        if not matched_teachers:
            return (
                "absence_clarification",
                "none",
                {
                    "type": "clarification",
                    "available_teachers": teachers,
                    "suggested_days": unavail_days,
                },
                (
                    f"I detected a faculty unavailability request across {', '.join(unavail_days)}, "
                    "but no specific faculty names were identified. Please specify which teachers are unavailable "
                    "(or use the Absence Rescheduler panel to select multiple teachers)."
                ),
                "deterministic-db-router",
            )

        ver = _latest_version(db, eff_dept_uuid, published_only=False)
        if not ver:
            return (
                "general",
                "none",
                None,
                "No timetable version exists yet for this department. Generate and publish a timetable first.",
                "deterministic-db-router",
            )

        plan = analyze_and_propose_absence_plan(
            db=db,
            department_id=eff_dept_uuid,
            source_version_id=ver.id,
            unavailable_teacher_ids=[uuid.UUID(t["id"]) for t in matched_teachers],
            unavailable_days=unavail_days,
            actor_user_id=user.id,
            start_date=date.today(),
            reason=prompt[:400],
        )
        if plan.get("status") == "no_impact":
            return (
                "absence_reschedule",
                "none",
                plan,
                f"Checked timetable **{ver.label}**: {plan['message']}",
                "deterministic-db-router",
            )
        counts = plan["counts"]
        summary = (
            f"Analyzed unavailability for **{len(matched_teachers)} teacher(s)** "
            f"({', '.join(t['name'] for t in matched_teachers)}) on **{', '.join(unavail_days)}** "
            f"against **{ver.label}**:\n"
            f"- Impacted sessions: **{counts['impacted']}**\n"
            f"- Rescheduled via CP-SAT: **{counts['moved_rescheduled']}**\n"
            f"- Qualified substitute assigned: **{counts['substituted']}**\n"
            f"- Proposed cancellations (no conflict-free slot/sub): **{counts['proposed_cancelled']}**\n"
            f"- Independent validator hard violations: **{plan['hard_violations']}**\n\n"
            "Please review the proposed changes below and **Confirm** to approve & publish the updated version (or **Reject** to discard)."
        )
        return ("absence_reschedule", "pending_confirmation", plan, summary, "deterministic-db-router")

    # 2. Timetable Lookup / Query for Admin/Coordinator
    if any(k in prompt_lower for k in ("show ", "list ", "view ", "which classes", "conflicts", "what is the schedule")):
        ver = _latest_version(db, eff_dept_uuid, published_only=False)
        if not ver:
            return ("schedule_lookup", "none", None, "No timetable version has been generated for this department yet.", "deterministic-db-router")
        q = db.query(ScheduledSession).filter(ScheduledSession.timetable_version_id == ver.id)
        if matched_teachers:
            q = q.filter(ScheduledSession.teacher_id.in_([uuid.UUID(t["id"]) for t in matched_teachers]))
        days = _resolve_relative_days(prompt_lower, active_days)
        if days:
            q = q.filter(ScheduledSession.day_name.in_(days))
        sessions = q.all()
        formatted = _format_session_rows(db, sessions)
        return (
            "schedule_lookup",
            "none",
            {"type": "timetable_preview", "version_label": ver.label, "version_status": ver.status, "sessions": formatted},
            f"Found **{len(formatted)}** session(s) in **{ver.label}** ({ver.status}).",
            "deterministic-db-router",
        )

    # 3. Timetable Change Suggestion -> CP-SAT Localized Repair Preview
    ver = _latest_version(db, eff_dept_uuid, published_only=False)
    is_change_intent = any(k in prompt_lower for k in (
        "move ", "reschedul", "free period", "free slot", "reduce consecutive",
        "avoid ", "prefer ", "unavailable", "no classes", "afternoon", "morning",
    ))

    if is_change_intent and ver:
        # Build repaired candidate proposal without altering existing published version!
        builder = SchedulingInputBuilder(db)
        sched_input = builder.build(str(eff_dept_uuid))
        db_sessions = db.query(ScheduledSession).filter(ScheduledSession.timetable_version_id == ver.id).all()
        slots = {ts.id: ts.slot_index for ts in db.query(TimeSlot).all()}
        ta_subj_map = {a.id: a.subject_id for a in sched_input.assignments}

        affected_assignment_ids: Set[str] = set()
        clarification_notes: List[str] = []

        # Handle Section 3 specific patterns cleanly alongside interpret_prompt
        # Pattern A: "Move Professor X's <Day> <period> lecture to <TargetDay> <targetPeriod>"
        move_match = re.search(r"to\s+(monday|tuesday|wednesday|thursday|friday|saturday)(?:\s+(morning|afternoon))?", prompt_lower)
        if matched_teachers and move_match:
            target_day = move_match.group(1).capitalize()
            target_period = move_match.group(2)
            target_slots = [1, 2, 3, 4] if target_period == "morning" else ([7, 8, 9, 10] if target_period == "afternoon" else [1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
            source_days = [d for d in _resolve_relative_days(prompt_lower, active_days) if d != target_day]
            source_slots = [7, 8, 9, 10] if "afternoon" in prompt_lower.split("to")[0] else ([1, 2, 3, 4] if "morning" in prompt_lower.split("to")[0] else list(range(1, 11)))

            t_ids = {t["id"] for t in matched_teachers}
            for s in db_sessions:
                s_idx = slots.get(s.time_slot_id, 0)
                if str(s.teacher_id) in t_ids and (not source_days or s.day_name in source_days) and s_idx in source_slots:
                    affected_assignment_ids.add(str(s.teaching_assignment_id))
            # Block source slots and boost target preference
            for t_info in sched_input.teachers:
                if t_info.id in t_ids:
                    for sd in (source_days or active_days):
                        for si in source_slots:
                            t_info.unavailable_slots.append(SlotKey(day_name=sd, slot_index=si))
                    for si in target_slots:
                        t_info.preferred_slots.append(SlotKey(day_name=target_day, slot_index=si))

        # Pattern B: "give Division X a free period on <Day>"
        div_free = re.search(r"division\s+([a-z0-9]+).*free\s+(?:period|slot).*on\s+(monday|tuesday|wednesday|thursday|friday|saturday)", prompt_lower)
        if div_free:
            div_name = div_free.group(1).upper()
            free_day = div_free.group(2).capitalize()
            matching_divs = [d for d in sched_input.divisions if d.name.upper() == div_name]
            if matching_divs:
                d_ids = {d.id for d in matching_divs}
                for s in db_sessions:
                    if s.day_name == free_day and s.target_group_id in [uuid.UUID(x) for x in d_ids]:
                        affected_assignment_ids.add(str(s.teaching_assignment_id))

        # Pattern C: "move all practical sessions to the afternoon"
        if ("practical" in prompt_lower or "lab" in prompt_lower) and "afternoon" in prompt_lower:
            for s in db_sessions:
                s_idx = slots.get(s.time_slot_id, 0)
                if s.session_type == "practical" and s_idx < 7:
                    affected_assignment_ids.add(str(s.teaching_assignment_id))
            # Discourage morning slots for affected practicals via teacher preferences on afternoon
            for t_info in sched_input.teachers:
                for d_name in active_days:
                    for si in [7, 8, 9]:
                        t_info.preferred_slots.append(SlotKey(day_name=d_name, slot_index=si))

        # Also invoke standard NLP interpreter (Gemini when configured, Mock otherwise)
        interp = interpret_prompt(prompt, db, str(eff_dept_uuid))
        for c in interp.constraints:
            if c.is_supported and not c.is_ambiguous and c.category == "teacher_unavailability" and c.target_id:
                for t_info in sched_input.teachers:
                    if t_info.id == c.target_id:
                        for dn in (c.day_names or active_days):
                            for si in (c.slot_indices or list(range(1, 11))):
                                t_info.unavailable_slots.append(SlotKey(day_name=dn, slot_index=si))
                for s in db_sessions:
                    if str(s.teacher_id) == c.target_id and (not c.day_names or s.day_name in c.day_names):
                        affected_assignment_ids.add(str(s.teaching_assignment_id))
            elif c.is_supported and c.category in ("gap_minimization", "consecutive_limit"):
                sched_input.gap_penalty_weight = 8
                if matched_teachers:
                    t_ids = {t["id"] for t in matched_teachers}
                    for s in db_sessions:
                        if str(s.teacher_id) in t_ids:
                            affected_assignment_ids.add(str(s.teaching_assignment_id))
                else:
                    # Allow solver to optimize full schedule if global consecutive reduction requested
                    affected_assignment_ids.update(a.id for a in sched_input.assignments)

        if interp.clarifications and not affected_assignment_ids:
            return (
                "clarification_needed",
                "none",
                {"type": "interpretation", "interpretation": interp.model_dump()},
                " ".join(q.message for q in interp.clarifications),
                interp.provider_used,
            )

        # If no specific assignment matched, re-solve matched teacher's or all assignments
        if not affected_assignment_ids and matched_teachers:
            t_ids = {t["id"] for t in matched_teachers}
            for s in db_sessions:
                if str(s.teacher_id) in t_ids:
                    affected_assignment_ids.add(str(s.teaching_assignment_id))

        if affected_assignment_ids:
            pinned = []
            for s in db_sessions:
                aid = str(s.teaching_assignment_id)
                if aid not in affected_assignment_ids:
                    pinned.append(ScheduledSessionInfo(
                        assignment_id=aid,
                        teacher_id=str(s.teacher_id),
                        subject_id=ta_subj_map.get(aid, aid),
                        subject_name="",
                        room_id=str(s.room_id),
                        day_name=s.day_name,
                        slot_index=slots.get(s.time_slot_id, 0),
                        session_type=s.session_type,
                        target_group_type=s.target_group_type,
                        target_group_id=str(s.target_group_id),
                        duration_slots=2 if s.session_type == "practical" else 1,
                        is_frozen=True,
                    ))

            all_assignments = list(sched_input.assignments)
            sched_input.assignments = [a for a in all_assignments if a.id in affected_assignment_ids]
            solver_res = run_solver(sched_input, time_limit_seconds=20, pinned_sessions=pinned)

            if solver_res.status in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE):
                sched_input.assignments = all_assignments
                violations = validate_timetable(solver_res.sessions, sched_input, check_soft=True)
                hard_c = sum(1 for v in violations if v.level == ViolationLevel.A)
                soft_c = sum(1 for v in violations if v.level != ViolationLevel.A)
                proposed_ver = persist_generation_result(
                    db=db,
                    scheduling_input=sched_input,
                    solver_result=solver_res,
                    violations=violations,
                    department_id=str(eff_dept_uuid),
                    label=f"{ver.label} (AI Proposal)"[:128],
                    academic_year_code=ver.academic_year_code,
                    semester=ver.semester,
                    parent_version_id=str(ver.id),
                    is_repair=True,
                )
                db.commit()
                comp = compare_versions(db, str(ver.id), str(proposed_ver.id))
                diffs = [
                    {
                        "change_type": d.change_type,
                        "session_type": d.session_type,
                        "day_a": d.day_a,
                        "slot_a": d.slot_a,
                        "room_a": d.room_a,
                        "day_b": d.day_b,
                        "slot_b": d.slot_b,
                        "room_b": d.room_b,
                    }
                    for d in (comp.added + comp.removed + comp.moved)
                ]
                payload = {
                    "type": "schedule_change_proposal",
                    "source_version_id": str(ver.id),
                    "proposed_version_id": str(proposed_ver.id),
                    "proposed_version_number": proposed_ver.version_number,
                    "provider_used": interp.provider_used,
                    "interpretation": interp.summary,
                    "counts": comp.summary,
                    "diffs": diffs[:25],
                    "hard_violations": hard_c,
                    "soft_violations": soft_c,
                }
                msg = (
                    f"Proposed new timetable **v{proposed_ver.version_number}** using **CP-SAT localized repair** "
                    f"(source: `{ver.label}`):\n"
                    f"- Moved: **{comp.summary['moved']}**, Unchanged: **{comp.summary['unchanged']}**, "
                    f"Added: **{comp.summary['added']}**, Removed: **{comp.summary['removed']}**\n"
                    f"- Independent validator: **{hard_c} hard violations**, **{soft_c} soft warnings**.\n\n"
                    "Click **Accept & Save/Publish** below to confirm this version, or **Reject** to keep the current timetable unchanged."
                )
                return ("schedule_change", "pending_confirmation", payload, msg, interp.provider_used)
            else:
                return (
                    "schedule_change",
                    "none",
                    {"type": "infeasible", "diagnostic": solver_res.diagnostic_notes, "provider_used": interp.provider_used},
                    f"CP-SAT solver could not satisfy this change without violating hard constraints ({solver_res.diagnostic_notes}). Current timetable was NOT modified.",
                    interp.provider_used,
                )

    # Default fallback: run interpret_prompt so Admin sees grounded constraint interpretation
    interp = interpret_prompt(prompt, db, str(eff_dept_uuid))
    return (
        "general",
        "none",
        {"type": "interpretation", "interpretation": interp.model_dump()},
        (
            f"{interp.summary}\n\n"
            "You can ask me to:\n"
            "- *\"Move Prof. Arjun Mehta's Monday afternoon lecture to Tuesday morning\"*\n"
            "- *\"Four teachers (Dr. Priya Sharma, Prof. Arjun Mehta, ...) are unavailable for the next three days. Reschedule or cancel.\"*\n"
            "- *\"Show Prof. Vikram Singh's timetable\"*"
        ),
        interp.provider_used,
    )


def _handle_teacher_chat(
    db: Session,
    user: UserAccount,
    prompt: str,
) -> Tuple[str, str, Optional[Dict[str, Any]], str]:
    prompt_lower = prompt.lower().strip()
    teacher = None
    if user.linked_entity_id:
        teacher = db.query(Teacher).filter(Teacher.id == user.linked_entity_id).first()
    if not teacher:
        teacher = db.query(Teacher).filter(Teacher.email == user.email).first()
    if not teacher:
        return ("error", "none", None, "No faculty profile is linked to your account.")

    # Security guard: teachers cannot alter other teachers' timetables or publish
    other_teachers = [
        t for t in db.query(Teacher).filter(Teacher.department_id == teacher.department_id).all()
        if t.id != teacher.id
    ]
    mentioned_others = _match_teachers_in_prompt(
        prompt_lower,
        [{"id": str(t.id), "name": t.name, "short_name": t.short_name} for t in other_teachers],
    )
    if mentioned_others or "publish timetable" in prompt_lower:
        return (
            "permission_denied",
            "none",
            None,
            "Access restricted: Teachers can only view their own schedule and submit personal change requests. You cannot modify another teacher's timetable or publish institutional schedules.",
        )

    dept_id = teacher.department_id
    ver = _latest_version(db, dept_id, published_only=True)
    ctx = build_grounding_context(db, str(dept_id))
    active_days = ctx["working_days"]

    days = _resolve_relative_days(prompt_lower, active_days)
    slots = _extract_time_slots_from_text(prompt_lower)

    my_sessions = []
    if ver:
        q = db.query(ScheduledSession).filter(
            ScheduledSession.timetable_version_id == ver.id,
            ScheduledSession.teacher_id == teacher.id,
        )
        if days:
            q = q.filter(ScheduledSession.day_name.in_(days))
        my_sessions = q.all()

    formatted_all = _format_session_rows(db, my_sessions)
    impacted = [r for r in formatted_all if (not slots or r["slot_index"] in slots)]

    # Check if teacher is asking to submit unavailability / emergency / reschedule
    is_request = any(k in prompt_lower for k in (
        "unavailable", "emergency", "cannot take", "can't take", "reschedul", "move", "cancel", "leave", "absent"
    ))
    if is_request:
        req_type = "cancellation" if "cancel" in prompt_lower else ("reschedule" if ("move" in prompt_lower or "reschedul" in prompt_lower) else "availability")
        day_label = ", ".join(days) if days else "Specified day"
        slot_code = impacted[0]["slot_code"] if impacted else (f"TS{slots[0]}" if slots else None)
        payload = {
            "type": "teacher_request_proposal",
            "request_type": req_type,
            "day_name": days[0] if days else None,
            "time_slot_code": slot_code,
            "reason": prompt[:900],
            "affected_sessions": impacted,
        }
        if not ver:
            msg = (
                f"There is no published timetable currently, so no active sessions were found. "
                f"Would you still like to submit a **{req_type}** request to your Coordinator?"
            )
        elif not impacted:
            msg = (
                f"Checked published timetable **{ver.label}**: you have **0 scheduled sessions** matching **{day_label}**. "
                f"Would you like to submit an **{req_type}** request anyway for Coordinator review?"
            )
        else:
            msg = (
                f"Found **{len(impacted)}** of your published session(s) affected on **{day_label}**:\n"
                + "\n".join(f"- {s['day_name']} {s['slot_label']}: **{s['subject_code']}** ({s['group_label']}, {s['room_name']})" for s in impacted)
                + "\n\nConfirm below to route this request to your department Coordinator/Admin for approval."
            )
        return ("teacher_request_proposal", "pending_confirmation", payload, msg)

    # Otherwise: return teacher's published schedule
    if not ver:
        return ("schedule_lookup", "none", None, "No published timetable is available yet.")

    return (
        "schedule_lookup",
        "none",
        {"type": "timetable_preview", "version_label": ver.label, "sessions": impacted},
        f"Here are your **{len(impacted)}** published session(s) in **{ver.label}**:",
    )


def _handle_student_chat(
    db: Session,
    user: UserAccount,
    prompt: str,
) -> Tuple[str, str, Optional[Dict[str, Any]], str]:
    prompt_lower = prompt.lower().strip()

    # Security guard: students cannot modify or publish timetables
    if any(k in prompt_lower for k in ("publish ", "delete ", "approve ", "change everyone", "force move")):
        return (
            "permission_denied",
            "none",
            None,
            "Access restricted: Students cannot modify, approve, or publish institutional timetables. You can inspect published schedules and submit suggestions/queries to your Coordinator.",
        )

    dept_id = user.department_id
    ver = _latest_version(db, dept_id, published_only=True)
    ctx = build_grounding_context(db, str(dept_id) if dept_id else None)
    active_days = ctx["working_days"]

    # Determine student's allowed groups (own Division + Batches)
    own_group_ids: Set[uuid.UUID] = set()
    if user.linked_entity_id:
        own_group_ids.add(user.linked_entity_id)
        for b in db.query(Batch).filter(Batch.division_id == user.linked_entity_id).all():
            own_group_ids.add(b.id)

    # Check if student is sending a suggestion, complaint, or change request
    is_suggestion = any(k in prompt_lower for k in (
        "too many consecutive", "request a change", "suggest", "complaint", "complain",
        "can we change", "please move", "why was our lecture cancelled"
    ))

    # Lookup published timetable facts first!
    matched_teachers = _match_teachers_in_prompt(prompt_lower, ctx["teachers"])
    matched_subjects = [
        s for s in ctx["subjects"]
        if s["name"].lower() in prompt_lower
        or s["code"].lower() in prompt_lower
        or (len(s.get("short_name") or "") >= 2 and re.search(rf"\b{re.escape((s.get('short_name') or '').lower())}\b", prompt_lower))
    ]
    days = _resolve_relative_days(prompt_lower, active_days)

    facts_sessions: List[Dict[str, Any]] = []
    exceptions_list: List[Dict[str, Any]] = []
    if ver:
        q = db.query(ScheduledSession).filter(ScheduledSession.timetable_version_id == ver.id)
        if matched_teachers:
            # Teacher-wise published timetable lookup requested by student
            q = q.filter(ScheduledSession.teacher_id.in_([uuid.UUID(t["id"]) for t in matched_teachers]))
        elif own_group_ids:
            # Student's own division/batch schedule
            q = q.filter(ScheduledSession.target_group_id.in_(list(own_group_ids)))
        if days:
            q = q.filter(ScheduledSession.day_name.in_(days))
        if "practical" in prompt_lower or "lab" in prompt_lower:
            q = q.filter(ScheduledSession.session_type == "practical")

        raw_sessions = q.all()
        facts_sessions = _format_session_rows(db, raw_sessions)
        if matched_subjects:
            scodes = {s["code"] for s in matched_subjects}
            facts_sessions = [r for r in facts_sessions if r["subject_code"] in scodes]

        # Check exceptions (reschedules/cancellations) related to published or prior version
        exs = (
            db.query(SessionException)
            .filter(SessionException.timetable_version_id == ver.id)
            .all()
        )
        # Also include exceptions recorded on immediate parent version if ver is a repair
        if ver.parent_version_id:
            exs += db.query(SessionException).filter(SessionException.timetable_version_id == ver.parent_version_id).all()
        for ex in exs:
            exceptions_list.append({
                "date": ex.exception_date.isoformat(),
                "type": ex.exception_type,
                "reason": ex.reason,
            })

    if is_suggestion:
        cat = "cancellation" if "cancel" in prompt_lower else ("timetable-change" if "change" in prompt_lower else "conflict")
        fact_prefix = ""
        if exceptions_list:
            fact_prefix = (
                "**Published Schedule Facts:** Found "
                + f"{len(exceptions_list)} recorded schedule update(s)/exception(s): "
                + "; ".join(f"{e['type']} ({e['reason']})" for e in exceptions_list[:3])
                + "\n\n"
            )
        elif ver:
            fact_prefix = f"**Published Schedule Facts:** Currently active version is **{ver.label}**.\n\n"

        payload = {
            "type": "student_query_proposal",
            "category": cat,
            "message": prompt[:950],
            "exceptions": exceptions_list,
            "sessions": facts_sessions,
        }
        return (
            "student_query_proposal",
            "pending_confirmation",
            payload,
            fact_prefix + "Would you like to submit this suggestion/question to your department Coordinator so they can reply officially?",
        )

    if not ver:
        return ("schedule_lookup", "none", None, "No timetable has been published for your division yet.")

    if "reschedul" in prompt_lower or "cancel" in prompt_lower or "notice" in prompt_lower:
        notice_msg = f"**Published Timetable:** `{ver.label}` (v{ver.version_number}).\n"
        if exceptions_list:
            notice_msg += f"Found **{len(exceptions_list)}** recorded update(s): " + "; ".join(f"**{e['type']}**: {e['reason']}" for e in exceptions_list[:5])
        else:
            notice_msg += "No separate session-level cancellations/substitutions are recorded for the selected scope."
        return (
            "schedule_lookup",
            "none",
            {"type": "timetable_preview", "version_label": ver.label, "sessions": facts_sessions, "exceptions": exceptions_list},
            notice_msg,
        )

    if "next lecture" in prompt_lower or "next class" in prompt_lower:
        first = facts_sessions[0] if facts_sessions else None
        if first:
            txt = f"Your upcoming scheduled session in **{ver.label}** is **{first['subject_code']} ({first['subject_name']})** on **{first['day_name']} {first['slot_label']}** with **{first['teacher_name']}** in **{first['room_name']}**."
        else:
            txt = f"No matching upcoming sessions found in **{ver.label}**."
        return (
            "schedule_lookup",
            "none",
            {"type": "timetable_preview", "version_label": ver.label, "sessions": facts_sessions[:5]},
            txt,
        )

    scope_desc = (
        f"for **{', '.join(t['name'] for t in matched_teachers)}**" if matched_teachers
        else f"for your division/batch"
    )
    return (
        "schedule_lookup",
        "none",
        {"type": "timetable_preview", "version_label": ver.label, "sessions": facts_sessions},
        f"Published timetable facts {scope_desc} (**{ver.label}**): found **{len(facts_sessions)}** session(s).",
    )


# ---------------------------------------------------------------------------
# Public Entrypoints
# ---------------------------------------------------------------------------

def process_chat_message(
    db: Session,
    user: UserAccount,
    prompt: str,
    conversation_id: Optional[uuid.UUID] = None,
    department_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Persist user message, run role-aware AI assistant, and return both messages."""
    if conversation_id:
        conv = db.query(AssistantConversation).filter(AssistantConversation.id == conversation_id).first()
        if not conv:
            raise ValueError("Conversation not found.")
        if conv.user_id != user.id:
            raise PermissionError("Access denied: conversation belongs to another user.")
    else:
        eff_dept = department_id or user.department_id
        conv = AssistantConversation(
            user_id=user.id,
            role=user.role,
            department_id=eff_dept,
            title=prompt[:60].strip() or "AI Assistant Chat",
        )
        db.add(conv)
        db.flush()

    user_msg = AssistantMessage(
        conversation_id=conv.id,
        sender="user",
        content=prompt.strip(),
        action_status="none",
    )
    db.add(user_msg)
    db.flush()

    configured_provider = get_llm_provider().name
    actual_provider = "deterministic-db-router"

    blocked_reason = _contains_forbidden_action(prompt.lower())
    if blocked_reason:
        intent, action_status, payload, reply_text = ("security_blocked", "none", None, blocked_reason)
    elif user.role in ("admin", "coordinator"):
        intent, action_status, payload, reply_text, actual_provider = _handle_admin_or_coordinator_chat(
            db, user, prompt, department_id or conv.department_id
        )
    elif user.role == "teacher":
        intent, action_status, payload, reply_text = _handle_teacher_chat(db, user, prompt)
    elif user.role == "student":
        intent, action_status, payload, reply_text = _handle_student_chat(db, user, prompt)
    else:
        intent, action_status, payload, reply_text = ("general", "none", None, "Unsupported role.")

    ai_msg = AssistantMessage(
        conversation_id=conv.id,
        sender="assistant",
        content=reply_text,
        intent=intent,
        structured_payload=payload,
        action_status=action_status,
    )
    db.add(ai_msg)
    conv.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(conv)
    db.refresh(ai_msg)

    return {
        "conversation_id": str(conv.id),
        "user_message": {
            "id": str(user_msg.id),
            "sender": "user",
            "content": user_msg.content,
            "created_at": user_msg.created_at,
        },
        "assistant_message": {
            "id": str(ai_msg.id),
            "sender": "assistant",
            "content": ai_msg.content,
            "intent": ai_msg.intent,
            "structured_payload": ai_msg.structured_payload,
            "action_status": ai_msg.action_status,
            "created_at": ai_msg.created_at,
        },
        "configured_provider": configured_provider,
        "provider_used": actual_provider,
    }


def confirm_assistant_action(
    db: Session,
    user: UserAccount,
    message_id: uuid.UUID,
    decision: str,  # 'accept' | 'reject'
    publish_immediately: bool = False,
) -> Dict[str, Any]:
    """Execute or reject a pending structured proposal produced by the AI assistant."""
    msg = db.query(AssistantMessage).filter(AssistantMessage.id == message_id).first()
    if not msg:
        raise ValueError("Assistant message not found.")
    conv = db.query(AssistantConversation).filter(AssistantConversation.id == msg.conversation_id).first()
    if not conv or conv.user_id != user.id:
        raise PermissionError("Access denied: action belongs to another user.")
    if msg.action_status != "pending_confirmation":
        raise ValueError(f"Action already '{msg.action_status}'.")

    payload = msg.structured_payload or {}

    if decision == "reject":
        msg.action_status = "rejected"
        if msg.intent == "absence_reschedule" and payload.get("proposal_id"):
            prop = db.query(AbsenceProposal).filter(AbsenceProposal.id == uuid.UUID(payload["proposal_id"])).first()
            if prop and prop.status == "pending_review":
                prop.status = "rejected"
                prop.approved_by = user.id
        db.commit()
        return {"message_id": str(msg.id), "action_status": "rejected", "detail": "Proposal rejected. No active changes applied."}

    # ACCEPT path — strictly enforce RBAC per intent!
    if msg.intent == "absence_reschedule":
        if user.role != "admin" and not (user.role == "coordinator" and user.can_approve_timetable):
            raise PermissionError("Authorization required: Only Admin or authorized approvers can approve & publish absence rescheduling.")
        prop_id = uuid.UUID(payload["proposal_id"])
        result = approve_and_publish_absence_plan(db, prop_id, user.id, comment="Confirmed via AI Assistant")
        msg.action_status = "applied"
        db.commit()
        return {"message_id": str(msg.id), "action_status": "applied", "result": result}

    elif msg.intent == "schedule_change":
        if user.role not in ("admin", "coordinator"):
            raise PermissionError("Only Admin or Coordinator can confirm schedule change proposals.")
        ver_id = uuid.UUID(payload["proposed_version_id"])
        ver = db.query(TimetableVersion).filter(TimetableVersion.id == ver_id).first()
        if not ver:
            raise ValueError("Proposed timetable version no longer exists.")

        can_approve = user.role == "admin" or (user.role == "coordinator" and user.can_approve_timetable)
        if publish_immediately:
            if not can_approve:
                raise PermissionError("Only an authorized approver can publish.")
            prior = (
                db.query(TimetableVersion)
                .filter(
                    TimetableVersion.department_id == ver.department_id,
                    TimetableVersion.academic_year_code == ver.academic_year_code,
                    TimetableVersion.semester == ver.semester,
                    TimetableVersion.status == "published",
                    TimetableVersion.id != ver.id,
                )
                .all()
            )
            for old_v in prior:
                old_v.status = "archived"
            now = datetime.utcnow()
            ver.status = "published"
            ver.approved_by = user.id
            ver.approved_at = now
            ver.published_by = user.id
            ver.published_at = now
            notify_timetable_published(db, ver)
        else:
            ver.status = "approved" if can_approve else "pending_approval"
            ver.submitted_by = user.id
            ver.submitted_at = datetime.utcnow()
            if can_approve:
                ver.approved_by = user.id
                ver.approved_at = datetime.utcnow()

        record_audit_event(
            db=db,
            action="ASSISTANT_SCHEDULE_PROPOSAL_APPLIED",
            entity_type="TIMETABLE_VERSION",
            user_id=user.id,
            entity_id=ver.id,
            payload={"version_status": ver.status, "published": publish_immediately},
        )
        msg.action_status = "applied"
        db.commit()
        return {"message_id": str(msg.id), "action_status": "applied", "version_id": str(ver.id), "version_status": ver.status}

    elif msg.intent == "teacher_request_proposal":
        if user.role != "teacher":
            raise PermissionError("Only teachers can submit teacher schedule requests.")
        teacher = None
        if user.linked_entity_id:
            teacher = db.query(Teacher).filter(Teacher.id == user.linked_entity_id).first()
        if not teacher:
            teacher = db.query(Teacher).filter(Teacher.email == user.email).first()
        if not teacher:
            raise ValueError("Teacher profile not found.")
        req = TeacherRequest(
            teacher_id=teacher.id,
            department_id=teacher.department_id,
            submitted_by=user.id,
            request_type=payload.get("request_type", "reschedule"),
            day_name=payload.get("day_name"),
            time_slot_code=payload.get("time_slot_code"),
            reason=payload.get("reason", msg.content)[:1000],
            status="pending",
        )
        db.add(req)
        db.flush()
        record_audit_event(
            db=db,
            action="TEACHER_REQUEST_CREATED_VIA_ASSISTANT",
            entity_type="TEACHER_REQUEST",
            user_id=user.id,
            entity_id=req.id,
            payload={"day_name": req.day_name, "request_type": req.request_type},
        )
        msg.action_status = "applied"
        db.commit()
        return {"message_id": str(msg.id), "action_status": "applied", "request_id": str(req.id), "status": req.status}

    elif msg.intent == "student_query_proposal":
        if user.role != "student":
            raise PermissionError("Only students can submit student queries here.")
        if not user.department_id:
            raise ValueError("Student account has no assigned department.")
        q_obj = UserQuery(
            submitted_by=user.id,
            submitter_role="student",
            department_id=user.department_id,
            category=payload.get("category", "other"),
            message=payload.get("message", msg.content)[:1000],
            status="open",
        )
        db.add(q_obj)
        db.flush()
        record_audit_event(
            db=db,
            action="USER_QUERY_CREATED_VIA_ASSISTANT",
            entity_type="USER_QUERY",
            user_id=user.id,
            entity_id=q_obj.id,
            payload={"category": q_obj.category},
        )
        msg.action_status = "applied"
        db.commit()
        return {"message_id": str(msg.id), "action_status": "applied", "query_id": str(q_obj.id), "status": q_obj.status}

    raise ValueError(f"Unsupported pending action intent '{msg.intent}'.")
