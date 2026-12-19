import React from 'react';
import { useProducts } from '../../context/productContextCore';
import {
  Search,
  Moon,
  Sun,
  Bell,
  Box,
  User,
} from 'lucide-react';
import { POLLING_ACTIVE_STATUSES } from '../../utils/automatedRunner';

export default function Header() {
  const { darkMode, toggleDarkMode, searchQuery, setSearchQuery, notifications = [], dismissNotification } = useProducts();
  const [notifOpen, setNotifOpen] = React.useState(false);

  return (
    <header className="sticky top-0 z-40 flex items-center justify-between h-14 px-5 bg-white border-b border-[#E4E4E7] dark:bg-[#0E1016] dark:border-white/[0.08] transition-colors">
      {/* Brand Identity */}
      <div className="flex items-center gap-2.5">
        <div className="w-8 h-8 rounded-lg bg-[#09090B] dark:bg-white flex items-center justify-center text-white dark:text-[#09090B]">
          <Box className="w-4 h-4 stroke-[2.2]" />
        </div>
        <div className="flex items-baseline gap-2">
          <h1 className="text-sm font-semibold tracking-tight text-[#09090B] dark:text-white">
            Yatzar Studio
          </h1>
          <span className="hidden sm:inline text-[11px] font-medium text-[#71717A] dark:text-[#9CA3AF]">
            2D → 3D
          </span>
        </div>
      </div>

      {/* Global Search Bar */}
      <div className="hidden md:flex items-center flex-1 max-w-sm mx-6">
        <div className="relative w-full">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-[#71717A]" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Filter products..."
            className="w-full pl-8 pr-10 py-1.5 text-xs bg-[#F4F4F5] dark:bg-[#161922] border border-transparent focus:border-[#D4D4D8] dark:focus:border-white/15 rounded-lg text-[#09090B] dark:text-white placeholder-[#71717A] focus:outline-none focus:bg-white dark:focus:bg-[#12151D] transition-all"
          />
          <kbd className="hidden lg:inline-block absolute right-2.5 top-1/2 -translate-y-1/2 text-[10px] font-medium text-[#71717A] px-1 py-0.2 rounded border border-[#E4E4E7] dark:border-white/10">
            ⌘K
          </kbd>
        </div>
      </div>

      {/* Right Controls */}
      <div className="flex items-center gap-2">
        <ActiveJobsWidget />

        <button
          onClick={toggleDarkMode}
          type="button"
          aria-label={darkMode ? "Switch to Light Mode" : "Switch to Dark Mode"}
          title={darkMode ? "Light Mode" : "Dark Mode"}
          className="p-2 rounded-lg text-[#71717A] hover:text-[#09090B] dark:text-[#9CA3AF] dark:hover:text-white hover:bg-[#F4F4F5] dark:hover:bg-white/[0.06] cursor-pointer transition-colors"
        >
          {darkMode ? (
            <Sun className="w-4 h-4 text-amber-400" />
          ) : (
            <Moon className="w-4 h-4" />
          )}
        </button>

        {/* Notifications */}
        <div className="relative">
          <button
            type="button"
            onClick={() => setNotifOpen((prev) => !prev)}
            aria-label={`Notifications (${notifications.length})`}
            aria-expanded={notifOpen}
            className="p-2 relative rounded-lg text-[#71717A] hover:text-[#09090B] dark:text-[#9CA3AF] dark:hover:text-white hover:bg-[#F4F4F5] dark:hover:bg-white/[0.06] transition-colors cursor-pointer"
          >
            <Bell className="w-4 h-4" />
            {notifications.length > 0 && (
              <span className="absolute top-1.5 right-1.5 w-1.5 h-1.5 bg-brand-500 rounded-full"></span>
            )}
          </button>

          {notifOpen && (
            <div className="absolute right-0 mt-2 w-80 bg-white dark:bg-[#12151D] border border-[#E4E4E7] dark:border-white/10 rounded-xl shadow-xl z-50 p-3 space-y-2">
              <div className="flex items-center justify-between pb-2 border-b border-[#E4E4E7] dark:border-white/[0.08]">
                <span className="text-[11px] font-semibold uppercase tracking-wider text-[#71717A]">
                  Notices
                </span>
                <span className="text-[10px] font-medium px-1.5 py-0.5 rounded bg-[#F4F4F5] dark:bg-white/[0.06] text-[#52525B] dark:text-[#D4D4D8]">
                  {notifications.length}
                </span>
              </div>
              {notifications.length === 0 ? (
                <p className="text-xs text-[#71717A] py-3 text-center">
                  No notices
                </p>
              ) : (
                <div className="space-y-1.5 max-h-60 overflow-y-auto">
                  {notifications.map((n) => (
                    <div
                      key={n.id}
                      className="p-2 rounded-lg bg-[#F8F9FB] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.06] flex items-start justify-between gap-2 text-[11px]"
                    >
                      <span className="text-[#09090B] dark:text-slate-200">{n.message}</span>
                      <button
                        type="button"
                        onClick={() => dismissNotification(n.id)}
                        className="text-[#71717A] hover:text-[#09090B] dark:hover:text-white px-1 cursor-pointer"
                        aria-label="Dismiss notice"
                      >
                        ✕
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        <div className="h-5 w-px bg-[#E4E4E7] dark:bg-white/[0.08] mx-1"></div>

        {/* User Profile */}
        <div className="flex items-center gap-2 pl-1">
          <div className="w-7 h-7 rounded-full bg-[#F4F4F5] dark:bg-white/[0.08] border border-[#E4E4E7] dark:border-white/10 flex items-center justify-center text-[#52525B] dark:text-[#D4D4D8]">
            <User className="w-3.5 h-3.5" />
          </div>
          <span className="hidden xl:block text-xs font-medium text-[#09090B] dark:text-white">
            Sanjay
          </span>
        </div>
      </div>
    </header>
  );
}

function ActiveJobsWidget() {
  const { researchJobs, reconstructionJobs, products, selectProduct } = useProducts();
  const [isOpen, setIsOpen] = React.useState(false);

  const activeResearch = Object.values(researchJobs || {}).filter(
    j => j && POLLING_ACTIVE_STATUSES.has(String(j.status || '').toUpperCase())
  );
  const activeReconstruct = Object.values(reconstructionJobs || {}).filter(
    j => j && POLLING_ACTIVE_STATUSES.has(String(j.status || '').toUpperCase())
  );

  const totalActive = activeResearch.length + activeReconstruct.length;

  if (totalActive === 0) return null;

  return (
    <div className="relative">
      <button
        onClick={() => setIsOpen(!isOpen)}
        className="flex items-center gap-2 px-3 py-1.5 text-xs font-semibold rounded-xl bg-brand-50 dark:bg-brand-500/20 text-brand-600 dark:text-brand-300 border border-brand-200 dark:border-brand-500/30 hover:bg-brand-100 transition-colors shadow-xs"
      >
        <div className="w-2 h-2 rounded-full bg-brand-500 animate-ping"></div>
        <span>Active Jobs ({totalActive})</span>
      </button>

      {isOpen && (
        <div className="absolute right-0 mt-2 w-72 bg-white dark:bg-[#0E172E] border border-[#CBD5E1] dark:border-[#1E2C52] rounded-2xl shadow-xl z-50 p-3 space-y-2">
          <div className="flex items-center justify-between pb-2 border-b border-[#E2E8F0] dark:border-[#1E2C52]">
            <span className="text-xs font-bold uppercase tracking-wider text-[#64748B] dark:text-[#8D9CB8]">
              Background Jobs
            </span>
            <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-brand-500/10 text-brand-500">
              {totalActive} Running
            </span>
          </div>

          <div className="space-y-1.5 max-h-60 overflow-y-auto">
            {activeResearch.map(job => {
              const prod = products.find(p => p.id === job.product_id);
              const pName = prod?.name || job.product_id;
              const pct = Math.round((job.progress || 0) * 100);

              return (
                <div
                  key={job.product_id}
                  onClick={() => {
                    selectProduct(job.product_id);
                    setIsOpen(false);
                  }}
                  className="p-2 rounded-xl bg-[#F8FAFC] dark:bg-[#131E3D] hover:bg-brand-50 dark:hover:bg-brand-500/10 cursor-pointer border border-[#E2E8F0] dark:border-[#1E2C52] transition-colors"
                >
                  <div className="flex items-center justify-between text-xs font-semibold text-[#1C2434] dark:text-white">
                    <span className="truncate max-w-[140px]">{pName}</span>
                    <span className="text-brand-600 dark:text-brand-400 font-bold">{pct}%</span>
                  </div>
                  <div className="flex items-center justify-between mt-1 text-[10px] text-[#64748B] dark:text-[#8D9CB8]">
                    <span>Research • {job.status}</span>
                    <span>{job.current_phase || 'Searching...'}</span>
                  </div>
                </div>
              );
            })}

            {activeReconstruct.map(job => {
              const prod = products.find(p => p.id === job.product_id);
              const pName = prod?.name || job.product_id;

              return (
                <div
                  key={job.product_id}
                  onClick={() => {
                    selectProduct(job.product_id);
                    setIsOpen(false);
                  }}
                  className="p-2 rounded-xl bg-[#F8FAFC] dark:bg-[#131E3D] hover:bg-brand-50 dark:hover:bg-brand-500/10 cursor-pointer border border-[#E2E8F0] dark:border-[#1E2C52] transition-colors"
                >
                  <div className="flex items-center justify-between text-xs font-semibold text-[#1C2434] dark:text-white">
                    <span className="truncate max-w-[140px]">{pName}</span>
                    <span className="text-amber-500 font-bold">
                      {job.status === 'RECONSTRUCTING' ? 'GPU ACTIVE' : `QUEUED (#${job.queue_position || 1})`}
                    </span>
                  </div>
                  <div className="flex items-center justify-between mt-1 text-[10px] text-[#64748B] dark:text-[#8D9CB8]">
                    <span>Pixal3D 3D Engine</span>
                    <span>{job.status}</span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
