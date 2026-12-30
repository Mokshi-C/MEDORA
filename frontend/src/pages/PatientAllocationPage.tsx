import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowRight, CheckCircle2, ShieldCheck, Siren, XCircle, Zap } from 'lucide-react';
import { useData } from '../context/DataContext';
import { friendlyStatus } from '../lib/labels';
import type { BedType, SeverityLevel, SpecialtyKey } from '../types/mediflow';
import { GlassPanel, MagneticButton } from '../components/GlassEffects';

export const PatientAllocationPage: React.FC = () => {
  const { enqueueEmergency, enqueueBurst, queue, updateEmergencyStatus, backendHealth, authSession } = useData();
  const canDispatch = !authSession || authSession.user.role === 'ADMIN' || authSession.user.role === 'DISPATCH_OPERATOR';
  const canApprove = !authSession || authSession.user.role === 'ADMIN' || authSession.user.role === 'HOSPITAL_ADMIN';
  const navigate = useNavigate();
  const [patientId, setPatientId] = useState('P-1042');
  const [emergencyId, setEmergencyId] = useState(`EMG-${Math.floor(1000 + Math.random() * 9000)}`);
  const [clinicianId, setClinicianId] = useState('DR-ER-01');
  const [severity, setSeverity] = useState<SeverityLevel>('critical');
  const [specialty, setSpecialty] = useState<SpecialtyKey>('cardiology');
  const [bedType, setBedType] = useState<BedType>('icu');
  const [requiresIcu, setRequiresIcu] = useState(true);
  const [requiresVentilator, setRequiresVentilator] = useState(true);
  const [latitude, setLatitude] = useState('13.0827');
  const [longitude, setLongitude] = useState('80.2707');
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const res = enqueueEmergency({
      patientId,
      emergencyId,
      severity,
      specialty,
      bedType,
      requiresIcu: bedType === 'icu' ? true : requiresIcu,
      requiresVentilator,
      clinicianId,
      latitude: Number(latitude),
      longitude: Number(longitude),
    });
    if (res.ok) {
      setFeedback({
        ok: true,
        text: backendHealth?.liveBackendConnected
          ? `Request ${emergencyId} submitted. Checking suitable hospitals now.`
          : `Request ${emergencyId} saved locally. Unable to connect to the hospital service right now.`,
      });
      setEmergencyId(`EMG-${Math.floor(1000 + Math.random() * 9000)}`);
    } else {
      setFeedback({ ok: false, text: res.error ?? 'Submission rejected.' });
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold text-slate-900">Patient Intake</h1>
          <p className="text-sm text-slate-600 mt-1">
            Register an emergency patient and find the best matching hospital. Staff must confirm urgency and approve every assignment.
          </p>
        </div>
        {canDispatch && (
          <MagneticButton variant="glass" onClick={() => enqueueBurst(5)}>
            <Zap className="w-4 h-4 text-pink-500" />
            Add 5 Sample Cases
          </MagneticButton>
        )}
      </div>

      {!canDispatch && (
        <GlassPanel variant="subtle" reflect={false} className="rounded-2xl px-4 py-2.5 text-xs text-[#4a3a5c] border border-[#a78bfa]/30">
          <strong>Read-Only View:</strong> You can monitor emergency requests and the approval queue. Only Dispatch Operators and Administrators can register new emergencies.
        </GlassPanel>
      )}

      <div className="grid xl:grid-cols-12 gap-5">
        <GlassPanel variant="strong" reflect={false} className="xl:col-span-5 rounded-3xl p-6">
          <div className="flex items-center gap-2 mb-4 text-base font-bold text-slate-900">
            <Siren className="w-5 h-5 text-pink-500" />
            Register Emergency Request
          </div>

          <form onSubmit={handleSubmit} className="space-y-3.5 text-sm">
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">Patient ID</label>
                <input
                  value={patientId}
                  onChange={(e) => setPatientId(e.target.value)}
                  className="w-full rounded-xl bg-white/80 border border-white/90 px-3 py-2 focus:outline-none focus:ring-2 focus:ring-pink-400/50"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">Emergency ID</label>
                <input
                  value={emergencyId}
                  onChange={(e) => setEmergencyId(e.target.value)}
                  className="w-full rounded-xl bg-white/80 border border-white/90 px-3 py-2 focus:outline-none focus:ring-2 focus:ring-pink-400/50"
                />
              </div>
            </div>

            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">
                Confirming Staff ID
              </label>
              <input
                value={clinicianId}
                onChange={(e) => setClinicianId(e.target.value)}
                className="w-full rounded-xl bg-white/80 border border-white/90 px-3 py-2 focus:outline-none focus:ring-2 focus:ring-pink-400/50"
              />
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">Severity</label>
                <select
                  value={severity}
                  onChange={(e) => setSeverity(e.target.value as SeverityLevel)}
                  className="w-full rounded-xl bg-white/80 border border-white/90 px-3 py-2"
                >
                  <option value="critical">Critical</option>
                  <option value="high">High</option>
                  <option value="moderate">Moderate</option>
                  <option value="low">Low</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">Specialty</label>
                <select
                  value={specialty}
                  onChange={(e) => setSpecialty(e.target.value as SpecialtyKey)}
                  className="w-full rounded-xl bg-white/80 border border-white/90 px-3 py-2"
                >
                  <option value="cardiology">Cardiology</option>
                  <option value="neurology">Neurology</option>
                  <option value="trauma_care">Trauma Care</option>
                  <option value="orthopaedics">Orthopaedics</option>
                  <option value="emergency_care">Emergency Care</option>
                  <option value="critical_care">Critical Care</option>
                </select>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">Bed Type</label>
                <select
                  value={bedType}
                  onChange={(e) => {
                    const v = e.target.value as BedType;
                    setBedType(v);
                    if (v === 'icu') setRequiresIcu(true);
                  }}
                  className="w-full rounded-xl bg-white/80 border border-white/90 px-3 py-2"
                >
                  <option value="icu">ICU Bed</option>
                  <option value="emergency">Emergency Bed</option>
                  <option value="general">General Bed</option>
                </select>
              </div>
              <div className="flex flex-col justify-end gap-1.5 text-xs font-medium text-slate-700">
                <label className="inline-flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={bedType === 'icu' || requiresIcu}
                    disabled={bedType === 'icu'}
                    onChange={(e) => setRequiresIcu(e.target.checked)}
                  />
                  Requires ICU
                </label>
                <label className="inline-flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={requiresVentilator}
                    onChange={(e) => setRequiresVentilator(e.target.checked)}
                  />
                  Requires Ventilator
                </label>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">Latitude</label>
                <input
                  value={latitude}
                  onChange={(e) => setLatitude(e.target.value)}
                  className="w-full rounded-xl bg-white/80 border border-white/90 px-3 py-2"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">Longitude</label>
                <input
                  value={longitude}
                  onChange={(e) => setLongitude(e.target.value)}
                  className="w-full rounded-xl bg-white/80 border border-white/90 px-3 py-2"
                />
              </div>
            </div>

            {feedback && (
              <div
                className={`rounded-xl px-3 py-2 text-xs font-medium flex flex-wrap items-center justify-between gap-2 ${
                  feedback.ok ? 'bg-emerald-500/12 text-emerald-700' : 'bg-red-500/12 text-red-700'
                }`}
              >
                <span>{feedback.text}</span>
                {feedback.ok && (
                  <button
                    type="button"
                    onClick={() => navigate('/agents')}
                    className="inline-flex items-center gap-1 font-bold underline cursor-pointer"
                  >
                    View System Activity <ArrowRight className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>
            )}

            {canDispatch ? (
              <MagneticButton type="submit" variant="primary" className="w-full">
                Find Recommended Hospitals
              </MagneticButton>
            ) : (
              <div className="rounded-xl bg-slate-500/8 border border-slate-400/25 px-3 py-2 text-xs text-slate-600 text-center">
                Submitting requests is restricted to Dispatch Operators and Administrators.
              </div>
            )}
          </form>
        </GlassPanel>

        <GlassPanel variant="strong" reflect={false} className="xl:col-span-7 rounded-3xl p-6 flex flex-col">
          <div className="flex items-center justify-between mb-4">
            <div className="flex items-center gap-2 font-bold text-slate-900">
              <ShieldCheck className="w-5 h-5 text-emerald-600" />
              Human Approval Review Queue ({queue.length})
            </div>
          </div>

          <div className="space-y-3 max-h-[540px] overflow-y-auto pr-1">
            {queue.map((q) => (
              <div
                key={q.id}
                className="rounded-2xl bg-white/65 border border-white/85 p-4 flex flex-wrap items-center justify-between gap-3"
              >
                <div>
                  <div className="flex items-center gap-2">
                    <span className="font-bold text-slate-900 text-sm">{q.emergencyId}</span>
                    <span className="text-xs px-2 py-0.5 rounded-full bg-slate-900/6 text-slate-700 capitalize">
                      {q.severity}
                    </span>
                    <span className="text-xs text-slate-500 capitalize">
                      {q.specialty.replace('_', ' ')} · {q.bedType}
                    </span>
                  </div>
                  <div className="text-xs text-slate-600 mt-1">
                    {q.recommendedHospitalId ? (
                      <>
                        Recommended: <strong>{q.recommendedHospitalId}</strong> ({q.recommendedHospitalName}) ·{' '}
                        {q.distanceKm} km away · {q.compatibleCount} suitable
                      </>
                    ) : (
                      <span>{q.status === 'EVALUATING' ? 'Checking 50 hospitals…' : 'No matching hospital found. Please review manually.'}</span>
                    )}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">
                    Confirmed by {q.clinicianId} · Status: {friendlyStatus(q.status)}
                  </div>
                </div>

                {canApprove && q.status === 'AWAITING_HUMAN_APPROVAL' && (
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => updateEmergencyStatus(q.id, 'APPROVED')}
                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-emerald-500/15 text-emerald-700 text-xs font-semibold hover:bg-emerald-500/25 cursor-pointer"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" /> Approve
                    </button>
                    <button
                      type="button"
                      onClick={() => updateEmergencyStatus(q.id, 'REJECTED')}
                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-red-500/12 text-red-700 text-xs font-semibold hover:bg-red-500/20 cursor-pointer"
                    >
                      <XCircle className="w-3.5 h-3.5" /> Reject
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        </GlassPanel>
      </div>
    </div>
  );
};
