import { useEffect, useState } from 'react'

const REFRESH_MS = 10000

/** Devices that looked something up recently, refreshed while the page is visible. */
export default function useLiveDevices() {
  const [live, setLive] = useState(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let stopped = false
    const load = async () => {
      if (document.hidden) return
      try {
        const res = await fetch('/api/clients/live')
        if (!res.ok) throw new Error(res.status)
        const data = await res.json()
        if (!stopped) { setLive(data); setFailed(false) }
      } catch {
        if (!stopped) setFailed(true)
      }
    }
    load()
    const timer = setInterval(load, REFRESH_MS)
    document.addEventListener('visibilitychange', load)
    return () => {
      stopped = true
      clearInterval(timer)
      document.removeEventListener('visibilitychange', load)
    }
  }, [])

  return { live, failed }
}
