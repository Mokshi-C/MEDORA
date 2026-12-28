import React, { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { motion } from 'framer-motion';
import gsap from 'gsap';
import {
  Activity,
  Eye,
  EyeOff,
  Loader2,
  Lock,
  Mail,
  ShieldPlus,
  User,
} from 'lucide-react';
import { useData } from '../context/DataContext';

const MedoraHeartLogo: React.FC<{ className?: string }> = ({ className = 'w-9 h-9' }) => (
  <svg viewBox="0 0 48 44" fill="none" className={className} aria-hidden="true">
    <defs>
      <linearGradient id="medoraHeartGrad" x1="0" y1="0" x2="48" y2="44" gradientUnits="userSpaceOnUse">
        <stop offset="0%" stopColor="#8b5cf6" />
        <stop offset="100%" stopColor="#a855f7" />
      </linearGradient>
    </defs>
    <path
      d="M24 41C24 41 4 28.4 4 14.5C4 7.6 9.5 2 16.2 2C20.2 2 23.1 4.1 24 6.5C24.9 4.1 27.8 2 31.8 2C38.5 2 44 7.6 44 14.5C44 28.4 24 41 24 41Z"
      fill="url(#medoraHeartGrad)"
    />
    <path
      d="M7.5 21H15.5L18.5 14L22.5 28L26.5 17L29.5 21H40.5"
      stroke="#ffffff"
      strokeWidth="3.2"
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);

const AuthBackdrop: React.FC = () => {
  const orbsRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!orbsRef.current) return;
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    const ctx = gsap.context(() => {
      gsap.to('.medora-orb-a', { y: -18, x: 14, duration: 7.5, repeat: -1, yoyo: true, ease: 'sine.inOut' });
      gsap.to('.medora-orb-b', { y: 20, x: -12, duration: 9, repeat: -1, yoyo: true, ease: 'sine.inOut' });
    }, orbsRef);
    return () => ctx.revert();
  }, []);

  return (
    <div
      ref={orbsRef}
      aria-hidden="true"
      className="fixed inset-0 z-0 overflow-hidden pointer-events-none"
      style={{
        background:
          'radial-gradient(960px 680px at 14% 22%, #fde1f1 0%, transparent 62%), radial-gradient(980px 720px at 86% 18%, #e6d7ff 0%, transparent 60%), radial-gradient(880px 640px at 78% 88%, #edd6ff 0%, transparent 62%), linear-gradient(135deg, #fcebf6 0%, #f1e6ff 48%, #f8f3ff 100%)',
      }}
    >
      {/* Large soft translucent spheres echoing reference background */}
      <div
        className="medora-orb-a absolute -right-12 top-[15%] w-[260px] h-[260px] rounded-full opacity-75"
        style={{
          background:
            'radial-gradient(circle at 35% 32%, rgba(255,255,255,0.92), rgba(235,196,245,0.72) 55%, rgba(210,168,242,0.52) 100%)',
          boxShadow: 'inset -12px -18px 40px rgba(168,120,224,0.22)',
        }}
      />
      <div
        className="medora-orb-b absolute -right-16 -bottom-20 w-[340px] h-[340px] rounded-full opacity-70"
        style={{
          background:
            'radial-gradient(circle at 30% 30%, rgba(255,255,255,0.85), rgba(226,188,255,0.68) 60%, rgba(196,158,246,0.45) 100%)',
        }}
      />
      <div
        className="medora-orb-b absolute -left-24 bottom-[10%] w-[260px] h-[260px] rounded-full opacity-60 blur-[2px]"
        style={{
          background:
            'radial-gradient(circle at 60% 40%, rgba(255,222,241,0.9), rgba(232,199,255,0.4))',
        }}
      />
      {/* Delicate sweeping curved ribbon highlights */}
      <svg
        viewBox="0 0 1440 900"
        preserveAspectRatio="none"
        className="absolute inset-0 w-full h-full opacity-55"
      >
        <path
          d="M-60 440 C 160 120, 420 70, 560 400"
          fill="none"
          stroke="rgba(255,255,255,0.75)"
          strokeWidth="2.5"
        />
        <path
          d="M840 -40 C 980 280, 1220 340, 1520 260"
          fill="none"
          stroke="rgba(255,255,255,0.65)"
          strokeWidth="2.5"
        />
        <path
          d="M1120 920 C 1220 680, 1340 520, 1520 460"
          fill="none"
          stroke="rgba(255,255,255,0.65)"
          strokeWidth="2.2"
        />
      </svg>
    </div>
  );
};

