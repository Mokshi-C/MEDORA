import React, { useMemo, useState } from 'react';
import { Filter, RotateCcw, Search, Users, X } from 'lucide-react';
import { useData } from '../context/DataContext';
import type { HospitalIntelligenceRecord, OperatingStatus } from '../types/mediflow';
import { GlassPanel, StatusIndicator, TiltGlassCard } from '../components/GlassEffects';

type SpecialistFilter = 'ALL' | 'cardiology' | 'neurology' | 'trauma_care' | 'orthopaedics';

export const HospitalNetworkPage: React.FC = () => {
  const { report } = useData();
  const [query, setQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState<'ALL' | OperatingStatus>('ALL');
  const [cityFilter, setCityFilter] = useState<string>('ALL');
  const [minGenBeds, setMinGenBeds] = useState<number>(0);
  const [minIcuBeds, setMinIcuBeds] = useState<number>(0);
  const [specialistFilter, setSpecialistFilter] = useState<SpecialistFilter>('ALL');
  const [requireVentilator, setRequireVentilator] = useState<boolean>(false);
  const [selected, setSelected] = useState<HospitalIntelligenceRecord | null>(null);

  const cities = useMemo(() => {
    const set = new Set<string>();
    (report?.hospitals ?? []).forEach((h) => {
      if (h.profile.city) set.add(h.profile.city);
    });
    return Array.from(set).sort();
  }, [report]);

  const kpiSummary = useMemo(() => {
    const s = report?.summary;
    const hospitals = report?.hospitals ?? [];
    return {
      total: s?.total_hospitals ?? hospitals.length,
      operational:
        s?.operational_count ??
        hospitals.filter((h) => h.dispatch_assessment.operating_status === 'Operational').length,
      limited:
        s?.temporarily_limited_count ??
        hospitals.filter((h) => h.dispatch_assessment.operating_status === 'Temporarily Limited').length,
      unavailable:
        s?.completely_unavailable_count ??
        hospitals.filter((h) => h.dispatch_assessment.operating_status === 'Completely Unavailable').length,
      eligible:
        s?.eligible_count ??
        hospitals.filter((h) => h.dispatch_assessment.dispatch_eligible).length,
      restricted:
        s?.eligible_restricted_count ??
        hospitals.filter(
          (h) =>
            h.dispatch_assessment.dispatch_eligible &&
            h.dispatch_assessment.dispatch_capacity_factor < 1
        ).length,
    };
  }, [report]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (report?.hospitals ?? []).filter((h) => {
      const o = h.observed_dispatchable_resources;
      if (statusFilter !== 'ALL' && h.dispatch_assessment.operating_status !== statusFilter) {
        return false;
      }
      if (cityFilter !== 'ALL' && h.profile.city !== cityFilter) {
        return false;
      }
      if (minGenBeds > 0 && o.available_general_beds < minGenBeds) {
        return false;
      }
      if (minIcuBeds > 0 && o.available_icu_beds < minIcuBeds) {
        return false;
      }
      if (requireVentilator && o.available_ventilators <= 0) {
        return false;
      }
      if (specialistFilter !== 'ALL') {
        const spMap: Record<Exclude<SpecialistFilter, 'ALL'>, { offered: boolean; onDuty: number }> = {
          cardiology: {
            offered: h.profile.specialties.offers_cardiology,
            onDuty: o.cardiologists_on_duty,
          },
          neurology: {
            offered: h.profile.specialties.offers_neurology,
            onDuty: o.neurologists_on_duty,
          },
          trauma_care: {
            offered: h.profile.specialties.offers_trauma_care,
            onDuty: o.trauma_specialists_on_duty,
          },
          orthopaedics: {
            offered: h.profile.specialties.offers_orthopaedics,
            onDuty: o.orthopaedic_specialists_on_duty,
          },
        };
        const sp = spMap[specialistFilter];
        if (!sp.offered || sp.onDuty <= 0) return false;
      }
      if (!q) return true;
      return (
        h.profile.hospital_id.toLowerCase().includes(q) ||
        h.profile.hospital_name.toLowerCase().includes(q) ||
        h.profile.city.toLowerCase().includes(q)
      );
    });
  }, [report, query, statusFilter, cityFilter, minGenBeds, minIcuBeds, specialistFilter, requireVentilator]);

  const hasActiveFilters =
    query.trim() !== '' ||
    statusFilter !== 'ALL' ||
    cityFilter !== 'ALL' ||
    minGenBeds > 0 ||
    minIcuBeds > 0 ||
    specialistFilter !== 'ALL' ||
    requireVentilator;

  const resetFilters = () => {
    setQuery('');
    setStatusFilter('ALL');
    setCityFilter('ALL');
    setMinGenBeds(0);
    setMinIcuBeds(0);
    setSpecialistFilter('ALL');
    setRequireVentilator(false);
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold text-[#241931]">Hospital Network</h1>
          <p className="text-sm text-[#564666] mt-1">
            All {kpiSummary.total} hospitals: current patient load (occupied) and observed available beds separated from +3h forecasts.
          </p>
        </div>

        <div className="flex flex-wrap gap-2 items-center">
          {(['ALL', 'Operational', 'Temporarily Limited', 'Completely Unavailable'] as const).map(
            (st) => (
              <button
                key={st}
                type="button"
                onClick={() => setStatusFilter(st)}
                className={`px-3.5 py-2 rounded-2xl text-xs font-semibold border transition cursor-pointer ${
                  statusFilter === st
                    ? 'bg-[#a78bfa] text-white border-[#a78bfa] shadow-[0_8px_18px_-8px_rgba(167,139,250,0.7)]'
                    : 'bg-white/65 text-[#4a3a5c] border-white/90 hover:bg-white'
                }`}
              >
                {st === 'ALL' ? 'All' : st}
              </button>
            )
          )}
        </div>
      </div>

      {/* Summary KPI Strip */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
        {[
          { label: 'Total', value: kpiSummary.total, accent: 'text-[#241931]' },
          { label: 'Operational', value: kpiSummary.operational, accent: 'text-emerald-700' },
          { label: 'Temporarily Limited', value: kpiSummary.limited, accent: 'text-amber-700' },
          { label: 'Unavailable', value: kpiSummary.unavailable, accent: 'text-rose-700' },
          { label: 'Eligible', value: kpiSummary.eligible, accent: 'text-[#7c5ce0]' },
          { label: 'Restricted', value: kpiSummary.restricted, accent: 'text-pink-700' },
        ].map((kpi) => (
          <GlassPanel
            key={kpi.label}
            variant="subtle"
            reflect={false}
            className="rounded-2xl px-4 py-3 text-center"
          >
            <div className={`text-2xl font-extrabold ${kpi.accent}`}>{kpi.value}</div>
            <div className="text-[11px] font-semibold text-[#6d5b80] mt-0.5">{kpi.label}</div>
          </GlassPanel>
        ))}
      </div>

      {/* Full Filter Bar */}
      <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-4">
        <div className="flex items-center justify-between gap-2 mb-3">
          <div className="inline-flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-[#6d5b80]">
            <Filter className="w-3.5 h-3.5 text-[#a78bfa]" />
            Filter Hospitals ({filtered.length} of {kpiSummary.total} shown)
          </div>
          {hasActiveFilters && (
            <button
              type="button"
              onClick={resetFilters}
              className="inline-flex items-center gap-1.5 text-xs font-semibold text-[#7c5ce0] hover:text-[#5b3cc4] cursor-pointer"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              Reset filters
            </button>
          )}
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3 items-end">
          <div className="lg:col-span-2">
            <label className="block text-[11px] font-semibold text-[#6d5b80] mb-1">Search</label>
            <div className="relative">
              <Search className="w-4 h-4 text-[#a78bfa] absolute left-3 top-2.5" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search ID, name, or city…"
                className="w-full rounded-2xl bg-white/80 border border-white/95 pl-9 pr-3 py-2 text-sm text-[#241931] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/40"
              />
            </div>
          </div>

          <div>
            <label className="block text-[11px] font-semibold text-[#6d5b80] mb-1">Location / City</label>
            <select
              value={cityFilter}
              onChange={(e) => setCityFilter(e.target.value)}
              className="w-full rounded-2xl bg-white/80 border border-white/95 px-3 py-2 text-sm text-[#241931] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/40"
            >
              <option value="ALL">All cities</option>
              {cities.map((c) => (
                <option key={c} value={c}>{c}</option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[11px] font-semibold text-[#6d5b80] mb-1">Required Specialist</label>
            <select
              value={specialistFilter}
              onChange={(e) => setSpecialistFilter(e.target.value as SpecialistFilter)}
              className="w-full rounded-2xl bg-white/80 border border-white/95 px-3 py-2 text-sm text-[#241931] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/40"
            >
              <option value="ALL">Any specialist</option>
              <option value="cardiology">Cardiology on duty</option>
              <option value="neurology">Neurology on duty</option>
              <option value="trauma_care">Trauma care on duty</option>
              <option value="orthopaedics">Orthopaedics on duty</option>
            </select>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-[11px] font-semibold text-[#6d5b80] mb-1">Min Gen</label>
              <input
                type="number"
                min={0}
                value={minGenBeds}
                onChange={(e) => setMinGenBeds(Math.max(0, Number(e.target.value) || 0))}
                className="w-full rounded-2xl bg-white/80 border border-white/95 px-2.5 py-2 text-sm text-[#241931] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/40"
              />
            </div>
            <div>
              <label className="block text-[11px] font-semibold text-[#6d5b80] mb-1">Min ICU</label>
              <input
                type="number"
                min={0}
                value={minIcuBeds}
                onChange={(e) => setMinIcuBeds(Math.max(0, Number(e.target.value) || 0))}
                className="w-full rounded-2xl bg-white/80 border border-white/95 px-2.5 py-2 text-sm text-[#241931] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/40"
              />
            </div>
          </div>

          <label className="inline-flex items-center gap-2.5 rounded-2xl bg-white/75 border border-white/95 px-3 py-2 text-xs font-semibold text-[#4a3a5c] cursor-pointer select-none h-[38px]">
            <input
              type="checkbox"
              checked={requireVentilator}
              onChange={(e) => setRequireVentilator(e.target.checked)}
              className="accent-[#a78bfa] w-4 h-4 rounded"
            />
            Ventilator available
          </label>
        </div>
      </GlassPanel>

      {filtered.length === 0 ? (
        <GlassPanel variant="subtle" reflect={false} className="rounded-3xl p-8 text-center">
          <p className="text-sm font-semibold text-[#241931]">No hospitals match the active filters.</p>
          <p className="text-xs text-[#6d5b80] mt-1">Try lowering the minimum bed counts or clearing specialist/equipment requirements.</p>
        </GlassPanel>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {filtered.map((h) => {
            const o = h.observed_dispatchable_resources;
            const occTotal =
              o.current_occupied_general_beds +
              o.current_occupied_icu_beds +
              o.current_emergency_ward_occupancy;
            const totalCap = Math.max(1, h.profile.total_bed_capacity);
            const occPct = Math.min(100, Math.round((occTotal / totalCap) * 100));

            return (
              <TiltGlassCard
                key={h.profile.hospital_id}
                maxTilt={5}
                className="rounded-3xl p-5 cursor-pointer"
                onClick={() => setSelected(h)}
              >
                <div className="flex items-start justify-between gap-2 mb-3">
                  <div className="min-w-0">
                    <div className="text-xs font-bold text-pink-600">{h.profile.hospital_id}</div>
                    <h3 className="text-base font-bold text-[#241931] truncate">{h.profile.hospital_name}</h3>
                    <div className="text-xs text-[#7a688d]">
                      {h.profile.city}, {h.profile.state} · {h.profile.hospital_type}
                    </div>
                  </div>
                </div>

                {/* Occupied Patient Load Bar */}
                <div className="rounded-2xl bg-gradient-to-r from-pink-500/8 to-purple-500/8 border border-white/80 px-3 py-2.5 mb-3">
                  <div className="flex items-center justify-between text-xs mb-1.5">
                    <span className="inline-flex items-center gap-1.5 font-semibold text-purple-800">
                      <Users className="w-3.5 h-3.5 text-pink-500" />
                      Current Patients: {occTotal}
                    </span>
                    <span className="text-[11px] font-medium text-[#6d5b80]">
                      {occPct}% of {h.profile.total_bed_capacity} cap
                    </span>
                  </div>
                  <div className="h-1.5 rounded-full bg-white/80 overflow-hidden">
                    <div
                      className="h-full rounded-full bg-[#a78bfa]"
                      style={{ width: `${occPct}%` }}
                    />
                  </div>
                  <div className="mt-1.5 flex justify-between text-[10px] text-[#6d5b80]">
                    <span>Gen Occ: <strong>{o.current_occupied_general_beds}</strong></span>
                    <span>ICU Occ: <strong>{o.current_occupied_icu_beds}</strong></span>
                    <span>ER Ward: <strong>{o.current_emergency_ward_occupancy}</strong></span>
                  </div>
                </div>

                {/* Available Beds (Observed) */}
                <div className="grid grid-cols-3 gap-2 my-2 text-center">
                  <div className="rounded-xl bg-white/70 border border-white/85 py-2">
                    <div className="text-lg font-extrabold text-[#241931]">{o.available_icu_beds}</div>
                    <div className="text-[10px] text-[#7a688d] uppercase">ICU Avail</div>
                  </div>
                  <div className="rounded-xl bg-white/70 border border-white/85 py-2">
                    <div className="text-lg font-extrabold text-[#241931]">{o.available_general_beds}</div>
                    <div className="text-[10px] text-[#7a688d] uppercase">Gen Avail</div>
                  </div>
                  <div className="rounded-xl bg-white/70 border border-white/85 py-2">
                    <div className="text-lg font-extrabold text-[#241931]">{o.available_ventilators}</div>
                    <div className="text-[10px] text-[#7a688d] uppercase">Vents</div>
                  </div>
                </div>

                <div className="flex items-center justify-between text-xs text-[#6d5b80] pt-2 border-t border-purple-900/6">
                  <span>Cap factor: {Math.round(h.dispatch_assessment.dispatch_capacity_factor * 100)}%</span>
                  <span>+3h Surge: {h.forecast_t_plus_3h.advisory_surge_risk_indicator}</span>
                </div>
              </TiltGlassCard>
            );
          })}
        </div>
      )}

      {/* Detail Modal */}
      {selected && (() => {
        const o = selected.observed_dispatchable_resources;
        const occTotal =
          o.current_occupied_general_beds +
          o.current_occupied_icu_beds +
          o.current_emergency_ward_occupancy;

        return (
          <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-purple-950/25 backdrop-blur-sm">
            <GlassPanel variant="strong" reflect={false} className="w-full max-w-3xl rounded-3xl p-6 sm:p-8 max-h-[90vh] overflow-y-auto">
              <div className="flex items-start justify-between gap-4 mb-5">
                <div>
                  <div className="text-xs font-bold text-pink-600">{selected.profile.hospital_id}</div>
                  <h2 className="text-2xl font-bold text-[#241931]">{selected.profile.hospital_name}</h2>
                  <p className="text-sm text-[#6d5b80]">
                    {selected.profile.address} · {selected.profile.hospital_contact}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setSelected(null)}
                  className="p-2 rounded-xl bg-white/75 hover:bg-white cursor-pointer"
                  aria-label="Close"
                >
                  <X className="w-5 h-5" />
                </button>
              </div>

              <div className="mb-4 flex flex-wrap items-center gap-2">
                <StatusIndicator status={selected.dispatch_assessment.operating_status} size="md" />
                <span className="text-xs px-3 py-1 rounded-full bg-white/75 border border-white/90 font-medium text-[#4a3a5c]">
                  Coords: {selected.profile.latitude.toFixed(4)}, {selected.profile.longitude.toFixed(4)}
                </span>
              </div>

              <div className="grid sm:grid-cols-3 gap-4">
                <div className="rounded-2xl bg-gradient-to-br from-pink-500/10 to-purple-500/10 border border-pink-400/25 p-4">
                  <h3 className="text-xs font-bold uppercase tracking-wider text-pink-700 mb-3">
                    Current Patients (Occupied)
                  </h3>
                  <ul className="space-y-1.5 text-sm text-[#241931]">
                    <li>Total Patients: <strong>{occTotal}</strong></li>
                    <li>General Ward: <strong>{o.current_occupied_general_beds}</strong></li>
                    <li>ICU Patients: <strong>{o.current_occupied_icu_beds}</strong></li>
                    <li>Emergency Ward: <strong>{o.current_emergency_ward_occupancy}</strong></li>
                    <li>Total Bed Cap: <strong>{selected.profile.total_bed_capacity}</strong></li>
                  </ul>
                </div>

                <div className="rounded-2xl bg-emerald-500/8 border border-emerald-500/20 p-4">
                  <h3 className="text-xs font-bold uppercase tracking-wider text-emerald-800 mb-3">
                    Available Beds (Observed)
                  </h3>
                  <ul className="space-y-1.5 text-sm text-[#241931]">
                    <li>General beds: <strong>{o.available_general_beds}</strong></li>
                    <li>ICU beds: <strong>{o.available_icu_beds}</strong></li>
                    <li>Emergency beds: <strong>{o.available_emergency_beds}</strong></li>
                    <li>Ventilators: <strong>{o.available_ventilators}</strong></li>
                    <li>Cardiologists: <strong>{o.cardiologists_on_duty}</strong></li>
                    <li>Neurologists: <strong>{o.neurologists_on_duty}</strong></li>
                    <li>Trauma: <strong>{o.trauma_specialists_on_duty}</strong></li>
                    <li>Orthopaedics: <strong>{o.orthopaedic_specialists_on_duty}</strong></li>
                  </ul>
                </div>

                <div className="rounded-2xl bg-purple-500/10 border border-purple-500/20 p-4">
                  <h3 className="text-xs font-bold uppercase tracking-wider text-purple-800 mb-3">
                    +3h ML Forecast (Advisory)
                  </h3>
                  <ul className="space-y-1.5 text-sm text-[#241931]">
                    <li>Pred. Gen Occ: <strong>{selected.forecast_t_plus_3h.predicted_occupied_general_beds_rounded}</strong></li>
                    <li>Pred. ICU Occ: <strong>{selected.forecast_t_plus_3h.predicted_occupied_icu_beds_rounded}</strong></li>
                    <li>Pred. Arrivals (3h): <strong>{selected.forecast_t_plus_3h.predicted_emergency_arrivals_next_3h_rounded}</strong></li>
                    <li>Surge risk: <strong>{selected.forecast_t_plus_3h.advisory_surge_risk_indicator}</strong></li>
                  </ul>
                  <p className="text-[11px] text-purple-700 mt-3">
                    Never treated as confirmed available capacity.
                  </p>
                </div>
              </div>
            </GlassPanel>
          </div>
        );
      })()}
    </div>
  );
};
