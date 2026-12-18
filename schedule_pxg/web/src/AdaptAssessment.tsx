import { useState } from 'react'
import { adaptAssessment, pickFile } from './api'
import type { AdaptAssessmentResult, AdaptRequest } from './api'
import { AdaptTableWindow } from './AdaptTableWindow'

export default function AdaptAssessment({ request, available, excluded, toggle }: {
  request: () => AdaptRequest; available: boolean; excluded: Record<string, boolean>; toggle: (well: string, on: boolean) => void
}) {
  const [metric, setMetric] = useState('dp2')
  const [threshold, setThreshold] = useState('10')
  const [busy, setBusy] = useState(false)
  const [snapshots, setSnapshots] = useState('')
  const [result, setResult] = useState<AdaptAssessmentResult | null>(null)
  const [message, setMessage] = useState('')
  const run = async (selectedMetric = metric) => {
    setMetric(selectedMetric)
    setBusy(true)
    setResult(null)
    setMessage('')
    try {
      setResult(await adaptAssessment(request(), selectedMetric, Number(threshold), snapshots))
    } catch (err) {
      setResult(null)
      setMessage((err as Error).message)
    } finally { setBusy(false) }
  }
  const disabled = !available || busy || !threshold || Number(threshold) < 0
  return <>
    <p className="muted small">Проверка читает исходные результаты модели. Она ищет пригодный шаг около даты ГДИ, использует действующую проводимость и D-фактор и сравнивает расчёт с отобранными режимами. тНавигатор не запускается.</p>
    <div className="row">
      <label>Метрика <select value={metric} disabled={busy} onChange={event => setMetric(event.target.value)}>
        <option value="dp2">ΔP² при дебитах ГДИ</option>
        <option value="regimes">Депрессия при дебитах ГДИ</option>
        <option value="history">Депрессия при дебите модели</option>
      </select></label>
      <label>Допустимая ошибка, % <input type="number" min={0} step="any" value={threshold} disabled={busy} onChange={event => setThreshold(event.target.value)} /></label>
      <button type="button" className="primary" disabled={disabled} onClick={() => void run()}>
        {busy ? 'Читаю исходную модель…' : 'Оценить текущую модель'}
      </button>
    </div>
    <p className="muted small">{metric === 'history'
      ? 'Проверка одной рабочей точки. Депрессия модели равна WBP − WBHP, дебит берётся из WGPR. Депрессия сравнивается с кривой ГДИ при том же дебите.'
      : 'Проверка всех выбранных режимов. Приток восстанавливается по вектору каждого соединения и PVT газа. Затем программа находит депрессию модели на каждом дебите ГДИ.'}</p>
    <details>
      <summary>Источники данных и недостающие векторы</summary>
      <p className="muted small">Сначала читаются SMSPEC/UNSMRY и RSM выбранного расчёта. Если для исследования в них не хватает данных, можно использовать снимок, вручную полученный калькулятором графиков из той же версии модели.</p>
      <div className="row">
        <label className="grow">Файл снимков модели (необязательно)
          <input value={snapshots} onChange={event => setSnapshots(event.target.value)} disabled={busy} placeholder="Путь к snapshots.pkl" />
        </label>
        <button type="button" disabled={busy} onClick={async () => {
          try {
            const file = await pickFile(snapshots)
            if (file.path) setSnapshots(file.path)
          } catch (err) { setMessage((err as Error).message) }
        }}>Выбрать снимки…</button>
      </div>
      <p className="muted small">Для оценки по рабочему дебиту нужны WBHP, WBP, WGPR. Для оценки по всем режимам дополнительно нужны CEKH, CTFAC, CDFAC, CDRD, CGPR по соединениям. Если этих векторов нет и снимок недоступен, их можно запросить в SUMMARY следующего расчёта. Уже записанные результаты от этого не изменятся.</p>
    </details>
    {message && <p className="note warn" role="alert">{message}</p>}
    {result && <div>
      <p className="muted small">Допуск по дате {result.max_shift_days} сут. Требуемые векторы {result.required.join(', ')}.</p>
      {Object.entries(result.sources).flatMap(([name, paths]) => paths.map(path =>
        <div className="muted small" key={path}>{name} · {path}</div>))}
      {result.summary_error && <p className="note warn">{result.summary_error}</p>}
      {metric !== 'history' && result.rows.some(row => row.error == null) &&
        <button type="button" disabled={disabled} onClick={() => void run('history')}>Проверить при дебите модели</button>}
    </div>}
    {result && <AdaptTableWindow data={{ kind: 'assessment', result, excluded }} onAction={action => {
      if (action.kind === 'toggle') toggle(action.well, action.on)
    }} />}
  </>
}
