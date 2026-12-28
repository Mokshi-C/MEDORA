import React from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { AnimatePresence, motion } from 'framer-motion';
import { DataProvider } from './context/DataContext';
import { ErrorBoundary } from './components/ErrorBoundary';
import { CursorSpotlight } from './components/GlassEffects';
import { SpatialShell } from './components/SpatialShell';
import { LandingPage } from './pages/LandingPage';
import { LoginPage, RegisterPage } from './pages/AuthPages';
import { CommandCentrePage } from './pages/CommandCentrePage';
import { HospitalNetworkPage } from './pages/HospitalNetworkPage';
import { AmbulanceMapPage } from './pages/AmbulanceMapPage';
import { PatientAllocationPage } from './pages/PatientAllocationPage';
import { ResourceAnalyticsPage } from './pages/ResourceAnalyticsPage';
import { AgentActivityPage } from './pages/AgentActivityPage';
import { DynamicReplanningPage } from './pages/DynamicReplanningPage';
import { ReportsPage } from './pages/ReportsPage';
import { SettingsPage } from './pages/SettingsPage';

/* Effect 6: Smooth Framer Motion Page Transitions across all 11 routes */
const PageFrame: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <motion.div
    initial={{ opacity: 0, y: 12 }}
    animate={{ opacity: 1, y: 0 }}
    exit={{ opacity: 0, y: -8 }}
    transition={{ duration: 0.28, ease: [0.22, 1, 0.36, 1] }}
  >
    <ErrorBoundary scope="route">{children}</ErrorBoundary>
  </motion.div>
);

const AnimatedRoutes: React.FC = () => {
  const location = useLocation();
  return (
    <AnimatePresence mode="wait">
      <Routes location={location} key={location.pathname}>
        <Route path="/" element={<PageFrame><LandingPage /></PageFrame>} />
        <Route path="/login" element={<PageFrame><LoginPage /></PageFrame>} />
        <Route path="/register" element={<PageFrame><RegisterPage /></PageFrame>} />
        <Route path="/command-centre" element={<PageFrame><CommandCentrePage /></PageFrame>} />
        <Route path="/hospitals" element={<PageFrame><HospitalNetworkPage /></PageFrame>} />
        <Route path="/ambulances" element={<PageFrame><AmbulanceMapPage /></PageFrame>} />
        <Route path="/allocation" element={<PageFrame><PatientAllocationPage /></PageFrame>} />
        <Route path="/analytics" element={<PageFrame><ResourceAnalyticsPage /></PageFrame>} />
        <Route path="/agents" element={<PageFrame><AgentActivityPage /></PageFrame>} />
        <Route path="/replanning" element={<PageFrame><DynamicReplanningPage /></PageFrame>} />
        <Route path="/reports" element={<PageFrame><ReportsPage /></PageFrame>} />
        <Route path="/settings" element={<PageFrame><SettingsPage /></PageFrame>} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </AnimatePresence>
  );
};

export function App() {
  return (
    <ErrorBoundary scope="root">
      <DataProvider>
        <div className="spatial-ambient-bg" aria-hidden="true">
          <div className="spatial-orb spatial-orb-1" />
          <div className="spatial-orb spatial-orb-2" />
          <div className="spatial-orb spatial-orb-3" />
        </div>
        <CursorSpotlight />
        <BrowserRouter>
          <SpatialShell>
            <AnimatedRoutes />
          </SpatialShell>
        </BrowserRouter>
      </DataProvider>
    </ErrorBoundary>
  );
}

export default App;
