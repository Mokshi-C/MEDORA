import React from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Activity,
  AlertCircle,
  BedDouble,
  CheckCircle2,
  HeartPulse,
  ShieldCheck,
  Siren,
  Users,
  Wind,
  Zap,
} from 'lucide-react';
import { useData } from '../context/DataContext';
import { friendlyStatus } from '../lib/labels';
import { GlassPanel, MagneticButton, TiltGlassCard } from '../components/GlassEffects';

export const CommandCentrePage: React.FC = () => {
  const { report, dashboardSummary, queue, activeRequests, enqueueBurst, updateEmergencyStatus, clearCompletedQueue, authSession } = useData();
  const navigate = useNavigate();
  const userRole = authSession?.user.role ?? null;
  const userHospitalCode = authSession?.user.hospital_code ?? null;
  const isViewer = userRole === 'VIEWER';
  const isAdmin = userRole === 'ADMIN';
  const isHospitalAdmin = userRole === 'HOSPITAL_ADMIN';
  const canDispatch = !userRole || userRole === 'ADMIN' || userRole === 'DISPATCH_OPERATOR';

  const hospitals = report?.hospitals ?? [];
  const totals = hospitals.reduce(
    (acc, h) => {
      const o = h.observed_dispatchable_resources;
      acc.genAvail += o.available_general_beds;
      acc.icuAvail += o.available_icu_beds;
      acc.ventAvail += o.available_ventilators;
      acc.occGen += o.current_occupied_general_beds;
      acc.occIcu += o.current_occupied_icu_beds;
      acc.occEr += o.current_emergency_ward_occupancy;
      return acc;
    },
    { genAvail: 0, icuAvail: 0, ventAvail: 0, occGen: 0, occIcu: 0, occEr: 0 }
  );
  const totalOccupiedPatients = totals.occGen + totals.occIcu + totals.occEr;

  const pendingCount = dashboardSummary
    ? dashboardSummary.emergencies.pending_approvals
    : queue.filter((q) => q.status === 'AWAITING_HUMAN_APPROVAL').length;
  const escalatedCount = queue.filter((q) => q.status === 'ESCALATED').length;
  const criticalCount = dashboardSummary
    ? dashboardSummary.emergencies.critical
    : queue.filter((q) => q.severity === 'critical').length;
  const totalRegistered = dashboardSummary ? dashboardSummary.emergencies.total : queue.length;

  return (
    <div className="space-y-6">
      {/* Header row */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold text-[#241931]">Emergency Command Centre</h1>
          <p className="text-sm text-[#564666] mt-1">
            Live bed overview across {report?.summary.total_hospitals ?? 50} hospitals. Staff must approve every patient assignment.
          </p>
        </div>
        <div className="flex flex-wrap gap-2.5">
          {isAdmin && (
            <MagneticButton variant="glass" onClick={() => navigate('/admin/users')}>
              <Users className="w-4 h-4 text-[#7c5cd6]" />
              Manage Users
            </MagneticButton>
          )}
          {isHospitalAdmin && (
            <MagneticButton variant="glass" onClick={() => navigate('/hospitals')}>
              <BedDouble className="w-4 h-4 text-pink-600" />
              {userHospitalCode ? `Update ${userHospitalCode}` : 'My Hospital Beds'}
            </MagneticButton>
          )}
          {canDispatch && (
            <>
              <MagneticButton variant="glass" onClick={() => enqueueBurst(8)}>
                <Zap className="w-4 h-4 text-pink-500" />
                Add 8 Sample Cases
              </MagneticButton>
              <MagneticButton variant="primary" onClick={() => navigate('/allocation')}>
                <Siren className="w-4 h-4" />
                New Emergency Request
              </MagneticButton>
            </>
          )}
          {isViewer && (
            <MagneticButton variant="glass" onClick={() => navigate('/hospitals')}>
              <BedDouble className="w-4 h-4 text-[#7c5cd6]" />
              View Hospitals
            </MagneticButton>
          )}
        </div>
      </div>

      {isViewer && (
        <GlassPanel variant="subtle" reflect={false} className="rounded-2xl px-4 py-3 text-xs text-[#4a3a5c] border border-[#a78bfa]/30 flex flex-wrap items-center justify-between gap-2">
          <span>
            <strong>Read-Only Viewer Access:</strong> You can view live bed counts, hospitals, maps, and forecasts. Ask an administrator to assign an operational role for intake or approvals.
          </span>
        </GlassPanel>
      )}
      {isHospitalAdmin && userHospitalCode && (
        <GlassPanel variant="subtle" reflect={false} className="rounded-2xl px-4 py-3 text-xs text-[#4a3a5c] border border-pink-400/25 flex flex-wrap items-center justify-between gap-2">
          <span>
            <strong>Assigned Hospital: {userHospitalCode}</strong> — You can manage bed availability and respond to requests assigned to your hospital.
          </span>
        </GlassPanel>
      )}

      {/* KPI Glass Grid — includes Total Current Patients (Occupied) + Available Beds */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-5 gap-4">
        {[
          {
            label: 'Total Current Patients',
            value: totalOccupiedPatients.toLocaleString(),
            sub: `Gen ${totals.occGen.toLocaleString()} · ICU ${totals.occIcu.toLocaleString()} · ER ${totals.occEr.toLocaleString()}`,
            icon: Users,
            tone: 'from-pink-400/25 to-purple-400/18 text-pink-600',
            float: 'slow' as const,
          },
          {
            label: 'Available ICU Beds',
            value: (dashboardSummary?.hospitals.available_icu_beds ?? totals.icuAvail).toLocaleString(),
            sub: 'Currently open',
            icon: HeartPulse,
            tone: 'from-purple-400/22 to-fuchsia-300/18 text-purple-600',
            float: 'mid' as const,
          },
          {
            label: 'Available General Beds',
            value: (dashboardSummary?.hospitals.available_general_beds ?? totals.genAvail).toLocaleString(),
            sub: 'Currently open',
            icon: BedDouble,
            tone: 'from-emerald-400/20 to-teal-300/15 text-emerald-600',
            float: 'alt' as const,
          },
          {
            label: 'Available Ventilators',
            value: (dashboardSummary?.hospitals.available_ventilators ?? totals.ventAvail).toLocaleString(),
            sub: 'Currently ready',
            icon: Wind,
            tone: 'from-violet-400/22 to-pink-300/18 text-violet-600',
            float: 'slow' as const,
          },
          {
            label: 'Waiting for Approval',
            value: String(pendingCount),
            sub: `${totalRegistered} saved · ${criticalCount} critical · ${escalatedCount || activeRequests} active`,
            icon: ShieldCheck,
            tone: 'from-amber-400/22 to-rose-300/18 text-amber-600',
            float: 'none' as const,
          },
        ].map((card) => (
          <TiltGlassCard key={card.label} variant="strong" float={card.float} maxTilt={6} className="rounded-3xl p-5">
            <div className="flex items-start justify-between">
              <div className={`w-11 h-11 rounded-2xl bg-gradient-to-br ${card.tone} flex items-center justify-center`}>
                <card.icon className="w-5 h-5" />
              </div>
              <span className="text-[10px] font-semibold uppercase tracking-wider px-2 py-0.5 rounded-full bg-white/75 text-purple-700/75">
                Demo Data
              </span>
            </div>
            <div className="mt-4 text-2xl xl:text-3xl font-extrabold text-[#241931]">{card.value}</div>
            <div className="text-sm font-semibold text-[#3c2c4f] mt-0.5">{card.label}</div>
            <div className="text-[11px] text-[#7c6a8f] mt-1">{card.sub}</div>
          </TiltGlassCard>
        ))}
      </div>

      {/* Main Split: Concurrent Emergency Queue + Network Status Snapshot */}
      <div className="grid xl:grid-cols-12 gap-5">
        <GlassPanel variant="strong" reflect={false} className="xl:col-span-8 rounded-3xl p-5 sm:p-6">
          <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
            <div>
              <h2 className="text-lg font-bold text-[#241931]">Emergency Requests</h2>
              <p className="text-xs text-[#6d5b80]">
                Review recommended hospitals and approve or reject each case.
              </p>
            </div>
            <button
              type="button"
              onClick={clearCompletedQueue}
              className="text-xs font-semibold text-purple-700 hover:text-pink-600 px-3 py-1.5 rounded-xl bg-white/70 border border-white/90 cursor-pointer transition"
            >
              Clear Resolved
            </button>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="text-[11px] uppercase tracking-wider text-[#7a688d] border-b border-purple-900/10">
                  <th className="py-2.5 pr-3">Emergency</th>
                  <th className="py-2.5 pr-3">Urgency</th>
                  <th className="py-2.5 pr-3">Department</th>
                  <th className="py-2.5 pr-3">Recommended Hospital</th>
                  <th className="py-2.5 pr-3">Status</th>
                  <th className="py-2.5 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-purple-900/6 text-sm">
                {queue.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-10 text-center text-[#7a688d] text-sm">
                      No emergency requests yet. Submit a new request or add sample cases above.
                    </td>
                  </tr>
                ) : (
                  queue.slice(0, 12).map((item) => (
                    <tr key={item.id} className="hover:bg-pink-50/50 transition">
                      <td className="py-3 pr-3 font-semibold text-[#241931] whitespace-nowrap">
                        {item.emergencyId}
                        <div className="text-[11px] font-normal text-[#7a688d]">{item.patientId}</div>
                      </td>
                      <td className="py-3 pr-3 capitalize">
                        <span
                          className={`text-xs font-semibold px-2.5 py-0.5 rounded-full ${
                            item.severity === 'critical'
                              ? 'bg-rose-500/14 text-rose-700'
                              : item.severity === 'high'
                                ? 'bg-amber-500/14 text-amber-700'
                                : 'bg-purple-500/12 text-purple-700'
                          }`}
                        >
                          {item.severity}
                        </span>
                      </td>
                      <td className="py-3 pr-3 text-[#564666] capitalize whitespace-nowrap">
                        {item.specialty.replace('_', ' ')}
                      </td>
                      <td className="py-3 pr-3 text-[#3c2c4f]">
                        {item.recommendedHospitalId ? (
                          <div>
                            <span className="font-semibold">{item.recommendedHospitalId}</span>{' '}
                            <span className="text-xs text-[#7a688d]">({item.distanceKm} km)</span>
                            <div className="text-[11px] text-[#7a688d] truncate max-w-[180px]">
                              {item.compatibleCount} suitable
                            </div>
                          </div>
                        ) : item.status === 'EVALUATING' ? (
                          <span className="text-xs text-pink-600">Checking hospitals…</span>
                        ) : (
                          <span className="text-xs text-rose-600">No matching hospital</span>
                        )}
                      </td>
                      <td className="py-3 pr-3 whitespace-nowrap">
                        <span className="text-xs font-medium text-[#4a3a5c]">
                          {friendlyStatus(item.status)}
                        </span>
                      </td>
                      <td className="py-3 text-right whitespace-nowrap">
                        {item.status === 'AWAITING_HUMAN_APPROVAL' ? (
                          <div className="inline-flex gap-1.5">
                            <button
                              type="button"
                              onClick={() => updateEmergencyStatus(item.id, 'APPROVED')}
                              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-xl bg-emerald-500/15 text-emerald-700 text-xs font-semibold hover:bg-emerald-500/25 cursor-pointer"
                            >
                              <CheckCircle2 className="w-3.5 h-3.5" /> Approve
                            </button>
                            <button
                              type="button"
                              onClick={() => updateEmergencyStatus(item.id, 'REJECTED')}
                              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-xl bg-rose-500/12 text-rose-700 text-xs font-semibold hover:bg-rose-500/20 cursor-pointer"
                            >
                              <AlertCircle className="w-3.5 h-3.5" /> Reject
                            </button>
                          </div>
                        ) : (
                          <span className="text-xs text-purple-300">—</span>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </GlassPanel>

        <GlassPanel variant="strong" reflect={false} className="xl:col-span-4 rounded-3xl p-5 sm:p-6 flex flex-col">
          <div className="flex items-center gap-2 mb-4">
            <Activity className="w-5 h-5 text-pink-500" />
            <h2 className="text-lg font-bold text-[#241931]">Hospital Load Snapshot</h2>
          </div>

          <div className="space-y-3 flex-1 overflow-y-auto max-h-[380px] pr-1">
            {hospitals.slice(0, 10).map((h) => {
              const o = h.observed_dispatchable_resources;
              const occTotal =
                o.current_occupied_general_beds +
                o.current_occupied_icu_beds +
                o.current_emergency_ward_occupancy;
              return (
                <div
                  key={h.profile.hospital_id}
                  className="rounded-2xl bg-white/65 border border-white/85 p-3.5 flex items-center justify-between gap-2"
                >
                  <div className="min-w-0">
                    <div className="text-sm font-semibold text-[#241931] truncate">
                      {h.profile.hospital_id} · {h.profile.hospital_name}
                    </div>
                    <div className="text-xs text-[#6d5b80] mt-0.5">
                      <span className="font-semibold text-pink-600">{occTotal} patients</span> · Avail ICU{' '}
                      {o.available_icu_beds} · Gen {o.available_general_beds}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          <button
            type="button"
            onClick={() => navigate('/hospitals')}
            className="mt-4 w-full py-2.5 rounded-2xl bg-gradient-to-r from-pink-500/12 to-purple-500/12 hover:from-pink-500/20 hover:to-purple-500/20 text-sm font-semibold text-purple-700 border border-white/90 cursor-pointer transition"
          >
            View All {hospitals.length} Hospitals
          </button>
        </GlassPanel>
      </div>
    </div>
  );
};
