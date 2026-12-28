import React, { useState, type ReactNode } from 'react';
import { NavLink, useLocation, useNavigate } from 'react-router-dom';
import {
  Activity,
  BarChart3,
  Bot,
  Building2,
  FileText,
  Home,
  LayoutDashboard,
  LogIn,
  Menu,
  RefreshCw,
  Settings,
  ShieldCheck,
  Siren,
  Truck,
  X,
} from 'lucide-react';
import { useData } from '../context/DataContext';
import { GlassPanel } from './GlassEffects';

const NAV_ITEMS = [
  { to: '/command-centre', label: 'Command Centre', icon: LayoutDashboard },
  { to: '/hospitals', label: 'Hospital Network', icon: Building2 },
  { to: '/ambulances', label: 'Live Map & Routes', icon: Truck },
  { to: '/allocation', label: 'Patient Allocation', icon: Siren },
  { to: '/analytics', label: 'Resource Analytics', icon: BarChart3 },
  { to: '/agents', label: 'Agent Activity', icon: Bot },
  { to: '/replanning', label: 'Dynamic Replanning', icon: RefreshCw },
  { to: '/reports', label: 'Reports & Export', icon: FileText },
  { to: '/settings', label: 'Settings', icon: Settings },
];

const DOCK_ITEMS = [
  { to: '/', label: 'Home', icon: Home },
  { to: '/command-centre', label: 'Command', icon: LayoutDashboard },
  { to: '/hospitals', label: 'Hospitals', icon: Building2 },
  { to: '/ambulances', label: 'Map', icon: Truck },
  { to: '/allocation', label: 'Dispatch', icon: Siren },
  { to: '/analytics', label: 'Analytics', icon: BarChart3 },
  { to: '/agents', label: 'Agents', icon: Bot },
];

