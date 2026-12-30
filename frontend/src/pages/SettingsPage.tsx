import React from 'react';
import { ShieldCheck, Sliders } from 'lucide-react';
import { useData } from '../context/DataContext';
import { API_BASE_URL, WS_URL } from '../lib/api';
import { GlassPanel } from '../components/GlassEffects';

export const SettingsPage: React.FC = () => {
  const { motion, setMotion, backendHealth, viewMode, setViewMode, isAdminView } = useData();

  return (
    <div className="space-y-6 max-w-4xl">
      <div>
        <h1 className="text-2xl sm:text-3xl font-bold text-slate-900">Settings</h1>
        <p className="text-sm text-slate-600 mt-1">
          Adjust display style and choose who is using this desk.
        </p>
      </div>

      <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-6 space-y-4">
        <div className="flex items-center gap-2 text-base font-bold text-slate-900">
          <ShieldCheck className="w-5 h-5 text-purple-600" />
          Display Mode
        </div>
        <div className="grid sm:grid-cols-2 gap-3">
          {([
            {
              mode: 'staff' as const,
              title: 'Hospital Staff View',
              desc: 'Simple labels, clear actions, and no technical jargon.',
            },
            {
              mode: 'admin' as const,
              title: 'Admin / Developer View',
              desc: 'Shows technical model metrics, service endpoints, logs, and diagnostics.',
            },
          ]).map((opt) => (
            <button
              key={opt.mode}
              type="button"
              onClick={() => setViewMode(opt.mode)}
              className={`text-left rounded-2xl p-4 border transition cursor-pointer ${
                viewMode === opt.mode
                  ? 'bg-[#a78bfa]/15 border-[#a78bfa] shadow-sm'
                  : 'bg-white/65 border-white/85 hover:bg-white'
              }`}
            >
              <div className="text-sm font-bold text-slate-900">{opt.title}</div>
              <div className="text-xs text-slate-600 mt-1">{opt.desc}</div>
            </button>
          ))}
        </div>
      </GlassPanel>

      <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-6 space-y-4">
        <div className="flex items-center gap-2 text-base font-bold text-slate-900">
          <Sliders className="w-5 h-5 text-pink-500" />
          Display Preferences
        </div>

        {[
          {
            key: 'tiltEnabled' as const,
            title: '3D Card Tilt',
            desc: 'Gentle card movement when hovering with a mouse.',
          },
          {
            key: 'spotlightEnabled' as const,
            title: 'Soft Cursor Glow',
            desc: 'Subtle soft light that follows your pointer.',
          },
          {
            key: 'reduceMotion' as const,
            title: 'Reduce Motion',
            desc: 'Turns off floating animations and pulse effects.',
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

      {isAdminView && (
        <GlassPanel variant="strong" reflect={false} className="rounded-3xl p-6 space-y-3 text-sm">
          <div className="flex items-center gap-2 text-base font-bold text-slate-900">
            <ShieldCheck className="w-5 h-5 text-emerald-600" />
            Technical Configuration (Admin Only)
          </div>
          <div className="rounded-2xl bg-white/65 border border-white/85 p-4 space-y-1.5 text-xs font-mono text-slate-700">
            <div>VITE_API_BASE_URL = {API_BASE_URL}</div>
            <div>VITE_WS_URL = {WS_URL}</div>
            <div>DATA_MODE = {backendHealth?.dataSourceMode ?? 'CHECKING'}</div>
            <div>LIVE_BACKEND = {String(backendHealth?.liveBackendConnected ?? false)}</div>
          </div>
          <p className="text-xs text-slate-500">
            Override endpoints via <code>frontend/.env.local</code>.
          </p>
        </GlassPanel>
      )}
    </div>
  );
};
