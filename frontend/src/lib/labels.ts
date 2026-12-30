/**
 * Consistent plain-language healthcare labels, status text, and safe error
 * messages used across the MEDORA Hospital Staff interface.
 *
 * Technical identifiers, raw backend errors, model metrics, and JSON payloads
 * are reserved for Admin / Developer View only.
 */

export const STATUS_LABELS: Record<string, string> = {
  // Core statuses
  COMPLETED: 'Completed',
  completed: 'Completed',
  RUNNING: 'In Progress',
  running: 'In Progress',
  FAILED: 'Failed',
  failed: 'Failed',
  IDLE: 'Not Started',
  idle: 'Not Started',
  not_executed: 'Not Started',
  SKIPPED: 'Skipped',
  skipped: 'Skipped',
  QUEUED: 'Waiting',
  EVALUATING: 'Checking Hospitals',
  // Approval & request statuses
  AWAITING_HUMAN_APPROVAL: 'Waiting for Approval',
  awaiting_human_approval: 'Waiting for Approval',
  INTERRUPTED: 'Paused for Review',
  interrupted: 'Paused for Review',
  APPROVED: 'Approved',
  approved: 'Approved',
  REJECTED: 'Rejected',
  rejected: 'Rejected',
  PARTIALLY_APPROVED: 'Partially Approved',
  partially_approved: 'Partially Approved',
  ESCALATED: 'Needs Review',
  ESCALATED_EXTERNAL: 'Sent to External Team',
  escalated_external: 'Sent to External Team',
  CANCELLED: 'Cancelled',
  cancelled: 'Cancelled',
  PENDING: 'Waiting for Approval',
  pending: 'Waiting for Approval',
  registered: 'Registered',
  coordinating: 'Coordinating',
  // Resource / hospital / model statuses
  INSUFFICIENT_CAPACITY: 'Not Enough Beds',
  MODEL_UNAVAILABLE: 'Forecast Not Available',
  UNAVAILABLE: 'Needs Attention',
  READY: 'Ready',
  ERROR: 'Something went wrong',
  VALID: 'Checked',
  ABOVE_OPERATIONAL_CAPACITY: 'Above Normal Capacity',
  NON_FINITE: 'Forecast Not Available',
  NEGATIVE_OUT_OF_RANGE: 'Forecast Not Available',
  NO_SUITABLE_HOSPITAL: 'No Matching Hospital',
  NO_SUITABLE_ASSIGNMENTS: 'No Matching Hospital',
  RECOMMENDED: 'Recommended',
  RECOMMENDED_RESTRICTED: 'Recommended (Limited Capacity)',
  PARTIAL_RECOMMENDED_WITH_ESCALATION: 'Partially Assigned',
  COMPONENT_FAILURE_ESCALATED: 'Needs Review',
  DUPLICATE_REQUEST_REJECTED: 'Already Submitted',
  INVALID_COORDINATES_ESCALATED: 'Invalid Location',
  DATA_STALE_ESCALATED: 'Hospital Data Out of Date',
  NO_REOPTIMIZATION_NEEDED: 'No Change Needed',
  NO_REPLANNING_REQUIRED: 'No Replanning Required',
  REPLANNING_TRIGGERED_ALTERNATIVE_READY: 'Replanning Triggered · Backup Ready',
  REPLANNING_CONTINGENCY_READY: 'Backup Verified',
  NO_ALTERNATIVE_AVAILABLE: 'No Alternative Available',
  NO_PRIMARY_TO_REPLACE: 'No Primary Hospital Found',
  DUPLICATE_EVENT_IGNORED: 'Already Checked',
  SKIPPED_NO_CHANGE_EVENT: 'Not Executed (Legacy Run)',
  // Hospital operating statuses
  Operational: 'Open',
  'Temporarily Limited': 'Limited Capacity',
  'Completely Unavailable': 'Closed',
  // Compatibility statuses
  COMPATIBLE: 'Suitable',
  COMPATIBLE_RESTRICTED: 'Suitable (Limited)',
  INCOMPATIBLE: 'Not Suitable',
  LOW: 'Low',
  MODERATE: 'Moderate',
  HIGH: 'High',
  CRITICAL: 'Critical',
  NOT_APPLICABLE_UNAVAILABLE: 'Closed',
};

