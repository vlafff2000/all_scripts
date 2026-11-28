import { PeriodDate } from '../../../pxg_core/web-ui/PeriodDate'
import { useMemo, useState } from 'react'
import { ChartView } from '../../../pxg_core/web-ui/chart/ChartView'
import { mkAxis, mkChart, mkSeries } from '../../../pxg_core/web-ui/chart/chartBuild'
import CriterionPicker from './CriterionPicker'
import GwcWellHistory from './GwcWellHistory'
import { CompareResult, CompareRow, CompareSeries, CriterionCfg, GwcFilters, GwcFit, ModelEntry, comparePlanshet, fitPlanshet } from './api'
import GwcSummary from './GwcSummary'

const MAX_COMBOS = 12
const EMPTY_ROWS: CompareRow[] = []
const fmt = (x: number | null | undefined, d = 1) => (x === null || x === undefined ? '—' : x.toLocaleString('ru-RU', { maximumFractionDigits: d }))

export default function GwcCompare({ models, criterion, alts }: { models: ModelEntry[]; criterion: CriterionCfg; alts: Record<string, string> }) {
  const [picked, setPicked] = useState<string[]>([])
  const [variants, setVariants] = useState<CriterionCfg[]>([])
  const [wells, setWells] = useState('')
  const [res, setRes] = useState<CompareResult | null>(null)
  const [slices, setSlices] = useState<Record<string, string>>({})
  const [off, setOff] = useState<string[]>([])           // исключено из статистики вручную
  const [filters, setFilters] = useState<GwcFilters>({})
  const [fitSeries, setFitSeries] = useState<number | null>(null)
  const [range, setRange] = useState({ start: '0', stop: '0.30', step: '0.01' })
  const [fitted, setFitted] = useState<{ result: GwcFit; series: CompareSeries; scope: CompareResult; filters: GwcFilters; off: string[] } | null>(null)
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const modelIds = picked.length ? picked : models.slice(0, 1).map(m => m.id)
  const variantList = variants.length ? variants : [criterion]
  const combos = modelIds.length * variantList.length

  const run = async (sl: Record<string, string>, ids = modelIds, criteria = variantList) => {
    setBusy(true); setMsg('')
    try {
      const thr = criterion.logic === 'sg' ? criterion.value : criterion.fallback
      setRes(await comparePlanshet({ models: ids, variants: criteria, wells: wells.split(/[;,|\s]+/).map(x => x.trim()).filter(Boolean), thr, slices: sl, alts, criterion }))
    } catch (e) { setMsg((e as Error).message) } finally { setBusy(false) }
  }
  const setSlice = (r: CompareRow, v: string) => { const sl = { ...slices }; const k = r.well + '|' + r.date; if (v) sl[k] = v; else delete sl[k]; setSlices(sl); run(sl) }
  const toggle = (k: string) => setOff(off.includes(k) ? off.filter(x => x !== k) : [...off, k])
  const toggleModel = (id: string, on: boolean) => setPicked(on ? [...modelIds.filter(x => x !== id), id] : modelIds.filter(x => x !== id))
  const setVariant = (i: number, c: CriterionCfg) => setVariants(variantList.map((x, j) => (j === i ? c : x)))

  const rows = res?.rows ?? EMPTY_ROWS
  const excluded = useMemo(() => new Set(off), [off])
  const used = useMemo(() => rows.filter(r => r.delta !== null && !r.excluded && !excluded.has(r.key)), [rows, excluded])
  const base = res?.series.find(s => s.key === fitSeries) ?? res?.series[0]
  const fit = fitted && fitted.scope === res && fitted.filters === filters && fitted.off === off && fitted.series === base ? fitted.result : null
  const exclusionsFor = (path: string) => {
    const keys = new Set(res?.series.filter(s => s.path === path).map(s => String(s.key)))
    return Array.from(new Set(rows.filter(r => (excluded.has(r.key) || r.excluded) && keys.has(r.key.split('|', 1)[0]))
      .map(r => r.key.slice(r.key.indexOf('|') + 1))))
  }
  const optimize = async () => {
    if (!res || !base) return
    setBusy(true); setMsg(''); setFitted(null)
    try {
      const n = (value: string) => value.trim() ? Number(value.replace(',', '.')) : NaN
      const start = n(range.start), stop = n(range.stop), step = n(range.step)
      if (![start, stop, step].every(Number.isFinite)) throw new Error('Укажите числовые границы и шаг подбора')
      const modelWells = [...new Set(rows.filter(r => r.key.startsWith(base.key + '|')).map(r => r.well))]
      const result = await fitPlanshet({
        model: base.path, criterion: base.criterion, filters, wells: modelWells, alts, slices,
        excluded: exclusionsFor(base.path), start, stop, step,
      })
      setFitted({ result, series: base, scope: res, filters, off })
    } catch (e) { setMsg((e as Error).message) } finally { setBusy(false) }
  }
  const applyFit = () => {
    if (!fit || !base) return
    const ids = [base.path], criteria = [fit.criterion], excludedKeys = exclusionsFor(base.path).map(k => '0|' + k)
    setPicked(ids); setVariants(criteria); setFitSeries(null); setOff(excludedKeys)
    void run(slices, ids, criteria)
  }
  const seriesNames = useMemo(() => Array.from(new Set(used.map(r => r.series || ''))), [used])
  const colour = (i: number) => `var(--chart-series-${(i % 6) + 1}, hsl(${(i * 67) % 360} 60% 45%))`

  const scatter = useMemo(() => {
    if (!used.length) return null
    const lo = Math.min(...used.flatMap(r => [r.fact, r.model as number])), hi = Math.max(...used.flatMap(r => [r.fact, r.model as number]))
    const one = mkSeries({ name: '1:1', slot: 3, dashed: true, x: [lo, hi], y: [lo, hi] })
    const pts = seriesNames.map((name, k) => {
      const part = used.filter(r => (r.series || '') === name)
      const p = mkSeries({ name: name ? name + ' · скважина' : 'Скважина · пачка', kind: 'points', slot: k % 3, x: part.map(r => r.fact), y: part.map(r => r.model as number) })
      p.labels = part.map(r => r.well + ' · ' + r.pack + ' · ' + r.date)
      return p
    })
    return mkChart('gdm-gwc-11', 'ГВК: модель против факта', mkAxis('Факт ГИС', 'м, а.о.', 'value'), mkAxis('Модель', 'м, а.о.', 'value'), [one, ...pts])
  }, [used, seriesNames])
  const bars = useMemo(() => {
    if (!used.length) return null
    const names = Array.from(new Set(used.map(r => r.well)))
    const series = seriesNames.map((name, k) => mkSeries({ name: name || 'Δ среднее по замерам', kind: 'bar', slot: k % 3, x: names,
      y: names.map(w => { const d = used.filter(r => r.well === w && (r.series || '') === name).map(r => r.delta as number); return d.length ? d.reduce((a, b) => a + b, 0) / d.length : null }) }))
    return mkChart('gdm-gwc-delta', 'Δ ГВК по скважинам (модель − факт)', mkAxis('Скважина', '', 'category', { categories: names }), mkAxis('Δ', 'м'), series)
  }, [used, seriesNames])

  if (!models.length) return <section className="card"><h2>Сравнение факта ГИС с моделью</h2><p className="muted">Отметьте модель в разделе «Результаты расчёта».</p></section>
  return (
    <section className="card">
      <h2>Сравнение факта ГИС с моделью</h2>
      <p className="muted small">Все замеры выбранных скважин. Срез модели для замера подбирается сам (осень — начало паузы после закачки, весна — конец паузы после отбора, по эталонному суточному объёму),
        это подсказка: дату среза можно поменять в таблице. Строку можно исключить из статистики. Δ = модель − факт; пары «не достигнут» и «газа нет» считаются отдельно. Альтитуды — из полей планшета выше.</p>
      <div className="row" style={{ flexWrap: 'wrap', alignItems: 'flex-start' }}>
        <span className="muted small">Модели:</span>
        {models.map(m => <label key={m.id} className="check"><input type="checkbox" checked={modelIds.includes(m.id)} onChange={e => toggleModel(m.id, e.target.checked)} /> {m.name}</label>)}
      </div>
      <div style={{ display: 'grid', gap: 6, margin: '6px 0' }}>
        <span className="muted small">Варианты расчёта ГВК (сочетаний с моделями: {combos} из {MAX_COMBOS}):</span>
        {variantList.map((v, i) => (
          <div key={i} className="row" style={{ flexWrap: 'wrap' }}>
            <CriterionPicker value={v} onChange={c => setVariant(i, c)} />
            {variants.length > 1 && <button type="button" onClick={() => setVariants(variants.filter((_, j) => j !== i))}>Убрать</button>}
          </div>
        ))}
        <div className="row">
          <button type="button" disabled={variantList.length >= MAX_COMBOS} onClick={() => setVariants([...variantList, { ...criterion }])}>Добавить вариант</button>
          {combos > MAX_COMBOS && <span className="note warn">Сочетаний больше {MAX_COMBOS}: уберите модель или вариант</span>}
        </div>
      </div>
      <div className="row" style={{ flexWrap: 'wrap' }}>
        <input style={{ width: 260 }} placeholder="скважины через запятую (пусто — все в базе ГИС)" value={wells} onChange={e => setWells(e.target.value)} />
        <button className="primary" disabled={busy || !modelIds.length || combos > MAX_COMBOS} onClick={() => run(slices)}>Сравнить</button>
        {busy && <span className="muted small">считаю…</span>}
      </div>
      {msg && <p className="note warn">{msg}</p>}
      {res?.notes.map((n, i) => <p key={i} className="note warn">{n}</p>)}
      {res && <>
        <GwcSummary rows={rows} series={res.series} excluded={excluded} filters={filters} onChange={setFilters} />
        {base && <section className="card">
          <h3>Автоподбор критерия ГВК</h3>
          <p className="muted small">Подбор использует фильтры сводки, выбранные срезы и исключения для этой модели. Каждая скважина имеет одинаковый вес. За отсутствующий контакт берётся ошибка на 1 м больше наибольшего расстояния от фактического ГВК до границ пачки.</p>
          <div className="row" style={{ flexWrap: 'wrap' }}>
            <label>Исходный вариант <select value={base.key} disabled={busy} onChange={e => setFitSeries(Number(e.target.value))}>
              {res.series.map(s => <option value={s.key} key={s.key}>{s.name}</option>)}
            </select></label>
            {([['start', 'От'], ['stop', 'До'], ['step', 'Шаг']] as const).map(([key, label]) => <label key={key}>{label}{' '}
              <input style={{ width: 72 }} inputMode="decimal" value={range[key]} disabled={busy}
                onChange={e => { setFitted(null); setRange({ ...range, [key]: e.target.value }) }} />
            </label>)}
            <button type="button" disabled={busy || !rows.length} onClick={() => void optimize()}>Подобрать критерий</button>
          </div>
          {fit && <>
            <p className="lead">Порог или запас <b>{fmt(fit.baseline.value, 6)} → {fmt(fit.best.value, 6)}</b>.
              Ошибка подбора <b>{fmt(fit.baseline.score, 2)} → {fmt(fit.best.score, 2)} м</b>.
              Контакты <b>{fit.baseline.pairs} → {fit.best.pairs} из {fit.total}</b> по {fit.wells} скважинам.
              {fit.requested > fit.total && <> Без ячеек модели внутри пачки или без её границ: {fit.requested - fit.total}.</>}</p>
            <div className="row"><button className="primary" type="button" disabled={busy} onClick={applyFit}>Сравнить модель с подобранным критерием</button></div>
            <details><summary>Проверенные значения ({fit.scores.length})</summary>
              <div className="scroll" style={{ maxHeight: 340 }}><table className="data-grid dense"><thead><tr>
                <th>Порог или запас</th><th>Ошибка подбора, м</th><th>MAE по найденным парам, м</th><th>Контактов</th>
              </tr></thead><tbody>{fit.scores.map(s => <tr key={s.value}>
                <td>{s.value === fit.best.value ? <b>{fmt(s.value, 6)}</b> : fmt(s.value, 6)}</td><td>{fmt(s.score, 2)}</td><td>{fmt(s.mae, 2)}</td><td>{s.pairs}</td>
              </tr>)}</tbody></table></div>
            </details>
          </>}
        </section>}
        <GwcWellHistory rows={rows} series={res.series} excluded={excluded} />
        {res.series.length > 0 && <div className="row" style={{ flexWrap: 'wrap', gap: 10 }}>
          {res.series.map((s, i) => <span key={s.key} className="small" title={s.formula}><span style={{ display: 'inline-block', width: 12, height: 12, background: colour(i), marginRight: 4 }} />{s.name}</span>)}
        </div>}
        <p className="muted small">Пар на графиках: {used.length}; исключено вручную: {rows.filter(r => off.includes(r.key) && r.delta !== null).length};
          не достигнут: {res.skipped['не достигнут'] || 0}; газа нет: {res.skipped['газа нет'] || 0}; нет модели: {res.skipped['нет модели'] || 0}.</p>
        {scatter && <ChartView chart={scatter} excludeMode={false} onExclude={() => {}} />}
        {bars && <ChartView chart={bars} excludeMode={false} onExclude={() => {}} />}
        <div style={{ overflowX: 'auto' }}><table className="data-grid dense pick"><thead><tr><th>В статистике</th><th>Модель · критерий</th><th>Скважина</th><th>Группа</th><th>Замер</th><th>Сезон</th><th>Срез модели</th><th>Шаг рестарта</th><th>Пачка</th><th>ГВК факт, м</th><th>ГВК модель, м</th><th>Δ, м</th><th>Статус</th></tr></thead>
          <tbody>{rows.map(r => <tr key={r.key} style={off.includes(r.key) ? { opacity: 0.5 } : undefined}>
            <td><input type="checkbox" disabled={r.delta === null} checked={r.delta !== null && !off.includes(r.key)} onChange={() => toggle(r.key)} aria-label="Учитывать в статистике" /></td>
            <td className="small">{r.series || '—'}</td>
            <td>{r.well}</td><td>{r.group || '—'}</td><td>{r.date}</td><td>{r.season || '—'}</td>
            <td title={r.slice_why}><PeriodDate value={r.slice} end={false} disabled={busy} onChange={v => setSlice(r, v ?? '')} />
              {slices[r.well + '|' + r.date] && <button disabled={busy} title="Вернуть подбор" onClick={() => setSlice(r, '')}>↺</button>}<span className="muted small"> {r.slice_why}</span></td>
            <td>{r.step_date || '—'}</td>
            <td>{r.pack}{r.label && r.label !== 'ГВК' ? ' (' + r.label + ')' : ''}</td><td className="num">{fmt(r.fact)}</td><td className="num">{fmt(r.model)}</td><td className="num">{fmt(r.delta)}</td><td className="small">{r.status}</td></tr>)}</tbody></table></div>
      </>}
    </section>
  )
}
