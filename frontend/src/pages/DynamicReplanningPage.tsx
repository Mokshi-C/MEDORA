import React, { useState } from 'react';
import { AlertTriangle, Loader2, RefreshCw, ShieldCheck } from 'lucide-react';
import { useData } from '../context/DataContext';
import { postDynamicReplanning, type APIEnvelope } from '../lib/api';
import { GlassPanel, MagneticButton } from '../components/GlassEffects';

export const DynamicReplanningPage: React.FC = () => {
  const { report, backendHealth } = useData();
  const hospitals = report?.hospitals ?? [];
  const [targetHid, setTargetHid] = useState('H002');
  const [scenario, setScenario] = useState<'CLOSE' | 'LOSE_ICU' | 'LOSE_VENT' | 'INCREASE_ICU'>('CLOSE');
  const [running, setRunning] = useState(false);
  const [response, setResponse] = useState<APIEnvelope<{ result: Record<string, unknown> }> | null>(null);
  const [errMsg, setErrMsg] = useState<string | null>(null);

  const handleEvaluate = async () => {
    if (!report) return;
    setRunning(true);
    setErrMsg(null);
    setResponse(null);
    try {
      const updated = JSON.parse(JSON.stringify(report));
      for (const h of updated.hospitals) {
        if (h.profile.hospital_id === targetHid) {
          if (scenario === 'CLOSE') {
            h.dispatch_assessment.operating_status = 'Completely Unavailable';
            h.dispatch_assessment.dispatch_eligible = false;
            h.dispatch_assessment.dispatch_status = 'EXCLUDED_UNAVAILABLE';
            h.dispatch_assessment.dispatch_capacity_factor = 0;
            h.dispatch_assessment.exclusion_reasons = ['SIMULATED_CLOSURE_EVENT'];
            for (const k of [
              'available_general_beds', 'available_icu_beds', 'available_emergency_beds',
              'available_ventilators', 'cardiologists_on_duty', 'neurologists_on_duty',
              'orthopaedic_specialists_on_duty', 'trauma_specialists_on_duty',
              'emergency_doctors_on_duty', 'nurses_on_duty', 'emergency_teams_available',
            ]) {
              h.observed_dispatchable_resources[k] = 0;
            }
          } else if (scenario === 'LOSE_ICU') {
            h.observed_dispatchable_resources.available_icu_beds = 0;
          } else if (scenario === 'LOSE_VENT') {
            h.observed_dispatchable_resources.available_ventilators = 0;
          } else if (scenario === 'INCREASE_ICU') {
            h.observed_dispatchable_resources.available_icu_beds =
              Number(h.observed_dispatchable_resources.available_icu_beds || 0) + 5;
          }
        }
      }

      // Recompute summary counts and ID lists to satisfy HospitalIntelligenceReport invariants.
      if (updated.summary) {
        const opIds: string[] = [];
        const limIds: string[] = [];
        const unavailIds: string[] = [];
        const eligIds: string[] = [];
        const restrIds: string[] = [];
        const exclIds: string[] = [];
        for (const h of updated.hospitals) {
          const hid = String(h.profile.hospital_id);
          const status = h.dispatch_assessment.operating_status;
          if (status === 'Operational') opIds.push(hid);
          else if (status === 'Temporarily Limited') limIds.push(hid);
          else unavailIds.push(hid);

          if (h.dispatch_assessment.dispatch_eligible) {
            eligIds.push(hid);
            if (Number(h.dispatch_assessment.dispatch_capacity_factor) < 1) {
              restrIds.push(hid);
            }
          } else {
            exclIds.push(hid);
          }
        }
        updated.summary.total_hospitals = updated.hospitals.length;
        updated.summary.operational_count = opIds.length;
        updated.summary.temporarily_limited_count = limIds.length;
        updated.summary.completely_unavailable_count = unavailIds.length;
        updated.summary.eligible_count = eligIds.length;
        updated.summary.eligible_restricted_count = restrIds.length;
        updated.summary.excluded_count = exclIds.length;
        updated.summary.eligible_hospital_ids = eligIds;
        updated.summary.restricted_eligible_hospital_ids = restrIds;
        updated.summary.excluded_hospital_ids = exclIds;
        updated.summary.unavailable_hospital_ids = unavailIds;
      }

      const sampleReq = {
        patient_id: 'DEMO-RP-01',
        emergency_id: 'EMG-RP-01',
        latitude: 13.0827,
        longitude: 80.2707,
        emergency_category: 'cardiac',
        clinician_confirmed_severity: 'critical',
        severity_source: 'clinician_confirmed',
        confirmed_by_clinician_id: 'DR-CARD-01',
        required_specialty: 'cardiology',
        requires_icu: true,
        requires_ventilator: true,
        required_bed_type: 'icu',
        request_timestamp_utc: report.as_of_timestamp_utc,
      };

      const res = await postDynamicReplanning({
        previous_optimization_id: 'OPT-RP-BASE',
        previous_workflow_id: 'WF-RP-BASE',
        replan_version: 2,
        previous_report: report,
        updated_report: updated,
        previous_requests: [sampleReq],
        current_requests: [sampleReq],
        reference_timestamp_utc: report.as_of_timestamp_utc,
        max_report_age_minutes: 0,
        max_resource_staleness_minutes: 0,
      });
      setResponse(res);
    } catch (err) {
      setErrMsg(
        err instanceof Error
          ? `Replanning API call failed: ${err.message}. Ensure ai_engine_api.main is running.`
          : 'Backend unreachable.'
      );
    } finally {
      setRunning(false);
    }
  };

  const resultObj = response?.data?.result as
    | {
        status?: string;
        reassessment?: { reason_codes?: string[]; invalidated_emergency_ids?: string[] };
        change_report?: { human_readable_summary?: string };
        warnings?: string[];
        requires_human_approval?: boolean;
      }
    | undefined;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl sm:text-3xl font-bold text-[#241931]">Dynamic Replanning Monitor</h1>
        <p className="text-sm text-[#564666] mt-1">
          Calls real Phase 7 <code>POST /api/v1/ai/replanning/evaluate</code>. Never automatically transfers patients, reserves beds, or cancels hospital acceptance.
        </p>
      </div>

      <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-6 space-y-4">
        <div className="grid sm:grid-cols-3 gap-3 text-sm items-end">
          <div>
            <label className="block text-xs font-semibold text-[#4a3a5c] mb-1">Target Hospital</label>
            <select
              value={targetHid}
              onChange={(e) => setTargetHid(e.target.value)}
              className="w-full rounded-xl bg-white/80 border border-white/95 px-3 py-2"
            >
              {hospitals.map((h) => (
                <option key={h.profile.hospital_id} value={h.profile.hospital_id}>
                  {h.profile.hospital_id} — {h.profile.hospital_name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-xs font-semibold text-[#4a3a5c] mb-1">Resource Change Event</label>
            <select
              value={scenario}
              onChange={(e) => setScenario(e.target.value as typeof scenario)}
              className="w-full rounded-xl bg-white/80 border border-white/95 px-3 py-2"
            >
              <option value="CLOSE">Hospital Becomes Completely Unavailable</option>
              <option value="LOSE_ICU">ICU Beds Drop to 0</option>
              <option value="LOSE_VENT">Ventilators Drop to 0</option>
              <option value="INCREASE_ICU">ICU Capacity Increases (+5)</option>
            </select>
          </div>
          <MagneticButton variant="primary" onClick={() => void handleEvaluate()} disabled={running || !report}>
            {running ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />}
            Evaluate Replanning
          </MagneticButton>
        </div>

        <div className="text-xs text-[#6d5b80]">
          Backend Status:{' '}
          <strong>
            {backendHealth?.liveBackendConnected
              ? `Connected (OR-Tools: ${backendHealth.ortoolsAvailable ? 'Available' : 'Blocked on Windows'})`
              : 'Disconnected — start ai_engine_api.main'}
          </strong>
        </div>

        {errMsg && (
          <div className="rounded-2xl bg-rose-500/10 border border-rose-400/30 p-3.5 text-xs text-rose-800 flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{errMsg}</span>
          </div>
        )}
      </GlassPanel>

      {resultObj && (
        <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-6 space-y-4">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <h2 className="text-lg font-bold text-[#241931]">Replanning Status: {resultObj.status}</h2>
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-emerald-500/12 text-emerald-700 text-xs font-semibold">
              <ShieldCheck className="w-4 h-4" />
              Human Approval Required: {String(resultObj.requires_human_approval ?? true)}
            </span>
          </div>
          {resultObj.reassessment?.reason_codes && (
            <div className="flex flex-wrap gap-2">
              {resultObj.reassessment.reason_codes.map((c) => (
                <span key={c} className="px-2.5 py-1 rounded-full bg-purple-500/12 text-purple-800 text-xs font-semibold">
                  {c}
                </span>
              ))}
            </div>
          )}
          {resultObj.change_report?.human_readable_summary && (
            <p className="text-sm text-[#3c2c4f]">{resultObj.change_report.human_readable_summary}</p>
          )}
          <details className="rounded-2xl bg-white/60 border border-white/85 p-3.5 text-xs">
            <summary className="font-semibold text-[#4a3a5c] cursor-pointer">
              Inspect Raw Phase 7 ReplanningResponse (JSON)
            </summary>
            <pre className="mt-2 max-h-72 overflow-auto text-[11px] text-[#3c2c4f]">
              {JSON.stringify(response, null, 2)}
            </pre>
          </details>
        </GlassPanel>
      )}
    </div>
  );
};