const AuthTopBar: React.FC = () => (
  <header className="relative z-20 w-full max-w-[1380px] mx-auto px-5 sm:px-10 pt-5 sm:pt-7 pb-3 flex items-center justify-between gap-4">
    <Link to="/" className="inline-flex items-center gap-2.5">
      <MedoraHeartLogo className="w-9 h-8 sm:w-10 sm:h-9 drop-shadow-[0_6px_14px_rgba(139,92,246,0.32)]" />
      <span className="text-xl sm:text-2xl font-extrabold tracking-tight text-[#6f44cc]">
        MEDORA
      </span>
    </Link>
    <div className="hidden sm:inline-flex items-center gap-2 text-xs sm:text-sm font-medium text-[#5e467c]">
      <Activity className="w-4 h-4 text-[#7c3aed]" />
      <span>Smart Healthcare • Safer Tomorrow</span>
    </div>
  </header>
);

export const LoginPage: React.FC = () => {
  const { setSessionUser } = useData();
  const navigate = useNavigate();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [rememberMe, setRememberMe] = useState(false);
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setInfo('');
    const cleanedEmail = email.trim();
    if (!cleanedEmail || !cleanedEmail.includes('@')) {
      setError('Please enter a valid email address.');
      return;
    }
    if (!password.trim()) {
      setError('Please enter your password.');
      return;
    }
    setError('');
    setSubmitting(true);
    try {
      setSessionUser({
        name: cleanedEmail.split('@')[0].replace(/[._-]/g, ' '),
        role: rememberMe
          ? 'EMS Supervisor (Remembered Session)'
          : 'EMS Supervisor (Session Active)',
        email: cleanedEmail,
      });
      navigate('/command-centre');
    } finally {
      setSubmitting(false);
    }
  };

  const handleForgotPassword = () => {
    setError('');
    setInfo(
      'Password reset is handled by the backend authentication service (Member 2 FastAPI). Please contact your hospital administrator.'
    );
  };

  return (
    <div className="relative min-h-screen flex flex-col overflow-x-hidden">
      <AuthBackdrop />
      <AuthTopBar />

      <div className="relative z-10 flex-1 flex items-center justify-center px-4 sm:px-8 pb-8 pt-2">
        <motion.div
          initial={{ opacity: 0, y: 20, scale: 0.985 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          transition={{ duration: 0.65, ease: [0.22, 1, 0.36, 1] }}
          className="w-full max-w-[1060px] rounded-[28px] overflow-hidden grid grid-cols-1 lg:grid-cols-2 border border-white/85"
          style={{
            background:
              'linear-gradient(135deg, rgba(255,255,255,0.62) 0%, rgba(255,255,255,0.72) 52%, rgba(252,248,255,0.82) 100%)',
            backdropFilter: 'blur(36px) saturate(185%)',
            WebkitBackdropFilter: 'blur(36px) saturate(185%)',
            boxShadow:
              '0 32px 84px -22px rgba(108, 62, 158, 0.24), 0 8px 24px -8px rgba(236, 108, 168, 0.14), inset 0 1.5px 0 rgba(255,255,255,0.98)',
          }}
        >
          {/* LEFT SECTION (52%): Exact MEDORA 3D Hospital, Ambulance, Shield & Tagline Artwork */}
          <div className="relative min-h-[360px] sm:min-h-[460px] lg:min-h-[600px] overflow-hidden bg-[#f4eaff]">
            <h2 className="sr-only">Welcome to MEDORA — Smarter Emergency Care Starts Here.</h2>
            <motion.img
              src="/medora-hospital-login.png"
              alt="Welcome to MEDORA — modern 3D hospital with ambulance and emergency lights"
              initial={{ scale: 1.03, opacity: 0.92 }}
              animate={{ scale: 1, opacity: 1 }}
              transition={{ duration: 0.9, ease: [0.22, 1, 0.36, 1] }}
              className="w-full h-full object-cover object-center select-none pointer-events-none"
            />
            {/* Seamless feathered blend into the right frosted form panel */}
            <div
              aria-hidden="true"
              className="hidden lg:block absolute inset-y-0 right-0 w-16 pointer-events-none"
              style={{
                background:
                  'linear-gradient(90deg, rgba(255,255,255,0) 0%, rgba(255,255,255,0.88) 100%)',
              }}
            />
            {/* Live subtle flashing red/lavender emergency roof-light glow on the ambulance */}
            <motion.span
              aria-hidden="true"
              animate={{ opacity: [0.12, 0.55, 0.12] }}
              transition={{ duration: 1.35, repeat: Infinity, ease: 'easeInOut' }}
              className="absolute bottom-[25.5%] left-[44%] w-16 h-7 rounded-full blur-lg pointer-events-none"
              style={{
                background:
                  'radial-gradient(circle, rgba(244,63,94,0.75) 0%, rgba(139,92,246,0.55) 55%, transparent 78%)',
              }}
            />
          </div>

          {/* RIGHT SECTION (50%): Welcome Back Login Form */}
          <div className="px-7 sm:px-12 py-9 sm:py-12 flex flex-col justify-center bg-white/55">
            <div>
              <h1 className="text-3xl sm:text-[34px] font-extrabold text-[#24163b] tracking-tight leading-tight">
                Welcome Back
              </h1>
              <p className="mt-1.5 text-sm text-[#5c4b73]">
                Sign in to your intelligent healthcare workspace.
              </p>

              {/* Secure Access Information Banner */}
              <div className="mt-5 rounded-2xl bg-[#efe7ff]/85 border border-[#e0d2ff] px-4 py-3 flex items-center gap-3 text-xs sm:text-[12.5px] text-[#4b3178] leading-snug">
                <div className="w-7 h-7 rounded-xl bg-white/80 text-[#7c3aed] flex items-center justify-center shrink-0 shadow-sm">
                  <ShieldPlus className="w-4 h-4" />
                </div>
                <span>
                  Secure healthcare access. Your emergency coordination workspace is protected.
                </span>
              </div>

              <form onSubmit={handleSubmit} className="mt-6 space-y-4">
                {/* Email Field */}
                <div>
                  <label
                    htmlFor="medora-login-email"
                    className="block text-xs font-bold text-[#2e1e48] mb-1.5"
                  >
                    Email
                  </label>
                  <div className="relative">
                    <Mail className="w-4 h-4 text-[#8c7ba3] absolute left-4 top-1/2 -translate-y-1/2 pointer-events-none" />
                    <input
                      id="medora-login-email"
                      type="email"
                      autoComplete="email"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      placeholder="Enter your email"
                      className="w-full rounded-full bg-white/92 border border-[#e9e1f6] pl-11 pr-4 py-3 text-sm text-[#24163b] placeholder:text-[#9889ad] shadow-[inset_0_1px_2px_rgba(108,62,158,0.04)] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/65 focus:border-[#a78bfa] transition"
                    />
                  </div>
                </div>

                {/* Password Field with Show/Hide Toggle */}
                <div>
                  <label
                    htmlFor="medora-login-password"
                    className="block text-xs font-bold text-[#2e1e48] mb-1.5"
                  >
                    Password
                  </label>
                  <div className="relative">
                    <Lock className="w-4 h-4 text-[#8c7ba3] absolute left-4 top-1/2 -translate-y-1/2 pointer-events-none" />
                    <input
                      id="medora-login-password"
                      type={showPassword ? 'text' : 'password'}
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="Enter your password"
                      className="w-full rounded-full bg-white/92 border border-[#e9e1f6] pl-11 pr-11 py-3 text-sm text-[#24163b] placeholder:text-[#9889ad] shadow-[inset_0_1px_2px_rgba(108,62,158,0.04)] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/65 focus:border-[#a78bfa] transition"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword((v) => !v)}
                      aria-label={showPassword ? 'Hide password' : 'Show password'}
                      className="absolute right-3.5 top-1/2 -translate-y-1/2 p-1 text-[#7d6c94] hover:text-[#5b21b6] cursor-pointer transition"
                    >
                      {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                    </button>
                  </div>
                </div>

                {/* Remember Me & Forgot Password */}
                <div className="flex items-center justify-between gap-2 pt-0.5 text-xs">
                  <label className="inline-flex items-center gap-2 text-[#4c3a66] font-medium cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={rememberMe}
                      onChange={(e) => setRememberMe(e.target.checked)}
                      className="w-4 h-4 rounded accent-[#8b5cf6] cursor-pointer"
                    />
                    Remember me
                  </label>
                  <button
                    type="button"
                    onClick={handleForgotPassword}
                    className="font-semibold text-[#7c3aed] hover:text-[#5b21b6] hover:underline cursor-pointer transition"
                  >
                    Forgot password?
                  </button>
                </div>

                {error && (
                  <div className="rounded-xl bg-rose-500/10 border border-rose-400/30 px-3.5 py-2 text-xs font-medium text-rose-700">
                    {error}
                  </div>
                )}
                {info && (
                  <div className="rounded-xl bg-purple-500/10 border border-purple-400/30 px-3.5 py-2 text-xs font-medium text-purple-800">
                    {info}
                  </div>
                )}

                {/* Primary Pill Button */}
                <motion.button
                  whileHover={{ y: -1.5 }}
                  whileTap={{ scale: 0.99 }}
                  type="submit"
                  disabled={submitting}
                  className="w-full rounded-full py-3.5 text-sm font-bold text-white bg-gradient-to-r from-[#a78bfa] to-[#9b6df5] hover:from-[#9a7af7] hover:to-[#8c5cf0] shadow-[0_14px_30px_-10px_rgba(139,92,246,0.62)] cursor-pointer transition disabled:opacity-60 inline-flex items-center justify-center gap-2"
                >
                  {submitting && <Loader2 className="w-4 h-4 animate-spin" />}
                  Enter Command Centre
                </motion.button>
              </form>

              <p className="mt-6 text-center text-xs sm:text-sm text-[#5c4b73]">
                Need an account?{' '}
                <Link
                  to="/register"
                  className="font-bold text-[#7c3aed] hover:text-[#5b21b6] hover:underline"
                >
                  Register
                </Link>
              </p>
            </div>
          </div>
        </motion.div>
      </div>
    </div>
  );
};

export const RegisterPage: React.FC = () => {
  const { setSessionUser } = useData();
  const navigate = useNavigate();
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [role, setRole] = useState('EMS Dispatch Supervisor');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || !email.trim() || password.length < 6) {
      setError('Provide name, valid email, and a password of at least 6 characters.');
      return;
    }
    setError('');
    setSessionUser({ name: name.trim(), role, email: email.trim() });
    navigate('/command-centre');
  };

  return (
    <div className="relative min-h-screen flex flex-col overflow-x-hidden">
      <AuthBackdrop />
      <AuthTopBar />

      <div className="relative z-10 flex-1 flex items-center justify-center px-4 sm:px-8 pb-8 pt-2">
        <motion.div
          initial={{ opacity: 0, y: 18, scale: 0.985 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          transition={{ duration: 0.6, ease: [0.22, 1, 0.36, 1] }}
          className="w-full max-w-[520px] rounded-[28px] p-8 sm:p-10 border border-white/85"
          style={{
            background: 'rgba(255,255,255,0.68)',
            backdropFilter: 'blur(36px) saturate(185%)',
            WebkitBackdropFilter: 'blur(36px) saturate(185%)',
            boxShadow:
              '0 32px 84px -22px rgba(108, 62, 158, 0.24), inset 0 1.5px 0 rgba(255,255,255,0.98)',
          }}
        >
          <h1 className="text-3xl font-extrabold text-[#24163b] tracking-tight">Join MEDORA</h1>
          <p className="text-sm text-[#5c4b73] mt-1 mb-6">
            Only human clinicians and supervisors may approve dispatch recommendations.
          </p>

          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label className="block text-xs font-bold text-[#2e1e48] mb-1.5">Full Name</label>
              <div className="relative">
                <User className="w-4 h-4 text-[#8c7ba3] absolute left-4 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Dr. Ananya Rao"
                  className="w-full rounded-full bg-white/92 border border-[#e9e1f6] pl-11 pr-4 py-3 text-sm text-[#24163b] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/65"
                />
              </div>
            </div>
            <div>
              <label className="block text-xs font-bold text-[#2e1e48] mb-1.5">Email</label>
              <div className="relative">
                <Mail className="w-4 h-4 text-[#8c7ba3] absolute left-4 top-1/2 -translate-y-1/2" />
                <input
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="clinician@hospital.org"
                  className="w-full rounded-full bg-white/92 border border-[#e9e1f6] pl-11 pr-4 py-3 text-sm text-[#24163b] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/65"
                />
              </div>
            </div>
            <div>
              <label className="block text-xs font-bold text-[#2e1e48] mb-1.5">Role</label>
              <select
                value={role}
                onChange={(e) => setRole(e.target.value)}
                className="w-full rounded-full bg-white/92 border border-[#e9e1f6] px-4 py-3 text-sm text-[#24163b] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/65"
              >
                <option>EMS Dispatch Supervisor</option>
                <option>Attending Emergency Physician</option>
                <option>Hospital Capacity Coordinator</option>
              </select>
            </div>
            <div>
              <label className="block text-xs font-bold text-[#2e1e48] mb-1.5">Password</label>
              <div className="relative">
                <Lock className="w-4 h-4 text-[#8c7ba3] absolute left-4 top-1/2 -translate-y-1/2" />
                <input
                  type={showPassword ? 'text' : 'password'}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Min 6 characters"
                  className="w-full rounded-full bg-white/92 border border-[#e9e1f6] pl-11 pr-11 py-3 text-sm text-[#24163b] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/65"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((v) => !v)}
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  className="absolute right-3.5 top-1/2 -translate-y-1/2 p-1 text-[#7d6c94] hover:text-[#5b21b6] cursor-pointer"
                >
                  {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                </button>
              </div>
            </div>

            {error && (
              <div className="rounded-xl bg-rose-500/10 border border-rose-400/30 px-3.5 py-2 text-xs font-medium text-rose-700">
                {error}
              </div>
            )}

            <button
              type="submit"
              className="w-full rounded-full py-3.5 text-sm font-bold text-white bg-gradient-to-r from-[#a78bfa] to-[#9b6df5] hover:from-[#9a7af7] hover:to-[#8c5cf0] shadow-[0_14px_30px_-10px_rgba(139,92,246,0.62)] cursor-pointer transition"
            >
              Register &amp; Continue
            </button>
          </form>

          <p className="text-xs sm:text-sm text-center text-[#5c4b73] mt-5">
            Already registered?{' '}
            <Link to="/login" className="font-bold text-[#7c3aed] hover:underline">
              Sign in
            </Link>
          </p>
        </motion.div>
      </div>
    </div>
  );
};
