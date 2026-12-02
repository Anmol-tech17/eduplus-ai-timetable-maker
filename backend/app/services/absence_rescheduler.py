"""
backend/app/services/absence_rescheduler.py
EduPlus AI Timetable Maker — Post-Publication Teacher Absence Rescheduling Engine

Workflow:
1. Inspects a published TimetableVersion and identifies all sessions taught by
   the unavailable teacher(s) on the unavailable day(s).
2. Preserves all unaffected sessions as pinned (is_frozen=True).
3. Blocks unavailable teachers across all slots on unavailable days.
4. Attempts OR-Tools CP-SAT localized rescheduling onto remaining valid days/slots.
5. For any sessions that cannot be rescheduled onto remaining days, searches
   TeacherQualification for qualified, conflict-free substitute teachers within
   workload caps and verifies via CP-SAT.
6. Any remaining unschedulable session is explicitly flagged as
   'proposed_cancellation' (never silently cancelled).
7. Runs the independent validator on the combined result and persists an
   AbsenceProposal + candidate TimetableVersion awaiting Admin approval.
"""

from __future__ import annotations

import copy
import uuid
from collections import defaultdict
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Set, Tuple
from sqlalchemy.orm import Session

from backend.app.engine.input_builder import SchedulingInputBuilder
from backend.app.engine.persistence import persist_generation_result
from backend.app.engine.solver import run_solver
from backend.app.engine.types import (
    ScheduledSessionInfo,
    SchedulingInput,
    SlotKey,
    SolverResult,
    SolverStatus,
    TeachingAssignmentInfo,
    ViolationLevel,
)
from backend.app.engine.validator import validate_timetable
from backend.app.models.academic import AcademicYear, Batch, Division, Subject
from backend.app.models.assistant import AbsenceProposal
from backend.app.models.faculty import Teacher, TeacherQualification
from backend.app.models.room import Room
from backend.app.models.scheduling import TimeSlot
from backend.app.models.timetable import ScheduledSession, SessionException, TimetableVersion
from backend.app.services.audit import record_audit_event
from backend.app.services.notifications import (
    _resolve_student_user_ids_for_groups,
    _resolve_teacher_user_ids,
    notify_users,
)


def _session_to_info(
    s: ScheduledSession,
    ta_subject_map: Dict[str, str],
    slot_idx_map: Dict[str, int],
    is_frozen: bool = True,
) -> ScheduledSessionInfo:
    return ScheduledSessionInfo(
        assignment_id=str(s.teaching_assignment_id),
        teacher_id=str(s.teacher_id),
        subject_id=ta_subject_map.get(str(s.teaching_assignment_id), str(s.teaching_assignment_id)),
        subject_name="",
        room_id=str(s.room_id),
        day_name=s.day_name,
        slot_index=slot_idx_map.get(str(s.time_slot_id), 0),
        session_type=s.session_type,
        target_group_type=s.target_group_type,
        target_group_id=str(s.target_group_id),
        duration_slots=2 if s.session_type == "practical" else 1,
        is_frozen=is_frozen,
    )


