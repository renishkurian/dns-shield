import React, { useEffect, useRef, useState } from 'react'
import PropTypes from 'prop-types'
import { Link } from '@inertiajs/react'
import {
  Server, Database, ListChecks, Filter, Radar, Bot, Globe, Zap,
  MonitorSmartphone, Lock, CalendarClock, HeartPulse, Shield,
} from 'lucide-react'

// Fixed order: the first six sit left of the hub, the rest right of it.
const MODULES = [
  { id: 'engine',      name: 'DNS Engine',     icon: Server,            tint: 'text-sky-400 bg-sky-500/15',         href: '/settings/health' },
  { id: 'lists',       name: 'Blocklists',     icon: Database,          tint: 'text-amber-400 bg-amber-500/15',     href: '/lists' },
  { id: 'rules',       name: 'My Rules',       icon: ListChecks,        tint: 'text-pink-400 bg-pink-500/15',       href: '/blocks/domains' },
  { id: 'adblock',     name: 'Ad Filter',      icon: Filter,            tint: 'text-violet-400 bg-violet-500/15',   href: '/settings/dns' },
  { id: 'guard',       name: 'Threat Guard',   icon: Radar,             tint: 'text-rose-400 bg-rose-500/15',       href: '/settings/dns' },
  { id: 'ai',          name: 'AI Analyst',     icon: Bot,               tint: 'text-blue-400 bg-blue-500/15',       href: '/settings/ai-usage' },
  { id: 'resolver',    name: 'Resolver',       icon: Globe,             tint: 'text-emerald-400 bg-emerald-500/15', href: '/settings/dns' },
  { id: 'cache',       name: 'Fast Cache',     icon: Zap,               tint: 'text-yellow-400 bg-yellow-500/15',   href: '/settings/health' },
  { id: 'devices',     name: 'Device Watch',   icon: MonitorSmartphone, tint: 'text-fuchsia-400 bg-fuchsia-500/15', href: '/clients' },
  { id: 'private_dns', name: 'Private DNS',    icon: Lock,              tint: 'text-orange-400 bg-orange-500/15',   href: '/settings/doh' },
  { id: 'family',      name: 'Family Rules',   icon: CalendarClock,     tint: 'text-teal-400 bg-teal-500/15',       href: '/safesearch' },
  { id: 'health',      name: 'Health Monitor', icon: HeartPulse,        tint: 'text-cyan-400 bg-cyan-500/15',       href: '/settings/health' },
]
const HALF = MODULES.length / 2
const POLL_MS = 15_000
const PULSE_MS = 1100
const EVENT_MS = 4000 // device and AI events stay on screen longer than lookups
const MAX_WAITING = 6

const STATES = {
  ok:   { bars: 4, color: 'bg-emerald-500', label: 'Working' },
  warn: { bars: 3, color: 'bg-amber-500',   label: 'Needs attention' },
  down: { bars: 1, color: 'bg-red-500',     label: 'Not working' },
  off:  { bars: 0, color: 'bg-slate-600',   label: 'Off' },
}
const UNKNOWN = { bars: 0, color: 'bg-slate-600', label: 'Unknown' }

/** Which module handled a query from the live feed. */
export function moduleFor(q) {
  const by = (q.resolved_by || '').toLowerCase()
  const rule = (q.matched_rule || '').toLowerCase()
  if (by.includes('adblock') || rule.startsWith('adblock')) return 'adblock'
  if (q.status === 'blocked_ai' || /cname|canary|rebinding|ech guard|rate limit/.test(`${by} ${rule}`)) return 'guard'
  if (q.status === 'blocked_list') return 'lists'
  if (q.status === 'blocked_domain' || q.status === 'blocked_pattern') return 'rules'
  if (q.status === 'blocked_client') return 'devices'
  if (by.startsWith('cache')) return 'cache'
  return 'resolver'
}

function Signal({ state }) {
  const s = STATES[state] || UNKNOWN
  return (
    <span className="flex items-end gap-[3px] shrink-0" role="img" aria-label={s.label} title={s.label}>
      {[4, 7, 10, 13].map((h, i) => (
        <span key={h} className={`w-[3px] rounded-full ${i < s.bars ? s.color : 'bg-slate-700'}`} style={{ height: h }} />
      ))}
    </span>
  )
}
Signal.propTypes = { state: PropTypes.string }

