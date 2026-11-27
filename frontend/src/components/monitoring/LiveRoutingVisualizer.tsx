import React from 'react';
import {
  Cpu,
  Layers,
  ShieldCheck,
  Zap,
  Activity,
} from 'lucide-react';
import type { ReplicaTelemetry, RoutingStrategy } from '../../api/inferenceApi';

export interface AnimatedPacket {
  id: string;
  requestId: string;
  targetReplicaId: string;
  targetPodIndex: number;
  status: number;
  latencyMs: number;
  progress: number; // 0 (start) to 1 (arrived)
  strategy: string;
  timestamp: number;
}

interface LiveRoutingVisualizerProps {
  replicas: ReplicaTelemetry[];
  activeStrategy: RoutingStrategy;
  activeStrategyTitle: string;
  isGatewayActive: boolean;
  activePackets: AnimatedPacket[];
  recentlyHitPod: string | null;
  onSelectReplica?: (replica: ReplicaTelemetry) => void;
  throughputRps: number | null;
  isGeneratingTraffic: boolean;
}

export const LiveRoutingVisualizer: React.FC<LiveRoutingVisualizerProps> = ({
  replicas,
  activeStrategy,
  activeStrategyTitle,
  isGatewayActive,
  activePackets,
  recentlyHitPod,
  onSelectReplica,
  throughputRps,
  isGeneratingTraffic,
}) => {
  const hasActiveTraffic = (throughputRps ?? 0) > 0 || isGeneratingTraffic || activePackets.length > 0;

  return (
    <div className="w-full rounded-2xl bg-white dark:bg-[#151515] border border-slate-200/80 dark:border-neutral-800 shadow-sm p-5 sm:p-6">
      {/* Top Header */}
      <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 pb-4 mb-6 border-b border-slate-100 dark:border-neutral-800">
        <div className="flex items-center gap-3">
          <div className="p-2 rounded-xl bg-indigo-50 dark:bg-indigo-950/40 text-indigo-600 dark:text-indigo-400 border border-indigo-100 dark:border-indigo-900/50">
            <Layers size={20} />
          </div>
          <div>
            <h2 className="text-base sm:text-lg font-bold text-slate-900 dark:text-neutral-100 tracking-tight flex flex-wrap items-center gap-2">
              Live Request-Routing Topology
              <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-semibold border ${
                hasActiveTraffic
                  ? 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800'
                  : 'bg-slate-100 dark:bg-neutral-800 text-slate-600 dark:text-neutral-400 border-slate-200 dark:border-neutral-700'
              }`}>
                <span className={`w-1.5 h-1.5 rounded-full ${hasActiveTraffic ? 'bg-emerald-500 motion-safe:animate-ping' : 'bg-slate-400 dark:bg-neutral-500'}`} />
                {hasActiveTraffic ? 'TRAFFIC FLOWING' : 'IDLE / AWAITING TRAFFIC'}
              </span>
            </h2>
            <p className="text-xs text-slate-500 dark:text-neutral-400 mt-0.5">
              Prediction requests travel through the authenticated backend, the selected routing path, and a serving replica.
            </p>
          </div>
        </div>

        {/* Status badges */}
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="font-mono text-slate-500 dark:text-neutral-400">Active Routing:</span>
          <span className={`px-2.5 py-1 rounded-lg font-mono text-xs font-bold border ${
            isGatewayActive
              ? 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-800 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800'
              : 'bg-indigo-50 dark:bg-indigo-950/40 text-indigo-800 dark:text-indigo-300 border-indigo-200 dark:border-indigo-800'
          }`}>
            {activeStrategyTitle}
          </span>
          <span className="px-2.5 py-1 rounded-lg bg-slate-100 dark:bg-neutral-800 text-slate-700 dark:text-neutral-300 font-mono text-xs border border-slate-200 dark:border-neutral-700">
            {replicas.filter((r) => r.is_ready).length}/{replicas.length} Pods Healthy
          </span>
        </div>
      </div>

      {/* Main Visual Canvas Area */}
      <div className="relative w-full rounded-xl bg-slate-50/70 dark:bg-neutral-900/50 p-4 sm:p-6 border border-slate-200/80 dark:border-neutral-800 ">
        {/* Animated Packets Overlay */}
        <div className="absolute inset-0 pointer-events-none z-20 overflow-hidden motion-reduce:hidden">
          {activePackets.map((pkt) => {
            // Find target replica index
            const repIndex = replicas.findIndex(
              (r) => r.replica_id === pkt.targetReplicaId || r.name === pkt.targetReplicaId
            );
            const targetIdx = repIndex >= 0 ? repIndex : pkt.targetPodIndex;
            const totalReps = Math.max(1, replicas.length);
            // Y position relative to target pod cards (centered in right column)
            const yStart = 50; // Ingress and Router are vertically centered
            const yEnd = totalReps === 1 ? 50 : 20 + (targetIdx / (totalReps - 1)) * 60;

            // Two-phase smooth trajectory:
            // Phase 1 (0 to 0.35): Ingress (15%) -> Router (48%), horizontal y=50%
            // Phase 2 (0.35 to 1.0): Router (48%) -> Pod (80%), smooth gliding curve to yEnd
            let currentX: number;
            let currentY: number;

            if (pkt.progress <= 0.35) {
              const segT = pkt.progress / 0.35;
              currentX = 14 + segT * (49 - 14);
              currentY = 50;
            } else {
              const segT = (pkt.progress - 0.35) / 0.65;
              currentX = 49 + segT * (83 - 49);
              currentY = yStart + (yEnd - yStart) * segT;
            }

            return (
              <div
                key={pkt.id}
                className="absolute left-1/2 top-[var(--packet-stack-y)] -translate-x-1/2 -translate-y-1/2 transition-opacity duration-100 z-30 pointer-events-none xl:left-[var(--packet-x)] xl:top-[var(--packet-y)]"
                style={{
                  "--packet-x": `${currentX}%`,
                  "--packet-y": `${currentY}%`,
                  "--packet-stack-y": `${14 + pkt.progress * (56 + (targetIdx / totalReps) * 21)}%`,
                  opacity: pkt.progress > 0.93 ? Math.max(0, 1 - (pkt.progress - 0.93) * 14.2) : 1,
                } as React.CSSProperties}
              >
                {/* Trailing Aura Glow */}
                <div className="relative">
                  <div className={`absolute -inset-1 rounded-full blur-xs opacity-75 motion-safe:animate-ping -z-10 ${
                    pkt.status === 200 ? 'bg-emerald-400' : 'bg-rose-400'
                  }`} />
                  <div className={`flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[10px] font-mono font-bold shadow-lg animate-packet-aura ${
                    pkt.status === 200
                      ? 'bg-emerald-600 text-white shadow-emerald-500/50 ring-2 ring-emerald-300 dark:ring-emerald-400'
                      : 'bg-rose-600 text-white shadow-rose-500/50 ring-2 ring-rose-300 dark:ring-rose-400'
                  }`}>
                    <Zap size={10} className="fill-current animate-pulse shrink-0" />
                    <span>{pkt.requestId.slice(-5)}</span>
                    <span className="text-[9px] opacity-90">{Number.isFinite(pkt.latencyMs) && pkt.latencyMs > 0 ? `${pkt.latencyMs} ms` : "N/A"}</span>
                  </div>
                </div>
              </div>
            );
          })}
        </div>

        <div className="grid min-w-0 items-center gap-3 xl:grid-cols-[minmax(0,1fr)_2rem_minmax(0,1fr)_2rem_minmax(0,1.15fr)] xl:gap-2">
          {/* STEP 1: Traffic Generator & Client Ingress (3 Columns) */}
          <div className="min-w-0">
            <div className="p-4 rounded-xl bg-white dark:bg-[#151515] border border-slate-200 dark:border-neutral-800 shadow-sm relative">
              <div className="absolute -top-2.5 left-3 px-2 py-0.5 rounded bg-slate-900 dark:bg-neutral-800 text-white font-mono text-[9px] font-bold uppercase tracking-wider">
                Authenticated prediction API
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 mb-2 pt-1">
                <span className="font-bold text-slate-900 dark:text-neutral-100 text-sm flex items-center gap-1.5">
                  <Activity size={15} className="text-indigo-600 dark:text-indigo-400" />
                  Backend Service
                </span>
                <span className={`px-2 py-0.5 rounded font-mono text-xs font-bold border ${
                  hasActiveTraffic
                    ? 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800'
                    : 'bg-slate-100 dark:bg-neutral-800 text-slate-600 dark:text-neutral-400 border-slate-200 dark:border-neutral-700'
                }`}>
                  {throughputRps == null ? 'Rate unavailable' : `${throughputRps.toFixed(1)} rps`}
                </span>
              </div>

              <p className="text-xs text-slate-500 dark:text-neutral-400 mb-3">
                The backend checks the deployment and routes predictions to the selected inference path.
              </p>

              <div className="space-y-1.5 font-mono text-xs">
                <div className="flex flex-wrap justify-between items-center gap-x-2 gap-y-1 p-2 rounded bg-slate-50 dark:bg-neutral-900 border border-slate-100 dark:border-neutral-800">
                  <span className="text-slate-500 dark:text-neutral-400">Payload</span>
                  <span className="font-semibold text-slate-900 dark:text-neutral-100">Deployment features (JSON)</span>
                </div>
                <div className="flex flex-wrap justify-between items-center gap-x-2 gap-y-1 p-2 rounded bg-slate-50 dark:bg-neutral-900 border border-slate-100 dark:border-neutral-800">
                  <span className="text-slate-500 dark:text-neutral-400">Transport</span>
                  <span className="font-semibold text-slate-900 dark:text-neutral-100">HTTP/1.1 REST</span>
                </div>
                <div className="flex flex-wrap justify-between items-center gap-x-2 gap-y-1 p-2 rounded bg-slate-50 dark:bg-neutral-900 border border-slate-100 dark:border-neutral-800">
                  <span className="text-slate-500 dark:text-neutral-400">Target</span>
                  <span className="font-semibold text-indigo-600 dark:text-indigo-400 text-left">
                    <code>POST /api/v1/<wbr />predict/<wbr />{'{deployment}'}</code>
                  </span>
                </div>
              </div>
            </div>
          </div>

          {/* CONNECTOR 1: Flow to Router (1 Column) */}
          <div className="flex items-center justify-center [&_svg]:rotate-90 xl:[&_svg]:rotate-0">
            <div className="flex flex-col items-center gap-1 text-center">
              <span className={`font-mono text-[10px] font-bold ${
                hasActiveTraffic ? 'text-indigo-600 dark:text-indigo-400 animate-pulse' : 'text-slate-400 dark:text-neutral-500'
              }`}>
                {hasActiveTraffic ? `${throughputRps == null ? 'Rate unavailable' : `${throughputRps.toFixed(1)} rps`}` : 'idle'}
              </span>
              <div className="w-full flex items-center justify-center text-slate-400 dark:text-neutral-500">
                <svg fill="none" height="24" viewBox="0 0 48 24" width="48">
                  <path
                    d="M0,12 L38,12 M32,6 L40,12 L32,18"
                    stroke={hasActiveTraffic ? '#4f46e5' : '#94A3B8'}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth="2.5"
                  />
                  {hasActiveTraffic && (
                    <circle cx="20" cy="12" r="3.5" fill="#4f46e5" className="motion-safe:animate-ping" />
                  )}
                </svg>
              </div>
              <span className="text-[9px] uppercase tracking-wider text-slate-500 dark:text-neutral-400 font-semibold">
                DISPATCH
              </span>
            </div>
          </div>

          {/* STEP 2: Central Routing Strategy Node (4 Columns) */}
          <div className="min-w-0 flex flex-col">
            <div className={`p-4 rounded-xl bg-white dark:bg-[#151515] border shadow-md relative transition-all ${
              isGatewayActive
                ? 'border-emerald-300 dark:border-emerald-700 ring-2 ring-emerald-500/10'
                : 'border-indigo-300 dark:border-indigo-700 ring-2 ring-indigo-500/10'
            }`}>
              <div className={`absolute -top-2.5 left-3 px-2 py-0.5 rounded text-white font-mono text-[9px] font-bold uppercase tracking-wider ${
                isGatewayActive ? 'bg-emerald-700' : 'bg-indigo-700'
              }`}>
                {isGatewayActive ? 'L7 User-Space Gateway' : 'Kernel L4 K8s Service'}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 mb-2 pt-1">
                <span className="font-bold text-slate-900 dark:text-neutral-100 text-sm flex items-center gap-1.5">
                  <Cpu size={16} className={isGatewayActive ? "text-emerald-600 dark:text-emerald-400" : "text-indigo-600 dark:text-indigo-400"} />
                  {isGatewayActive ? 'Inference Gateway Router' : 'Kubernetes ClusterIP'}
                </span>
                <span className={`px-2 py-0.5 rounded font-mono text-[10px] font-bold border ${
                  isGatewayActive
                    ? 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800'
                    : 'bg-indigo-50 dark:bg-indigo-950/40 text-indigo-700 dark:text-indigo-300 border-indigo-200 dark:border-indigo-800'
                }`}>
                  {isGatewayActive ? 'L7 PROXY' : 'L4 SERVICE'}
                </span>
              </div>

              <div className="p-3 rounded-lg bg-slate-50 dark:bg-neutral-900 border border-slate-100 dark:border-neutral-800 mb-3 text-xs space-y-1.5">
                <div className="flex justify-between items-center">
                  <span className="text-slate-500 dark:text-neutral-400 font-medium">Policy Engine:</span>
                  <span className="font-bold font-mono text-slate-900 dark:text-neutral-100">{activeStrategyTitle}</span>
                </div>
                <div className="flex justify-between items-center">
                  <span className="text-slate-500 dark:text-neutral-400 font-medium">Target Mode:</span>
                  <span className="font-mono text-slate-700 dark:text-neutral-300">
                    {activeStrategy === 'native'
                      ? 'ClusterIP (Kernel L4 Load Balancer)'
                      : activeStrategy === 'round_robin'
                      ? 'Sequential rotation over ready replicas'
                      : activeStrategy === 'weighted_round_robin'
                      ? 'Smooth Weighted Interleaving'
                      : 'Multi-Signal Health Score'}
                  </span>
                </div>
                <div className="flex justify-between items-center">
                  <span className="text-slate-500 dark:text-neutral-400 font-medium">Replica readiness</span>
                  <span className="font-mono font-semibold text-emerald-700 dark:text-emerald-400">
                    {replicas.filter(rep => rep.is_ready).length} ready
                  </span>
                </div>
              </div>

              {/* Strategy Details Indicator */}
              <div className="text-[11px] text-slate-600 dark:text-neutral-300 bg-slate-100/70 dark:bg-neutral-900 p-2 rounded border border-slate-200 dark:border-neutral-800 flex items-center gap-1.5">
                <ShieldCheck size={14} className={isGatewayActive ? "text-emerald-600 dark:text-emerald-400 shrink-0" : "text-indigo-600 dark:text-indigo-400 shrink-0"} />
                <span>
                  {isGatewayActive
                    ? 'Gateway routes to ready inference replicas.'
                    : 'The ClusterIP Service routes connections to ready inference endpoints.'}
                </span>
              </div>
            </div>
          </div>

          <div aria-hidden="true" className="flex justify-center text-slate-400">
            <svg className="rotate-90 xl:rotate-0" width="24" height="24" viewBox="0 0 24 24" fill="none">
              <path d="M3 12h17m-6-6 6 6-6 6" stroke="currentColor" strokeWidth="1.5" />
            </svg>
          </div>
          {/* STEP 3: Discovered Replica Pods (4 Columns) */}
          <div className="min-w-0 flex flex-col gap-2.5">
            {!replicas.length && <p className="text-sm text-slate-500">Replica telemetry unavailable.</p>}
            {replicas.map((rep, idx) => {
              const isHitRecently =
                recentlyHitPod === rep.replica_id ||
                recentlyHitPod === rep.name ||
                activePackets.some((p) => p.targetReplicaId === rep.replica_id);

              return (
                <div
                  key={rep.replica_id || idx}
                  onClick={() => onSelectReplica?.(rep)}
                  className={`p-3 rounded-xl bg-white dark:bg-[#151515] border cursor-pointer transition-all duration-300 relative select-none ${
                    isHitRecently
                      ? 'ring-4 ring-emerald-400 border-emerald-500 bg-emerald-50/50 dark:bg-emerald-950/40 shadow-lg shadow-emerald-500/25 scale-[1.02] pod-arrival-active'
                      : 'border-slate-200 dark:border-neutral-800 hover:border-slate-300 dark:hover:border-neutral-700 shadow-sm hover:-translate-y-0.5'
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-1 mb-1.5">
                    <div className="flex items-center gap-2">
                      <span
                        className="w-2.5 h-2.5 rounded-full"
                        style={{ backgroundColor: rep.color || '#4f46e5' }}
                      />
                      <span className="font-bold text-slate-900 dark:text-neutral-100 text-xs font-mono">
                        {rep.name}
                      </span>
                      <span className={`px-1.5 py-0.2 rounded font-mono text-[9px] font-bold ${
                        rep.is_ready ? 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300' : 'bg-rose-50 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300'
                      }`}>
                        {rep.is_ready ? 'READY' : 'OFFLINE'}
                      </span>
                    </div>

                    <span className="font-mono text-xs font-bold text-slate-900 dark:text-neutral-100">
                      {rep.requests_served} reqs
                    </span>
                  </div>

                  <div className="grid grid-cols-3 gap-1.5 text-[10px] font-mono text-slate-600 dark:text-neutral-400 pt-1 border-t border-slate-100 dark:border-neutral-800">
                    <div>
                      <span className="text-slate-400 dark:text-neutral-500 block text-[9px]">IP</span>
                      <span className="font-semibold break-all block text-slate-800 dark:text-neutral-200">{rep.reachable ? rep.pod_ip : '—'}</span>
                    </div>
                    <div>
                      <span className="text-slate-400 dark:text-neutral-500 block text-[9px]">LATENCY</span>
                      <span className="font-semibold text-slate-800 dark:text-neutral-200">
                        {rep.reachable && rep.requests_served > 0 && Number.isFinite(rep.avg_latency_ms) ? `${rep.avg_latency_ms} ms` : 'N/A'}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 dark:text-neutral-500 block text-[9px]">SHARE</span>
                      <span className="font-bold text-indigo-600 dark:text-indigo-400">
                        {rep.reachable && replicas.some(replica => replica.requests_served > 0) ? `${rep.traffic_share_pct}%` : 'N/A'}
                      </span>
                    </div>
                  </div>

                  {/* Arrival indicator pulse */}
                  {isHitRecently && (
                    <span className="absolute -top-1.5 -right-1.5 flex h-3.5 w-3.5">
                      <span className="motion-safe:animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
                      <span className="relative inline-flex rounded-full h-3.5 w-3.5 bg-emerald-500" />
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
};

export default LiveRoutingVisualizer;
