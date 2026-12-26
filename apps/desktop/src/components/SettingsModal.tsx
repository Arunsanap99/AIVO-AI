import React, { useEffect, useState } from 'react'
import { X, Volume2, Mic, KeyRound, Activity, History, Trash2, CheckCircle2, XCircle, Send, Speaker } from 'lucide-react'

const API_BASE = 'http://127.0.0.1:8765'

interface SettingsModalProps {
  open: boolean
  onClose: () => void
  providers: Array<{ name: string; configured: boolean; healthy: boolean; default_model: string }>
  metrics: {
    cpu_percent: number
    ram_used_gb: number
    ram_total_gb: number
    ram_percent: number
    gpu?: { name: string; vram_used_mb: number; vram_total_mb: number } | null
  } | null
  tasks: Array<{ id: string; title: string; status: string; result_summary?: string; error?: string }>
  messages: Array<{ id?: number; role: string; content: string }>
  wakeWordEnabled: boolean
  languageHint: string
  onRefresh: () => void
}

export const SettingsModal: React.FC<SettingsModalProps> = ({
  open,
  onClose,
  providers,
  metrics,
  tasks,
  messages,
  wakeWordEnabled,
  languageHint,
  onRefresh,
}) => {
  const [tab, setTab] = useState<'voice' | 'command' | 'providers' | 'history' | 'diagnostics'>('voice')
  const [voiceTestMsg, setVoiceTestMsg] = useState<string>('')
  const [speakerTestMsg, setSpeakerTestMsg] = useState<string>('')
  const [micTestMsg, setMicTestMsg] = useState<string>('')
  const [livekitMsg, setLivekitMsg] = useState<string>('')
  const [textCmd, setTextCmd] = useState('')
  const [textReply, setTextReply] = useState('')
  const [providerKey, setProviderKey] = useState('')
  const [selectedProvider, setSelectedProvider] = useState('gemini')
  const [providerTestResult, setProviderTestResult] = useState<Record<string, string>>({})
  const [cleanupMsg, setCleanupMsg] = useState('')
  const [pipelineDiag, setPipelineDiag] = useState<Array<{ ts: number; stage: string; detail: string; latency_ms?: number }>>([])
  const [samples, setSamples] = useState<Array<{ filename: string; url: string }>>([])
  const [voicePrefs, setVoicePrefs] = useState<Record<string, string>>({
    en: 'hi-IN-MadhurNeural',
    hi: 'hi-IN-MadhurNeural',
    hinglish: 'hi-IN-MadhurNeural',
    mr: 'hi-IN-MadhurNeural',
  })
  const [prefsMsg, setPrefsMsg] = useState('')

  useEffect(() => {
    if (!open) return
    fetch(`${API_BASE}/api/voice/samples`).then((r) => (r.ok ? r.json() : [])).then(setSamples).catch(() => {})
    fetch(`${API_BASE}/api/voice/preferences`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d?.preferences) setVoicePrefs(d.preferences)
      })
      .catch(() => {})
  }, [open])

  const saveVoicePref = async (lang: string, voiceId: string) => {
    const next = { ...voicePrefs, [lang]: voiceId }
    setVoicePrefs(next)
    setPrefsMsg('Saving...')
    const res = await fetch(`${API_BASE}/api/voice/preferences`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ [lang]: voiceId }),
    })
    setPrefsMsg(res.ok ? `Saved ${lang} -> ${voiceId}` : 'Failed to save')
  }

  if (!open) return null

  const runTestVoice = async () => {
    setVoiceTestMsg('Speaking...')
    const res = await fetch(`${API_BASE}/api/voice/test-voice`, { method: 'POST' })
    const data = await res.json()
    setVoiceTestMsg(data.status === 'ok' ? `Played via ${data.voice}` : `Error: ${data.error}`)
  }

  const runTestSpeaker = async () => {
    setSpeakerTestMsg('Playing chime...')
    const res = await fetch(`${API_BASE}/api/voice/test-speaker`, { method: 'POST' })
    const data = await res.json()
    setSpeakerTestMsg(data.status === 'ok' ? `Speaker OK (${data.output_device})` : `Error: ${data.error}`)
  }

  const runTestMic = async () => {
    setMicTestMsg('Sampling 0.4s...')
    const res = await fetch(`${API_BASE}/api/voice/test-mic`, { method: 'POST' })
    const data = await res.json()
    setMicTestMsg(
      data.status === 'ok'
        ? `Mic OK (RMS: ${data.rms}, Devices: ${(data.input_devices || []).length})`
        : `Error: ${data.error}`
    )
  }

  const runTestLiveKit = async () => {
    setLivekitMsg('Connecting to LiveKit...')
    const res = await fetch(`${API_BASE}/api/voice/livekit/test`, { method: 'POST' })
    const data = await res.json()
    const cr = data.connect_result || {}
    setLivekitMsg(
      cr.status === 'connected'
        ? `LiveKit OK (${cr.connect_latency_ms} ms, room: ${cr.room})`
        : `Error: ${cr.error || 'Connection failed'}`
    )
  }

  const sendOptionalText = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!textCmd.trim()) return
    const cmd = textCmd.trim()
    setTextCmd('')
    setTextReply('Thinking...')
    const res = await fetch(`${API_BASE}/api/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ instruction: cmd }),
    })
    const data = await res.json()
    setTextReply(data.reply || 'Done.')
    onRefresh()
  }

  const toggleWakeWord = async () => {
    await fetch(`${API_BASE}/api/voice/wake-word/${!wakeWordEnabled}`, { method: 'POST' })
    onRefresh()
  }

  const changeLanguage = async (lang: string) => {
    await fetch(`${API_BASE}/api/voice/language/${lang}`, { method: 'POST' })
    onRefresh()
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
    onRefresh()
  }

  const testProvider = async (name: string) => {
    setProviderTestResult((prev) => ({ ...prev, [name]: 'Testing...' }))
    const res = await fetch(`${API_BASE}/api/providers/${name}/test`, { method: 'POST' })
    const data = await res.json()
    setProviderTestResult((prev) => ({
      ...prev,
      [name]: data.status === 'ok' ? `OK (${data.latency_ms} ms)` : `Error: ${data.error}`,
    }))
  }

  const runCleanup = async () => {
    const res = await fetch(`${API_BASE}/api/system/cleanup`, { method: 'POST' })
    const data = await res.json()
    setCleanupMsg(`Cleaned ${data.removed_files} disposable files (${data.freed_mb} MB freed)`)
    onRefresh()
  }

  const refreshPipelineDiag = async () => {
    const res = await fetch(`${API_BASE}/api/voice/diagnostics`)
    if (res.ok) {
      const data = await res.json()
      setPipelineDiag((data.events || []).slice(-12).reverse())
    }
  }

  return (
    <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-md flex items-center justify-center p-4">
      <div className="w-full max-w-2xl rounded-2xl bg-[#0E131B] border border-white/10 shadow-2xl overflow-hidden text-zinc-100">
        <div className="flex items-center justify-between px-6 py-4 border-b border-white/10">
          <h2 className="text-base font-semibold tracking-tight">AIVO Settings & Diagnostics</h2>
          <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-white/10 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex gap-1 px-6 pt-3 border-b border-white/10 text-xs overflow-x-auto">
          {[
            { id: 'voice', label: 'Voice & Audio', icon: Volume2 },
            { id: 'command', label: 'Text Input', icon: Send },
            { id: 'providers', label: 'AI Providers', icon: KeyRound },
            { id: 'history', label: 'Task History', icon: History },
            { id: 'diagnostics', label: 'Diagnostics', icon: Activity },
          ].map((t) => {
            const Icon = t.icon
            const active = tab === t.id
            return (
              <button
                key={t.id}
                onClick={() => setTab(t.id as typeof tab)}
                className={`flex items-center gap-1.5 px-3 py-2 rounded-t-lg border-b-2 transition-colors cursor-pointer ${
                  active
                    ? 'border-[#00D6A0] text-[#00D6A0] bg-white/5'
                    : 'border-transparent text-zinc-400 hover:text-zinc-200'
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                {t.label}
              </button>
            )
          })}
        </div>

        <div className="p-6 max-h-[65vh] overflow-y-auto space-y-5 text-sm">
          {tab === 'voice' && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div className="p-3.5 rounded-xl bg-white/5 border border-white/10 space-y-2">
                  <button
                    onClick={runTestVoice}
                    className="w-full py-2 rounded-lg bg-[#00D6A0] text-[#080B10] font-medium text-xs flex items-center justify-center gap-1.5 cursor-pointer hover:opacity-90"
                  >
                    <Volume2 className="w-4 h-4" />
                    Test Voice
                  </button>
                  {voiceTestMsg && <p className="text-[11px] text-zinc-400">{voiceTestMsg}</p>}
                </div>

                <div className="p-3.5 rounded-xl bg-white/5 border border-white/10 space-y-2">
                  <button
                    onClick={runTestSpeaker}
                    className="w-full py-2 rounded-lg bg-white/15 text-zinc-100 font-medium text-xs flex items-center justify-center gap-1.5 cursor-pointer hover:bg-white/20"
                  >
                    <Speaker className="w-4 h-4" />
                    Test Speaker
                  </button>
                  {speakerTestMsg && <p className="text-[11px] text-zinc-400">{speakerTestMsg}</p>}
                </div>

                <div className="p-3.5 rounded-xl bg-white/5 border border-white/10 space-y-2">
                  <button
                    onClick={runTestMic}
                    className="w-full py-2 rounded-lg bg-[#38BDF8] text-[#080B10] font-medium text-xs flex items-center justify-center gap-1.5 cursor-pointer hover:opacity-90"
                  >
                    <Mic className="w-4 h-4" />
                    Test Microphone
                  </button>
                  {micTestMsg && <p className="text-[11px] text-zinc-400">{micTestMsg}</p>}
                </div>
              </div>

              <div className="flex items-center justify-between p-4 rounded-xl bg-white/5 border border-white/10">
                <div>
                  <p className="text-xs font-medium">LiveKit Real-Time Audio Room</p>
                  <p className="text-[11px] text-zinc-400">{livekitMsg || 'Verifies WebRTC room connection & audio track publishing'}</p>
                </div>
                <button
                  onClick={runTestLiveKit}
                  className="px-3 py-1.5 rounded-lg bg-white/10 hover:bg-white/20 text-xs font-medium cursor-pointer"
                >
                  Test LiveKit
                </button>
              </div>

              <div className="flex items-center justify-between p-4 rounded-xl bg-white/5 border border-white/10">
                <div>
                  <p className="text-xs font-medium">Wake Word Mode ("Hey Aivo")</p>
                  <p className="text-[11px] text-zinc-400">Allows 30s conversational follow-ups without repeating wake word</p>
                </div>
                <button
                  onClick={toggleWakeWord}
                  className={`px-3 py-1 rounded-full text-xs font-medium cursor-pointer ${
                    wakeWordEnabled ? 'bg-[#00D6A0]/20 text-[#00D6A0]' : 'bg-white/10 text-zinc-400'
                  }`}
                >
                  {wakeWordEnabled ? 'Enabled' : 'Disabled'}
                </button>
              </div>

              <div className="flex items-center justify-between p-4 rounded-xl bg-white/5 border border-white/10">
                <div>
                  <p className="text-xs font-medium">Speech Language</p>
                  <p className="text-[11px] text-zinc-400">Auto-detects English, Hindi, Hinglish, and Marathi</p>
                </div>
                <select
                  value={languageHint}
                  onChange={(e) => changeLanguage(e.target.value)}
                  className="bg-[#080B10] border border-white/15 rounded-lg px-3 py-1.5 text-xs"
                >
                  <option value="auto">Auto Detect</option>
                  <option value="en">English</option>
                  <option value="hi">Hindi / Hinglish</option>
                  <option value="mr">Marathi</option>
                </select>
              </div>

              {/* A/B Voice Samples & Per-Language Fallback Preferences */}
              <div className="p-4 rounded-xl bg-white/5 border border-white/10 space-y-3">
                <div className="flex items-center justify-between">
                  <p className="text-xs font-medium">A/B Voice Comparison &amp; Per-Language Fallback</p>
                  {prefsMsg && <span className="text-[11px] text-[#00D6A0]">{prefsMsg}</span>}
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {(['en', 'hi', 'hinglish', 'mr'] as const).map((lang) => (
                    <label key={lang} className="flex items-center justify-between gap-2 text-xs text-zinc-300">
                      <span className="uppercase text-[10px] text-zinc-400">{lang}</span>
                      <select
                        value={voicePrefs[lang] || 'hi-IN-MadhurNeural'}
                        onChange={(e) => saveVoicePref(lang, e.target.value)}
                        className="bg-[#080B10] border border-white/15 rounded-lg px-2 py-1 text-[11px]"
                      >
                        <option value="en-US-AndrewMultilingualNeural">Andrew Multilingual (Natural Male)</option>
                        <option value="en-US-BrianMultilingualNeural">Brian Multilingual (Natural Male)</option>
                        <option value="hi-IN-MadhurNeural">hi-IN-MadhurNeural</option>
                        <option value="en-IN-PrabhatNeural">en-IN-PrabhatNeural</option>
                        <option value="mr-IN-ManoharNeural">mr-IN-ManoharNeural</option>
                      </select>
                    </label>
                  ))}
                </div>
                {samples.length > 0 && (
                  <div className="space-y-1.5 pt-1">
                    {samples.map((s) => (
                      <div key={s.filename} className="flex items-center justify-between gap-2 text-[11px] text-zinc-400">
                        <span className="truncate max-w-[180px]">{s.filename}</span>
                        <audio controls preload="none" src={`${API_BASE}${s.url}`} className="h-7 max-w-[260px]" />
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {tab === 'command' && (
            <div className="space-y-4">
              <form onSubmit={sendOptionalText} className="flex gap-2">
                <input
                  type="text"
                  value={textCmd}
                  onChange={(e) => setTextCmd(e.target.value)}
                  placeholder="Optional text command or question..."
                  className="flex-1 bg-[#080B10] border border-white/15 rounded-xl px-3 py-2 text-xs outline-none"
                />
                <button
                  type="submit"
                  className="px-4 py-2 rounded-xl bg-[#00D6A0] text-[#080B10] font-medium text-xs cursor-pointer"
                >
                  Send
                </button>
              </form>
              {textReply && (
                <div className="p-3 rounded-xl bg-[#00D6A0]/10 border border-[#00D6A0]/25 text-xs text-zinc-100">
                  {textReply}
                </div>
              )}
              <div className="space-y-2 max-h-56 overflow-y-auto">
                {messages.map((m, i) => (
                  <div key={m.id ?? i} className="p-2.5 rounded-xl bg-white/5 border border-white/10 text-xs">
                    <span className="uppercase text-[10px] text-zinc-400 mr-2">{m.role}:</span>
                    <span>{m.content}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {tab === 'providers' && (
            <div className="space-y-4">
              <div className="space-y-2">
                {providers.map((p) => (
                  <div key={p.name} className="flex items-center justify-between p-3 rounded-xl bg-white/5 border border-white/10 text-xs">
                    <div>
                      <span className="font-medium capitalize">{p.name}</span>
                      <span className="block text-[11px] text-zinc-400">{p.default_model}</span>
                      {providerTestResult[p.name] && (
                        <span className="block text-[11px] text-[#38BDF8] mt-0.5">{providerTestResult[p.name]}</span>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <span className={`px-2 py-0.5 rounded-full ${p.configured ? 'bg-[#00D6A0]/15 text-[#00D6A0]' : 'bg-white/10 text-zinc-500'}`}>
                        {p.configured ? 'Ready' : 'Not Set'}
                      </span>
                      <button
                        onClick={() => testProvider(p.name)}
                        className="px-2.5 py-1 rounded-lg bg-white/10 hover:bg-white/20 cursor-pointer"
                      >
                        Test
                      </button>
                    </div>
                  </div>
                ))}
              </div>

              <form onSubmit={saveApiKey} className="p-4 rounded-xl bg-white/5 border border-white/10 space-y-2.5">
                <p className="text-xs font-medium">Windows Credential Manager</p>
                <div className="flex gap-2">
                  <select
                    value={selectedProvider}
                    onChange={(e) => setSelectedProvider(e.target.value)}
                    className="bg-[#080B10] border border-white/15 rounded-lg px-3 py-1.5 text-xs"
                  >
                    <option value="gemini">Gemini</option>
                    <option value="groq">Groq</option>
                    <option value="openrouter">OpenRouter</option>
                  </select>
                  <input
                    type="password"
                    value={providerKey}
                    onChange={(e) => setProviderKey(e.target.value)}
                    placeholder="Paste API key..."
                    className="flex-1 bg-[#080B10] border border-white/15 rounded-lg px-3 py-1.5 text-xs"
                  />
                  <button
                    type="submit"
                    className="px-3 py-1.5 rounded-lg bg-[#00D6A0] text-[#080B10] font-medium text-xs cursor-pointer"
                  >
                    Save
                  </button>
                </div>
              </form>
            </div>
          )}

          {tab === 'history' && (
            <div className="space-y-2.5">
              {tasks.length === 0 && <p className="text-xs text-zinc-500 text-center py-6">No automation tasks recorded yet.</p>}
              {tasks.map((t) => (
                <div key={t.id} className="p-3 rounded-xl bg-white/5 border border-white/10 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-medium">{t.title}</span>
                    <span className="flex items-center gap-1 uppercase text-[10px] text-zinc-400">
                      {t.status === 'completed' && <CheckCircle2 className="w-3.5 h-3.5 text-[#00D6A0]" />}
                      {t.status === 'failed' && <XCircle className="w-3.5 h-3.5 text-rose-400" />}
                      {t.status}
                    </span>
                  </div>
                  {(t.result_summary || t.error) && (
                    <p className={`mt-1 text-[11px] ${t.error ? 'text-rose-400' : 'text-zinc-400'}`}>
                      {t.error || t.result_summary}
                    </p>
                  )}
                </div>
              ))}
            </div>
          )}

          {tab === 'diagnostics' && (
            <div className="space-y-4 text-xs">
              {metrics ? (
                <div className="grid grid-cols-2 gap-3">
                  <div className="p-3 rounded-xl bg-white/5 border border-white/10">
                    <span className="text-zinc-400">CPU Load</span>
                    <p className="text-base font-semibold mt-1">{metrics.cpu_percent}%</p>
                  </div>
                  <div className="p-3 rounded-xl bg-white/5 border border-white/10">
                    <span className="text-zinc-400">Memory</span>
                    <p className="text-base font-semibold mt-1">
                      {metrics.ram_used_gb} / {metrics.ram_total_gb} GB
                    </p>
                  </div>
                  {metrics.gpu && (
                    <div className="col-span-2 p-3 rounded-xl bg-white/5 border border-white/10">
                      <span className="text-zinc-400">{metrics.gpu.name}</span>
                      <p className="text-sm font-semibold mt-1">
                        VRAM: {metrics.gpu.vram_used_mb} / {metrics.gpu.vram_total_mb} MB
                      </p>
                    </div>
                  )}
                </div>
              ) : (
                <p className="text-zinc-500">Diagnostics unavailable.</p>
              )}
              <div className="p-3 rounded-xl bg-white/5 border border-white/10 space-y-2">
                <div className="flex items-center justify-between">
                  <p className="font-medium">Live Audio & Action Pipeline</p>
                  <button
                    onClick={refreshPipelineDiag}
                    className="px-2.5 py-1 rounded-lg bg-white/10 hover:bg-white/20 cursor-pointer"
                  >
                    Refresh Trace
                  </button>
                </div>
                <div className="space-y-1 max-h-36 overflow-y-auto text-[11px]">
                  {pipelineDiag.length === 0 && (
                    <p className="text-zinc-500">Click Refresh Trace to inspect Mic / STT / AI / Tool / TTS / LiveKit events.</p>
                  )}
                  {pipelineDiag.map((ev, idx) => (
                    <div key={idx} className="flex items-center justify-between gap-2 text-zinc-300">
                      <span className="truncate">
                        <strong className="text-[#00D6A0] mr-1.5">[{ev.stage}]</strong>
                        {ev.detail}
                      </span>
                      {ev.latency_ms !== undefined && (
                        <span className="text-zinc-500 shrink-0">{ev.latency_ms} ms</span>
                      )}
                    </div>
                  ))}
                </div>
              </div>

              <div className="flex items-center justify-between p-3 rounded-xl bg-white/5 border border-white/10">
                <div>
                  <p className="font-medium">Disposable Cache Cleanup</p>
                  <p className="text-[11px] text-zinc-400">{cleanupMsg || 'Cleans pip HTTP & download temp caches on D:'}</p>
                </div>
                <button
                  onClick={runCleanup}
                  className="px-3 py-1.5 rounded-lg bg-white/10 hover:bg-white/20 flex items-center gap-1 cursor-pointer"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  Clean
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
