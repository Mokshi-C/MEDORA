import type {
  BedType,
  HospitalIntelligenceReport,
  MLValidationReport,
  Phase8BenchmarkReport,
  SeverityLevel,
  SpecialtyKey,
} from '../types/mediflow';

export const API_BASE_URL: string =
  (import.meta.env.VITE_API_BASE_URL as string | undefined) || 'http://127.0.0.1:8000/api/v1';

export const WS_URL: string =
  (import.meta.env.VITE_WS_URL as string | undefined) || 'ws://localhost:8000/ws/live';

export interface BackendHealthState {
  liveBackendConnected: boolean;
  dataSourceMode: 'FASTAPI_LIVE' | 'SNAPSHOT_JSON_MODE';
  endpointChecked: string;
  ortoolsAvailable: boolean;
  langgraphAvailable: boolean;
  lastCheckedUtc: string;
  detail: string;
}

export interface APIEnvelope<T = unknown> {
  contract_version: string;
  request_id: string;
  correlation_id?: string | null;
  status: 'OK' | 'ERROR' | 'ESCALATED' | 'INTERRUPTED';
  data?: T | null;
  error?: {
    code: string;
    message: string;
    http_status: number;
    stage?: string | null;
    retryable?: boolean;
  } | null;
  warnings: string[];
  safety_flags?: Record<string, boolean>;
  timestamp_utc: string;
}

export interface PatientDispatchPayload {
  patient_id: string;
  emergency_id: string;
  latitude: number;
  longitude: number;
  emergency_category: 'cardiac' | 'trauma' | 'neurological' | 'orthopaedic' | 'respiratory' | 'general_emergency';
  clinician_confirmed_severity: SeverityLevel;
  severity_source: 'clinician_confirmed';
  confirmed_by_clinician_id: string;
  required_specialty: SpecialtyKey;
  requires_icu: boolean;
  requires_ventilator: boolean;
  required_bed_type: BedType;
  request_timestamp_utc: string;
}

export interface RealDispatchRecommendation {
  emergency_id: string;
  patient_id: string;
  dispatch_status: string;
  recommended_hospital: {
    hospital_id: string;
    rank: number;
    total_score: number;
    distance_km: number;
    compatibility_status: string;
    ranking_explanation: string;
    warnings: string[];
  } | null;
  alternative_hospitals: Array<{
    hospital_id: string;
    rank: number;
    total_score: number;
    distance_km: number;
    compatibility_status: string;
    ranking_explanation: string;
    warnings: string[];
  }>;
  rejected_hospitals: Array<{
    hospital_id: string;
    operating_status: string;
    rejection_reasons: string[];
  }>;
  recommendation_explanation: string;
  escalation_required: boolean;
  escalation_recommendation: string | null;
  warnings: string[];
  automatic_dispatch_performed: boolean;
  requires_human_approval: boolean;
  is_synthetic_data: boolean;
}

async function fetchWithTimeout(
  url: string,
  options: RequestInit = {},
  timeoutMs = 8000
): Promise<Response> {
  const ctrl = new AbortController();
  const timer = window.setTimeout(() => ctrl.abort(), timeoutMs);
  const callerSignal = options.signal;
  if (callerSignal) {
    callerSignal.addEventListener('abort', () => ctrl.abort(), { once: true });
  }
  try {
    return await fetch(url, { ...options, signal: ctrl.signal });
  } finally {
    window.clearTimeout(timer);
  }
}

export interface WorkflowStatusData {
  workflow_id: string;
  pipeline_status: string;
  interrupted_for_human_approval: boolean;
  human_approval_payload: {
    workflow_id: string;
    optimization_id: string;
    pipeline_status: string;
    as_of_timestamp_utc: string;
    assignable_emergency_ids: string[];
    proposed_assignments: Array<Record<string, unknown>>;
    unassigned_patients: Array<Record<string, unknown>>;
    restricted_hospital_ids: string[];
    conflict_summary: Record<string, unknown> | null;
    escalation_summary: Record<string, unknown> | null;
    advisory_phase4_rankings: Array<{
      emergency_id: string;
      patient_id: string;
      top_ranked_hospital_id: string | null;
      ranked_candidates: Array<{
        hospital_id: string;
        rank: number;
        total_score: number;
        distance_km: number;
        compatibility_status: string;
      }>;
    }>;
    warnings: string[];
    instructions: string;
  } | null;
  final_recommendation: Record<string, unknown> | null;
}