export const SpatialShell: React.FC<{ children: ReactNode }> = ({ children }) => {
  const { backendHealth, activeRequests, loading, refreshAll, sessionUser, report } = useData();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();

  const isLanding = location.pathname === '/';
  const isAuthPage = location.pathname === '/login' || location.pathname === '/register';

  // Landing and Auth pages provide their own dedicated full-screen chrome.
  if (isLanding || isAuthPage) {
    return <main className="w-full min-h-screen">{children}</main>;
  }

  return (
    <div className="relative z-10 min-h-screen flex flex-col gap-4 p-3 sm:p-4 lg:p-6 pb-28 max-w-[1680px] mx-auto">
      {/* Collapsible glass sidebar drawer — opens when Menu bar button is clicked */}
      {drawerOpen && (
        <div className="fixed inset-0 z-50 flex">
          <div
            className="absolute inset-0 bg-purple-950/20 backdrop-blur-sm"
            onClick={() => setDrawerOpen(false)}
          />
          <GlassPanel
            variant="strong"
            reflect={true}
            className="relative w-72 max-w-[84vw] h-[calc(100vh-1.5rem)] m-3 rounded-3xl p-5 flex flex-col z-10 shadow-[0_30px_80px_-20px_rgba(126,72,148,0.32)]"
          >
            <div className="flex items-center justify-between mb-6 px-1">
              <NavLink
                to="/"
                onClick={() => setDrawerOpen(false)}
                className="flex items-center gap-3"
              >
                <div className="w-10 h-10 rounded-2xl bg-[#a78bfa] text-white flex items-center justify-center shadow-[0_10px_22px_-8px_rgba(167,139,250,0.65)]">
                  <Activity className="w-5 h-5" />
                </div>
                <div className="leading-tight">
                  <div className="font-bold text-[#241931] text-base">MEDORA</div>
                  <div className="text-[10px] font-semibold uppercase tracking-widest text-[#7a688d]">
                    Emergency OS
                  </div>
                </div>
              </NavLink>
              <button
                type="button"
                onClick={() => setDrawerOpen(false)}
                className="p-2 rounded-xl bg-white/65 hover:bg-white cursor-pointer transition"
                aria-label="Close menu"
              >
                <X className="w-4 h-4 text-[#4a3a5c]" />
              </button>
            </div>

            <nav className="space-y-1 flex-1 overflow-y-auto pr-1">
              <NavLink
                to="/"
                onClick={() => setDrawerOpen(false)}
                className="flex items-center gap-3 px-3.5 py-2.5 rounded-2xl text-sm font-medium text-[#4a3a5c] hover:text-[#241931] hover:bg-white/65 transition"
              >
                <Home className="w-4 h-4 shrink-0" />
                <span>Landing Page</span>
              </NavLink>
              {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
                <NavLink
                  key={to}
                  to={to}
                  onClick={() => setDrawerOpen(false)}
                  className={({ isActive }) =>
                    `flex items-center gap-3 px-3.5 py-2.5 rounded-2xl text-sm font-medium transition-all ${
                      isActive
                        ? 'bg-[#a78bfa] text-white shadow-[0_10px_24px_-10px_rgba(167,139,250,0.72)]'
                        : 'text-[#4a3a5c] hover:text-[#241931] hover:bg-white/65'
                    }`
                  }
                >
                  <Icon className="w-4 h-4 shrink-0" />
                  <span>{label}</span>
                </NavLink>
              ))}
            </nav>

            <div className="mt-4 pt-4 border-t border-purple-900/8 px-2">
              <div className="flex items-center gap-2 text-xs font-semibold text-emerald-700 mb-1">
                <ShieldCheck className="w-4 h-4" />
                Human Approval Lock
              </div>
              <p className="text-[11px] leading-relaxed text-[#7a688d]">
                Synthetic Phase 3–8 demo data. Zero autonomous dispatch or bed reservation.
              </p>
            </div>
          </GlassPanel>
        </div>
      )}

      {/* Main Content Area */}
      <div className="flex-1 min-w-0 flex flex-col gap-4">
        {/* Top Floating Glass Bar */}
        <GlassPanel variant="strong" reflect={false} className="rounded-2xl px-4 sm:px-6 py-3 flex items-center justify-between gap-3 flex-wrap">
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => setDrawerOpen(true)}
              className="inline-flex items-center gap-2 px-3 py-2 rounded-xl bg-white/70 hover:bg-white text-[#3c2c4f] border border-white/90 transition cursor-pointer"
              aria-label="Open menu"
              title="Open menu"
            >
              <Menu className="w-5 h-5" />
              <span className="hidden sm:inline text-xs font-semibold">Menu</span>
            </button>
            <div>
              <div className="text-xs font-semibold uppercase tracking-widest text-[#7c5cd6]">
                {backendHealth?.liveBackendConnected ? 'FastAPI Live Mode' : 'Contract Snapshot Mode'}
              </div>
              <div className="text-xs text-[#6d5b80]">
                {report
                  ? `${report.summary.total_hospitals} hospitals · Snapshot ${report.as_of_timestamp_utc.slice(0, 16).replace('T', ' ')} UTC`
                  : 'Loading verified AI Engine snapshot…'}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2.5 flex-wrap">
            {activeRequests > 0 && (
              <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-purple-500/12 text-purple-700 text-xs font-semibold">
                <span className="w-1.5 h-1.5 rounded-full bg-pink-500 animate-ping" />
                {activeRequests} concurrent
              </span>
            )}
            <span
              className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-medium ${
                backendHealth?.liveBackendConnected
                  ? 'bg-emerald-500/12 text-emerald-700'
                  : 'bg-amber-500/12 text-amber-800'
              }`}
              title={backendHealth?.detail}
            >
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  backendHealth?.liveBackendConnected ? 'bg-emerald-500' : 'bg-amber-500'
                }`}
              />
              {backendHealth?.liveBackendConnected ? 'Backend Connected' : 'Synthetic JSON Active'}
            </span>
            <button
              type="button"
              onClick={() => void refreshAll()}
              disabled={loading}
              className="p-2 rounded-xl bg-white/65 hover:bg-white/90 text-slate-700 border border-white/80 transition cursor-pointer disabled:opacity-50"
              title="Refresh data & backend health"
              aria-label="Refresh"
            >
              <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={() => navigate('/login')}
              className="px-3.5 py-1.5 rounded-xl bg-white/70 hover:bg-white text-xs font-semibold text-slate-800 border border-white/80 cursor-pointer"
            >
              {sessionUser ? sessionUser.name : 'Sign In'}
            </button>
          </div>
        </GlassPanel>

        <main className="flex-1 min-w-0">{children}</main>
      </div>

      {/* VisionOS-style floating bottom glass dock pill */}
      <div className="fixed bottom-4 left-1/2 -translate-x-1/2 z-30 max-w-[95vw]">
        <GlassPanel
          variant="strong"
          reflect={false}
          className="rounded-full px-2.5 py-2 flex items-center gap-1 shadow-[0_20px_50px_-14px_rgba(15,28,46,0.28)]"
        >
          {DOCK_ITEMS.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              title={label}
              aria-label={label}
              className={({ isActive }) =>
                `p-2.5 sm:px-3.5 sm:py-2 rounded-full inline-flex items-center gap-1.5 text-xs font-semibold transition-all ${
                  isActive
                    ? 'bg-[#a78bfa] text-white shadow-[0_8px_18px_-6px_rgba(167,139,250,0.72)] scale-[1.03]'
                    : 'text-[#564666] hover:text-[#241931] hover:bg-white/75'
                }`
              }
            >
              <Icon className="w-4 h-4" />
              <span className="hidden sm:inline">{label}</span>
            </NavLink>
          ))}
        </GlassPanel>
      </div>
    </div>
  );
};
