import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import gsap from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import {
  Activity,
  Bot,
  Building2,
  Cpu,
  Mail,
  MapPin,
  Phone,
  RefreshCw,
  Send,
  ShieldCheck,
  Siren,
  Truck,
} from 'lucide-react';
import { useData } from '../../context/DataContext';

gsap.registerPlugin(ScrollTrigger);

const GlassBlock: React.FC<{ className?: string; children: React.ReactNode }> = ({
  className = '',
  children,
}) => (
  <div className={`glass-crystal rounded-[2rem] ${className}`}>
    {children}
  </div>
);

export const ScrollSections: React.FC = () => {
  const { report, mlValidation } = useData();
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [sent, setSent] = useState(false);

  useEffect(() => {
    if (!rootRef.current) return;
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    const ctx = gsap.context(() => {
      gsap.utils.toArray<HTMLElement>('.l-reveal').forEach((el) => {
        gsap.from(el, {
          y: 34,
          opacity: 0,
          duration: 0.8,
          ease: 'power3.out',
          scrollTrigger: {
            trigger: el,
            start: 'top 86%',
            once: true,
          },
        });
      });
    }, rootRef);
    return () => ctx.revert();
  }, []);

  const totalHospitals = report?.summary.total_hospitals ?? 50;
  const operational = report?.summary.operational_count ?? 38;
  const totalOccupied = (report?.hospitals ?? []).reduce((acc, h) => {
    const o = h.observed_dispatchable_resources;
    return acc + o.current_occupied_general_beds + o.current_occupied_icu_beds + o.current_emergency_ward_occupancy;
  }, 0);

  return (
    <div ref={rootRef} className="relative z-10 text-[#241931]">
      {/* ABOUT */}
      <section id="about" className="max-w-7xl mx-auto px-4 sm:px-8 py-24 sm:py-32">
        <div className="grid lg:grid-cols-12 gap-8 items-center">
          <GlassBlock className="l-reveal lg:col-span-7 p-8 sm:p-10">
            <div className="text-xs font-bold uppercase tracking-[0.2em] text-[#9575f5] mb-3">
              About MEDORA
            </div>
            <h2 className="text-3xl sm:text-4xl font-bold tracking-tight">
              Coordinating emergency response across entire hospital networks.
            </h2>
            <p className="mt-4 text-[#564666] leading-relaxed text-sm sm:text-base">
              Built as a safety-first multi-agent intelligence engine, MediFlow evaluates live-style
              bed availability, specialist coverage, operational restrictions, and travel distance
              simultaneously—keeping human clinicians in final command of every dispatch decision.
            </p>
            <div className="mt-6 flex flex-wrap gap-3">
              <Link
                to="/hospitals"
                className="px-5 py-2.5 rounded-2xl bg-[#a78bfa] text-white font-semibold text-sm hover:bg-[#9575f5] transition"
              >
                Explore Hospital Network
              </Link>
              <Link
                to="/ambulances"
                className="px-5 py-2.5 rounded-2xl bg-white/80 text-[#3c2c4f] border border-white/95 font-semibold text-sm hover:bg-white transition"
              >
                Open Live Map
              </Link>
            </div>
          </GlassBlock>

          <div className="l-reveal lg:col-span-5 grid grid-cols-2 gap-4">
            {[
              { label: 'Hospitals Connected', value: String(totalHospitals), sub: `${operational} operational` },
              { label: 'Occupied Patients', value: totalOccupied ? totalOccupied.toLocaleString() : '—', sub: 'Synthetic snapshot' },
              { label: 'AI Orchestrator Nodes', value: '8', sub: 'LangGraph workflow' },
              { label: 'Demand Model R²', value: mlValidation ? mlValidation.targets.emergency_demand.model_metrics.r2.toFixed(3) : '0.793', sub: 'XGBoost (+3h)' },
            ].map((k) => (
              <GlassBlock key={k.label} className="p-6 hover:border-[#a78bfa]/55 transition">
                <div className="text-3xl font-extrabold text-[#9575f5]">{k.value}</div>
                <div className="text-xs font-semibold text-[#241931] mt-1.5">{k.label}</div>
                <div className="text-[11px] text-[#7a688d] mt-0.5">{k.sub}</div>
              </GlassBlock>
            ))}
          </div>
        </div>
      </section>

      {/* EMERGENCY SERVICES */}
      <section id="services" className="max-w-7xl mx-auto px-4 sm:px-8 py-20">
        <div className="l-reveal text-center max-w-2xl mx-auto mb-12">
          <div className="text-xs font-bold uppercase tracking-[0.2em] text-[#9575f5] mb-2">
            Emergency Services
          </div>
          <h2 className="text-3xl sm:text-4xl font-bold">Precision response when every second matters</h2>
        </div>

        <div className="grid md:grid-cols-3 gap-6">
          {[
            {
              icon: Siren,
              title: 'Rapid Triage Intake',
              desc: 'Clinician-confirmed severity, ICU/ventilator flags, specialty matching, and duplicate emergency quarantine.',
              to: '/allocation',
            },
            {
              icon: Truck,
              title: 'Dynamic Dispatch & Routing',
              desc: 'Haversine straight-line screening and OpenStreetMap route visualization connected to hospital readiness.',
              to: '/ambulances',
            },
            {
              icon: Building2,
              title: 'Hospital Capacity Monitoring',
              desc: 'Tracks observed general, ICU, emergency beds, ventilators, specialists, and 50% limited-status caps.',
              to: '/hospitals',
            },
          ].map((item) => (
            <GlassBlock
              key={item.title}
              className="l-reveal p-7 hover:-translate-y-1.5 hover:border-[#a78bfa]/55 transition-all duration-300 flex flex-col"
            >
              <div className="w-12 h-12 rounded-2xl bg-[#a78bfa]/16 text-[#8b6cf6] flex items-center justify-center mb-5">
                <item.icon className="w-6 h-6" />
              </div>
              <h3 className="text-xl font-bold mb-2">{item.title}</h3>
              <p className="text-sm text-[#564666] leading-relaxed flex-1">{item.desc}</p>
              <Link
                to={item.to}
                className="mt-5 text-xs font-semibold uppercase tracking-wider text-[#8b6cf6] hover:text-[#6d4ed8]"
              >
                Open Module →
              </Link>
            </GlassBlock>
          ))}
        </div>
      </section>

      {/* HEALTHCARE TECHNOLOGY */}
      <section id="technology" className="max-w-7xl mx-auto px-4 sm:px-8 py-20">
        <div className="l-reveal text-center max-w-2xl mx-auto mb-12">
          <div className="text-xs font-bold uppercase tracking-[0.2em] text-[#9575f5] mb-2">
            Healthcare Technology
          </div>
          <h2 className="text-3xl sm:text-4xl font-bold">Intelligent multi-agent infrastructure</h2>
        </div>

        <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-5">
          {[
            { icon: Activity, title: 'XGBoost Forecasting', desc: 'Predicts +3h bed occupancy & emergency arrivals strictly separate from confirmed capacity.' },
            { icon: Cpu, title: 'OR-Tools CP-SAT', desc: '4-stage lexicographic optimization across shared beds, ventilators, doctors, and nurses.' },
            { icon: Bot, title: 'LangGraph Orchestration', desc: '8-node state machine with interrupt/resume checkpoints and full audit logging.' },
            { icon: RefreshCw, title: 'Dynamic Replanning', desc: 'Detects closures, bed drops, and new emergencies with SHA-256 event deduplication.' },
          ].map((tech) => (
            <GlassBlock key={tech.title} className="l-reveal p-6 hover:border-[#a78bfa]/50 transition">
              <tech.icon className="w-7 h-7 text-[#9575f5] mb-4" />
              <h3 className="font-bold text-base mb-1.5">{tech.title}</h3>
              <p className="text-xs text-[#564666] leading-relaxed">{tech.desc}</p>
            </GlassBlock>
          ))}
        </div>
      </section>

      {/* HOW IT WORKS */}
      <section id="how-it-works" className="max-w-7xl mx-auto px-4 sm:px-8 py-20">
        <div className="l-reveal text-center max-w-2xl mx-auto mb-12">
          <div className="text-xs font-bold uppercase tracking-[0.2em] text-[#9575f5] mb-2">
            How It Works
          </div>
          <h2 className="text-3xl sm:text-4xl font-bold">Human-supervised from alert to handoff</h2>
        </div>

        <div className="grid md:grid-cols-4 gap-4">
          {[
            { step: '01', title: 'Validate Request', desc: 'Clinician confirms severity, specialty, ICU, and ventilator needs.' },
            { step: '02', title: 'Screen 50 Hospitals', desc: 'Hard compatibility checks exclude closed or under-equipped facilities.' },
            { step: '03', title: 'Optimize Batch', desc: 'CP-SAT assigns competing emergencies without exceeding shared limits.' },
            { step: '04', title: 'Human Approval', desc: 'Supervisor reviews alternatives and authorizes final manual dispatch.' },
          ].map((s) => (
            <GlassBlock key={s.step} className="l-reveal p-6 relative">
              <div className="text-3xl font-extrabold text-[#a78bfa]/70 mb-2">{s.step}</div>
              <h3 className="font-bold text-base mb-1">{s.title}</h3>
              <p className="text-xs text-[#564666] leading-relaxed">{s.desc}</p>
            </GlassBlock>
          ))}
        </div>
      </section>

      {/* CONTACT */}
      <section id="contact" className="max-w-7xl mx-auto px-4 sm:px-8 pt-16 pb-24">
        <GlassBlock className="l-reveal p-8 sm:p-10 grid lg:grid-cols-12 gap-8 items-center">
          <div className="lg:col-span-5 space-y-4">
            <div className="text-xs font-bold uppercase tracking-[0.2em] text-[#9575f5]">
              Contact
            </div>
            <h2 className="text-3xl font-bold">Partner with MEDORA</h2>
            <p className="text-sm text-[#564666] leading-relaxed">
              Ready to connect a live hospital feed, Member 2 FastAPI backend, or regional EMS command desk? Reach out to our coordination team.
            </p>
            <div className="space-y-2.5 text-sm text-[#4a3a5c] pt-2">
              <div className="flex items-center gap-2.5"><Mail className="w-4 h-4 text-[#9575f5]" /> coordination@mediflow.ai</div>
              <div className="flex items-center gap-2.5"><Phone className="w-4 h-4 text-[#9575f5]" /> +91 (044) 555-0192</div>
              <div className="flex items-center gap-2.5"><MapPin className="w-4 h-4 text-[#9575f5]" /> Healthcare Innovation Campus</div>
            </div>
            <div className="pt-3 flex items-center gap-2 text-xs text-emerald-700 font-medium">
              <ShieldCheck className="w-4 h-4" />
              Synthetic demonstration data only · No live hospital claims
            </div>
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              setSent(true);
            }}
            className="lg:col-span-7 space-y-3.5"
          >
            <div className="grid sm:grid-cols-2 gap-3.5">
              <input
                required
                placeholder="Full Name"
                className="w-full rounded-2xl bg-white/80 border border-white/95 px-4 py-3 text-sm text-[#241931] placeholder:text-[#847394] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/60"
              />
              <input
                required
                type="email"
                placeholder="Work Email"
                className="w-full rounded-2xl bg-white/80 border border-white/95 px-4 py-3 text-sm text-[#241931] placeholder:text-[#847394] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/60"
              />
            </div>
            <input
              placeholder="Hospital / EMS Organization"
              className="w-full rounded-2xl bg-white/80 border border-white/95 px-4 py-3 text-sm text-[#241931] placeholder:text-[#847394] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/60"
            />
            <textarea
              required
              rows={3}
              placeholder="How can we support your emergency response network?"
              className="w-full rounded-2xl bg-white/80 border border-white/95 px-4 py-3 text-sm text-[#241931] placeholder:text-[#847394] focus:outline-none focus:ring-2 focus:ring-[#a78bfa]/60"
            />
            <button
              type="submit"
              className="inline-flex items-center gap-2 px-6 py-3 rounded-2xl bg-[#a78bfa] hover:bg-[#9575f5] text-white font-semibold text-sm shadow-[0_10px_26px_-8px_rgba(167,139,250,0.65)] cursor-pointer transition"
            >
              <Send className="w-4 h-4" />
              {sent ? 'Inquiry Received' : 'Send Message'}
            </button>
          </form>
        </GlassBlock>

        <footer className="mt-10 text-center text-xs text-[#6d5b80]">
          © {new Date().getFullYear()} MEDORA · Smart Healthcare • Safer Tomorrow
        </footer>
      </section>
    </div>
  );
};
