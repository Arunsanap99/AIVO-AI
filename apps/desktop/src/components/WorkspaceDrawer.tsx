import React, { useEffect, useState } from 'react'
import { Activity, Cpu, GitBranch, HardDrive, Shield, ShieldAlert, Sparkles, X } from 'lucide-react'

const API_BASE = 'http://127.0.0.1:8765'

interface WorkspaceDrawerProps {
  open: boolean
  onClose: () => void
}

export const WorkspaceDrawer: React.FC<WorkspaceDrawerProps> = ({ open, onClose }) => {
  const [storage, setStorage] = useState<any>(null)
  const [metrics, setMetrics] = useState<any>(null)
  const [gitInfo, setGitInfo] = useState<any>(null)
  const [guardian, setGuardian] = useState<any>(null)
  const [skills, setSkills] = useState<any[]>([])
  const [offlineQueue, setOfflineQueue] = useState<any[]>([])
  const [objective, setObjective] = useState('')
  const [plan, setPlan] = useState<any>(null)
  const [loadingPlan, setLoadingPlan] = useState(false)

  useEffect(() => {
    if (!open) return
    const load = async () => {
      try {
        const [sRes, mRes, gRes, secRes, skRes, qRes] = await Promise.all([
          fetch(`${API_BASE}/api/system/storage`),
          fetch(`${API_BASE}/api/system/metrics`),
          fetch(`${API_BASE}/api/developer/git`),
          fetch(`${API_BASE}/api/security/guardian`),
          fetch(`${API_BASE}/api/skills`),
          fetch(`${API_BASE}/api/offline/queue`),
        ])
        if (sRes.ok) setStorage(await sRes.json())
        if (mRes.ok) setMetrics(await mRes.json())
        if (gRes.ok) setGitInfo(await gRes.json())
        if (secRes.ok) setGuardian(await secRes.json())
        if (skRes.ok) setSkills(await skRes.json())
        if (qRes.ok) setOfflineQueue(await qRes.json())
      } catch {
        // backend offline
      }
    }
    load()
  }, [open])

  if (!open) return null

  const runPlanner = async () => {
    if (!objective.trim()) return
    setLoadingPlan(true)
    try {
      const res = await fetch(`${API_BASE}/api/cognitive/plan`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ objective }),
      })
      if (res.ok) setPlan(await res.json())
    } finally {
      setLoadingPlan(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/60 backdrop-blur-sm">
      <div className="w-full max-w-md h-full bg-[#0C1017] border-l border-white/10 p-5 flex flex-col gap-4 overflow-y-auto text-zinc-200 text-xs">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-[#00D6A0]" />
            <h2 className="text-sm font-semibold tracking-wide">Autonomous Workspace</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg bg-white/5 hover:bg-white/10 cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Resource & Storage Monitor */}
        <section className="p-3 rounded-xl bg-white/5 border border-white/10 space-y-2">
          <div className="flex items-center gap-2 text-zinc-300 font-medium">
            <HardDrive className="w-3.5 h-3.5 text-[#38BDF8]" />
            <span>Storage &amp; Resources</span>
          </div>
          {storage && (
            <div className="grid grid-cols-2 gap-2">
              <div className={`p-2 rounded-lg ${storage.c_critical ? 'bg-rose-500/20 text-rose-200' : 'bg-white/5'}`}>
                C: {storage.c_free_gb} GB free {storage.c_critical ? '(CRITICAL)' : ''}
              </div>
              <div className="p-2 rounded-lg bg-white/5">
                D: {storage.d_free_gb} GB free
              </div>
            </div>
          )}
          {metrics && (
            <div className="flex items-center gap-3 text-zinc-400">
              <Cpu className="w-3.5 h-3.5" />
              <span>CPU {metrics.cpu_percent}% | RAM {metrics.ram_percent}%</span>
            </div>
          )}
        </section>

        {/* Guardian & VoiceLock Status */}
        <section className="p-3 rounded-xl bg-white/5 border border-white/10 space-y-1.5">
          <div className="flex items-center gap-2 text-zinc-300 font-medium">
            <Shield className="w-3.5 h-3.5 text-[#00D6A0]" />
            <span>Guardian &amp; VoiceLock</span>
          </div>
          {guardian ? (
            <div className="text-zinc-400 space-y-1">
              <div>Guardian: {guardian.enabled ? 'Enabled' : 'Permissive'} | Smart Sleep: {guardian.smart_sleep_active ? 'Active' : 'Off'}</div>
              <div>ASV Engine: {guardian.voice_auth?.asv_engine} | Encryption: {guardian.voice_auth?.encryption}</div>
            </div>
          ) : (
            <div className="text-zinc-500">Connecting...</div>
          )}
        </section>

        {/* Cognitive Planner */}
        <section className="p-3 rounded-xl bg-white/5 border border-white/10 space-y-2">
          <div className="flex items-center gap-2 text-zinc-300 font-medium">
            <Activity className="w-3.5 h-3.5 text-[#38BDF8]" />
            <span>Autonomous Task Planner</span>
          </div>
          <div className="flex gap-2">
            <input
              value={objective}
              onChange={(e) => setObjective(e.target.value)}
              placeholder="Describe objective..."
              className="flex-1 px-2.5 py-1.5 rounded-lg bg-black/40 border border-white/10 outline-none focus:border-[#00D6A0]"
            />
            <button
              type="button"
              onClick={runPlanner}
              disabled={loadingPlan}
              className="px-3 py-1.5 rounded-lg bg-[#00D6A0] text-[#080B10] font-medium cursor-pointer disabled:opacity-50"
            >
              {loadingPlan ? '...' : 'Plan'}
            </button>
          </div>
          {plan && (
            <div className="space-y-1 pt-1">
              <div className="text-[#00D6A0]">Intent: {plan.intent} ({plan.steps?.length || 0} steps)</div>
              {(plan.steps || []).map((s: any) => (
                <div key={s.step_id} className="p-1.5 rounded bg-black/30 border border-white/5">
                  <span className="text-zinc-400 mr-1">{s.step_id}.</span>
                  {s.description}
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Skills & Offline Queue */}
        <section className="p-3 rounded-xl bg-white/5 border border-white/10 space-y-1.5">
          <div className="text-zinc-300 font-medium">Skills ({skills.length}) &amp; Offline Queue ({offlineQueue.length})</div>
          <div className="text-zinc-400">
            {skills.length === 0 ? 'No verified skills yet.' : skills.slice(0, 4).map((sk) => sk.name).join(', ')}
          </div>
          {offlineQueue.length > 0 && (
            <div className="text-amber-300/90 text-[11px]">
              Queued offline: {offlineQueue.slice(0, 3).map((q) => q.instruction).join(' | ')}
            </div>
          )}
        </section>

        {/* Git Checkpoints */}
        <section className="p-3 rounded-xl bg-white/5 border border-white/10 space-y-1.5">
          <div className="flex items-center gap-2 text-zinc-300 font-medium">
            <GitBranch className="w-3.5 h-3.5 text-[#00D6A0]" />
            <span>Git Checkpoints</span>
          </div>
          <pre className="whitespace-pre-wrap text-[10px] text-zinc-400 bg-black/30 p-2 rounded-lg max-h-40 overflow-y-auto">
            {gitInfo?.recent_commits || 'Loading...'}
          </pre>
        </section>

        <button
          type="button"
          onClick={() => fetch(`${API_BASE}/api/emergency-stop`, { method: 'POST' })}
          className="mt-auto flex items-center justify-center gap-2 py-2 rounded-xl bg-rose-600/85 hover:bg-rose-500 text-white font-medium cursor-pointer"
        >
          <ShieldAlert className="w-4 h-4" />
          Emergency Stop
        </button>
      </div>
    </div>
  )
}
