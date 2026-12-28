import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import {
  checkBackendHealth,
  loadHospitalIntelligence,
  loadMLValidation,
  loadPhase8Benchmark,
  postBatchOptimization,
  postHospitalIntelligence,
  postSingleDispatch,
  postWorkflowApprove,
  postWorkflowStart,
  type APIEnvelope,
  type BackendHealthState,
  type PatientDispatchPayload,
  type RealDispatchRecommendation,
  type WorkflowStatusData,
} from '../lib/api';
import type {
  BedType,
  HospitalIntelligenceReport,
  MLValidationReport,
  Phase8BenchmarkReport,
  QueuedEmergency,
  SeverityLevel,
  SpecialtyKey,
} from '../types/mediflow';

export type AgentStageState = 'IDLE' | 'RUNNING' | 'COMPLETED' | 'INTERRUPTED' | 'ESCALATED' | 'UNAVAILABLE' | 'FAILED';

export interface ApiCallMeta {
  status: string;
  completedAtUtc: string;
  durationMs: number;
}

export interface LiveAgentRunState {
  runSeq: number;
  running: boolean;
  submittedAtUtc: string | null;
  ranAtUtc: string | null;
  payload: PatientDispatchPayload | null;
  workflowId: string | null;
  optimizationId: string | null;
  dispatchResp: APIEnvelope<{ recommendation: RealDispatchRecommendation }> | null;
  batchResp: APIEnvelope<{ report: Record<string, unknown> }> | null;
  workflowResp: APIEnvelope<WorkflowStatusData> | null;
  approveResp: APIEnvelope<WorkflowStatusData> | null;
  apiMeta: {
    dispatch: ApiCallMeta | null;
    batch: ApiCallMeta | null;
    workflowStart: ApiCallMeta | null;
    workflowApprove: ApiCallMeta | null;
  };
  reviewerDecision: 'PENDING' | 'APPROVED' | 'REJECTED' | 'PARTIALLY_APPROVED' | 'ESCALATED_EXTERNAL';
  apiError: string | null;
  stageStates: Record<string, AgentStageState>;
}

export interface EmergencySubmission {
  patientId: string;
  emergencyId: string;
  severity: SeverityLevel;
  specialty: SpecialtyKey;
  bedType: BedType;
  requiresIcu: boolean;
  requiresVentilator: boolean;
  clinicianId: string;
  latitude: number;
  longitude: number;
}

export interface MotionPreferences {
  tiltEnabled: boolean;
  spotlightEnabled: boolean;
  reduceMotion: boolean;
}

interface LiveInferenceStatus {
  running: boolean;
  lastRunAtUtc: string | null;
  asOfTimestampUtc: string | null;
  durationMs: number | null;
  hospitalCount: number | null;
  error: string | null;
  source: 'NONE' | 'LIVE_XGBOOST' | 'SNAPSHOT_JSON';
}

interface DataContextValue {
  report: HospitalIntelligenceReport | null;
  mlValidation: MLValidationReport | null;
  benchmarks: Phase8BenchmarkReport | null;
  backendHealth: BackendHealthState | null;
  loading: boolean;
  error: string | null;
  refreshAll: () => Promise<void>;
  forecastTimestampUtc: string;
  setForecastTimestampUtc: (ts: string) => void;
  liveInference: LiveInferenceStatus;
  runLiveModelInference: (customAsOfUtc?: string) => Promise<void>;
  lastAgentRun: LiveAgentRunState;
  runLiveAgentPipeline: (payload: PatientDispatchPayload) => Promise<{
    ok: boolean;
    error?: string;
    rec?: RealDispatchRecommendation;
    workflowId?: string;
  }>;
  submitWorkflowApproval: (
    decision: 'APPROVED' | 'REJECTED' | 'PARTIALLY_APPROVED' | 'ESCALATED_EXTERNAL',
    reviewerId: string,
    reviewerNote: string,
    approvedEmergencyIds?: string[]
  ) => Promise<void>;
  queue: QueuedEmergency[];
  activeRequests: number;
  enqueueEmergency: (sub: EmergencySubmission) => { ok: boolean; error?: string };
  enqueueBurst: (count: number) => void;
  updateEmergencyStatus: (id: string, status: QueuedEmergency['status'], note?: string) => void;
  clearCompletedQueue: () => void;
  motion: MotionPreferences;
  setMotion: React.Dispatch<React.SetStateAction<MotionPreferences>>;
  sessionUser: { name: string; role: string; email: string } | null;
  setSessionUser: (u: { name: string; role: string; email: string } | null) => void;
}

