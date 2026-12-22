import React from 'react'
import PropTypes from 'prop-types'

const CATEGORY_STYLES = {
  movies: 'bg-violet-500/15 text-violet-300 border-violet-500/25',
  streaming: 'bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/25',
  news: 'bg-sky-500/15 text-sky-300 border-sky-500/25',
  adult: 'bg-rose-500/15 text-rose-300 border-rose-500/25',
  ads: 'bg-orange-500/15 text-orange-300 border-orange-500/25',
  shopping: 'bg-amber-500/15 text-amber-300 border-amber-500/25',
  electronics: 'bg-pink-500/15 text-pink-300 border-pink-500/25',
  social: 'bg-blue-500/15 text-blue-300 border-blue-500/25',
  gaming: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/25',
  tech: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/25',
  cdn: 'bg-slate-500/15 text-slate-300 border-slate-500/25',
  mail: 'bg-teal-500/15 text-teal-300 border-teal-500/25',
  education: 'bg-indigo-500/15 text-indigo-300 border-indigo-500/25',
  finance: 'bg-lime-500/15 text-lime-300 border-lime-500/25',
  search: 'bg-brand-500/15 text-brand-300 border-brand-500/25',
  cloud: 'bg-stone-500/15 text-stone-300 border-stone-500/25',
  iot: 'bg-yellow-500/15 text-yellow-300 border-yellow-500/25',
  other: 'bg-slate-700/40 text-slate-400 border-slate-600/40',
}

const LABELS = { adult: 'Porn', cdn: 'CDN', iot: 'IoT' }

export const categoryLabel = (name) => LABELS[name] || name.charAt(0).toUpperCase() + name.slice(1)

// 'Other' stays last, the rest is alphabetical by label.
export const CATEGORY_OPTIONS = Object.keys(CATEGORY_STYLES)
  .sort((a, b) => (a === 'other') - (b === 'other') || categoryLabel(a).localeCompare(categoryLabel(b)))

export default function CategoryBadge({ name }) {
  const cls = CATEGORY_STYLES[name] || CATEGORY_STYLES.other
  return (
    <span className={`inline-flex px-2 py-0.5 rounded-md border text-[10px] font-bold uppercase tracking-wider ${cls}`}>
      {categoryLabel(name || 'other')}
    </span>
  )
}

CategoryBadge.propTypes = { name: PropTypes.string }
