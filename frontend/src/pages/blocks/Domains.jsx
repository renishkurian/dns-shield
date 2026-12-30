import React, { useState } from 'react'
import PropTypes from 'prop-types'
import Layout from '../../components/Layout'
import { Plus, Trash2, ToggleLeft, ToggleRight, TestTube2 } from 'lucide-react'
import { useAlert } from '../../components/Toast'

function getCsrf() {
  return document.cookie.split(';').find(c => c.trim().startsWith('csrftoken='))?.split('=')[1] || ''
}

// Throws when the server refuses, so the page never shows a change that was not saved.
async function changeRule(id, method, body) {
  const res = await fetch(`/api/blocks/domains/${id}`, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
    body: body && JSON.stringify(body),
  })
  if (!res.ok && !(method === 'DELETE' && res.status === 404)) throw new Error(`HTTP ${res.status}`)
}

function AddDomainModal({ onClose, onSave, user }) {
  const [form, setForm] = useState({ domain: '', block_type: 'exact', comment: '' })
  const [err, setErr] = useState('')

  const save = async () => {
    setErr('')
    const res = await fetch('/api/blocks/domains', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
      body: JSON.stringify(form),
    })
    const data = await res.json()
    if (!res.ok) { setErr(JSON.stringify(data)); return }
    onSave(data)
    onClose()
  }

  return (
    <div className="modal-overlay" onClick={e => e.target === e.currentTarget && onClose()}>
      <div className="modal p-6">
        <h3 className="font-bold text-white mb-4">Add Block Rule</h3>
        {err && <div className="text-red-400 text-xs mb-3">{err}</div>}
        <div className="space-y-3">
          <div>
            <label className="label">Domain</label>
            <input className="input" placeholder="ads.example.com (not https://…)"
              value={form.domain} onChange={e => setForm(f => ({...f, domain: e.target.value}))} />
            <p className="text-[11px] text-slate-500 mt-1">
              Bare hostname only. Paste a full URL and the host will be extracted automatically.
            </p>
          </div>
          <div>
              <label className="label">Type</label>
              <select className="input" value={form.block_type}
                onChange={e => setForm(f => ({...f, block_type: e.target.value}))}>
                <option value="exact">Exact match</option>
                <option value="wildcard">Wildcard (domain + subdomains)</option>
                <option value="regex">Regex (advanced)</option>
              </select>
          </div>
          <div>
            <label className="label">Comment (optional)</label>
            <input className="input" placeholder="…"
              value={form.comment} onChange={e => setForm(f => ({...f, comment: e.target.value}))} />
          </div>
        </div>
        <div className="flex gap-2 mt-5">
          <button onClick={save} className="btn-primary flex-1 justify-center">Save</button>
          <button onClick={onClose} className="btn-ghost flex-1 justify-center">Cancel</button>
        </div>
      </div>
    </div>
  )
}

AddDomainModal.propTypes = { onClose: PropTypes.func, onSave: PropTypes.func, user: PropTypes.object }

