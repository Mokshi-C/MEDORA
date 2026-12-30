import React, { useEffect, useState } from 'react';
import { AlertTriangle, ArrowRight, CheckCircle2, Loader2, RefreshCw, ShieldCheck, X, XCircle } from 'lucide-react';
import {
  getApprovalDetail,
  getPendingApprovals,
  getWorkflowOverview,
  postApprovalAction,
  postCancelWorkflow,
  postReplanExecution,
} from '../lib/api';
import { useData } from '../context/DataContext';
import { AGENT_DISPLAY_NAMES, friendlyError, friendlyStatus } from '../lib/labels';

interface DrawerProps {
  open: boolean;
  executionId: string | null;
  reviewerId: string;
  onClose: () => void;
  onChanged?: () => void;
}

export const OrchestratorDrawer: React.FC<DrawerProps> = ({
  open,
  executionId,
  reviewerId,
  onClose,
  onChanged,
}) => {
  const { isAdminView } = useData();
  const [loading, setLoading] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [data, setData] = useState<Record<string, unknown> | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);

  const loadWorkflow = async () => {
    if (!executionId) return;
    setLoading(true);
    setErr(null);
    try {
      const fresh = await getWorkflowOverview(executionId);
      setData(fresh);
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Unable to load information.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!open || !executionId) return;
    setActionMsg(null);
    void loadWorkflow();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, executionId]);

  if (!open) return null;

  const transitions = (data?.transitions as Array<Record<string, unknown>> | undefined) ?? [];
  const statuses = (data?.agent_statuses as Record<string, string> | undefined) ?? {};
  const decisions = (data?.decision_history as Array<Record<string, unknown>> | undefined) ?? [];

  const handleCancel = async () => {
    if (!executionId || cancelling) return;
    setCancelling(true);
    setErr(null);
    setActionMsg(null);
    try {
      const res = await postCancelWorkflow(executionId, reviewerId || 'DR-SUP-01', 'Cancelled from Coordination Process drawer.');
      if (res.status === 200) {
        setActionMsg('Request cancelled.');
        await loadWorkflow();
        onChanged?.();
      } else {
        setErr(isAdminView ? String(res.data.message ?? 'Cancel failed.') : friendlyError(String(res.data.message ?? ''), 'Unable to cancel right now.'));
      }
    } catch (e) {
      setErr(isAdminView ? (e instanceof Error ? e.message : 'Cancel failed.') : 'Unable to cancel right now.');
    } finally {
      setCancelling(false);
    }
  };

  return (
    <div className="fixed inset-0 z-[70] flex justify-end bg-purple-950/25 backdrop-blur-[2px]" onClick={onClose}>
      <div className="w-full max-w-2xl h-full overflow-y-auto glass-panel glass-panel-strong border-l border-white/90 p-6 space-y-5 shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start justify-between gap-3 border-b border-purple-900/10 pb-4">
          <div>
            <h2 className="text-xl font-bold text-[#241931]">Coordination Process</h2>
            <p className="text-xs text-[#564666]">
              {isAdminView ? 'Multi-Agent Orchestrator (LangGraph) — persisted execution state & handoffs' : 'See each step for this emergency request.'}
            </p>
          </div>
          <div className="flex items-center gap-2">
            {executionId && (
              <button
                type="button"
                disabled={loading}
                onClick={() => void loadWorkflow()}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-white/75 hover:bg-white text-xs font-semibold text-[#4a3a5c] disabled:opacity-50 cursor-pointer"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh Status
              </button>
            )}
            <button type="button" onClick={onClose} className="p-2 rounded-xl bg-white/75 hover:bg-white cursor-pointer" aria-label="Close">
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>

        {loading && <div className="text-sm text-[#5b3cc4] flex items-center gap-2"><Loader2 className="w-4 h-4 animate-spin" /> Loading request…</div>}
        {err && <div className="rounded-xl bg-rose-500/10 text-rose-800 p-3 text-xs">{isAdminView ? err : friendlyError(err)}</div>}
        {!executionId && !loading && <div className="text-xs text-[#6d5b80]">No request started yet. Submit an emergency and start coordination first.</div>}

        {data && (
          <>
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-xs">
              <div className="rounded-2xl bg-white/70 border border-white/90 p-3">
                <div className="text-[10px] font-bold uppercase text-[#7a688d]">{isAdminView ? 'Execution ID' : 'Reference Number'}</div>
                <div className="font-mono font-semibold truncate">{String(data.execution_id)}</div>
              </div>
              <div className="rounded-2xl bg-white/70 border border-white/90 p-3">
                <div className="text-[10px] font-bold uppercase text-[#7a688d]">Emergency ID</div>
                <div className="font-mono font-semibold truncate">{String(data.emergency_id)}</div>
              </div>
              <div className="rounded-2xl bg-white/70 border border-white/90 p-3">
                <div className="text-[10px] font-bold uppercase text-[#7a688d]">Request Status</div>
                <div className="font-bold text-[#5b3cc4]">{friendlyStatus(String(data.status))}</div>
              </div>
              <div className="rounded-2xl bg-white/70 border border-white/90 p-3">
                <div className="text-[10px] font-bold uppercase text-[#7a688d]">Recommended Hospital</div>
                <div className="font-bold text-[#241931]">{String(data.assigned_hospital_id ?? data.recommended_hospital_id ?? 'None')}</div>
              </div>
              <div className="rounded-2xl bg-white/70 border border-white/90 p-3">
                <div className="text-[10px] font-bold uppercase text-[#7a688d]">Started</div>
                <div className="font-medium text-[#4a3a5c]">{data.created_at_utc ? `${String(data.created_at_utc).slice(11, 19)} UTC` : '—'}</div>
              </div>
              <div className="rounded-2xl bg-white/70 border border-white/90 p-3">
                <div className="text-[10px] font-bold uppercase text-[#7a688d]">{isAdminView ? 'Solver / Duration' : 'Last Update'}</div>
                <div className="font-medium text-[#4a3a5c]">
                  {isAdminView
                    ? `${String(data.solver_status ?? '—')} · ${data.total_duration_ms ? `${String(data.total_duration_ms)} ms` : '—'}`
                    : data.updated_at_utc ? `${String(data.updated_at_utc).slice(11, 19)} UTC` : '—'}
                </div>
              </div>
            </div>
            {Array.isArray(data.excluded_hospital_ids) && (data.excluded_hospital_ids as string[]).length > 0 && (
              <div className="rounded-xl bg-amber-500/10 border border-amber-400/25 px-3 py-2 text-xs text-amber-900">
                Excluded hospitals: <strong>{(data.excluded_hospital_ids as string[]).join(', ')}</strong>
              </div>
            )}

            <div className="space-y-2">
              <h3 className="text-xs font-bold uppercase tracking-wider text-[#6d5b80]">Steps</h3>
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs">
                {Object.entries(statuses).map(([k, v]) => (
                  <div key={k} className="rounded-xl bg-white/70 border border-white/90 px-3 py-2 flex justify-between items-center gap-2">
                    <span className="truncate">{AGENT_DISPLAY_NAMES[k]?.staff ?? k.replace(/_/g, ' ')}</span>
                    <span className="text-[10px] font-bold text-[#5b3cc4] shrink-0">{friendlyStatus(v)}</span>
                  </div>
                ))}
              </div>
            </div>

            <div className="space-y-2">
              <h3 className="text-xs font-bold uppercase tracking-wider text-[#6d5b80]">Updates ({transitions.length})</h3>
              {transitions.length === 0 ? (
                <p className="text-xs text-[#6d5b80]">No updates recorded yet.</p>
              ) : (
                <div className="space-y-1.5 text-xs">
                  {transitions.map((t, idx) => (
                    <div key={idx} className="rounded-xl bg-white/70 border border-white/90 px-3 py-2 space-y-0.5">
                      <div className="flex items-center gap-1.5 font-semibold text-[#241931]">
                        <span>{AGENT_DISPLAY_NAMES[String(t.source_agent)]?.staff ?? String(t.source_agent).replace(/_/g, ' ')}</span>
                        <ArrowRight className="w-3 h-3 text-[#a78bfa]" />
                        <span>{AGENT_DISPLAY_NAMES[String(t.destination_agent)]?.staff ?? String(t.destination_agent).replace(/_/g, ' ')}</span>
                      </div>
                      <div className="text-[11px] text-[#564666]">{String(t.data_transferred)}</div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {Boolean(data.can_cancel) && (
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  disabled={cancelling}
                  onClick={() => void handleCancel()}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-rose-500/15 text-rose-700 text-xs font-semibold hover:bg-rose-500/25 disabled:opacity-50 cursor-pointer"
                >
                  {cancelling && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                  Cancel Request
                </button>
                {actionMsg && <span className="text-xs text-[#4a3a5c]">{actionMsg}</span>}
              </div>
            )}

            {decisions.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-xs font-bold uppercase tracking-wider text-[#6d5b80]">Decision History</h3>
                {decisions.map((d, i) => (
                  <div key={i} className="rounded-xl bg-white/70 border border-white/90 p-3 text-xs">
                    <strong>{friendlyStatus(String(d.decision))}</strong> by {String(d.reviewer_id)} · {String(d.decided_at_utc).slice(11, 19)} UTC
                    <div className="text-[#564666]">{String(d.reason)}</div>
                  </div>
                ))}
              </div>
            )}

            {isAdminView && (
              <details className="rounded-2xl bg-white/60 border border-white/85 p-3 text-xs">
                <summary className="font-semibold text-[#4a3a5c] cursor-pointer">Technical Details (JSON)</summary>
                <pre className="mt-2 max-h-60 overflow-auto text-[11px]">{JSON.stringify(data, null, 2)}</pre>
              </details>
            )}
          </>
        )}
      </div>
    </div>
  );
};

export const HumanApprovalDrawer: React.FC<DrawerProps> = ({
  open,
  executionId,
  reviewerId,
  onClose,
  onChanged,
}) => {
  const { isAdminView } = useData();
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState<string | null>(null);
  const [pending, setPending] = useState<Array<Record<string, unknown>>>([]);
  const [selectedId, setSelectedId] = useState<string | null>(executionId);
  const [detail, setDetail] = useState<Record<string, unknown> | null>(null);
  const [reason, setReason] = useState('');
  const [authority, setAuthority] = useState('Regional Medical Control');
  const [reviewer, setReviewer] = useState(reviewerId || 'DR-SUP-01');
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const loadAll = async (targetId: string | null) => {
    setLoading(true);
    setErr(null);
    try {
      const p = await getPendingApprovals();
      setPending(p.items ?? []);
      const pick = targetId ?? (p.items?.[0]?.execution_id as string | undefined) ?? null;
      setSelectedId(pick);
      if (pick) {
        const d = await getApprovalDetail(pick);
        setDetail(d);
      } else {
        setDetail(null);
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to load approvals');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    setMsg(null);
    void loadAll(executionId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, executionId]);

  if (!open) return null;

  const submit = async (action: 'approve' | 'reject' | 'escalate') => {
    if (!selectedId || submitting) return;
    setSubmitting(action);
    setErr(null);
    setMsg(null);
    try {
      const res = await postApprovalAction(selectedId, action, {
        reviewer_id: reviewer,
        reason,
        authority: action === 'escalate' ? authority : undefined,
        approved_emergency_ids: (detail?.assignable_emergency_ids as string[] | undefined) ?? [],
      });
      if (res.status >= 400) {
        setErr(isAdminView ? String(res.data.message ?? `Action failed (HTTP ${res.status})`) : friendlyError(String(res.data.message ?? '')));
      } else {
        const d = res.data.decision as Record<string, unknown> | undefined;
        const alt = d?.next_alternative_hospital as Record<string, unknown> | null | undefined;
        setMsg(
          `Saved: ${friendlyStatus(String(d?.decision))}.` +
            (alt ? ` Next option: ${String(alt.hospital_id)} (${String(alt.distance_km)} km).` : '')
        );
        await loadAll(selectedId);
        onChanged?.();
      }
    } catch (e) {
      setErr(isAdminView ? (e instanceof Error ? e.message : 'Request failed.') : friendlyError(e instanceof Error ? e.message : null));
    } finally {
      setSubmitting(null);
    }
  };

  const handleRequestAlternative = async () => {
    if (!selectedId || submitting) return;
    const cleanReason = reason.trim() || 'Staff requested another hospital option.';
    setSubmitting('replan');
    setErr(null);
    setMsg(null);
    try {
      if (detail && String(detail.approval_status) === 'pending') {
        const rj = await postApprovalAction(selectedId, 'reject', {
          reviewer_id: reviewer,
          reason: cleanReason,
          approved_emergency_ids: [],
        });
        if (rj.status >= 400 && rj.status !== 409) {
          setErr(isAdminView ? String(rj.data.message ?? `Reject failed (HTTP ${rj.status})`) : friendlyError(String(rj.data.message ?? '')));
          return;
        }
      }
      const topRec = detail?.recommended_hospital as Record<string, unknown> | null | undefined;
      const rp = await postReplanExecution(selectedId, {
        excluded_hospital_id: topRec ? String(topRec.hospital_id) : undefined,
        reason: cleanReason,
        trigger_type: 'OPERATIONAL_STATUS_CHANGED',
        reviewer_id: reviewer,
      });
      if (rp.status >= 400) {
        setErr(isAdminView ? String(rp.data.message ?? `Replan failed (HTTP ${rp.status})`) : friendlyError(String(rp.data.message ?? '')));
        return;
      }
      const newExec = rp.data.new_execution as Record<string, unknown> | null | undefined;
      const newHid = rp.data.new_assigned_hospital_id as string | null | undefined;
      if (newExec?.execution_id && newHid) {
        setMsg(`New hospital found: ${newHid} (replaced ${String(rp.data.previous_hospital_id ?? 'previous')}). Please review and approve.`);
        await loadAll(String(newExec.execution_id));
      } else {
        setMsg('No suitable alternative hospital found with available beds and staff.');
        await loadAll(selectedId);
      }
      onChanged?.();
    } catch (e) {
      setErr(isAdminView ? (e instanceof Error ? e.message : 'Replan failed.') : 'Unable to find another hospital right now.');
    } finally {
      setSubmitting(null);
    }
  };

  const comparison = (detail?.hospital_comparison as Array<Record<string, unknown>> | undefined) ?? [];
  const history = (detail?.decision_history as Array<Record<string, unknown>> | undefined) ?? [];
  const ml = detail?.ml_predictions_focus_hospital as Record<string, unknown> | null | undefined;
  const finalized = detail ? String(detail.approval_status) !== 'pending' : false;

  return (
    <div className="fixed inset-0 z-[70] flex justify-end bg-purple-950/25 backdrop-blur-[2px]" onClick={onClose}>
      <div className="w-full max-w-2xl h-full overflow-y-auto glass-panel glass-panel-strong border-l border-white/90 p-6 space-y-5 shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start justify-between gap-3 border-b border-purple-900/10 pb-4">
          <div>
            <h2 className="text-xl font-bold text-[#241931] inline-flex items-center gap-2">
              <ShieldCheck className="w-5 h-5 text-[#a78bfa]" /> Approval Required
            </h2>
            <p className="text-xs text-[#564666]">Review pending cases, compare hospitals, and approve, reject, or escalate externally.</p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={loading || Boolean(submitting)}
              onClick={() => void loadAll(selectedId)}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-white/75 hover:bg-white text-xs font-semibold text-[#4a3a5c] disabled:opacity-50 cursor-pointer"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
            </button>
            <button type="button" onClick={onClose} className="p-2 rounded-xl bg-white/75 hover:bg-white cursor-pointer" aria-label="Close">
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>

        {loading && <div className="text-sm text-[#5b3cc4] flex items-center gap-2"><Loader2 className="w-4 h-4 animate-spin" /> Loading approval queue…</div>}
        {err && <div className="rounded-xl bg-rose-500/10 border border-rose-400/30 text-rose-800 p-3 text-xs">{err}</div>}
        {msg && <div className="rounded-xl bg-emerald-500/12 border border-emerald-500/25 text-emerald-800 p-3 text-xs">{msg}</div>}

        {/* Pending Queue */}
        <div className="space-y-1.5">
          <div className="text-xs font-bold uppercase tracking-wider text-[#6d5b80]">Waiting for Approval ({pending.length})</div>
          {pending.length === 0 ? (
            <p className="text-xs text-[#6d5b80]">No pending cases right now.</p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {pending.map((p) => {
                const eid = String(p.execution_id);
                return (
                  <button
                    key={eid}
                    type="button"
                    onClick={() => void loadAll(eid)}
                    className={`px-3 py-1.5 rounded-xl text-xs font-semibold border cursor-pointer ${
                      selectedId === eid ? 'bg-[#a78bfa] text-white border-[#a78bfa]' : 'bg-white/75 text-[#4a3a5c] border-white/95'
                    }`}
                  >
                    {String(p.emergency_id)} → {String(p.recommended_hospital_id ?? 'None')}
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {detail && (
          <>
            <div className="rounded-2xl bg-white/72 border border-white/90 p-4 text-xs space-y-1">
              <div className="font-bold text-[#241931]">
                {String(detail.emergency_id)} · Status: <span className="text-[#5b3cc4]">{friendlyStatus(String(detail.approval_status))}</span>
              </div>
              {ml && (
                <div>
                  Hospital <strong>{String(ml.hospital_id)}</strong>: Free Gen <strong>{String(ml.observed_available_general_beds)}</strong> / ICU <strong>{String(ml.observed_available_icu_beds)}</strong> · Expected (+3h): Gen <strong>{String(ml.predicted_occupied_general_beds_plus_3h)}</strong>, ICU <strong>{String(ml.predicted_occupied_icu_beds_plus_3h)}</strong>, Patients <strong>{String(ml.predicted_emergency_arrivals_next_3h)}</strong>
                </div>
              )}
              <div className="text-[#564666]">{String(detail.recommendation_explanation ?? '')}</div>
            </div>

            {comparison.length > 0 && (
              <div className="rounded-2xl bg-white/72 border border-white/90 p-4 overflow-x-auto">
                <div className="text-xs font-bold uppercase tracking-wider text-[#6d5b80] mb-2">Hospital Comparison</div>
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-purple-900/10 text-[#6d5b80]">
                      <th className="py-1 pr-2">Rank</th>
                      <th className="py-1 pr-2">Hospital</th>
                      <th className="py-1 pr-2">Distance</th>
                      <th className="py-1 pr-2">Match</th>
                      <th className="py-1">Score</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-purple-900/6">
                    {comparison.map((h) => (
                      <tr key={String(h.hospital_id)}>
                        <td className="py-1.5 pr-2 font-bold">#{String(h.rank)}</td>
                        <td className="py-1.5 pr-2 font-semibold">{String(h.hospital_id)}</td>
                        <td className="py-1.5 pr-2">{String(h.distance_km)} km</td>
                        <td className="py-1.5 pr-2">{friendlyStatus(String(h.compatibility_status))}</td>
                        <td className="py-1.5">{String(h.total_score)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            <div className="rounded-2xl bg-white/72 border border-white/90 p-4 space-y-3 text-xs">
              <div className="grid sm:grid-cols-2 gap-2">
                <div>
                  <label className="block font-semibold text-[#4a3a5c] mb-1">Human Reviewer ID</label>
                  <input value={reviewer} onChange={(e) => setReviewer(e.target.value)} className="w-full rounded-xl bg-white border border-purple-900/10 px-3 py-1.5" />
                </div>
                <div>
                  <label className="block font-semibold text-[#4a3a5c] mb-1">Authority (for Escalate External)</label>
                  <input value={authority} onChange={(e) => setAuthority(e.target.value)} className="w-full rounded-xl bg-white border border-purple-900/10 px-3 py-1.5" />
                </div>
              </div>
              <div>
                <label className="block font-semibold text-[#4a3a5c] mb-1">Decision Reason (required for Reject / Escalate)</label>
                <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Enter clinical or operational reason…" className="w-full rounded-xl bg-white border border-purple-900/10 px-3 py-1.5" />
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={finalized || !detail.can_approve || Boolean(submitting)}
                  onClick={() => void submit('approve')}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-emerald-500/15 text-emerald-700 font-semibold disabled:opacity-45 cursor-pointer"
                >
                  {submitting === 'approve' ? <Loader2 className="w-4 h-4 animate-spin" /> : <CheckCircle2 className="w-4 h-4" />}
                  Approve
                </button>
                <button
                  type="button"
                  disabled={finalized || Boolean(submitting)}
                  onClick={() => void submit('reject')}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-rose-500/15 text-rose-700 font-semibold disabled:opacity-45 cursor-pointer"
                >
                  {submitting === 'reject' ? <Loader2 className="w-4 h-4 animate-spin" /> : <XCircle className="w-4 h-4" />}
                  Reject
                </button>
                <button
                  type="button"
                  disabled={Boolean(submitting)}
                  onClick={() => void handleRequestAlternative()}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#a78bfa]/20 text-[#5b3cc4] font-semibold disabled:opacity-45 cursor-pointer"
                >
                  {submitting === 'replan' ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />}
                  Request Another Hospital
                </button>
                <button
                  type="button"
                  disabled={finalized || Boolean(submitting)}
                  onClick={() => void submit('escalate')}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-amber-500/15 text-amber-800 font-semibold disabled:opacity-45 cursor-pointer"
                >
                  {submitting === 'escalate' ? <Loader2 className="w-4 h-4 animate-spin" /> : <AlertTriangle className="w-4 h-4" />}
                  Escalate External
                </button>
              </div>
            </div>

            {history.length > 0 && (
              <div className="space-y-1.5 text-xs">
                <div className="font-bold uppercase tracking-wider text-[#6d5b80]">Decision History</div>
                {history.map((h, i) => (
                  <div key={i} className="rounded-xl bg-white/70 border border-white/90 px-3 py-2">
                    <strong>{friendlyStatus(String(h.decision))}</strong> by {String(h.reviewer_id)} — {String(h.reason)} ({String(h.decided_at_utc).slice(11, 19)} UTC)
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
};
