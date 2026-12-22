import React, { useState } from 'react'
import Layout from '../../components/Layout'
import { Palette, Check, RefreshCw } from 'lucide-react'
import { useToast } from '../../components/Toast'
import { THEMES, applyTheme, savedThemeId } from '../../themes'

// Inner component that renders inside Layout (and therefore inside ToastProvider)
function AppearanceContent() {
  const [currentTheme, setCurrentTheme] = useState(savedThemeId)
  const { addToast } = useToast()

  const pickTheme = (theme) => {
    localStorage.setItem('theme-id', theme.id)
    setCurrentTheme(theme.id)
    applyTheme(theme.id)
    addToast(`Theme switched to ${theme.name}`, 'success')
  }

  return (
    <>
      <div className="flex flex-col md:flex-row md:items-center gap-4 mb-8">
        <div>
          <h2 className="text-xl font-bold text-white tracking-tight flex items-center gap-2">
            <Palette size={20} className="text-brand-400" />
            UI Customization
          </h2>
          <p className="text-sm text-slate-500">Personalize your DNS Shield experience with custom accent colors</p>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
        {THEMES.map(theme => (
          <button
            key={theme.id}
            onClick={() => pickTheme(theme)}
            className={`card group text-left transition-all duration-300 hover:scale-[1.02] border-2 ${
              currentTheme === theme.id ? 'border-brand-500 bg-brand-500/5' : 'border-transparent hover:border-slate-700'
            }`}
          >
            <div className="flex items-center justify-between mb-4">
              <div className="w-12 h-12 rounded-2xl flex items-center justify-center shadow-lg" style={{ backgroundColor: theme.primary }}>
                 {currentTheme === theme.id && <Check size={24} className="text-white" />}
              </div>
              <span className="text-[10px] font-black text-slate-500 uppercase tracking-widest">{theme.id}</span>
            </div>
            
            <h3 className="font-bold text-white mb-2">{theme.name}</h3>
            
            <div className="flex gap-1">
               {theme.colors.slice(3, 8).map((c, i) => (
                 <div key={i} className="flex-1 h-1 rounded-full" style={{ backgroundColor: c }} />
               ))}
            </div>
          </button>
        ))}
      </div>

      <div className="mt-8 flex flex-col md:flex-row gap-6">
        <div className="flex-1 card bg-slate-900/50 border-dashed">
           <div className="flex items-start gap-4">
              <div className="w-10 h-10 bg-brand-500/10 rounded-xl flex items-center justify-center shrink-0">
                 <RefreshCw size={20} className="text-brand-400" />
              </div>
              <div>
                 <h4 className="text-sm font-bold text-white mb-1">Persistent Customization</h4>
                 <p className="text-xs text-slate-500 leading-relaxed">
                   Your theme preference is saved locally to your browser. These changes are purely visual and do not affect system performance or security filtering.
                 </p>
              </div>
           </div>
        </div>

        <div className="md:w-64 card bg-slate-900/50 flex flex-col justify-between">
           <p className="text-[10px] font-bold text-slate-500 uppercase tracking-widest mb-4">Notification Test</p>
           <button 
             onClick={() => addToast('System integrity check complete. All nodes online.', 'success')}
             className="btn-primary w-full justify-center"
           >
             Trigger Test Alert
           </button>
        </div>
      </div>
    </>
  )
}

export default function Appearance({ user }) {
  return (
    <Layout user={user} currentPath="/settings/appearance" title="Appearance Settings">
      <AppearanceContent />
    </Layout>
  )
}
