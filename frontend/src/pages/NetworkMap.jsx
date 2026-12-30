import React, { useState, useEffect, useRef, useCallback } from 'react'
import PropTypes from 'prop-types'
import Layout from '../components/Layout'
import DeviceOrbit from '../components/DeviceOrbit'
import DevicePanel from '../components/DevicePanel'
import { formatLastSeen } from '../utils/deviceTime'
import { 
  Network, Search, Monitor, Smartphone, 
  Watch, Laptop, Tablet, Info,
  HardDrive, Tv, Globe
} from 'lucide-react'

function getCsrf() {
  return document.cookie.split(';').find(c => c.trim().startsWith('csrftoken='))?.split('=')[1] || ''
}

const getDeviceIcon = (deviceType = '', vendor = '', hostname = '') => {
  const t = (deviceType || '').toLowerCase()
  const v = (vendor || '').toLowerCase()
  const h = (hostname || '').toLowerCase()
  if (t === 'phone' || v.includes('apple') || h.includes('iphone') || h.includes('android')) {
    return h.includes('ipad') ? Tablet : Smartphone
  }
  if (t === 'tv' || h.includes('tv') || v.includes('roku')) return Tv
  if (t === 'router') return Globe
  if (t === 'iot' || h.includes('raspberry') || h.includes('printer')) return HardDrive
  if (t === 'laptop' || h.includes('laptop') || h.includes('macbook')) return Laptop
  if (h.includes('watch')) return Watch
  return Monitor
}

const REFRESH_MS = 30000

