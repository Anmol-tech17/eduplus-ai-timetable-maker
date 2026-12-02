"""
backend/app/api/v1/data_management.py
EduPlus AI Timetable Maker — Institutional Data Overview, Validation, Manual Setup & CSV Import

Provides:
- GET  /api/v1/data/overview                 (Admin, Coordinator — clearly flags DEMO DATA)
- GET  /api/v1/data/validate-dataset         (Admin, Coordinator — pre-generation readiness checks)
- POST /api/v1/data/assignments              (Admin, Coordinator — create teaching assignment + requirement)
- DELETE /api/v1/data/assignments/{id}       (Admin, Coordinator)
- POST /api/v1/data/teacher-qualifications   (Admin, Coordinator — assign subject qualification)
- POST /api/v1/data/teacher-availability     (Admin, Coordinator, or Teacher for self)
- POST /api/v1/data/holidays                 (Admin, Coordinator — add institutional holiday)
- DELETE /api/v1/data/holidays/{id}          (Admin, Coordinator)
- GET  /api/v1/data/import/templates/{entity_type}
- POST /api/v1/data/import/preview           (CSV text or JSON rows -> row-by-row validation)
- POST /api/v1/data/import/upload            (Multipart .csv/.xlsx file upload -> same validation)
- POST /api/v1/data/import/commit            (Admin, Coordinator — transactional DB upsert + audit log)
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import date, datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.api.deps import assert_department_access, get_db, require_roles
from backend.app.models.academic import AcademicYear, Batch, Department, Division, Subject
from backend.app.models.faculty import Teacher, TeacherAvailability, TeacherQualification
from backend.app.models.room import Room
from backend.app.models.scheduling import (
    DivisionLunchPolicy,
    InstitutionalHoliday,
    SessionRequirement,
    TeachingAssignment,
    TimeSlot,
    WorkingDay,
)
from backend.app.models.security import UserAccount
from backend.app.services.audit import record_audit_event

router = APIRouter(prefix="/data", tags=["Data Management"])


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------

class AssignmentCreateIn(BaseModel):
    department_id: UUID
    subject_id: UUID
    division_id: UUID
    teacher_id: UUID
    session_type: str = Field(..., pattern="^(lecture|tutorial|practical)$")
    batch_id: Optional[UUID] = None
    weekly_count: int = Field(default=3, ge=1, le=10)
    duration_hours: int = Field(default=1, ge=1, le=2)


class QualificationCreateIn(BaseModel):
    teacher_id: UUID
    subject_id: UUID
    qualification_level: str = Field(default="primary", pattern="^(primary|secondary)$")


class AvailabilityCreateIn(BaseModel):
    teacher_id: UUID
    day_name: str
    time_slot_id: UUID
    availability_type: str = Field(default="unavailable", pattern="^(unavailable|preferred)$")


class HolidayCreateIn(BaseModel):
    department_id: UUID
    holiday_date: date
    name: str = Field(..., min_length=2, max_length=128)
    is_full_day: bool = True


class ImportPreviewRequest(BaseModel):
    department_id: UUID
    entity_type: str
    csv_text: Optional[str] = None
    rows: Optional[List[Dict[str, Any]]] = None


class ImportCommitRequest(BaseModel):
    department_id: UUID
    entity_type: str
    rows: List[Dict[str, Any]]


CSV_TEMPLATES: Dict[str, str] = {
    "teachers": (
        "name,short_name,designation,weekly_workload_cap,email\n"
        "Dr. Neha Kulkarni,N.Kulkarni,Associate Professor,16,neha.kulkarni@example.edu\n"
    ),
    "subjects": (
        "code,name,short_name,year_number,ltp_credits,is_elective\n"
        "AIML308,Reinforcement Learning,RL,3,3-0-2,false\n"
    ),
    "rooms": (
        "name,type,capacity,floor\n"
        "CR303,classroom,65,3\n"
        "LAB07,laboratory,25,3\n"
    ),
    "divisions": (
        "year_number,division_name,strength,batches\n"
        "3,C,60,B1:20;B2:20;B3:20\n"
    ),
    "assignments": (
        "year_number,division_name,subject_code,teacher_email,session_type,batch_name,weekly_count,duration_hours\n"
        "3,A,AIML301,admin@eduplus.demo,lecture,,3,1\n"
        "3,A,AIML301,teacher@eduplus.demo,practical,B1,1,2\n"
    ),
    "teacher_qualifications": (
        "teacher_email,subject_code,qualification_level\n"
        "r.kumar@eduplus.demo,AIML301,secondary\n"
    ),
    "teacher_availability": (
        "teacher_email,day_name,slot_code,availability_type\n"
        "teacher@eduplus.demo,Friday,TS9,unavailable\n"
    ),
    "holidays": (
        "holiday_date,name,is_full_day\n"
        "2026-10-02,Gandhi Jayanti,true\n"
    ),
}


def _resolve_dept(db: Session, current_user: UserAccount, department_id: Optional[UUID]) -> Department:
    if department_id:
        assert_department_access(current_user, department_id)
        dept = db.query(Department).filter(Department.id == department_id).first()
    elif current_user.department_id:
        dept = db.query(Department).filter(Department.id == current_user.department_id).first()
    else:
        dept = db.query(Department).first()
    if not dept:
        raise HTTPException(status_code=404, detail="Department not found.")
    return dept


def _is_demo_department(dept: Department) -> bool:
    return dept.code == "AIML" and dept.college_name == "Example Engineering College"


# ---------------------------------------------------------------------------
# Dataset Validation Helper
# ---------------------------------------------------------------------------

def run_dataset_validation(db: Session, dept: Department) -> Dict[str, Any]:
    """Check whether institutional data for a department is complete and schedulable."""
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    working_days = db.query(WorkingDay).filter(
        WorkingDay.department_id == dept.id, WorkingDay.is_active == True
    ).all()
    time_slots = db.query(TimeSlot).order_by(TimeSlot.slot_index).all()
    rooms = db.query(Room).filter(Room.department_id == dept.id).all()
    teachers = db.query(Teacher).filter(Teacher.department_id == dept.id).all()
    ays = db.query(AcademicYear).filter(AcademicYear.department_id == dept.id).all()
    ay_ids = [ay.id for ay in ays]
    divs = db.query(Division).filter(Division.academic_year_id.in_(ay_ids)).all() if ay_ids else []
    div_ids = [d.id for d in divs]
    batches = db.query(Batch).filter(Batch.division_id.in_(div_ids)).all() if div_ids else []
    assignments = db.query(TeachingAssignment).filter(TeachingAssignment.division_id.in_(div_ids)).all() if div_ids else []

    if not working_days:
        errors.append({"code": "NO_WORKING_DAYS", "message": "No active working days configured for this department."})
    if not time_slots:
        errors.append({"code": "NO_TIME_SLOTS", "message": "No daily time slots configured in the system."})
    if not teachers:
        errors.append({"code": "NO_TEACHERS", "message": "No teachers registered in this department."})
    if not rooms:
        errors.append({"code": "NO_ROOMS", "message": "No classrooms or laboratories registered in this department."})
    if not assignments:
        errors.append({"code": "NO_ASSIGNMENTS", "message": "No teaching assignments defined. Add or import assignments before generating."})

    classrooms = [r for r in rooms if r.type == "classroom"]
    labs = [r for r in rooms if r.type == "laboratory"]
    div_map = {d.id: d for d in divs}
    batch_map = {b.id: b for b in batches}
    teacher_map = {t.id: t for t in teachers}

    # Check capacity, room type, and workload feasibility
    teacher_hours: Dict[uuid.UUID, int] = {}
    div_hours: Dict[uuid.UUID, int] = {}

    for a in assignments:
        req = db.query(SessionRequirement).filter(SessionRequirement.teaching_assignment_id == a.id).first()
        wc = req.weekly_count if req else 3
        dur = req.duration_hours if req else (2 if a.session_type == "practical" else 1)
        hrs = wc * dur

        teacher_hours[a.teacher_id] = teacher_hours.get(a.teacher_id, 0) + hrs
        if a.batch_id is None:
            div_hours[a.division_id] = div_hours.get(a.division_id, 0) + hrs

        if a.session_type == "practical":
            if not labs:
                errors.append({"code": "MISSING_LAB_ROOM", "message": f"Practical assignment {a.id} requires at least one laboratory room."})
            elif a.batch_id and a.batch_id in batch_map:
                cap_needed = batch_map[a.batch_id].capacity
                if not any(r.capacity >= cap_needed for r in labs):
                    errors.append({"code": "LAB_CAPACITY_TOO_SMALL", "message": f"No laboratory has capacity >= {cap_needed} for batch {batch_map[a.batch_id].name}."})
        else:
            if not classrooms:
                errors.append({"code": "MISSING_CLASSROOM", "message": f"{a.session_type.capitalize()} assignment {a.id} requires at least one classroom."})
            elif a.division_id in div_map:
                cap_needed = div_map[a.division_id].strength
                if not any(r.capacity >= cap_needed for r in classrooms):
                    errors.append({"code": "CLASSROOM_CAPACITY_TOO_SMALL", "message": f"No classroom has capacity >= {cap_needed} for division {div_map[a.division_id].name}."})

        if a.session_type == "practical" and dur != 2:
            warnings.append({"code": "PRACTICAL_DURATION", "message": f"Practical assignment {a.id} has duration_hours={dur} (recommended: 2)."})

    for tid, total_hrs in teacher_hours.items():
        t = teacher_map.get(tid)
        if t and total_hrs > t.weekly_workload_cap:
            errors.append({
                "code": "TEACHER_OVERLOAD",
                "message": f"{t.name} is assigned {total_hrs}h/week, exceeding their weekly cap of {t.weekly_workload_cap}h.",
            })

    total_weekly_slots = len(working_days) * len(time_slots)
    for did, hrs in div_hours.items():
        if total_weekly_slots and hrs > total_weekly_slots:
            dv = div_map.get(did)
            errors.append({
                "code": "DIVISION_OVERLOAD",
                "message": f"Division {dv.name if dv else did} requires {hrs}h/week (> {total_weekly_slots} available slots).",
            })

    qual_count = (
        db.query(TeacherQualification)
        .filter(TeacherQualification.teacher_id.in_([t.id for t in teachers]))
        .count()
        if teachers else 0
    )
    if teachers and qual_count == 0:
        warnings.append({
            "code": "NO_QUALIFICATIONS",
            "message": "No teacher subject qualifications recorded; automatic substitute discovery during absences will be limited.",
        })

    return {
        "department_id": str(dept.id),
        "department_name": dept.name,
        "is_ready": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "counts": {
            "working_days": len(working_days),
            "time_slots": len(time_slots),
            "teachers": len(teachers),
            "classrooms": len(classrooms),
            "laboratories": len(labs),
            "divisions": len(divs),
            "batches": len(batches),
            "assignments": len(assignments),
            "qualifications": qual_count,
        },
    }


# ---------------------------------------------------------------------------
# Data Overview & Validation Endpoints
# ---------------------------------------------------------------------------

@router.get("/overview")
def get_data_overview(
    department_id: Optional[UUID] = Query(default=None),
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    """
    Returns full institutional scheduling inputs stored in PostgreSQL and clearly
    marks seeded baseline records as DEMO DATA.
    """
    dept = _resolve_dept(db, current_user, department_id)
    is_demo_dept = _is_demo_department(dept)

    time_slots = db.query(TimeSlot).order_by(TimeSlot.slot_index).all()
    slot_map = {s.id: s for s in time_slots}
    working_days = db.query(WorkingDay).filter(WorkingDay.department_id == dept.id).order_by(WorkingDay.day_index).all()
    holidays = db.query(InstitutionalHoliday).filter(InstitutionalHoliday.department_id == dept.id).order_by(InstitutionalHoliday.holiday_date).all()

    teachers = db.query(Teacher).filter(Teacher.department_id == dept.id).order_by(Teacher.name).all()
    subjects = db.query(Subject).filter(Subject.department_id == dept.id).order_by(Subject.year_number, Subject.code).all()
    subj_map = {s.id: s for s in subjects}
    tchr_map = {t.id: t for t in teachers}

    rooms = db.query(Room).filter(Room.department_id == dept.id).order_by(Room.type, Room.name).all()
    ays = db.query(AcademicYear).filter(AcademicYear.department_id == dept.id).order_by(AcademicYear.year_number).all()
    ay_map = {ay.id: ay for ay in ays}
    divs = db.query(Division).filter(Division.academic_year_id.in_(list(ay_map.keys()))).order_by(Division.name).all() if ays else []
    div_map = {d.id: d for d in divs}
    batches = db.query(Batch).filter(Batch.division_id.in_(list(div_map.keys()))).order_by(Batch.name).all() if divs else []
    batch_map = {b.id: b for b in batches}

    assignments = db.query(TeachingAssignment).filter(TeachingAssignment.division_id.in_(list(div_map.keys()))).all() if divs else []

    teacher_items = []
    for t in teachers:
        avails = db.query(TeacherAvailability).filter(TeacherAvailability.teacher_id == t.id).all()
        quals = db.query(TeacherQualification).filter(TeacherQualification.teacher_id == t.id).all()
        teacher_items.append({
            "id": str(t.id),
            "name": t.name,
            "short_name": t.short_name,
            "designation": t.designation,
            "weekly_workload_cap": t.weekly_workload_cap,
            "email": t.email,
            "is_demo_data": t.email.endswith("@eduplus.demo"),
            "qualifications": [
                {
                    "subject_id": str(q.subject_id),
                    "subject_code": subj_map[q.subject_id].code if q.subject_id in subj_map else None,
                    "subject_name": subj_map[q.subject_id].name if q.subject_id in subj_map else None,
                    "level": q.qualification_level,
                }
                for q in quals
            ],
            "availabilities": [
                {
                    "day_name": av.day_name,
                    "slot_code": slot_map[av.time_slot_id].slot_code if av.time_slot_id in slot_map else None,
                    "type": av.availability_type,
                }
                for av in avails
            ],
        })

    division_items = []
    for d in divs:
        ay = ay_map.get(d.academic_year_id)
        div_batches = [b for b in batches if b.division_id == d.id]
        division_items.append({
            "id": str(d.id),
            "year_number": ay.year_number if ay else None,
            "year_label": ay.label if ay else None,
            "name": d.name,
            "strength": d.strength,
            "batches": [{"id": str(b.id), "name": b.name, "capacity": b.capacity} for b in div_batches],
            "is_demo_data": is_demo_dept,
        })

    assignment_items = []
    for a in assignments:
        req = db.query(SessionRequirement).filter(SessionRequirement.teaching_assignment_id == a.id).first()
        sub = subj_map.get(a.subject_id)
        tchr = tchr_map.get(a.teacher_id)
        dv = div_map.get(a.division_id)
        ay = ay_map.get(dv.academic_year_id) if dv else None
        bt = batch_map.get(a.batch_id) if a.batch_id else None
        assignment_items.append({
            "id": str(a.id),
            "year_number": ay.year_number if ay else None,
            "division_id": str(a.division_id),
            "division_name": f"Y{ay.year_number} Div {dv.name}" if ay and dv else (dv.name if dv else ""),
            "subject_id": str(a.subject_id),
            "subject_code": sub.code if sub else "",
            "subject_name": sub.name if sub else "",
            "teacher_id": str(a.teacher_id),
            "teacher_name": tchr.name if tchr else "",
            "session_type": a.session_type,
            "batch_name": bt.name if bt else "Whole Division",
            "weekly_count": req.weekly_count if req else 3,
            "duration_hours": req.duration_hours if req else 1,
            "is_demo_data": bool(tchr and tchr.email.endswith("@eduplus.demo") and is_demo_dept),
        })

    validation = run_dataset_validation(db, dept)

    return {
        "department": {
            "id": str(dept.id),
            "code": dept.code,
            "name": dept.name,
            "college_name": dept.college_name,
            "is_demo_data": is_demo_dept,
        },
        "data_origin_banner": (
            "DEMO DATA ACTIVE: Records below include the seeded AIML demonstration institution. "
            "Add or import your real institution's records before final rollout."
            if is_demo_dept
            else "LIVE INSTITUTIONAL DATA"
        ),
        "working_days": [
            {"id": str(wd.id), "day_name": wd.day_name, "day_index": wd.day_index, "is_active": wd.is_active}
            for wd in working_days
        ],
        "time_slots": [
            {"id": str(ts.id), "slot_code": ts.slot_code, "slot_index": ts.slot_index, "label": ts.label}
            for ts in time_slots
        ],
        "holidays": [
            {"id": str(h.id), "holiday_date": h.holiday_date.isoformat(), "name": h.name, "is_full_day": h.is_full_day}
            for h in holidays
        ],
        "teachers": teacher_items,
        "subjects": [
            {
                "id": str(s.id),
                "code": s.code,
                "name": s.name,
                "short_name": s.short_name,
                "year_number": s.year_number,
                "ltp_credits": s.ltp_credits,
                "is_elective": s.is_elective,
                "is_demo_data": is_demo_dept and s.code.startswith("AIML3"),
            }
            for s in subjects
        ],
        "rooms": [
            {
                "id": str(r.id),
                "name": r.name,
                "type": r.type,
                "capacity": r.capacity,
                "floor": r.floor,
                "is_demo_data": is_demo_dept,
            }
            for r in rooms
        ],
        "divisions": division_items,
        "assignments": assignment_items,
        "validation": validation,
    }


@router.get("/validate-dataset")
def validate_dataset(
    department_id: Optional[UUID] = Query(default=None),
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    dept = _resolve_dept(db, current_user, department_id)
    return run_dataset_validation(db, dept)


# ---------------------------------------------------------------------------
# Manual Setup Endpoints
# ---------------------------------------------------------------------------

@router.post("/assignments", status_code=status.HTTP_201_CREATED)
def create_assignment(
    payload: AssignmentCreateIn,
    request: Request,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    dept = _resolve_dept(db, current_user, payload.department_id)
    subj = db.query(Subject).filter(Subject.id == payload.subject_id, Subject.department_id == dept.id).first()
    tchr = db.query(Teacher).filter(Teacher.id == payload.teacher_id, Teacher.department_id == dept.id).first()
    div = db.query(Division).filter(Division.id == payload.division_id).first()
    if not subj or not tchr or not div:
        raise HTTPException(status_code=404, detail="Subject, Teacher, or Division not found in department.")
    if payload.batch_id:
        batch = db.query(Batch).filter(Batch.id == payload.batch_id, Batch.division_id == div.id).first()
        if not batch:
            raise HTTPException(status_code=400, detail="Batch does not belong to specified division.")

    ta = TeachingAssignment(
        subject_id=subj.id,
        division_id=div.id,
        teacher_id=tchr.id,
        session_type=payload.session_type,
        batch_id=payload.batch_id,
    )
    db.add(ta)
    db.flush()
    req = SessionRequirement(
        teaching_assignment_id=ta.id,
        weekly_count=payload.weekly_count,
        duration_hours=payload.duration_hours,
    )
    db.add(req)
    record_audit_event(
        db=db,
        action="CONFIG_ASSIGNMENT_CREATED",
        entity_type="TEACHING_ASSIGNMENT",
        user_id=current_user.id,
        entity_id=ta.id,
        payload={"subject_code": subj.code, "teacher_id": str(tchr.id), "session_type": ta.session_type},
        request=request,
    )
    db.commit()
    return {"id": str(ta.id), "status": "created"}


@router.delete("/assignments/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_assignment(
    assignment_id: UUID,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    ta = db.query(TeachingAssignment).filter(TeachingAssignment.id == assignment_id).first()
    if not ta:
        raise HTTPException(status_code=404, detail="Teaching assignment not found.")
    div = db.query(Division).filter(Division.id == ta.division_id).first()
    ay = db.query(AcademicYear).filter(AcademicYear.id == div.academic_year_id).first() if div else None
    if ay:
        assert_department_access(current_user, ay.department_id)
    db.delete(ta)
    db.commit()


@router.post("/teacher-qualifications", status_code=status.HTTP_201_CREATED)
def upsert_qualification(
    payload: QualificationCreateIn,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    t = db.query(Teacher).filter(Teacher.id == payload.teacher_id).first()
    s = db.query(Subject).filter(Subject.id == payload.subject_id).first()
    if not t or not s:
        raise HTTPException(status_code=404, detail="Teacher or Subject not found.")
    assert_department_access(current_user, t.department_id)

    existing = db.query(TeacherQualification).filter(
        TeacherQualification.teacher_id == t.id,
        TeacherQualification.subject_id == s.id,
    ).first()
    if existing:
        existing.qualification_level = payload.qualification_level
    else:
        db.add(TeacherQualification(
            teacher_id=t.id,
            subject_id=s.id,
            qualification_level=payload.qualification_level,
        ))
    db.commit()
    return {"teacher_id": str(t.id), "subject_id": str(s.id), "qualification_level": payload.qualification_level}


@router.post("/teacher-availability", status_code=status.HTTP_201_CREATED)
def upsert_teacher_availability(
    payload: AvailabilityCreateIn,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator", "teacher")),
    db: Session = Depends(get_db),
):
    t = db.query(Teacher).filter(Teacher.id == payload.teacher_id).first()
    ts = db.query(TimeSlot).filter(TimeSlot.id == payload.time_slot_id).first()
    if not t or not ts:
        raise HTTPException(status_code=404, detail="Teacher or TimeSlot not found.")
    if current_user.role == "teacher":
        if str(current_user.linked_entity_id) != str(t.id) and current_user.email != t.email:
            raise HTTPException(status_code=403, detail="Teachers can only update their own availability.")
    else:
        assert_department_access(current_user, t.department_id)

    existing = db.query(TeacherAvailability).filter(
        TeacherAvailability.teacher_id == t.id,
        TeacherAvailability.day_name == payload.day_name,
        TeacherAvailability.time_slot_id == ts.id,
    ).first()
    if existing:
        existing.availability_type = payload.availability_type
    else:
        db.add(TeacherAvailability(
            teacher_id=t.id,
            day_name=payload.day_name,
            time_slot_id=ts.id,
            availability_type=payload.availability_type,
        ))
    db.commit()
    return {"teacher_id": str(t.id), "day_name": payload.day_name, "slot_code": ts.slot_code, "availability_type": payload.availability_type}


@router.post("/holidays", status_code=status.HTTP_201_CREATED)
def create_holiday(
    payload: HolidayCreateIn,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    dept = _resolve_dept(db, current_user, payload.department_id)
    existing = db.query(InstitutionalHoliday).filter(
        InstitutionalHoliday.department_id == dept.id,
        InstitutionalHoliday.holiday_date == payload.holiday_date,
    ).first()
    if existing:
        existing.name = payload.name
        existing.is_full_day = payload.is_full_day
        db.commit()
        return {"id": str(existing.id), "holiday_date": existing.holiday_date.isoformat(), "name": existing.name}

    h = InstitutionalHoliday(
        department_id=dept.id,
        holiday_date=payload.holiday_date,
        name=payload.name,
        is_full_day=payload.is_full_day,
    )
    db.add(h)
    db.commit()
    db.refresh(h)
    return {"id": str(h.id), "holiday_date": h.holiday_date.isoformat(), "name": h.name}


@router.delete("/holidays/{holiday_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_holiday(
    holiday_id: UUID,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    h = db.query(InstitutionalHoliday).filter(InstitutionalHoliday.id == holiday_id).first()
    if not h:
        raise HTTPException(status_code=404, detail="Holiday not found.")
    assert_department_access(current_user, h.department_id)
    db.delete(h)
    db.commit()


# ---------------------------------------------------------------------------
# CSV Import Preview, Upload & Commit
# ---------------------------------------------------------------------------

@router.get("/import/templates/{entity_type}")
def get_import_template(
    entity_type: str,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
):
    if entity_type not in CSV_TEMPLATES:
        raise HTTPException(status_code=400, detail=f"Unsupported entity_type '{entity_type}'. Supported: {list(CSV_TEMPLATES.keys())}")
    return {"entity_type": entity_type, "csv_template": CSV_TEMPLATES[entity_type]}


def _parse_csv_text(csv_text: str) -> List[Dict[str, Any]]:
    cleaned = csv_text.lstrip("\ufeff").strip()
    if not cleaned:
        return []
    reader = csv.DictReader(io.StringIO(cleaned))
    if not reader.fieldnames:
        return []
    rows = []
    for raw in reader:
        # Skip completely blank lines
        if all((v is None or str(v).strip() == "") for v in raw.values()):
            continue
        rows.append({(k.strip() if k else ""): (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k})
    return rows


def _validate_import_rows(
    db: Session,
    dept: Department,
    entity_type: str,
    rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    if entity_type not in CSV_TEMPLATES:
        raise HTTPException(status_code=400, detail=f"Unsupported entity_type '{entity_type}'.")

    if not rows:
        return {
            "entity_type": entity_type,
            "total_rows": 0,
            "valid_count": 0,
            "error_count": 1,
            "duplicate_count": 0,
            "can_commit": False,
            "rows": [],
            "errors": ["No rows found in CSV input."],
        }

    # Pre-fetch reference maps for validation
    existing_teachers = {t.email.lower(): t for t in db.query(Teacher).filter(Teacher.department_id == dept.id).all()}
    all_teacher_emails = {t.email.lower() for t in db.query(Teacher).all()}
    existing_subjects = {s.code.upper(): s for s in db.query(Subject).filter(Subject.department_id == dept.id).all()}
    existing_rooms = {r.name.lower(): r for r in db.query(Room).filter(Room.department_id == dept.id).all()}
    ays = {ay.year_number: ay for ay in db.query(AcademicYear).filter(AcademicYear.department_id == dept.id).all()}
    divs = db.query(Division).filter(Division.academic_year_id.in_([ay.id for ay in ays.values()])).all() if ays else []
    div_lookup = {}
    for d in divs:
        ay = next((a for a in ays.values() if a.id == d.academic_year_id), None)
        if ay:
            div_lookup[(ay.year_number, d.name.upper())] = d
    batches = db.query(Batch).filter(Batch.division_id.in_([d.id for d in divs])).all() if divs else []
    batch_lookup = {(b.division_id, b.name.upper()): b for b in batches}
    slot_lookup = {ts.slot_code.upper(): ts for ts in db.query(TimeSlot).all()}
    day_names = {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"}

    results = []
    seen_keys = set()
    valid_count = 0
    error_count = 0
    duplicate_count = 0

    for idx, row in enumerate(rows, start=1):
        row_errors: List[str] = []
        row_status = "valid"

        if entity_type == "teachers":
            name = str(row.get("name") or "").strip()
            short_name = str(row.get("short_name") or "").strip()
            desig = str(row.get("designation") or "Assistant Professor").strip()
            email = str(row.get("email") or "").strip().lower()
            cap_raw = row.get("weekly_workload_cap", 16)
            if not name:
                row_errors.append("Missing teacher 'name'.")
            if not short_name:
                row_errors.append("Missing 'short_name'.")
            if not email or "@" not in email:
                row_errors.append("Invalid or missing 'email'.")
            try:
                cap = int(cap_raw)
                if not (4 <= cap <= 36):
                    row_errors.append("weekly_workload_cap must be between 4 and 36.")
            except (TypeError, ValueError):
                row_errors.append("weekly_workload_cap must be an integer.")
            if email:
                if email in seen_keys:
                    row_errors.append(f"Duplicate email '{email}' within file.")
                elif email in all_teacher_emails:
                    row_status = "duplicate"
                    duplicate_count += 1
                seen_keys.add(email)

        elif entity_type == "subjects":
            code = str(row.get("code") or "").strip().upper()
            name = str(row.get("name") or "").strip()
            short_name = str(row.get("short_name") or "").strip()
            yr_raw = row.get("year_number", 3)
            if not code or not name or not short_name:
                row_errors.append("Missing required code, name, or short_name.")
            try:
                yr = int(yr_raw)
                if not (1 <= yr <= 4):
                    row_errors.append("year_number must be 1..4.")
            except (TypeError, ValueError):
                row_errors.append("year_number must be an integer.")
            if code:
                if code in seen_keys:
                    row_errors.append(f"Duplicate subject code '{code}' within file.")
                elif code in existing_subjects:
                    row_status = "duplicate"
                    duplicate_count += 1
                seen_keys.add(code)

        elif entity_type == "rooms":
            rname = str(row.get("name") or "").strip()
            rtype = str(row.get("type") or "classroom").strip().lower()
            cap_raw = row.get("capacity", 60)
            floor_raw = row.get("floor", 1)
            if not rname:
                row_errors.append("Missing room 'name'.")
            if rtype not in ("classroom", "laboratory"):
                row_errors.append("Room 'type' must be 'classroom' or 'laboratory'.")
            try:
                cap = int(cap_raw)
                if cap <= 0:
                    row_errors.append("Capacity must be > 0.")
            except (TypeError, ValueError):
                row_errors.append("Capacity must be an integer.")
            try:
                int(floor_raw)
            except (TypeError, ValueError):
                row_errors.append("Floor must be an integer.")
            if rname:
                if rname.lower() in seen_keys:
                    row_errors.append(f"Duplicate room '{rname}' within file.")
                elif rname.lower() in existing_rooms:
                    row_status = "duplicate"
                    duplicate_count += 1
                seen_keys.add(rname.lower())

        elif entity_type == "divisions":
            try:
                yr = int(row.get("year_number") or 0)
            except (TypeError, ValueError):
                yr = 0
            dname = str(row.get("division_name") or "").strip().upper()
            if not (1 <= yr <= 4):
                row_errors.append("year_number must be 1..4.")
            if not dname:
                row_errors.append("Missing 'division_name'.")
            try:
                if int(row.get("strength", 60)) <= 0:
                    row_errors.append("Division strength must be > 0.")
            except (TypeError, ValueError):
                row_errors.append("Division strength must be an integer.")
            key = (yr, dname)
            if key in seen_keys:
                row_errors.append(f"Duplicate division Y{yr} {dname} within file.")
            elif key in div_lookup:
                row_status = "duplicate"
                duplicate_count += 1
            seen_keys.add(key)

        elif entity_type == "assignments":
            try:
                yr = int(row.get("year_number") or 0)
            except (TypeError, ValueError):
                yr = 0
            dname = str(row.get("division_name") or "").strip().upper()
            scode = str(row.get("subject_code") or "").strip().upper()
            temail = str(row.get("teacher_email") or "").strip().lower()
            stype = str(row.get("session_type") or "lecture").strip().lower()
            bname = str(row.get("batch_name") or "").strip().upper()
            if (yr, dname) not in div_lookup:
                row_errors.append(f"Unknown division Year {yr} '{dname}'.")
            if scode not in existing_subjects:
                row_errors.append(f"Unknown subject code '{scode}'.")
            if temail not in existing_teachers:
                row_errors.append(f"Unknown teacher email '{temail}' in this department.")
            if stype not in ("lecture", "tutorial", "practical"):
                row_errors.append("session_type must be lecture, tutorial, or practical.")
            if bname and (yr, dname) in div_lookup:
                dv = div_lookup[(yr, dname)]
                if (dv.id, bname) not in batch_lookup:
                    row_errors.append(f"Unknown batch '{bname}' in division {dname}.")
            try:
                wc = int(row.get("weekly_count", 3))
                dur = int(row.get("duration_hours", 2 if stype == "practical" else 1))
                if not (1 <= wc <= 10):
                    row_errors.append("weekly_count must be 1..10.")
                if dur not in (1, 2):
                    row_errors.append("duration_hours must be 1 or 2.")
            except (TypeError, ValueError):
                row_errors.append("weekly_count and duration_hours must be integers.")

        elif entity_type == "teacher_qualifications":
            temail = str(row.get("teacher_email") or "").strip().lower()
            scode = str(row.get("subject_code") or "").strip().upper()
            qlevel = str(row.get("qualification_level") or "primary").strip().lower()
            if temail not in existing_teachers:
                row_errors.append(f"Unknown teacher '{temail}'.")
            if scode not in existing_subjects:
                row_errors.append(f"Unknown subject '{scode}'.")
            if qlevel not in ("primary", "secondary"):
                row_errors.append("qualification_level must be primary or secondary.")

        elif entity_type == "teacher_availability":
            temail = str(row.get("teacher_email") or "").strip().lower()
            day = str(row.get("day_name") or "").strip().capitalize()
            scode = str(row.get("slot_code") or "").strip().upper()
            atype = str(row.get("availability_type") or "unavailable").strip().lower()
            if temail not in existing_teachers:
                row_errors.append(f"Unknown teacher '{temail}'.")
            if day not in day_names:
                row_errors.append(f"Invalid day_name '{day}'.")
            if scode not in slot_lookup:
                row_errors.append(f"Unknown slot_code '{scode}'.")
            if atype not in ("unavailable", "preferred"):
                row_errors.append("availability_type must be unavailable or preferred.")

        elif entity_type == "holidays":
            hdate = str(row.get("holiday_date") or "").strip()
            hname = str(row.get("name") or "").strip()
            if not hname:
                row_errors.append("Missing holiday 'name'.")
            try:
                datetime.strptime(hdate, "%Y-%m-%d").date()
            except ValueError:
                row_errors.append("holiday_date must be YYYY-MM-DD.")

        if row_errors:
            row_status = "error"
            error_count += 1
        elif row_status == "valid":
            valid_count += 1

        results.append({
            "row_number": idx,
            "status": row_status,
            "data": row,
            "errors": row_errors,
        })

    return {
        "entity_type": entity_type,
        "total_rows": len(rows),
        "valid_count": valid_count,
        "duplicate_count": duplicate_count,
        "error_count": error_count,
        "can_commit": error_count == 0 and valid_count > 0,
        "rows": results,
        "errors": [],
    }


@router.post("/import/preview")
def preview_import(
    payload: ImportPreviewRequest,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    dept = _resolve_dept(db, current_user, payload.department_id)
    rows = payload.rows if payload.rows is not None else _parse_csv_text(payload.csv_text or "")
    return _validate_import_rows(db, dept, payload.entity_type, rows)


@router.post("/import/upload")
async def upload_import_file(
    department_id: UUID = Form(...),
    entity_type: str = Form(...),
    file: UploadFile = File(...),
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    dept = _resolve_dept(db, current_user, department_id)
    fname = (file.filename or "").lower()
    content = await file.read()
    if len(content) > 2 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds 2 MB limit.")

    if fname.endswith(".xlsx") or fname.endswith(".xls"):
        try:
            import openpyxl
        except ImportError:
            raise HTTPException(
                status_code=422,
                detail="Excel (.xlsx) support requires openpyxl on the server. Please export as CSV (.csv) and upload.",
            )
        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        all_vals = list(ws.iter_rows(values_only=True))
        if not all_vals:
            rows = []
        else:
            headers = [str(h).strip() if h is not None else "" for h in all_vals[0]]
            rows = [
                {headers[i]: (str(r[i]).strip() if i < len(r) and r[i] is not None else "") for i in range(len(headers)) if headers[i]}
                for r in all_vals[1:]
                if any(cell is not None and str(cell).strip() != "" for cell in r)
            ]
    else:
        rows = _parse_csv_text(content.decode("utf-8-sig", errors="replace"))

    return _validate_import_rows(db, dept, entity_type, rows)


@router.post("/import/commit")
def commit_import(
    payload: ImportCommitRequest,
    request: Request,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    dept = _resolve_dept(db, current_user, payload.department_id)
    preview = _validate_import_rows(db, dept, payload.entity_type, payload.rows)
    if preview["error_count"] > 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Import aborted: {preview['error_count']} row(s) contain validation errors. Correct them before committing.",
        )

    inserted = 0
    skipped_duplicates = 0

    existing_teachers = {t.email.lower(): t for t in db.query(Teacher).filter(Teacher.department_id == dept.id).all()}
    existing_subjects = {s.code.upper(): s for s in db.query(Subject).filter(Subject.department_id == dept.id).all()}
    ays = {ay.year_number: ay for ay in db.query(AcademicYear).filter(AcademicYear.department_id == dept.id).all()}
    divs = db.query(Division).filter(Division.academic_year_id.in_([ay.id for ay in ays.values()])).all() if ays else []
    div_lookup = {}
    for d in divs:
        ay = next((a for a in ays.values() if a.id == d.academic_year_id), None)
        if ay:
            div_lookup[(ay.year_number, d.name.upper())] = d
    batches = db.query(Batch).filter(Batch.division_id.in_([d.id for d in divs])).all() if divs else []
    batch_lookup = {(b.division_id, b.name.upper()): b for b in batches}
    slot_lookup = {ts.slot_code.upper(): ts for ts in db.query(TimeSlot).all()}

    for item in preview["rows"]:
        if item["status"] == "duplicate":
            skipped_duplicates += 1
            continue
        row = item["data"]

        if payload.entity_type == "teachers":
            db.add(Teacher(
                department_id=dept.id,
                name=row["name"],
                short_name=row["short_name"],
                designation=row.get("designation") or "Assistant Professor",
                weekly_workload_cap=int(row.get("weekly_workload_cap", 16)),
                email=row["email"].lower(),
            ))
            inserted += 1

        elif payload.entity_type == "subjects":
            is_elec = str(row.get("is_elective", "false")).lower() in ("true", "1", "yes")
            db.add(Subject(
                department_id=dept.id,
                code=row["code"].upper(),
                name=row["name"],
                short_name=row["short_name"],
                year_number=int(row["year_number"]),
                ltp_credits=row.get("ltp_credits") or "3-0-0",
                is_elective=is_elec,
            ))
            inserted += 1

        elif payload.entity_type == "rooms":
            db.add(Room(
                department_id=dept.id,
                name=row["name"],
                type=row.get("type", "classroom").lower(),
                capacity=int(row.get("capacity", 60)),
                floor=int(row.get("floor", 1)),
            ))
            inserted += 1

        elif payload.entity_type == "divisions":
            yr = int(row["year_number"])
            ay = ays.get(yr)
            if not ay:
                ay = AcademicYear(department_id=dept.id, year_number=yr, label=f"Year {yr}")
                db.add(ay)
                db.flush()
                ays[yr] = ay
            dv = Division(
                academic_year_id=ay.id,
                name=row["division_name"].upper(),
                strength=int(row.get("strength", 60)),
            )
            db.add(dv)
            db.flush()
            batch_spec = str(row.get("batches") or "").strip()
            if batch_spec:
                for token in batch_spec.split(";"):
                    if not token.strip():
                        continue
                    parts = token.strip().split(":")
                    bname = parts[0].strip().upper()
                    bcap = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 20
                    db.add(Batch(division_id=dv.id, name=bname, capacity=bcap))
            inserted += 1

        elif payload.entity_type == "assignments":
            dv = div_lookup[(int(row["year_number"]), row["division_name"].upper())]
            subj = existing_subjects[row["subject_code"].upper()]
            tchr = existing_teachers[row["teacher_email"].lower()]
            stype = row.get("session_type", "lecture").lower()
            bname = str(row.get("batch_name") or "").strip().upper()
            batch = batch_lookup.get((dv.id, bname)) if bname else None
            ta = TeachingAssignment(
                subject_id=subj.id,
                division_id=dv.id,
                teacher_id=tchr.id,
                session_type=stype,
                batch_id=batch.id if batch else None,
            )
            db.add(ta)
            db.flush()
            db.add(SessionRequirement(
                teaching_assignment_id=ta.id,
                weekly_count=int(row.get("weekly_count", 3)),
                duration_hours=int(row.get("duration_hours", 2 if stype == "practical" else 1)),
            ))
            inserted += 1

        elif payload.entity_type == "teacher_qualifications":
            tchr = existing_teachers[row["teacher_email"].lower()]
            subj = existing_subjects[row["subject_code"].upper()]
            qlevel = row.get("qualification_level", "primary").lower()
            existing_q = db.query(TeacherQualification).filter(
                TeacherQualification.teacher_id == tchr.id,
                TeacherQualification.subject_id == subj.id,
            ).first()
            if existing_q:
                existing_q.qualification_level = qlevel
            else:
                db.add(TeacherQualification(teacher_id=tchr.id, subject_id=subj.id, qualification_level=qlevel))
            inserted += 1

        elif payload.entity_type == "teacher_availability":
            tchr = existing_teachers[row["teacher_email"].lower()]
            day = row["day_name"].capitalize()
            ts = slot_lookup[row["slot_code"].upper()]
            atype = row.get("availability_type", "unavailable").lower()
            existing_a = db.query(TeacherAvailability).filter(
                TeacherAvailability.teacher_id == tchr.id,
                TeacherAvailability.day_name == day,
                TeacherAvailability.time_slot_id == ts.id,
            ).first()
            if existing_a:
                existing_a.availability_type = atype
            else:
                db.add(TeacherAvailability(teacher_id=tchr.id, day_name=day, time_slot_id=ts.id, availability_type=atype))
            inserted += 1

        elif payload.entity_type == "holidays":
            hdate = datetime.strptime(row["holiday_date"], "%Y-%m-%d").date()
            is_full = str(row.get("is_full_day", "true")).lower() in ("true", "1", "yes")
            existing_h = db.query(InstitutionalHoliday).filter(
                InstitutionalHoliday.department_id == dept.id,
                InstitutionalHoliday.holiday_date == hdate,
            ).first()
            if existing_h:
                existing_h.name = row["name"]
                existing_h.is_full_day = is_full
            else:
                db.add(InstitutionalHoliday(department_id=dept.id, holiday_date=hdate, name=row["name"], is_full_day=is_full))
            inserted += 1

    record_audit_event(
        db=db,
        action="DATA_IMPORT_COMMITTED",
        entity_type="DEPARTMENT",
        user_id=current_user.id,
        entity_id=dept.id,
        payload={
            "entity_type": payload.entity_type,
            "inserted": inserted,
            "skipped_duplicates": skipped_duplicates,
        },
        request=request,
    )
    db.commit()

    return {
        "entity_type": payload.entity_type,
        "inserted": inserted,
        "skipped_duplicates": skipped_duplicates,
        "validation": run_dataset_validation(db, dept),
    }
