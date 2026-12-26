import { useCallback, useEffect, useRef, useState } from 'react'
import { Layers, Mic, MicOff, Settings, ShieldAlert, Sparkles } from 'lucide-react'
import { AivoOrb, OrbState } from './components/AivoOrb'
import { SettingsModal } from './components/SettingsModal'
import { WorkspaceDrawer } from './components/WorkspaceDrawer'

const API_BASE = 'http://127.0.0.1:8765'

interface TaskItem {
  id: string
  title: string
  instruction: string
  status: string
  result_summary?: string
  error?: string
}

export default function App() {
  const [online, setOnline] = useState(false)
  const [orbState, setOrbState] = useState<OrbState>('idle')
  const [statusText, setStatusText] = useState('Ready to help')
  const [micLevel, setMicLevel] = useState(0)
  const [ttsLevel, setTtsLevel] = useState(0)
  const [listening, setListening] = useState(false)

  const [messages, setMessages] = useState<Array<{ id?: number; role: string; content: string }>>([])
  const [tasks, setTasks] = useState<TaskItem[]>([])
  const [providers, setProviders] = useState<any[]>([])
  const [metrics, setMetrics] = useState<any>(null)
  const [wakeWordEnabled, setWakeWordEnabled] = useState(false)
  const [languageHint, setLanguageHint] = useState('auto')
  const [activeProvider, setActiveProvider] = useState('')
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [workspaceOpen, setWorkspaceOpen] = useState(false)

  const wsRef = useRef<WebSocket | null>(null)
  const listeningRef = useRef(false)
  const orbStateRef = useRef<OrbState>('idle')
  const interruptTimerRef = useRef<number | undefined>(undefined)

  useEffect(() => {
    listeningRef.current = listening
  }, [listening])

  useEffect(() => {
    orbStateRef.current = orbState
  }, [orbState])

  const fetchSnapshot = useCallback(async () => {
    try {
      const [hRes, tRes, cRes, vRes, pRes, mRes] = await Promise.all([
        fetch(`${API_BASE}/health`),
        fetch(`${API_BASE}/api/tasks`),
        fetch(`${API_BASE}/api/conversations`),
        fetch(`${API_BASE}/api/voice/status`),
        fetch(`${API_BASE}/api/providers`),
        fetch(`${API_BASE}/api/system/metrics`),
      ])
      setOnline(hRes.ok)
      if (tRes.ok) setTasks(await tRes.json())
      if (cRes.ok) setMessages(await cRes.json())
      if (vRes.ok) {
        const v = await vRes.json()
        setListening(Boolean(v.listening))
        setWakeWordEnabled(Boolean(v.wake_word_enabled))
        setLanguageHint(v.language_hint || 'auto')
        if (v.tts_provider) setActiveProvider(String(v.tts_provider))
        if (v.speaking) {
          setOrbState('speaking')
          setStatusText('Speaking...')
        } else if (v.listening) {
          setOrbState('listening')
          setStatusText('Listening...')
        }
      }
      if (pRes.ok) {
        const p = await pRes.json()
        setProviders(p.providers || [])
      }
      if (mRes.ok) setMetrics(await mRes.json())
    } catch {
      setOnline(false)
    }
  }, [])

  useEffect(() => {
    fetchSnapshot()
    let disposed = false
    let reconnectTimer: number | undefined

    const connectWs = () => {
      if (disposed) return
      const ws = new WebSocket('ws://127.0.0.1:8765/ws/events')
      wsRef.current = ws
      ws.onopen = () => {
        if (!disposed) setOnline(true)
      }
      ws.onmessage = (ev) => {
        if (disposed) return
        try {
          const data = JSON.parse(ev.data)
          if (data.type === 'audio_level') {
            setMicLevel(data.mic_level || 0)
            setTtsLevel(data.tts_level || 0)
            if (data.speaking) {
              setOrbState('speaking')
            } else if (orbStateRef.current === 'speaking') {
              setOrbState(listeningRef.current ? 'listening' : 'idle')
              setStatusText(listeningRef.current ? 'Listening...' : 'Ready to help')
            }
          } else if (data.type === 'voice_state') {
            if (typeof data.listening === 'boolean') {
              setListening(data.listening)
              listeningRef.current = data.listening
            }
            if (data.tts_provider) setActiveProvider(String(data.tts_provider))
            if (data.error) {
              setOrbState('error')
              setStatusText('Microphone unavailable')
            } else if (data.interrupted) {
              setOrbState('interrupted')
              setStatusText('Interrupted — listening...')
              if (interruptTimerRef.current) window.clearTimeout(interruptTimerRef.current)
              interruptTimerRef.current = window.setTimeout(() => {
                if (orbStateRef.current === 'interrupted') {
                  setOrbState(listeningRef.current ? 'listening' : 'idle')
                  setStatusText(listeningRef.current ? 'Listening...' : 'Ready to help')
                }
              }, 1100)
            } else if (data.speaking) {
              setOrbState('speaking')
              setStatusText('Speaking...')
            } else if (data.muted) {
              setOrbState('muted')
              setStatusText('Muted')
            } else if (data.listening) {
              setOrbState('listening')
              setStatusText('Listening...')
            } else {
              setOrbState(listeningRef.current ? 'listening' : 'idle')
              setStatusText(listeningRef.current ? 'Listening...' : 'Ready to help')
            }
          } else if (data.type === 'orb_state') {
            setOrbState(data.state as OrbState)
            if (data.status_text) setStatusText(data.status_text)
          } else if (data.type === 'ui_action' && data.action === 'open_workspace') {
            setWorkspaceOpen(true)
          } else if (data.type === 'conversation' || data.type === 'task_event' || data.type === 'emergency_stop') {
            fetchSnapshot()
          }
        } catch {
          // ignore
        }
      }
      ws.onclose = () => {
        if (disposed) return
        setOnline(false)
        reconnectTimer = window.setTimeout(connectWs, 3000)
      }
    }

    connectWs()
    const slowPoll = window.setInterval(fetchSnapshot, 15000)
    return () => {
      disposed = true
      window.clearInterval(slowPoll)
      if (reconnectTimer) window.clearTimeout(reconnectTimer)
      if (interruptTimerRef.current) window.clearTimeout(interruptTimerRef.current)
      wsRef.current?.close()
    }
  }, [fetchSnapshot])

  const toggleListening = async () => {
    try {
      const current = listeningRef.current
      const endpoint = current ? '/api/voice/listen/stop' : '/api/voice/listen/start'
      const res = await fetch(`${API_BASE}${endpoint}`, { method: 'POST' })
      const data = await res.json()
      if (data.status === 'error') {
        setOrbState('error')
        setStatusText(data.error || 'Microphone unavailable')
      } else {
        const next = data.status === 'listening' || data.status === 'already_listening'
        setListening(next)
        listeningRef.current = next
        setOrbState(next ? 'listening' : 'muted')
        setStatusText(next ? 'Listening...' : 'Muted')
      }
    } catch {
      setOnline(false)
      setOrbState('error')
      setStatusText('Core offline — retrying...')
    }
  }

  const handleEmergencyStop = async () => {
    await fetch(`${API_BASE}/api/emergency-stop`, { method: 'POST' })
    setListening(false)
    setOrbState('idle')
    setStatusText('Stopped')
    fetchSnapshot()
  }

  const pendingConfirm = tasks.find((t) => t.status === 'awaiting_confirmation')

  return (
    <div className="h-screen w-screen overflow-hidden bg-[#080B10] text-zinc-100 flex flex-col relative select-none">
      <div className="pointer-events-none fixed inset-0 bg-[radial-gradient(circle_at_50%_48%,rgba(0,214,160,0.09),rgba(56,189,248,0.04)_38%,transparent_72%)]" />

      {/* Minimal Header: Logo, Status, Emergency Stop, Settings */}
      <header className="relative z-10 px-6 py-5 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-[#00D6A0] to-[#38BDF8] flex items-center justify-center shadow-lg shadow-[#00D6A0]/20">
            <Sparkles className="w-4 h-4 text-[#080B10]" />
          </div>
          <span className="text-sm font-semibold tracking-wider">AIVO AI</span>
          <span
            className={`w-2 h-2 rounded-full ${online ? 'bg-[#00D6A0] shadow-sm shadow-[#00D6A0]' : 'bg-rose-500'}`}
            title={online ? 'Core Online' : 'Core Offline'}
          />
        </div>

        <div className="flex items-center gap-2.5">
          <button
            onClick={handleEmergencyStop}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-rose-600/85 hover:bg-rose-500 text-white text-xs font-medium transition cursor-pointer"
          >
            <ShieldAlert className="w-3.5 h-3.5" />
            Emergency Stop
          </button>
          <button
            onClick={() => setWorkspaceOpen(true)}
            className="p-2 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 transition cursor-pointer"
            title="Autonomous Workspace"
          >
            <Layers className="w-4 h-4 text-zinc-300" />
          </button>
          <button
            onClick={() => setSettingsOpen(true)}
            className="p-2 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 transition cursor-pointer"
            title="Settings & Panels"
          >
            <Settings className="w-4 h-4 text-zinc-300" />
          </button>
        </div>
      </header>

      {/* Pure Orb-Only Centerpiece */}
      <main className="relative z-10 flex-1 flex flex-col items-center justify-center">
        <AivoOrb
          state={orbState}
          micLevel={micLevel}
          ttsLevel={ttsLevel}
          onClick={toggleListening}
        />
        <p className="mt-3 text-xs tracking-widest uppercase text-zinc-400">{statusText}</p>
        {activeProvider && (
          <p className="mt-1 text-[10px] tracking-wider text-zinc-600">{activeProvider}</p>
        )}

        {/* Minimal Security Confirmation Overlay (only when action requires approval) */}
        {pendingConfirm && (
          <div className="mt-5 px-4 py-2.5 rounded-2xl bg-white/5 border border-white/15 backdrop-blur-xl flex items-center gap-3 text-xs">
            <span className="text-zinc-200 max-w-xs truncate">Approve: {pendingConfirm.title}</span>
            <button
              onClick={() =>
                fetch(`${API_BASE}/api/tasks/${pendingConfirm.id}/confirm`, {
                  method: 'POST',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({ approved: true }),
                }).then(fetchSnapshot)
              }
              className="px-3 py-1 rounded-lg bg-[#00D6A0] text-[#080B10] font-medium cursor-pointer"
            >
              Approve
            </button>
            <button
              onClick={() =>
                fetch(`${API_BASE}/api/tasks/${pendingConfirm.id}/confirm`, {
                  method: 'POST',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({ approved: false }),
                }).then(fetchSnapshot)
              }
              className="px-3 py-1 rounded-lg bg-rose-600 text-white font-medium cursor-pointer"
            >
              Deny
            </button>
          </div>
        )}
      </main>

      {/* Minimal Footer: Single Microphone Control */}
      <footer className="relative z-10 pb-8 flex justify-center">
        <button
          type="button"
          onClick={toggleListening}
          className={`p-4 rounded-full border transition-all cursor-pointer ${
            listening
              ? 'bg-[#00D6A0] text-[#080B10] border-[#00D6A0] shadow-lg shadow-[#00D6A0]/30'
              : 'bg-white/5 text-zinc-300 border-white/10 hover:bg-white/10'
          }`}
          title={listening ? 'Mute Microphone' : 'Start Listening'}
        >
          {listening ? <Mic className="w-5 h-5" /> : <MicOff className="w-5 h-5" />}
        </button>
      </footer>

      <WorkspaceDrawer open={workspaceOpen} onClose={() => setWorkspaceOpen(false)} />
      <SettingsModal
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        providers={providers}
        metrics={metrics}
        tasks={tasks}
        messages={messages}
        wakeWordEnabled={wakeWordEnabled}
        languageHint={languageHint}
        onRefresh={fetchSnapshot}
      />
    </div>
  )
}
