import React, { useCallback, useEffect, useRef, useState } from 'react'
import {
  Mic,
  MicOff,
  Send,
  Settings,
  ShieldAlert,
  Pause,
  Play,
  Square,
  Radio,
  Sparkles,
} from 'lucide-react'
import { AivoOrb, OrbState } from './components/AivoOrb'
import { SettingsModal } from './components/SettingsModal'

const API_BASE = 'http://127.0.0.1:8765'

interface TaskItem {
  id: string
  title: string
  instruction: string
  status: string
  result_summary?: string
  error?: string
}

interface ConversationMsg {
  id?: number
  role: 'user' | 'assistant'
  content: string
}

export default function App() {
  const [online, setOnline] = useState(false)
  const [orbState, setOrbState] = useState<OrbState>('idle')
  const [statusText, setStatusText] = useState('Ready to help')
  const [micLevel, setMicLevel] = useState(0)
  const [ttsLevel, setTtsLevel] = useState(0)
  const [listening, setListening] = useState(false)
  const [pttActive, setPttActive] = useState(false)

  const [input, setInput] = useState('')
  const [messages, setMessages] = useState<ConversationMsg[]>([])
  const [tasks, setTasks] = useState<TaskItem[]>([])
  const [providers, setProviders] = useState<any[]>([])
  const [metrics, setMetrics] = useState<any>(null)
  const [wakeWordEnabled, setWakeWordEnabled] = useState(false)
  const [languageHint, setLanguageHint] = useState('auto')
  const [settingsOpen, setSettingsOpen] = useState(false)

  const wsRef = useRef<WebSocket | null>(null)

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
      if (cRes.ok) {
        const convs = await cRes.json()
        setMessages(convs.slice(0, 6).reverse())
      }
      if (vRes.ok) {
        const v = await vRes.json()
        setListening(Boolean(v.listening))
        setWakeWordEnabled(Boolean(v.wake_word_enabled))
        setLanguageHint(v.language_hint || 'auto')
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
    let reconnectTimer: number | undefined

    const connectWs = () => {
      const ws = new WebSocket('ws://127.0.0.1:8765/ws/events')
      wsRef.current = ws
      ws.onopen = () => setOnline(true)
      ws.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data)
          if (data.type === 'audio_level') {
            setMicLevel(data.mic_level || 0)
            setTtsLevel(data.tts_level || 0)
            if (data.speaking) setOrbState('speaking')
          } else if (data.type === 'voice_state') {
            if (data.error) {
              setOrbState('error')
              setStatusText('Microphone unavailable')
            } else if (data.speaking) {
              setOrbState('speaking')
              setStatusText('Speaking...')
            } else if (data.listening) {
              setOrbState('listening')
              setStatusText('Listening...')
            } else {
              setOrbState('idle')
              setStatusText('Ready to help')
            }
          } else if (data.type === 'orb_state') {
            setOrbState(data.state as OrbState)
            if (data.status_text) setStatusText(data.status_text)
          } else if (data.type === 'conversation' || data.type === 'task_event' || data.type === 'emergency_stop') {
            fetchSnapshot()
          }
        } catch {
          // ignore malformed frames
        }
      }
      ws.onclose = () => {
        setOnline(false)
        reconnectTimer = window.setTimeout(connectWs, 3000)
      }
    }

    connectWs()
    const slowPoll = window.setInterval(fetchSnapshot, 12000)
    return () => {
      window.clearInterval(slowPoll)
      if (reconnectTimer) window.clearTimeout(reconnectTimer)
      wsRef.current?.close()
    }
  }, [fetchSnapshot])

  const toggleListening = async () => {
    const endpoint = listening ? '/api/voice/listen/stop' : '/api/voice/listen/start'
    const res = await fetch(`${API_BASE}${endpoint}`, { method: 'POST' })
    const data = await res.json()
    if (data.status === 'error') {
      setOrbState('error')
      setStatusText(data.error || 'Microphone unavailable')
    } else {
      const next = !listening
      setListening(next)
      setOrbState(next ? 'listening' : 'muted')
      setStatusText(next ? 'Listening...' : 'Ready to help')
    }
  }

  const startPtt = async () => {
    setPttActive(true)
    setOrbState('listening')
    setStatusText('Listening (Push-to-Talk)...')
    await fetch(`${API_BASE}/api/voice/ptt/start`, { method: 'POST' })
  }

  const stopPtt = async () => {
    if (!pttActive) return
    setPttActive(false)
    setOrbState('thinking')
    setStatusText('Understanding...')
    await fetch(`${API_BASE}/api/voice/ptt/stop`, { method: 'POST' })
    fetchSnapshot()
  }

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault()
    const text = input.trim()
    if (!text) return
    setInput('')
    setOrbState('thinking')
    setStatusText('Understanding...')
    await fetch(`${API_BASE}/api/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ instruction: text }),
    })
    fetchSnapshot()
  }

  const handleEmergencyStop = async () => {
    await fetch(`${API_BASE}/api/emergency-stop`, { method: 'POST' })
    setListening(false)
    setOrbState('idle')
    setStatusText('Stopped')
    fetchSnapshot()
  }

  const activeTask = tasks.find((t) =>
    ['queued', 'planning', 'running', 'paused', 'awaiting_confirmation'].includes(t.status)
  )

  return (
    <div className="min-h-screen bg-[#080B10] text-zinc-100 flex flex-col relative overflow-hidden">
      <div className="pointer-events-none fixed inset-0 bg-[radial-gradient(circle_at_50%_38%,rgba(0,214,160,0.08),rgba(56,189,248,0.04)_35%,transparent_70%)]" />

      <header className="relative z-10 px-6 py-4 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-[#00D6A0] to-[#38BDF8] flex items-center justify-center shadow-lg shadow-[#00D6A0]/20">
            <Sparkles className="w-4 h-4 text-[#080B10]" />
          </div>
          <div>
            <span className="text-sm font-semibold tracking-wide">AIVO AI</span>
            <span className="block text-[11px] text-zinc-400">Think. Speak. Done.</span>
          </div>
          <span
            className={`ml-2 text-[11px] px-2.5 py-0.5 rounded-full border ${
              online
                ? 'bg-[#00D6A0]/10 border-[#00D6A0]/30 text-[#00D6A0]'
                : 'bg-rose-500/10 border-rose-500/30 text-rose-400'
            }`}
          >
            {online ? 'Online' : 'Offline'}
          </span>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={handleEmergencyStop}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-rose-600/90 hover:bg-rose-500 text-white text-xs font-medium transition cursor-pointer"
          >
            <ShieldAlert className="w-3.5 h-3.5" />
            Emergency Stop
          </button>
          <button
            onClick={() => setSettingsOpen(true)}
            className="p-2 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 transition cursor-pointer"
            title="Settings & Diagnostics"
          >
            <Settings className="w-4 h-4 text-zinc-300" />
          </button>
        </div>
      </header>

      <main className="relative z-10 flex-1 flex flex-col items-center justify-center px-6 pb-4 max-w-3xl w-full mx-auto">
        <AivoOrb
          state={orbState}
          micLevel={micLevel}
          ttsLevel={ttsLevel}
          onClick={toggleListening}
        />

        <p className="mt-2 text-sm font-medium tracking-wide text-zinc-200">{statusText}</p>

        {activeTask && (
          <div className="mt-4 w-full max-w-lg rounded-2xl bg-white/5 border border-white/10 backdrop-blur-xl p-3.5 flex flex-col gap-2">
            <div className="flex items-center justify-between gap-2 text-xs">
              <span className="font-medium truncate text-zinc-200">{activeTask.title}</span>
              <span className="px-2 py-0.5 rounded-full bg-[#38BDF8]/15 text-[#38BDF8] uppercase text-[10px]">
                {activeTask.status.replace('_', ' ')}
              </span>
            </div>
            <div className="flex items-center gap-2">
              {activeTask.status === 'awaiting_confirmation' ? (
                <>
                  <button
                    onClick={() =>
                      fetch(`${API_BASE}/api/tasks/${activeTask.id}/confirm`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ approved: true }),
                      }).then(fetchSnapshot)
                    }
                    className="px-3 py-1 rounded-lg bg-[#00D6A0] text-[#080B10] text-xs font-medium cursor-pointer"
                  >
                    Approve
                  </button>
                  <button
                    onClick={() =>
                      fetch(`${API_BASE}/api/tasks/${activeTask.id}/confirm`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ approved: false }),
                      }).then(fetchSnapshot)
                    }
                    className="px-3 py-1 rounded-lg bg-rose-600 text-white text-xs font-medium cursor-pointer"
                  >
                    Deny
                  </button>
                </>
              ) : (
                <>
                  {activeTask.status === 'paused' ? (
                    <button
                      onClick={() => fetch(`${API_BASE}/api/tasks/${activeTask.id}/resume`, { method: 'POST' }).then(fetchSnapshot)}
                      className="p-1.5 rounded-lg bg-white/10 hover:bg-white/20 cursor-pointer"
                      title="Resume"
                    >
                      <Play className="w-3.5 h-3.5 text-[#00D6A0]" />
                    </button>
                  ) : (
                    <button
                      onClick={() => fetch(`${API_BASE}/api/tasks/${activeTask.id}/pause`, { method: 'POST' }).then(fetchSnapshot)}
                      className="p-1.5 rounded-lg bg-white/10 hover:bg-white/20 cursor-pointer"
                      title="Pause"
                    >
                      <Pause className="w-3.5 h-3.5 text-zinc-300" />
                    </button>
                  )}
                  <button
                    onClick={() => fetch(`${API_BASE}/api/tasks/${activeTask.id}/cancel`, { method: 'POST' }).then(fetchSnapshot)}
                    className="p-1.5 rounded-lg bg-white/10 hover:bg-rose-500/20 cursor-pointer"
                    title="Cancel Task"
                  >
                    <Square className="w-3.5 h-3.5 text-rose-400" />
                  </button>
                </>
              )}
            </div>
          </div>
        )}

        <div className="mt-6 w-full max-w-xl space-y-2.5 max-h-48 overflow-y-auto px-1">
          {messages.map((m, idx) => (
            <div
              key={m.id ?? idx}
              className={`flex ${m.role === 'user' ? 'justify-end' : 'justify-start'}`}
            >
              <div
                className={`max-w-[85%] px-4 py-2.5 rounded-2xl text-xs leading-relaxed ${
                  m.role === 'user'
                    ? 'bg-white/10 text-zinc-100 border border-white/10'
                    : 'bg-[#00D6A0]/10 text-zinc-100 border border-[#00D6A0]/25'
                }`}
              >
                {m.content}
              </div>
            </div>
          ))}
        </div>
      </main>

      <footer className="relative z-10 px-6 pb-6 pt-2 max-w-2xl w-full mx-auto">
        <form
          onSubmit={handleSend}
          className="flex items-center gap-2 p-2 rounded-2xl bg-white/5 border border-white/10 backdrop-blur-xl shadow-xl"
        >
          <button
            type="button"
            onClick={toggleListening}
            className={`p-2.5 rounded-xl transition cursor-pointer ${
              listening
                ? 'bg-[#00D6A0] text-[#080B10]'
                : 'bg-white/5 text-zinc-300 hover:bg-white/10'
            }`}
            title={listening ? 'Mute Microphone' : 'Start Continuous Listening'}
          >
            {listening ? <Mic className="w-4 h-4" /> : <MicOff className="w-4 h-4" />}
          </button>

          <button
            type="button"
            onMouseDown={startPtt}
            onMouseUp={stopPtt}
            onMouseLeave={stopPtt}
            className={`px-3 py-2 rounded-xl text-xs font-medium flex items-center gap-1.5 transition cursor-pointer ${
              pttActive
                ? 'bg-[#38BDF8] text-[#080B10]'
                : 'bg-white/5 text-zinc-400 hover:bg-white/10 hover:text-zinc-200'
            }`}
            title="Hold to Talk"
          >
            <Radio className="w-3.5 h-3.5" />
            <span className="hidden sm:inline">Hold</span>
          </button>

          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Ask Aivo anything or give a command..."
            className="flex-1 bg-transparent px-2 py-1.5 text-sm outline-none placeholder:text-zinc-500"
          />

          <button
            type="submit"
            className="p-2.5 rounded-xl bg-[#00D6A0] hover:opacity-90 text-[#080B10] transition cursor-pointer"
            title="Send"
          >
            <Send className="w-4 h-4" />
          </button>
        </form>
      </footer>

      <SettingsModal
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        providers={providers}
        metrics={metrics}
        tasks={tasks}
        wakeWordEnabled={wakeWordEnabled}
        languageHint={languageHint}
        onRefresh={fetchSnapshot}
      />
    </div>
  )
}
