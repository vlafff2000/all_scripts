/** ГВК модели по всем скважинам модели («Карты», режим «все скважины модели», по умолчанию выключен).
 *  Числа приходят с сервера (/api/gis/model-wells); здесь — выбор способа и глубины, подсказки и невязка к ГИС.
 *  Подсказки не исключают скважину: исключает инженер вручную (клик по скважине). Только вычисления, без React. */
import type { GisValues } from './api'
import type { IsoPoint } from './model'

/** Скважина с газом в колонне: td/lo — по границе ячейки (сверху вниз / самый нижний газ), tdi/loi — по интерполяции Sg. */
export interface ModelWell { w: string; n: number | null; x: number; y: number; td: number; tdi: number; lo: number; loi: number; torn: boolean; edge: boolean; edge_td: boolean; edge_lo: boolean; cols: number }
export interface GisModelWells { dates: string[]; date: string; points: ModelWell[]; no_gas: string[]; ambiguous?: number[]; sgr_source: string; criterion: string; presets: { id: string; title: string }[]; model: string; note: string }

/** Способ контакта: сверху вниз (от кровли газа) или самый нижний газ; глубина: по границе ячейки или по интерполяции Sg. */
export type AwMode = 'td' | 'lo'
export type AwDepth = 'cell' | 'interp'

export const AW_MODES: [AwMode, string][] = [['td', 'ГВК: сверху вниз'], ['lo', 'ГВК: самый нижний газ']]
export const AW_DEPTHS: [AwDepth, string][] = [['cell', 'глубина по границе ячейки'], ['interp', 'глубина по интерполяции Sg']]

export function awValue(p: ModelWell, mode: AwMode, depth: AwDepth): number {
  return mode === 'td' ? (depth === 'cell' ? p.td : p.tdi) : (depth === 'cell' ? p.lo : p.loi)
}

/** Список исключённых скважин из настройки («12,GSP-3»): пробелы убираются, пустые элементы пропускаются. */
export function parseExcl(raw: string): Set<string> {
  return new Set(raw.split(',').map(s => s.trim()).filter(Boolean))
}

export function median(vs: number[]): number | null {
  if (!vs.length) return null
  const s = [...vs].sort((a, b) => a - b), n = s.length
  return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2
}

export interface AwPoint extends IsoPoint { w: string; n: number | null; torn: boolean; edge: boolean }

/** Отклонение значения от медианы соседей в радиусе `rad` (в координатах карты), м. Меньше трёх соседей — отклонения нет. */
export function awDeviation(pts: AwPoint[], rad: number): Map<string, number> {
  const out = new Map<string, number>()
  for (const p of pts) {
    const near = pts.filter(q => q !== p && Math.hypot(q.x - p.x, q.y - p.y) <= rad).map(q => q.v)
    if (near.length >= 3) out.set(p.w, p.v - (median(near) as number))
  }
  return out
}

/** Варианты критерия из строки настройки «sg_sgcr:0;0,1 | sg_threshold:0,01» → [пресет, [значения]] для /api/gis/model-wells-variants. */
/** «Посчитать по всем опциям»: каждый пресет критерия с несколькими значениями, 8 вариантов (не больше 12). */
export const ALL_CRITERION_SPEC = 'sg_threshold:0.01,0.05;sg_sgcr:0,0.05,0.1;sg_sgcr_margin:0.1;sw_swcr:0,0.05'

export function parseSpec(raw: string): [string, number[]][] {
  const out: [string, number[]][] = []
  for (const part of raw.split(';').map(s => s.trim()).filter(Boolean)) {
    const [id, vals = ''] = part.split(':').map(s => s.trim())
    const nums = vals.split(',').map(s => s.trim().replace(',', '.')).filter(Boolean).map(Number)
    if (!id || !nums.length || nums.some(n => !Number.isFinite(n))) throw new Error(`Вариант «${part}»: нужны пресет и числа через запятую, например «sg_sgcr:0;0,1»`)
    out.push([id, nums])
  }
  if (!out.length) throw new Error('Задайте хотя бы один вариант, например «sg_sgcr:0;0,1»')
  return out
}

