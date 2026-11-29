import { useState } from 'react'
import { adaptAssessment } from './api'
import type { AdaptAssessmentResult, AdaptRequest } from './api'
import { AdaptTableWindow } from './AdaptTableWindow'

export default function AdaptAssessment({ request, available, excluded, toggle }: {
  request: () => AdaptRequest; available: boolean; excluded: Record<string, boolean>; toggle: (well: string, on: boolean) => void
}) {
  const [metric, setMetric] = useState('dp2')
  const [threshold, setThreshold] = useState('10')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<AdaptAssessmentResult | null>(null)
  const [message, setMessage] = useState('')
  const run = async () => {
    setBusy(true)
    setMessage('')
    try {
      setResult(await adaptAssessment(request(), metric, Number(threshold)))
    } catch (err) {
      setResult(null)
      setMessage((err as Error).message)
    } finally { setBusy(false) }
  }
  return <>
    <div className="row">
      <label>Метрика <select value={metric} disabled={busy} onChange={event => setMetric(event.target.value)}>
        <option value="dp2">ΔP² при дебитах ГДИ</option>
        <option value="regimes">Депрессия при дебитах ГДИ</option>
        <option value="history">Депрессия при дебите модели</option>
      </select></label>
      <label>Допустимая ошибка, % <input type="number" min={0} step="any" value={threshold} disabled={busy} onChange={event => setThreshold(event.target.value)} /></label>
      <button type="button" className="primary" disabled={!available || busy || !threshold || Number(threshold) < 0} onClick={() => void run()}>
        {busy ? 'Читаю исходную модель…' : 'Оценить текущую модель'}
      </button>
    </div>
    {message && <p className="note warn" role="alert">{message}</p>}
    {result && <AdaptTableWindow data={{ kind: 'assessment', result, excluded }} onAction={action => {
      if (action.kind === 'toggle') toggle(action.well, action.on)
    }} />}
  </>
}
