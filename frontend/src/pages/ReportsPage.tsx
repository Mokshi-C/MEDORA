import React from 'react';
import { Download, FileJson } from 'lucide-react';
import { GlassPanel, TiltGlassCard } from '../components/GlassEffects';

const ARTIFACTS = [
  {
    name: 'hospital_intelligence_report.json',
    href: '/data/hospital_intelligence_report.json',
    desc: 'Phase 3 snapshot: 50 synthetic hospitals, observed capacities, operating status, and +3h XGBoost forecasts.',
    phase: 'Phase 3',
  },
  {
    name: 'ml_validation_report.json',
    href: '/data/ml_validation_report.json',
    desc: 'Phase 8 recomputed MAE, RMSE, R², baseline comparison, and 35-feature determinism verification.',
    phase: 'Phase 8',
  },
  {
    name: 'phase8_benchmark_report.json',
    href: '/data/phase8_benchmark_report.json',
    desc: 'Phase 8 measured cold-start load, inference latency, and 1→50 emergency pre-solver memory/runtime scaling.',
    phase: 'Phase 8',
  },
  {
    name: 'openapi_v1.json',
    href: '/data/openapi_v1.json',
    desc: 'Phase 9 OpenAPI 3.1.0 contract (8 endpoints, 103 Pydantic JSON schemas) for Member 2 FastAPI integration.',
    phase: 'Phase 9',
  },
];

export const ReportsPage: React.FC = () => (
  <div className="space-y-6">
    <div>
      <h1 className="text-2xl sm:text-3xl font-bold text-slate-900">Reports & Contract Exports</h1>
      <p className="text-sm text-slate-600 mt-1">
        Download real, verified JSON outputs produced directly by the MEDORA AI Engine (Phases 3–9).
      </p>
    </div>

    <div className="grid md:grid-cols-2 gap-4">
      {ARTIFACTS.map((a) => (
        <TiltGlassCard key={a.name} maxTilt={4.5} className="rounded-3xl p-6 flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between mb-3">
              <div className="w-10 h-10 rounded-2xl bg-gradient-to-br from-pink-400/20 to-purple-400/20 text-pink-600 flex items-center justify-center">
                <FileJson className="w-5 h-5" />
              </div>
              <span className="text-[11px] font-bold uppercase tracking-wider px-2.5 py-0.5 rounded-full bg-white/75 text-slate-600">
                {a.phase}
              </span>
            </div>
            <h3 className="font-bold text-slate-900 text-base break-all">{a.name}</h3>
            <p className="text-sm text-slate-600 mt-1.5 leading-relaxed">{a.desc}</p>
          </div>

          <a
            href={a.href}
            download={a.name}
            className="mt-5 inline-flex items-center justify-center gap-2 rounded-2xl bg-gradient-to-r from-pink-500/12 to-purple-500/12 hover:from-pink-500/20 hover:to-purple-500/20 border border-white/95 px-4 py-2.5 text-sm font-semibold text-purple-700 transition"
          >
            <Download className="w-4 h-4" />
            Download JSON
          </a>
        </TiltGlassCard>
      ))}
    </div>

    <GlassPanel variant="subtle" reflect={false} className="rounded-3xl p-5 text-xs text-slate-600">
      All downloadable reports carry <code>is_synthetic_data: true</code> and <code>requires_human_approval: true</code> provenance flags.
    </GlassPanel>
  </div>
);
