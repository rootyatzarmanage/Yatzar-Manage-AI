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
  AlertTriangle
} from 'lucide-react';

const SINGLE_STAGES = [
  { id: 0, label: 'Input', icon: FileText, desc: 'Identity & Reference' },
  { id: 1, label: 'Research', icon: Search, desc: 'Web Discovery' },
  { id: 2, label: 'Image Approval', icon: CheckCircle, desc: 'Reference Selection' },
  { id: 3, label: '3D Generate', icon: Box, desc: 'Pixal3D Synthesis' },
  { id: 4, label: '3D Approval', icon: Eye, desc: 'Mesh Inspection & QA' },
  { id: 5, label: 'Reference Sheet', icon: Layers, desc: 'Multi-View Spec Sheet' },
];

export default function StageStepper() {
  const {
    currentStage,
    setCurrentStage,
    stageStates,
    pipelineMode,
    setPipelineMode,
    automatedRunState,
    activeProduct,
  } = useProducts();

  const isAutomatedView = pipelineMode === 'automated' || currentStage === 6;
  const isProductAutomatedRunning = Boolean(
    automatedRunState?.isRunning &&
    (!automatedRunState?.activeProductId || automatedRunState.activeProductId === activeProduct?.id)
  );

  const currentAutoStep = automatedRunState?.currentStep || 1;
  const prodModelUrl = activeProduct?.modelUrl;
  const prodDirectModelUrl = activeProduct?.directModelUrl;

  const visibleStages = React.useMemo(() => {
    if (!isAutomatedView) return SINGLE_STAGES;
    const demoSteps = [
      { id: 0, label: 'Input', icon: FileText, desc: 'Product & Reference' },
    ];
    if (currentStage === 1) {
      demoSteps.push({ id: 1, label: 'WF4 View Select', icon: Search, desc: 'Pick 2+ Real Views' });
    }
    demoSteps.push({
      id: 6,
      label: '5-Workflow Demo',
      icon: Sparkles,
      desc: isProductAutomatedRunning
        ? `Running Step ${currentAutoStep}/5`
        : 'WF1–WF5 Side-by-Side',
    });
    if (prodModelUrl || prodDirectModelUrl || currentStage === 5) {
      demoSteps.push({ id: 5, label: 'Reference Sheet', icon: Layers, desc: 'Multi-View Spec Sheet' });
    }
    return demoSteps;
  }, [isAutomatedView, currentStage, isProductAutomatedRunning, currentAutoStep, prodModelUrl, prodDirectModelUrl]);

  return (
    <div className="bg-white dark:bg-[#0E1016] border-b border-[#E4E4E7] dark:border-white/[0.08] px-4 md:px-6 py-2 transition-colors">
      <div className="flex items-center justify-between max-w-6xl mx-auto gap-3">
        <nav className="flex items-center overflow-x-auto gap-1 flex-1 min-w-0">
          {visibleStages.map((stage, idx) => {
            const Icon = stage.icon;
            const isActive = currentStage === stage.id;
            const stateInfo = stage.id === 6
              ? {
                  status: isProductAutomatedRunning ? 'RUNNING' : 'READY',
                  canAccess: true,
                  reason: stage.desc,
                }
              : (stageStates?.[stage.id] || { status: 'READY', canAccess: true, reason: '' });
            const isLocked = !stateInfo.canAccess;
            const isCompleted = stateInfo.status === 'COMPLETED';
            const isRunning = stateInfo.status === 'RUNNING';
            const isFailed = stateInfo.status === 'FAILED';

            return (
              <React.Fragment key={stage.id}>
                <button
                  type="button"
                  disabled={isLocked}
                  onClick={() => !isLocked && setCurrentStage(stage.id)}
                  title={stateInfo.reason || stage.desc}
                  className={`flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium transition-colors whitespace-nowrap ${
                    isActive
                      ? 'bg-[#F4F4F5] dark:bg-white/[0.08] text-[#09090B] dark:text-white'
                      : isLocked
                      ? 'text-[#A1A1AA] dark:text-zinc-600 opacity-60 cursor-not-allowed'
                      : 'text-[#71717A] dark:text-[#9CA3AF] hover:text-[#09090B] dark:hover:text-white hover:bg-[#F8F9FB] dark:hover:bg-white/[0.04] cursor-pointer'
                  }`}
                >
                  {isRunning ? (
                    <Loader2 className="w-3.5 h-3.5 text-brand-500 animate-spin flex-shrink-0" />
                  ) : isFailed ? (
                    <AlertTriangle className="w-3.5 h-3.5 text-rose-500 flex-shrink-0" />
                  ) : isCompleted ? (
                    <CheckCircle className="w-3.5 h-3.5 text-emerald-500 flex-shrink-0" />
                  ) : isLocked ? (
                    <Lock className="w-3 h-3 flex-shrink-0" />
                  ) : (
                    <Icon className={`w-3.5 h-3.5 flex-shrink-0 ${isActive ? 'text-brand-500 dark:text-brand-400' : ''}`} />
                  )}
                  <span>{stage.label}</span>
                </button>

                {idx < visibleStages.length - 1 && (
                  <ChevronRight className="w-3.5 h-3.5 text-[#D4D4D8] dark:text-zinc-700 flex-shrink-0" />
                )}
              </React.Fragment>
            );
          })}
        </nav>

        {/* Minimal Segmented View Toggle */}
        <div className="flex items-center p-0.5 rounded-lg bg-[#F4F4F5] dark:bg-white/[0.06] border border-[#E4E4E7] dark:border-white/[0.08] flex-shrink-0">
          <button
            type="button"
            data-testid="stepper-mode-toggle"
            onClick={() => {
              if (isAutomatedView) {
                setPipelineMode('single');
                if (currentStage === 6) setCurrentStage(0);
              } else {
                setPipelineMode('automated');
                if (currentStage !== 0) setCurrentStage(6);
              }
            }}
            className="px-2.5 py-1 rounded-md text-[11px] font-medium text-[#09090B] dark:text-white hover:bg-white dark:hover:bg-white/[0.08] transition-colors flex items-center gap-1.5 cursor-pointer"
            title={isAutomatedView ? 'Switch to step-by-step Single Pipeline' : 'Switch to 5-Workflow Demo view'}
          >
            <Sparkles className="w-3 h-3 text-brand-500" />
            <span>{isAutomatedView ? 'Single Pipeline' : 'All Workflows'}</span>
          </button>
        </div>
      </div>
    </div>
  );
}
