import React, { useEffect, useState } from 'react'
import { CheckCircle, Copy, Plus, Smartphone } from 'lucide-react'
import { useAlert } from './Toast'
import copyText from '../utils/copyText'

function getCsrf() {
  return document.cookie.split(';').find(c => c.trim().startsWith('csrftoken='))?.split('=')[1] || ''
}

export default function PrivateDnsNames() {
  const { alert, confirm } = useAlert()
  const [names, setNames] = useState(null)
  const [device, setDevice] = useState('')
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(null)

  const load = async () => {
    try {
      const res = await fetch('/api/private-dns')
      if (!res.ok) throw new Error(res.status)
      setNames((await res.json()).names)
    } catch {
      setNames([])
      await alert('Could not load the phone names.', 'error')
    }
  }
  useEffect(() => { load() }, [])

  const send = async (url, options, failure) => {
    setBusy(true)
    try {
      const res = await fetch(url, {
        ...options,
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
      })
      if (!res.ok) {
        const data = await res.json().catch(() => ({}))
        await alert(data.error || failure, 'error')
        return false
      }
      await load()
      return true
    } catch {
      await alert(failure, 'error')
      return false
    } finally {
      setBusy(false)
    }
  }

  const add = async e => {
    e.preventDefault()
    if (await send('/api/private-dns', { method: 'POST', body: JSON.stringify({ device }) }, 'Could not add the phone.')) {
      setDevice('')
    }
  }

  const remove = async n => {
    const ok = await confirm(`Remove ${n.device}? It loses internet until its Private DNS is changed.`)
    if (ok) await send(`/api/private-dns/${n.id}`, { method: 'DELETE' }, 'Could not remove the phone.')
  }

  const copy = async n => {
    if (await copyText(n.hostname)) {
      setCopied(n.id)
      setTimeout(() => setCopied(null), 2000)
    } else {
      await alert('Copy is not available here. Select the name and copy it.', 'error')
    }
  }

  return (
    <div className="card mb-8">
      <h2 className="font-semibold text-white flex items-center gap-2 mb-1">
        <Smartphone size={16} className="text-brand-400" /> Phones away from home
      </h2>
      <p className="text-xs text-slate-400 mb-4">
        Give each phone its own secret name and enter it on the phone as the Private DNS provider hostname.
        Outside your home, only the names listed here work.
      </p>

      <form onSubmit={add} className="flex gap-2 mb-4">
        <input className="input text-xs flex-1" placeholder="Phone name" aria-label="Phone name"
          value={device} maxLength={100} onChange={e => setDevice(e.target.value)} />
        <button type="submit" disabled={busy || !device.trim()} className="btn-primary text-xs shrink-0">
          <Plus size={14} /> Add phone
        </button>
      </form>

      {names === null && <p className="text-xs text-slate-500">Loading…</p>}
      {names?.length === 0 && <p className="text-xs text-slate-500">No phones yet.</p>}
      {names?.length > 0 && (
        <ul className="divide-y divide-slate-700/40">
          {names.map(n => (
            <li key={n.id} className="py-2 flex flex-wrap items-center gap-2">
              <div className="min-w-0 flex-1">
                <a href={`/clients/${n.client_id}`} className="text-sm text-white hover:text-brand-300">{n.device}</a>
                <div className="text-xs text-brand-400 font-mono break-all select-all">{n.hostname}</div>
              </div>
              <button onClick={() => copy(n)} className="btn-ghost text-xs" aria-label={`Copy the name for ${n.device}`}>
                {copied === n.id ? <CheckCircle size={13} /> : <Copy size={13} />} {copied === n.id ? 'Copied' : 'Copy'}
              </button>
              <button onClick={() => remove(n)} disabled={busy} className="btn-ghost text-xs text-red-400">Remove</button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
