import type { ReactNode } from 'react'

export function AdaptStep({ title, help, children, initiallyOpen = false }: {
  title: string; help: string; children: ReactNode; initiallyOpen?: boolean
}) {
  return <details className="card" open={initiallyOpen || undefined}>
    <summary><strong>{title}</strong></summary>
    <details style={{ margin: '10px 0' }}>
      <summary aria-label={'Справка. ' + title}>❔ Справка</summary>
      <p className="muted small">{help}</p>
    </details>
    {children}
  </details>
}