export default function BlocksDomains({ user, domains: initialDomains = [] }) {
  const { alert, confirm } = useAlert()
  const [domains, setDomains] = useState(initialDomains)
  const [showAdd, setShowAdd] = useState(false)
  const [testDomain, setTestDomain] = useState('')
  const [testResult, setTestResult] = useState(null)
  const [search, setSearch] = useState('')
  const [selected, setSelected] = useState(new Set())
  const isAdmin = user?.role === 'admin'

  const toggle = async (id, enabled) => {
    try {
      await changeRule(id, 'PATCH', { enabled: !enabled })
      setDomains(d => d.map(b => b.id === id ? { ...b, enabled: !enabled } : b))
    } catch {
      await alert(`Could not turn the rule ${enabled ? 'off' : 'on'}. Nothing was changed.`, 'error')
    }
  }

  const deleteRules = async (ids) => {
    const deleted = new Set()
    for (const id of ids) {
      try {
        await changeRule(id, 'DELETE')
        deleted.add(id)
      } catch {
        // counted below
      }
    }
    setDomains(d => d.filter(b => !deleted.has(b.id)))
    setSelected(prev => new Set([...prev].filter(id => !deleted.has(id))))
    const failed = ids.length - deleted.size
    if (failed) await alert(`Could not delete ${failed} of ${ids.length} rules.`, 'error')
  }

  const deleteDomain = async (id) => {
    if (await confirm('Delete this rule?')) await deleteRules([id])
  }

  const bulkDelete = async () => {
    if (await confirm(`Delete ${selected.size} rules?`)) await deleteRules([...selected])
  }

  const testBlock = async () => {
    setTestResult(null)
    try {
      const res = await fetch('/api/blocks/domains/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
        body: JSON.stringify({ domain: testDomain }),
      })
      const data = await res.json()
      setTestResult(res.ok || data.error ? data : { error: 'The test failed.' })
    } catch {
      setTestResult({ error: 'Could not reach DNS Shield.' })
    }
  }

  const filtered = domains.filter(d =>
    !search || d.domain.includes(search) || d.comment?.includes(search)
  )

  const TYPE_COLORS = { exact: 'badge-blue', wildcard: 'badge-yellow', regex: 'badge-gray' }

  return (
    <Layout user={user} currentPath="/blocks/domains" title="Block Rules — Domains">
      <div className="flex items-center gap-3 mb-6 flex-wrap">
        <div>
          <h2 className="text-xl font-bold text-white">Domain Block Rules</h2>
          <p className="text-sm text-slate-500">{domains.length} rules · {domains.filter(d=>d.enabled).length} active</p>
        </div>
        <div className="ml-auto flex gap-2 flex-wrap">
          <input className="input w-48 text-xs py-1.5" placeholder="Search domains…"
            value={search} onChange={e => setSearch(e.target.value)} />
          {selected.size > 0 && (
            <button onClick={bulkDelete} className="btn-danger">
              <Trash2 size={14} /> Delete {selected.size}
            </button>
          )}
          {isAdmin && (
            <button onClick={() => setShowAdd(true)} className="btn-primary">
              <Plus size={14} /> Add Rule
            </button>
          )}
        </div>
      </div>

      {/* Test tool */}
      {isAdmin && (
        <div className="card mb-4">
          <div className="flex items-center gap-2 flex-wrap">
            <TestTube2 size={16} className="text-brand-400" />
            <span className="text-sm font-medium text-white">Test Domain</span>
            <input className="input flex-1 min-w-48 text-xs" placeholder="test.example.com"
              value={testDomain} onChange={e => setTestDomain(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && testBlock()} />
            <button onClick={testBlock} className="btn-primary text-xs">Test</button>
            {testResult && (
              <div className="text-xs">
                {testResult.error && <span className="text-amber-300">{testResult.error}</span>}
                {testResult.domain && <span className="font-mono text-slate-300 mr-2">{testResult.domain}</span>}
                <span className={testResult.result?.startsWith('blocked') ? 'text-red-400' : 'text-green-400'}>
                  {testResult.result}
                </span>
                {testResult.rule && <span className="text-slate-500 ml-2">via <code>{testResult.rule}</code></span>}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Table */}
      <div className="card p-0 overflow-hidden">
        <table className="w-full text-sm">
          <thead className="border-b border-slate-700">
            <tr className="text-slate-400 text-xs font-medium">
              {isAdmin && <th className="px-4 py-3 w-8">
                <input type="checkbox" onChange={e => setSelected(e.target.checked ? new Set(filtered.map(d=>d.id)) : new Set())} />
              </th>}
              <th className="text-left px-4 py-3">Domain</th>
              <th className="text-left px-4 py-3">Type</th>
              <th className="text-left px-4 py-3">Hits</th>
              <th className="text-left px-4 py-3">Comment</th>
              {isAdmin && <th className="px-4 py-3 w-20 text-right">Actions</th>}
            </tr>
          </thead>
          <tbody>
            {filtered.map(d => (
              <tr key={d.id} className="border-b border-slate-800/50 hover:bg-slate-700/20">
                {isAdmin && <td className="px-4 py-3">
                  <input type="checkbox" checked={selected.has(d.id)}
                    onChange={e => setSelected(s => { const n = new Set(s); e.target.checked ? n.add(d.id) : n.delete(d.id); return n })} />
                </td>}
                <td className="px-4 py-3 font-mono text-xs text-slate-200">{d.domain}</td>
                <td className="px-4 py-3"><span className={TYPE_COLORS[d.block_type] || 'badge-gray'}>{d.block_type}</span></td>
                <td className="px-4 py-3 text-slate-500 text-xs">{d.hit_count || 0}</td>
                <td className="px-4 py-3 text-slate-500 text-xs truncate max-w-32">{d.comment}</td>
                {isAdmin && <td className="px-4 py-3">
                  <div className="flex items-center justify-end gap-1">
                    <button onClick={() => toggle(d.id, d.enabled)} className="text-slate-500 hover:text-white p-1">
                      {d.enabled ? <ToggleRight size={18} className="text-brand-400" /> : <ToggleLeft size={18} />}
                    </button>
                    <button onClick={() => deleteDomain(d.id)} className="text-slate-500 hover:text-red-400 p-1">
                      <Trash2 size={14} />
                    </button>
                  </div>
                </td>}
              </tr>
            ))}
          </tbody>
        </table>
        {!filtered.length && <div className="text-center py-12 text-slate-600">No block rules</div>}
      </div>

      {showAdd && <AddDomainModal onClose={() => setShowAdd(false)} onSave={d => setDomains(prev => [d, ...prev])} user={user} />}
    </Layout>
  )
}

BlocksDomains.propTypes = {
  user: PropTypes.object,
  domains: PropTypes.array,
}
