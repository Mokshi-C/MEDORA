import React, { useMemo, useState } from 'react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { AlertTriangle, CheckCircle2, Info } from 'lucide-react';
import { useData } from '../context/DataContext';
import { GlassPanel, TiltGlassCard } from '../components/GlassEffects';

export const ResourceAnalyticsPage: React.FC = () => {
  const { report, mlValidation, benchmarks } = useData();
  const [hospitalSlice, setHospitalSlice] = useState<'FIRST_15' | 'ALL_50'>('FIRST_15');

  const forecastData = useMemo(() => {
    const list = report?.hospitals ?? [];
    const subset = hospitalSlice === 'FIRST_15' ? list.slice(0, 15) : list;
    return subset.map((h) => ({
      id: h.profile.hospital_id,
      obsGenAvail: h.observed_dispatchable_resources.available_general_beds,
      predGenOcc: h.forecast_t_plus_3h.predicted_occupied_general_beds_rounded,
      obsICUAvail: h.observed_dispatchable_resources.available_icu_beds,
      predICUOcc: h.forecast_t_plus_3h.predicted_occupied_icu_beds_rounded,
      predArrivals: h.forecast_t_plus_3h.predicted_emergency_arrivals_next_3h_rounded,
    }));
  }, [report, hospitalSlice]);

  const mlChartData = useMemo(() => {
    if (!mlValidation) return [];
    return Object.entries(mlValidation.targets).map(([k, v]) => ({
      target: k.replace('_', ' '),
      modelMAE: Number(v.model_metrics.mae.toFixed(3)),
      baseMAE: Number(v.baseline_metrics.mae.toFixed(3)),
      modelRMSE: Number(v.model_metrics.rmse.toFixed(3)),
      baseRMSE: Number(v.baseline_metrics.rmse.toFixed(3)),
    }));
  }, [mlValidation]);

  const scaleData = useMemo(() => {
    return (benchmarks?.workloads ?? []).map((w) => ({
      emergencies: `${w.emergency_count}`,
      batchBuildMs: w.dispatch_batch_build_ms,
      constraintMs: w.constraint_build_ms,
      memMB: w.peak_python_memory_mb,
    }));
  }, [benchmarks]);

  const targetMeta: Array<{
    key: 'general_beds' | 'icu_beds' | 'emergency_demand';
    label: string;
    modelFile: string;
  }> = [
    {
      key: 'general_beds',
      label: 'General Bed Occupancy (+3h)',
      modelFile: 'general_beds_xgboost_pipeline.joblib',
    },
    {
      key: 'icu_beds',
      label: 'ICU Bed Occupancy (+3h)',
      modelFile: 'icu_beds_xgboost_pipeline.joblib',
    },
    {
      key: 'emergency_demand',
      label: 'Emergency Demand Arrivals (next 3h)',
      modelFile: 'emergency_demand_xgboost_pipeline.joblib',
    },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold text-[#241931]">ML Model & Resource Analytics</h1>
          <p className="text-sm text-[#564666] mt-1">
            Real Phase 3 XGBoost forecasts (+3h), Phase 8 synthetic validation metrics (MAE / RMSE / R²), and pre-solver scaling benchmarks.
          </p>
        </div>

        <div className="flex gap-2">
          {([
            { id: 'FIRST_15', label: 'First 15 Hospitals' },
            { id: 'ALL_50', label: 'All 50 Hospitals' },
          ] as const).map((opt) => (
            <button
              key={opt.id}
              type="button"
              onClick={() => setHospitalSlice(opt.id)}
              className={`px-3.5 py-2 rounded-2xl text-xs font-semibold border transition cursor-pointer ${
                hospitalSlice === opt.id
                  ? 'bg-[#a78bfa] text-white border-[#a78bfa] shadow-[0_8px_18px_-8px_rgba(167,139,250,0.7)]'
                  : 'bg-white/65 text-[#4a3a5c] border-white/90 hover:bg-white'
              }`}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>

      {/* Advisory Provenance Banner */}
      <GlassPanel variant="subtle" reflect={false} className="rounded-2xl px-4 py-3 flex items-start gap-3 border border-amber-400/35 bg-amber-500/5">
        <AlertTriangle className="w-4 h-4 text-amber-600 mt-0.5 shrink-0" />
        <p className="text-xs text-[#4a3a5c] leading-relaxed">
          <strong>Synthetic Demonstration Metrics Only:</strong> All ML predictions are advisory forecasts (+3h horizon) generated from the trained XGBoost pipelines on synthetic hospital datasets. Predicted occupancy and demand are <strong>never</strong> treated as confirmed available capacity in dispatch or optimization decisions.
        </p>
      </GlassPanel>

      {/* ML KPI Summary Cards */}
      {mlValidation && (
        <div className="grid sm:grid-cols-3 gap-4">
          {targetMeta.map(({ key, label, modelFile }) => {
            const t = mlValidation.targets[key];
            return (
              <TiltGlassCard key={key} maxTilt={5} className="rounded-3xl p-5">
                <div className="text-xs font-bold uppercase tracking-wider text-pink-600">
                  {label}
                </div>
                <div className="text-[11px] font-mono text-[#7a688d] mt-1 truncate" title={modelFile}>
                  {modelFile}
                </div>
                <div className="text-3xl font-extrabold text-[#241931] mt-2">
                  R² {t.model_metrics.r2.toFixed(4)}
                </div>
                <div className="text-xs text-[#564666] mt-2 space-y-0.5">
                  <div>
                    MAE: <strong>{t.model_metrics.mae.toFixed(3)}</strong> (base {t.baseline_metrics.mae.toFixed(3)})
                  </div>
                  <div>
                    RMSE: <strong>{t.model_metrics.rmse.toFixed(3)}</strong> (base {t.baseline_metrics.rmse.toFixed(3)})
                  </div>
                  <div className={t.beats_baseline_mae ? 'text-emerald-700 font-semibold' : 'text-amber-700 font-medium'}>
                    {t.beats_baseline_mae
                      ? `Beats baseline MAE (+${t.mae_improvement_pct.toFixed(2)}%) & RMSE`
                      : `Beats baseline RMSE (persistence edges MAE by ${t.mae_improvement_pct.toFixed(2)}%)`}
                  </div>
                </div>
              </TiltGlassCard>
            );
          })}
        </div>
      )}

      {/* Hospital-wise Prediction Charts */}
      <div className="grid xl:grid-cols-2 gap-5">
        <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-5 sm:p-6">
          <h2 className="text-base font-bold text-[#241931] mb-1">
            General Bed Prediction — Forecast Occupied (+3h) vs. Observed Avail
          </h2>
          <p className="text-xs text-[#6d5b80] mb-4">
            Showing {forecastData.length} hospitals · Forecast kept strictly separate from dispatchable beds
          </p>
          <div className="h-72">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={forecastData}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(167,139,250,0.18)" />
                <XAxis dataKey="id" tick={{ fontSize: 10 }} interval={hospitalSlice === 'ALL_50' ? 4 : 0} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="predGenOcc" name="Pred. Gen Occ (+3h)" fill="#a78bfa" radius={[5, 5, 0, 0]} />
                <Bar dataKey="obsGenAvail" name="Observed Gen Avail" fill="#ec6ca8" radius={[5, 5, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </GlassPanel>

        <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-5 sm:p-6">
          <h2 className="text-base font-bold text-[#241931] mb-1">
            ICU Bed Prediction — Forecast Occupied (+3h) vs. Observed Avail
          </h2>
          <p className="text-xs text-[#6d5b80] mb-4">
            Showing {forecastData.length} hospitals · Advisory forecast only
          </p>
          <div className="h-72">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={forecastData}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(167,139,250,0.18)" />
                <XAxis dataKey="id" tick={{ fontSize: 10 }} interval={hospitalSlice === 'ALL_50' ? 4 : 0} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="predICUOcc" name="Pred. ICU Occ (+3h)" fill="#a78bfa" radius={[5, 5, 0, 0]} />
                <Bar dataKey="obsICUAvail" name="Observed ICU Avail" fill="#ec6ca8" radius={[5, 5, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </GlassPanel>
      </div>

      <div className="grid xl:grid-cols-2 gap-5">
        <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-5 sm:p-6">
          <h2 className="text-base font-bold text-[#241931] mb-1">
            Emergency Demand Prediction — Forecast Arrivals (Next 3h)
          </h2>
          <p className="text-xs text-[#6d5b80] mb-4">
            Hospital-wise 3-hour emergency arrival forecasts from emergency_demand_xgboost_pipeline.joblib
          </p>
          <div className="h-72">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={forecastData}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(167,139,250,0.18)" />
                <XAxis dataKey="id" tick={{ fontSize: 10 }} interval={hospitalSlice === 'ALL_50' ? 4 : 0} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="predArrivals" name="Pred. ER Arrivals (+3h)" fill="#ec6ca8" radius={[5, 5, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </GlassPanel>

        <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-5 sm:p-6">
          <h2 className="text-base font-bold text-[#241931] mb-1">XGBoost vs. Persistence Baseline RMSE</h2>
          <p className="text-xs text-[#6d5b80] mb-4">35,850 synthetic test rows per target (lower is better)</p>
          <div className="h-72">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={mlChartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(167,139,250,0.18)" />
                <XAxis dataKey="target" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} />
                <Tooltip />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="modelRMSE" name="XGBoost RMSE" fill="#a78bfa" radius={[6, 6, 0, 0]} />
                <Bar dataKey="baseRMSE" name="Baseline RMSE" fill="#f9a8d4" radius={[6, 6, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </GlassPanel>
      </div>

      {/* Synthetic Validation Metrics Table */}
      {mlValidation && (
        <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-5 sm:p-6 overflow-x-auto">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <div>
              <h2 className="text-base font-bold text-[#241931]">
                Phase 8 Validation Summary (MAE / RMSE / R² vs. Baseline)
              </h2>
              <p className="text-xs text-[#6d5b80]">
                Recomputed on 35,850 synthetic holdout rows across all 50 hospitals · No real-world clinical accuracy claimed
              </p>
            </div>
            {mlValidation.live_inference_check && (
              <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold px-3 py-1 rounded-full bg-emerald-500/10 text-emerald-800 border border-emerald-500/25">
                <CheckCircle2 className="w-3.5 h-3.5" />
                {mlValidation.live_inference_check.feature_count} ordered features · finite & deterministic
              </span>
            )}
          </div>

          <table className="w-full text-left text-xs border-collapse">
            <thead>
              <tr className="border-b border-purple-900/10 text-[#6d5b80] uppercase tracking-wider text-[11px]">
                <th className="py-2.5 pr-4">Target</th>
                <th className="py-2.5 px-3">Rows</th>
                <th className="py-2.5 px-3">Model MAE</th>
                <th className="py-2.5 px-3">Base MAE</th>
                <th className="py-2.5 px-3">MAE Δ</th>
                <th className="py-2.5 px-3">Model RMSE</th>
                <th className="py-2.5 px-3">Base RMSE</th>
                <th className="py-2.5 px-3">Model R²</th>
                <th className="py-2.5 pl-3">Baseline Note</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-purple-900/6 text-[#241931]">
              {targetMeta.map(({ key, label }) => {
                const t = mlValidation.targets[key];
                return (
                  <tr key={key}>
                    <td className="py-3 pr-4 font-semibold">{label}</td>
                    <td className="py-3 px-3">{t.rows.toLocaleString()}</td>
                    <td className="py-3 px-3 font-bold">{t.model_metrics.mae.toFixed(3)}</td>
                    <td className="py-3 px-3 text-[#6d5b80]">{t.baseline_metrics.mae.toFixed(3)}</td>
                    <td className={`py-3 px-3 font-semibold ${t.beats_baseline_mae ? 'text-emerald-700' : 'text-amber-700'}`}>
                      {t.mae_improvement_pct >= 0 ? `+${t.mae_improvement_pct.toFixed(2)}%` : `${t.mae_improvement_pct.toFixed(2)}%`}
                    </td>
                    <td className="py-3 px-3 font-bold">{t.model_metrics.rmse.toFixed(3)}</td>
                    <td className="py-3 px-3 text-[#6d5b80]">{t.baseline_metrics.rmse.toFixed(3)}</td>
                    <td className="py-3 px-3 font-bold">{t.model_metrics.r2.toFixed(6)}</td>
                    <td className="py-3 pl-3 text-[11px] text-[#564666]">
                      {t.beats_baseline_mae
                        ? 'Beats persistence on MAE, RMSE & R²'
                        : 'Beats RMSE & R²; persistence slightly edges MAE on smooth integer counts'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>

          <div className="mt-4 rounded-2xl bg-[#a78bfa]/10 border border-[#a78bfa]/25 px-3.5 py-2.5 flex items-start gap-2 text-[11px] text-[#4a3a5c]">
            <Info className="w-3.5 h-3.5 text-[#7c5ce0] mt-0.5 shrink-0" />
            <span>
              <strong>Note:</strong> Persistence baselines often achieve slightly lower MAE on slowly changing hourly bed counts, while XGBoost delivers lower RMSE (penalizing large errors during swings) and higher R² across all three targets.
            </span>
          </div>
        </GlassPanel>
      )}

      <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-5 sm:p-6">
        <h2 className="text-base font-bold text-[#241931] mb-1">
          Phase 8 Pre-Solver Scaling (1 → 50 Emergencies × 50 Hospitals)
        </h2>
        <p className="text-xs text-[#6d5b80] mb-4">
          Measured locally using Python tracemalloc & perf_counter. (Real OR-Tools CP-SAT timings run in Google Colab/Linux.)
        </p>
        <div className="h-72">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={scaleData}>
              <CartesianGrid strokeDasharray="3 3" stroke="rgba(167,139,250,0.18)" />
              <XAxis dataKey="emergencies" label={{ value: 'Emergencies', position: 'insideBottom', offset: -4, fontSize: 11 }} />
              <YAxis tick={{ fontSize: 11 }} label={{ value: 'ms', angle: -90, position: 'insideLeft', fontSize: 11 }} />
              <Tooltip />
              <Legend wrapperStyle={{ fontSize: 12 }} />
              <Line type="monotone" dataKey="batchBuildMs" name="Batch Build (ms)" stroke="#ec6ca8" strokeWidth={2.5} dot={{ r: 4 }} />
              <Line type="monotone" dataKey="constraintMs" name="Constraint Build (ms)" stroke="#a78bfa" strokeWidth={2.5} dot={{ r: 4 }} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      </GlassPanel>
    </div>
  );
};
