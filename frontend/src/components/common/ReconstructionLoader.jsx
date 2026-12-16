import React from 'react';
import ExecutionTimerBadge from './ExecutionTimerBadge';

const PIPELINE_STEPS = [
  { key: 'prep', label: 'Segment & Camera' },
  { key: 'sparse', label: 'Sparse Voxels' },
  { key: 'mesh', label: '3D Mesh DiT' },
  { key: 'pbr', label: 'PBR & GLB' },
];

function resolveActiveStepIndex(phaseText, progressVal) {
  const txt = String(phaseText || '').toLowerCase();
  if (/export|clean|finaliz|texture|uv|bake|pbr|mesh/.test(txt)) return 3;
  if (/shape|upsample|high-resolution|1536|1024|cascade|decode_mesh/.test(txt)) return 2;
  if (/sparse|dino|voxel|proj_shape|sample_ss|coords/.test(txt)) return 1;
  if (/moge|camera|segment|alpha|prep|queue|load/.test(txt)) return 0;

  const p = Number(progressVal || 0);
  if (p >= 0.85) return 3;
  if (p >= 0.50) return 2;
  if (p >= 0.25) return 1;
  return 0;
}

export default function ReconstructionLoader({
  title = 'Reconstructing 3D Geometry...',
  subtitle = 'Pixal3D Neural Pipeline',
  currentPhase = null,
  progress = null,
  job = null,
  statusOverride = 'RUNNING',
  fallbackDurationSec = null,
  accent = 'blue', // 'blue' | 'emerald' | 'purple'
  compact = false,
}) {
  const activeStep = resolveActiveStepIndex(currentPhase || job?.current_phase, progress ?? job?.progress);

  const palette = accent === 'emerald'
    ? {
        faceBorder: 'border-emerald-400/70 bg-emerald-500/10',
        coreDot: 'bg-emerald-400',
        activePill: 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-300 border-emerald-400/50',
        donePill: 'bg-emerald-500 text-white border-emerald-500',
        lineDone: 'bg-emerald-500',
      }
    : accent === 'purple'
    ? {
        faceBorder: 'border-purple-400/70 bg-purple-500/10',
        coreDot: 'bg-purple-400',
        activePill: 'bg-purple-500/15 text-purple-700 dark:text-purple-300 border-purple-400/50',
        donePill: 'bg-purple-500 text-white border-purple-500',
        lineDone: 'bg-purple-500',
      }
    : {
        faceBorder: 'border-sky-400/70 bg-sky-500/10',
        coreDot: 'bg-sky-400',
        activePill: 'bg-sky-500/15 text-sky-700 dark:text-sky-300 border-sky-400/50',
        donePill: 'bg-sky-500 text-white border-sky-500',
        lineDone: 'bg-sky-500',
      };

  const cubeSize = compact ? 42 : 56;
  const half = cubeSize / 2;

  return (
    <div className={`flex flex-col items-center justify-center text-center w-full ${compact ? 'py-5 px-4 space-y-4' : 'py-6 px-6 space-y-5'}`}>
      {/* Isometric Rotating 3D Wireframe Cube */}
      <div className="relative flex items-center justify-center" style={{ height: cubeSize + 24, perspective: '420px' }}>
        <div
          className="yatzar-cube-3d relative"
          style={{ width: cubeSize, height: cubeSize, transformStyle: 'preserve-3d' }}
        >
          {[
            `translateZ(${half}px)`,
            `rotateY(180deg) translateZ(${half}px)`,
            `rotateY(90deg) translateZ(${half}px)`,
            `rotateY(-90deg) translateZ(${half}px)`,
            `rotateX(90deg) translateZ(${half}px)`,
            `rotateX(-90deg) translateZ(${half}px)`,
          ].map((tf, idx) => (
            <div
              key={idx}
              className={`absolute inset-0 rounded-md border ${palette.faceBorder} backdrop-blur-[1px]`}
              style={{ transform: tf }}
            />
          ))}
          {/* Center glowing core point */}
          <div
            className={`absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 w-2.5 h-2.5 rounded-full ${palette.coreDot} shadow-lg animate-pulse`}
          />
        </div>
      </div>

      {/* Phase Title & Subtitle */}
      <div className="space-y-1 max-w-md">
        <p className={`${compact ? 'text-xs' : 'text-sm'} font-bold text-[#1C2434] dark:text-white`}>
          {currentPhase || job?.current_phase || title}
        </p>
        <p className="text-[11px] font-mono text-[#64748B] dark:text-[#94A3B8]">
          {subtitle}
        </p>
      </div>

      {/* Simple 4-Stage Pipeline Indicator */}
      <div className="w-full max-w-md grid grid-cols-4 gap-1.5">
        {PIPELINE_STEPS.map((st, idx) => {
          const isDone = idx < activeStep;
          const isCurr = idx === activeStep;
          return (
            <div key={st.key} className="space-y-1">
              <div className="h-1.5 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
                <div
                  className={`h-full rounded-full transition-all duration-500 ${
                    isDone ? `${palette.lineDone} w-full` : isCurr ? `${palette.lineDone} w-2/3 animate-pulse` : 'w-0'
                  }`}
                />
              </div>
              <span
                className={`block text-[10px] font-semibold truncate ${
                  isCurr
                    ? 'text-[#1C2434] dark:text-white'
                    : isDone
                    ? 'text-emerald-600 dark:text-emerald-400'
                    : 'text-slate-400 dark:text-slate-500'
                }`}
              >
                {st.label}
              </span>
            </div>
          );
        })}
      </div>

      {/* Authoritative Elapsed & Stage Timer */}
      <ExecutionTimerBadge
        compact={compact}
        job={job}
        statusOverride={statusOverride}
        fallbackDurationSec={fallbackDurationSec}
        className="w-full max-w-md text-left"
      />
    </div>
  );
}
