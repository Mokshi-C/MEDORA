import React from 'react';
import { ShieldCheck, Sliders } from 'lucide-react';
import { useData } from '../context/DataContext';
import { API_BASE_URL, WS_URL } from '../lib/api';
import { GlassPanel } from '../components/GlassEffects';

export const SettingsPage: React.FC = () => {
  const { motion, setMotion, backendHealth } = useData();

  return (
    <div className="space-y-6 max-w-4xl">
      <div>
        <h1 className="text-2xl sm:text-3xl font-bold text-slate-900">Settings & Integration Config</h1>
        <p className="text-sm text-slate-600 mt-1">
          Configure interactive spatial glass effects and inspect environment-driven Member 2 API endpoints.
        </p>
      </div>

      <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-6 space-y-4">
        <div className="flex items-center gap-2 text-base font-bold text-slate-900">
          <Sliders className="w-5 h-5 text-pink-500" />
          Spatial Glass & Motion Preferences
        </div>

        {[
          {
            key: 'tiltEnabled' as const,
            title: '3D Card Tilt & Depth',
            desc: 'Mouse-responsive perspective tilt on dashboard and hospital cards (auto-disabled on touch devices).',
          },
          {
            key: 'spotlightEnabled' as const,
            title: 'Soft Cursor Spotlight',
            desc: 'Subtle champagne/ice-blue radial glow following the native cursor.',
          },
          {
            key: 'reduceMotion' as const,
            title: 'Reduce Motion Override',
            desc: 'Disables floating animations, parallax depth, status pulses, and pointer effects.',
          },
        ].map((item) => (
          <label
            key={item.key}
            className="flex items-center justify-between gap-4 rounded-2xl bg-white/65 border border-white/85 p-4 cursor-pointer"
          >
            <div>
              <div className="text-sm font-semibold text-slate-900">{item.title}</div>
              <div className="text-xs text-slate-500">{item.desc}</div>
            </div>
            <input
              type="checkbox"
              checked={motion[item.key]}
              onChange={(e) => setMotion((prev) => ({ ...prev, [item.key]: e.target.checked }))}
              className="w-5 h-5 accent-pink-500"
            />
          </label>
        ))}
      </GlassPanel>

      <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-6 space-y-3 text-sm">
        <div className="flex items-center gap-2 text-base font-bold text-slate-900">
          <ShieldCheck className="w-5 h-5 text-emerald-600" />
          API & Safety Environment
        </div>
        <div className="rounded-2xl bg-white/65 border border-white/85 p-4 space-y-1.5 text-xs font-mono text-slate-700">
          <div>VITE_API_BASE_URL = {API_BASE_URL}</div>
          <div>VITE_WS_URL = {WS_URL}</div>
          <div>DATA_MODE = {backendHealth?.dataSourceMode ?? 'CHECKING'}</div>
          <div>LIVE_BACKEND = {String(backendHealth?.liveBackendConnected ?? false)}</div>
        </div>
        <p className="text-xs text-slate-500">
          Member 2 owns FastAPI, PostgreSQL/Supabase, JWT authentication, and WebSocket feeds. Override endpoints via <code>frontend/.env.local</code>.
        </p>
      </GlassPanel>
    </div>
  );
};
