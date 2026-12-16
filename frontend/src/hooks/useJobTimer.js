import { useState, useEffect } from 'react';

const TERMINAL_OR_PAUSED_STATES = new Set([
  'COMPLETED',
  'FAILED',
  'CANCELLED',
  'INTERRUPTED',
  'INSUFFICIENT_VIEWS',
  'PAUSED',
  'NEEDS_DECISION',
  'DISCONNECTED',
  'NOT_STARTED',
  'IDLE',
]);

const QUEUED_STATES = new Set(['QUEUED', 'SUBMITTED', 'VALIDATING']);
const ACTIVE_STATES = new Set(['QUEUED', 'SUBMITTED', 'VALIDATING', 'RUNNING', 'RECONSTRUCTING', 'CANCELLING']);

export function formatDurationSec(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  const totalSec = Math.max(0, Number(value));
  if (totalSec < 60) {
    return `${totalSec.toFixed(totalSec < 10 ? 1 : 0)}s`;
  }
  const mins = Math.floor(totalSec / 60);
  const secs = Math.floor(totalSec % 60);
  if (mins < 60) {
    return `${mins}m ${String(secs).padStart(2, '0')}s`;
  }
  const hrs = Math.floor(mins / 60);
  const remMins = mins % 60;
  return `${hrs}h ${String(remMins).padStart(2, '0')}m`;
}

/**
 * Authoritative live job timer & adaptive ETA hook.
 * Uses backend timestamps (`created_at`, `started_at`, `completed_at`, `server_now`)
 * and historical baseline ETA telemetry. Freezes cleanly on any terminal/paused state.
 */
export function useJobTimer({
  job = null,
  statusOverride = null,
  fallbackDurationSec = null,
  clientStartMs = null,
  tickMs = 500,
} = {}) {
  const [nowMs, setNowMs] = useState(() => Date.now());

  const rawStatus = String(statusOverride || job?.status || 'IDLE').toUpperCase();
  const isTerminalOrPaused = TERMINAL_OR_PAUSED_STATES.has(rawStatus);
  const isActive = !isTerminalOrPaused && ACTIVE_STATES.has(rawStatus);
  const isQueued = QUEUED_STATES.has(rawStatus);

  useEffect(() => {
    if (!isActive) return undefined;
    setNowMs(Date.now());
    const id = setInterval(() => {
      setNowMs(Date.now());
    }, tickMs);
    return () => clearInterval(id);
  }, [isActive, tickMs, job?.job_id, rawStatus]);

  const clockSkewMs =
    job?.server_now != null
      ? (Number(job.server_now) * 1000 - nowMs)
      : 0;
  // Use monotonic wall-clock drift only to align server epoch vs local epoch gently
  const effectiveNowSec = (job?.server_now != null ? nowMs + Math.max(-5000, Math.min(5000, clockSkewMs)) : nowMs) / 1000;

  let queueWaitSec = job?.queue_wait_sec != null ? Number(job.queue_wait_sec) : 0;
  let executionElapsedSec = 0;

  if (rawStatus === 'COMPLETED') {
    if (job?.completed_at && job?.started_at) {
      executionElapsedSec = Math.max(0, Number(job.completed_at) - Number(job.started_at));
    } else if (job?.execution_elapsed_sec != null) {
      executionElapsedSec = Math.max(0, Number(job.execution_elapsed_sec));
    } else if (job?.generation_time_sec != null) {
      executionElapsedSec = Math.max(0, Number(job.generation_time_sec));
    } else if (job?.elapsed_time_sec != null) {
      executionElapsedSec = Math.max(0, Number(job.elapsed_time_sec));
    } else if (fallbackDurationSec != null) {
      executionElapsedSec = Math.max(0, Number(fallbackDurationSec));
    }
    if (job?.started_at && job?.created_at && job?.queue_wait_sec == null) {
      queueWaitSec = Math.max(0, Number(job.started_at) - Number(job.created_at));
    }
  } else if (isTerminalOrPaused) {
    if (job?.completed_at && job?.started_at) {
      executionElapsedSec = Math.max(0, Number(job.completed_at) - Number(job.started_at));
    } else if (job?.execution_elapsed_sec != null) {
      executionElapsedSec = Math.max(0, Number(job.execution_elapsed_sec));
    } else if (job?.elapsed_time_sec != null) {
      executionElapsedSec = Math.max(0, Number(job.elapsed_time_sec));
    } else if (fallbackDurationSec != null) {
      executionElapsedSec = Math.max(0, Number(fallbackDurationSec));
    }
  } else if (isQueued) {
    if (job?.created_at) {
      queueWaitSec = Math.max(0, effectiveNowSec - Number(job.created_at));
    } else if (clientStartMs) {
      queueWaitSec = Math.max(0, (nowMs - Number(clientStartMs)) / 1000);
    }
    executionElapsedSec = 0;
  } else if (isActive) {
    if (job?.started_at) {
      executionElapsedSec = Math.max(0, effectiveNowSec - Number(job.started_at));
      if (job?.created_at && job?.queue_wait_sec == null) {
        queueWaitSec = Math.max(0, Number(job.started_at) - Number(job.created_at));
      }
    } else if (clientStartMs) {
      executionElapsedSec = Math.max(0, (nowMs - Number(clientStartMs)) / 1000);
    } else if (job?.execution_elapsed_sec != null) {
      executionElapsedSec = Math.max(0, Number(job.execution_elapsed_sec));
    }
  }

  const etaObj = job?.eta || {};
  const etaReliable = Boolean(etaObj.reliable && etaObj.estimated_remaining_sec != null);

  let etaRemainingSec = null;
  if (rawStatus === 'COMPLETED') {
    etaRemainingSec = 0;
  } else if (isActive && etaReliable) {
    const srvNow = job?.server_now != null ? Number(job.server_now) : effectiveNowSec;
    const driftSincePoll = Math.max(0, effectiveNowSec - srvNow);
    etaRemainingSec = Math.max(1, Number(etaObj.estimated_remaining_sec) - driftSincePoll);
  }

  const estimatedTotalSec =
    rawStatus === 'COMPLETED'
      ? executionElapsedSec
      : (etaReliable && etaObj.estimated_total_sec != null ? Number(etaObj.estimated_total_sec) : null);

  const rawProgress = Number(job?.progress ?? 0);
  // Never report 100% prior to authoritative COMPLETED confirmation
  const progressPct =
    rawStatus === 'COMPLETED'
      ? 100
      : Math.min(99, Math.max(0, Math.round((rawProgress <= 1 ? rawProgress * 100 : rawProgress) || 0)));

  return {
    status: rawStatus,
    isActive,
    isQueued,
    isTerminalOrPaused,
    phase: job?.current_phase || null,
    queueWaitSec,
    executionElapsedSec,
    totalElapsedSec: queueWaitSec + executionElapsedSec,
    etaRemainingSec,
    estimatedTotalSec,
    etaReliable,
    etaText: !isActive
      ? (rawStatus === 'COMPLETED' ? 'Done' : 'Stopped')
      : etaReliable
        ? `~${formatDurationSec(etaRemainingSec)} left`
        : 'Estimating...',
    etaBasis: etaObj.basis || 'estimating',
    sampleCount: Number(etaObj.sample_count || 0),
    coldWarmMode: job?.cold_warm_mode || etaObj.cold_warm_mode || null,
    modelLoadSec: job?.model_load_sec ?? null,
    progressPct,
  };
}
