import React, { useEffect, useRef, useState } from 'react'
import PropTypes from 'prop-types'
import CategoryBadge, { CATEGORY_OPTIONS, categoryLabel } from '../components/CategoryBadge'
import Layout from '../components/Layout'
import { useAlert } from '../components/Toast'
import useLiveDevices from '../hooks/useLiveDevices'
import writeClipboard from '../utils/copyText'
import {
  Play, Pause, Download, Shield, Activity, 
  CheckCircle, Search, Trash, 
  Lock, Unlock, Database, ArrowRight,
  X, Sparkles, ChevronLeft, ChevronRight, EyeOff,
  Layers, Zap, Radio, ShieldAlert, SlidersHorizontal,
  Copy, Filter, ExternalLink, Info
} from 'lucide-react'

const STATUS_LABELS = {
  allowed:         { label: 'Allowed',           cls: 'badge-green' },
  blocked_pattern: { label: 'Blocked (Pattern)', cls: 'badge-red' },
  blocked_domain:  { label: 'Blocked (Domain)',  cls: 'badge-red' },
  blocked_list:    { label: 'Blocked (List)',    cls: 'badge-red' },
  blocked_ai:      { label: 'Blocked (AI)',      cls: 'badge-red' },
  blocked_client:  { label: 'Blocked (Client)',  cls: 'badge-red' },
  nxdomain:        { label: 'NXDOMAIN',          cls: 'badge-gray' },
}

const BLOCKED_STATUSES = new Set([
  'blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client',
])

const RESOLUTION_ICONS = {
  'Cache': Database,
  'Blocked (Gravity)': Shield,
  'Blocked (Domain)': Shield,
  'Blocked (Pattern)': Shield,
  'Blocked (AI)': Sparkles,
  'Blocked (Client)': Shield,
  'Blocked (CNAME Uncloaking)': Layers,
  'Blocked (Canary)': Lock,
  'Blocked (Adblock)': Zap,
  'Blocked (DNS Rebinding)': ShieldAlert,
  'Blocked (Rate Limit)': Activity,
  'ECH Guard': Radio,
}

function getCsrf() {
  return document.cookie.split(';').find(c => c.trim().startsWith('csrftoken='))?.split('=')[1] || ''
}

// Safety score 0-100, higher is safer. Same cut-offs as the domain detail page.
function scoreClass(score) {
  if (score >= 70) return 'text-emerald-400'
  return score <= 30 ? 'text-rose-400' : 'text-amber-400'
}

function CategoryCell({ info }) {
  if (!info) return <span className="text-slate-600">—</span>
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
      {info.category && (
        <span title={`From ${info.matched}${info.confidence ? ` · ${info.confidence} confidence` : ''}`}>
          <CategoryBadge name={info.category} />
        </span>
      )}
      {info.score != null && (
        <span className={`font-mono font-semibold ${scoreClass(info.score)}`} title="Safety score out of 100. Higher is safer.">
          {info.score}
        </span>
      )}
    </span>
  )
}
CategoryCell.propTypes = { info: PropTypes.object }

