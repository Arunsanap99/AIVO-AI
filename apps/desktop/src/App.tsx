import React, { useEffect, useState } from 'react'
import {
  Activity,
  Cpu,
  HardDrive,
  Mic,
  MicOff,
  Play,
  Settings,
  ShieldAlert,
  Square,
  Sun,
  Moon,
  Terminal,
  CheckCircle2,
  XCircle,
  Clock,
} from 'lucide-react'

const API_BASE = 'http://127.0.0.1:8765'

interface TaskItem {
  id: string
  title: string
  instruction: string
  status: string
  result_summary?: string
  error?: string
  created_at: string
}

interface SystemMetrics {
  cpu_percent: number
  ram_used_gb: number
  ram_total_gb: number
  ram_percent: number
  gpu?: {
    name: string
    vram_used_mb: number
    vram_total_mb: number
    utilization_percent: number
  } | null
}

interface ProviderInfo {
  name: string
  configured: boolean
  healthy: boolean
  default_model: string
}

export default function App() {
  const [dark, setDark] = useState(true)
  const [instruction, setInstruction] = useState('')
  const [tasks, setTasks] = useState<TaskItem[]>([])
  const [metrics, setMetrics] = useState<SystemMetrics | null>(null)
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [activeWindow, setActiveWindow] = useState('Unknown')
  const [listening, setListening] = useState(false)
  const [showSettings, setShowSettings] = useState(false)
  const [providerKey, setProviderKey] = useState('')
  const [selectedProvider, setSelectedProvider] = useState('gemini')
  const [backendOnline, setBackendOnline] = useState(false)

  const refreshData = async () => {
    try {
      const [healthRes, tasksRes, metricsRes, provRes] = await Promise.all([
        fetch(`${API_BASE}/health`),
        fetch(`${API_BASE}/api/tasks`),
        fetch(`${API_BASE}/api/system/metrics`),
        fetch(`${API_BASE}/api/providers`),
      ])
      if (healthRes.ok) {
        const h = await healthRes.json()
        setBackendOnline(true)
        setActiveWindow(h.active_window || 'Desktop')
      }
      if (tasksRes.ok) setTasks(await tasksRes.json())
      if (metricsRes.ok) setMetrics(await metricsRes.json())
      if (provRes.ok) {
        const p = await provRes.json()
        setProviders(p.providers || [])
      }
    } catch {
      setBackendOnline(false)
    }
  }

  useEffect(() => {
    refreshData()
    const timer = setInterval(refreshData, 3000)
    const ws = new WebSocket('ws://127.0.0.1:8765/ws/events')
    ws.onmessage = () => {
      refreshData()
    }
    return () => {
      clearInterval(timer)
      ws.close()
    }
  }, [])

  const submitTask = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!instruction.trim()) return
    await fetch(`${API_BASE}/api/tasks`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ instruction }),
    })
    setInstruction('')
    refreshData()
  }

  const handleEmergencyStop = async () => {
    await fetch(`${API_BASE}/api/emergency-stop`, { method: 'POST' })
    setListening(false)
    refreshData()
  }

  const saveApiKey = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!providerKey.trim()) return
    await fetch(`${API_BASE}/api/providers/key`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider: selectedProvider, api_key: providerKey }),
    })
    setProviderKey('')
    refreshData()
  }

  const toggleListening = async () => {
    const endpoint = listening ? '/api/voice/listen/stop' : '/api/voice/listen/start'
    const res = await fetch(`${API_BASE}${endpoint}`, { method: 'POST' })
    if (res.ok) setListening(!listening)
    refreshData()
  }

  const handleConfirmTask = async (taskId: string, approved: boolean) => {
    await fetch(`${API_BASE}/api/tasks/${taskId}/confirm`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ approved }),
    })
    refreshData()
  }

  const bg = dark ? 'bg-zinc-950 text-zinc-100' : 'bg-zinc-50 text-zinc-900'
  const card = dark ? 'bg-zinc-900/80 border-zinc-800' : 'bg-white border-zinc-200'

  return (
    <div className={`min-h-screen ${bg} flex flex-col font-sans transition-colors`}>
      {/* Top Bar */}
      <header className={`border-b ${dark ? 'border-zinc-800' : 'border-zinc-200'} px-6 py-3 flex items-center justify-between`}>
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-lg bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center">
            <Activity className="w-4 h-4 text-emerald-400" />
          </div>
          <div>
            <h1 className="text-base font-semibold tracking-tight">AIVO AI</h1>
            <p className="text-xs text-zinc-400">Think. Speak. Done.</p>
          </div>
          <span className={`ml-3 text-xs px-2 py-0.5 rounded-full ${backendOnline ? 'bg-emerald-500/15 text-emerald-400' : 'bg-rose-500/15 text-rose-400'}`}>
            {backendOnline ? 'Core Online' : 'Core Offline'}
          </span>
        </div>

        <div className="flex items-center gap-2">
          <span className="text-xs text-zinc-400 hidden md:inline mr-2">
            Active: <strong className="text-zinc-200">{activeWindow}</strong>
          </span>
          <button
            onClick={handleEmergencyStop}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-500 text-white text-xs font-medium cursor-pointer"
          >
            <ShieldAlert className="w-3.5 h-3.5" />
            Emergency Stop
          </button>
          <button
            onClick={() => setShowSettings(!showSettings)}
            className={`p-2 rounded-lg border ${card} hover:opacity-80 cursor-pointer`}
            title="Settings"
          >
            <Settings className="w-4 h-4" />
          </button>
          <button
            onClick={() => setDark(!dark)}
            className={`p-2 rounded-lg border ${card} hover:opacity-80 cursor-pointer`}
            title="Toggle Theme"
          >
            {dark ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
          </button>
        </div>
      </header>

      {/* Main Content */}
      <main className="flex-1 max-w-6xl w-full mx-auto p-6 grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Left: Voice & Command Console */}
        <section className="lg:col-span-2 flex flex-col gap-5">
          <div className={`rounded-2xl border ${card} p-6 flex flex-col items-center text-center gap-4`}>
            <button
              onClick={toggleListening}
              className={`w-20 h-20 rounded-full flex items-center justify-center transition-all cursor-pointer ${
                listening
                  ? 'bg-emerald-500 text-zinc-950 shadow-lg shadow-emerald-500/30 scale-105'
                  : 'bg-zinc-800 text-zinc-300 hover:bg-zinc-700'
              }`}
            >
              {listening ? <Mic className="w-8 h-8" /> : <MicOff className="w-8 h-8" />}
            </button>
            <div>
              <p className="text-sm font-medium">
                {listening ? 'Listening for "Hey Aivo!" or command...' : 'Microphone Muted — Click to Listen'}
              </p>
              <p className="text-xs text-zinc-400 mt-1">
                Voice & text instructions run through Aivo Core’s autonomous loop.
              </p>
            </div>

            <form onSubmit={submitTask} className="w-full flex gap-2 mt-2">
              <input
                type="text"
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                placeholder="Tell Aivo what to do (e.g., 'open notepad', 'system status')..."
                className={`flex-1 px-4 py-2.5 rounded-xl border text-sm outline-none ${
                  dark ? 'bg-zinc-950 border-zinc-800 focus:border-emerald-500' : 'bg-zinc-50 border-zinc-300'
                }`}
              />
              <button
                type="submit"
                className="px-4 py-2.5 rounded-xl bg-emerald-500 hover:bg-emerald-400 text-zinc-950 font-medium text-sm flex items-center gap-1.5 cursor-pointer"
              >
                <Play className="w-4 h-4" />
                Run
              </button>
            </form>
          </div>

          {/* Live Task Activity */}
          <div className={`rounded-2xl border ${card} p-5 flex-1`}>
            <div className="flex items-center justify-between mb-4">
              <h2 className="text-sm font-semibold flex items-center gap-2">
                <Terminal className="w-4 h-4 text-emerald-400" />
                Task Activity
              </h2>
              <span className="text-xs text-zinc-400">{tasks.length} recent</span>
            </div>
            <div className="space-y-3 max-h-96 overflow-y-auto pr-1">
              {tasks.length === 0 && (
                <p className="text-xs text-zinc-500 py-8 text-center">No tasks yet. Give Aivo a command above.</p>
              )}
              {tasks.map((t) => (
                <div key={t.id} className={`p-3.5 rounded-xl border ${dark ? 'bg-zinc-950/60 border-zinc-800' : 'bg-zinc-50 border-zinc-200'}`}>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-medium">{t.title}</span>
                    <div className="flex items-center gap-2">
                      {t.status === 'completed' && <CheckCircle2 className="w-4 h-4 text-emerald-400" />}
                      {t.status === 'failed' && <XCircle className="w-4 h-4 text-rose-400" />}
                      {t.status === 'running' && <Clock className="w-4 h-4 text-amber-400 animate-spin" />}
                      <span className="text-xs uppercase tracking-wider text-zinc-400">{t.status}</span>
                      {t.status === 'running' && (
                        <button
                          onClick={() => fetch(`${API_BASE}/api/tasks/${t.id}/cancel`, { method: 'POST' })}
                          className="p-1 rounded hover:bg-zinc-800 text-rose-400 cursor-pointer"
                          title="Cancel"
                        >
                          <Square className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>
                  </div>
                  {(t.result_summary || t.error) && (
                    <p className={`text-xs mt-1.5 ${t.error ? 'text-rose-400' : 'text-zinc-400'}`}>
                      {t.error || t.result_summary}
                    </p>
                  )}
                  {t.status === 'awaiting_confirmation' && (
                    <div className="flex items-center gap-2 mt-2.5">
                      <button
                        onClick={() => handleConfirmTask(t.id, true)}
                        className="px-3 py-1 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-zinc-950 text-xs font-medium cursor-pointer"
                      >
                        Approve Action
                      </button>
                      <button
                        onClick={() => handleConfirmTask(t.id, false)}
                        className="px-3 py-1 rounded-lg bg-rose-600 hover:bg-rose-500 text-white text-xs font-medium cursor-pointer"
                      >
                        Deny
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* Right: Telemetry & Providers */}
        <aside className="flex flex-col gap-5">
          <div className={`rounded-2xl border ${card} p-5`}>
            <h2 className="text-sm font-semibold mb-3 flex items-center gap-2">
              <Cpu className="w-4 h-4 text-emerald-400" />
              Hardware Telemetry
            </h2>
            {metrics ? (
              <div className="space-y-2.5 text-xs">
                <div className="flex justify-between">
                  <span className="text-zinc-400">CPU Load</span>
                  <span>{metrics.cpu_percent}%</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-zinc-400">Memory</span>
                  <span>
                    {metrics.ram_used_gb} / {metrics.ram_total_gb} GB ({metrics.ram_percent}%)
                  </span>
                </div>
                {metrics.gpu && (
                  <div className="flex justify-between">
                    <span className="text-zinc-400">GPU VRAM</span>
                    <span>
                      {metrics.gpu.vram_used_mb} / {metrics.gpu.vram_total_mb} MB
                    </span>
                  </div>
                )}
              </div>
            ) : (
              <p className="text-xs text-zinc-500">Waiting for Core...</p>
            )}
          </div>

          <div className={`rounded-2xl border ${card} p-5`}>
            <h2 className="text-sm font-semibold mb-3 flex items-center gap-2">
              <HardDrive className="w-4 h-4 text-emerald-400" />
              AI Providers (Free-First)
            </h2>
            <div className="space-y-2">
              {providers.map((p) => (
                <div key={p.name} className="flex items-center justify-between text-xs py-1">
                  <div>
                    <span className="font-medium capitalize">{p.name}</span>
                    <span className="block text-[11px] text-zinc-500">{p.default_model}</span>
                  </div>
                  <span
                    className={`px-2 py-0.5 rounded-full ${
                      p.configured ? 'bg-emerald-500/15 text-emerald-400' : 'bg-zinc-800 text-zinc-500'
                    }`}
                  >
                    {p.configured ? 'Ready' : 'Not Set'}
                  </span>
                </div>
              ))}
            </div>
          </div>

          {showSettings && (
            <form onSubmit={saveApiKey} className={`rounded-2xl border ${card} p-5 space-y-3`}>
              <h2 className="text-sm font-semibold">Windows Credential Manager</h2>
              <select
                value={selectedProvider}
                onChange={(e) => setSelectedProvider(e.target.value)}
                className={`w-full px-3 py-2 rounded-lg border text-xs ${
                  dark ? 'bg-zinc-950 border-zinc-800' : 'bg-zinc-50 border-zinc-300'
                }`}
              >
                <option value="gemini">Gemini (Google AI Studio)</option>
                <option value="groq">Groq</option>
                <option value="openrouter">OpenRouter</option>
              </select>
              <input
                type="password"
                value={providerKey}
                onChange={(e) => setProviderKey(e.target.value)}
                placeholder="Paste API key (stored in WinCreds)"
                className={`w-full px-3 py-2 rounded-lg border text-xs ${
                  dark ? 'bg-zinc-950 border-zinc-800' : 'bg-zinc-50 border-zinc-300'
                }`}
              />
              <button
                type="submit"
                className="w-full py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-zinc-950 text-xs font-medium cursor-pointer"
              >
                Save Key Securely
              </button>
            </form>
          )}
        </aside>
      </main>
    </div>
  )
}
