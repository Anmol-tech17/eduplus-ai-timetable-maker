"""
backend/app/api/v1/router.py
EduPlus AI Timetable Maker — API v1 Root Router
"""

from fastapi import APIRouter
from backend.app.api.v1.health import router as health_router
from backend.app.api.v1.departments import router as departments_router
from backend.app.api.v1.academic_years import router as academic_years_router
from backend.app.api.v1.divisions import router as divisions_router
from backend.app.api.v1.batches import router as batches_router
from backend.app.api.v1.subjects import router as subjects_router
from backend.app.api.v1.teachers import router as teachers_router
from backend.app.api.v1.rooms import router as rooms_router
from backend.app.api.v1.timetable import router as timetable_router
from backend.app.api.v1.ai import router as ai_router
from backend.app.api.v1.auth import router as auth_router
from backend.app.api.v1.users import router as users_router
from backend.app.api.v1.requests import router as requests_router
from backend.app.api.v1.queries import router as queries_router
from backend.app.api.v1.data_management import router as data_router
from backend.app.api.v1.absences import router as absences_router
from backend.app.api.v1.notifications import router as notifications_router
from backend.app.api.v1.assistant import router as assistant_router

api_v1_router = APIRouter()

api_v1_router.include_router(health_router)
api_v1_router.include_router(auth_router)
api_v1_router.include_router(users_router)
api_v1_router.include_router(requests_router)
api_v1_router.include_router(queries_router)
api_v1_router.include_router(data_router)
api_v1_router.include_router(absences_router)
api_v1_router.include_router(notifications_router)
api_v1_router.include_router(assistant_router)
api_v1_router.include_router(departments_router)
api_v1_router.include_router(academic_years_router)
api_v1_router.include_router(divisions_router)
api_v1_router.include_router(batches_router)
api_v1_router.include_router(subjects_router)
api_v1_router.include_router(teachers_router)
api_v1_router.include_router(rooms_router)
api_v1_router.include_router(timetable_router)
api_v1_router.include_router(ai_router)