function ModuleCard({ module, info, active }) {
  const Icon = module.icon
  return (
    <Link
      href={module.href}
      title={info?.detail}
      className={`flex items-center gap-3 px-3 h-[62px] min-w-0 rounded-2xl border bg-surface transition-[border-color,box-shadow] duration-300 ${
        active ? 'border-brand-500 desk-glow' : 'border-slate-700/50 hover:border-slate-500'
      }`}
    >
      <span className={`w-9 h-9 rounded-full flex items-center justify-center shrink-0 ${module.tint}`}>
        <Icon size={17} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="flex items-center justify-between gap-2">
          <span className={`text-[11px] font-bold uppercase tracking-wider truncate ${module.tint.split(' ')[0]}`}>{module.name}</span>
          <Signal state={info?.state} />
        </span>
        <span className="block text-[11px] font-mono text-slate-400 truncate mt-0.5">{info?.detail || '…'}</span>
      </span>
    </Link>
  )
}
ModuleCard.propTypes = { module: PropTypes.object.isRequired, info: PropTypes.object, active: PropTypes.bool }

/** Wires and dial, drawn in real pixels so circles stay round at any width. */
function Hub({ pulse, shieldActive }) {
  const ref = useRef(null)
  const [{ w, h }, setSize] = useState({ w: 0, h: 0 })

  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setSize({ w: e.contentRect.width, h: e.contentRect.height }))
    ro.observe(ref.current)
    return () => ro.disconnect()
  }, [])

  const cx = w / 2
  const cy = h / 2
  const r = Math.max(0, Math.min(w * 0.36, h * 0.37))
  const core = 40
  const wire = i => {
    const left = i < HALF
    const y = ((i % HALF) + 0.5) * (h / HALF)
    const x0 = left ? 0 : w
    const x1 = left ? cx - core - 10 : cx + core + 10
    const mid = (x0 + x1) / 2
    return `M${x0},${y} C${mid},${y} ${mid},${cy} ${x1},${cy}`
  }
  const hot = pulse ? pulse.modules.map(id => MODULES.findIndex(m => m.id === id)) : []

  return (
    <div ref={ref} className="relative min-w-0">
      {w > 0 && (
        <svg width={w} height={h} className="absolute inset-0" aria-hidden="true">
          <defs>
            <radialGradient id="desk-core">
              <stop offset="0%" stopColor="rgb(var(--brand-500))" stopOpacity="0.22" />
              <stop offset="100%" stopColor="rgb(var(--brand-500))" stopOpacity="0" />
            </radialGradient>
          </defs>
          <circle cx={cx} cy={cy} r={r} fill="url(#desk-core)" className="stroke-slate-700" />
          <circle cx={cx} cy={cy} r={r * 0.58} fill="none" className="stroke-slate-700/60" />
          <circle cx={cx} cy={cy} r={r * 0.79} fill="none" className="stroke-slate-700" strokeDasharray="2 6" />
          {Array.from({ length: 72 }, (_, i) => {
            const a = (i * Math.PI) / 36
            const len = i % 6 ? 5 : 10
            return (
              <line key={i} className="stroke-slate-600"
                x1={cx + Math.cos(a) * r * 0.9} y1={cy + Math.sin(a) * r * 0.9}
                x2={cx + Math.cos(a) * (r * 0.9 - len)} y2={cy + Math.sin(a) * (r * 0.9 - len)} />
            )
          })}
          {MODULES.map((m, i) => <path key={m.id} d={wire(i)} fill="none" className="stroke-slate-700" />)}
          {hot.map(n => (
            <g key={`${pulse.key}-${n}`}>
              <path d={wire(n)} fill="none" stroke="rgb(var(--brand-500))" strokeWidth="2" />
              <circle r="4" fill="rgb(var(--brand-400))" className="desk-dot" style={{ offsetPath: `path('${wire(n)}')` }} />
            </g>
          ))}
          <g className="desk-sweep" style={{ transformOrigin: `${cx}px ${cy}px` }}>
            <path d={`M${cx + r},${cy} A${r},${r} 0 0 1 ${cx + r * Math.cos(1.1)},${cy + r * Math.sin(1.1)}`}
              fill="none" stroke="rgb(var(--brand-500))" strokeWidth="3" strokeLinecap="round" />
          </g>
        </svg>
      )}
      <div className={`absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 w-20 h-20 rounded-3xl flex items-center justify-center shadow-2xl bg-gradient-to-br ${
        shieldActive ? 'from-slate-100 to-slate-400 text-slate-900' : 'from-amber-300 to-amber-500 text-slate-900'
      }`}>
        <Shield size={36} />
      </div>
    </div>
  )
}
Hub.propTypes = { pulse: PropTypes.object, shieldActive: PropTypes.bool }