export async function checkBackendHealth(signal?: AbortSignal): Promise<BackendHealthState> {
  const healthUrl = `${API_BASE_URL.replace(/\/$/, '')}/health`;
  const checkedAt = new Date().toISOString();
  try {
    const res = await fetchWithTimeout(healthUrl, { signal }, 4500);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const body = (await res.json()) as APIEnvelope<{
      ortools_available?: boolean;
      langgraph_available?: boolean;
    }>;
    const data = body?.data ?? {};
    return {
      liveBackendConnected: true,
      dataSourceMode: 'FASTAPI_LIVE',
      endpointChecked: healthUrl,
      ortoolsAvailable: Boolean(data.ortools_available),
      langgraphAvailable: Boolean(data.langgraph_available),
      lastCheckedUtc: checkedAt,
      detail: 'Connected to MEDORA / MediFlow AI FastAPI integration bridge.',
    };
  } catch {
    return {
      liveBackendConnected: false,
      dataSourceMode: 'SNAPSHOT_JSON_MODE',
      endpointChecked: healthUrl,
      ortoolsAvailable: false,
      langgraphAvailable: false,
      lastCheckedUtc: checkedAt,
      detail:
        'FastAPI backend is not reachable. Displaying verified Phase 3/8 synthetic JSON snapshots only; live AI dispatch/optimization endpoints require starting ai_engine_api.main.',
    };
  }
}

export async function postSingleDispatch(
  patientRequest: PatientDispatchPayload,
  signal?: AbortSignal
): Promise<APIEnvelope<{ recommendation: RealDispatchRecommendation }>> {
  const url = `${API_BASE_URL.replace(/\/$/, '')}/ai/dispatch/recommend`;
  const res = await fetchWithTimeout(
    url,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        patient_request: patientRequest,
        require_constraints_match: false,
        max_report_age_minutes: 0,
        max_resource_staleness_minutes: 0,
        allow_duplicate: true,
      }),
      signal,
    },
    15000
  );
  return (await res.json()) as APIEnvelope<{ recommendation: RealDispatchRecommendation }>;
}

export async function postBatchOptimization(
  optimizationId: string,
  requests: PatientDispatchPayload[],
  asOfUtc: string,
  signal?: AbortSignal
): Promise<APIEnvelope<{ report: Record<string, unknown> }>> {
  const url = `${API_BASE_URL.replace(/\/$/, '')}/ai/optimization/batch`;
  const res = await fetchWithTimeout(
    url,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        optimization_id: optimizationId,
        requests,
        as_of_timestamp_utc: asOfUtc,
        max_optimization_time_seconds: 15,
        max_report_age_minutes: 0,
        max_resource_staleness_minutes: 0,
      }),
      signal,
    },
    25000
  );
  return (await res.json()) as APIEnvelope<{ report: Record<string, unknown> }>;
}

export async function postDynamicReplanning(
  payload: Record<string, unknown>,
  signal?: AbortSignal
): Promise<APIEnvelope<{ result: Record<string, unknown> }>> {
  const url = `${API_BASE_URL.replace(/\/$/, '')}/ai/replanning/evaluate`;
  const res = await fetchWithTimeout(
    url,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    },
    25000
  );
  return (await res.json()) as APIEnvelope<{ result: Record<string, unknown> }>;
}

export async function postHospitalIntelligence(
  asOfUtc?: string,
  liveInference = false,
  signal?: AbortSignal
): Promise<APIEnvelope<{ report: HospitalIntelligenceReport }>> {
  const url = `${API_BASE_URL.replace(/\/$/, '')}/ai/hospital-intelligence?live_inference=${liveInference}`;
  const bodyPayload: Record<string, unknown> = { max_resource_staleness_minutes: 0 };
  if (asOfUtc) bodyPayload.as_of_timestamp_utc = asOfUtc;
  const res = await fetchWithTimeout(
    url,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(bodyPayload),
      signal,
    },
    liveInference ? 60000 : 12000
  );
  return (await res.json()) as APIEnvelope<{ report: HospitalIntelligenceReport }>;
}

