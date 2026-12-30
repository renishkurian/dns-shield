import React from 'react'
import PropTypes from 'prop-types'
import { Shield } from 'lucide-react'
import { formatDuration } from '../utils/deviceTime'

const DAY_MS = 24 * 3600 * 1000
const RING = 2 * Math.PI * 30

// Position in % of the map. With many devices every second one moves to an inner orbit.
function place(i, total) {
  const angle = (i / total) * 2 * Math.PI - Math.PI / 2
  const scale = total > 8 && i % 2 ? 0.6 : 1
  return { x: 50 + 41 * scale * Math.cos(angle), y: 48 + 37 * scale * Math.sin(angle) }
}

function Node({ device, onSelect }) {
  const { title, ip, icon: Icon, since } = device
  const filled = since ? Math.min(1, (Date.now() - new Date(since).getTime()) / DAY_MS) : 0
  const time = since ? formatDuration(since) : 'Online'
  return (
    <button onClick={() => onSelect(device)} title={`${title} · ${ip}`}
      className="group w-32 flex flex-col items-center text-center focus:outline-none">
      <span className="relative w-16 h-16 rounded-full bg-surface-100 flex items-center justify-center text-emerald-300 transition-transform group-hover:scale-110 group-focus-visible:ring-2 ring-brand-400">
        <svg viewBox="0 0 64 64" className="absolute inset-0 -rotate-90" aria-hidden="true">
          <circle cx="32" cy="32" r="30" fill="none" strokeWidth="3" className="stroke-slate-700" />
          <circle cx="32" cy="32" r="30" fill="none" strokeWidth="3" strokeLinecap="round" className="stroke-emerald-400"
            strokeDasharray={`${Math.max(0.02, filled) * RING} ${RING}`} />
        </svg>
        <Icon size={24} />
      </span>
      <span className="mt-1.5 w-full truncate text-xs font-semibold text-white">{title}</span>
      <span className="text-xs text-emerald-400">{time}</span>
    </button>
  )
}
Node.propTypes = { device: PropTypes.object, onSelect: PropTypes.func }

/** Connected devices around the shield. The ring on a device fills up over 24 hours connected. */
export default function DeviceOrbit({ devices, onSelect }) {
  const spots = devices.map((d, i) => ({ d, ...place(i, devices.length) }))
  return (
    <>
      <div className="hidden md:block relative h-[600px]">
        <svg className="absolute inset-0 w-full h-full" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          {[1, 0.6].map(s => (
            <ellipse key={s} cx="50" cy="48" rx={41 * s} ry={37 * s} fill="none" strokeDasharray="2 6"
              vectorEffect="non-scaling-stroke" className="stroke-slate-700" />
          ))}
          {spots.map(({ d, x, y }) => (
            <line key={d.ip} x1="50" y1="48" x2={x} y2={y} strokeWidth="1.5" strokeDasharray="4 10"
              vectorEffect="non-scaling-stroke" className="net-flow stroke-emerald-500/60" />
          ))}
        </svg>
        <div className="absolute left-1/2 top-[48%] -translate-x-1/2 -translate-y-1/2 w-24 h-24 rounded-3xl bg-gradient-to-br from-slate-100 to-slate-400 text-slate-900 flex flex-col items-center justify-center shadow-2xl">
          <Shield size={32} />
          <span className="text-xs font-bold">{devices.length} online</span>
        </div>
        {/* -32px puts the middle of the 64px circle, not of the whole label, on the orbit */}
        {spots.map(({ d, x, y }) => (
          <div key={d.ip} className="absolute -translate-x-1/2 -mt-8" style={{ left: `${x}%`, top: `${y}%` }}>
            <Node device={d} onSelect={onSelect} />
          </div>
        ))}
      </div>
      <div className="md:hidden grid grid-cols-2 gap-4 justify-items-center">
        {devices.map(d => <Node key={d.ip} device={d} onSelect={onSelect} />)}
      </div>
    </>
  )
}
DeviceOrbit.propTypes = { devices: PropTypes.array.isRequired, onSelect: PropTypes.func.isRequired }