def analyze_and_propose_absence_plan(
    db: Session,
    department_id: uuid.UUID,
    source_version_id: Optional[uuid.UUID],
    unavailable_teacher_ids: List[uuid.UUID],
    unavailable_days: List[str],
    actor_user_id: uuid.UUID,
    start_date: Optional[date] = None,
    reason: Optional[str] = None,
    allow_substitution: bool = True,
    time_limit_seconds: int = 20,
) -> Dict[str, Any]:
    """
    Analyze teacher absences against the published timetable and produce an
    AbsenceProposal + candidate TimetableVersion (never mutates published schedule).
    """
    if source_version_id:
        source_ver = db.query(TimetableVersion).filter(TimetableVersion.id == source_version_id).first()
    else:
        source_ver = (
            db.query(TimetableVersion)
            .filter(TimetableVersion.department_id == department_id, TimetableVersion.status == "published")
            .order_by(TimetableVersion.published_at.desc(), TimetableVersion.version_number.desc())
            .first()
        )
        if not source_ver:
            source_ver = (
                db.query(TimetableVersion)
                .filter(TimetableVersion.department_id == department_id)
                .order_by(TimetableVersion.version_number.desc())
                .first()
            )

    if not source_ver:
        raise ValueError("No timetable version found for this department.")

    db_sessions = (
        db.query(ScheduledSession)
        .filter(ScheduledSession.timetable_version_id == source_ver.id)
        .all()
    )
    if not db_sessions:
        raise ValueError("Source timetable version contains no scheduled sessions.")

    builder = SchedulingInputBuilder(db)
    full_input = builder.build(str(department_id))

    time_slots = db.query(TimeSlot).order_by(TimeSlot.slot_index).all()
    slot_idx_map = {str(ts.id): ts.slot_index for ts in time_slots}
    slot_label_map = {ts.slot_index: ts.label for ts in time_slots}
    all_slot_indices = [ts.slot_index for ts in time_slots]

    teachers = {str(t.id): t for t in db.query(Teacher).filter(Teacher.department_id == department_id).all()}
    subjects = {str(s.id): s for s in db.query(Subject).filter(Subject.department_id == department_id).all()}
    rooms = {str(r.id): r for r in db.query(Room).filter(Room.department_id == department_id).all()}
    divs = {str(d.id): d for d in db.query(Division).all()}
    batches = {str(b.id): b for b in db.query(Batch).all()}

    ta_map = {a.id: a for a in full_input.assignments}
    ta_subject_map = {a.id: a.subject_id for a in full_input.assignments}

    unavail_teacher_set = {str(tid) for tid in unavailable_teacher_ids}
    unavail_day_set = {d.strip().capitalize() for d in unavailable_days if d and d.strip()}

    # Inject hard unavailability into scheduling input for all slots on unavailable_days
    for t_info in full_input.teachers:
        if t_info.id in unavail_teacher_set:
            existing_keys = {(u.day_name, u.slot_index) for u in t_info.unavailable_slots}
            for d_name in unavail_day_set:
                for s_idx in all_slot_indices:
                    if (d_name, s_idx) not in existing_keys:
                        t_info.unavailable_slots.append(SlotKey(day_name=d_name, slot_index=s_idx))

    # Partition sessions: unaffected (keep pinned) vs impacted
    pinned_unaffected: List[ScheduledSessionInfo] = []
    impacted_db: List[ScheduledSession] = []
    for s in db_sessions:
        if str(s.teacher_id) in unavail_teacher_set and s.day_name in unavail_day_set:
            impacted_db.append(s)
        else:
            pinned_unaffected.append(_session_to_info(s, ta_subject_map, slot_idx_map, is_frozen=True))

    if not impacted_db:
        return {
            "proposal_id": None,
            "source_version_id": str(source_ver.id),
            "source_version_label": source_ver.label,
            "proposed_version_id": None,
            "status": "no_impact",
            "message": "None of the selected teachers have scheduled classes on the specified unavailable day(s).",
            "impacted_sessions": [],
            "resolutions": [],
            "counts": {
                "total_sessions": len(db_sessions),
                "unchanged": len(db_sessions),
                "impacted": 0,
                "rescheduled": 0,
                "substituted": 0,
                "proposed_cancelled": 0,
            },
            "hard_violations": 0,
            "soft_violations": 0,
        }

    # Build teacher workload & qualifications maps
    teacher_loads: Dict[str, int] = defaultdict(int)
    for ps in pinned_unaffected:
        teacher_loads[ps.teacher_id] += ps.duration_slots

    quals_by_subject: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    if teachers:
        qual_rows = (
            db.query(TeacherQualification)
            .filter(TeacherQualification.teacher_id.in_(list(teachers.keys())))
            .all()
        )
        for q in qual_rows:
            quals_by_subject[str(q.subject_id)].append((str(q.teacher_id), q.qualification_level))
        # Sort primary before secondary
        for sid in quals_by_subject:
            quals_by_subject[sid].sort(key=lambda pair: 0 if pair[1] == "primary" else 1)

    def _group_label(s_type_grp: str, grp_id: str) -> str:
        if s_type_grp == "batch" and grp_id in batches:
            b = batches[grp_id]
            d = divs.get(str(b.division_id))
            return f"Div {d.name} ({b.name})" if d else b.name
        if grp_id in divs:
            return f"Div {divs[grp_id].name}"
        return grp_id[:8]

    def _describe_db_session(s: ScheduledSession) -> Dict[str, Any]:
        subj_id = ta_subject_map.get(str(s.teaching_assignment_id), "")
        subj = subjects.get(subj_id)
        tchr = teachers.get(str(s.teacher_id))
        rm = rooms.get(str(s.room_id))
        s_idx = slot_idx_map.get(str(s.time_slot_id), 0)
        return {
            "session_id": str(s.id),
            "assignment_id": str(s.teaching_assignment_id),
            "subject_id": subj_id,
            "subject_code": subj.code if subj else "",
            "subject_name": subj.name if subj else "",
            "teacher_id": str(s.teacher_id),
            "teacher_name": tchr.name if tchr else "",
            "day_name": s.day_name,
            "slot_index": s_idx,
            "slot_label": slot_label_map.get(s_idx, f"TS{s_idx}"),
            "room_id": str(s.room_id),
            "room_name": rm.name if rm else "",
            "session_type": s.session_type,
            "target_group_type": s.target_group_type,
            "target_group_id": str(s.target_group_id),
            "group_label": _group_label(s.target_group_type, str(s.target_group_id)),
        }

    impacted_descriptions = [_describe_db_session(s) for s in impacted_db]

    # Solve incrementally using CP-SAT so as many sessions as mathematically possible
    # are rescheduled or substituted, while truly impossible ones become proposed_cancellations.
    working_pinned: List[ScheduledSessionInfo] = list(pinned_unaffected)
    resolutions: List[Dict[str, Any]] = []
    rescheduled_count = 0
    substituted_count = 0
    cancelled_count = 0
    cancelled_counts_by_assignment: Dict[str, int] = defaultdict(int)

    for s, desc in zip(impacted_db, impacted_descriptions):
        aid = str(s.teaching_assignment_id)
        base_ta = ta_map.get(aid)
        if not base_ta:
            cancelled_count += 1
            cancelled_counts_by_assignment[aid] += 1
            resolutions.append({
                "outcome": "proposed_cancelled",
                "original": desc,
                "proposed": None,
                "reason": "Missing teaching assignment record.",
            })
            continue

        dur = 2 if s.session_type == "practical" else 1

        def _try_solve_single(cand_teacher_id: str, limit_s: int) -> Optional[ScheduledSessionInfo]:
            temp_id = str(uuid.uuid4())
            cand_ta = TeachingAssignmentInfo(
                id=temp_id,
                subject_id=base_ta.subject_id,
                division_id=base_ta.division_id,
                teacher_id=cand_teacher_id,
                session_type=base_ta.session_type,
                batch_id=base_ta.batch_id,
                enrollment_group_id=base_ta.enrollment_group_id,
                weekly_count=1,
                duration_slots=dur,
            )
            step_inp = copy.deepcopy(full_input)
            step_inp.assignments = [cand_ta]
            solve_res = run_solver(step_inp, time_limit_seconds=limit_s, pinned_sessions=working_pinned)
            if solve_res.status not in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE):
                return None
            return next((x for x in solve_res.sessions if not x.is_frozen and x.assignment_id == temp_id), None)

        # Attempt 1: Reschedule same teacher on remaining active days via CP-SAT
        new_sess = _try_solve_single(base_ta.teacher_id, max(5, time_limit_seconds // max(1, len(impacted_db))))

        if new_sess is not None:
            working_pinned.append(ScheduledSessionInfo(
                assignment_id=aid,
                teacher_id=new_sess.teacher_id,
                subject_id=base_ta.subject_id,
                subject_name=desc["subject_name"],
                room_id=new_sess.room_id,
                day_name=new_sess.day_name,
                slot_index=new_sess.slot_index,
                session_type=new_sess.session_type,
                target_group_type=new_sess.target_group_type,
                target_group_id=new_sess.target_group_id,
                duration_slots=dur,
                is_frozen=True,
            ))
            teacher_loads[new_sess.teacher_id] += dur
            rescheduled_count += 1
            rm_new = rooms.get(new_sess.room_id)
            resolutions.append({
                "outcome": "rescheduled",
                "original": desc,
                "proposed": {
                    "teacher_id": new_sess.teacher_id,
                    "teacher_name": desc["teacher_name"],
                    "day_name": new_sess.day_name,
                    "slot_index": new_sess.slot_index,
                    "slot_label": slot_label_map.get(new_sess.slot_index, f"TS{new_sess.slot_index}"),
                    "room_id": new_sess.room_id,
                    "room_name": rm_new.name if rm_new else "",
                },
                "reason": f"Rescheduled via CP-SAT from {desc['day_name']} {desc['slot_label']} to {new_sess.day_name} {slot_label_map.get(new_sess.slot_index, '')}.",
            })
            continue

        # Attempt 2: Find a qualified substitute teacher & verify via CP-SAT
        substituted = False
        if allow_substitution:
            candidates = quals_by_subject.get(base_ta.subject_id, [])
            for cand_tid, qlevel in candidates:
                if cand_tid in unavail_teacher_set:
                    continue
                cand_teacher = teachers.get(cand_tid)
                if not cand_teacher:
                    continue
                if teacher_loads.get(cand_tid, 0) + dur > cand_teacher.weekly_workload_cap:
                    continue

                sub_sess = _try_solve_single(cand_tid, 5)
                if sub_sess is not None:
                    working_pinned.append(ScheduledSessionInfo(
                        assignment_id=aid,
                        teacher_id=cand_tid,
                        subject_id=base_ta.subject_id,
                        subject_name=desc["subject_name"],
                        room_id=sub_sess.room_id,
                        day_name=sub_sess.day_name,
                        slot_index=sub_sess.slot_index,
                        session_type=sub_sess.session_type,
                        target_group_type=sub_sess.target_group_type,
                        target_group_id=sub_sess.target_group_id,
                        duration_slots=dur,
                        is_frozen=True,
                    ))
                    teacher_loads[cand_tid] += dur
                    substituted_count += 1
                    substituted = True
                    rm_sub = rooms.get(sub_sess.room_id)
                    resolutions.append({
                        "outcome": "substituted",
                        "original": desc,
                        "proposed": {
                            "teacher_id": cand_tid,
                            "teacher_name": cand_teacher.name,
                            "qualification_level": qlevel,
                            "day_name": sub_sess.day_name,
                            "slot_index": sub_sess.slot_index,
                            "slot_label": slot_label_map.get(sub_sess.slot_index, f"TS{sub_sess.slot_index}"),
                            "room_id": sub_sess.room_id,
                            "room_name": rm_sub.name if rm_sub else "",
                        },
                        "reason": f"Assigned qualified {qlevel} substitute {cand_teacher.name} (original teacher unavailable).",
                    })
                    break

        if not substituted:
            cancelled_count += 1
            cancelled_counts_by_assignment[aid] += 1
            resolutions.append({
                "outcome": "proposed_cancelled",
                "original": desc,
                "proposed": None,
                "reason": "No conflict-free slot on remaining active days and no conflict-free qualified substitute available within workload limits.",
            })

    # Re-tag is_frozen=False on rescheduled/substituted sessions so comparison & future repairs distinguish them
    final_sessions = list(pinned_unaffected)
    rescheduled_or_sub_keys = set()
    for r in resolutions:
        if r["outcome"] in ("rescheduled", "substituted") and r["proposed"]:
            p = r["proposed"]
            o = r["original"]
            rescheduled_or_sub_keys.add((o["assignment_id"], p["day_name"], p["slot_index"]))
            final_sessions.append(ScheduledSessionInfo(
                assignment_id=o["assignment_id"],
                teacher_id=p["teacher_id"],
                subject_id=o["subject_id"],
                subject_name=o["subject_name"],
                room_id=p["room_id"],
                day_name=p["day_name"],
                slot_index=p["slot_index"],
                session_type=o["session_type"],
                target_group_type=o["target_group_type"],
                target_group_id=o["target_group_id"],
                duration_slots=2 if o["session_type"] == "practical" else 1,
                is_frozen=False,
            ))

    # Validate with independent validator (adjust weekly_count only for explicitly tracked proposed_cancellations)
    val_input = copy.deepcopy(full_input)
    for a in val_input.assignments:
        c_cnt = cancelled_counts_by_assignment.get(a.id, 0)
        if c_cnt > 0:
            a.weekly_count = max(0, a.weekly_count - c_cnt)
    # Remove any assignments with 0 remaining count from validation A10 check
    val_input.assignments = [a for a in val_input.assignments if a.weekly_count > 0]

    violations = validate_timetable(final_sessions, val_input, check_soft=True)
    hard_count = sum(1 for v in violations if v.level == ViolationLevel.A)
    soft_count = sum(1 for v in violations if v.level != ViolationLevel.A)

    synthetic_solver_result = SolverResult(
        status=SolverStatus.FEASIBLE if cancelled_count > 0 else SolverStatus.OPTIMAL,
        sessions=final_sessions,
        violations=violations,
        solver_time_ms=0,
        diagnostic_notes=(
            f"Absence repair proposal from v{source_ver.version_number}: "
            f"{rescheduled_count} rescheduled, {substituted_count} substituted, {cancelled_count} proposed cancellations."
        ),
    )

    label = f"{source_ver.label} (Absence Repair Draft)"[:128]
    proposed_ver = persist_generation_result(
        db=db,
        scheduling_input=full_input,
        solver_result=synthetic_solver_result,
        violations=violations,
        department_id=str(department_id),
        label=label,
        academic_year_code=source_ver.academic_year_code,
        semester=source_ver.semester,
        parent_version_id=str(source_ver.id),
        is_repair=True,
    )

    summary_counts = {
        "total_original_sessions": len(db_sessions),
        "unchanged": len(pinned_unaffected),
        "impacted": len(impacted_db),
        "moved_rescheduled": rescheduled_count,
        "substituted": substituted_count,
        "proposed_cancelled": cancelled_count,
        "proposed_total_sessions": len(final_sessions),
    }

    proposal = AbsenceProposal(
        department_id=department_id,
        source_version_id=source_ver.id,
        proposed_version_id=proposed_ver.id if proposed_ver else None,
        created_by=actor_user_id,
        unavailable_teacher_ids=[str(tid) for tid in unavailable_teacher_ids],
        unavailable_days=sorted(unavail_day_set),
        start_date=start_date,
        reason=reason,
        impacted_session_ids=[str(s.id) for s in impacted_db],
        resolution_plan={
            "counts": summary_counts,
            "resolutions": resolutions,
        },
        status="pending_review",
    )
    db.add(proposal)
    db.flush()

    record_audit_event(
        db=db,
        action="ABSENCE_PROPOSAL_CREATED",
        entity_type="ABSENCE_PROPOSAL",
        user_id=actor_user_id,
        entity_id=proposal.id,
        payload={
            "source_version_id": str(source_ver.id),
            "proposed_version_id": str(proposed_ver.id) if proposed_ver else None,
            "unavailable_days": sorted(unavail_day_set),
            "counts": summary_counts,
        },
    )
    db.commit()
    db.refresh(proposal)

    return {
        "proposal_id": str(proposal.id),
        "source_version_id": str(source_ver.id),
        "source_version_label": source_ver.label,
        "proposed_version_id": str(proposed_ver.id) if proposed_ver else None,
        "status": proposal.status,
        "unavailable_days": sorted(unavail_day_set),
        "unavailable_teachers": [
            {"id": str(tid), "name": teachers[str(tid)].name if str(tid) in teachers else str(tid)}
            for tid in unavailable_teacher_ids
        ],
        "impacted_sessions": impacted_descriptions,
        "resolutions": resolutions,
        "counts": summary_counts,
        "hard_violations": hard_count,
        "soft_violations": soft_count,
    }


def approve_and_publish_absence_plan(
    db: Session,
    proposal_id: uuid.UUID,
    approver_user_id: uuid.UUID,
    comment: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Approve and publish an AbsenceProposal's proposed_version, record SessionExceptions,
    preserve prior published versions as archived, and notify only affected users.
    """
    proposal = db.query(AbsenceProposal).filter(AbsenceProposal.id == proposal_id).first()
    if not proposal:
        raise ValueError("Absence proposal not found.")
    if proposal.status != "pending_review":
        raise ValueError(f"Absence proposal is already '{proposal.status}'.")
    if not proposal.proposed_version_id:
        raise ValueError("Absence proposal has no generated candidate version.")

    proposed_ver = db.query(TimetableVersion).filter(TimetableVersion.id == proposal.proposed_version_id).first()
    if not proposed_ver:
        raise ValueError("Proposed timetable version not found.")

    # Verify zero Level A hard violations
    from backend.app.models.timetable import Violation
    hard_viol = (
        db.query(Violation)
        .filter(Violation.timetable_version_id == proposed_ver.id, Violation.rule_level == "A")
        .count()
    )
    if hard_viol > 0:
        raise ValueError(f"Cannot publish: {hard_viol} Level A hard violation(s) remain.")

    # Archive prior published versions for this scope
    prior_published = (
        db.query(TimetableVersion)
        .filter(
            TimetableVersion.department_id == proposed_ver.department_id,
            TimetableVersion.academic_year_code == proposed_ver.academic_year_code,
            TimetableVersion.semester == proposed_ver.semester,
            TimetableVersion.status == "published",
            TimetableVersion.id != proposed_ver.id,
        )
        .all()
    )
    for old_v in prior_published:
        old_v.status = "archived"

    now = datetime.utcnow()
    proposed_ver.status = "published"
    proposed_ver.approved_by = approver_user_id
    proposed_ver.approved_at = now
    proposed_ver.approval_comment = comment or "Approved via Absence Rescheduling workflow"
    proposed_ver.published_by = approver_user_id
    proposed_ver.published_at = now

    # Record SessionExceptions on source_version_id and collect affected recipients
    affected_teacher_ids: Set[uuid.UUID] = set()
    affected_div_ids: Set[uuid.UUID] = set()
    affected_batch_ids: Set[uuid.UUID] = set()
    slot_by_idx = {ts.slot_index: ts.id for ts in db.query(TimeSlot).all()}
    ex_date = proposal.start_date or date.today()
    resolutions = (proposal.resolution_plan or {}).get("resolutions", [])

    for r in resolutions:
        orig = r["original"]
        outcome = r["outcome"]
        prop = r.get("proposed") or {}
        try:
            orig_sess_id = uuid.UUID(orig["session_id"])
            orig_teacher_id = uuid.UUID(orig["teacher_id"])
            affected_teacher_ids.add(orig_teacher_id)
            if prop.get("teacher_id"):
                affected_teacher_ids.add(uuid.UUID(prop["teacher_id"]))
            if orig.get("target_group_type") == "division":
                affected_div_ids.add(uuid.UUID(orig["target_group_id"]))
            elif orig.get("target_group_type") == "batch":
                affected_batch_ids.add(uuid.UUID(orig["target_group_id"]))

            ex_type = (
                "cancelled" if outcome == "proposed_cancelled"
                else "substituted" if outcome == "substituted"
                else "rescheduled"
            )
            db.add(SessionException(
                timetable_version_id=proposal.source_version_id,
                scheduled_session_id=orig_sess_id,
                exception_date=ex_date,
                exception_type=ex_type,
                substitute_teacher_id=uuid.UUID(prop["teacher_id"]) if ex_type == "substituted" and prop.get("teacher_id") else None,
                alternate_room_id=uuid.UUID(prop["room_id"]) if prop.get("room_id") else None,
                alternate_slot_id=slot_by_idx.get(prop["slot_index"]) if prop.get("slot_index") else None,
                reason=r.get("reason") or proposal.reason or "Faculty unavailability",
                requires_makeup=(ex_type == "cancelled"),
                created_by=approver_user_id,
            ))
        except Exception:
            continue

    proposal.status = "approved_published"
    proposal.approved_by = approver_user_id

    # Targeted notifications to ONLY affected teachers & students
    teacher_uids = _resolve_teacher_user_ids(db, affected_teacher_ids)
    student_uids = _resolve_student_user_ids_for_groups(db, affected_div_ids, affected_batch_ids)
    counts = (proposal.resolution_plan or {}).get("counts", {})
    notif_msg = (
        f"Published timetable update v{proposed_ver.version_number} due to faculty unavailability "
        f"({', '.join(proposal.unavailable_days)}): "
        f"{counts.get('moved_rescheduled', 0)} rescheduled, "
        f"{counts.get('substituted', 0)} substituted, "
        f"{counts.get('proposed_cancelled', 0)} cancelled."
    )
    notified_count = notify_users(
        db=db,
        user_ids=teacher_uids | student_uids,
        notification_type="absence_rescheduled",
        title="Schedule Updated Due to Faculty Unavailability",
        message=notif_msg,
        department_id=proposal.department_id,
        related_entity_type="TIMETABLE_VERSION",
        related_entity_id=proposed_ver.id,
    )

    record_audit_event(
        db=db,
        action="ABSENCE_PLAN_APPROVED_PUBLISHED",
        entity_type="ABSENCE_PROPOSAL",
        user_id=approver_user_id,
        entity_id=proposal.id,
        payload={
            "source_version_id": str(proposal.source_version_id),
            "published_version_id": str(proposed_ver.id),
            "notified_users": notified_count,
            "counts": counts,
        },
    )
    db.commit()

    return {
        "proposal_id": str(proposal.id),
        "status": proposal.status,
        "published_version_id": str(proposed_ver.id),
        "version_number": proposed_ver.version_number,
        "notified_users_count": notified_count,
        "counts": counts,
    }
