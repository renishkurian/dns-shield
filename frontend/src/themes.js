// Accent colour themes. Picked in Settings > Appearance, applied by Layout on every page.
export const THEMES = [
  { name: 'Ember Orange',  id: 'orange', primary: '#f97316', colors: ['#fff7ed','#ffedd5','#fed7aa','#fdba74','#fb923c','#f97316','#ea580c','#c2410c','#9a3412','#7c2d12','#431407'] },
  { name: 'Shield Blue',   id: 'blue',   primary: '#0ea5e9', colors: ['#f0f9ff','#e0f2fe','#bae6fd','#7dd3fc','#38bdf8','#0ea5e9','#0284c7','#0369a1','#075985','#0c4a6e','#082f49'] },
  { name: 'Forest Green',  id: 'green',  primary: '#10b981', colors: ['#f0fdf4','#dcfce7','#bbf7d0','#86efac','#4ade80','#10b981','#059669','#047857','#065f46','#064e3b','#022c22'] },
  { name: 'Royal Purple',  id: 'purple', primary: '#8b5cf6', colors: ['#f5f3ff','#ede9fe','#ddd6fe','#c4b5fd','#a78bfa','#8b5cf6','#7c3aed','#6d28d9','#5b21b6','#4c1d95','#2e1065'] },
  { name: 'Sunset Rose',   id: 'rose',   primary: '#f43f5e', colors: ['#fff1f2','#ffe4e6','#fecdd3','#fda4af','#fb7185','#f43f5e','#e11d48','#be123c','#9f1239','#881337','#4c0519'] },
  { name: 'Amber Gold',    id: 'amber',  primary: '#f59e0b', colors: ['#fffbeb','#fef3c7','#fde68a','#fcd34d','#fbbf24','#f59e0b','#d97706','#b45309','#92400e','#78350f','#451a03'] },
]

const DEFAULT_THEME = 'orange'
const WEIGHTS = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950]

export const savedThemeId = () => localStorage.getItem('theme-id') || DEFAULT_THEME

// The --brand-* variables hold "r g b" numbers, because Tailwind adds the opacity itself.
const hexToRgb = (hex) => {
  const bigint = parseInt(hex.replace('#', ''), 16)
  const r = (bigint >> 16) & 255
  const g = (bigint >> 8) & 255
  const b = bigint & 255
  return `${r} ${g} ${b}`
}

export function applyTheme(id) {
  const theme = THEMES.find(t => t.id === id) || THEMES[0]
  WEIGHTS.forEach((w, i) => {
    document.documentElement.style.setProperty(`--brand-${w}`, hexToRgb(theme.colors[i]))
  })
}