export async function postWorkflowStart(
  workflowId: string,
  optimizationId: string,
  rawRequests: PatientDispatchPayload[],
  asOfUtc: string,
  signal?: AbortSignal
): Promise<APIEnvelope<WorkflowStatusData>> {
  const url = `${API_BASE_URL.replace(/\/$/, '')}/ai/workflows/start`;
  const res = await fetchWithTimeout(
    url,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        workflow_id: workflowId,
        optimization_id: optimizationId,
        raw_requests: rawRequests,
        as_of_timestamp_utc: asOfUtc,
        max_report_age_minutes: 0,
        max_resource_staleness_minutes: 0,
        max_approval_pause_minutes: 0,
        include_phase4_ranking_context: true,
      }),
      signal,
    },
    25000
  );
  return (await res.json()) as APIEnvelope<WorkflowStatusData>;
}

export async function postWorkflowApprove(
  workflowId: string,
  decision: {
    reviewer_id: string;
    decision: 'APPROVED' | 'PARTIALLY_APPROVED' | 'ESCALATED_EXTERNAL' | 'REJECTED';
    approved_emergency_ids: string[];
    reviewer_note: string;
    decided_at_utc: string;
  },
  signal?: AbortSignal
): Promise<APIEnvelope<WorkflowStatusData>> {
  const url = `${API_BASE_URL.replace(/\/$/, '')}/ai/workflows/${encodeURIComponent(workflowId)}/approve`;
  const res = await fetchWithTimeout(
    url,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        workflow_id: workflowId,
        decision,
      }),
      signal,
    },
    20000
  );
  return (await res.json()) as APIEnvelope<WorkflowStatusData>;
}

export async function loadHospitalIntelligence(
  signal?: AbortSignal
): Promise<HospitalIntelligenceReport> {
  const res = await fetchWithTimeout('/data/hospital_intelligence_report.json', { signal }, 8000);
  if (!res.ok) {
    throw new Error(`Failed to load hospital_intelligence_report.json (HTTP ${res.status})`);
  }
  return (await res.json()) as HospitalIntelligenceReport;
}

export async function loadMLValidation(signal?: AbortSignal): Promise<MLValidationReport> {
  const res = await fetchWithTimeout('/data/ml_validation_report.json', { signal }, 6000);
  if (!res.ok) {
    throw new Error(`Failed to load ml_validation_report.json (HTTP ${res.status})`);
  }
  return (await res.json()) as MLValidationReport;
}

export async function loadPhase8Benchmark(signal?: AbortSignal): Promise<Phase8BenchmarkReport> {
  const res = await fetchWithTimeout('/data/phase8_benchmark_report.json', { signal }, 6000);
  if (!res.ok) {
    throw new Error(`Failed to load phase8_benchmark_report.json (HTTP ${res.status})`);
  }
  return (await res.json()) as Phase8BenchmarkReport;
}

export interface WhatIfSimulationResponse {
  status: 'OK' | 'ERROR';
  message?: string;
  hospital_id: string;
  as_of_timestamp_utc: string;
  generated_at_utc: string;
  is_what_if_simulation: boolean;
  forecast_used_as_capacity: boolean;
  operational_capacity: { general_beds: number; icu_beds: number };
  baseline: {
    inputs: {
      occupied_general_beds: number;
      occupied_icu_beds: number;
      emergency_arrivals: number;
      previous_24_hour_arrivals: number;
    };
    predictions: {
      general_beds_occupied_plus_3h: number;
      icu_beds_occupied_plus_3h: number;
      emergency_arrivals_next_3h: number;
    };
  };
  scenario: {
    inputs: {
      occupied_general_beds: number;
      available_general_beds: number;
      occupied_icu_beds: number;
      available_icu_beds: number;
      emergency_arrivals: number;
      previous_24_hour_arrivals: number;
    };
    predictions: {
      general_beds_occupied_plus_3h: number;
      icu_beds_occupied_plus_3h: number;
      emergency_arrivals_next_3h: number;
    };
  };
  deltas: {
    general_beds_occupied_plus_3h: number;
    icu_beds_occupied_plus_3h: number;
    emergency_arrivals_next_3h: number;
  };
}

export async function postPredictionSimulation(
  payload: {
    hospital_id: string;
    as_of_timestamp_utc: string;
    general_occupancy_pct: number;
    icu_occupancy_pct: number;
    emergency_arrivals_per_hour: number;
    sync_lags_and_rolling?: boolean;
  },
  signal?: AbortSignal
): Promise<WhatIfSimulationResponse> {
  const url = `${API_BASE_URL.replace(/\/$/, '')}/ai/predictions/simulate`;
  const res = await fetchWithTimeout(
    url,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    },
    30000
  );
  return (await res.json()) as WhatIfSimulationResponse;
}
