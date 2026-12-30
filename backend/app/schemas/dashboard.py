from __future__ import annotations

from pydantic import BaseModel, Field


class DashboardSummaryResponse(BaseModel):
    total_hospitals: int = Field(ge=0)
    accepting_hospitals: int = Field(ge=0)
    total_emergencies: int = Field(ge=0)
    emergencies_by_status: dict[str, int]
    emergencies_by_severity: dict[str, int]
    total_ambulances: int = Field(ge=0)
    ambulances_by_status: dict[str, int]
    total_allocations: int = Field(ge=0)
    allocations_by_status: dict[str, int]
    resources_available_by_type: dict[str, int]
    resources_reserved_by_type: dict[str, int]
