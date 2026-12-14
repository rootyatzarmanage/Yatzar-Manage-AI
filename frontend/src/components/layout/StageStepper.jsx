import React from 'react';
import { useProducts } from '../../context/productContextCore';
import { 
  FileText, 
  Search, 
  CheckCircle, 
  Box, 
  Eye, 
  ChevronRight,
  Sparkles,
  Layers,
  Lock,
  Loader2,
  AlertTriangle,
  MinusCircle
} from 'lucide-react';

const STAGES = [
  { id: 0, label: 'Input', icon: FileText, desc: 'Identity & Reference' },
  { id: 1, label: 'Research', icon: Search, desc: 'Web Discovery' },
  { id: 2, label: 'Image Approval', icon: CheckCircle, desc: 'Reference Selection' },
  { id: 3, label: '3D Generate', icon: Box, desc: 'Pixal3D Synthesis' },
  { id: 4, label: '3D Approval', icon: Eye, desc: 'Mesh Inspection & QA' },
  { id: 5, label: 'Reference Sheet', icon: Layers, desc: 'Multi-View Spec Sheet' },
  { id: 6, label: '4-Workflow Demo', icon: Sparkles, desc: 'Live Comparison' },
];

export default function StageStepper() {
  const { currentStage, setCurrentStage, stageStates } = useProducts();

  const getStatusBadge = (status) => {
    switch (status) {
      case 'COMPLETED':
        return { text: 'Done', color: 'text-emerald-600 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-950/40 border-emerald-200 dark:border-emerald-800' };
      case 'RUNNING':
        return { text: 'Running', color: 'text-blue-600 dark:text-blue-400 bg-blue-50 dark:bg-blue-950/40 border-blue-200 dark:border-blue-800 animate-pulse' };
      case 'FAILED':
        return { text: 'Failed', color: 'text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-950/40 border-rose-200 dark:border-rose-800' };
      case 'BYPASSED':
        return { text: 'Bypassed', color: 'text-slate-400 dark:text-slate-500 bg-slate-50 dark:bg-slate-900/40 border-slate-200 dark:border-slate-800' };
      case 'LOCKED':
        return { text: 'Locked', color: 'text-slate-400 dark:text-slate-500 bg-slate-100 dark:bg-slate-800/40 border-slate-200 dark:border-slate-700' };
      case 'READY':
      default:
        return { text: 'Ready', color: 'text-brand-600 dark:text-brand-400 bg-brand-50 dark:bg-brand-950/40 border-brand-200 dark:border-brand-800' };
    }
  };

  return (
    <div className="bg-white dark:bg-[#0E172E] border-b border-[#E2E8F0] dark:border-[#1E2C52] px-4 md:px-6 py-2.5 transition-colors">
      <div className="flex items-center justify-between max-w-6xl mx-auto overflow-x-auto gap-1">
        {STAGES.map((stage, idx) => {
          const Icon = stage.icon;
          const isActive = currentStage === stage.id;
          const stateInfo = stageStates?.[stage.id] || { status: 'READY', canAccess: true, reason: '' };
          const isLocked = !stateInfo.canAccess;
          const isCompleted = stateInfo.status === 'COMPLETED';
          const isRunning = stateInfo.status === 'RUNNING';
          const isFailed = stateInfo.status === 'FAILED';
          const isBypassed = stateInfo.status === 'BYPASSED';
          const badge = getStatusBadge(stateInfo.status);

          return (
            <React.Fragment key={stage.id}>
              <button
                type="button"
                disabled={isLocked}
                onClick={() => !isLocked && setCurrentStage(stage.id)}
                title={stateInfo.reason || stage.desc}
                className={`flex items-center gap-2 px-3 py-1.5 rounded-xl text-xs font-semibold transition-all group whitespace-nowrap relative ${
                  isActive
                    ? 'bg-brand-50 dark:bg-brand-500/15 text-brand-600 dark:text-brand-400 border border-brand-200 dark:border-brand-500/30 shadow-xs ring-1 ring-brand-500/20'
                    : isLocked
                    ? 'text-slate-400 dark:text-slate-600 opacity-60 cursor-not-allowed hover:bg-transparent'
                    : isCompleted
                    ? 'text-emerald-700 dark:text-emerald-400 hover:bg-[#F8FAFC] dark:hover:bg-[#131E3D] cursor-pointer'
                    : 'text-[#64748B] dark:text-[#8D9CB8] hover:bg-[#F8FAFC] dark:hover:bg-[#131E3D] cursor-pointer'
                }`}
              >
                <div
                  className={`w-6 h-6 rounded-full flex items-center justify-center transition-colors flex-shrink-0 ${
                    isActive
                      ? 'bg-brand-500 text-white'
                      : isRunning
                      ? 'bg-blue-500 text-white animate-spin'
                      : isFailed
                      ? 'bg-rose-500 text-white'
                      : isCompleted
                      ? 'bg-emerald-500 text-white'
                      : isLocked
                      ? 'bg-slate-200 dark:bg-slate-800 text-slate-400 dark:text-slate-600'
                      : isBypassed
                      ? 'bg-slate-100 dark:bg-slate-800 text-slate-400'
                      : 'bg-[#F1F5F9] dark:bg-[#0F1832] text-[#64748B] dark:text-[#8D9CB8]'
                  }`}
                >
                  {isRunning ? (
                    <Loader2 className="w-3.5 h-3.5" />
                  ) : isFailed ? (
                    <AlertTriangle className="w-3.5 h-3.5" />
                  ) : isCompleted ? (
                    <CheckCircle className="w-3.5 h-3.5 stroke-[2.5]" />
                  ) : isLocked ? (
                    <Lock className="w-3 h-3" />
                  ) : isBypassed ? (
                    <MinusCircle className="w-3.5 h-3.5" />
                  ) : (
                    <Icon className="w-3.5 h-3.5" />
                  )}
                </div>

                <div className="text-left">
                  <div className="font-semibold flex items-center gap-1.5 leading-none">
                    <span>{stage.label}</span>
                    <span className={`text-[9px] font-bold px-1.5 py-0.2 rounded border ${badge.color}`}>
                      {badge.text}
                    </span>
                    {isActive && (
                      <span className="w-1.5 h-1.5 rounded-full bg-brand-500 animate-ping"></span>
                    )}
                  </div>
                  <p className="text-[10px] text-slate-400 dark:text-slate-500 font-normal leading-tight mt-0.5 truncate max-w-[120px]">
                    {stateInfo.reason ? stateInfo.reason.replace('Locked: ', '') : stage.desc}
                  </p>
                </div>
              </button>

              {idx < STAGES.length - 1 && (
                <ChevronRight className="w-3.5 h-3.5 text-[#CBD5E1] dark:text-[#1E2C52] flex-shrink-0 mx-0.5" />
              )}
            </React.Fragment>
          );
        })}
      </div>
    </div>
  );
}
