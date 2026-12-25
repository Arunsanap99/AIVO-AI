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

const VERT_SRC = `
attribute vec2 a_pos;
varying vec2 v_uv;
void main() {
  v_uv = a_pos;
  gl_Position = vec4(a_pos, 0.0, 1.0);
}
`

const FRAG_SRC = `
precision highp float;
varying vec2 v_uv;
uniform float u_time;
uniform float u_amp;
uniform float u_turbulence;
uniform vec3 u_primary;
uniform vec3 u_secondary;
uniform float u_muted;

float hash(vec2 p) {
  return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);
}

float noise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(hash(i + vec2(0.0, 0.0)), hash(i + vec2(1.0, 0.0)), u.x),
    mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x),
    u.y
  );
}

float fbm(vec2 p) {
  float v = 0.0;
  float a = 0.5;
  for (int i = 0; i < 4; i++) {
    v += a * noise(p);
    p = p * 2.05 + vec2(1.7, 9.2);
    a *= 0.5;
  }
  return v;
}

void main() {
  vec2 uv = v_uv;
  float dist = length(uv);
  float angle = atan(uv.y, uv.x);

  float breath = (1.0 - u_muted) * sin(u_time * 1.7) * 0.025;
  float radius = 0.48 + breath + u_amp * 0.14;

  // Fluid surface ripple
  float n1 = fbm(uv * 2.6 + vec2(u_time * 0.45, -u_time * 0.35));
  float n2 = fbm(uv * 4.2 - vec2(u_time * 0.35, u_time * 0.55) + n1 * 0.9);
  float wave = (n2 - 0.5) * (0.04 + u_amp * 0.12 + u_turbulence * 0.04);
  float d = dist - (radius + wave);

  // Outer ambient glow
  float glow = exp(-max(d, 0.0) * 6.0) * (0.55 + u_amp * 0.5) * (1.0 - u_muted * 0.7);
  vec3 bgGlow = mix(u_secondary, u_primary, 0.5 + 0.5 * sin(angle + u_time)) * glow * 0.65;

  if (d > 0.01) {
    gl_FragColor = vec4(bgGlow, clamp(glow * 0.85, 0.0, 1.0));
    return;
  }

  // 3D Sphere normal + Fresnel rim + volumetric fluid caustics
  float z = sqrt(max(0.001, radius * radius - dist * dist * 0.80));
  vec3 normal = normalize(vec3(uv, z));
  float fresnel = pow(1.0 - max(dot(normal, vec3(0.0, 0.0, 1.0)), 0.0), 2.1);

  float fluid1 = fbm(normal.xy * 3.2 + vec2(u_time * 0.55, -u_time * 0.42) + n1 * 1.25);
  float fluid2 = fbm(normal.xy * 5.0 - vec2(u_time * 0.38, u_time * 0.62) + fluid1 * 0.8);
  float caustic = smoothstep(0.42, 0.78, fluid1 * 0.6 + fluid2 * 0.55);

  vec3 deepCobalt = vec3(0.05, 0.19, 0.52);
  vec3 coreCol = mix(deepCobalt, u_secondary, smoothstep(0.20, 0.68, fluid1));
  coreCol = mix(coreCol, u_primary, clamp(caustic + u_amp * 0.32, 0.0, 1.0));
  coreCol += u_primary * fresnel * (1.25 + u_amp * 0.9);
  coreCol += vec3(0.18, 0.92, 0.78) * pow(caustic, 2.0) * (0.35 + u_amp * 0.45);

  // Specular highlight for 3D glass depth
  vec3 lightDir = normalize(vec3(-0.4, 0.55, 0.75));
  float spec = pow(max(dot(reflect(-lightDir, normal), vec3(0.0, 0.0, 1.0)), 0.0), 28.0);
  coreCol += vec3(0.85, 0.97, 1.0) * spec * 0.45;

  float edgeAlpha = smoothstep(0.01, -0.02, d);
  vec3 finalCol = mix(bgGlow, coreCol, edgeAlpha);
  gl_FragColor = vec4(finalCol, clamp(max(edgeAlpha, glow * 0.85), 0.0, 1.0));
}
`

function getStateColors(st: OrbState): { primary: [number, number, number]; secondary: [number, number, number]; turb: number; muted: number } {
  switch (st) {
    case 'error':
      return { primary: [0.96, 0.25, 0.37], secondary: [0.96, 0.62, 0.04], turb: 0.9, muted: 0.0 }
    case 'interrupted':
      return { primary: [0.98, 0.75, 0.14], secondary: [0.22, 0.74, 0.97], turb: 1.0, muted: 0.0 }
    case 'muted':
      return { primary: [0.44, 0.44, 0.48], secondary: [0.24, 0.24, 0.27], turb: 0.0, muted: 1.0 }
    case 'thinking':
    case 'executing':
      return { primary: [0.22, 0.74, 0.97], secondary: [0.0, 0.84, 0.63], turb: 0.85, muted: 0.0 }
    case 'listening':
    case 'speaking':
      return { primary: [0.0, 0.84, 0.63], secondary: [0.22, 0.74, 0.97], turb: 0.65, muted: 0.0 }
    default:
      return { primary: [0.0, 0.84, 0.63], secondary: [0.22, 0.74, 0.97], turb: 0.25, muted: 0.0 }
  }
}

