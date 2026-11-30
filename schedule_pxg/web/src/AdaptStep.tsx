import { useState, type ReactNode } from 'react'

export function AdaptStep({ title, help, children, initiallyOpen = false, lazy = false }: {
  title: string; help: string; children: ReactNode; initiallyOpen?: boolean; lazy?: boolean
}) {
  const [visited, setVisited] = useState(initiallyOpen)
  return <details className="card" open={initiallyOpen || undefined} onToggle={e => {
    if (e.currentTarget.open) setVisited(true)
  }}>
    <summary><strong>{title}</strong></summary>
    <details style={{ margin: '10px 0' }}>
      <summary aria-label={'Справка. ' + title}>❔ Справка</summary>
      <p className="muted small">{help}</p>
    </details>
    {(!lazy || visited) && children}
  </details>
}
