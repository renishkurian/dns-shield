import React, { useState } from 'react'
import PropTypes from 'prop-types'

const ALLOWED = '#338ced'
const BLOCKED = '#eb6263'

function niceMax(n) {
  const step = 10 ** Math.floor(Math.log10(Math.max(n, 1)))
  return [1, 2, 4, 5, 10].map(m => m * step).find(m => m >= n)
}
const short = n => (n >= 10000 ? `${+(n / 1000).toFixed(1)}K` : n.toLocaleString())

/** Stacked columns of allowed and blocked lookups. */
export default function TrafficChart({ data }) {
  const [hover, setHover] = useState(null)
  const rows = Array.isArray(data) ? data : []
  if (!rows.length) return <p className="text-sm text-slate-500 py-16 text-center">No lookups in this period.</p>

  const max = niceMax(Math.max(...rows.map(d => d.allowed + d.blocked), 1))
  const every = Math.ceil(rows.length / 8)
  const h = hover === null ? null : rows[hover]

  return (
    <div>
      <div className="flex gap-4 mb-3 text-xs text-slate-400">
        {[['Allowed', ALLOWED], ['Blocked', BLOCKED]].map(([label, color]) => (
          <span key={label} className="flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-sm" style={{ background: color }} />{label}
          </span>
        ))}
      </div>
      <div className="flex gap-2" aria-hidden="true">
        <div className="relative w-10 h-44 text-[10px] text-slate-500 text-right">
          <span className="absolute right-0 -top-1.5">{short(max)}</span>
          <span className="absolute right-0 top-1/2 -translate-y-1/2">{short(max / 2)}</span>
          <span className="absolute right-0 -bottom-1.5">0</span>
        </div>
        <div className="relative flex-1 min-w-0" onMouseLeave={() => setHover(null)}>
          <div className="relative h-44 flex">
            {['top-0', 'top-1/2', 'bottom-0'].map(p => <div key={p} className={`absolute inset-x-0 h-px bg-slate-700/60 ${p}`} />)}
            {rows.map((d, i) => (
              <div key={d.hour} onMouseEnter={() => setHover(i)} onClick={() => setHover(i)}
                className={`relative flex-1 min-w-0 h-full flex flex-col justify-end items-center gap-[2px] px-px ${hover === i ? 'bg-white/5' : ''}`}>
                {d.blocked > 0 && <div className="w-full max-w-[24px] rounded-t" style={{ height: `${(d.blocked / max) * 100}%`, minHeight: 2, background: BLOCKED }} />}
                {d.allowed > 0 && <div className={`w-full max-w-[24px] ${d.blocked ? '' : 'rounded-t'}`} style={{ height: `${(d.allowed / max) * 100}%`, minHeight: 2, background: ALLOWED }} />}
              </div>
            ))}
          </div>
          <div className="flex mt-2 h-4 text-[10px] text-slate-500">
            {rows.map((d, i) => (
              <div key={d.hour} className="relative flex-1 min-w-0">
                {i % every === 0 && <span className="absolute left-1/2 -translate-x-1/2 whitespace-nowrap">{d.label}</span>}
              </div>
            ))}
          </div>
          {h && (
            <div className="absolute top-0 z-10 pointer-events-none px-3 py-2 rounded-lg bg-surface border border-slate-600 text-xs text-slate-300 shadow-xl whitespace-nowrap"
              style={hover < rows.length / 2 ? { left: `${((hover + 1) / rows.length) * 100}%` } : { right: `${(1 - hover / rows.length) * 100}%` }}>
              <p className="font-semibold text-white mb-1">{h.label}</p>
              <p>{h.allowed.toLocaleString()} allowed</p>
              <p>{h.blocked.toLocaleString()} blocked</p>
            </div>
          )}
        </div>
      </div>
      <table className="sr-only">
        <caption>Lookups over time</caption>
        <thead><tr><th>Time</th><th>Allowed</th><th>Blocked</th></tr></thead>
        <tbody>{rows.map(d => <tr key={d.hour}><td>{d.label}</td><td>{d.allowed}</td><td>{d.blocked}</td></tr>)}</tbody>
      </table>
    </div>
  )
}
TrafficChart.propTypes = { data: PropTypes.array }
