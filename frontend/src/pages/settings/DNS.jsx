import React, { useState, useEffect } from 'react'
import PropTypes from 'prop-types'
import Layout from '../../components/Layout'
import {
  Globe, Save, RefreshCw, CheckCircle, ShieldCheck, ShieldAlert,
  Wifi, Activity, CheckCircle2, XCircle, AlertTriangle, ArrowRight,
  Server, Cpu, Database, Radio, Zap, Layers, Lock, Sparkles,
  Copy, Check, Terminal
} from 'lucide-react'
import { Link } from '@inertiajs/react'
import writeClipboard from '../../utils/copyText'

function getCsrf() {
  return document.cookie.split(';').find(c => c.trim().startsWith('csrftoken='))?.split('=')[1] || ''
}

// Used by the proxy when a setting was never saved. Every other switch starts on.
const DEFAULTS = {
  disable_ipv6: 'false', anonymize_client_ip: 'false',
  upstream_mode: 'fallback', block_mode: 'nxdomain', block_page_allow_proceed: 'true',
}

export default function DNSSettings({ user, settings: initial = {} }) {
  const [settings, setSettings] = useState(initial)
  const [stored, setStored] = useState(initial)  // what the server has
  const [saved, setSaved] = useState(false)
  const [saving, setSaving] = useState(false)
  const [errors, setErrors] = useState({})
  const [reloading, setReloading] = useState(false)
  const [status, setStatus] = useState(null)
  const [statusLoading, setStatusLoading] = useState(true)
  const [diagLoading, setDiagLoading] = useState(false)
  const [diagResult, setDiagResult] = useState(null)
  const [copiedCmd, setCopiedCmd] = useState(null)
  const isAdmin = user?.role === 'admin'

  const copyText = async (text, id) => {
    if (!(await writeClipboard(text))) return
    setCopiedCmd(id)
    setTimeout(() => setCopiedCmd(null), 2500)
  }

  const fetchStatus = async () => {
    try {
      const res = await fetch('/api/system/status')
      if (res.ok) {
        const data = await res.json()
        setStatus(data)
      }
    } catch {
      // ignore
    } finally {
      setStatusLoading(false)
    }
  }

  const loadSettings = async () => {
    if (!initial || Object.keys(initial).length === 0) {
      try {
        const res = await fetch('/api/settings')
        if (res.ok) {
          const data = await res.json()
          setSettings(data)
          setStored(data)
        }
      } catch {
        // ignore
      }
    }
  }

  useEffect(() => {
    fetchStatus()
    loadSettings()
  }, [])

  const runDiagnostics = async () => {
    setDiagLoading(true)
    setDiagResult(null)
    try {
      const res = await fetch('/api/system/diagnostics', { method: 'POST' })
      if (res.ok) {
        const data = await res.json()
        setDiagResult(data)
        fetchStatus()
      } else {
        setDiagResult({ error: 'The test could not run.' })
      }
    } catch {
      setDiagResult({ error: 'Could not reach DNS Shield.' })
    } finally {
      setDiagLoading(false)
    }
  }

  // Only what changed on this page: other settings may have moved on since it was opened.
  const save = async () => {
    const changes = Object.fromEntries(changedKeys.map(k => [k, settings[k]]))
    setSaving(true)
    setErrors({})
    try {
      const res = await fetch('/api/settings', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
        body: JSON.stringify(changes),
      })
      if (res.ok) {
        setStored(s => ({ ...s, ...changes }))
        setSaved(true)
        setTimeout(() => setSaved(false), 3000)
      } else {
        const data = await res.json().catch(() => ({}))
        setErrors(data.errors || { form: 'The settings were not saved.' })
      }
    } catch {
      setErrors({ form: 'Could not reach DNS Shield. The settings were not saved.' })
    } finally {
      setSaving(false)
    }
  }

  const reloadProxy = async () => {
    setReloading(true)
    try {
      const res = await fetch('/api/system/reload-proxy', { method: 'POST', headers: { 'X-CSRFToken': getCsrf() } })
      setErrors(res.ok ? {} : { form: 'The proxy could not be reloaded.' })
    } catch {
      setErrors({ form: 'Could not reach DNS Shield.' })
    }
    setReloading(false)
    fetchStatus()
  }

  const isConnected = status?.is_client_connected
  const isProxyUp = status?.proxy_running

  const modules = [
    {
      key: 'module_cname_uncloaking',
      countKey: 'cname',
      name: 'CNAME Uncloaking (1st-Party De-cloaker)',
      desc: 'Inspects canonical CNAME aliases returned by upstream resolvers to catch third-party ad networks and trackers disguised behind first-party subdomains (e.g., Criteo, Branch, Adobe Target).',
      icon: Layers,
      color: 'text-indigo-400 bg-indigo-500/10 border-indigo-500/20',
    },
    {
      key: 'module_canary_blocking',
      countKey: 'canary',
      name: 'DoH & iCloud Private Relay Canary Interceptor',
      desc: 'Intercepts mask.icloud.com and use-application-dns.net to prevent Apple devices and Firefox from silently bypassing local DNS proxy filtering.',
      icon: Lock,
      color: 'text-amber-400 bg-amber-500/10 border-amber-500/20',
    },
    {
      key: 'module_dga_protection',
      countKey: 'dga',
      name: 'PSL-Aware DGA & Entropy Heuristic',
      desc: 'Uses Mozilla Public Suffix List (PSL) extraction and Shannon entropy analysis to detect randomized tracking subdomains and algorithmically generated malware beacons.',
      icon: Sparkles,
      color: 'text-sky-400 bg-sky-500/10 border-sky-500/20',
    },
    {
      key: 'module_adblock_engine',
      countKey: 'adblock',
      name: 'Native Brave Rust Adblock Engine',
      desc: 'Executes high-throughput compiled Rust adblock engine rules for advanced Adblock Plus / uBlock Origin rule syntax and fast network pattern matching. Runs after your blocklists, so a low count is normal: they catch most ads first.',
      icon: Zap,
      color: 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20',
    },
    {
      key: 'module_rebinding_protection',
      countKey: 'rebinding',
      name: 'DNS Rebinding & Private IP Leak Guard',
      desc: 'Intercepts and drops public internet DNS queries resolving to RFC 1918 private IPv4 (10/8, 172.16/12, 192.168/16), loopback (127/8), or link-local addresses.',
      icon: ShieldAlert,
      color: 'text-rose-400 bg-rose-500/10 border-rose-500/20',
    },
    {
      key: 'module_https_ech_protection',
      countKey: 'https_ech',
      name: 'HTTPS Record (Type 65) & ECH Evasion Guard',
      desc: 'Filters Type 65 HTTPS/SVCB DNS discovery parameters to prevent modern browsers from using Encrypted Client Hello (ECH) to circumvent local ad and malware filtering.',
      icon: Radio,
      color: 'text-cyan-400 bg-cyan-500/10 border-cyan-500/20',
    },
    {
      key: 'module_rate_limiting',
      countKey: 'rate_limit',
      name: 'Per-Client Query Rate Limiter & Flood Guard',
      desc: 'Limits abnormal query spikes (>300 queries per 5s) per client IP to safeguard the DNS proxy against DNS amplification, recursive loops, and rogue IoT query floods.',
      icon: Activity,
      color: 'text-purple-400 bg-purple-500/10 border-purple-500/20',
    },
    {
      key: 'disable_ipv6',
      countKey: 'disable_ipv6',
      name: 'Disable IPv6',
      desc: 'Responds NODATA to every AAAA query network-wide, forcing clients onto IPv4 only. Useful on IPv4-only networks or to work around broken IPv6 tunnels.',
      icon: ShieldAlert,
      color: 'text-orange-400 bg-orange-500/10 border-orange-500/20',
    },
    {
      key: 'anonymize_client_ip',
      name: 'Anonymize Client IPs',
      desc: 'Masks the last IPv4 octet (or the IPv6 interface identifier) before writing query logs and live stats, so per-device browsing history is not retained in plain form.',
      icon: Lock,
      color: 'text-slate-400 bg-slate-500/10 border-slate-500/20',
    },
  ]

  const toggleModule = (key) => {
    if (!isAdmin) return
    const currentVal = settings[key] ?? DEFAULTS[key] ?? 'true'
    const newVal = currentVal === 'false' ? 'true' : 'false'
    setSettings(s => ({ ...s, [key]: newVal }))
  }

  const fields = [
    { key: 'log_retention_days', label: 'Log Retention (days)', placeholder: '30', desc: 'Auto-delete query logs after N days' },
    {
      key: 'upstream_extra_servers',
      label: 'Extra Upstream Servers',
      placeholder: '1.1.1.1:53, 8.8.8.8:53',
      desc: 'Comma-separated host:port list used alongside the main upstream',
    },
    {
      key: 'upstream_mode',
      label: 'Upstream Mode',
      options: [['fallback', 'Fallback: try servers in order'], ['fastest', 'Fastest: ask all, use the quickest reply']],
      desc: 'Only matters when extra upstream servers are set',
    },
    {
      key: 'block_mode',
      label: 'Block Response Mode',
      options: [
        ['nxdomain', 'Say the site does not exist (NXDOMAIN)'], ['refused', 'Refuse the lookup'],
        ['null_ip', 'Answer 0.0.0.0'], ['custom_ip', 'Answer the custom block IP below'], ['block_page', 'Show the block page'],
      ],
      desc: 'How blocked lookups are answered',
    },
    {
      key: 'block_page_ip',
      label: 'Block Page IP',
      placeholder: 'auto (this host)',
      desc: 'IPv4 of the web server that shows the block page when Block Response Mode is block_page. Empty = this host\'s LAN address',
    },
    {
      key: 'block_page_allow_proceed',
      label: 'Block Page: Allow "Proceed anyway"',
      options: [['true', 'Yes: people can unblock a site for their own device'], ['false', 'No: only explain the block']],
      desc: 'Used when Block Response Mode shows the block page',
    },
    {
      key: 'block_page_proceed_minutes',
      label: 'Block Page: Proceed Duration (min)',
      placeholder: '60',
      desc: 'How long a site stays unblocked for that device after "Proceed anyway" (1–1440)',
    },
    {
      key: 'block_ip_v4',
      label: 'Custom Block IP (IPv4)',
      placeholder: '0.0.0.0',
      desc: 'Used for A-record answers when Block Response Mode is custom_ip',
    },
    {
      key: 'block_ip_v6',
      label: 'Custom Block IP (IPv6)',
      placeholder: '::',
      desc: 'Used for AAAA-record answers when Block Response Mode is custom_ip',
    },
    {
      key: 'bogus_nxdomain_ips',
      label: 'Bogus NXDOMAIN IPs',
      placeholder: '',
      desc: 'Comma-separated sinkhole IPs from ISP hijacking to treat as NXDOMAIN instead of trusting',
    },
    {
      key: 'access_allowed_clients',
      label: 'Allowed Clients (CIDR)',
      placeholder: '192.168.1.0/24',
      desc: 'Only these client IPs/CIDRs may use this resolver. Leave empty to allow everyone not denied',
    },
    {
      key: 'access_disallowed_clients',
      label: 'Disallowed Clients (CIDR)',
      placeholder: '192.168.1.50',
      desc: 'These client IPs/CIDRs are always refused, checked before the allow list',
    },
    {
      key: 'cache_min_ttl',
      label: 'Cache Min TTL (seconds)',
      placeholder: '0',
      desc: 'Floor applied to every cached answer TTL. 0 = no floor',
    },
    {
      key: 'cache_max_ttl',
      label: 'Cache Max TTL (seconds)',
      placeholder: '0',
      desc: 'Ceiling applied to every cached answer TTL. 0 = no ceiling',
    },
    {
      key: 'cache_negative_ttl',
      label: 'Cache Negative TTL (seconds)',
      placeholder: '60',
      desc: 'How long NXDOMAIN answers are cached (negative caching)',
    },
    {
      key: 'cache_stale_grace_seconds',
      label: 'Stale Cache Grace (seconds)',
      placeholder: '3600',
      desc: 'Serve an expired cache entry for this long if every upstream is unreachable. 0 disables',
    },
  ]

  const moduleKeys = modules.map(m => m.key)
  const changedKeys = [...moduleKeys, ...fields.map(f => f.key)].filter(k => (settings[k] ?? '') !== (stored[k] ?? ''))
  const modulesChanged = changedKeys.some(k => moduleKeys.includes(k))

  return (
    <Layout user={user} currentPath="/settings/dns" title="DNS Settings">
      <div className="max-w-4xl space-y-6">
        <div>
          <h2 className="text-xl font-bold text-white">DNS Configuration & Diagnostics</h2>
          <p className="text-slate-500 text-xs mt-1">
            Manage upstream DNS resolvers, proxy ports, and verify device protection status.
          </p>
        </div>

        {/* ─── LIVE DEVICE CONNECTION & PROTECTION BANNER ─────────────────────── */}
        <div className={`rounded-2xl border p-5 transition-all shadow-xl ${
          isConnected
            ? 'bg-gradient-to-br from-emerald-950/40 via-slate-900 to-slate-900 border-emerald-500/30 shadow-emerald-950/20'
            : isProxyUp
            ? 'bg-gradient-to-br from-amber-950/40 via-slate-900 to-slate-900 border-amber-500/30 shadow-amber-950/20'
            : 'bg-gradient-to-br from-rose-950/40 via-slate-900 to-slate-900 border-rose-500/30 shadow-rose-950/20'
        }`}>
          <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-slate-800/80">
            <div className="flex items-start sm:items-center gap-3.5">
              <div className={`p-3 rounded-2xl ${
                isConnected ? 'bg-emerald-500/20 text-emerald-400' : isProxyUp ? 'bg-amber-500/20 text-amber-400' : 'bg-rose-500/20 text-rose-400'
              }`}>
                {isConnected ? <ShieldCheck size={28} /> : isProxyUp ? <ShieldAlert size={28} /> : <AlertTriangle size={28} />}
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <h3 className="text-base font-bold text-white">
                    {isConnected ? 'This Device is Connected & Protected' : isProxyUp ? 'This Device is NOT Using DNS Shield' : 'DNS Proxy is Offline'}
                  </h3>
                  <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase tracking-wider ${
                    isConnected ? 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/40' : isProxyUp ? 'bg-amber-500/20 text-amber-400 border border-amber-500/40 animate-pulse' : 'bg-rose-500/20 text-rose-400 border border-rose-500/40'
                  }`}>
                    {isConnected ? 'Active' : 'Unprotected'}
                  </span>
                </div>
                <p className="text-xs text-slate-400 mt-0.5">
                  {isConnected
                    ? `Device IP ${status?.client_ip || 'Your IP'} is routing DNS through ${status?.server_ip || '192.168.0.50'}. Ads and trackers are filtered.`
                    : isProxyUp
                    ? `Device IP ${status?.client_ip || 'Your IP'} is bypassing DNS Shield. Point your device/router DNS to ${status?.server_ip || '192.168.0.50'} or disable DoH.`
                    : 'The DNS Proxy service is not currently responding on UDP Port 53.'}
                </p>
              </div>
            </div>

            <button
              onClick={runDiagnostics}
              disabled={diagLoading}
              className="btn-primary self-start md:self-center shrink-0 text-xs py-2 px-4 shadow-lg"
            >
              <RefreshCw size={14} className={diagLoading ? 'animate-spin' : ''} />
              {diagLoading ? 'Testing DNS...' : 'Run Diagnostics'}
            </button>
          </div>

          {/* Quick Metrics Grid */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mt-4 text-xs">
            <div className="p-3 rounded-xl bg-slate-800/40 border border-slate-800">
              <span className="text-slate-500 text-[11px] block">Your Device IP</span>
              <span className="text-white font-mono font-semibold text-sm mt-0.5 block truncate">
                {status?.client_ip || '—'}
              </span>
            </div>

            <div className="p-3 rounded-xl bg-slate-800/40 border border-slate-800">
              <span className="text-slate-500 text-[11px] block">DNS Server IP</span>
              <span className="text-white font-mono font-semibold text-sm mt-0.5 block truncate">
                {status?.server_ip || '192.168.0.50'}
              </span>
            </div>

            <div className="p-3 rounded-xl bg-slate-800/40 border border-slate-800">
              <span className="text-slate-500 text-[11px] block">Device Queries (24h)</span>
              <span className="text-brand-400 font-mono font-semibold text-sm mt-0.5 block">
                {status?.client_queries_24h ?? 0}
              </span>
            </div>

            <div className="p-3 rounded-xl bg-slate-800/40 border border-slate-800">
              <span className="text-slate-500 text-[11px] block">Proxy Port 53</span>
              <span className={`${isProxyUp ? 'text-emerald-400' : 'text-rose-400'} font-semibold text-sm mt-0.5 flex items-center gap-1`}>
                <span className={`w-2 h-2 rounded-full ${isProxyUp ? 'bg-emerald-400 animate-pulse' : 'bg-rose-400'}`} />
                {isProxyUp ? 'Listening' : 'Offline'}
              </span>
            </div>
          </div>

          {/* Diagnostic Results Box */}
          {diagResult?.error && <p className="mt-4 text-sm text-amber-300">{diagResult.error}</p>}
          {diagResult && !diagResult.error && (
            <div className="mt-4 p-4 rounded-xl bg-slate-950 border border-slate-800 text-xs space-y-2.5 animate-in fade-in">
              <div className="flex items-center justify-between border-b border-slate-800 pb-2">
                <span className="font-bold text-white uppercase tracking-wider text-[11px] flex items-center gap-1.5">
                  <Activity size={13} className="text-brand-400" /> Live DNS Probe Results
                </span>
                <span className="text-slate-500 text-[10px]">Roundtrip resolution test</span>
              </div>

              <div className="grid sm:grid-cols-3 gap-3 pt-1">
                <div className="p-2.5 rounded-lg bg-slate-900 border border-slate-800/80">
                  <div className="flex items-center justify-between mb-1">
                    <span className="text-slate-400 font-medium">1. Local Proxy (Port 53)</span>
                    {diagResult.proxy_test?.success ? (
                      <CheckCircle2 size={15} className="text-emerald-400" />
                    ) : (
                      <XCircle size={15} className="text-rose-400" />
                    )}
                  </div>
                  <p className="text-[11px] font-mono text-slate-300">
                    {diagResult.proxy_test?.success ? `${diagResult.proxy_test.latency_ms} ms (Resolved)` : 'Connection timed out'}
                  </p>
                </div>

                <div className="p-2.5 rounded-lg bg-slate-900 border border-slate-800/80">
                  <div className="flex items-center justify-between mb-1">
                    <span className="text-slate-400 font-medium">2. Adblock Interception</span>
                    {diagResult.block_test?.success ? (
                      <CheckCircle2 size={15} className="text-emerald-400" />
                    ) : (
                      <AlertTriangle size={15} className="text-amber-400" />
                    )}
                  </div>
                  <p className="text-[11px] font-mono text-slate-300">
                    {diagResult.block_test?.success ? `${diagResult.block_test.domain} (Blocked)` : 'Domain not intercepted'}
                  </p>
                </div>

                <div className="p-2.5 rounded-lg bg-slate-900 border border-slate-800/80">
                  <div className="flex items-center justify-between mb-1">
                    <span className="text-slate-400 font-medium">3. Upstream Unbound</span>
                    {diagResult.upstream_test?.success ? (
                      <CheckCircle2 size={15} className="text-emerald-400" />
                    ) : (
                      <XCircle size={15} className="text-rose-400" />
                    )}
                  </div>
                  <p className="text-[11px] font-mono text-slate-300">
                    {diagResult.upstream_test?.success ? `${diagResult.upstream_test.latency_ms} ms (${diagResult.upstream_test.host})` : 'Upstream unreachable'}
                  </p>
                </div>
              </div>
            </div>
          )}

          {/* Quick Setup Hint if not connected */}
          {!isConnected && isProxyUp && (
            <div className="mt-4 p-3 rounded-xl bg-amber-500/10 border border-amber-500/20 text-xs text-amber-300 flex items-center justify-between gap-2">
              <span>
                💡 <strong>How to connect this device:</strong> In your router or device Wi-Fi settings, set <strong>Primary DNS</strong> to <code className="bg-amber-950/80 px-1.5 py-0.5 rounded font-mono text-amber-200">{status?.server_ip || '192.168.0.50'}</code> and disable <strong>Secure DNS</strong> in your browser settings.
              </span>
              <Link href="/settings/doh" className="text-amber-400 hover:text-white shrink-0 font-semibold flex items-center gap-1 underline underline-offset-2">
                Setup Guide <ArrowRight size={12} />
              </Link>
            </div>
          )}
        </div>

        {/* ─── ADVANCED BLOCKING & INSPECTION MODULES ────────────────────────── */}
        <div className="card">
          <div className="flex items-center justify-between mb-4">
            <div>
              <h3 className="font-semibold text-white">Advanced Inspection & Protection Modules</h3>
              <p className="text-xs text-slate-500 mt-0.5">
                Enable or disable deep inspection heuristics, anti-evasion safeguards, and specialized adblocking engines.
              </p>
            </div>
          </div>

          <div className="grid md:grid-cols-2 gap-3.5">
            {modules.map(m => {
              const Icon = m.icon
              const isEnabled = (settings[m.key] ?? DEFAULTS[m.key] ?? 'true') !== 'false'
              const modInfo = status?.modules_info

              let runtimeTelemetry = null
              if (m.key === 'module_adblock_engine') {
                if (modInfo?.adblock_installed) {
                  runtimeTelemetry = (
                    <div className="mt-3 pt-2.5 border-t border-slate-800 flex items-center justify-between text-[10px]">
                      <span className="text-emerald-400 font-medium flex items-center gap-1.5">
                        <span className="w-1.5 h-1.5 rounded-full bg-emerald-400" />
                        Rust Engine Active ({modInfo.adblock_rules_count || 0} own rules + adlists)
                      </span>
                      <span className="text-slate-500 font-mono">adblock module</span>
                    </div>
                  )
                } else {
                  runtimeTelemetry = (
                    <div className="mt-3 pt-2.5 border-t border-slate-800/80 space-y-1.5">
                      <div className="flex items-center justify-between text-[10px] text-amber-300">
                        <span className="flex items-center gap-1 font-semibold">
                          <AlertTriangle size={11} className="text-amber-400 shrink-0" /> Package not installed in server venv
                        </span>
                        <button
                          onClick={() => copyText('pip install adblock', 'adblock')}
                          className="flex items-center gap-1 text-[9px] font-mono bg-amber-500/10 hover:bg-amber-500/20 text-amber-300 px-1.5 py-0.5 rounded border border-amber-500/30 transition-colors"
                        >
                          {copiedCmd === 'adblock' ? <Check size={10} className="text-emerald-400" /> : <Copy size={10} />}
                          {copiedCmd === 'adblock' ? 'Copied' : 'Copy command'}
                        </button>
                      </div>
                      <div className="bg-slate-950 px-2 py-1 rounded text-[10px] font-mono text-slate-400 flex items-center gap-1.5">
                        <Terminal size={10} className="text-slate-600" />
                        <span>pip install adblock</span>
                      </div>
                    </div>
                  )
                }
              } else if (m.key === 'module_dga_protection') {
                runtimeTelemetry = (
                  <div className="mt-3 pt-2.5 border-t border-slate-800 flex items-center justify-between text-[10px]">
                    <span className="text-sky-400 font-medium flex items-center gap-1.5">
                      <span className="w-1.5 h-1.5 rounded-full bg-sky-400" />
                      {modInfo?.tldextract_installed ? 'PSL Extractor Active (tldextract)' : 'Entropy Engine Active'}
                    </span>
                    <span className="text-slate-500 font-mono">&gt; 4.0 bits entropy</span>
                  </div>
                )
              } else if (m.key === 'module_cname_uncloaking') {
                runtimeTelemetry = (
                  <div className="mt-3 pt-2.5 border-t border-slate-800 flex items-center justify-between text-[10px]">
                    <span className="text-indigo-400 font-medium flex items-center gap-1.5">
                      <span className="w-1.5 h-1.5 rounded-full bg-indigo-400" />
                      Recursive Canonical CNAME Inspection
                    </span>
                    <span className="text-slate-500 font-mono">1st-party disguise</span>
                  </div>
                )
              } else if (m.key === 'module_canary_blocking') {
                runtimeTelemetry = (
                  <div className="mt-3 pt-2.5 border-t border-slate-800 flex items-center justify-between text-[10px]">
                    <span className="text-amber-400 font-medium flex items-center gap-1.5">
                      <span className="w-1.5 h-1.5 rounded-full bg-amber-400" />
                      Apple &amp; Firefox Canaries Intercepted
                    </span>
                    <span className="text-slate-500 font-mono">NXDOMAIN</span>
                  </div>
                )
              } else if (m.key === 'module_rebinding_protection') {
                runtimeTelemetry = (
                  <div className="mt-3 pt-2.5 border-t border-slate-800 flex items-center justify-between text-[10px]">
                    <span className="text-rose-400 font-medium flex items-center gap-1.5">
                      <span className="w-1.5 h-1.5 rounded-full bg-rose-400" />
                      RFC 1918 &amp; Loopback Leaks Blocked
                    </span>
                    <span className="text-slate-500 font-mono">10/8, 172.16/12, 192.168/16</span>
                  </div>
                )
              } else if (m.key === 'module_https_ech_protection') {
                runtimeTelemetry = (
                  <div className="mt-3 pt-2.5 border-t border-slate-800 flex items-center justify-between text-[10px]">
                    <span className="text-cyan-400 font-medium flex items-center gap-1.5">
                      <span className="w-1.5 h-1.5 rounded-full bg-cyan-400" />
                      Type 65 HTTPS / SVCB Discovery Filter
                    </span>
                    <span className="text-slate-500 font-mono">Anti-ECH</span>
                  </div>
                )
              } else if (m.key === 'module_rate_limiting') {
                runtimeTelemetry = (
                  <div className="mt-3 pt-2.5 border-t border-slate-800 flex items-center justify-between text-[10px]">
                    <span className="text-purple-400 font-medium flex items-center gap-1.5">
                      <span className="w-1.5 h-1.5 rounded-full bg-purple-400" />
                      Sliding Window &gt;300/5s Rate Limiter
                    </span>
                    <span className="text-slate-500 font-mono">REFUSED</span>
                  </div>
                )
              }

              const blockStats = modInfo?.counts?.[m.countKey]  // none for switches that block nothing

              return (
                <div 
                  key={m.key} 
                  className={`p-4 rounded-xl border transition-all flex flex-col justify-between ${
                    isEnabled 
                      ? 'bg-slate-900/90 border-slate-700/70 shadow-sm' 
                      : 'bg-slate-950/40 border-slate-800/60 opacity-60'
                  }`}
                >
                  <div>
                    <div className="flex items-start justify-between gap-3 mb-2.5">
                      <div className="flex items-start gap-2.5">
                        <div className={`p-2 rounded-lg border shrink-0 mt-0.5 ${m.color}`}>
                          <Icon size={16} />
                        </div>
                        <div>
                          <h4 className="text-xs font-bold text-white leading-snug">{m.name}</h4>
                          <div className="flex flex-wrap items-center gap-1.5 mt-1">
                            <span className={`inline-block px-1.5 py-0.5 text-[9px] font-bold rounded ${
                              isEnabled ? 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30' : 'bg-slate-800 text-slate-400 border border-slate-700'
                            }`}>
                              {isEnabled ? 'ENABLED' : 'DISABLED'}
                            </span>

                            {blockStats && <span className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[9px] font-mono font-semibold rounded bg-rose-500/10 text-rose-400 border border-rose-500/20">
                              <ShieldAlert size={9} />
                              {blockStats.total.toLocaleString()} blocked
                            </span>}

                            {blockStats?.['24h'] > 0 && (
                              <span className="text-[9px] font-mono text-slate-400">
                                (+{blockStats['24h'].toLocaleString()} 24h)
                              </span>
                            )}
                          </div>
                        </div>
                      </div>

                      {isAdmin && (
                        <button
                          type="button"
                          onClick={() => toggleModule(m.key)}
                          className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors duration-200 ease-in-out focus:outline-none ${
                            isEnabled ? 'bg-brand-500' : 'bg-slate-700'
                          }`}
                          aria-pressed={isEnabled}
                        >
                          <span
                            aria-hidden="true"
                            className={`pointer-events-none inline-block h-4 w-4 transform rounded-full bg-white shadow-lg ring-0 transition duration-200 ease-in-out ${
                              isEnabled ? 'translate-x-4' : 'translate-x-0'
                            }`}
                          />
                        </button>
                      )}
                    </div>

                    <p className="text-[11px] text-slate-400 leading-relaxed mt-1">
                      {m.desc}
                    </p>
                  </div>

                  {runtimeTelemetry}
                </div>
              )
            })}
          </div>

          {isAdmin && (
            <div className="flex gap-3 mt-5 pt-4 border-t border-slate-800/80">
              <button onClick={save} disabled={saving || !modulesChanged} className="btn-primary disabled:opacity-50">
                <Save size={14} />
                {saved ? 'Saved!' : 'Save Module States'}
              </button>
              {modulesChanged && <span className="self-center text-xs text-amber-300">Not saved yet</span>}
              {Object.keys(errors).length > 0 && (
                <span className="self-center text-xs text-red-400">{errors.form || 'Not saved. Check the marked fields below.'}</span>
              )}
            </div>
          )}
        </div>

        {/* ─── DNS CONFIGURATION FORM ─────────────────────────────────────────── */}
        <div className="card max-w-2xl">
          <h3 className="font-semibold text-white mb-4">Resolver & Service Configuration</h3>
          <p className="text-xs text-slate-500 -mt-2 mb-4">
            The main upstream resolver and the proxy&apos;s own address and port are set on the server, not here.
          </p>
          <div className="space-y-4">
            {fields.map(f => (
              <div key={f.key}>
                <div className="flex items-center justify-between mb-1.5">
                  <label htmlFor={f.key} className="label mb-0">{f.label}</label>
                </div>
                {f.options ? (
                  <select id={f.key} className="input text-xs" value={settings[f.key] || DEFAULTS[f.key]}
                    onChange={e => setSettings(s => ({...s, [f.key]: e.target.value}))} disabled={!isAdmin}>
                    {f.options.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                ) : (
                  <input id={f.key} className="input text-xs font-mono" placeholder={f.placeholder}
                    value={settings[f.key] || ''}
                    onChange={e => setSettings(s => ({...s, [f.key]: e.target.value}))}
                    disabled={!isAdmin} />
                )}
                {errors[f.key] && <p className="text-xs text-red-400 mt-1">{errors[f.key]}</p>}
                <p className="text-xs text-slate-600 mt-1">{f.desc}</p>
              </div>
            ))}
          </div>

          {isAdmin && (
            <div className="flex gap-3 mt-6 pt-4 border-t border-slate-800">
              <button onClick={save} disabled={saving || !changedKeys.length} className="btn-primary disabled:opacity-50">
                <Save size={14} />
                {saved ? 'Saved!' : 'Save Settings'}
              </button>
              <button onClick={reloadProxy} disabled={reloading} className="btn-ghost">
                <RefreshCw size={14} className={reloading ? 'animate-spin' : ''} />
                {reloading ? 'Reloading…' : 'Reload Proxy'}
              </button>
            </div>
          )}

          {errors.form && <p className="text-sm text-red-400 mt-3">{errors.form}</p>}
          {saved && (
            <div className="flex items-center gap-2 text-green-400 text-sm mt-3 animate-fade-in">
              <CheckCircle size={15} /> Settings saved. The DNS proxy picks them up within a few seconds.
            </div>
          )}
        </div>
      </div>
    </Layout>
  )
}

DNSSettings.propTypes = { user: PropTypes.object, settings: PropTypes.object }
