import React from 'react';
import { Clock, Cpu, Hourglass, CheckCircle2, PauseCircle, XCircle } from 'lucide-react';
import { formatDurationSec, useJobTimer } from '../../hooks/useJobTimer';

export default function ExecutionTimerBadge({
  job = null,
  statusOverride = null,
  fallbackDurationSec = null,
  clientStartMs = null,
  compact = false,
  className = '',
}) {
  const t = useJobTimer({
    job,
    statusOverride,
    fallbackDurationSec,
    clientStartMs,
  });

  if (t.status === 'IDLE' || t.status === 'NOT_STARTED') {
    return null;
  }

  const coldWarmLabel =
    t.coldWarmMode === 'cold_subprocess'
      ? 'Cold Subprocess'
      : t.coldWarmMode === 'warm_in_process'
      ? 'Warm Model'
      : t.coldWarmMode === 'in_process'
      ? 'In-Process'
      : null;

  if (compact) {
    return (
      <div
        className={`rounded-xl border border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] px-3 py-2 text-[11px] space-y-1.5 ${className}`}
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 min-w-0">
            {t.status === 'COMPLETED' ? (
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 flex-shrink-0" />
            ) : t.isActive ? (
              <Clock className="w-3.5 h-3.5 text-brand-500 animate-pulse flex-shrink-0" />
            ) : t.status === 'PAUSED' || t.status === 'INSUFFICIENT_VIEWS' ? (
              <PauseCircle className="w-3.5 h-3.5 text-amber-500 flex-shrink-0" />
            ) : (
              <XCircle className="w-3.5 h-3.5 text-rose-500 flex-shrink-0" />
            )}
            <span className="font-semibold text-[#1C2434] dark:text-white truncate">
              {t.phase || (t.isQueued ? 'Waiting in GPU Queue' : t.status)}
            </span>
          </div>
          {coldWarmLabel && (
            <span className="px-1.5 py-0.5 rounded bg-slate-200/70 dark:bg-slate-800 text-[9px] font-semibold text-[#475569] dark:text-[#CBD5E1] flex-shrink-0">
              {coldWarmLabel}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-[10px] font-mono text-[#64748B] dark:text-[#94A3B8]">
          <span>
            {t.isQueued
              ? `Queue Wait: ${formatDurationSec(t.queueWaitSec)}`
              : t.status === 'COMPLETED'
              ? `Completed in ${formatDurationSec(t.executionElapsedSec)}`
              : `Elapsed: ${formatDurationSec(t.executionElapsedSec)}`}
          </span>

          {!t.isQueued && t.queueWaitSec >= 0.8 && (
            <span>Queued: {formatDurationSec(t.queueWaitSec)}</span>
          )}

          {t.isActive && (
            <span className={t.etaReliable ? 'text-brand-600 dark:text-brand-400 font-semibold' : 'text-amber-600 dark:text-amber-400 font-semibold'}>
              ETA: {t.etaText}
            </span>
          )}
        </div>

        {t.isActive && t.estimatedTotalSec != null && (
          <div className="flex items-center justify-between text-[10px] font-mono text-[#64748B] dark:text-[#8D9CB8]">
            <span>Est. Total: ~{formatDurationSec(t.estimatedTotalSec)}</span>
            {t.sampleCount > 0 && <span>({t.sampleCount} prior run{t.sampleCount > 1 ? 's' : ''})</span>}
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      className={`rounded-2xl border border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] p-4 space-y-2.5 ${className}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          {t.isQueued ? (
            <Hourglass className="w-4 h-4 text-amber-500 animate-pulse flex-shrink-0" />
          ) : t.isActive ? (
            <Cpu className="w-4 h-4 text-brand-500 animate-pulse flex-shrink-0" />
          ) : t.status === 'COMPLETED' ? (
            <CheckCircle2 className="w-4 h-4 text-emerald-500 flex-shrink-0" />
          ) : (
            <XCircle className="w-4 h-4 text-rose-500 flex-shrink-0" />
          )}
          <div className="min-w-0">
            <p className="text-xs font-bold text-[#1C2434] dark:text-white truncate">
              {t.phase || t.status}
            </p>
            <p className="text-[10px] text-[#64748B] dark:text-[#8D9CB8]">
              {t.isQueued
                ? 'Queued ahead of GPU inference'
                : t.isActive
                ? (t.etaReliable
                    ? `Adaptive ETA based on ${t.sampleCount > 0 ? `${t.sampleCount} real run(s) & ` : ''}live progress`
                    : 'Estimating remaining duration from live execution...')
                : t.status === 'COMPLETED'
                ? 'Authoritative execution finished'
                : 'Timer frozen on non-active state'}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {coldWarmLabel && (
            <span className="px-2 py-0.5 rounded-md bg-slate-200/80 dark:bg-slate-800 text-[10px] font-semibold text-[#334155] dark:text-[#CBD5E1]">
              {coldWarmLabel}
              {t.modelLoadSec != null ? ` (${formatDurationSec(t.modelLoadSec)} load)` : ''}
            </span>
          )}
          <span className="px-2 py-0.5 rounded-md bg-brand-500/10 text-brand-600 dark:text-brand-400 text-[10px] font-bold font-mono">
            {t.progressPct}%
          </span>
        </div>
      </div>

      {t.isActive && (
        <div className="w-full h-1.5 bg-[#E2E8F0] dark:bg-[#1E2C52] rounded-full overflow-hidden">
          <div
            className="h-full bg-brand-500 rounded-full transition-all duration-300"
            style={{ width: `${Math.max(4, Math.min(99, t.progressPct))}%` }}
          />
        </div>
      )}

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] font-mono">
        <div className="rounded-lg bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] px-2.5 py-1.5">
          <span className="block text-[9px] uppercase text-[#64748B] dark:text-[#8D9CB8]">Queue Wait</span>
          <span className="font-bold text-[#1C2434] dark:text-white">{formatDurationSec(t.queueWaitSec)}</span>
        </div>
        <div className="rounded-lg bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] px-2.5 py-1.5">
          <span className="block text-[9px] uppercase text-[#64748B] dark:text-[#8D9CB8]">
            {t.status === 'COMPLETED' ? 'Exec Duration' : 'Exec Elapsed'}
          </span>
          <span className="font-bold text-[#1C2434] dark:text-white">{formatDurationSec(t.executionElapsedSec)}</span>
        </div>
        <div className="rounded-lg bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] px-2.5 py-1.5">
          <span className="block text-[9px] uppercase text-[#64748B] dark:text-[#8D9CB8]">Est. Remaining</span>
          <span className={`font-bold ${t.isActive ? (t.etaReliable ? 'text-brand-600 dark:text-brand-400' : 'text-amber-600 dark:text-amber-400') : 'text-[#64748B]'}`}>
            {t.isActive ? (t.etaReliable ? formatDurationSec(t.etaRemainingSec) : 'Estimating...') : (t.status === 'COMPLETED' ? '0s' : '—')}
          </span>
        </div>
        <div className="rounded-lg bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] px-2.5 py-1.5">
          <span className="block text-[9px] uppercase text-[#64748B] dark:text-[#8D9CB8]">
            {t.status === 'COMPLETED' ? 'Total Duration' : 'Est. Total'}
          </span>
          <span className="font-bold text-[#1C2434] dark:text-white">
            {t.status === 'COMPLETED'
              ? formatDurationSec(t.totalElapsedSec)
              : t.estimatedTotalSec != null
              ? `~${formatDurationSec(t.estimatedTotalSec)}`
              : 'Estimating...'}
          </span>
        </div>
      </div>
    </div>
  );
}
