import { useMemo, useState } from 'react'
import { MultiSelect } from '../../../pxg_core/web-ui/MultiSelect'
import { Tables } from '../../../pxg_core/web-ui/table/Tables'
import { tableOf } from '../../../pxg_core/web-ui/table/tableBuild'
import type { Cell, TableStyle } from '../../../pxg_core/web-ui/table/tableTypes'
import type { CompareRow, CompareSeries, GwcDimension, GwcFilters } from './api'

const dimensions: { key: GwcDimension; title: string; plural: string }[] = [
  { key: 'well', title: 'Скважина', plural: 'Скважины' },
  { key: 'group', title: 'Группа', plural: 'Группы' },
  { key: 'pack', title: 'Пачка', plural: 'Пачки' },
  { key: 'year', title: 'Год замера', plural: 'Годы' },
  { key: 'season', title: 'Сезон', plural: 'Сезоны' },
]
const empty = { well: 'Без номера', group: 'Без группы', pack: 'Без пачки', season: 'Без сезона', year: 'Без даты' }
const value = (r: CompareRow, d: GwcDimension) => (d === 'year' ? r.date.slice(0, 4) : r[d]) || empty[d]
const seriesKey = (row: CompareRow) => row.key.slice(0, row.key.indexOf('|'))
const order = (a: string, b: string) => a.localeCompare(b, 'ru', { numeric: true })
const used = (row: CompareRow, excluded: Set<string>) => row.delta !== null && !row.excluded && !excluded.has(row.key)
const mean = (values: number[]) => values.length ? values.reduce((a, b) => a + b, 0) / values.length : null

function colorDelta(rows: Cell[][], column: number): TableStyle[] {
  const tones = [
    { when: (n: number) => n <= -1, fill: 'DBEAFE', font: '173D73' },
    { when: (n: number) => Math.abs(n) < 1, fill: 'DCF2E5', font: '154832' },
    { when: (n: number) => n >= 1, fill: 'FCE8CE', font: '793E05' },
  ]
  const absent = rows.flatMap((r, index) => r[column] === null ? [index] : [])
  return [...tones.map(t => ({
    rows: rows.flatMap((r, i) => typeof r[column] === 'number' && t.when(r[column] as number) ? [i] : []),
    fill: t.fill, font: t.font, columns: ['c' + column], border: '',
  })), { rows: absent, fill: 'EEF0F2', font: '4B5563', columns: ['c' + column], border: '' }]
}

function aggregate(rows: CompareRow[], excluded: Set<string>): Cell[] {
  const pairs = rows.filter(r => used(r, excluded))
  const delta = pairs.map(r => r.delta as number).sort((a, b) => a - b)
  const avg = mean(delta)
  const n = delta.length
  return [new Set(rows.map(r => r.well)).size, rows.length, n,
    rows.filter(r => r.excluded || excluded.has(r.key)).length,
    rows.filter(r => r.delta === null && !r.excluded && !excluded.has(r.key)).length,
    mean(pairs.map(r => r.fact)), mean(pairs.map(r => r.model as number)), avg,
    n ? (delta[Math.floor((n - 1) / 2)] + delta[Math.floor(n / 2)]) / 2 : null,
    n ? n === 1 ? 0 : Math.sqrt(delta.reduce((sum, x) => sum + (x - (avg as number)) ** 2, 0) / (n - 1)) : null,
    mean(delta.map(Math.abs)), n ? Math.sqrt(mean(delta.map(x => x ** 2)) as number) : null,
    delta[0] ?? null, delta[n - 1] ?? null, n ? 100 * delta.filter(x => Math.abs(x) < 1).length / n : null]
}

