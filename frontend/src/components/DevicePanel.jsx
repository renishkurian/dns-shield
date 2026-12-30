import React, { useEffect, useState } from 'react'
import PropTypes from 'prop-types'
import { Link } from '@inertiajs/react'
import { X, Clock, Ban } from 'lucide-react'
import CategoryBadge, { categoryLabel } from './CategoryBadge'
import { formatDuration, formatLastSeen } from '../utils/deviceTime'

const RANGES = { '24h': 'the last 24 hours', '7d': 'the last 7 days' }
const REFRESH_MS = 15000

const joinNames = names => names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`

function summaryText(data, range) {
  if (!data.total) return `No lookups in ${RANGES[range]}.`
  const share = Math.round((data.blocked / data.total) * 100)
  const topics = data.categories.filter(c => !['none', 'other', 'ads', 'cdn'].includes(c.category)).slice(0, 3)
  const parts = [`${data.total.toLocaleString()} lookups in ${RANGES[range]}, ${share}% blocked.`]
  if (topics.length) parts.push(`Mostly ${joinNames(topics.map(c => categoryLabel(c.category)))}.`)
  if (data.sites.length) parts.push(`Main sites: ${joinNames(data.sites.slice(0, 3).map(s => s.site))}.`)
  return parts.join(' ')
}

const SHOWN = 8

/** Websites the device probably opened, guessed from the order of its lookups. */
function Visits({ ip }) {
  const [visits, setVisits] = useState(null)
  const [failed, setFailed] = useState(false)
  const [all, setAll] = useState(false)

  useEffect(() => {
    const ctrl = new AbortController()
    const load = async () => {
      try {
        const res = await fetch(`/api/clients/visits?ip=${encodeURIComponent(ip)}`, { signal: ctrl.signal })
        if (!res.ok) throw new Error(res.status)
        const json = await res.json()
        if (!ctrl.signal.aborted) { setVisits(json); setFailed(false) }
      } catch {
        if (!ctrl.signal.aborted) setFailed(true)
      }
    }
    load()
    const timer = setInterval(() => { if (!document.hidden) load() }, 60000)
    return () => { ctrl.abort(); clearInterval(timer) }
  }, [ip])

  return (
    <section>
      <h4 className="text-sm font-semibold text-white">Visits in the last 24 hours <span className="ml-1 badge-gray">Estimate</span></h4>
      <p className="text-xs text-slate-500 mb-3">Guessed from the order of lookups. Some visits are missed, and apps can look like websites.</p>
      {failed && <p className="text-sm text-amber-300">Could not load the visits.</p>}
      {!visits && !failed && <p className="text-sm text-slate-400 animate-pulse">Working out visits…</p>}
      {visits?.length === 0 && <p className="text-sm text-slate-400">No website visits found. This is normal for smart devices.</p>}
      {visits?.length > 0 && (
        <ol className="border-l border-slate-700 ml-1 space-y-3">
          {(all ? visits : visits.slice(0, SHOWN)).map(v => (
            <li key={`${v.start}${v.site}`} className="relative pl-4">
              <span className="absolute -left-[5px] top-1 w-2.5 h-2.5 rounded-full bg-brand-500" />
              <p className="flex items-center gap-2 text-xs">
                <span className="text-slate-500 shrink-0">{new Date(v.start).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
                <span className="font-mono text-slate-200 truncate">{v.site}</span>
                {v.category && <CategoryBadge name={v.category} />}
              </p>
              {v.loaded > 0 && (
                <p className="text-[11px] text-slate-500">
                  loaded {v.loaded} other name{v.loaded === 1 ? '' : 's'}
                  {v.blocked > 0 && <span className="text-red-400">, {v.blocked} blocked</span>}
                </p>
              )}
            </li>
          ))}
        </ol>
      )}
      {visits?.length > SHOWN && (
        <button onClick={() => setAll(a => !a)} className="mt-3 text-xs text-brand-400 hover:text-brand-300">
          {all ? 'Show fewer' : `Show all ${visits.length}`}
        </button>
      )}
    </section>
  )
}
Visits.propTypes = { ip: PropTypes.string.isRequired }

/** Side panel for one device on the Network Map: connected time, main sites, latest lookups. */
export default function DevicePanel({ device, onClose }) {
  const { ip, id, title, icon: Icon, online, since } = device
  const [range, setRange] = useState('24h')
  const [data, setData] = useState(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    const ctrl = new AbortController()
    setData(null)
    setFailed(false)
    const load = async () => {
      try {
        const res = await fetch(`/api/clients/activity?ip=${encodeURIComponent(ip)}&range=${range}`, { signal: ctrl.signal })
        if (!res.ok) throw new Error(res.status)
        const json = await res.json()
        if (!ctrl.signal.aborted) { setData(json); setFailed(false) }
      } catch {
        if (!ctrl.signal.aborted) setFailed(true)
      }
    }
    load()
    const timer = setInterval(() => { if (!document.hidden) load() }, REFRESH_MS)
    return () => { ctrl.abort(); clearInterval(timer) }
  }, [ip, range])

  useEffect(() => {
    const onKey = e => e.key === 'Escape' && onClose()
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])

  const topCount = data?.sites[0]?.count || 1
  const details = [
    ['MAC', device.mac], ['Maker', device.vendor], ['System', device.os_hint], ['Open ports', device.open_ports],
  ].filter(([, value]) => value && value !== 'Unknown')

  return (
    <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex justify-end animate-fade-in"
      onClick={e => e.target === e.currentTarget && onClose()}>
      <aside role="dialog" aria-modal="true" aria-label={title}
        className="w-full max-w-md h-full overflow-y-auto bg-surface-50 border-l border-slate-700/50 p-6 space-y-6 animate-slide-in">
        <div className="flex items-center gap-4">
          <div className={`w-12 h-12 rounded-2xl flex items-center justify-center shrink-0 ${online ? 'bg-emerald-500/15 text-emerald-400' : 'bg-slate-800 text-slate-400'}`}>
            <Icon size={24} />
          </div>
          <div className="min-w-0 flex-1">
            <h3 className="font-bold text-white truncate" title={title}>{title}</h3>
            <p className="text-xs font-mono text-slate-400">{ip}</p>
          </div>
          <button autoFocus onClick={onClose} aria-label="Close" className="p-2 rounded-lg text-slate-400 hover:text-white"><X size={18} /></button>
        </div>

        <div className={`p-4 rounded-2xl border ${online ? 'border-emerald-500/30 bg-emerald-500/10' : 'border-slate-700/50 bg-slate-800/40'}`}>
          <p className="flex items-center gap-1.5 text-xs text-slate-400"><Clock size={12} /> {online ? 'Connected for' : 'Last seen'}</p>
          <p className="text-2xl font-bold text-white">
            {online ? (since ? formatDuration(since) : 'Online') : formatLastSeen(device.last_seen)}
          </p>
          {online && since && <p className="text-xs text-slate-500">since {new Date(since).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</p>}
        </div>

        <div className="flex gap-1 p-1 bg-slate-800/60 rounded-xl" role="group" aria-label="Time range">
          {Object.keys(RANGES).map(r => (
            <button key={r} onClick={() => setRange(r)} aria-pressed={range === r}
              className={`flex-1 py-1.5 rounded-lg text-xs font-bold uppercase ${range === r ? 'bg-brand-600 text-white' : 'text-slate-400 hover:text-white'}`}>{r}</button>
          ))}
        </div>

        {failed && <p className="text-sm text-amber-300">Could not load this device&apos;s activity.</p>}
        {!data && !failed && <p className="text-sm text-slate-400 animate-pulse">Loading activity…</p>}
        {data && (
          <>
            <p className="text-sm text-slate-300 leading-relaxed">{summaryText(data, range)}</p>

            <Visits key={ip} ip={ip} />

            {data.sites.length > 0 && (
              <section>
                <h4 className="text-sm font-semibold text-white">Main sites</h4>
                <p className="text-xs text-slate-500 mb-3">Allowed lookups, without ad and CDN names.</p>
                <ul className="space-y-3">
                  {data.sites.map(s => (
                    <li key={s.site}>
                      <Link href={`/queries?device=${encodeURIComponent(ip)}&domain=${encodeURIComponent(s.site)}`} className="block group">
                        <span className="flex items-center gap-2 text-xs mb-1">
                          <span className="font-mono text-slate-200 truncate group-hover:text-brand-300">{s.site}</span>
                          {s.category !== 'none' && <CategoryBadge name={s.category} />}
                          <span className="ml-auto text-slate-400">{s.count.toLocaleString()}</span>
                        </span>
                        <span className="block h-1.5 rounded-full bg-slate-800 overflow-hidden">
                          <span className="block h-full rounded-full bg-brand-500/60" style={{ width: `${(s.count / topCount) * 100}%` }} />
                        </span>
                      </Link>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {data.recent.length > 0 && (
              <section>
                <h4 className="text-sm font-semibold text-white mb-2">Latest lookups</h4>
                <ul className="divide-y divide-slate-800 text-xs">
                  {data.recent.map(r => (
                    <li key={`${r.timestamp}${r.domain}`} className="flex items-center gap-2 py-1.5">
                      <span className="text-slate-500 shrink-0">
                        {new Date(r.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                      </span>
                      <span className={`font-mono truncate ${r.blocked ? 'text-red-400' : 'text-slate-300'}`} title={r.domain}>{r.domain}</span>
                      {r.count > 1 && <span className="text-slate-500">×{r.count}</span>}
                      {r.blocked && <span className="ml-auto flex items-center gap-1 text-red-400 shrink-0"><Ban size={11} /> Blocked</span>}
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </>
        )}

        {details.length > 0 && (
          <section>
            <h4 className="text-sm font-semibold text-white mb-2">Device details</h4>
            <dl className="space-y-1.5 text-xs">
              {details.map(([label, value]) => (
                <div key={label} className="flex gap-3">
                  <dt className="w-20 shrink-0 text-slate-500">{label}</dt>
                  <dd className="min-w-0 break-words text-slate-300">{value}</dd>
                </div>
              ))}
            </dl>
          </section>
        )}

        <div className="flex gap-2">
          <Link href={`/queries?device=${encodeURIComponent(ip)}`} className="btn-primary flex-1 justify-center">All queries</Link>
          <Link href={id ? `/clients/${id}` : '/clients'} className="btn-ghost border border-slate-700/50 flex-1 justify-center">Manage</Link>
        </div>
      </aside>
    </div>
  )
}

DevicePanel.propTypes = { device: PropTypes.object.isRequired, onClose: PropTypes.func.isRequired }
