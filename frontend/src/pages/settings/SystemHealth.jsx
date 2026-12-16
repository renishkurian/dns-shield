import React, { useEffect, useState } from 'react'
import PropTypes from 'prop-types'
import Layout from '../../components/Layout'
import { HardDrive, Cpu, MemoryStick, Clock, Database, Server, Thermometer, RefreshCw, Zap, Wrench } from 'lucide-react'

function getCsrf() {
  return document.cookie.split(';').find(c => c.trim().startsWith('csrftoken='))?.split('=')[1] ?? ''
}

function fmtSeconds(sec) {
  if (sec == null) return '—'
  const d = Math.floor(sec / 86400)
  const h = Math.floor((sec % 86400) / 3600)
  const m = Math.floor((sec % 3600) / 60)
  return [d && `${d}d`, (d || h) && `${h}h`, `${m}m`].filter(Boolean).join(' ')
}

function Row({ label, value, valueClass = 'text-white' }) {
  return (
    <div className="flex justify-between">
      <span className="text-slate-500">{label}</span>
      <span className={`${valueClass} font-mono`}>{value}</span>
    </div>
  )
}
Row.propTypes = { label: PropTypes.string, value: PropTypes.node, valueClass: PropTypes.string }

function DnsEngineCard({ engine }) {
  if (!engine) {
    return (
      <div className="card">
        <h3 className="font-semibold text-white text-sm mb-4 flex items-center gap-2">
          <Zap size={16} className="text-yellow-400" /> DNS Engine
        </h3>
        <p className="text-sm text-slate-500">The DNS proxy is not publishing live metrics (stopped, or Redis unavailable).</p>
      </div>
    )
  }
  const c = engine.cache || {}
  const p = engine.prefetch || {}
  return (
    <div className="card">
      <h3 className="font-semibold text-white text-sm mb-4 flex items-center gap-2">
        <Zap size={16} className="text-yellow-400" /> DNS Engine
      </h3>
      <div className="space-y-3 text-sm">
        <Row label="Proxy uptime" value={fmtSeconds(engine.uptime_seconds)} />
        <Row label="Queries / second (1 min)" value={engine.queries_per_second} />
        <Row label="Queries since start" value={engine.queries_total?.toLocaleString()} />
        <Row label="Cache hit ratio" value={`${c.hit_ratio ?? 0}%`} valueClass="text-green-400" />
        <GaugeBar percent={c.hit_ratio ?? 0} color="green" />
        <Row label="Cache entries" value={`${(c.size ?? 0).toLocaleString()} / ${(c.max_size ?? 0).toLocaleString()}`} />
        <Row label="Prefetched before expiry" value={(p.refreshed ?? 0).toLocaleString()} />
        <Row label="Gravity domains (in memory)" value={engine.gravity_domains?.toLocaleString() ?? '—'} />
        <Row label="Proxy memory (RSS)" value={engine.rss_mb != null ? `${engine.rss_mb} MB` : '—'} />
        <Row label="Pending log writes" value={engine.log_queue_depth ?? 0}
             valueClass={engine.log_queue_depth > 1000 ? 'text-yellow-400' : 'text-white'} />
      </div>
    </div>
  )
}
DnsEngineCard.propTypes = { engine: PropTypes.object }

function GaugeBar({ percent, color = 'brand' }) {
  const colors = {
    brand: 'bg-brand-500',
    green: 'bg-green-500',
    yellow: 'bg-yellow-500',
    red: 'bg-red-500',
  }
  const barColor = percent > 90 ? colors.red : percent > 70 ? colors.yellow : colors[color] || colors.brand
  return (
    <div className="h-2 w-full bg-slate-800 rounded-full overflow-hidden">
      <div
        className={`h-full ${barColor} rounded-full transition-all duration-700 ease-out`}
        style={{ width: `${Math.min(percent, 100)}%` }}
      />
    </div>
  )
}
GaugeBar.propTypes = { percent: PropTypes.number, color: PropTypes.string }

function StatBlock({ icon: Icon, label, value, sub, percent, iconColor }) {
  return (
    <div className="card">
      <div className="flex items-start justify-between mb-4">
        <div className={`p-2.5 rounded-xl bg-slate-800 ${iconColor ?? 'text-brand-400'}`}>
          <Icon size={20} />
        </div>
        <span className="text-2xl font-bold text-white">{value}</span>
      </div>
      <p className="text-xs text-slate-500 font-medium mb-2">{label}</p>
      {percent !== undefined && <GaugeBar percent={percent} />}
      {sub && <p className="text-xs text-slate-600 mt-1">{sub}</p>}
    </div>
  )
}
StatBlock.propTypes = { icon: PropTypes.elementType, label: PropTypes.string, value: PropTypes.oneOfType([PropTypes.string, PropTypes.number]), sub: PropTypes.string, percent: PropTypes.number, iconColor: PropTypes.string }

function fmt(uptime) {
  if (!uptime) return '—'
  const { days, hours, minutes } = uptime
  const parts = []
  if (days) parts.push(`${days}d`)
  if (hours) parts.push(`${hours}h`)
  parts.push(`${minutes}m`)
  return parts.join(' ')
}

