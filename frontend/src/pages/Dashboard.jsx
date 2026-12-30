import React, { useEffect, useState } from 'react'
import PropTypes from 'prop-types'
import Layout from '../components/Layout'
import { Activity, Bot, Shield, Clock, Database, TrendingUp, PieChart, Percent, ShieldAlert, ArrowRight, X } from 'lucide-react'
import CategoryCounts from '../components/CategoryCounts'
import CommandDesk from '../components/CommandDesk'
import DoughnutChart from '../components/DoughnutChart'
import LiveDevices from '../components/LiveDevices'
import TrafficChart from '../components/TrafficChart'
import useLiveDevices from '../hooks/useLiveDevices'
import { Link } from '@inertiajs/react'

// ─── Stat card ───────────────────────────────────────────────────────────────
function StatCard({ label, value, sub, icon: Icon }) {
  return (
    <div className="stat-card !p-4 md:!p-5">
      <div className="flex items-center justify-between gap-2">
        <p className="text-[11px] text-slate-400 font-semibold uppercase tracking-wider">{label}</p>
        {Icon && <Icon size={16} className="text-slate-500 shrink-0" />}
      </div>
      <p className="text-2xl md:text-3xl font-bold text-white">{value ?? '—'}</p>
      <p className="text-xs text-slate-500">{sub}</p>
    </div>
  )
}

StatCard.propTypes = {
  label: PropTypes.string, value: PropTypes.oneOfType([PropTypes.string, PropTypes.number]),
  sub: PropTypes.string, icon: PropTypes.elementType,
}

// ─── Status badge ─────────────────────────────────────────────────────────────
function StatusBadge({ status }) {
  const map = {
    allowed:        'badge-green',
    blocked_pattern:'badge-red',
    blocked_domain: 'badge-red',
    blocked_list:   'badge-yellow',
    blocked_ai:     'badge-red',
    blocked_client: 'badge-red',
    nxdomain:       'badge-gray',
  }
  const labels = {
    allowed:        'Allowed',
    blocked_pattern:'Pattern',
    blocked_domain: 'Domain',
    blocked_list:   'List',
    blocked_ai:     'AI',
    blocked_client: 'Client',
    nxdomain:       'NXDOMAIN',
  }
  return <span className={map[status] || 'badge-gray'}>{labels[status] || status}</span>
}

StatusBadge.propTypes = { status: PropTypes.string }

// ─── Live mini feed ───────────────────────────────────────────────────────────
function LiveFeed({ entries }) {
  return (
    <div className="space-y-1 font-mono text-xs">
      {entries.slice(0, 10).map((e, i) => (
        <div key={i} className={`flex items-center gap-2 py-1 border-b border-slate-800 ${
          e.status?.startsWith('blocked') ? 'text-red-400' : 'text-green-400'
        }`}>
          <span className="text-slate-600 w-5 text-right shrink-0">{i + 1}</span>
          <span className="truncate flex-1 text-slate-300">{e.domain}</span>
          <span className="shrink-0 text-slate-500">{e.client_ip}</span>
          <StatusBadge status={e.status} />
        </div>
      ))}
      {!entries.length && (
        <div className="text-slate-600 text-center py-4">Waiting for queries…</div>
      )}
    </div>
  )
}

LiveFeed.propTypes = { entries: PropTypes.array }

// ─── Header ───────────────────────────────────────────────────────────────────
function DeskHeader({ status, summary, range, onRange }) {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 1000)
    return () => clearInterval(t)
  }, [])
  const running = status?.proxy_running
  const paused = running && status?.shield_active === false
  const state = !running ? 'DNS engine stopped' : paused ? 'blocking paused' : 'protecting'
  const dot = !running ? 'bg-red-500' : paused ? 'bg-amber-400' : 'bg-emerald-500'

  return (
    <div className="flex flex-col lg:flex-row lg:items-end justify-between gap-5 mb-6">
      <div className="flex items-center gap-4 min-w-0">
        <div className="w-14 h-14 rounded-2xl bg-gradient-to-br from-slate-100 to-slate-400 text-slate-900 flex items-center justify-center shrink-0 shadow-lg">
          <Shield size={28} />
        </div>
        <div className="min-w-0">
          <h2 className="text-2xl md:text-3xl font-bold tracking-tight text-white">
            DNS Shield <span className="text-brand-400">Command Desk</span>
          </h2>
          <p className="flex flex-wrap items-center gap-x-2 gap-y-1 mt-1 font-mono text-xs text-slate-400">
            <span className={`w-2 h-2 rounded-full ${dot}`} />
            <span>{now.toLocaleTimeString()}</span>
            <span>· {state}</span>
            {status?.client_ip && (
              <span>· this device {status.client_ip} <span className={status.is_client_connected ? 'text-emerald-400' : 'text-amber-400'}>
                {status.is_client_connected ? 'protected' : 'not connected'}
              </span></span>
            )}
          </p>
        </div>
      </div>
      <div className="flex items-end justify-between lg:justify-end gap-6">
        <div className="flex items-center gap-1 p-1 bg-surface-50 border border-slate-700/50 rounded-xl" role="group" aria-label="Time range">
          {['24h', '7d', '30d', 'all'].map(r => (
            <button key={r} onClick={() => onRange(r)} aria-pressed={range === r}
              className={`px-3 py-1.5 rounded-lg text-[11px] font-bold uppercase tracking-wider transition-colors ${
                range === r ? 'bg-brand-600 text-white' : 'text-slate-400 hover:text-white'
              }`}>
              {r}
            </button>
          ))}
        </div>
        <div className="text-right">
          <p className="text-[11px] font-bold uppercase tracking-widest text-slate-400">Blocked · {range}</p>
          <p className="text-3xl md:text-4xl font-bold text-white leading-tight">{summary?.blocked?.toLocaleString() ?? '—'}</p>
        </div>
      </div>
    </div>
  )
}
DeskHeader.propTypes = { status: PropTypes.object, summary: PropTypes.object, range: PropTypes.string, onRange: PropTypes.func }