export default function CommandDesk({ latest, live, connected, shieldActive }) {
  const [info, setInfo] = useState(null)
  const [failed, setFailed] = useState(false)
  const [pulse, setPulse] = useState(null)
  const busyUntil = useRef(0)
  const waiting = useRef([])
  const online = useRef(null)
  const lastAiRun = useRef(null)

  const light = (modules, message, ms) => {
    busyUntil.current = Date.now() + ms
    setPulse({ key: Date.now(), modules, ...message })
  }
  const announce = (module, message) => {
    waiting.current = [...waiting.current, { module, message }].slice(-MAX_WAITING)
  }

  useEffect(() => {
    let stopped = false
    const load = () => fetch('/api/stats/desk')
      .then(r => (r.ok ? r.json() : Promise.reject(new Error(r.status))))
      .then(d => {
        if (stopped) return
        setInfo(Object.fromEntries(d.modules.map(m => [m.id, m])))
        setFailed(false)
        const run = d.last_ai_run
        if (run && lastAiRun.current !== null && run.id > lastAiRun.current) {
          const job = run.feature.replaceAll('_', ' ')
          announce('ai', { text: run.ok ? `finished ${job}${run.fallback ? ' using the fallback' : ''}` : `could not finish ${job}` })
        }
        lastAiRun.current = run?.id ?? 0
      })
      .catch(() => { if (!stopped) { setInfo(null); setFailed(true) } })
    load()
    const timer = setInterval(() => { if (!document.hidden) load() }, POLL_MS)
    return () => { stopped = true; clearInterval(timer) }
  }, [])

  // A device that was not in the previous list has just connected.
  useEffect(() => {
    if (!live?.available) return
    const before = online.current
    online.current = new Set(live.devices.map(d => d.ip))
    if (!before) return
    live.devices.filter(d => !before.has(d.ip)).forEach(d => {
      const label = d.name ? `${d.name} connected` : `${d.ip} connected`
      announce('devices', { text: d.is_new ? `new device · ${label}` : label })
    })
  }, [live])

  useEffect(() => {
    const timer = setInterval(() => {
      if (!waiting.current.length || Date.now() < busyUntil.current) return
      const { module, message } = waiting.current.shift()
      light([module], message, EVENT_MS)
    }, 300)
    return () => clearInterval(timer)
  }, [])

  // Real lookups, at most about one a second. Events above go first.
  useEffect(() => {
    if (!latest || waiting.current.length || Date.now() < busyUntil.current) return
    const device = live?.devices?.find(d => d.ip === latest.client_ip)
    const modules = [moduleFor(latest)]
    if (device?.private_dns) modules.push('private_dns')
    light(modules, {
      device: device?.name || latest.client_ip,
      text: `${latest.status?.startsWith('blocked') ? 'blocked' : 'answered'} ${latest.domain}`,
    }, PULSE_MS)
  }, [latest])

  const inUse = info ? MODULES.filter(m => info[m.id] && info[m.id].state !== 'off') : []
  const working = inUse.filter(m => info[m.id].state !== 'down').length
  const troubled = inUse.some(m => info[m.id].state === 'down')
  const hot = pulse && MODULES.find(m => m.id === pulse.modules[0])
  const card = m => <ModuleCard key={m.id} module={m} info={info?.[m.id]} active={Boolean(pulse?.modules.includes(m.id))} />

  return (
    <section className="card mb-6 !p-4 md:!p-6" aria-label="Command desk">
      <div className="flex items-center justify-between gap-3 mb-5">
        <h3 className="text-[11px] font-bold uppercase tracking-widest text-slate-400">
          {MODULES.length} modules → 1 shield <span className="hidden sm:inline">· live signals</span>
        </h3>
        <span className={`flex items-center gap-2 text-xs font-semibold ${failed ? 'text-amber-400' : troubled ? 'text-red-400' : 'text-emerald-400'}`}>
          <span className={`w-2 h-2 rounded-full ${failed ? 'bg-amber-400' : troubled ? 'bg-red-500' : 'bg-emerald-500'}`} />
          {failed ? 'Status not available' : info ? `${working}/${inUse.length} working` : 'Checking…'}
        </span>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 xl:hidden">{MODULES.map(card)}</div>

      <div className="hidden xl:grid grid-cols-[minmax(0,16rem)_minmax(0,1fr)_minmax(0,16rem)]">
        <div className="flex flex-col">{MODULES.slice(0, HALF).map(m => <div key={m.id} className="py-2">{card(m)}</div>)}</div>
        <Hub pulse={pulse} shieldActive={shieldActive} />
        <div className="flex flex-col">{MODULES.slice(HALF).map(m => <div key={m.id} className="py-2">{card(m)}</div>)}</div>
      </div>

      <p className="mt-4 mx-auto w-fit max-w-full truncate px-4 py-2 rounded-xl border border-slate-700/50 bg-surface font-mono text-xs text-slate-400">
        <span className="font-bold text-white">SHIELD</span>
        {hot ? (
          <>
            {' · '}{pulse.device && <><span className="text-slate-200">{pulse.device}</span> → </>}
            <span className="text-brand-400">{hot.name}</span> · {pulse.text}
          </>
        ) : connected ? ' · waiting for the next lookup' : ' · live feed is reconnecting'}
      </p>
    </section>
  )
}
CommandDesk.propTypes = { latest: PropTypes.object, live: PropTypes.object, connected: PropTypes.bool, shieldActive: PropTypes.bool }