export default function SystemHealth({ user }) {
  const [health, setHealth] = useState(null)
  const [loading, setLoading] = useState(true)
  const [optimizing, setOptimizing] = useState(false)
  const [optMsg, setOptMsg] = useState('')

  const optimizeDb = async () => {
    setOptimizing(true)
    setOptMsg('Optimizing… this can take a minute on a large database.')
    try {
      const res = await fetch('/api/system/db-maintenance', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) { setOptMsg(data.error || data.detail || 'Failed to start'); setOptimizing(false); return }
      // Poll until done
      for (;;) {
        await new Promise(r => setTimeout(r, 3000))
        const st = await fetch('/api/system/db-maintenance').then(r => r.json()).catch(() => null)
        if (st && !st.running) {
          const r = st.last_result || {}
          setOptMsg(r.ok ? `Done in ${r.seconds}s — ${r.size_before_mb} MB → ${r.size_after_mb} MB` : `Failed: ${r.error || 'unknown error'}`)
          break
        }
      }
      load()
    } catch (e) {
      setOptMsg(String(e))
    }
    setOptimizing(false)
  }

  const load = async () => {
    setLoading(true)
    try {
      const res = await fetch('/api/system/health')
      if (res.ok) setHealth(await res.json())
    } catch (e) { console.error(e) }
    setLoading(false)
  }

  useEffect(() => { load() }, [])

  return (
    <Layout user={user} currentPath="/settings/health" title="System Health">
      <div className="mb-6 flex items-center justify-between">
        <div>
          <h2 className="text-xl font-bold text-white">System Health</h2>
          <p className="text-sm text-slate-500">Real-time hardware & software metrics</p>
        </div>
        <button onClick={load} className="btn-ghost" disabled={loading}>
          <RefreshCw size={14} className={loading ? 'animate-spin' : ''} /> Refresh
        </button>
      </div>

      {loading && !health && (
        <div className="text-center py-20">
          <RefreshCw size={28} className="animate-spin text-brand-400 mx-auto mb-3" />
          <p className="text-slate-500">Loading system stats…</p>
        </div>
      )}

      {health && (
        <>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
            <StatBlock
              icon={MemoryStick}
              label="Memory Usage"
              value={`${health.memory?.used_mb ?? '—'} MB`}
              sub={`of ${health.memory?.total_mb ?? '—'} MB total`}
              percent={health.memory?.percent}
              iconColor="text-purple-400"
            />
            <StatBlock
              icon={HardDrive}
              label="Disk Usage"
              value={`${health.disk?.used_gb ?? '—'} GB`}
              sub={`of ${health.disk?.total_gb ?? '—'} GB · ${health.disk?.free_gb ?? '—'} GB free`}
              percent={health.disk?.percent}
              iconColor="text-brand-400"
            />
            <StatBlock
              icon={Clock}
              label="System Uptime"
              value={fmt(health.uptime)}
              iconColor="text-green-400"
            />
            <StatBlock
              icon={Thermometer}
              label="CPU Temperature"
              value={health.cpu_temp_c != null ? `${health.cpu_temp_c}°C` : 'N/A'}
              sub={health.cpu_temp_c != null ? (health.cpu_temp_c > 70 ? '⚠ Hot' : 'Normal') : 'Not available'}
              percent={health.cpu_temp_c != null ? Math.min(health.cpu_temp_c * 100 / 85, 100) : undefined}
              iconColor={health.cpu_temp_c > 70 ? 'text-red-400' : 'text-yellow-400'}
            />
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="card">
              <h3 className="font-semibold text-white text-sm mb-4 flex items-center gap-2">
                <Database size={16} className="text-brand-400" /> Database
              </h3>
              <div className="space-y-3 text-sm">
                <div className="flex justify-between">
                  <span className="text-slate-500">Database size</span>
                  <span className="text-white font-mono">{health.db_size_mb} MB</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">Total queries stored</span>
                  <span className="text-white font-mono">{health.total_queries?.toLocaleString()}</span>
                </div>
                {health.db_journal_mode && (
                  <Row label="Journal mode" value={health.db_journal_mode.toUpperCase()} />
                )}
                {health.db_reclaimable_mb != null && (
                  <Row label="Reclaimable space" value={`${health.db_reclaimable_mb} MB`}
                       valueClass={health.db_reclaimable_mb > 100 ? 'text-yellow-400' : 'text-white'} />
                )}
                {user?.role === 'admin' ? (
                  <div className="pt-2">
                    <button onClick={optimizeDb} className="btn-ghost" disabled={optimizing}>
                      <Wrench size={14} className={optimizing ? 'animate-spin' : ''} /> Optimize database
                    </button>
                    {optMsg && <p className="text-xs text-slate-500 mt-2">{optMsg}</p>}
                  </div>
                ) : null}
              </div>
            </div>

            <div className="card">
              <h3 className="font-semibold text-white text-sm mb-4 flex items-center gap-2">
                <Server size={16} className="text-green-400" /> Memory Detail
              </h3>
              <div className="space-y-3 text-sm">
                <div className="flex justify-between">
                  <span className="text-slate-500">Used</span>
                  <span className="text-red-400 font-mono">{health.memory?.used_mb} MB</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">Free</span>
                  <span className="text-green-400 font-mono">{health.memory?.free_mb} MB</span>
                </div>
                <GaugeBar percent={health.memory?.percent} />
                <p className="text-xs text-slate-600">{health.memory?.percent}% used</p>
              </div>
            </div>

            <DnsEngineCard engine={health.dns_engine} />
          </div>
        </>
      )}
    </Layout>
  )
}

SystemHealth.propTypes = { user: PropTypes.object }
