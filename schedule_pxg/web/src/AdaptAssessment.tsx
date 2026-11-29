import { useState } from 'react'
import { adaptAssessment } from './api'
import type { AdaptAssessmentResult, AdaptRequest } from './api'
import { AdaptTableWindow } from './AdaptStep'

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
    {result && <AdaptTableWindow title="Оценка текущей настройки">
      <p className="muted small">{result.model}. Решение в столбце «Адаптировать» действует на скважину целиком.</p>
      <div className="scroll" style={{ maxHeight: 540 }}><table className="data-grid dense">
        <thead><tr><th>Адаптировать</th><th>Скважина</th><th>Дата ГДИ</th><th>Шаг сводки</th><th>Ошибка, %</th><th>Порог, %</th><th>Оценка</th><th>Причины и предупреждения</th></tr></thead>
        <tbody>{result.rows.map(row => <tr key={row.model_well + '|' + row.date} className={row.status === 'настроена' ? '' : 'warnrow'}>
          <td><input type="checkbox" aria-label={'Адаптировать скважину ' + row.well} checked={excluded[row.well] !== false}
            onChange={event => toggle(row.well, event.target.checked)} /></td>
          <td>{row.well}</td><td>{row.date}</td><td>{row.step || '—'}</td><td>{row.error?.toFixed(1) ?? '—'}</td>
          <td>{row.threshold}</td><td>{row.status}</td><td>{row.notes.join(' ')}</td>
        </tr>)}</tbody>
      </table></div>
    </AdaptTableWindow>}
  </>
}