function QueryInspector({ entry, info, onClose }) {
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState(null)
  const [aiExplanation, setAiExplanation] = useState(null)
  const [aiTrust, setAiTrust] = useState(null)
  const [askingAi, setAskingAi] = useState(false)

  const { domain } = entry

  useEffect(() => {
    setResult(null)
    setAiExplanation(null)
    setAiTrust(null)
    if (!domain) return
    fetch('/api/blocks/domains/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
      body: JSON.stringify({ domain }),
    })
      .then(r => r.json())
      .then(setResult)
  }, [domain])

  const blockDomain = async () => {
    setLoading(true)
    await fetch('/api/blocks/domains', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
      body: JSON.stringify({ domain, block_type: 'exact', layer: 'proxy', enabled: true }),
    })
    setLoading(false)
    onClose()
  }

  const allowDomain = async () => {
    setLoading(true)
    await fetch('/api/blocks/allowlist', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
      body: JSON.stringify({ domain, allow_type: 'exact', enabled: true }),
    })
    setLoading(false)
    onClose()
  }

  const excludeFromLogs = async () => {
    setLoading(true)
    await fetch('/api/system/log-exclusions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
      body: JSON.stringify({ domain, rule_type: 'exact', comment: 'Excluded from Query Inspector', enabled: true }),
    })
    setLoading(false)
    onClose()
  }

  const askAi = async () => {
    setAskingAi(true)
    try {
      const res = await fetch(`/api/ai/explain?domain=${encodeURIComponent(domain)}`)
      const data = await res.json()
      if (res.ok) {
        setAiExplanation(data.explanation)
        setAiTrust(data.trust || null)
      } else {
        setAiExplanation(`Error: ${data.error}`)
        setAiTrust(null)
      }
    } finally {
      setAskingAi(false)
    }
  }

  return (
    <div className="card animate-slide-in w-full md:w-80 shrink-0 h-fit sticky top-20">
      <div className="flex items-center justify-between mb-4">
        <h3 className="font-semibold text-white text-sm">Query Inspector</h3>
        <button onClick={onClose} className="text-slate-500 hover:text-white">
          <X size={16} />
        </button>
      </div>

      <div className="mb-4">
        <p className="font-mono text-xs text-brand-400 break-all">{domain}</p>
        <p className="text-[10px] text-slate-600 mt-1">{new Date(entry.timestamp).toLocaleString()}</p>
      </div>

      <div className="space-y-4">
        <div className="bg-surface-100 rounded-lg p-3 space-y-2 text-[11px]">
          <div className="flex justify-between">
            <span className="text-slate-500">Status</span>
            <span className={STATUS_LABELS[entry.status]?.cls || 'badge-gray'}>{entry.status}</span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-500">Category / Score</span>
            <CategoryCell info={info} />
          </div>
          <div className="flex justify-between">
            <span className="text-slate-500">Resolved By</span>
            <span className="text-slate-300 font-medium flex items-center gap-1">
               {entry.resolved_by === 'Cache' ? <Database size={10} /> : <ArrowRight size={10} />}
               {entry.resolved_by || '—'}
            </span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-500">DNSSEC</span>
            <span className={`font-bold flex items-center gap-1 ${entry.dnssec_status === 'SECURE' ? 'text-green-500' : 'text-slate-400'}`}>
               {entry.dnssec_status === 'SECURE' ? <Lock size={10} /> : <Unlock size={10} />}
               {entry.dnssec_status}
            </span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-500">TTL</span>
            <span className="text-slate-300">{entry.ttl}s</span>
          </div>
          <div className="flex justify-between">
            <span className="text-slate-500">Response Time</span>
            <span className="text-slate-300">{entry.response_time_ms?.toFixed(2)} ms</span>
          </div>
          {entry.resolved_ip && (
            <div className="flex justify-between border-t border-slate-700/50 pt-1 mt-1">
              <span className="text-slate-500">Answer</span>
              <span className="text-slate-300 font-mono truncate ml-4" title={entry.resolved_ip}>{entry.resolved_ip}</span>
            </div>
          )}
          {result && (
            <div className="flex justify-between border-t border-slate-700/50 pt-1 mt-1">
              <span className="text-slate-500">Live match</span>
              <span className="text-slate-300">{result.result}{result.rule ? ` (${result.rule})` : ''}</span>
            </div>
          )}
        </div>

        <div className="flex flex-col gap-2">
          <div className="flex gap-2">
            <button onClick={blockDomain} disabled={loading} className="btn-danger flex-1 justify-center text-xs py-1.5">
              <Shield size={12} /> Block
            </button>
            <button onClick={allowDomain} disabled={loading} className="btn-success flex-1 justify-center text-xs py-1.5">
              <CheckCircle size={12} /> Allow
            </button>
          </div>
          <button 
            onClick={excludeFromLogs} 
            disabled={loading} 
            className="btn-ghost justify-center text-xs py-1.5 border border-slate-700/50 hover:border-amber-500/50 hover:bg-amber-500/5 text-amber-400"
            title="Exclude this domain from being recorded in future QueryLogs"
          >
            <EyeOff size={12} /> Exclude from QueryLog
          </button>
          <a 
            href={`/domains/detail?domain=${domain}`}
            className="btn-ghost justify-center text-xs py-1.5 border border-slate-700/50 hover:border-brand-500/50 hover:bg-brand-500/5 text-brand-400"
          >
            <Activity size={12} /> View Full Analytics
          </a>
        </div>

        <div className="pt-2">
          {!aiExplanation ? (
            <button 
              onClick={askAi} 
              disabled={askingAi} 
              className="w-full flex items-center justify-center gap-2 py-2 text-xs font-bold rounded-lg border border-purple-500/30 bg-purple-500/10 text-purple-400 hover:bg-purple-500/20 disabled:opacity-50 transition-colors"
            >
              <Sparkles size={14} className={askingAi ? 'animate-pulse' : ''} />
              {askingAi ? 'Analyzing...' : 'Ask AI Analysis'}
            </button>
          ) : (
            <div className="p-3 bg-purple-500/10 border border-purple-500/20 rounded-lg text-xs leading-relaxed text-slate-300">
              <div className="flex items-center justify-between gap-2 font-bold text-purple-400 mb-2">
                <span className="flex items-center gap-2"><Sparkles size={12} /> AI Insight</span>
                {aiTrust && (
                  <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
                    Trust {aiTrust.trust_score}/100 · {aiTrust.label}
                  </span>
                )}
              </div>
              {aiExplanation}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
QueryInspector.propTypes = { entry: PropTypes.object, info: PropTypes.object, onClose: PropTypes.func }

function getQueryParam(name) {
  try {
    return new URLSearchParams(window.location.search).get(name) || ''
  } catch {
    return ''
  }
}

function RowContextMenu({ x, y, entry, onClose, onAction }) {
  const menuRef = useRef(null)
  const [pos, setPos] = useState({ x, y })

  useEffect(() => {
    const el = menuRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    const pad = 8
    let nextX = x
    let nextY = y
    if (x + rect.width > window.innerWidth - pad) {
      nextX = Math.max(pad, window.innerWidth - rect.width - pad)
    }
    if (y + rect.height > window.innerHeight - pad) {
      nextY = Math.max(pad, window.innerHeight - rect.height - pad)
    }
    setPos({ x: nextX, y: nextY })
  }, [x, y])

  useEffect(() => {
    const close = () => onClose()
    const onKey = (ev) => { if (ev.key === 'Escape') close() }
    window.addEventListener('keydown', onKey)
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
    }
  }, [onClose])

  const items = [
    { key: 'inspect', label: 'Inspect Query', icon: Info },
    { sep: true },
    { key: 'block', label: 'Block Domain', icon: Shield, danger: true },
    { key: 'allow', label: 'Allow Domain', icon: CheckCircle, success: true },
    { key: 'exclude', label: 'Exclude from Query Log', icon: EyeOff, warn: true },
    { sep: true },
    { key: 'filter_domain', label: 'Filter by Domain', icon: Filter },
    { key: 'filter_client', label: 'Filter by Client IP', icon: Filter },
    { sep: true },
    { key: 'analytics', label: 'View Domain Analytics', icon: Activity },
    { key: 'copy_domain', label: 'Copy Domain', icon: Copy },
    { key: 'copy_client', label: 'Copy Client IP', icon: Copy },
    { sep: true },
    { key: 'clear_device', label: "Clear This Device's Logs", icon: Trash, danger: true },
  ]

  return (
    <>
      <div className="fixed inset-0 z-40" onClick={onClose} onContextMenu={(ev) => { ev.preventDefault(); onClose() }} />
      <div
        ref={menuRef}
        className="fixed z-50 min-w-[210px] py-1.5 rounded-xl border border-slate-700/80 bg-slate-900/95 backdrop-blur-md shadow-2xl shadow-black/40 animate-fade-in"
        style={{ left: pos.x, top: pos.y }}
        onContextMenu={(ev) => ev.preventDefault()}
      >
        <div className="px-3 py-2 border-b border-slate-800/80 mb-1">
          <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">Query Actions</p>
          <p className="text-[11px] font-mono text-brand-400 truncate mt-0.5" title={entry.domain}>{entry.domain}</p>
        </div>
        {items.map((item, idx) => {
          if (item.sep) {
            return <div key={`sep-${idx}`} className="my-1 border-t border-slate-800/80" />
          }
          const Icon = item.icon
          return (
            <button
              key={item.key}
              type="button"
              className={`w-full flex items-center gap-2.5 px-3 py-2 text-left text-xs transition-colors ${
                item.danger ? 'text-rose-300 hover:bg-rose-500/10' :
                item.success ? 'text-emerald-300 hover:bg-emerald-500/10' :
                item.warn ? 'text-amber-300 hover:bg-amber-500/10' :
                'text-slate-300 hover:bg-slate-800/80 hover:text-white'
              }`}
              onClick={() => onAction(item.key, entry)}
            >
              <Icon size={14} className="shrink-0 opacity-80" />
              {item.label}
            </button>
          )
        })}
      </div>
    </>
  )
}
RowContextMenu.propTypes = {
  x: PropTypes.number,
  y: PropTypes.number,
  entry: PropTypes.object,
  onClose: PropTypes.func,
  onAction: PropTypes.func,
}

export default function QueryLog({ user, initialQueries = [] }) {
  const { alert, confirm, addToast } = useAlert()
  const initialClient = getQueryParam('client')
  const initialDevice = getQueryParam('device')
  const initialDomain = getQueryParam('domain')
  const initialStatus = getQueryParam('status')
  const initialModule = getQueryParam('module')
  const initialCategory = getQueryParam('category')
  const [entries, setEntries] = useState(initialQueries)
  const [paused, setPaused] = useState(false)
  const [selectedEntry, setSelectedEntry] = useState(null)
  const [filters, setFilters] = useState({
    status: initialStatus,
    module: initialModule,
    category: initialCategory,
    client: initialClient,
    device: initialDevice,
    domain: initialDomain,
  })
  const [draft, setDraft] = useState({ client: initialClient, domain: initialDomain })
  const [acting, setActing] = useState(null)
  const [loading, setLoading] = useState(false)
  const [page, setPage] = useState(1)
  const [pageSize] = useState(50)
  const [total, setTotal] = useState(initialQueries.length)
  const [totalPages, setTotalPages] = useState(1)
  const [contextMenu, setContextMenu] = useState(null)
  const [siteInfo, setSiteInfo] = useState({})  // domain → { category, score, … }, or null when unknown
  const [identifying, setIdentifying] = useState(false)
  const { live, failed: liveFailed } = useLiveDevices()
  const wsRef = useRef(null)
  const pausedRef = useRef(false)
  const filtersRef = useRef(filters)
  const pageRef = useRef(1)
  const siteInfoRef = useRef(siteInfo)
  const siteRequests = useRef({})  // domain → lookup in progress

  const quickBlock = async (domain) => {
    setActing({ domain, type: 'block' })
    const res = await fetch('/api/blocks/domains', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
      body: JSON.stringify({ domain, block_type: 'exact', layer: 'proxy', enabled: true }),
    })
    setActing(null)
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      await alert(data.domain ? data.domain[0] : 'Failed to block domain.', 'error')
    }
  }

  const quickAllow = async (domain) => {
    setActing({ domain, type: 'allow' })
    const res = await fetch('/api/blocks/allowlist', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
      body: JSON.stringify({ domain, allow_type: 'exact', enabled: true }),
    })
    setActing(null)
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      await alert(data.domain ? data.domain[0] : 'Failed to allow domain.', 'error')
    }
  }

  const quickExcludeFromLogs = async (domain) => {
    setActing({ domain, type: 'exclude' })
    const res = await fetch('/api/system/log-exclusions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
      body: JSON.stringify({ domain, rule_type: 'exact', comment: 'Excluded from Query Log context menu', enabled: true }),
    })
    setActing(null)
    if (res.ok) {
      await alert(`"${domain}" will no longer appear in future Query Log entries.`, 'success')
    } else {
      const data = await res.json().catch(() => ({}))
      await alert(data.domain ? data.domain[0] : 'Failed to exclude domain from logs.', 'error')
    }
  }

  const copyText = async (text, label) => {
    if (await writeClipboard(text)) {
      await alert(`${label} copied to clipboard.`, 'success')
    } else {
      await alert('Could not copy to clipboard.', 'error')
    }
  }

  const handleContextAction = async (action, entry) => {
    setContextMenu(null)
    const { domain, client_ip: clientIp } = entry

    switch (action) {
      case 'inspect':
        setSelectedEntry(entry)
        break
      case 'block':
        await quickBlock(domain)
        break
      case 'allow':
        await quickAllow(domain)
        break
      case 'exclude':
        await quickExcludeFromLogs(domain)
        break
      case 'filter_domain':
        setDraft(d => ({ ...d, domain }))
        setFilters(f => ({ ...f, domain }))
        break
      case 'filter_client':
        setDraft(d => ({ ...d, client: clientIp || '' }))
        setFilters(f => ({ ...f, client: clientIp || '', device: '' }))
        break
      case 'analytics':
        window.location.href = `/domains/detail?domain=${encodeURIComponent(domain)}`
        break
      case 'copy_domain':
        await copyText(domain, 'Domain')
        break
      case 'copy_client':
        if (clientIp) await copyText(clientIp, 'Client IP')
        break
      case 'clear_device':
        if (clientIp) await clearLogs(clientIp)
        break
      default:
        break
    }
  }

  const openContextMenu = (ev, entry) => {
    ev.preventDefault()
    ev.stopPropagation()
    setContextMenu({ x: ev.clientX, y: ev.clientY, entry })
  }

  useEffect(() => { pausedRef.current = paused }, [paused])
  useEffect(() => { filtersRef.current = filters }, [filters])
  useEffect(() => { pageRef.current = page }, [page])
  useEffect(() => { siteInfoRef.current = siteInfo }, [siteInfo])

  const loadPage = async (nextPage = 1, nextFilters = filters) => {
    const params = new URLSearchParams()
    if (nextFilters.status) params.set('status', nextFilters.status)
    if (nextFilters.module) params.set('module', nextFilters.module)
    if (nextFilters.category) params.set('category', nextFilters.category)
    if (nextFilters.client) params.set('client', nextFilters.client)
    if (nextFilters.device) params.set('device', nextFilters.device)
    if (nextFilters.domain) params.set('domain', nextFilters.domain)
    params.set('page', String(nextPage))
    params.set('page_size', String(pageSize))
    setLoading(true)
    try {
      const res = await fetch(`/api/queries?${params.toString()}`)
      const data = await res.json()
      if (Array.isArray(data?.results)) {
        setEntries(data.results)
        setTotal(data.count || 0)
        setTotalPages(data.total_pages || 1)
        setPage(data.page || nextPage)
      } else if (Array.isArray(data)) {
        setEntries(data)
        setTotal(data.length)
        setTotalPages(1)
        setPage(1)
      }
    } catch (e) {
      console.error(e)
    }
    setLoading(false)
  }

  // Debounce text filters → backend
  useEffect(() => {
    const t = setTimeout(() => {
      setFilters(f => {
        if (f.domain === draft.domain && f.client === draft.client) return f
        return { ...f, domain: draft.domain.trim(), client: draft.client.trim() }
      })
    }, 350)
    return () => clearTimeout(t)
  }, [draft.domain, draft.client])

  // Filters change → fetch from API
  useEffect(() => {
    loadPage(1, filters)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters.status, filters.module, filters.category, filters.client, filters.device, filters.domain])

  // Saved categories for these names, or null if the lookup failed. Never calls AI.
  const fetchSites = async (domains) => {
    try {
      const res = await fetch('/api/queries/categories', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
        body: JSON.stringify({ domains }),
      })
      if (!res.ok) return null
      const { items } = await res.json()
      setSiteInfo(prev => ({ ...Object.fromEntries(domains.map(d => [d, null])), ...prev, ...items }))
      return items
    } catch (e) {
      console.error(e)
      return null
    }
  }

  const liveRowInCategory = async (domain, category) => {
    let info = siteInfoRef.current[domain]
    if (info === undefined) {
      siteRequests.current[domain] ||= fetchSites([domain]).finally(() => { delete siteRequests.current[domain] })
      const items = await siteRequests.current[domain]
      if (!items) return false
      info = items[domain]
    }
    return (info?.category || 'none') === category
  }

  useEffect(() => {
    const connect = () => {
      const protocol = location.protocol === 'https:' ? 'wss' : 'ws'
      const ws = new WebSocket(`${protocol}://${location.host}/ws/queries`)
      wsRef.current = ws
      ws.onmessage = async (event) => {
        if (pausedRef.current) return
        if (pageRef.current !== 1) return
        const data = JSON.parse(event.data)
        const f = filtersRef.current
        if (f.status === 'blocked') {
          if (!BLOCKED_STATUSES.has(data.status) && !data.status?.startsWith('blocked')) return
        } else if (f.status && data.status !== f.status) {
          return
        }
        if (f.module) {
          // Live WS filtering for module
          const rb = data.resolved_by || ''
          const mr = data.matched_rule || ''
          if (f.module === 'cname' && !rb.includes('CNAME') && !mr.startsWith('CNAME')) return
          if (f.module === 'canary' && !rb.includes('Canary') && !mr.startsWith('Canary')) return
          if (f.module === 'dga' && data.status !== 'blocked_ai' && !rb.includes('AI')) return
          if (f.module === 'adblock' && !rb.includes('Adblock') && !mr.startsWith('Adblock:')) return
          if (f.module === 'rebinding' && !rb.includes('DNS Rebinding') && !mr.includes('DNS Rebinding')) return
          if ((f.module === 'ech' || f.module === 'https_ech') && !rb.includes('ECH Guard')) return
          if (f.module === 'rate_limit' && !rb.includes('Rate Limit') && !mr.includes('Rate Limit')) return
        }
        if (f.client && !data.client_ip?.includes(f.client)) return
        if (f.device && data.client_ip !== f.device) return
        if (f.domain && !data.domain?.includes(f.domain)) return
        if (f.category) {
          if (!(await liveRowInCategory(data.domain, f.category))) return
          // The view may have changed while the category was looked up.
          if (pausedRef.current || pageRef.current !== 1 || filtersRef.current !== f) return
        }
        setEntries(prev => [data, ...prev].slice(0, pageSize))
        setTotal(t => t + 1)
      }
      ws.onclose = () => setTimeout(connect, 3000)
    }
    connect()
    return () => wsRef.current?.close()
  }, [pageSize])

  // Look up saved categories for names not asked about yet, including live rows.
  useEffect(() => {
    const missing = [...new Set(entries.map(e => e.domain))].filter(d => d && !(d in siteInfo))
    if (!missing.length) return undefined
    const t = setTimeout(() => fetchSites(missing), 300)
    return () => clearTimeout(t)
  }, [entries, siteInfo])

  const identifySites = async () => {
    const domains = [...new Set(entries.map(e => e.domain))]
      .filter(d => d && (!siteInfo[d]?.category || siteInfo[d].score == null))
    if (!domains.length) {
      addToast('Every website on this page already has a category and score.', 'success')
      return
    }
    setIdentifying(true)
    try {
      const res = await fetch('/api/queries/categories/identify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
        body: JSON.stringify({ domains }),
      })
      const data = await res.json().catch(() => ({}))
      if (res.ok) {
        setSiteInfo(prev => ({ ...prev, ...data.items }))
        if (filtersRef.current.category) loadPage(pageRef.current, filtersRef.current)
        addToast(
          `Identified ${data.identified} website${data.identified === 1 ? '' : 's'}.${data.remaining ? ` ${data.remaining} left, click again to continue.` : ''}`,
          'success',
        )
      } else {
        await alert(data.error || data.detail || 'Could not identify these websites.', 'error')
      }
    } catch {
      await alert('Could not reach DNS Shield.', 'error')
    } finally {
      setIdentifying(false)
    }
  }

  const goToPage = (p) => {
    const next = Math.min(Math.max(p, 1), totalPages)
    loadPage(next, filters)
  }

  const applySearch = () => {
    setFilters(f => ({
      ...f,
      domain: draft.domain.trim(),
      client: draft.client.trim(),
    }))
  }

  // With an IP, clears only that device. Without one, clears every device.
  const clearLogs = async (ip = '') => {
    const name = deviceName(ip)
    const ok = await confirm(
      ip
        ? `Permanently delete all query logs of ${name === ip ? ip : `${name} (${ip})`}? This includes entries hidden by your other filters. Other devices keep their logs.`
        : 'Permanently delete the query logs of ALL devices? Dashboard statistics start again from zero.',
      { title: ip ? `Clear logs of ${name}` : 'Clear all logs', confirmLabel: ip ? 'Clear this device' : 'Clear all', danger: true },
    )
    if (!ok) return
    setActing({ domain: '', type: 'clear' })
    try {
      const res = await fetch('/api/system/clear-queries', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
        body: JSON.stringify(ip ? { device: ip } : {}),
      })
      const data = await res.json().catch(() => ({}))
      if (res.ok) {
        setSelectedEntry(null)
        addToast(`Cleared ${(data.deleted || 0).toLocaleString()} log entries${ip ? ` of ${name}` : ''}.`, 'success')
        await loadPage(1, filtersRef.current)
      } else {
        await alert(data.error || 'Could not clear the logs.', 'error')
      }
    } catch {
      await alert('Could not reach DNS Shield. The logs may not have been cleared.', 'error')
    } finally {
      setActing(null)
    }
  }

  // A device and typed Client IP text would fight each other, so using one clears the other.
  const pickDevice = (ip) => {
    setDraft(d => ({ ...d, client: '' }))
    setFilters(f => ({ ...f, device: ip, client: '' }))
  }
  const typeClient = (client) => {
    setDraft(d => ({ ...d, client }))
    setFilters(f => (f.device ? { ...f, device: '' } : f))
  }

  const liveUnavailable = liveFailed || (live && !live.available)
  const devices = (!liveUnavailable && live?.devices) || []
  const deviceName = (ip) => devices.find(d => d.ip === ip)?.name || ip
  const clearing = acting?.type === 'clear'
  const deviceMissing = filters.device && !devices.some(d => d.ip === filters.device)

  return (
    <Layout user={user} currentPath="/queries" title="Query Log">
      <div className="flex flex-wrap items-center gap-2 mb-4">
        <h2 className="text-xl font-bold text-white">Query Log</h2>
        <div className="flex flex-wrap items-center gap-2 ml-auto">
          <input
            className="input w-36 text-xs py-1.5"
            placeholder="Filter domain…"
            value={draft.domain}
            onChange={e => setDraft(d => ({ ...d, domain: e.target.value }))}
            onKeyDown={e => e.key === 'Enter' && applySearch()}
          />
          <input
            className="input w-28 text-xs py-1.5"
            placeholder="Client IP…"
            value={draft.client}
            onChange={e => typeClient(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && applySearch()}
          />
          <select
            className="input w-48 text-xs py-1.5"
            aria-label="Filter by connected device"
            title="Devices that looked something up in the last few minutes"
            value={filters.device}
            onChange={e => pickDevice(e.target.value)}
          >
            <option value="">{liveUnavailable ? 'Connected devices unavailable' : `Connected devices (${devices.length})`}</option>
            {deviceMissing && <option value={filters.device}>{filters.device} (not active now)</option>}
            {devices.map(d => (
              <option key={d.ip} value={d.ip}>{d.name && d.name !== d.ip ? `${d.name} (${d.ip})` : d.ip}</option>
            ))}
          </select>
          <select
            className="input w-36 text-xs py-1.5"
            value={filters.status}
            onChange={e => setFilters(f => ({ ...f, status: e.target.value }))}
          >
            <option value="">All statuses</option>
            <option value="blocked">All blocked</option>
            {Object.entries(STATUS_LABELS).map(([v, { label }]) => (
              <option key={v} value={v}>{label}</option>
            ))}
          </select>
          <select
            className="input w-36 text-xs py-1.5"
            aria-label="Filter by website category"
            value={filters.category}
            onChange={e => setFilters(f => ({ ...f, category: e.target.value }))}
          >
            <option value="">All categories</option>
            {CATEGORY_OPTIONS.map(c => <option key={c} value={c}>{categoryLabel(c)}</option>)}
            <option value="none">Not identified</option>
          </select>
          <button className="btn-ghost text-xs" disabled={loading} onClick={applySearch}>
            <Search size={14} /> {loading ? 'Searching…' : 'Search'}
          </button>
          {user?.role === 'admin' && (
            <button
              onClick={identifySites}
              disabled={identifying || !entries.length}
              className="btn-ghost text-xs disabled:opacity-40"
              title="Use AI to find the category and safety score of websites on this page"
            >
              <Sparkles size={14} className={identifying ? 'animate-pulse' : ''} /> {identifying ? 'Identifying…' : 'Identify'}
            </button>
          )}
          <button onClick={() => setPaused(p => !p)} className={paused ? 'btn-success' : 'btn-ghost'}>
            {paused ? <Play size={14} /> : <Pause size={14} />}
            {paused ? 'Resume' : 'Pause'}
          </button>

          <div className="h-4 w-px bg-slate-700 mx-1 hidden sm:block" />

          {filters.device && (
            <button
              onClick={() => clearLogs(filters.device)}
              disabled={clearing}
              className="btn-ghost text-red-400 disabled:opacity-40"
              title={`Delete only the logs of ${deviceName(filters.device)}`}
            >
              <Trash size={14} /> Clear <span className="max-w-[9rem] truncate">{deviceName(filters.device)}</span>
            </button>
          )}
          <button
            onClick={() => clearLogs()}
            disabled={clearing}
            className="btn-ghost text-red-400 disabled:opacity-40"
            title="Delete the logs of every device"
          >
            <Trash size={14} /> Clear all
          </button>
          <button onClick={() => window.open('/api/queries/export', '_blank')} className="btn-ghost">
            <Download size={14} /> CSV
          </button>
        </div>
      </div>

      {/* ─── MODULE QUICK-FILTER CHIPS ─────────────────────────────────────── */}
      <div className="flex items-center gap-1.5 overflow-x-auto pb-1 mb-3 scrollbar-none text-xs">
        <span className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider shrink-0 mr-1 flex items-center gap-1">
          <SlidersHorizontal size={12} /> Modules:
        </span>
        {[
          { key: '', label: 'All Modules' },
          { key: 'cname', label: 'CNAME Uncloaked', icon: Layers, activeCls: 'bg-indigo-500/20 text-indigo-300 border-indigo-500/40' },
          { key: 'canary', label: 'DoH Canary', icon: Lock, activeCls: 'bg-amber-500/20 text-amber-300 border-amber-500/40' },
          { key: 'dga', label: 'DGA / AI', icon: Sparkles, activeCls: 'bg-sky-500/20 text-sky-300 border-sky-500/40' },
          { key: 'adblock', label: 'Adblock Engine', icon: Zap, activeCls: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40' },
          { key: 'rebinding', label: 'DNS Rebinding', icon: ShieldAlert, activeCls: 'bg-rose-500/20 text-rose-300 border-rose-500/40' },
          { key: 'ech', label: 'ECH Guard', icon: Radio, activeCls: 'bg-cyan-500/20 text-cyan-300 border-cyan-500/40' },
          { key: 'rate_limit', label: 'Rate Limit', icon: Activity, activeCls: 'bg-purple-500/20 text-purple-300 border-purple-500/40' },
        ].map(chip => {
          const Icon = chip.icon
          const isSelected = (filters.module || '') === chip.key
          return (
            <button
              key={chip.key}
              onClick={() => setFilters(f => ({ ...f, module: chip.key }))}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border transition-colors shrink-0 ${
                isSelected
                  ? chip.activeCls || 'bg-brand-500/20 text-brand-300 border-brand-500/40 font-semibold'
                  : 'bg-slate-900/80 text-slate-400 border-slate-800 hover:border-slate-700 hover:text-slate-200'
              }`}
            >
              {Icon && <Icon size={12} />}
              {chip.label}
            </button>
          )
        })}
      </div>

      {/* Main content + inspector */}
      <div className="flex gap-4">
        <div
          className="flex-1 card overflow-hidden p-0 flex flex-col"
          style={{ maxHeight: 'calc(100vh - 180px)' }}
        >
          <div className="overflow-auto flex-1 min-h-0">
            <table className="w-full text-xs min-w-[600px]">
              <thead className="sticky top-0 bg-surface-50 border-b border-slate-700 z-10">
                <tr className="text-slate-400 font-medium">
                  <th className="text-left px-4 py-3">Time</th>
                  <th className="text-left px-4 py-3">Domain</th>
                  <th className="text-left px-4 py-3">Category / Score</th>
                  <th className="text-left px-4 py-3 hidden sm:table-cell">Type</th>
                  <th className="text-left px-4 py-3 hidden sm:table-cell">Client</th>
                  <th className="text-left px-4 py-3">Status</th>
                  <th className="text-left px-4 py-3 hidden lg:table-cell">Answered By / Rule</th>
                  <th className="text-right px-4 py-3 hidden md:table-cell">ms</th>
                  <th className="text-center px-4 py-3">Actions</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((e) => {
                  const s = STATUS_LABELS[e.status] || { label: e.status, cls: 'badge-gray' }
                  const ts = e.timestamp ? new Date(e.timestamp).toLocaleTimeString() : '—'
                  const isSelected = selectedEntry?.id === e.id || (
                    selectedEntry &&
                    !e.id &&
                    selectedEntry.timestamp === e.timestamp &&
                    selectedEntry.domain === e.domain
                  )
                  return (
                    <tr
                      key={e.id || `${e.timestamp}-${e.domain}-${e.query_type}`}
                      className={`table-row-hover border-b border-slate-800/50 cursor-[context-menu] ${
                        isSelected ? 'bg-brand-500/5' : ''
                      }`}
                      onClick={() => {
                        setContextMenu(null)
                        setSelectedEntry(isSelected ? null : e)
                      }}
                      onContextMenu={(ev) => openContextMenu(ev, e)}
                    >
                      <td className="px-4 py-2 text-slate-500 font-mono whitespace-nowrap">{ts}</td>
                      <td className="px-4 py-2 font-mono text-slate-200 max-w-[120px] md:max-w-xs truncate">
                        <span className="inline-flex items-center gap-1.5">
                          {e.dnssec_status === 'SECURE' && <Lock size={12} className="text-green-500" />}
                          {e.dnssec_status === 'INSECURE' && <Unlock size={12} className="text-yellow-500" />}
                          {e.domain}
                        </span>
                      </td>
                      <td className="px-4 py-2"><CategoryCell info={siteInfo[e.domain]} /></td>
                      <td className="px-4 py-2 text-slate-500 hidden sm:table-cell">{e.query_type}</td>
                      <td className="px-4 py-2 text-slate-400 font-mono hidden sm:table-cell">{e.client_ip}</td>
                      <td className="px-4 py-2">
                        <span className="inline-flex items-center gap-1.5">
                          <span className={s.cls}>{s.label}</span>
                          {e.resolved_by === 'Cache' && <Database size={12} className="text-brand-400" />}
                        </span>
                      </td>
                      <td className="px-4 py-2 hidden lg:table-cell">
                        <div className="flex items-center gap-1.5 text-slate-500 italic">
                          {(() => {
                            const Icon = RESOLUTION_ICONS[e.resolved_by] || ArrowRight
                            const text = e.status?.startsWith('blocked') ? (e.matched_rule || 'Blocklist') : (e.resolved_by || '—')
                            return (
                              <>
                                <Icon size={12} className="shrink-0" />
                                <span className="truncate max-w-[150px]" title={text}>{text}</span>
                              </>
                            )
                          })()}
                        </div>
                      </td>
                      <td className="px-4 py-2 text-right text-slate-500 hidden md:table-cell">
                        {e.response_time_ms != null ? e.response_time_ms.toFixed(1) : '—'}
                      </td>
                      <td className="px-4 py-2">
                        <div className="flex items-center justify-center gap-2">
                          <button
                            onClick={(ev) => { ev.stopPropagation(); quickBlock(e.domain) }}
                            className="p-1 hover:text-red-400 text-slate-600"
                            title="Quick Block"
                          >
                            <Shield size={14} className={acting?.domain === e.domain && acting?.type === 'block' ? 'animate-spin' : ''} />
                          </button>
                          <button
                            onClick={(ev) => { ev.stopPropagation(); quickAllow(e.domain) }}
                            className="p-1 hover:text-green-400 text-slate-600"
                            title="Quick Allow"
                          >
                            <CheckCircle size={14} className={acting?.domain === e.domain && acting?.type === 'allow' ? 'animate-spin' : ''} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            {!entries.length && (
              <div className="text-center py-12 text-slate-600">
                {loading
                  ? 'Loading…'
                  : paused
                    ? 'Feed paused. Resume to see new queries.'
                    : filters.status || filters.category || filters.client || filters.device || filters.domain
                      ? 'No queries match these filters.'
                      : 'Waiting for DNS queries…'}
              </div>
            )}
          </div>

          <div className="shrink-0 flex items-center justify-between gap-3 px-4 py-3 border-t border-slate-700 bg-surface-50">
            <p className="text-[11px] text-slate-400">
              {loading ? 'Loading…' : (
                <>
                  <span className="text-white font-medium">{total.toLocaleString()}</span> total
                  {total > 0 && <> · page <span className="text-white font-medium">{page}</span> of {totalPages}</>}
                  {(filters.domain || filters.client || filters.device || filters.status || filters.category) && (
                    <span className="text-brand-400"> · filtered</span>
                  )}
                </>
              )}
            </p>
            <div className="flex items-center gap-2">
              <button
                className="btn-ghost text-xs py-1.5 px-3 disabled:opacity-40"
                disabled={loading || page <= 1}
                onClick={() => goToPage(page - 1)}
              >
                <ChevronLeft size={14} /> Prev
              </button>
              <button
                className="btn-ghost text-xs py-1.5 px-3 disabled:opacity-40"
                disabled={loading || page >= totalPages}
                onClick={() => goToPage(page + 1)}
              >
                Next <ChevronRight size={14} />
              </button>
            </div>
          </div>
        </div>

        {/* Desktop side inspector */}
        {selectedEntry && (
          <div className="hidden md:block">
            <QueryInspector
              entry={selectedEntry}
              info={siteInfo[selectedEntry.domain]}
              onClose={() => setSelectedEntry(null)}
            />
          </div>
        )}
      </div>

      {/* Mobile inspector overlay */}
      {selectedEntry && (
        <div className="fixed inset-0 z-50 flex items-end md:hidden" onClick={() => setSelectedEntry(null)}>
          <div
            className="absolute inset-0 bg-black/60 backdrop-blur-sm"
          />
          <div
            className="relative z-10 w-full max-h-[80vh] overflow-y-auto rounded-t-2xl"
            onClick={e => e.stopPropagation()}
          >
            <QueryInspector
              entry={selectedEntry}
              info={siteInfo[selectedEntry.domain]}
              onClose={() => setSelectedEntry(null)}
            />
          </div>
        </div>
      )}

      {contextMenu && (
        <RowContextMenu
          x={contextMenu.x}
          y={contextMenu.y}
          entry={contextMenu.entry}
          onClose={() => setContextMenu(null)}
          onAction={handleContextAction}
        />
      )}
    </Layout>
  )
}

QueryLog.propTypes = {
  user: PropTypes.object,
  initialQueries: PropTypes.array,
}
