from fastapi import APIRouter

from app.routes import (
    allocations,
    ambulances,
    dashboard,
    emergencies,
    hospitals,
    patients,
    resources,
)

api_router = APIRouter(prefix="/api/v1")

api_router.include_router(hospitals.router)
api_router.include_router(resources.router)
api_router.include_router(patients.router)
api_router.include_router(emergencies.router)
api_router.include_router(ambulances.router)
api_router.include_router(allocations.router)
api_router.include_router(dashboard.router)
