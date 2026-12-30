"""MediFlow AI — Phase 5 Resource Optimization Engine (Step 5.1 schemas)."""
<<<<<<< HEAD
import os
import sys

if sys.platform == "win32" and os.environ.get("MEDORA_ALLOW_PYARROW") != "1":
    # Prevent optional pyarrow (21.x in Anaconda) Abseil/Protobuf DLLs from colliding
    # with OR-Tools 9.15 CP-SAT native DLLs on Windows. Zero impact on Linux/Docker/Colab.
    sys.modules.setdefault("pyarrow", None)

=======
>>>>>>> origin/integration
from .schemas import (
    ConstraintValidationSummary,
    HospitalResourceUtilization,
    HospitalTravelCost,
    OptimizationHospital,
    OptimizationObjective,
    OptimizationPatient,
    OptimizationRequest,
    OptimizationResult,
    OptimizationStatus,
    PatientAssignment,
    ResourceUtilization,
    SCHEMA_VERSION,
    SolverStatus,
    SpecialistAvailability,
    UnassignedPatient,
)

__all__ = [
    "ConstraintValidationSummary",
    "HospitalResourceUtilization",
    "HospitalTravelCost",
    "OptimizationHospital",
    "OptimizationObjective",
    "OptimizationPatient",
    "OptimizationRequest",
    "OptimizationResult",
    "OptimizationStatus",
    "PatientAssignment",
    "ResourceUtilization",
    "SCHEMA_VERSION",
    "SolverStatus",
    "SpecialistAvailability",
    "UnassignedPatient",
]