export interface GisVariants { model: string; dates: string[]; date: string; presets: { id: string; title: string }[]; variants: { label: string; criterion: string; points: ModelWell[]; no_gas: string[]; sgr_source: string }[] }

export function medianSurveyDate(dates: Record<string, string>): string {
  const days = Object.values(dates).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d)).sort()
  return days.length ? days[Math.floor((days.length - 1) / 2)] : ''
}

export function modelContactPoints(data: GisModelWells | null, mode: AwMode, depth: AwDepth): AwPoint[] {
  return (data?.points ?? []).map(p => ({
    w: p.w, n: p.n, x: p.x, y: -p.y, v: awValue(p, mode, depth), torn: p.torn,
    edge: (mode === 'td' ? p.edge_td : p.edge_lo) ?? p.edge,
  })).filter(p => Number.isFinite(p.v))
}

export interface ContactPair { well: string; survey?: string; fact?: number; slice?: string; model?: number; delta?: number; note: string }

export function compareWells(fact: GisValues | null, data: GisModelWells | null, mode: AwMode, depth: AwDepth,
  factExcl: Set<string>, modelExcl: Set<string>): ContactPair[] {
  const points = modelContactPoints(data, mode, depth)
  const byWell = new Map(points.filter(p => p.n !== null).map(p => [String(p.n), p]))
  const ambiguous = new Set((data?.ambiguous ?? []).map(String))
  const dry = new Set((data?.no_gas ?? []).flatMap(w => {
    const number = w.match(/\d+/g)?.at(-1)
    return number ? [String(Number(number))] : []
  }))
  const derived = new Set(fact?.derived ?? [])
  const wells = new Set([...Object.keys(fact?.values ?? {}), ...byWell.keys(), ...dry])
  return [...wells].map(well => {
    const p = byWell.get(well)
    const observed = fact?.values[well]
    const note: string[] = []
    const mapped = p && !ambiguous.has(well) && !p.edge && !modelExcl.has(p.w) ? p.v : undefined
    if (observed === undefined) note.push('Нет фактической отбивки')
    else if (derived.has(well)) note.push('Факт рассчитан по альтитуде и глубине')
    if (factExcl.has(well)) note.push('Факт исключён')
    if (ambiguous.has(well)) note.push('Неоднозначный номер скважины в модели')
    else if (p?.edge) note.push('Газ у границы сетки')
    else if (p && modelExcl.has(p.w)) note.push('Модельная точка исключена')
    else if (p?.torn) note.push('Разрыв газонасыщенной колонки')
    else if (!p && dry.has(well)) note.push('В колоннах вскрытия нет газа по критерию')
    else if (!p) note.push('Нет модельной отбивки')
    const survey = fact?.dates[well]
    if (mapped !== undefined && survey && data?.date && survey !== data.date) {
      const days = (Date.parse(data.date) - Date.parse(survey)) / 86400000
      if (Number.isFinite(days)) note.push(`Срез на ${Math.abs(days)} сут. ${days < 0 ? 'раньше' : 'позже'} отбивки`)
    }
    const usable = factExcl.has(well) ? undefined : observed
    return { well, survey, fact: usable, slice: data?.date, model: mapped,
      delta: mapped !== undefined && usable !== undefined ? mapped - usable : undefined, note: note.join(' · ') }
  })
}

export function fmtResidual(rows: ContactPair[]): string {
  const ds = rows.flatMap(r => r.delta === undefined ? [] : [r.delta])
  if (!ds.length) return 'Нет сопоставимых пар.'
  const mean = (vs: number[]) => vs.reduce((a, b) => a + b, 0) / vs.length
  const fmt = (n: number) => n.toLocaleString('ru-RU', { maximumFractionDigits: 2 })
  return `Пар ${ds.length}. Смещение ${fmt(mean(ds))} м. MAE ${fmt(mean(ds.map(Math.abs)))} м. RMSE ${fmt(Math.sqrt(mean(ds.map(d => d * d))))} м.`
}
