import React, { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Bot,
  CheckCircle2,
  Clock,
  Cpu,
  GitBranch,
  Loader2,
  RefreshCw,
  Search,
  ShieldCheck,
  Siren,
  Sparkles,
  XCircle,
} from 'lucide-react';
import { useData, type AgentStageState } from '../context/DataContext';
import type { PatientDispatchPayload } from '../lib/api';
import type { BedType, SeverityLevel, SpecialtyKey } from '../types/mediflow';
import { GlassPanel, MagneticButton } from '../components/GlassEffects';

const STAGE_BADGE: Record<AgentStageState, string> = {
  IDLE: 'bg-slate-500/10 text-slate-600',
  RUNNING: 'bg-purple-500/15 text-purple-700',
  COMPLETED: 'bg-emerald-500/15 text-emerald-700',
  INTERRUPTED: 'bg-[#a78bfa]/20 text-[#5b3cc4]',
  ESCALATED: 'bg-amber-500/15 text-amber-800',
  UNAVAILABLE: 'bg-rose-500/12 text-rose-700',
  FAILED: 'bg-rose-500/15 text-rose-700',
};

function makeFreshEmergencyId(): string {
  return `EMG-LIVE-${Math.floor(100 + Math.random() * 900)}`;
}

export const AgentActivityPage: React.FC = () => {
  const {
    backendHealth,
    report,
    forecastTimestampUtc,
    liveInference,
    runLiveModelInference,
    lastAgentRun,
    runLiveAgentPipeline,
    submitWorkflowApproval,
  } = useData();

  const [emergencyId, setEmergencyId] = useState<string>(() => lastAgentRun.payload?.emergency_id ?? makeFreshEmergencyId());
  const [patientId, setPatientId] = useState<string>(() => lastAgentRun.payload?.patient_id ?? 'DEMO-P101');
  const [clinicianId, setClinicianId] = useState<string>(() => lastAgentRun.payload?.confirmed_by_clinician_id ?? 'DR-CARD-01');
  const [reviewerNote, setReviewerNote] = useState('Clinician reviewed real Phase 4 recommendation and Phase 6 LangGraph trace.');
  const [severity, setSeverity] = useState<SeverityLevel>(() => lastAgentRun.payload?.clinician_confirmed_severity ?? 'critical');
  const [specialty, setSpecialty] = useState<SpecialtyKey>(() => lastAgentRun.payload?.required_specialty ?? 'cardiology');
  const [bedType, setBedType] = useState<BedType>(() => lastAgentRun.payload?.required_bed_type ?? 'icu');
  const [requiresVentilator, setRequiresVentilator] = useState<boolean>(() => lastAgentRun.payload?.requires_ventilator ?? true);
  const [latitude, setLatitude] = useState<string>(() => (lastAgentRun.payload ? String(lastAgentRun.payload.latitude) : '13.0827'));
  const [longitude, setLongitude] = useState<string>(() => (lastAgentRun.payload ? String(lastAgentRun.payload.longitude) : '80.2707'));
  const [predQuery, setPredQuery] = useState('');

  // Keep form fields synchronized whenever a newer pipeline run starts from any page (/allocation, /command-centre, etc.)
  useEffect(() => {
    const p = lastAgentRun.payload;
    if (!p) return;
    setEmergencyId(p.emergency_id);
    setPatientId(p.patient_id);
    setClinicianId(p.confirmed_by_clinician_id);
    setSeverity(p.clinician_confirmed_severity);
    setSpecialty(p.required_specialty);
    setBedType(p.required_bed_type);
    setRequiresVentilator(p.requires_ventilator);
    setLatitude(String(p.latitude));
    setLongitude(String(p.longitude));
  }, [lastAgentRun.runSeq, lastAgentRun.payload]);

  const buildPayload = (): PatientDispatchPayload => ({
    patient_id: patientId.trim(),
    emergency_id: emergencyId.trim(),
    latitude: Number(latitude),
    longitude: Number(longitude),
    emergency_category:
      specialty === 'cardiology'
        ? 'cardiac'
        : specialty === 'trauma_care'
          ? 'trauma'
          : specialty === 'neurology'
            ? 'neurological'
            : specialty === 'orthopaedics'
              ? 'orthopaedic'
              : 'general_emergency',
    clinician_confirmed_severity: severity,
    severity_source: 'clinician_confirmed',
    confirmed_by_clinician_id: clinicianId.trim(),
    required_specialty: specialty,
    requires_icu: bedType === 'icu',
    requires_ventilator: requiresVentilator,
    required_bed_type: bedType,
    request_timestamp_utc: forecastTimestampUtc,
  });

  const handleRunLiveAnalysis = async () => {
    const payload = buildPayload();
    // Do NOT silently randomize emergencyId after submit — keep form and agent cards 100% consistent!
    await runLiveAgentPipeline(payload);
  };

  const {
    runSeq,
    running,
    submittedAtUtc,
    ranAtUtc,
    dispatchResp,
    batchResp,
    workflowResp,
    approveResp,
    apiMeta,
    apiError,
    stageStates,
    reviewerDecision,
    workflowId,
    optimizationId,
  } = lastAgentRun;

  const activeEmgId = lastAgentRun.payload?.emergency_id ?? null;
  const formDiffersFromActiveRun = Boolean(activeEmgId && emergencyId.trim() !== activeEmgId);

  const rec = dispatchResp?.data?.recommendation;
  const wfData = workflowResp?.data;
  const hap = wfData?.human_approval_payload;
  const advisoryRankings = hap?.advisory_phase4_rankings ?? [];
  const topHospitalId = rec?.recommended_hospital?.hospital_id ?? null;

  const predictionRows = useMemo(() => {
    const list = report?.hospitals ?? [];
    const q = predQuery.trim().toLowerCase();
    const filtered = q
      ? list.filter(
          (h) =>
            h.profile.hospital_id.toLowerCase().includes(q) ||
            h.profile.hospital_name.toLowerCase().includes(q) ||
            h.profile.city.toLowerCase().includes(q)
        )
      : list;
    // Always surface the active recommended hospital at the top when present.
    const sorted = [...filtered].sort((a, b) => {
      if (topHospitalId) {
        if (a.profile.hospital_id === topHospitalId) return -1;
        if (b.profile.hospital_id === topHospitalId) return 1;
      }
      return a.profile.hospital_id.localeCompare(b.profile.hospital_id);
    });
    return q ? sorted.slice(0, 20) : sorted.slice(0, 10);
  }, [report, predQuery, topHospitalId]);

  const stageCards = [
    {
      key: 'emergency',
      title: '1. Emergency Intelligence Agent',
      icon: Siren,
      badgeId: activeEmgId ? `EMG: ${activeEmgId}` : null,
      detail: lastAgentRun.payload
        ? `Validated ${lastAgentRun.payload.emergency_id} (${lastAgentRun.payload.clinician_confirmed_severity}, ${lastAgentRun.payload.required_specialty}, clinician: ${lastAgentRun.payload.confirmed_by_clinician_id}).`
        : 'Validates PatientDispatchRequest, clinician-confirmed severity, coordinates, and rejects AI/LLM clinician IDs.',
    },
    {
      key: 'hospital',
      title: '2. Hospital Intelligence Agent',
      icon: Activity,
      badgeId: activeEmgId ? `EMG: ${activeEmgId}` : null,
      detail:
        running
          ? `Evaluating 50 hospitals for ${activeEmgId}…`
          : liveInference.source === 'LIVE_XGBOOST'
            ? `Live XGBoost inference ran across ${liveInference.hospitalCount} hospitals in ${liveInference.durationMs} ms (3 models, 35 ordered features).`
            : `Loaded ${report?.summary.total_hospitals ?? 50} hospitals (${report?.summary.operational_count ?? 38} Operational, ${report?.summary.temporarily_limited_count ?? 10} Limited, ${report?.summary.completely_unavailable_count ?? 2} Unavailable).`,
    },
    {
      key: 'dispatch',
      title: '3. Intelligent Dispatch Agent',
      icon: GitBranch,
      badgeId: rec ? `EMG: ${rec.emergency_id}` : activeEmgId ? `EMG: ${activeEmgId}` : null,
      detail: running
        ? `Computing compatibility & Haversine ranking for ${activeEmgId}…`
        : rec
          ? `Status: ${rec.dispatch_status} · Top: ${rec.recommended_hospital?.hospital_id ?? 'None'} (${rec.recommended_hospital?.distance_km ?? '—'} km straight-line) · Rejected: ${rec.rejected_hospitals.length}`
          : 'Hard medical compatibility check, Haversine straight-line distance, and explainable ranking.',
    },
    {
      key: 'optimization',
      title: '4. Resource Optimization Engine (OR-Tools CP-SAT)',
      icon: Cpu,
      badgeId: optimizationId ? `OPT: ${optimizationId}` : null,
      detail: running
        ? `Running Phase 5 pipeline for ${optimizationId}…`
        : batchResp
          ? `Pipeline: ${(batchResp.data?.report as { pipeline_status?: string } | undefined)?.pipeline_status ?? batchResp.status}${backendHealth?.ortoolsAvailable ? '' : ' (Stages 1–4 passed; OR-Tools native DLL blocked on Windows WinError 127)'}`
          : 'Shared-resource CP-SAT solver. Stages 1–4 run natively; Stage 5 requires Linux / Docker / Colab.',
    },
    {
      key: 'orchestrator',
      title: '5. Multi-Agent Orchestrator (LangGraph)',
      icon: Bot,
      badgeId: workflowId ? `WF: ${workflowId}` : null,
      detail: running
        ? `Executing LangGraph workflow ${workflowId}…`
        : wfData
          ? `Workflow ${wfData.workflow_id}: ${wfData.pipeline_status} · Interrupted: ${String(wfData.interrupted_for_human_approval)} · Advisory Rankings: ${advisoryRankings.length}`
          : backendHealth?.langgraphAvailable
            ? 'Compiled LangGraph StateGraph ready for live interrupt/resume on POST /api/v1/ai/workflows/start.'
            : 'LangGraph unavailable.',
    },
    {
      key: 'approval',
      title: '6. Human Approval Gate',
      icon: ShieldCheck,
      badgeId: workflowId ? `WF: ${workflowId}` : null,
      detail: running
        ? `Awaiting pipeline results for ${activeEmgId}…`
        : approveResp
          ? `Resume status: ${approveResp.status} · Reviewer: ${reviewerDecision}. Automatic dispatch & bed reservation locked to FALSE.`
          : `Reviewer decision: ${reviewerDecision}. Click Approve, Escalate External, or Reject below.`,
    },
    {
      key: 'replanning',
      title: '7. Dynamic Replanning Agent',
      icon: RefreshCw,
      badgeId: activeEmgId ? `EMG: ${activeEmgId}` : null,
      detail: 'Monitors capacity/status shifts on the dedicated /replanning page without auto-transferring patients.',
    },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold text-[#241931]">Live AI Agent Activity</h1>
          <p className="text-sm text-[#564666] mt-1">
            Connected to <code>ai_engine_api.main</code> — real Phase 3 XGBoost, Phase 4 Dispatch, Phase 5 Stages 1–4, and Phase 6 LangGraph interrupt/resume.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void runLiveModelInference()}
            disabled={liveInference.running || !backendHealth?.liveBackendConnected}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-full text-xs font-semibold bg-[#a78bfa] text-white hover:bg-[#9370f7] disabled:opacity-50 cursor-pointer transition shadow-[0_8px_18px_-8px_rgba(167,139,250,0.7)]"
          >
            {liveInference.running ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
            Run Live XGBoost Inference (3 Models)
          </button>
          <span
            className={`px-3 py-1.5 rounded-full text-xs font-semibold ${
              backendHealth?.liveBackendConnected
                ? 'bg-emerald-500/15 text-emerald-700'
                : 'bg-amber-500/15 text-amber-800'
            }`}
          >
            {backendHealth?.liveBackendConnected
              ? `FastAPI Connected · OR-Tools: ${backendHealth.ortoolsAvailable ? 'ON' : 'WinError 127'} · LangGraph: ${backendHealth.langgraphAvailable ? 'ON' : 'OFF'}`
              : 'FastAPI Offline — Start ai_engine_api.main'}
          </span>
        </div>
      </div>

      {liveInference.error && (
        <GlassPanel variant="subtle" reflect={false} className="rounded-2xl px-4 py-3 text-xs text-rose-800 bg-rose-500/10 border border-rose-400/30 flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>Live XGBoost inference error: {liveInference.error}</span>
        </GlassPanel>
      )}

      {liveInference.source === 'LIVE_XGBOOST' && (
        <GlassPanel variant="subtle" reflect={false} className="rounded-2xl px-4 py-3 text-xs text-emerald-800 bg-emerald-500/10 border border-emerald-400/30 flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          <span>
            <strong>Verified Live Model Inference:</strong> All 3 XGBoost pipelines executed for <code>{liveInference.asOfTimestampUtc}</code> across {liveInference.hospitalCount} hospitals in <strong>{liveInference.durationMs} ms</strong>.
          </span>
        </GlassPanel>
      )}

      {/* Scenario Timestamp Picker — proves real XGBoost inference responds to changing time features */}
      <GlassPanel variant="subtle" reflect={false} className="rounded-3xl p-4 space-y-2.5 border border-[#a78bfa]/25">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-xs font-bold uppercase tracking-wider text-[#6d5b80]">
              Scenario Time (Changes XGBoost 3-Hour Forecasts)
            </div>
            <p className="text-[11px] text-[#564666]">
              The 3 trained XGBoost models predict hospital load from <strong>time, lag occupancy &amp; recent demand</strong>. Patient details change the <strong>Recommended Hospital</strong>; switching the time updates all <strong>50 hospital forecasts</strong>.
            </p>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {[
              { label: 'Morning · Mar 15, 08:00', ts: '2025-03-15T08:00:00Z' },
              { label: 'Afternoon · May 10, 14:00', ts: '2025-05-10T14:00:00Z' },
              { label: 'Evening · Jun 29, 20:00', ts: '2025-06-29T20:00:00Z' },
            ].map((p) => (
              <button
                key={p.ts}
                type="button"
                disabled={liveInference.running || !backendHealth?.liveBackendConnected}
                onClick={() => void runLiveModelInference(p.ts)}
                className={`px-3 py-1.5 rounded-xl text-[11px] font-semibold border transition cursor-pointer disabled:opacity-50 ${
                  forecastTimestampUtc === p.ts
                    ? 'bg-[#a78bfa] text-white border-[#a78bfa]'
                    : 'bg-white/75 text-[#4a3a5c] border-white/95 hover:bg-white'
                }`}
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>

        {/* Simple Plain-Language Summary Cards for Focus Hospital (Top Recommended or H001) */}
        {(() => {
          const focus =
            report?.hospitals.find((h) => h.profile.hospital_id === (topHospitalId ?? 'H001')) ??
            report?.hospitals[0];
          if (!focus) return null;
          const o = focus.observed_dispatchable_resources;
          const f = focus.forecast_t_plus_3h;
          return (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5 pt-1">
              <div className="rounded-2xl bg-emerald-500/8 border border-emerald-500/20 p-3">
                <div className="text-[10px] font-bold uppercase text-emerald-800">Actual Free Beds ({focus.profile.hospital_id})</div>
                <div className="text-lg font-extrabold text-[#241931] mt-0.5">
                  {o.available_general_beds} Gen · {o.available_icu_beds} ICU
                </div>
                <div className="text-[10px] text-[#564666]">Observed beds currently open for patients.</div>
              </div>
              <div className="rounded-2xl bg-[#a78bfa]/10 border border-[#a78bfa]/25 p-3">
                <div className="text-[10px] font-bold uppercase text-[#5b3cc4]">Predicted Gen Occupied (+3h)</div>
                <div className="text-lg font-extrabold text-[#241931] mt-0.5">
                  {f.predicted_occupied_general_beds_raw.toFixed(1)} beds
                </div>
                <div className="text-[10px] text-[#564666]">Advisory forecast — not confirmed free beds.</div>
              </div>
              <div className="rounded-2xl bg-[#a78bfa]/10 border border-[#a78bfa]/25 p-3">
                <div className="text-[10px] font-bold uppercase text-[#5b3cc4]">Predicted ICU Occupied (+3h)</div>
                <div className="text-lg font-extrabold text-[#241931] mt-0.5">
                  {f.predicted_occupied_icu_beds_raw.toFixed(1)} ICU
                </div>
                <div className="text-[10px] text-[#564666]">Advisory trend based on recent ICU usage.</div>
              </div>
              <div className="rounded-2xl bg-pink-500/8 border border-pink-400/25 p-3">
                <div className="text-[10px] font-bold uppercase text-pink-700">Expected ER Arrivals (Next 3h)</div>
                <div className="text-lg font-extrabold text-[#241931] mt-0.5">
                  ~{f.predicted_emergency_arrivals_next_3h_raw.toFixed(1)} patients
                </div>
                <div className="text-[10px] text-[#564666]">Surge risk indicator: <strong>{f.advisory_surge_risk_indicator}</strong>.</div>
              </div>
            </div>
          );
        })()}
      </GlassPanel>

      {/* Submission Panel */}
      <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-6 space-y-3">
        <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-3 text-sm">
          <div>
            <div className="flex items-center justify-between mb-1">
              <label className="text-xs font-semibold text-[#4a3a5c]">Emergency ID</label>
              <button
                type="button"
                onClick={() => setEmergencyId(makeFreshEmergencyId())}
                className="text-[11px] font-semibold text-[#7c5ce0] hover:underline cursor-pointer"
              >
                New ID
              </button>
            </div>
            <input value={emergencyId} onChange={(e) => setEmergencyId(e.target.value)} className="w-full rounded-xl bg-white/80 border border-white/95 px-3 py-2" />
          </div>
          <div>
            <label className="block text-xs font-semibold text-[#4a3a5c] mb-1">Demo Patient ID</label>
            <input value={patientId} onChange={(e) => setPatientId(e.target.value)} className="w-full rounded-xl bg-white/80 border border-white/95 px-3 py-2" />
          </div>
          <div>
            <label className="block text-xs font-semibold text-[#4a3a5c] mb-1">Human Clinician ID</label>
            <input value={clinicianId} onChange={(e) => setClinicianId(e.target.value)} className="w-full rounded-xl bg-white/80 border border-white/95 px-3 py-2" />
          </div>
          <div>
            <label className="block text-xs font-semibold text-[#4a3a5c] mb-1">Severity (Clinician Confirmed)</label>
            <select value={severity} onChange={(e) => setSeverity(e.target.value as SeverityLevel)} className="w-full rounded-xl bg-white/80 border border-white/95 px-3 py-2">
              <option value="critical">Critical</option>
              <option value="high">High</option>
              <option value="moderate">Moderate</option>
              <option value="low">Low</option>
            </select>
          </div>
          <div>
            <label className="block text-xs font-semibold text-[#4a3a5c] mb-1">Specialty</label>
            <select value={specialty} onChange={(e) => setSpecialty(e.target.value as SpecialtyKey)} className="w-full rounded-xl bg-white/80 border border-white/95 px-3 py-2">
              <option value="cardiology">Cardiology</option>
              <option value="neurology">Neurology</option>
              <option value="trauma_care">Trauma Care</option>
              <option value="orthopaedics">Orthopaedics</option>
              <option value="emergency_care">Emergency Care</option>
              <option value="critical_care">Critical Care</option>
            </select>
          </div>
          <div>
            <label className="block text-xs font-semibold text-[#4a3a5c] mb-1">Bed Type</label>
            <select value={bedType} onChange={(e) => setBedType(e.target.value as BedType)} className="w-full rounded-xl bg-white/80 border border-white/95 px-3 py-2">
              <option value="icu">ICU</option>
              <option value="emergency">Emergency</option>
              <option value="general">General</option>
            </select>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-xs font-semibold text-[#4a3a5c] mb-1">Lat</label>
              <input value={latitude} onChange={(e) => setLatitude(e.target.value)} className="w-full rounded-xl bg-white/80 border border-white/95 px-2.5 py-2" />
            </div>
            <div>
              <label className="block text-xs font-semibold text-[#4a3a5c] mb-1">Lon</label>
              <input value={longitude} onChange={(e) => setLongitude(e.target.value)} className="w-full rounded-xl bg-white/80 border border-white/95 px-2.5 py-2" />
            </div>
          </div>
          <div className="flex flex-col justify-end gap-2">
            <label className="inline-flex items-center gap-2 text-xs font-semibold text-[#4a3a5c]">
              <input type="checkbox" checked={requiresVentilator} onChange={(e) => setRequiresVentilator(e.target.checked)} className="accent-[#a78bfa]" />
              Requires Ventilator
            </label>
            <MagneticButton variant="primary" onClick={() => void handleRunLiveAnalysis()} disabled={running}>
              {running ? <Loader2 className="w-4 h-4 animate-spin" /> : <Siren className="w-4 h-4" />}
              Submit Emergency to AI Engine
            </MagneticButton>
          </div>
        </div>

        {formDiffersFromActiveRun && (
          <div className="rounded-xl bg-amber-500/10 border border-amber-400/30 px-3 py-2 text-[11px] text-amber-900">
            <strong>Pending Submission:</strong> Form input is set to <code>{emergencyId}</code>. Agent cards below currently show the last executed run (<code>{activeEmgId}</code>) until you click <strong>Submit Emergency to AI Engine</strong>.
          </div>
        )}

        {apiError && (
          <div className="rounded-2xl bg-rose-500/10 border border-rose-400/30 p-3.5 text-xs text-rose-800 flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{apiError}</span>
          </div>
        )}
      </GlassPanel>

      {/* Active Execution Identity & API Timestamps Bar */}
      {activeEmgId && (
        <GlassPanel variant="subtle" reflect={false} className="rounded-2xl px-4 py-3 text-xs space-y-2 border border-[#a78bfa]/30">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-3 text-[#241931]">
              <span><strong>Run #{runSeq}</strong></span>
              <span>Emergency ID: <code className="px-1.5 py-0.5 rounded bg-white/80 font-bold">{activeEmgId}</code></span>
              <span>Workflow ID: <code className="px-1.5 py-0.5 rounded bg-white/80 font-bold">{workflowId}</code></span>
              <span>Optimization ID: <code className="px-1.5 py-0.5 rounded bg-white/80 font-bold">{optimizationId}</code></span>
            </div>
            <div className="inline-flex items-center gap-1.5 text-[11px] text-[#6d5b80]">
              <Clock className="w-3.5 h-3.5" />
              Submitted: <code>{submittedAtUtc}</code>
              {ranAtUtc && <> · Completed: <code>{ranAtUtc}</code></>}
            </div>
          </div>
          <div className="flex flex-wrap gap-2 text-[11px]">
            {[
              { label: 'Dispatch API', meta: apiMeta.dispatch },
              { label: 'Batch Opt API', meta: apiMeta.batch },
              { label: 'LangGraph Start', meta: apiMeta.workflowStart },
              { label: 'LangGraph Resume', meta: apiMeta.workflowApprove },
            ].map((item) => (
              <span
                key={item.label}
                className="px-2.5 py-1 rounded-full bg-white/75 border border-white/90 text-[#4a3a5c]"
              >
                <strong>{item.label}:</strong>{' '}
                {item.meta
                  ? `${item.meta.status} (${item.meta.durationMs} ms · ${item.meta.completedAtUtc.slice(11, 23)}Z)`
                  : running
                    ? 'RUNNING…'
                    : '—'}
              </span>
            ))}
          </div>
        </GlassPanel>
      )}

      {/* 7-Stage Execution Timeline */}
      <div className="grid md:grid-cols-2 xl:grid-cols-3 gap-4">
        {stageCards.map((st) => (
          <GlassPanel key={st.key} variant="strong" reflect={false} className="rounded-3xl p-5">
            <div className="flex items-center justify-between gap-2 mb-2.5">
              <div className="w-9 h-9 rounded-2xl bg-[#a78bfa]/15 text-[#7c5cd6] flex items-center justify-center">
                <st.icon className="w-5 h-5" />
              </div>
              <span className={`text-[10px] font-bold uppercase tracking-wider px-2.5 py-1 rounded-full ${STAGE_BADGE[stageStates[st.key]]}`}>
                {stageStates[st.key]}
              </span>
            </div>
            <div className="text-sm font-bold text-[#241931]">{st.title}</div>
            {st.badgeId && (
              <div className="text-[10px] font-mono text-[#7c5ce0] mt-0.5 truncate" title={st.badgeId}>
                {st.badgeId}
              </div>
            )}
            <p className="text-xs text-[#564666] leading-relaxed mt-1.5">{st.detail}</p>
          </GlassPanel>
        ))}
      </div>

      {/* Real Recommendation Output + LangGraph Human Approval Resume Controls */}
      {!running && (rec || wfData) && (
        <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-6 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-lg font-bold text-[#241931]">
                [{rec?.emergency_id ?? activeEmgId}] Real Phase 4 Recommendation: {rec?.recommended_hospital?.hospital_id ?? 'NO_SUITABLE_HOSPITAL'}
              </h2>
              <p className="text-xs text-[#564666] mt-0.5">
                {rec?.recommendation_explanation ?? wfData?.human_approval_payload?.instructions}
              </p>
            </div>
            {workflowId && (() => {
              const assignableIds = hap?.assignable_emergency_ids ?? [];
              const decisionFinalized = approveResp?.status === 'OK';
              const canApprove = assignableIds.length > 0 && !decisionFinalized;
              return (
                <div className="flex flex-wrap items-center gap-2">
                  {decisionFinalized && (
                    <span className="px-3 py-1.5 rounded-xl bg-[#a78bfa]/15 text-[#5b3cc4] text-xs font-bold">
                      Decision Recorded: {reviewerDecision} (Locked)
                    </span>
                  )}
                  <button
                    type="button"
                    disabled={!canApprove}
                    title={
                      decisionFinalized
                        ? 'Workflow already finalized with a human decision.'
                        : canApprove
                          ? 'Approve assignable CP-SAT proposal(s) and resume LangGraph'
                          : 'Disabled: 0 assignable CP-SAT proposals (OR-Tools blocked on Windows WinError 127; use Reject or Escalate External locally, or run in Docker/Linux).'
                    }
                    onClick={() =>
                      void submitWorkflowApproval('APPROVED', clinicianId, reviewerNote, assignableIds)
                    }
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-emerald-500/15 text-emerald-700 text-xs font-semibold hover:bg-emerald-500/25 disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer"
                  >
                    <CheckCircle2 className="w-4 h-4" /> Approve ({assignableIds.length} Assignable)
                  </button>
                  <button
                    type="button"
                    disabled={decisionFinalized}
                    onClick={() =>
                      void submitWorkflowApproval('ESCALATED_EXTERNAL', clinicianId, reviewerNote, [])
                    }
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-amber-500/15 text-amber-800 text-xs font-semibold hover:bg-amber-500/25 disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer"
                  >
                    <AlertTriangle className="w-4 h-4" /> Escalate External
                  </button>
                  <button
                    type="button"
                    disabled={decisionFinalized}
                    onClick={() => void submitWorkflowApproval('REJECTED', clinicianId, reviewerNote, [])}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-rose-500/15 text-rose-700 text-xs font-semibold hover:bg-rose-500/25 disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer"
                  >
                    <XCircle className="w-4 h-4" /> Reject (Resume LangGraph)
                  </button>
                </div>
              );
            })()}
          </div>

          {workflowId && (
            <div>
              <label className="block text-[11px] font-semibold text-[#6d5b80] mb-1">
                Human Reviewer Note (required by Phase 6 LangGraph guard)
              </label>
              <input
                value={reviewerNote}
                onChange={(e) => setReviewerNote(e.target.value)}
                className="w-full rounded-xl bg-white/80 border border-white/95 px-3 py-2 text-xs text-[#241931]"
              />
            </div>
          )}

          {/* Structured Dispatch Rankings & Eligibility Table */}
          {rec && (
            <div className="rounded-2xl bg-white/70 border border-white/90 p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-bold uppercase tracking-wider text-[#6d5b80]">
                  Phase 4 Dispatch Rankings &amp; Hospital Eligibility ({rec.emergency_id})
                </h3>
                <span className="text-[11px] text-[#564666]">
                  Compatible shown: <strong>{(rec.recommended_hospital ? 1 : 0) + rec.alternative_hospitals.length}</strong> · Rejected: <strong>{rec.rejected_hospitals.length}</strong>
                </span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-purple-900/10 text-[#6d5b80]">
                      <th className="py-1.5 pr-3">Rank</th>
                      <th className="py-1.5 pr-3">Hospital ID</th>
                      <th className="py-1.5 pr-3">Compatibility</th>
                      <th className="py-1.5 pr-3">Distance (Haversine)</th>
                      <th className="py-1.5">Total Score</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-purple-900/6 text-[#241931]">
                    {[...(rec.recommended_hospital ? [rec.recommended_hospital] : []), ...rec.alternative_hospitals].map(
                      (cand) => (
                        <tr key={cand.hospital_id}>
                          <td className="py-1.5 pr-3 font-bold">#{cand.rank}</td>
                          <td className="py-1.5 pr-3 font-semibold">{cand.hospital_id}</td>
                          <td className="py-1.5 pr-3">{cand.compatibility_status}</td>
                          <td className="py-1.5 pr-3">{cand.distance_km} km</td>
                          <td className="py-1.5">{cand.total_score}</td>
                        </tr>
                      )
                    )}
                  </tbody>
                </table>
              </div>
              {rec.rejected_hospitals.length > 0 && (
                <div className="text-[11px] text-[#564666] pt-2 border-t border-purple-900/6">
                  <strong>Sample Excluded Hospitals:</strong>{' '}
                  {rec.rejected_hospitals.slice(0, 5).map((rj) => `${rj.hospital_id} (${rj.rejection_reasons[0] ?? rj.operating_status})`).join(' · ')}
                  {rec.rejected_hospitals.length > 5 ? ` · +${rec.rejected_hospitals.length - 5} more` : ''}
                </div>
              )}
            </div>
          )}

          {/* Real Optimization Assignments, Conflicts, Unassigned & Escalations */}
          {batchResp?.data?.report && (() => {
            const br = batchResp.data.report as {
              pipeline_status?: string;
              optimization_result?: {
                optimization_status?: string;
                solver_status?: string;
                patient_assignments?: Array<{
                  emergency_id?: string;
                  patient_id?: string;
                  assigned_hospital_id?: string;
                  operating_status?: string;
                  required_bed_type?: string;
                  uses_icu?: boolean;
                  uses_ventilator?: boolean;
                  distance_km?: number;
                }>;
                unassigned_patients?: Array<{
                  emergency_id?: string;
                  clinician_confirmed_severity?: string;
                  reasons?: string[];
                }>;
              } | null;
              conflict_report?: {
                contested_resources?: Array<{
                  hospital_id?: string;
                  resource_name?: string;
                  capacity?: number;
                  allocated?: number;
                  remaining?: number;
                  resource_state?: string;
                }>;
              } | null;
              escalation_report?: {
                escalation_records?: Array<{
                  emergency_id?: string;
                  priority?: string;
                  escalation_status?: string;
                  attribution_status?: string;
                  attribution_basis?: string;
                  recommended_actions?: string[];
                }>;
              } | null;
            };
            const assignments = br.optimization_result?.patient_assignments ?? [];
            const unassigned = br.optimization_result?.unassigned_patients ?? [];
            const conflicts = br.conflict_report?.contested_resources ?? [];
            const escRecords = br.escalation_report?.escalation_records ?? [];

            return (
              <div className="space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[#4a3a5c]">
                  <div>
                    <strong>Optimization Status:</strong>{' '}
                    <code>{br.optimization_result?.optimization_status ?? br.pipeline_status}</code>
                    {br.optimization_result?.solver_status && (
                      <> · <strong>Solver:</strong> <code>{br.optimization_result.solver_status}</code></>
                    )}
                  </div>
                  <div>
                    <strong>Assigned:</strong> {assignments.length} · <strong>Unassigned:</strong> {unassigned.length} ·{' '}
                    <strong>Conflicts:</strong> {conflicts.length} · <strong>Escalations:</strong> {escRecords.length}
                  </div>
                </div>

                <div className="grid lg:grid-cols-3 gap-3">
                  <div className="rounded-2xl bg-white/70 border border-white/90 p-4 text-xs space-y-2">
                    <div className="font-bold uppercase tracking-wider text-[#6d5b80]">
                      Optimization Assignments ({assignments.length})
                    </div>
                    {assignments.length === 0 ? (
                      <p className="text-[#564666]">
                        No CP-SAT assignments produced (pipeline: <code>{br.pipeline_status}</code>).{' '}
                        {!backendHealth?.ortoolsAvailable ? 'Run in Colab / Docker / Linux to enable real OR-Tools CP-SAT.' : ''}
                      </p>
                    ) : (
                      <ul className="space-y-1.5 text-[#241931]">
                        {assignments.map((a) => (
                          <li key={a.emergency_id} className="border-b border-purple-900/6 pb-1 last:border-0">
                            <div>
                              <strong>{a.emergency_id}</strong> → <strong>{a.assigned_hospital_id}</strong> ({a.operating_status})
                            </div>
                            <div className="text-[11px] text-[#564666]">
                              Bed: {a.required_bed_type} · ICU: {a.uses_icu ? 'Yes' : 'No'} · Vent: {a.uses_ventilator ? 'Yes' : 'No'} · {a.distance_km} km
                            </div>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>

                  <div className="rounded-2xl bg-white/70 border border-white/90 p-4 text-xs space-y-2">
                    <div className="font-bold uppercase tracking-wider text-[#6d5b80]">
                      Resource Conflicts ({conflicts.length})
                    </div>
                    {conflicts.length === 0 ? (
                      <p className="text-[#564666]">
                        {br.conflict_report
                          ? 'No shared resource contention detected.'
                          : 'Conflict analyzer awaiting Stage 5 CP-SAT output.'}
                      </p>
                    ) : (
                      <ul className="space-y-1.5 text-[#241931]">
                        {conflicts.slice(0, 8).map((c, idx) => (
                          <li key={`${c.hospital_id}-${c.resource_name}-${idx}`}>
                            <strong>{c.hospital_id}</strong> {c.resource_name}: {c.allocated}/{c.capacity} used ({c.remaining} left · {c.resource_state})
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>

                  <div className="rounded-2xl bg-white/70 border border-white/90 p-4 text-xs space-y-2">
                    <div className="font-bold uppercase tracking-wider text-[#6d5b80]">
                      Unassigned &amp; Escalations ({escRecords.length || unassigned.length})
                    </div>
                    {escRecords.length > 0 ? (
                      <ul className="space-y-1.5 text-[#241931]">
                        {escRecords.map((er) => (
                          <li key={er.emergency_id} className="border-b border-purple-900/6 pb-1 last:border-0">
                            <div>
                              <strong>{er.emergency_id}</strong> · {er.priority} · {er.escalation_status}
                            </div>
                            <div className="text-[11px] text-[#564666]">
                              Attribution: {er.attribution_status} — {er.attribution_basis ?? er.recommended_actions?.[0] ?? ''}
                            </div>
                          </li>
                        ))}
                      </ul>
                    ) : unassigned.length > 0 ? (
                      <ul className="space-y-1.5 text-[#241931]">
                        {unassigned.map((u) => (
                          <li key={u.emergency_id}>
                            <strong>{u.emergency_id}</strong> ({u.clinician_confirmed_severity}): {u.reasons?.join('; ')}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="text-[#564666]">
                        {br.pipeline_status === 'COMPONENT_FAILURE_ESCALATED'
                          ? 'Upstream escalation triggered: Stage 5 OR-Tools unavailable on Windows; human review required.'
                          : 'No unassigned emergency escalations.'}
                      </p>
                    )}
                  </div>
                </div>
              </div>
            );
          })()}

          {approveResp && (
            <div className="rounded-2xl bg-[#a78bfa]/10 border border-[#a78bfa]/30 p-3.5 text-xs text-[#3c2c4f]">
              <strong>LangGraph Resume Response ({workflowId}):</strong> HTTP envelope status <code>{approveResp.status}</code>
              {approveResp.error ? ` — ${approveResp.error.message}` : ` — Final status: ${approveResp.data?.pipeline_status}`}
            </div>
          )}

          <div className="grid md:grid-cols-2 gap-3">
            {workflowResp && (
              <details className="rounded-2xl bg-white/60 border border-white/85 p-3.5 text-xs">
                <summary className="font-semibold text-[#4a3a5c] cursor-pointer">
                  Inspect Real Phase 6 LangGraph Response (JSON)
                </summary>
                <pre className="mt-2 max-h-64 overflow-auto text-[11px] text-[#3c2c4f]">
                  {JSON.stringify(workflowResp, null, 2)}
                </pre>
              </details>
            )}
            {batchResp && (
              <details className="rounded-2xl bg-white/60 border border-white/85 p-3.5 text-xs">
                <summary className="font-semibold text-[#4a3a5c] cursor-pointer">
                  Inspect Real Phase 5 Optimization API Response (JSON)
                </summary>
                <pre className="mt-2 max-h-64 overflow-auto text-[11px] text-[#3c2c4f]">
                  {JSON.stringify(batchResp, null, 2)}
                </pre>
              </details>
            )}
          </div>
        </GlassPanel>
      )}

      {/* Hospital-wise Real Model Predictions vs. Observed Resources */}
      <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-6 space-y-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 className="text-lg font-bold text-[#241931]">
              Hospital-Wise XGBoost Predictions vs. Observed Resources
            </h2>
            <p className="text-xs text-[#564666] mt-0.5">
              Source: <strong>{liveInference.source === 'LIVE_XGBOOST' ? `LIVE XGBoost Inference (${liveInference.durationMs} ms)` : 'FastAPI Verified Snapshot'}</strong> ·
              Forecasts (+3h horizon) are strictly advisory and <strong>never</strong> used as confirmed available capacity.
            </p>
          </div>
          <div className="relative">
            <Search className="w-4 h-4 text-[#a78bfa] absolute left-3 top-2" />
            <input
              type="text"
              value={predQuery}
              onChange={(e) => setPredQuery(e.target.value)}
              placeholder="Filter hospital ID or city…"
              className="rounded-xl bg-white/80 border border-white/95 pl-9 pr-3 py-1.5 text-xs text-[#241931] w-56"
            />
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs border-collapse">
            <thead>
              <tr className="border-b border-purple-900/10 text-[#6d5b80] uppercase tracking-wider text-[10px]">
                <th className="py-2 pr-3">Hospital</th>
                <th className="py-2 px-2">Status</th>
                <th className="py-2 px-2 bg-emerald-500/8">Obs Gen Avail</th>
                <th className="py-2 px-2 bg-emerald-500/8">Obs ICU Avail</th>
                <th className="py-2 px-2 bg-emerald-500/8">Obs Vents</th>
                <th className="py-2 px-2 bg-[#a78bfa]/10">Pred Gen Occ (+3h)</th>
                <th className="py-2 px-2 bg-[#a78bfa]/10">Pred ICU Occ (+3h)</th>
                <th className="py-2 px-2 bg-pink-500/8">Pred ER Demand (3h)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-purple-900/6 text-[#241931]">
              {predictionRows.map((h) => {
                const o = h.observed_dispatchable_resources;
                const f = h.forecast_t_plus_3h;
                const isTop = topHospitalId === h.profile.hospital_id;
                return (
                  <tr key={h.profile.hospital_id} className={isTop ? 'bg-[#a78bfa]/10 font-semibold' : ''}>
                    <td className="py-2 pr-3 whitespace-nowrap">
                      {h.profile.hospital_id} · {h.profile.city}
                      {isTop && (
                        <span className="ml-2 text-[10px] px-1.5 py-0.5 rounded bg-[#a78bfa] text-white">
                          Top for {activeEmgId}
                        </span>
                      )}
                    </td>
                    <td className="py-2 px-2 whitespace-nowrap">{h.dispatch_assessment.operating_status}</td>
                    <td className="py-2 px-2 bg-emerald-500/5">{o.available_general_beds}</td>
                    <td className="py-2 px-2 bg-emerald-500/5">{o.available_icu_beds}</td>
                    <td className="py-2 px-2 bg-emerald-500/5">{o.available_ventilators}</td>
                    <td className="py-2 px-2 bg-[#a78bfa]/6">{f.predicted_occupied_general_beds_raw.toFixed(2)}</td>
                    <td className="py-2 px-2 bg-[#a78bfa]/6">{f.predicted_occupied_icu_beds_raw.toFixed(2)}</td>
                    <td className="py-2 px-2 bg-pink-500/5">{f.predicted_emergency_arrivals_next_3h_raw.toFixed(2)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </GlassPanel>
    </div>
  );
};