export default function GwcSummary({ rows, series, excluded, filters, onChange }: {
  rows: CompareRow[]; series: CompareSeries[]; excluded: Set<string>; filters: GwcFilters; onChange: (filters: GwcFilters) => void
}) {
  const [groupBy, setGroupBy] = useState<GwcDimension[]>(['well'])
  const options = useMemo(() => Object.fromEntries(dimensions.map(d => [d.key,
    [...new Set(rows.map(row => value(row, d.key)))].sort(order)])), [rows])
  const filtered = useMemo(() => {
    const active = dimensions.flatMap(d => filters[d.key]?.length ? [[d.key, new Set(filters[d.key])] as const] : [])
    return rows.filter(row => active.every(([d, choices]) => choices.has(value(row, d))))
  }, [rows, filters])

  const tables = useMemo(() => {
    const labels = dimensions.filter(d => groupBy.includes(d.key))
    const buckets = new Map<string, { columns: string[]; rows: CompareRow[] }>()
    const totals = new Map<string, CompareRow[]>()
    const names = new Map(series.map(s => [String(s.key), s.name]))
    for (const row of filtered) {
      const id = seriesKey(row)
      const keys = labels.map(d => value(row, d.key))
      const key = JSON.stringify([id, ...keys])
      if (!buckets.has(key)) buckets.set(key, { columns: [...keys, names.get(id) ?? ''], rows: [] })
      buckets.get(key)!.rows.push(row)
      if (!totals.has(id)) totals.set(id, [])
      totals.get(id)!.push(row)
    }
    const summary: Cell[][] = [
      ...(labels.length ? [...totals].map(([id, part]) => ['Итого', ...labels.slice(1).map(() => ''), names.get(id) ?? '', ...aggregate(part, excluded)]) : []),
      ...[...buckets.values()].sort((a, b) => order(a.columns.join('|'), b.columns.join('|'))).map(b => [...b.columns, ...aggregate(b.rows, excluded)]),
    ]
    const details: Cell[][] = filtered.map(r => [r.well, r.group, r.pack, r.date, r.season, r.series ?? '', r.slice, r.step_date ?? null,
      r.fact, r.model, r.delta, r.status, used(r, excluded) ? 'да' : 'нет'])
    const note = 'Δ = модель − факт. Синий цвет означает контакт модели ниже на 1 м и более, зелёный — |Δ| < 1 м, оранжевый — выше на 1 м и более, серый — нет пары.'
    return [
      tableOf('gwc-summary', 'Сводка ГВК', [...labels.map(d => d.title), 'Модель · критерий',
        ['Скважин', 'number', 0], ['Строк ГИС', 'number', 0], ['Пар', 'number', 0], ['Исключено', 'number', 0], ['Без пары', 'number', 0],
        ['Средний факт, м', 'number', 1], ['Средняя модель, м', 'number', 1], ['Среднее Δ, м', 'number', 1],
        ['Медиана Δ, м', 'number', 1], ['СКО, м', 'number', 1], ['MAE, м', 'number', 1], ['RMSE, м', 'number', 1],
        ['Мин. Δ, м', 'number', 1], ['Макс. Δ, м', 'number', 1], ['Доля |Δ| < 1 м, %', 'number', 0]],
      summary, note, colorDelta(summary, labels.length + 8)),
      tableOf('gwc-summary-details', 'Замеры ГВК по сводке',
        ['Скважина', 'Группа', 'Пачка', ['Замер ГИС', 'date'], 'Сезон', 'Модель · критерий', ['Срез модели', 'date'], ['Шаг рестарта', 'date'],
          ['ГВК факт, м а.о.', 'number', 1], ['ГВК модель, м а.о.', 'number', 1], ['Δ, м', 'number', 1], 'Статус', 'В статистике'],
      details, note, colorDelta(details, 10)),
    ]
  }, [filtered, series, excluded, groupBy])

  return <>
    <h3>Сводка ГВК по скважинам</h3>
    <div className="row" style={{ flexWrap: 'wrap', alignItems: 'stretch' }}>
      {dimensions.map(d => <MultiSelect key={d.key} label={d.plural} options={options[d.key]} value={filters[d.key] ?? []}
        onChange={choices => onChange({ ...filters, [d.key]: choices })} />)}
      {dimensions.some(d => filters[d.key]?.length) && <button type="button" onClick={() => onChange({})}>Сбросить фильтры</button>}
    </div>
    <div className="row" style={{ flexWrap: 'wrap' }}>
      <span className="muted small">Группировать по</span>
      {dimensions.map(d => <label key={d.key} className="check">
        <input type="checkbox" checked={groupBy.includes(d.key)} onChange={e => setGroupBy(by => e.target.checked ? [...by, d.key] : by.filter(k => k !== d.key))} /> {d.title}
      </label>)}
    </div>
    {filtered.length ? <Tables scope="sched-gwc-summary" tables={tables} /> : <p className="muted">По выбранным фильтрам нет замеров.</p>}
  </>
}