export default function NetworkMap({ user: currentUser, clients: initialClients = [] }) {
  const [clients, setClients] = useState(() => (Array.isArray(initialClients) ? initialClients : []))
  const [scanning, setScanning] = useState(false)
  const [scanPhase, setScanPhase] = useState('')
  const [scanStats, setScanStats] = useState({ found: 0, enriched: 0 })
  const [sessions, setSessions] = useState({})  // ip → connected since
  const [selectedIp, setSelectedIp] = useState(null)
  const closePanel = useCallback(() => setSelectedIp(null), [])
  const pollRef = useRef(null)

  const stopPolling = () => {
    if (pollRef.current) {
      clearInterval(pollRef.current)
      pollRef.current = null
    }
  }

  const refreshClients = async () => {
    try {
      const res = await fetch('/api/clients')
      if (res.ok) {
        const data = await res.json()
        if (Array.isArray(data)) setClients(data)
      }
    } catch {
      // ignore
    }
  }

  const pollScan = () => {
    stopPolling()
    pollRef.current = setInterval(async () => {
      try {
        const res = await fetch('/api/network/scan')
        const status = await res.json()
        setScanPhase(status.phase || '')
        setScanStats({ found: status.found || 0, enriched: status.enriched || 0 })
        if (status.phase === 'fingerprint' || status.phase === 'hostnames' || status.phase === 'done') {
          await refreshClients()
        }
        if (!status.running) {
          stopPolling()
          setScanning(false)
          setScanPhase(status.error ? 'error' : 'done')
          await refreshClients()
        }
      } catch {
        stopPolling()
        setScanning(false)
      }
    }, 2000)
  }

  useEffect(() => () => stopPolling(), [])

  useEffect(() => {
    const load = async () => {
      if (document.hidden) return
      refreshClients()
      try {
        const res = await fetch('/api/clients/sessions')
        if (res.ok) setSessions(await res.json())
      } catch {
        // keep the last known times
      }
    }
    load()
    const timer = setInterval(load, REFRESH_MS)
    document.addEventListener('visibilitychange', load)
    return () => {
      clearInterval(timer)
      document.removeEventListener('visibilitychange', load)
    }
  }, [])

  const runScan = async () => {
    setScanning(true)
    setScanPhase('starting')
    setScanStats({ found: 0, enriched: 0 })
    const res = await fetch('/api/network/scan', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrf(),
      },
      body: JSON.stringify({ deep: true }),
    })
    if (res.ok) {
      pollScan()
    } else {
      setScanning(false)
      setScanPhase('error')
    }
  }

  const saved = new Set(clients.map(c => c.ip))
  const devices = [
    ...clients,
    ...Object.keys(sessions).filter(ip => !saved.has(ip)).map(ip => ({ ip })),  // connected but never saved
  ].map(c => ({
    ...c,
    title: [c.nickname, c.name, c.hostname, c.vendor].find(n => n && n !== 'Unknown') || c.ip,
    icon: getDeviceIcon(c.device_type, c.vendor, c.hostname),
    since: sessions[c.ip],
    online: Boolean(sessions[c.ip] || c.is_active),
  }))
  const online = devices.filter(d => d.online)
    .sort((a, b) => new Date(a.since || Date.now()) - new Date(b.since || Date.now()))
  const away = devices.filter(d => !d.online)
    .sort((a, b) => new Date(b.last_seen || 0) - new Date(a.last_seen || 0))
  const selected = devices.find(d => d.ip === selectedIp)

  return (
    <Layout user={currentUser} currentPath="/network/map" title="Network Map">
      <div className="flex flex-col md:flex-row md:items-center gap-4 mb-8">
        <div>
          <h2 className="text-xl font-bold text-white tracking-tight flex items-center gap-2">
            <Network size={20} className="text-brand-400" />
            Network Topology
          </h2>
          <p className="text-sm text-slate-500">
            Discover devices with nmap + router DHCP / mDNS / NetBIOS hostname lookup
          </p>
        </div>
        <button
          onClick={runScan}
          disabled={scanning}
          className="md:ml-auto btn-primary shrink-0"
        >
          <Search size={14} className={scanning ? 'animate-pulse' : ''} />
          {scanning ? 'Scanning…' : 'Run Discovery Scan'}
        </button>
      </div>

      {scanning && (
        <div className="mb-6 px-4 py-3 rounded-xl border border-brand-500/20 bg-brand-500/5 text-xs text-slate-300 flex flex-wrap items-center gap-3">
          <div className="w-2 h-2 rounded-full bg-brand-400 animate-pulse" />
          <span className="font-bold uppercase tracking-wider text-brand-400">
            {scanPhase === 'fingerprint' ? 'Fingerprinting hosts' :
             scanPhase === 'hostnames' ? 'Resolving device names' :
             scanPhase === 'discovery' ? 'Discovering hosts' : 'Starting scan'}
          </span>
          <span className="text-slate-500">
            {scanStats.found ? `${scanStats.found} found` : 'probing subnet…'}
            {scanStats.enriched ? ` · ${scanStats.enriched} enriched` : ''}
          </span>
          <span className="text-slate-600 ml-auto">Deep scan can take 1–2 minutes</span>
        </div>
      )}

      {online.length > 0 && (
        <div className="card mb-6">
          <h3 className="font-bold text-white text-sm">Connected now</h3>
          <p className="text-xs text-slate-500 mb-4">
            The time shows how long each device has been connected. Its ring fills up over 24 hours. Click a device to see what it looks up.
          </p>
          <DeviceOrbit devices={online} onSelect={d => setSelectedIp(d.ip)} />
        </div>
      )}

      {away.length > 0 && (
        <div className="card">
          <h3 className="font-bold text-white text-sm mb-4">Not connected <span className="text-slate-500 font-medium">{away.length}</span></h3>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3">
            {away.map(d => (
              <button key={d.ip} onClick={() => setSelectedIp(d.ip)}
                className="flex items-center gap-3 p-3 rounded-xl border border-slate-700/50 text-left hover:border-brand-500/50 transition-colors">
                <d.icon size={20} className="text-slate-500 shrink-0" />
                <span className="min-w-0">
                  <span className="block text-xs font-semibold text-slate-300 truncate">{d.title}</span>
                  <span className="block text-[11px] text-slate-500 truncate"><span className="font-mono">{d.ip}</span> · {formatLastSeen(d.last_seen)}</span>
                </span>
              </button>
            ))}
          </div>
        </div>
      )}

      {!devices.length && (
        <div className="card py-20 text-center">
          <Search size={48} className="text-slate-800 mx-auto mb-4" />
          <h3 className="text-slate-500 font-bold">No Devices Found</h3>
          <p className="text-slate-600 text-sm">Run a discovery scan to populate your network map.</p>
        </div>
      )}

      {selected && <DevicePanel device={selected} onClose={closePanel} />}

      <div className="mt-12 bg-brand-500/5 border border-brand-500/10 rounded-2xl p-6">
        <div className="flex items-start gap-4">
          <div className="w-12 h-12 bg-brand-500/10 rounded-2xl flex items-center justify-center shrink-0">
            <Info size={24} className="text-brand-400" />
          </div>
          <div>
            <h4 className="text-white font-bold text-sm mb-2">nmap-powered discovery</h4>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-8">
              <p className="text-xs text-slate-400 leading-relaxed">
                Discovery uses <code className="text-brand-300">nmap -sn -PR -R</code> (ARP + reverse DNS),
                then fingerprints each live host with a fast port scan and OS detection
                (<code className="text-brand-300">-F -O --osscan-guess</code>).
              </p>
              <ul className="text-[11px] text-slate-500 space-y-2">
                <li className="flex items-center gap-2">
                  <div className="w-1 h-1 rounded-full bg-brand-500" />
                  Hostname, MAC, and vendor from ARP/OUI
                </li>
                <li className="flex items-center gap-2">
                  <div className="w-1 h-1 rounded-full bg-brand-500" />
                  OS guess and open service ports
                </li>
                <li className="flex items-center gap-2">
                  <div className="w-1 h-1 rounded-full bg-brand-500" />
                  Device type inferred from fingerprint
                </li>
              </ul>
            </div>
          </div>
        </div>
      </div>
    </Layout>
  )
}

NetworkMap.propTypes = {
  user: PropTypes.object,
  clients: PropTypes.array,
}
