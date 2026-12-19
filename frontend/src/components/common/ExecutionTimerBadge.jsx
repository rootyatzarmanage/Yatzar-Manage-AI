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
        className={`rounded-lg border border-[#E4E4E7] dark:border-white/[0.08] bg-white dark:bg-[#12151D] px-3 py-2 text-[11px] flex flex-wrap items-center justify-between gap-2 ${className}`}
      >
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
          <span className="font-medium text-[#09090B] dark:text-white truncate">
            {t.phase || (t.isQueued ? 'Queued' : t.status)}
          </span>
        </div>

        <div className="flex items-center gap-3 text-[11px] font-mono text-[#71717A] dark:text-[#9CA3AF]">
          <span>
            {t.isQueued
              ? `Wait ${formatDurationSec(t.queueWaitSec)}`
              : t.status === 'COMPLETED'
              ? formatDurationSec(t.executionElapsedSec)
              : formatDurationSec(t.executionElapsedSec)}
          </span>
          {t.isActive && (
            <span className={t.etaReliable ? 'text-brand-600 dark:text-brand-400 font-medium' : 'text-[#71717A]'}>
              ETA {t.etaText}
            </span>
          )}
        </div>
      </div>
    );
  }

  return (
    <div
      className={`rounded-xl border border-[#E4E4E7] dark:border-white/[0.08] bg-white dark:bg-[#12151D] p-3.5 space-y-2.5 ${className}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          {t.isQueued ? (
            <Hourglass className="w-3.5 h-3.5 text-amber-500 animate-pulse flex-shrink-0" />
          ) : t.isActive ? (
            <Cpu className="w-3.5 h-3.5 text-brand-500 animate-pulse flex-shrink-0" />
          ) : t.status === 'COMPLETED' ? (
            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 flex-shrink-0" />
          ) : (
            <XCircle className="w-3.5 h-3.5 text-rose-500 flex-shrink-0" />
          )}
          <p className="text-xs font-medium text-[#09090B] dark:text-white truncate">
            {t.phase || t.status}
          </p>
        </div>

        <div className="flex items-center gap-2 text-[11px] font-mono text-[#71717A] dark:text-[#9CA3AF]">
          {coldWarmLabel && <span>{coldWarmLabel}</span>}
          <span className="font-semibold text-[#09090B] dark:text-white">{t.progressPct}%</span>
        </div>
      </div>

      {t.isActive && (
        <div className="w-full h-1 bg-[#E4E4E7] dark:bg-white/[0.08] rounded-full overflow-hidden">
          <div
            className="h-full bg-brand-500 rounded-full transition-all duration-300"
            style={{ width: `${Math.max(4, Math.min(99, t.progressPct))}%` }}
          />
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono text-[#71717A] dark:text-[#9CA3AF]">
        <span>Elapsed: <strong className="text-[#09090B] dark:text-white">{formatDurationSec(t.executionElapsedSec)}</strong></span>
        {t.queueWaitSec >= 0.8 && <span>Queue: {formatDurationSec(t.queueWaitSec)}</span>}
        <span>
          {t.isActive
            ? `Remaining: ${t.etaReliable ? formatDurationSec(t.etaRemainingSec) : 'Estimating...'}`
            : t.status === 'COMPLETED'
            ? `Total: ${formatDurationSec(t.totalElapsedSec)}`
            : ''}
        </span>
      </div>
    </div>
  );
}
