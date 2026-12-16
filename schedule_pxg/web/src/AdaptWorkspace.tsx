import { useMemo, useState } from 'react'
import AdaptDashboard, { bestIter } from './AdaptDashboard'
import type { AdaptVerify, BatchState, LoopState } from './api'
import './adaptWorkspace.css'

export interface StudySelection { date: string; well: string }
type Status = 'adapted' | 'failed' | 'running' | 'queued' | 'other'

const statusLabels: Record<Status, string> = {
  adapted: 'Адаптированы', failed: 'Не адаптированы', running: 'В работе', queued: 'В очереди', other: 'Без проверки',
}
const filters = ['all', 'adapted', 'failed', 'running', 'queued', 'other'] as const
const fmt = (value: number | null | undefined) => value == null ? '—' : value.toLocaleString('ru-RU', { maximumFractionDigits: 2 })
const keyOf = ({ date, well }: StudySelection) => date + '/' + well
const displayDate = (date: string) => date.split('-').reverse().join('.')

interface StudyRow extends StudySelection {
  status: Status
  label: string
  err?: number | null
  threshold?: number | null
  note?: string
}

function statusFor(error: number | null | undefined, threshold: number | null | undefined) {
  if (error == null || threshold == null) return { status: 'other', label: error == null ? 'Нет оценки' : 'Порог неизвестен' } as const
  return error <= threshold ? { status: 'adapted', label: 'В пределах порога' } as const
    : { status: 'failed', label: 'Выше порога' } as const
}

function studyRows(batch: BatchState | null, loop: LoopState | null, verification: AdaptVerify | null): StudyRow[] {
  const verified = new Map(verification?.rows.map(r => [keyOf(r), r]))
  if (batch) return batch.dates.flatMap(item => item.wells.map(well => {
    const row = { date: item.date, well }
    const result = item.results?.[well]
    const threshold = batch.thresholds?.[well] ?? verified.get(keyOf(row))?.threshold_pct
    const values = { ...row, err: result?.err, threshold, note: item.message }
    if (item.status === 'queued') return { ...values, status: 'queued', label: 'Ожидает прогона' }
    if (item.status === 'running') return batch.status === 'running' || batch.status === 'idle'
      ? { ...values, status: 'running', label: 'Выполняется' }
      : { ...values, status: 'other', label: 'Прогон прерван' }
    if (result?.source?.startsWith('по формуле') || item.status === 'accepted') return { ...values, status: 'other', label: 'По формуле' }
    if (item.status === 'skipped') return { ...values, status: 'other', label: 'Пропущено' }
    if (item.status === 'failed') return { ...values, status: 'failed', label: 'Ошибка прогона' }
    if (result?.err == null) return { ...values, status: 'failed', label: 'Результат не получен' }
    return { ...values, ...statusFor(result.err, threshold) }
  }))
  if (!loop) return []
  return loop.wells.map(well => {
    const base = loop.iterations[0]?.wells[well]
    const best = bestIter(loop.iterations, well, loop.baseline_met?.includes(well))
    const baseError = base?.calibration_target === 'curve' ? base.err_curve : base?.err
    const err = best ? best.wells[well].err : loop.baseline_met?.includes(well) ? baseError : undefined
    const row = { date: loop.date, well, err, threshold: loop.thresholds[well], note: loop.skipped?.[well] || loop.stop_reason }
    if (loop.status === 'idle') return { ...row, status: 'queued', label: 'Ожидает прогона' }
    if (loop.status === 'running') return { ...row, status: 'running', label: 'Выполняется' }
    if (loop.status === 'failed') return { ...row, status: 'failed', label: 'Ошибка прогона' }
    if (loop.status === 'cancelled' && err == null) return { ...row, status: 'other', label: 'Прогон прерван' }
    if (loop.status === 'done' && err == null) return { ...row, status: 'failed', label: 'Результат не получен' }
    return { ...row, ...statusFor(err, row.threshold) }
  })
}

type Props = {
  batch: BatchState | null; loop: LoopState | null; verification: AdaptVerify | null
  selected: StudySelection; select: (next: StudySelection) => void; busy: boolean; write: (iteration: number) => void
}