const DataContext = createContext<DataContextValue | null>(null);

const BLOCKED_ACTORS = new Set(['llm', 'ai', 'bot', 'agent', 'gpt', 'chatgpt', 'gemini', 'claude', 'auto']);

const INITIAL_STAGES: Record<string, AgentStageState> = {
  emergency: 'IDLE',
  hospital: 'IDLE',
  dispatch: 'IDLE',
  optimization: 'IDLE',
  orchestrator: 'IDLE',
  approval: 'IDLE',
  replanning: 'IDLE',
};

const INITIAL_AGENT_RUN: LiveAgentRunState = {
  runSeq: 0,
  running: false,
  submittedAtUtc: null,
  ranAtUtc: null,
  payload: null,
  workflowId: null,
  optimizationId: null,
  dispatchResp: null,
  batchResp: null,
  workflowResp: null,
  approveResp: null,
  apiMeta: {
    dispatch: null,
    batch: null,
    workflowStart: null,
    workflowApprove: null,
  },
  reviewerDecision: 'PENDING',
  apiError: null,
  stageStates: INITIAL_STAGES,
};

function specialtyToCategory(sp: SpecialtyKey): PatientDispatchPayload['emergency_category'] {
  if (sp === 'cardiology') return 'cardiac';
  if (sp === 'trauma_care') return 'trauma';
  if (sp === 'neurology') return 'neurological';
  if (sp === 'orthopaedics') return 'orthopaedic';
  return 'general_emergency';
}