export const AivoOrb: React.FC<AivoOrbProps> = ({ state, micLevel, ttsLevel, onClick }) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const stateRef = useRef({ state, micLevel, ttsLevel })
  stateRef.current = { state, micLevel, ttsLevel }

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const dpr = Math.min(window.devicePixelRatio || 1, 2)
    const size = 340
    canvas.width = size * dpr
    canvas.height = size * dpr

    const gl = canvas.getContext('webgl', { alpha: true, antialias: true, premultipliedAlpha: false })
    if (gl) {
      const compile = (type: number, src: string) => {
        const sh = gl.createShader(type)!
        gl.shaderSource(sh, src)
        gl.compileShader(sh)
        return sh
      }
      const prog = gl.createProgram()!
      gl.attachShader(prog, compile(gl.VERTEX_SHADER, VERT_SRC))
      gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, FRAG_SRC))
      gl.linkProgram(prog)
      gl.useProgram(prog)

      const buf = gl.createBuffer()
      gl.bindBuffer(gl.ARRAY_BUFFER, buf)
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW)
      const loc = gl.getAttribLocation(prog, 'a_pos')
      gl.enableVertexAttribArray(loc)
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0)

      const uTime = gl.getUniformLocation(prog, 'u_time')
      const uAmp = gl.getUniformLocation(prog, 'u_amp')
      const uTurb = gl.getUniformLocation(prog, 'u_turbulence')
      const uPrim = gl.getUniformLocation(prog, 'u_primary')
      const uSec = gl.getUniformLocation(prog, 'u_secondary')
      const uMuted = gl.getUniformLocation(prog, 'u_muted')

      gl.viewport(0, 0, canvas.width, canvas.height)
      gl.enable(gl.BLEND)
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA)

      let rafId = 0
      let t = 0
      let smoothAmp = 0
      let lastFrameTs = 0

      const renderGl = (nowTs: number) => {
        if (document.hidden) {
          rafId = requestAnimationFrame(renderGl)
          return
        }
        const { state: st, micLevel: mic, ttsLevel: tts } = stateRef.current
        const targetAmp = st === 'listening' ? mic : st === 'speaking' ? tts : 0
        // Adaptive frame pacing: ~30 FPS when idle/muted, full 60 FPS when active
        const minInterval = (st === 'idle' || st === 'muted') && targetAmp < 0.01 ? 32 : 0
        if (nowTs - lastFrameTs < minInterval) {
          rafId = requestAnimationFrame(renderGl)
          return
        }
        lastFrameTs = nowTs

        smoothAmp += (targetAmp - smoothAmp) * 0.25
        t += reducedMotion ? 0.004 : 0.02

        const cols = getStateColors(st)
        gl.clearColor(0, 0, 0, 0)
        gl.clear(gl.COLOR_BUFFER_BIT)
        gl.uniform1f(uTime, t)
        gl.uniform1f(uAmp, smoothAmp)
        gl.uniform1f(uTurb, cols.turb)
        gl.uniform3fv(uPrim, cols.primary)
        gl.uniform3fv(uSec, cols.secondary)
        gl.uniform1f(uMuted, cols.muted)
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)

        rafId = requestAnimationFrame(renderGl)
      }
      rafId = requestAnimationFrame(renderGl)
      return () => cancelAnimationFrame(rafId)
    }

    // Lightweight Canvas 2D fallback if WebGL is unavailable
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    ctx.scale(dpr, dpr)
    let rafId = 0
    let t = 0
    const render2d = () => {
      if (!document.hidden) {
        const { state: st, micLevel: mic, ttsLevel: tts } = stateRef.current
        const amp = st === 'listening' ? mic : st === 'speaking' ? tts : 0
        t += 0.03
        ctx.clearRect(0, 0, size, size)
        const r = 78 + Math.sin(t) * 4 + amp * 28
        const g = ctx.createRadialGradient(size / 2 - 20, size / 2 - 20, 8, size / 2, size / 2, r)
        g.addColorStop(0, '#ffffffcc')
        g.addColorStop(0.4, '#00D6A0')
        g.addColorStop(1, '#38BDF866')
        ctx.fillStyle = g
        ctx.beginPath()
        ctx.arc(size / 2, size / 2, r, 0, Math.PI * 2)
        ctx.fill()
      }
      rafId = requestAnimationFrame(render2d)
    }
    rafId = requestAnimationFrame(render2d)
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