export function AdaptWorkspace({ batch, loop, verification, selected, select, busy, write }: Props) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<typeof filters[number]>('all')
  const rows = useMemo(() => studyRows(batch, loop, verification).sort((a, b) =>
    a.well.localeCompare(b.well, 'ru', { numeric: true }) || b.date.localeCompare(a.date)), [batch, loop, verification])
  const counts = { all: rows.length, adapted: 0, failed: 0, running: 0, queued: 0, other: 0 }
  for (const row of rows) counts[row.status]++
  const current = rows.find(row => keyOf(row) === keyOf(selected))
  const visible = rows.filter(row => (filter === 'all' || filter === row.status)
    && row.well.toLocaleLowerCase('ru').includes(query.trim().toLocaleLowerCase('ru')))
  const detail = loop?.date === selected.date && loop.wells.includes(selected.well) ? loop : null
  return <section className="gdi-workspace" id="gdi-run-results" aria-labelledby="gdi-run-title">
    <header className="gdi-workspace-title">
      <h2 id="gdi-run-title">Результаты адаптации</h2>
      <span className="muted small">{new Set(rows.map(r => r.well)).size} скв. · {rows.length} исследований</span>
    </header>
    <div className="gdi-status-filters" aria-label="Статус исследования">
      {filters.map(status => <button key={status} type="button" className={'gdi-status-filter ' + status}
        aria-pressed={status === filter} onClick={() => setFilter(status)}>
        <span>{status === 'all' ? 'Все исследования' : statusLabels[status]}</span><strong>{counts[status]}</strong>
      </button>)}
    </div>
    <div className="gdi-workspace-grid">
      <div className="gdi-registry">
        <label>Номер скважины
          <input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="Найти скважину" />
        </label>
        <div className="gdi-registry-list">
          <table>
            <thead><tr><th>Скважина и дата</th><th>Статус / ошибка</th></tr></thead>
            <tbody>{visible.map(row => {
              const active = keyOf(row) === keyOf(selected)
              return <tr key={keyOf(row)} className={active ? 'selected' : ''} onClick={() => select(row)}>
                <td><button type="button" className="gdi-study-choice" aria-pressed={active}
                  onClick={event => { event.stopPropagation(); select(row) }}><strong>{row.well}</strong>
                  <span>{displayDate(row.date)}</span></button></td>
                <td><span className={'gdi-badge ' + row.status}>{row.label}</span>
                  {row.err != null && <span className="gdi-study-error">{fmt(row.err)} %</span>}</td>
              </tr>
            })}</tbody>
          </table>
          {!visible.length && <p className="muted small">{rows.length ? 'Совпадений нет.' : 'Список появится после подготовки расчёта.'}</p>}
        </div>
        <span className="muted small">Показано {visible.length} из {rows.length}</span>
      </div>
      <div className="gdi-workspace-detail">
        {selected.well ? <>
          <div className="gdi-detail-head">
            <h3>Скважина {selected.well} · {displayDate(selected.date)}</h3>
            {current && <span className={'gdi-badge ' + current.status}>{current.label}</span>}
          </div>
          {current?.err != null && <p className="muted small">Ошибка {fmt(current.err)} % · порог {fmt(current.threshold)} %</p>}
          {detail?.iterations.length ? <AdaptDashboard key={keyOf(selected)} st={detail} well={selected.well}
            setWell={well => select({ date: selected.date, well })} write={write} busy={busy} /> :
            <p className="note">{current?.status === 'queued' ? 'Исследование в очереди. Графики и шаги появятся после первого прогона.' :
              current?.status === 'running' ? 'Ожидаю результаты первого прогона.' :
              current?.label === 'По формуле' ? 'Коэффициенты рассчитаны по формуле. Модельный прогон для этого исследования не выполнялся.' :
              'Для выбранного исследования пока нет сохранённых прогонов.'}</p>}
          {!detail?.iterations.length && current?.note && <p className="muted small">{current.note}</p>}
        </> : <p className="muted">Выберите исследование.</p>}
      </div>
    </div>
  </section>
}