export const DataProvider: React.FC<{ children: ReactNode }> = ({ children }) => {
  const [report, setReport] = useState<HospitalIntelligenceReport | null>(null);
  const [mlValidation, setMlValidation] = useState<MLValidationReport | null>(null);
  const [benchmarks, setBenchmarks] = useState<Phase8BenchmarkReport | null>(null);
  const [backendHealth, setBackendHealth] = useState<BackendHealthState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [queue, setQueue] = useState<QueuedEmergency[]>([]);
  const [activeRequests, setActiveRequests] = useState(0);
  const [lastAgentRun, setLastAgentRun] = useState<LiveAgentRunState>(INITIAL_AGENT_RUN);
  const [forecastTimestampUtc, setForecastTimestampUtc] = useState<string>('2025-06-29T20:00:00Z');
  const [liveInference, setLiveInference] = useState<LiveInferenceStatus>({
    running: false,
    lastRunAtUtc: null,
    asOfTimestampUtc: null,
    durationMs: null,
    hospitalCount: null,
    error: null,
    source: 'NONE',
  });
  const [sessionUser, setSessionUser] = useState<{ name: string; role: string; email: string } | null>(null);

  const [motion, setMotion] = useState<MotionPreferences>(() => {
    const prefersReduced =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    return {
      tiltEnabled: !prefersReduced,
      spotlightEnabled: !prefersReduced,
      reduceMotion: Boolean(prefersReduced),
    };
  });

  useEffect(() => {
    document.documentElement.classList.toggle('reduce-motion-active', motion.reduceMotion);
  }, [motion.reduceMotion]);

  const abortRef = useRef<AbortController | null>(null);
  const agentAbortRef = useRef<AbortController | null>(null);
  const runSeqRef = useRef<number>(0);
  const liveInfSeqRef = useRef<number>(0);

  const refreshAll = useCallback(async () => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setLoading(true);
    setError(null);
    setActiveRequests((n) => n + 1);
    try {
      const health = await checkBackendHealth(ctrl.signal);
      if (ctrl.signal.aborted) return;
      setBackendHealth(health);

      // Prefer live FastAPI endpoint when backend is connected; fall back to verified JSON only if offline.
      const reportPromise = health.liveBackendConnected
        ? postHospitalIntelligence(undefined, false, ctrl.signal).then((env) => {
            if (env.status === 'OK' && env.data?.report) return env.data.report;
            throw new Error(env.error?.message ?? 'Live hospital-intelligence endpoint failed.');
          })
        : loadHospitalIntelligence(ctrl.signal);

      const [rRes, mRes, bRes] = await Promise.allSettled([
        reportPromise,
        loadMLValidation(ctrl.signal),
        loadPhase8Benchmark(ctrl.signal),
      ]);
      if (ctrl.signal.aborted) return;
      if (rRes.status === 'fulfilled') {
        setReport(rRes.value);
        setLiveInference((prev) => ({
          ...prev,
          source: prev.source === 'LIVE_XGBOOST' ? 'LIVE_XGBOOST' : 'SNAPSHOT_JSON',
          hospitalCount: rRes.value.hospitals.length,
        }));
      } else {
        setError(`Hospital intelligence failed to load: ${rRes.reason}`);
      }
      if (mRes.status === 'fulfilled') setMlValidation(mRes.value);
      if (bRes.status === 'fulfilled') setBenchmarks(bRes.value);
    } finally {
      if (!ctrl.signal.aborted) {
        setLoading(false);
        setActiveRequests((n) => Math.max(0, n - 1));
      }
    }
  }, []);

  useEffect(() => {
    void refreshAll();
    return () => abortRef.current?.abort();
  }, [refreshAll]);

  const runLiveModelInference = useCallback(async (customAsOfUtc?: string) => {
    const targetAsOf = customAsOfUtc ?? forecastTimestampUtc;
    const seq = ++liveInfSeqRef.current;
    setForecastTimestampUtc(targetAsOf);
    setLiveInference((prev) => ({ ...prev, running: true, error: null }));
    setActiveRequests((n) => n + 1);
    const t0 = performance.now();
    try {
      const env = await postHospitalIntelligence(targetAsOf, true);
      if (seq !== liveInfSeqRef.current) return;
      if (env.status !== 'OK' || !env.data?.report) {
        throw new Error(env.error?.message ?? 'Live XGBoost inference returned an error.');
      }
      const durationMs = Math.round(performance.now() - t0);
      setReport(env.data.report);
      setLiveInference({
        running: false,
        lastRunAtUtc: new Date().toISOString(),
        asOfTimestampUtc: env.data.report.as_of_timestamp_utc,
        durationMs,
        hospitalCount: env.data.report.hospitals.length,
        error: null,
        source: 'LIVE_XGBOOST',
      });
    } catch (err) {
      if (seq !== liveInfSeqRef.current) return;
      setLiveInference((prev) => ({
        ...prev,
        running: false,
        error: err instanceof Error ? err.message : 'Live inference failed.',
      }));
    } finally {
      setActiveRequests((n) => Math.max(0, n - 1));
    }
  }, [forecastTimestampUtc]);

  const runLiveAgentPipeline = useCallback(
    async (
      payload: PatientDispatchPayload
    ): Promise<{
      ok: boolean;
      error?: string;
      rec?: RealDispatchRecommendation;
      workflowId?: string;
    }> => {
      // Abort any previous in-flight pipeline run so stale responses can NEVER overwrite newer results.
      agentAbortRef.current?.abort();
      const ctrl = new AbortController();
      agentAbortRef.current = ctrl;
      const seq = ++runSeqRef.current;

      const stamp = Date.now().toString().slice(-6);
      const wfId = `WF-${payload.emergency_id}-${stamp}`;
      const optId = `OPT-${payload.emergency_id}-${stamp}`;
      const submittedAtUtc = new Date().toISOString();

      // Immediately clear all previous execution results so zero stale data remains visible.
      setLastAgentRun({
        runSeq: seq,
        running: true,
        submittedAtUtc,
        ranAtUtc: null,
        payload,
        workflowId: wfId,
        optimizationId: optId,
        dispatchResp: null,
        batchResp: null,
        workflowResp: null,
        approveResp: null,
        apiMeta: {
          dispatch: null,
          batch: null,
          workflowStart: null,
          workflowApprove: null,
        },
        reviewerDecision: 'PENDING',
        apiError: null,
        stageStates: {
          emergency: 'RUNNING',
          hospital: 'RUNNING',
          dispatch: 'RUNNING',
          optimization: 'RUNNING',
          orchestrator: 'RUNNING',
          approval: 'IDLE',
          replanning: 'IDLE',
        },
      });
      setActiveRequests((n) => n + 1);

      try {
        // 1. REAL Phase 4 Single Dispatch Recommendation
        const tDisp = performance.now();
        const dRes = await postSingleDispatch(payload, ctrl.signal);
        const dispatchMeta: ApiCallMeta = {
          status: dRes.status,
          completedAtUtc: new Date().toISOString(),
          durationMs: Math.round(performance.now() - tDisp),
        };
        if (seq !== runSeqRef.current || ctrl.signal.aborted) {
          return { ok: false, error: 'Superseded by a newer emergency submission.' };
        }
        if (dRes.status === 'ERROR') {
          const msg = dRes.error?.message ?? 'Dispatch API returned an error.';
          setLastAgentRun((prev) =>
            prev.runSeq !== seq
              ? prev
              : {
                  ...prev,
                  running: false,
                  ranAtUtc: new Date().toISOString(),
                  dispatchResp: dRes,
                  apiMeta: { ...prev.apiMeta, dispatch: dispatchMeta },
                  apiError: msg,
                  stageStates: {
                    ...prev.stageStates,
                    emergency: 'FAILED',
                    hospital: 'IDLE',
                    dispatch: 'FAILED',
                    optimization: 'IDLE',
                    orchestrator: 'IDLE',
                  },
                }
          );
          return { ok: false, error: msg };
        }

        const rec = dRes.data?.recommendation;
        const dState: AgentStageState = rec?.escalation_required ? 'ESCALATED' : 'COMPLETED';

        // 2. REAL Phase 5 Batch Optimization + REAL Phase 6 LangGraph Orchestrator (in parallel)
        const tBatch = performance.now();
        const tWf = performance.now();
        const [bSettled, wSettled] = await Promise.allSettled([
          postBatchOptimization(optId, [payload], payload.request_timestamp_utc, ctrl.signal).then((res) => ({
            res,
            meta: {
              status: res.status,
              completedAtUtc: new Date().toISOString(),
              durationMs: Math.round(performance.now() - tBatch),
            } as ApiCallMeta,
          })),
          postWorkflowStart(wfId, optId, [payload], payload.request_timestamp_utc, ctrl.signal).then((res) => ({
            res,
            meta: {
              status: res.status,
              completedAtUtc: new Date().toISOString(),
              durationMs: Math.round(performance.now() - tWf),
            } as ApiCallMeta,
          })),
        ]);

        if (seq !== runSeqRef.current || ctrl.signal.aborted) {
          return { ok: false, error: 'Superseded by a newer emergency submission.' };
        }

        const bRes = bSettled.status === 'fulfilled' ? bSettled.value.res : null;
        const batchMeta = bSettled.status === 'fulfilled' ? bSettled.value.meta : null;
        const wRes = wSettled.status === 'fulfilled' ? wSettled.value.res : null;
        const wfMeta = wSettled.status === 'fulfilled' ? wSettled.value.meta : null;

        const batchReport = bRes?.data?.report as { pipeline_status?: string } | undefined;
        const optState: AgentStageState =
          !bRes || bRes.status === 'ERROR'
            ? 'UNAVAILABLE'
            : batchReport?.pipeline_status === 'COMPONENT_FAILURE_ESCALATED'
              ? 'UNAVAILABLE'
              : batchReport?.pipeline_status === 'RECOMMENDED'
                ? 'COMPLETED'
                : 'ESCALATED';

        const orchState: AgentStageState =
          !wRes || wRes.status === 'ERROR'
            ? 'FAILED'
            : wRes.data?.interrupted_for_human_approval
              ? 'INTERRUPTED'
              : 'COMPLETED';

        const approvalState: AgentStageState =
          wRes?.data?.interrupted_for_human_approval || rec?.recommended_hospital
            ? 'ESCALATED'
            : 'IDLE';

        setLastAgentRun((prev) =>
          prev.runSeq !== seq
            ? prev
            : {
                runSeq: seq,
                running: false,
                submittedAtUtc,
                ranAtUtc: new Date().toISOString(),
                payload,
                workflowId: wRes?.data?.workflow_id ?? wfId,
                optimizationId: optId,
                dispatchResp: dRes,
                batchResp: bRes,
                workflowResp: wRes,
                approveResp: null,
                apiMeta: {
                  dispatch: dispatchMeta,
                  batch: batchMeta,
                  workflowStart: wfMeta,
                  workflowApprove: null,
                },
                reviewerDecision: 'PENDING',
                apiError: null,
                stageStates: {
                  emergency: 'COMPLETED',
                  hospital: 'COMPLETED',
                  dispatch: dState,
                  optimization: optState,
                  orchestrator: orchState,
                  approval: approvalState,
                  replanning: 'IDLE',
                },
              }
        );

        return { ok: true, rec, workflowId: wRes?.data?.workflow_id ?? wfId };
      } catch (err) {
        if (seq !== runSeqRef.current || ctrl.signal.aborted) {
          return { ok: false, error: 'Superseded by a newer emergency submission.' };
        }
        const msg =
          err instanceof Error
            ? `Backend call failed: ${err.message}. Ensure ai_engine_api.main is running on 127.0.0.1:8000.`
            : 'Backend API unavailable.';
        setLastAgentRun((prev) =>
          prev.runSeq !== seq
            ? prev
            : {
                ...prev,
                running: false,
                ranAtUtc: new Date().toISOString(),
                apiError: msg,
                stageStates: {
                  emergency: 'UNAVAILABLE',
                  hospital: 'UNAVAILABLE',
                  dispatch: 'UNAVAILABLE',
                  optimization: 'UNAVAILABLE',
                  orchestrator: 'UNAVAILABLE',
                  approval: 'IDLE',
                  replanning: 'IDLE',
                },
              }
        );
        return { ok: false, error: msg };
      } finally {
        setActiveRequests((n) => Math.max(0, n - 1));
      }
    },
    []
  );

  const submitWorkflowApproval = useCallback(
    async (
      decision: 'APPROVED' | 'REJECTED' | 'PARTIALLY_APPROVED' | 'ESCALATED_EXTERNAL',
      reviewerId: string,
      reviewerNote: string,
      approvedEmergencyIds: string[] = []
    ) => {
      const wfId = lastAgentRun.workflowId;
      const expectedSeq = lastAgentRun.runSeq;
      if (!wfId) return;
      const t0 = performance.now();
      try {
        const res = await postWorkflowApprove(wfId, {
          reviewer_id: reviewerId.trim() || 'DR-REVIEWER-01',
          decision,
          approved_emergency_ids: approvedEmergencyIds,
          reviewer_note: reviewerNote.trim() || `Human reviewer marked ${decision}.`,
          decided_at_utc: new Date().toISOString(),
        });
        const approveMeta: ApiCallMeta = {
          status: res.status,
          completedAtUtc: new Date().toISOString(),
          durationMs: Math.round(performance.now() - t0),
        };
        setLastAgentRun((prev) =>
          prev.runSeq !== expectedSeq || prev.workflowId !== wfId
            ? prev
            : {
                ...prev,
                approveResp: res,
                apiMeta: { ...prev.apiMeta, workflowApprove: approveMeta },
                reviewerDecision: decision,
                apiError: res.status === 'ERROR' ? res.error?.message ?? 'Approval failed.' : null,
                stageStates: {
                  ...prev.stageStates,
                  approval: res.status === 'ERROR' ? 'FAILED' : decision === 'APPROVED' ? 'COMPLETED' : 'ESCALATED',
                },
              }
        );
      } catch (err) {
        setLastAgentRun((prev) =>
          prev.runSeq !== expectedSeq || prev.workflowId !== wfId
            ? prev
            : {
                ...prev,
                apiError: err instanceof Error ? `Approval API failed: ${err.message}` : 'Approval API failed.',
              }
        );
      }
    },
    [lastAgentRun.workflowId, lastAgentRun.runSeq]
  );

  const enqueueEmergency = useCallback(
    (sub: EmergencySubmission): { ok: boolean; error?: string } => {
      const cleanedId = sub.emergencyId.trim();
      const cleanedClinician = sub.clinicianId.trim();
      if (!cleanedId || !sub.patientId.trim()) {
        return { ok: false, error: 'Patient ID and Emergency ID are mandatory.' };
      }
      if (!cleanedClinician || BLOCKED_ACTORS.has(cleanedClinician.toLowerCase())) {
        return {
          ok: false,
          error: 'Human clinician ID required. AI/LLM/automated actors cannot confirm severity.',
        };
      }
      if (queue.some((q) => q.emergencyId === cleanedId)) {
        return { ok: false, error: `Duplicate emergency ID '${cleanedId}' rejected (idempotency guard).` };
      }
      if (
        !Number.isFinite(sub.latitude) ||
        sub.latitude < -90 ||
        sub.latitude > 90 ||
        !Number.isFinite(sub.longitude) ||
        sub.longitude < -180 ||
        sub.longitude > 180
      ) {
        return { ok: false, error: 'Invalid geographic coordinates.' };
      }

      const itemId = `q-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      const entry: QueuedEmergency = {
        id: itemId,
        patientId: sub.patientId.trim(),
        emergencyId: cleanedId,
        severity: sub.severity,
        specialty: sub.specialty,
        bedType: sub.bedType,
        requiresIcu: sub.requiresIcu,
        requiresVentilator: sub.requiresVentilator,
        clinicianId: cleanedClinician,
        latitude: sub.latitude,
        longitude: sub.longitude,
        submittedAtUtc: new Date().toISOString(),
        status: 'EVALUATING',
        recommendedHospitalId: null,
        recommendedHospitalName: null,
        distanceKm: null,
        compatibleCount: 0,
        source: 'FASTAPI_LIVE',
      };
      setQueue((prev) => [entry, ...prev].slice(0, 120));

      const payload: PatientDispatchPayload = {
        patient_id: entry.patientId,
        emergency_id: entry.emergencyId,
        latitude: entry.latitude,
        longitude: entry.longitude,
        emergency_category: specialtyToCategory(entry.specialty),
        clinician_confirmed_severity: entry.severity,
        severity_source: 'clinician_confirmed',
        confirmed_by_clinician_id: entry.clinicianId,
        required_specialty: entry.specialty,
        requires_icu: entry.requiresIcu,
        requires_ventilator: entry.requiresVentilator,
        required_bed_type: entry.bedType,
        request_timestamp_utc: report?.as_of_timestamp_utc ?? '2025-06-29T20:00:00Z',
      };

      // Invoke REAL FastAPI AI Engine (updates BOTH the queue AND /agents live console!)
      void runLiveAgentPipeline(payload).then((res) => {
        if (!res.ok || !res.rec) {
          setQueue((prev) =>
            prev.map((q) =>
              q.id === itemId
                ? { ...q, status: 'FAILED', rejectionNote: res.error ?? 'Backend API failed.' }
                : q
            )
          );
          return;
        }
        const top = res.rec.recommended_hospital;
        const hName = top
          ? report?.hospitals.find((h) => h.profile.hospital_id === top.hospital_id)?.profile.hospital_name ?? top.hospital_id
          : null;
        setQueue((prev) =>
          prev.map((q) =>
            q.id === itemId
              ? {
                  ...q,
                  status: top ? 'AWAITING_HUMAN_APPROVAL' : 'ESCALATED',
                  recommendedHospitalId: top?.hospital_id ?? null,
                  recommendedHospitalName: hName,
                  distanceKm: top?.distance_km ?? null,
                  compatibleCount: top ? 1 + res.rec!.alternative_hospitals.length : 0,
                  workflowId: res.workflowId,
                  source: 'FASTAPI_LIVE',
                }
              : q
          )
        );
      });

      return { ok: true };
    },
    [queue, report, runLiveAgentPipeline]
  );

  const enqueueBurst = useCallback(
    (count: number) => {
      const specs: SpecialtyKey[] = ['cardiology', 'trauma_care', 'neurology', 'orthopaedics', 'emergency_care'];
      const sevs: SeverityLevel[] = ['critical', 'high', 'moderate', 'low'];
      const beds: BedType[] = ['icu', 'emergency', 'general'];
      const stamp = Date.now().toString().slice(-5);
      for (let i = 0; i < Math.min(count, 10); i++) {
        enqueueEmergency({
          patientId: `BURST-P${stamp}-${i + 1}`,
          emergencyId: `EMG-BURST-${stamp}-${i + 1}`,
          severity: sevs[i % sevs.length],
          specialty: specs[i % specs.length],
          bedType: beds[i % beds.length],
          requiresIcu: beds[i % beds.length] === 'icu',
          requiresVentilator: i % 3 === 0,
          clinicianId: `DR-TRIAGE-0${(i % 4) + 1}`,
          latitude: 12.97 + (i % 7) * 0.025,
          longitude: 80.17 + (i % 5) * 0.028,
        });
      }
    },
    [enqueueEmergency]
  );

  const updateEmergencyStatus = useCallback(
    (id: string, status: QueuedEmergency['status'], note?: string) => {
      const target = queue.find((q) => q.id === id);
      setQueue((prev) =>
        prev.map((q) => (q.id === id ? { ...q, status, rejectionNote: note ?? q.rejectionNote } : q))
      );
      if (target?.workflowId && (status === 'APPROVED' || status === 'REJECTED')) {
        void submitWorkflowApproval(
          status,
          target.clinicianId,
          note ?? `Queue reviewer marked ${target.emergencyId} as ${status}.`,
          status === 'APPROVED' ? [target.emergencyId] : []
        );
      }
    },
    [queue, submitWorkflowApproval]
  );

  const clearCompletedQueue = useCallback(() => {
    setQueue((prev) => prev.filter((q) => q.status === 'QUEUED' || q.status === 'EVALUATING' || q.status === 'AWAITING_HUMAN_APPROVAL'));
  }, []);

  const value = useMemo<DataContextValue>(
    () => ({
      report,
      mlValidation,
      benchmarks,
      backendHealth,
      loading,
      error,
      refreshAll,
      forecastTimestampUtc,
      setForecastTimestampUtc,
      liveInference,
      runLiveModelInference,
      lastAgentRun,
      runLiveAgentPipeline,
      submitWorkflowApproval,
      queue,
      activeRequests,
      enqueueEmergency,
      enqueueBurst,
      updateEmergencyStatus,
      clearCompletedQueue,
      motion,
      setMotion,
      sessionUser,
      setSessionUser,
    }),
    [
      report,
      mlValidation,
      benchmarks,
      backendHealth,
      loading,
      error,
      refreshAll,
      forecastTimestampUtc,
      setForecastTimestampUtc,
      liveInference,
      runLiveModelInference,
      lastAgentRun,
      runLiveAgentPipeline,
      submitWorkflowApproval,
      queue,
      activeRequests,
      enqueueEmergency,
      enqueueBurst,
      updateEmergencyStatus,
      clearCompletedQueue,
      motion,
      sessionUser,
    ]
  );

  return <DataContext.Provider value={value}>{children}</DataContext.Provider>;
};

export function useData(): DataContextValue {
  const ctx = useContext(DataContext);
  if (!ctx) throw new Error('useData must be used inside DataProvider.');
  return ctx;
}
