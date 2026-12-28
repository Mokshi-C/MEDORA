from enum import Enum


class HospitalOperationalStatus(str, Enum):
    ACTIVE = "active"
    OVERLOADED = "overloaded"
    DIVERTING = "diverting"
    MAINTENANCE = "maintenance"
    OFFLINE = "offline"


class ResourceType(str, Enum):
    ICU_BED = "icu_bed"
    GENERAL_BED = "general_bed"
    EMERGENCY_BED = "emergency_bed"
    VENTILATOR = "ventilator"
    OXYGEN_UNIT = "oxygen_unit"
    OPERATING_THEATER = "operating_theater"
    BLOOD_UNIT = "blood_unit"
    CARDIAC_MONITOR = "cardiac_monitor"
    DEFIBRILLATOR = "defibrillator"
    CT_SCANNER = "ct_scanner"
    MRI_SCANNER = "mri_scanner"


class UserRole(str, Enum):
    ADMIN = "admin"
    DISPATCHER = "dispatcher"
    HOSPITAL_STAFF = "hospital_staff"
    PARAMEDIC = "paramedic"
    DOCTOR = "doctor"
    VIEWER = "viewer"


class PatientSex(str, Enum):
    MALE = "male"
    FEMALE = "female"
    OTHER = "other"
    UNKNOWN = "unknown"


class EmergencySeverity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class EmergencyStatus(str, Enum):
    REPORTED = "reported"
    TRIAGED = "triaged"
    ALLOCATING = "allocating"
    ALLOCATED = "allocated"
    IN_TRANSIT = "in_transit"
    ARRIVED = "arrived"
    RESOLVED = "resolved"
    CANCELLED = "cancelled"


class AmbulanceType(str, Enum):
    BASIC = "basic"
    ADVANCED = "advanced"
    ICU = "icu"
    NEONATAL = "neonatal"
    AIR = "air"


class AmbulanceStatus(str, Enum):
    AVAILABLE = "available"
    DISPATCHED = "dispatched"
    EN_ROUTE_TO_PATIENT = "en_route_to_patient"
    AT_SCENE = "at_scene"
    TRANSPORTING = "transporting"
    AT_HOSPITAL = "at_hospital"
    MAINTENANCE = "maintenance"
    OFFLINE = "offline"


class AllocationStatus(str, Enum):
    PENDING = "pending"
    RESERVED = "reserved"
    CONFIRMED = "confirmed"
    EN_ROUTE = "en_route"
    ARRIVED = "arrived"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    COMPLETED = "completed"


class HospitalResponseDecision(str, Enum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CONDITIONAL = "conditional"


class AuditActorType(str, Enum):
    USER = "user"
    AI_AGENT = "ai_agent"
    SYSTEM = "system"
    HOSPITAL_WEBHOOK = "hospital_webhook"


class StaffRole(str, Enum):
    DOCTOR = "doctor"
    NURSE = "nurse"
    EMERGENCY_PHYSICIAN = "emergency_physician"
    SURGEON = "surgeon"
    ANAESTHESIOLOGIST = "anaesthesiologist"
    ICU_SPECIALIST = "icu_specialist"
    PARAMEDIC = "paramedic"


class ShiftType(str, Enum):
    MORNING = "morning"
    AFTERNOON = "afternoon"
    NIGHT = "night"


class StaffAvailabilityStatus(str, Enum):
    AVAILABLE = "available"          # immediate readiness
    ON_DUTY_BUSY = "on_duty_busy"    # reduced readiness
    ON_CALL = "on_call"              # conditional / weighted readiness
    OFF_SHIFT = "off_shift"          # unavailable
