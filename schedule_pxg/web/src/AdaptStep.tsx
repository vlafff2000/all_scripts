import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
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

export function AdaptTableWindow({ title, children }: { title: string; children: ReactNode }) {
  const [popup, setPopup] = useState<Window | null>(null)
  const [blocked, setBlocked] = useState(false)
  useEffect(() => {
    if (!popup) return
    const timer = window.setInterval(() => { if (popup.closed) setPopup(null) }, 300)
    return () => { window.clearInterval(timer); popup.close() }
  }, [popup])
  const detach = () => {
    const next = window.open('', '', 'popup=yes,width=1250,height=820')
    if (!next) { setBlocked(true); return }
    next.document.title = title
    document.querySelectorAll('link[rel="stylesheet"], style').forEach(node => next.document.head.append(node.cloneNode(true)))
    next.document.body.className = document.body.className
    next.document.body.style.padding = '16px'
    setBlocked(false)
    setPopup(next)
  }
  const table = <><h3>{title}</h3>{children}</>
  return <div className="adapt-table-window">
    {popup ? <button type="button" onClick={() => setPopup(null)}>Вернуть таблицу сюда</button> :
      <button type="button" onClick={detach}>Открыть в отдельном окне · {title}</button>}
    {blocked && <p className="note warn">Разрешите всплывающие окна для ГДМ.</p>}
    {popup ? createPortal(table, popup.document.body) : table}
  </div>
}
