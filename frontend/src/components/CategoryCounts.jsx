import React, { useEffect, useState } from 'react'
import PropTypes from 'prop-types'
import { Link } from '@inertiajs/react'
import { Tags } from 'lucide-react'
import { categoryLabel } from './CategoryBadge'

const UNIDENTIFIED = 'none'

// Lookups per website category. Each tile opens the Query Log with that category selected.
export default function CategoryCounts({ range }) {
  const [rows, setRows] = useState(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    const ctrl = new AbortController()
    setRows(null)
    setFailed(false)
    fetch(`/api/stats/categories?range=${range}`, { signal: ctrl.signal })
      .then(res => {
        if (!res.ok) throw new Error(res.statusText)
        return res.json()
      })
      .then(setRows)
      .catch(() => { if (!ctrl.signal.aborted) setFailed(true) })
    return () => ctrl.abort()
  }, [range])

  const total = (rows || []).reduce((sum, r) => sum + r.count, 0)
  // 'Not identified' is not a real category, so it goes last whatever its size.
  const sorted = [...(rows || [])].sort((a, b) => (a.category === UNIDENTIFIED) - (b.category === UNIDENTIFIED))

  return (
    <div className="card mb-6">
      <h3 className="font-bold text-white text-sm flex items-center gap-2 mb-4">
        <Tags size={16} className="text-brand-400" /> Lookups by category
        <span className="ml-auto text-xs text-slate-500 font-medium">Range: {range}</span>
      </h3>
      {failed ? (
        <p className="text-sm text-amber-300">Could not load the category counts.</p>
      ) : !rows ? (
        <p className="text-sm text-slate-400 animate-pulse">Counting…</p>
      ) : !rows.length ? (
        <p className="text-sm text-slate-500">No lookups in this range.</p>
      ) : (
        <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3">
          {sorted.map(r => {
            const percent = (r.count / total) * 100
            return (
              <Link key={r.category} href={`/queries?category=${r.category}`}
                className="block p-3 rounded-xl border border-slate-700/50 bg-surface-50 hover:border-brand-500/50 transition-colors">
                <p className="text-xs font-semibold text-slate-300 truncate">
                  {r.category === UNIDENTIFIED ? 'Not identified' : categoryLabel(r.category)}
                </p>
                <p className="text-xl font-bold text-white">{r.count.toLocaleString()}</p>
                <div className="h-1.5 my-1.5 bg-slate-800 rounded-full overflow-hidden">
                  <div className="h-full bg-brand-500/60 rounded-full" style={{ width: `${percent}%` }} />
                </div>
                <p className="text-[11px] text-slate-500">
                  {percent < 0.1 ? '<0.1' : percent.toFixed(1)}% · {r.blocked.toLocaleString()} blocked
                </p>
              </Link>
            )
          })}
        </div>
      )}
    </div>
  )
}

CategoryCounts.propTypes = { range: PropTypes.string }
