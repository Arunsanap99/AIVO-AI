import React, { useEffect, useRef } from 'react'

export type OrbState =
  | 'idle'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'executing'
  | 'interrupted'
  | 'error'
  | 'muted'

interface AivoOrbProps {
  state: OrbState
  micLevel: number
  ttsLevel: number
  onClick?: () => void
}

interface Particle {
  angle: number
  radius: number
  speed: number
  size: number
  alpha: number
}

export const AivoOrb: React.FC<AivoOrbProps> = ({ state, micLevel, ttsLevel, onClick }) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const stateRef = useRef({ state, micLevel, ttsLevel })
  stateRef.current = { state, micLevel, ttsLevel }

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const dpr = Math.min(window.devicePixelRatio || 1, 2)
    const size = 340
    canvas.width = size * dpr
    canvas.height = size * dpr
    ctx.scale(dpr, dpr)

    const particles: Particle[] = Array.from({ length: 32 }, (_, i) => ({
      angle: (Math.PI * 2 * i) / 32,
      radius: 92 + (i % 4) * 10,
      speed: (0.008 + (i % 5) * 0.003) * (i % 2 === 0 ? 1 : -1),
      size: 1.4 + (i % 3) * 0.7,
      alpha: 0.35 + (i % 4) * 0.15,
    }))

    let rafId = 0
    let t = 0
    let smoothAmp = 0

    const render = () => {
      if (document.hidden) {
        rafId = requestAnimationFrame(render)
        return
      }

      const { state: st, micLevel: mic, ttsLevel: tts } = stateRef.current
      const targetAmp = st === 'listening' ? mic : st === 'speaking' ? tts : 0
      smoothAmp += (targetAmp - smoothAmp) * 0.22

      t += reducedMotion ? 0.005 : 0.025
      ctx.clearRect(0, 0, size, size)

      const cx = size / 2
      const cy = size / 2

      // Color palette per state
      let primary = '0, 214, 160' // #00D6A0
      let secondary = '56, 189, 248' // #38BDF8
      if (st === 'error') {
        primary = '245, 158, 11'
        secondary = '244, 63, 94'
      } else if (st === 'interrupted') {
        primary = '251, 191, 36'
        secondary = '56, 189, 248'
      } else if (st === 'muted') {
        primary = '113, 113, 122'
        secondary = '63, 63, 70'
      } else if (st === 'thinking' || st === 'executing') {
        primary = '56, 189, 248'
        secondary = '0, 214, 160'
      }

      const breath = st === 'muted' ? 0 : Math.sin(t * 1.6) * 4.5
      const reactiveBoost = smoothAmp * 30
      const baseRadius = 78 + breath + reactiveBoost

      // Outer ambient halo
      const halo = ctx.createRadialGradient(cx, cy, baseRadius * 0.3, cx, cy, baseRadius * 1.85)
      halo.addColorStop(0, `rgba(${primary}, ${st === 'muted' ? 0.12 : 0.32})`)
      halo.addColorStop(0.55, `rgba(${secondary}, ${st === 'muted' ? 0.04 : 0.12})`)
      halo.addColorStop(1, 'rgba(8, 11, 16, 0)')
      ctx.fillStyle = halo
      ctx.beginPath()
      ctx.arc(cx, cy, baseRadius * 1.85, 0, Math.PI * 2)
      ctx.fill()

      // Audio-reactive / orbital rings
      const ringCount = st === 'listening' || st === 'speaking' ? 3 : 2
      for (let r = 0; r < ringCount; r++) {
        const ringRadius = baseRadius + 10 + r * 12 + smoothAmp * (10 + r * 6)
        ctx.beginPath()
        for (let a = 0; a <= 64; a++) {
          const theta = (a / 64) * Math.PI * 2
          const wave =
            st === 'muted'
              ? 0
              : Math.sin(theta * (3 + r) + t * (2.2 + r * 0.6)) * (2.0 + smoothAmp * 11)
          const px = cx + Math.cos(theta) * (ringRadius + wave)
          const py = cy + Math.sin(theta) * (ringRadius + wave)
          if (a === 0) ctx.moveTo(px, py)
          else ctx.lineTo(px, py)
        }
        ctx.closePath()
        ctx.strokeStyle = `rgba(${r % 2 === 0 ? primary : secondary}, ${0.32 - r * 0.08})`
        ctx.lineWidth = 1.4
        ctx.stroke()
      }

      // 3D-shaded core sphere
      const coreGrad = ctx.createRadialGradient(
        cx - baseRadius * 0.28,
        cy - baseRadius * 0.28,
        baseRadius * 0.08,
        cx,
        cy,
        baseRadius
      )
      coreGrad.addColorStop(0, `rgba(255, 255, 255, ${st === 'muted' ? 0.25 : 0.78})`)
      coreGrad.addColorStop(0.32, `rgba(${primary}, ${st === 'muted' ? 0.35 : 0.92})`)
      coreGrad.addColorStop(0.85, `rgba(${secondary}, ${st === 'muted' ? 0.2 : 0.58})`)
      coreGrad.addColorStop(1, 'rgba(8, 11, 16, 0.95)')

      ctx.fillStyle = coreGrad
      ctx.beginPath()
      ctx.arc(cx, cy, baseRadius, 0, Math.PI * 2)
      ctx.fill()

      // Orbital particles for thinking / executing / speaking
      if (st !== 'muted' && !reducedMotion) {
        const speedMult = st === 'thinking' || st === 'executing' ? 2.4 : 1.0
        for (const p of particles) {
          p.angle += p.speed * speedMult
          const pr = p.radius + smoothAmp * 18
          const px = cx + Math.cos(p.angle) * pr
          const py = cy + Math.sin(p.angle) * pr
          ctx.fillStyle = `rgba(${primary}, ${p.alpha})`
          ctx.beginPath()
          ctx.arc(px, py, p.size, 0, Math.PI * 2)
          ctx.fill()
        }
      }

      rafId = requestAnimationFrame(render)
    }

    rafId = requestAnimationFrame(render)
    return () => cancelAnimationFrame(rafId)
  }, [])

  return (
    <button
      type="button"
      onClick={onClick}
      aria-label="Toggle Aivo voice listening"
      className="relative group focus:outline-none cursor-pointer select-none"
    >
      <canvas
        ref={canvasRef}
        style={{ width: 340, height: 340 }}
        className="transition-transform duration-300 group-hover:scale-[1.03]"
      />
    </button>
  )
}