// ─── Frequency table (Pi-hole style) ───────────────────────────────────────────
function FrequencyTable({ title, data, color = 'blue' }) {
  const maxCount = data?.length > 0 ? Math.max(...data.map(d => d.count)) : 1
  const fillColors = {
    green: 'bg-green-500/40',
    red: 'bg-red-500/40',
    blue: 'bg-brand-500/40',
  }

  return (
    <div className="card h-full">
      <h3 className="font-semibold text-white text-sm mb-4">{title}</h3>
      <div className="space-y-3">
        {(data || []).map((d, i) => {
          const percent = (d.count / maxCount) * 100
          const row = (
            <>
              <div className="flex items-center justify-between mb-1">
                <span className="text-slate-300 font-mono truncate mr-2 group-hover:text-brand-400 transition-colors" title={d.domain}>{d.domain}</span>
                <span className="text-slate-500 font-medium shrink-0">{d.count?.toLocaleString()} hits</span>
              </div>
              <div className="h-1.5 w-full bg-slate-800 rounded-full overflow-hidden border border-slate-700/50">
                <div
                  className={`h-full ${fillColors[color]} rounded-full transition-all duration-500 ease-out`}
                  style={{ width: `${percent}%` }}
                />
              </div>
            </>
          )
          return d.href ? (
            <Link key={i} href={d.href} className="text-xs group block cursor-pointer">
              {row}
            </Link>
          ) : (
            <div key={i} className="text-xs group">
              {row}
            </div>
          )
        })}
        {!data?.length && <p className="text-slate-600 text-xs italic">No domains recorded yet</p>}
      </div>
    </div>
  )
}

// Shared so remounts / double effects reuse one in-flight threat-insight request
let _insightInflight = null
let _insightCache = null
let _insightCacheAt = 0
const INSIGHT_CLIENT_TTL_MS = 5 * 60 * 1000

function AIInsightCard() {
  const [data, setData] = useState(_insightCache)
  const [loading, setLoading] = useState(!_insightCache)

  const fetchInsight = async (force = false) => {
    const now = Date.now()
    if (!force && _insightCache && (now - _insightCacheAt) < INSIGHT_CLIENT_TTL_MS) {
      setData(_insightCache)
      setLoading(false)
      return
    }
    if (!force && _insightInflight) {
      setLoading(true)
      try {
        const json = await _insightInflight
        setData(json)
      } catch {
        setData({ error: 'Could not reach DNS Shield.' })
      } finally {
        setLoading(false)
      }
      return
    }

    setLoading(true)
    const url = force ? '/api/stats/ai-insight?refresh=1' : '/api/stats/ai-insight'
    _insightInflight = fetch(url)
      .then(res => res.json())
      .then(json => {
        if (!json?.error && !json?.pending) {
          _insightCache = json
          _insightCacheAt = Date.now()
        }
        return json
      })
      .finally(() => {
        _insightInflight = null
      })

    try {
      const json = await _insightInflight
      setData(json)
    } catch {
      setData({ error: 'Could not reach DNS Shield.' })
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    fetchInsight(false)
  }, [])

  const failed = Boolean(data?.error)
  const score = failed || loading ? null : data?.risk_score ?? data?.score ?? null
  const scoreColor = score > 70 ? 'text-red-400' : score > 30 ? 'text-amber-400' : 'text-emerald-400'

  return (
    <div className="card h-full flex flex-col">
      <div className="flex items-center justify-between mb-4">
        <h3 className="font-bold text-white text-sm flex items-center gap-2">
          <Bot size={16} className="text-brand-400" /> AI Analyst
        </h3>
        {score !== null && (
          <span className={`text-xl font-bold ${scoreColor}`} title="Risk score">
            {score}<span className="text-xs text-slate-500 font-medium">/100 risk</span>
          </span>
        )}
      </div>

      {loading ? (
        <p className="text-sm text-slate-400 animate-pulse">Reading recent blocks… this can take a minute.</p>
      ) : failed ? (
        <div className="p-3 rounded-xl border border-amber-500/30 bg-amber-500/10 text-xs text-slate-300">
          <p className="font-semibold text-amber-300 mb-1">No AI analysis right now</p>
          <p>{data.error} Blocking still works.</p>
        </div>
      ) : (
        <>
          <p className="text-sm text-slate-300 leading-relaxed">{data?.insight || 'The AI gave no summary.'}</p>
          {data?.top_categories?.length > 0 && (
            <div className="flex flex-wrap gap-2 mt-4">
              {data.top_categories.map(cat => <span key={cat} className="badge-blue">{cat}</span>)}
            </div>
          )}
        </>
      )}

      <div className="mt-auto pt-5 flex gap-2">
        <button onClick={() => fetchInsight(true)} disabled={loading} className="btn-ghost border border-slate-700/50 flex-1 justify-center">
          {failed ? 'Try again' : 'Refresh'}
        </button>
        <Link href="/settings/ai-usage" className="btn-ghost border border-slate-700/50">Usage logs</Link>
      </div>
    </div>
  )
}

