import React, { useEffect, useState } from 'react'
import PropTypes from 'prop-types'
import { Link } from '@inertiajs/react'
import { Lock, Wifi } from 'lucide-react'

const REFRESH_MS = 10000

function ago(epochSeconds) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - epochSeconds))
  if (s < 15) return 'just now'
  if (s < 60) return `${s}s ago`
  return `${Math.floor(s / 60)}m ago`
}

export default function LiveDevices({ onName, limit }) {
  const [live, setLive] = useState(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let stopped = false
    const load = async () => {
      if (document.hidden) return
      try {
        const res = await fetch('/api/clients/live')
        if (!res.ok) throw new Error(res.status)
        const data = await res.json()
        if (!stopped) { setLive(data); setFailed(false) }
      } catch {
        if (!stopped) setFailed(true)
      }
    }
    load()
    const timer = setInterval(load, REFRESH_MS)
    document.addEventListener('visibilitychange', load)
    return () => {
      stopped = true
      clearInterval(timer)
      document.removeEventListener('visibilitychange', load)
    }
  }, [])

  const devices = live?.devices || []
  const shown = limit ? devices.slice(0, limit) : devices
  const minutes = Math.round((live?.window_seconds || 300) / 60)
  const unavailable = failed || (live && !live.available)

  return (
    <div className="card mb-6">
      <div className="flex items-center gap-2 mb-1">
        <div className={`w-2 h-2 rounded-full ${unavailable ? 'bg-slate-600' : 'bg-emerald-400 animate-pulse'}`} />
        <h3 className="font-semibold text-white text-sm">Connected now</h3>
        {live?.available && !failed && <span className="text-xs text-slate-500">{devices.length}</span>}
        {limit && (
          <Link href="/clients" className="ml-auto text-xs text-brand-400 hover:text-brand-300">All clients</Link>
        )}
      </div>
      <p className="text-xs text-slate-500 mb-3">
        Devices that looked something up in the last {minutes} minutes. Sleeping devices may not appear.
      </p>

      {unavailable && <p className="text-xs text-amber-400">Live data is not available right now.</p>}
      {!live && !failed && <p className="text-xs text-slate-500">Loading…</p>}
      {live?.available && !failed && !devices.length && (
        <p className="text-xs text-slate-500">No devices in the last {minutes} minutes.</p>
      )}

      {!unavailable && devices.length > 0 && (
        <ul className="divide-y divide-slate-700/40">
          {shown.map(d => (
            <li key={d.ip} className="py-2 flex flex-wrap items-center gap-x-4 gap-y-1">
              <div className="min-w-0 flex-1">
                {d.client_id
                  ? <a href={`/clients/${d.client_id}`} className="text-sm text-white hover:text-brand-300 truncate">{d.name || d.ip}</a>
                  : <span className="text-sm text-slate-300">Unknown device</span>}
                <div className="text-[11px] text-slate-500 font-mono">{d.ip}</div>
              </div>
              {!d.client_id && onName && (
                <button onClick={() => onName(d.ip)} className="btn-ghost text-xs">Name it</button>
              )}
              <span className={`inline-flex items-center gap-1 text-[11px] ${d.private_dns ? 'text-emerald-400' : 'text-slate-400'}`}>
                {d.private_dns ? <Lock size={11} /> : <Wifi size={11} />}
                {d.private_dns ? 'Private DNS' : 'Normal DNS'}
              </span>
              <span className="text-[11px] text-slate-500 w-16 text-right">{ago(d.last_query)}</span>
            </li>
          ))}
        </ul>
      )}
      {!unavailable && shown.length < devices.length && (
        <p className="text-xs text-slate-500 pt-2">and {devices.length - shown.length} more</p>
      )}
    </div>
  )
}

LiveDevices.propTypes = {
  onName: PropTypes.func,
  limit: PropTypes.number,
}
