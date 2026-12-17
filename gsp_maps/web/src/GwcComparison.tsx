import { useMemo, useState } from 'react'
import { Tables } from '../../../pxg_core/web-ui/table/Tables'
import { tableOf, type ColumnSpec } from '../../../pxg_core/web-ui/table/tableBuild'
import type { GisCatalog, GisValues } from './api'
import { compareWells, fmtResidual, type AwMode, type AwDepth, type GisModelWells } from './allWells'

export interface ContactPeriod { season: string; cutoff: string; modelDay: string }
export interface ContactComparison extends ContactPeriod {
  primaryFact: GisValues | null; primaryCutoff: string; auto: boolean
  fact: GisValues | null; model: GisModelWells | null; busy: boolean; error: string
  onCutoff: (day: string) => void; onPeriod: (period: ContactPeriod) => void; focus: (well: number) => void
}

export const CONTACT_COLORS = { fact: '#0c93bf', model: '#e86a17', earlierFact: '#9063d1', earlierModel: '#14a382' }

export function ContactComparisonControls({ data, catalog, pack, primary, mode, depth, factExcl, modelExcl,
  showResidual, setShowResidual }: {
  data: ContactComparison; catalog: GisCatalog; pack: string; primary: GisModelWells | null
  mode: AwMode; depth: AwDepth; factExcl: Set<string>; modelExcl: Set<string>
  showResidual: boolean; setShowResidual: (enabled: boolean) => void
}) {
  const [query, setQuery] = useState('')
  const [pairsOnly, setPairsOnly] = useState(false)
  const { primaryFact, fact, model, season, cutoff, modelDay, onPeriod } = data
  const rows = useMemo(() => compareWells(primaryFact, primary, mode, depth, factExcl, modelExcl),
    [primaryFact, primary, mode, depth, factExcl, modelExcl])
  const reference = useMemo(() => compareWells(fact, model, mode, depth, factExcl, modelExcl),
    [fact, model, mode, depth, factExcl, modelExcl])
  const table = useMemo(() => {
    const first = new Map(rows.map(r => [r.well, r]))
    const second = new Map(reference.map(r => [r.well, r]))
    const wells = [...new Set([...first.keys(), ...second.keys()])].filter(w => w.includes(query.trim()) &&
      (!pairsOnly || first.get(w)?.delta != null || second.get(w)?.delta != null))
    wells.sort((a, b) => (Math.abs(first.get(b)?.delta ?? 0) - Math.abs(first.get(a)?.delta ?? 0)) || Number(a) - Number(b))
    const columns: ColumnSpec[] = ['Скважина', 'Дата отбивки', ['Факт, м а.о.', 'number', 2], 'Срез модели',
      ['Модель, м а.о.', 'number', 2], ['Модель − факт, м', 'number', 2], 'Примечание']
    if (season) columns.push('Дата второй отбивки', ['Факт 2, м а.о.', 'number', 2], 'Срез модели 2',
      ['Модель 2, м а.о.', 'number', 2], ['Модель 2 − факт 2, м', 'number', 2],
      ['Факт 1 − факт 2, м', 'number', 2], ['Модель 1 − модель 2, м', 'number', 2], 'Примечание 2')
    const summary = fmtResidual(rows) + (season ? ' Второй период. ' + fmtResidual(reference) : '')
    return tableOf('gwc-spatial-comparison', 'Сопоставление ГВК по скважинам', columns, wells.map(w => {
      const a = first.get(w), b = second.get(w)
      return [w, a?.survey, a?.fact, a?.slice, a?.model, a?.delta, a?.note, ...(season ? [
        b?.survey, b?.fact, b?.slice, b?.model, b?.delta, a?.fact != null && b?.fact != null ? a.fact - b.fact : null,
        a?.model != null && b?.model != null ? a.model - b.model : null, b?.note,
      ] : [])].map(value => value ?? null)
    }), summary)
  }, [rows, reference, season, pairsOnly, query])
  return <details className="gis-pin">
    <summary>Сопоставить даты и посмотреть отклонения</summary>
    <div className="gis-pin">
      <label title="Последняя отбивка каждой скважины в выбранном сезоне на эту дату или раньше">
        Факт 1 по дату <input type="date" value={data.primaryCutoff} onChange={e => data.onCutoff(e.target.value)} />
      </label>
      <label>Сезон для сравнения <select value={season} onChange={e => onPeriod({ season: e.target.value, cutoff: '', modelDay: '' })}>
        <option value="">Не выбран</option>
        {catalog.seasons.filter(s => catalog.contacts?.some(c => c.pack === pack && c.season === s.key)).map(s => <option key={s.key}>{s.key}</option>)}
      </select></label>
      {season && <>
        <label>Факт 2 по дату <input type="date" value={cutoff} onChange={e => onPeriod({ season, cutoff: e.target.value, modelDay: '' })} /></label>
        <label>Срез модели 2 <select value={modelDay} onChange={e => onPeriod({ season, cutoff, modelDay: e.target.value })}>
          <option value="">Авто{model?.date ? ' · ' + model.date : ''}</option>
          {(primary?.dates ?? model?.dates ?? []).map(day => <option key={day}>{day}</option>)}
        </select></label>
        {data.busy && <span role="status">Читаю данные второго периода…</span>}
        {data.error && <span className="warning">{data.error}</span>}
        {model?.note && <span className="muted">{model.note}</span>}
        {fact?.warnings.map(w => <span key={w} className="warning">{w}</span>)}
        <span className="muted"><b style={{ color: CONTACT_COLORS.earlierFact }}>Фиолетовый</b> — факт 2. <b style={{ color: CONTACT_COLORS.earlierModel }}>Зелёный</b> — модель 2.</span>
      </>}
      <label className="check"><input type="checkbox" checked={showResidual} onChange={e => setShowResidual(e.target.checked)} />
        Показать на карте отклонения первого периода</label>
      {showResidual && <span className="muted">Красный — ГВК модели выше факта. Синий — ниже. Размер кольца зависит от |Δ|. Изолинии строятся внутри сети парных скважин.</span>}
      <input type="search" value={query} onChange={e => setQuery(e.target.value)} placeholder="Номер скважины" aria-label="Поиск скважины в сопоставлении ГВК" />
      <label className="check"><input type="checkbox" checked={pairsOnly} onChange={e => setPairsOnly(e.target.checked)} /> Только совпавшие пары</label>
      <Tables scope="maps-gwc-comparison" tables={[table]} onRow={(_, index) => data.focus(Number(table.rows[0][index]))} />
    </div>
  </details>
}