FrequencyTable.propTypes = { title: PropTypes.string, data: PropTypes.array, color: PropTypes.string }

// ─── Dashboard page ───────────────────────────────────────────────────────────
export default function Dashboard({ user, summary: initialSummary, hourly: initialHourly, topDomains: initialTop, topAllowedDomains: initialTopAllowed, topClients: initialTopClients, systemStatus }) {
  const [liveEntries, setLiveEntries] = useState([])
  const [queryTypes, setQueryTypes] = useState([])
  const [upstreamStats, setUpstreamStats] = useState([])
  const devices = useLiveDevices()
  const [wsConnected, setWsConnected] = useState(false)
  
  // Phase 26 State
  const [range, setRange] = useState('24h')
  const [bannerDismissed, setBannerDismissed] = useState(false)
  const [stats, setStats] = useState({
    summary: initialSummary,
    hourly: initialHourly,
    topDomains: initialTop,
    topAllowedDomains: initialTopAllowed,
    topClients: initialTopClients
  })

  const fetchStats = async (selectedRange = range) => {
    try {
      const r = selectedRange
      const [sRes, hRes, tdRes, tadRes, tcRes, qtRes, usRes] = await Promise.all([
        fetch(`/api/stats/summary?range=${r}`),
        fetch(`/api/stats/hourly?range=${r}`),
        fetch(`/api/stats/top-domains?range=${r}`),
        fetch(`/api/stats/top-allowed-domains?range=${r}`),
        fetch(`/api/stats/top-clients?range=${r}`),
        fetch(`/api/stats/query-types?range=${r}`),
        fetch(`/api/stats/upstream-servers?range=${r}`)
      ])

      const [sData, hData, tdData, tadData, tcData, qtData, usData] = await Promise.all([
        sRes.json(), hRes.json(), tdRes.json(), tadRes.json(), tcRes.json(), qtRes.json(), usRes.json()
      ])

      setStats({
        summary: sData,
        hourly: hData,
        topDomains: tdData,
        topAllowedDomains: tadData,
        topClients: tcData
      })

      setQueryTypes(qtData.map(d => ({ label: d.query_type, count: d.count })))
      setUpstreamStats(usData.map(d => {
        let color = null 
        if (d.label === 'Blocked') color = '#ef4444' 
        else if (d.label === 'Cache') color = '#06b6d4' 
        return { label: d.label, count: d.count, color }
      }))
    } catch (e) {
      console.error('Failed to fetch analytics:', e)
    }
  }

  useEffect(() => { fetchStats(range) }, [range])

  useEffect(() => {
    let ws, retry, stopped = false
    const connect = () => {
      ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/queries`)
      ws.onopen = () => setWsConnected(true)
      ws.onclose = () => {
        setWsConnected(false)
        if (!stopped) retry = setTimeout(connect, 5000)
      }
      ws.onmessage = e => setLiveEntries(prev => [JSON.parse(e.data), ...prev].slice(0, 50))
    }
    connect()
    return () => { stopped = true; clearTimeout(retry); ws.close() }
  }, [])

  return (
    <Layout user={user} currentPath="/" title="Dashboard">
      <DeskHeader status={systemStatus} summary={stats.summary} range={range} onRange={setRange} />

      {/* Unprotected Device Alert Banner */}
      {!bannerDismissed && systemStatus?.is_client_connected === false && systemStatus?.proxy_running && (
        <div className="mb-6 p-4 rounded-2xl bg-gradient-to-r from-amber-950/50 via-slate-900 to-slate-900 border border-amber-500/30 text-amber-300 flex flex-col sm:flex-row sm:items-center justify-between gap-3 shadow-xl animate-in fade-in">
          <div className="flex items-start sm:items-center gap-3">
            <div className="p-2 rounded-xl bg-amber-500/20 text-amber-400 shrink-0">
              <ShieldAlert size={20} />
            </div>
            <div>
              <p className="font-semibold text-xs text-white">
                This Device ({systemStatus?.client_ip || 'Your IP'}) is NOT Protected by DNS Shield
              </p>
              <p className="text-[11px] text-slate-400 mt-0.5">
                DNS queries from this browser are bypassing the shield. Point your device or router DNS to <code className="text-amber-300 font-mono font-semibold">{systemStatus?.server_ip || '192.168.0.50'}</code> to enable filtering.
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2 self-start sm:self-center shrink-0">
            <Link
              href="/settings/dns"
              className="px-3 py-1.5 rounded-xl bg-amber-500 text-slate-950 font-bold text-xs hover:bg-amber-400 transition-colors flex items-center gap-1 shadow"
            >
              Configure DNS <ArrowRight size={12} />
            </Link>
            <button
              onClick={() => setBannerDismissed(true)}
              className="p-1.5 rounded-lg text-slate-500 hover:text-white transition-colors"
              title="Dismiss banner"
            >
              <X size={14} />
            </button>
          </div>
        </div>
      )}

      <CommandDesk latest={liveEntries[0]} live={devices.live} connected={wsConnected} shieldActive={systemStatus?.shield_active !== false} />

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
        <StatCard label="Lookups" value={stats.summary?.queries?.toLocaleString()} sub={`Range: ${range}`} icon={Activity} />
        <StatCard label="Block rate" value={`${stats.summary?.block_percent ?? 0}%`} sub="of all lookups" icon={Percent} />
        <StatCard label="Avg response" value={`${stats.summary?.avg_latency_ms ?? 0} ms`} sub="per lookup" icon={TrendingUp} />
        <StatCard label="Blocklist size" value={stats.summary?.total_gravity?.toLocaleString()} sub="unique domains" icon={Database} />
      </div>

      <CategoryCounts range={range} />

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 mb-6">
        <div className="lg:col-span-2 card">
          <h3 className="font-bold text-white text-sm flex items-center gap-2 mb-4">
            <Clock size={16} className="text-brand-400" /> Traffic
          </h3>
          <TrafficChart data={stats.hourly} />
        </div>
        <div className="lg:col-span-1">
          <AIInsightCard />
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 mb-6">
        <div className="card">
          <h3 className="font-bold text-white text-sm mb-6 flex items-center gap-2">
            <PieChart size={16} className="text-brand-400" />
            Lookup types
          </h3>
          <DoughnutChart data={queryTypes} size={150} thickness={20} />
        </div>

        <div className="card">
          <h3 className="font-bold text-white text-sm mb-6 flex items-center gap-2">
            <PieChart size={16} className="text-brand-400" />
            Answered by
          </h3>
          <DoughnutChart data={upstreamStats} size={150} thickness={20} />
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6 mb-6">
        <FrequencyTable title="Top Blocked Domains" data={stats.topDomains} color="red" />
        <FrequencyTable title="Top Allowed Domains" data={stats.topAllowedDomains} color="blue" />
        <FrequencyTable
          title="Top Clients"
          data={(stats.topClients || []).map(c => ({
            domain: c.name || c.client_ip,
            count: c.count,
            href: `/queries?client=${encodeURIComponent(c.client_ip)}`,
          }))}
          color="green"
        />
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6 items-start">
        <LiveDevices {...devices} limit={8} />
        <div className="card min-w-0">
          <h3 className="flex items-center gap-2 mb-4 font-semibold text-white text-sm">
            <span className={`w-2 h-2 rounded-full ${wsConnected ? 'bg-emerald-400' : 'bg-slate-600'}`} />
            Live lookups
            {!wsConnected && <span className="text-xs text-slate-500">(reconnecting…)</span>}
          </h3>
          <LiveFeed entries={liveEntries} />
        </div>
      </div>
    </Layout>
  )
}

Dashboard.propTypes = {
  user: PropTypes.object,
  summary: PropTypes.object,
  hourly: PropTypes.array,
  topDomains: PropTypes.array,
  topAllowedDomains: PropTypes.array,
  topClients: PropTypes.array,
  systemStatus: PropTypes.object,
}