export function friendlyStatus(raw?: string | null): string {
  if (!raw) return 'Not Started';
  if (STATUS_LABELS[raw]) return STATUS_LABELS[raw];
  const lower = raw.toLowerCase();
  if (STATUS_LABELS[lower]) return STATUS_LABELS[lower];
  return raw
    .replace(/_/g, ' ')
    .toLowerCase()
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export function friendlyError(raw?: string | null, fallback = 'Something went wrong. Please try again.'): string {
  if (!raw) return fallback;
  const text = raw.toLowerCase();
  if (text.includes('failed to fetch') || text.includes('not reachable') || text.includes('offline') || text.includes('networkerror') || text.includes('aborted')) {
    return 'Unable to load information. Please try again.';
  }
  if (text.includes('duplicate') || text.includes('already registered') || text.includes('409')) {
    return 'This request number is already used. Please enter a new one.';
  }
  if (text.includes('clinician') || text.includes('reviewer') || text.includes('llm') || text.includes('bot')) {
    return 'Please check the entered details.';
  }
  if (text.includes('latitude') || text.includes('longitude') || text.includes('coordinate')) {
    return 'Please check the entered location.';
  }
  if (text.includes('blood_group') || text.includes('blood group')) {
    return 'Please check the entered blood group.';
  }
  if (text.includes('not found') || text.includes('not registered') || text.includes('404')) {
    return 'Please register this emergency first.';
  }
  if (text.includes('no suitable') || text.includes('no compatible')) {
    return 'No suitable hospital found.';
  }
  if (text.includes('model') || text.includes('xgboost') || text.includes('inference') || text.includes('joblib')) {
    return 'Forecast Not Available.';
  }
  if (text.includes('ortools') || text.includes('cp-sat') || text.includes('winerror') || text.includes('langgraph') || text.includes('no module')) {
    return 'Please review the recommended hospitals and approve manually.';
  }
  if (text.includes('database') || text.includes('postgres') || text.includes('sqlite') || text.includes('sqlalchemy')) {
    return 'Unable to load information.';
  }
  if (text.includes('stale') || text.includes('timestamp')) {
    return 'Hospital information is out of date. Please refresh.';
  }
  if (text.includes('traceback') || text.includes('exception') || text.includes('typeerror') || text.includes('valueerror') || text.includes('attributeerror') || text.includes('http ')) {
    return 'Something went wrong. Please try again.';
  }
  if (text.includes('reason')) {
    return 'Please add a short reason.';
  }
  if (text.includes('authority')) {
    return 'Please enter the receiving team name.';
  }
  return raw.length > 100 ? fallback : raw;
}

export function friendlyEventMessage(msg: string, isAdmin: boolean): string {
  if (isAdmin) return msg;
  const lower = msg.toLowerCase();
  if (lower.includes('langgraph') && (lower.includes('could not start') || lower.includes('no module'))) {
    return 'Coordination paused for manual review.';
  }
  if (lower.includes('or-tools') || lower.includes('winerror')) {
    return 'Automatic bed assignment is unavailable right now. Please review the recommended hospitals.';
  }
  if (lower.includes('xgboost') || lower.includes('model_inference') || lower.includes('35 features')) {
    return 'Hospital forecasts updated for all hospitals.';
  }
  if (lower.includes('running 3 xgboost')) {
    return 'Updating hospital forecasts…';
  }
  if (lower.includes('emergency intelligence agent started')) {
    return 'Reviewing emergency request details…';
  }
  if (lower.includes('hospital intelligence agent started')) {
    return 'Checking hospital beds and availability…';
  }
  if (lower.includes('intelligent dispatch agent started')) {
    return 'Finding the best matching hospitals…';
  }
  if (lower.includes('resource optimization engine started')) {
    return 'Checking beds, staff, and equipment…';
  }
  if (lower.includes('dynamic replanning skipped')) {
    return 'No backup hospital change needed right now. Waiting for approval.';
  }
  if (lower.includes('human approval gate')) {
    return 'Waiting for staff approval.';
  }
  return msg
    .replace(/Emergency Intelligence Agent/gi, 'Emergency Assessment')
    .replace(/Hospital Intelligence Agent/gi, 'Hospital Information')
    .replace(/Intelligent Dispatch Agent/gi, 'Hospital Recommendation')
    .replace(/Resource Optimization Engine/gi, 'Hospital Allocation')
    .replace(/Dynamic Replanning Agent/gi, 'Find Another Hospital')
    .replace(/Multi-Agent Orchestrat(or|ion)/gi, 'Emergency Coordination')
    .replace(/LangGraph workflow/gi, 'Emergency request')
    .replace(/LangGraph/gi, 'Emergency Coordination')
    .replace(/XGBoost model|XGBoost/gi, 'Forecast')
    .replace(/Model Prediction/gi, 'Expected Demand')
    .replace(/Model Inference/gi, 'Check Forecast')
    .replace(/Predicted Occupancy/gi, 'Expected Bed Usage')
    .replace(/Data Synchronization/gi, 'Update Information')
    .replace(/System Initialization/gi, 'Getting Ready')
    .replace(/Processing Request/gi, 'Please Wait')
    .replace(/Backend Connection/gi, 'System Status')
    .replace(/Database Connection Failed/gi, 'Unable to Load Information')
    .replace(/API Error/gi, 'Something went wrong')
    .replace(/Human Approval Gate/gi, 'Approval Needed')
    .replace(/Execution ID/gi, 'Reference Number')
    .replace(/Workflow Status/gi, 'Request Status')
    .replace(/OR-Tools/gi, 'Hospital Check')
    .replace(/CP-SAT/gi, 'Hospital Check')
    .replace(/WebSocket/gi, 'Live Updates')
    .replace(/FastAPI/gi, 'Hospital Service')
    .replace(/PostgreSQL|SQLite/gi, 'records');
}

export const AGENT_DISPLAY_NAMES: Record<string, { staff: string; admin: string; desc: string }> = {
  emergency_intelligence: {
    staff: 'Emergency Assessment',
    admin: 'Emergency Assessment (Emergency Intelligence Agent)',
    desc: 'Checks patient details, urgency level, and required care.',
  },
  hospital_intelligence: {
    staff: 'Hospital Information',
    admin: 'Hospital Information (Hospital Intelligence Agent)',
    desc: 'Checks open hospitals, free beds, and expected demand.',
  },
  intelligent_dispatch: {
    staff: 'Recommended Hospital',
    admin: 'Recommended Hospital (Intelligent Dispatch Agent)',
    desc: 'Matches patient needs, open beds, and distance to rank suitable hospitals.',
  },
  resource_optimization: {
    staff: 'Find Best Hospital',
    admin: 'Find Best Hospital (Resource Optimization Engine)',
    desc: 'Checks shared beds, ventilators, and staff so nothing is double-booked.',
  },
  dynamic_replanning: {
    staff: 'Find Another Hospital',
    admin: 'Find Another Hospital (Dynamic Replanning Agent)',
    desc: 'Finds backup hospitals if beds run out or a hospital closes.',
  },
};

export function friendlyHospitalStatus(status?: string | null): string {
  return friendlyStatus(status);
}

export function friendlyBedType(bed?: string | null): string {
  if (!bed) return '—';
  if (bed.toLowerCase() === 'icu') return 'ICU';
  if (bed.toLowerCase() === 'emergency') return 'Emergency';
  if (bed.toLowerCase() === 'general') return 'General';
  return bed;
}

export function friendlySpecialty(sp?: string | null): string {
  if (!sp) return '—';
  return sp.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}
