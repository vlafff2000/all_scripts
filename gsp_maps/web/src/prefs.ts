export { pref, usePref, type Pref } from '../../../pxg_core/web-ui/pref'
import { pref } from '../../../pxg_core/web-ui/pref'

export type Theme = 'light' | 'dark' | 'system'
export const theme = pref<Theme>('gsp.theme', 'system', raw => (raw === 'dark' || raw === 'light' ? raw : 'system'))
export const paintMode = pref<'flow' | 'entry' | 'depth' | 'wf' | 'atlas' | 'model' | 'gis' | 'gdi' | 'ref'>('gsp.paint', 'flow', raw => (raw === 'wfall' ? 'wf' : ['entry', 'depth', 'wf', 'atlas', 'model', 'gis', 'gdi', 'ref'].includes(String(raw)) ? (raw as 'entry') : 'flow'))
/** Выбранный параметр Атласа («таблица|колонка») и агрегация; запоминаются между сеансами. */
export const atlasParam = pref<string>('gsp.atlasParam', '', raw => String(raw || ''))
/** Элемент конструкции скважины (колонна, НКТ, фильтр…) для глубин на карте; пусто — все элементы вместе. */
export const atlasElement = pref<string>('gsp.atlasElement', '', raw => String(raw || ''))
export const atlasAgg = pref<string>('gsp.atlasAgg', 'mean', raw => String(raw || 'mean'))
/** Размер окна «Вид карты» (px), если его растянули; null — размер по умолчанию. */
export const layersBox = pref<{ w: number; h: number } | null>('gsp.layersBox', null, raw => {
  const o = raw as { w?: unknown; h?: unknown } | null
  return o && Number.isFinite(Number(o.w)) && Number.isFinite(Number(o.h)) ? { w: Math.max(Number(o.w), 300), h: Math.max(Number(o.h), 240) } : null
})
/** ГИС и ГВК на карте: пачка, показатель, сезон, сезон для сравнения («Δ») и закреплённые инженером замеры («скважина:дата,…»). */
export const gisPack = pref<string>('gsp.gisPack', '', raw => String(raw || ''))
export const gisMetric = pref<string>('gsp.gisMetric', 'gvk_abs_m', raw => String(raw || 'gvk_abs_m'))
export const gisSeason = pref<string>('gsp.gisSeason', '', raw => String(raw || ''))
export const gisAgainst = pref<string>('gsp.gisAgainst', '', raw => String(raw || ''))
export const gisPins = pref<string>('gsp.gisPins', '', raw => String(raw || ''))
/** Изолинии ГИС: включены ли, шаг по значению («» — подобрать), радиус доверия в средних расстояниях между скважинами. */
/** Что показывать в режиме «ГИС и ГВК»: факт ГИС, ГВК модели из ГДМ или отклонение «модель − факт». */
export const gisSource = pref<'fact' | 'model' | 'delta'>('gsp.gisSource', 'fact', raw => (raw === 'model' || raw === 'delta' ? raw : 'fact'))
/** Кровля пласта из модели под изолиниями ГВК: включена ли, файл модели, номер слоя ячеек (0 — верхний активный), шаг изолиний. */
export const gisRoof = pref<boolean>('gsp.gisRoof', false)
export const gisRoofModel = pref<string>('gsp.gisRoofModel', '', raw => String(raw || ''))
export const gisRoofLayer = pref<string>('gsp.gisRoofLayer', '1', raw => String(raw ?? '1'))
export const gisRoofStep = pref<string>('gsp.gisRoofStep', '', raw => String(raw || ''))
/** Показывать ли наблюдательные скважины (вне групп) в режиме «ГИС и ГВК». */
export const gisObservers = pref<boolean>('gsp.gisObservers', true)
/** Показывать ли геофизические скважины (ГИС без перфораций) в режиме «ГИС и ГВК». */
export const gisGeophys = pref<boolean>('gsp.gisGeophys', true)
/** Контур ГВК по кровле: включён ли и поверхность ГВК (плоскость по скважинам или по скважинам как есть). */
export const gisGwc = pref<boolean>('gsp.gisGwc', false)
export const gisGwcMode = pref<'unified' | 'plane' | 'idw'>('gsp.gisGwcMode', 'unified', raw => (raw === 'idw' || raw === 'plane' ? raw : 'unified'))
/** Единый контур: σ (м, разность ГВК скважины с кровлью), степень близости, сглаживание (в средних расстояниях), радиус влияния (в них же),
 *  исключённые инженером скважины («12,GSP-3»). */
export const gisGwcPar = pref<{ sigma: number; power: number; smooth: number; reach: number }>('gsp.gisGwcPar', { sigma: 15, power: 2, smooth: 0.5, reach: 3 }, raw => {
  const o = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>, n = (k: string, d: number) => (Number.isFinite(Number(o[k])) && o[k] !== '' && o[k] !== null ? Number(o[k]) : d)
  return { sigma: Math.max(n('sigma', 15), 0.1), power: Math.max(n('power', 2), 0.5), smooth: Math.max(n('smooth', 0.5), 0), reach: Math.max(n('reach', 3), 0.1) }
})
export const gisGwcExcl = pref<string>('gsp.gisGwcExcl', '', raw => String(raw || ''))
export const gisIso = pref<boolean>('gsp.gisIso', true)
export const gisIsoStep = pref<string>('gsp.gisIsoStep', '', raw => String(raw || ''))
/** ГВК по всем скважинам модели (выключено по умолчанию): включено, модель, срез («» — последний шаг), способ и глубина,
 *  порог Sg, порог выброса (м от соседей), исключённые инженером скважины («12,GSP-3»). */
export const gisAllOn = pref<boolean>('gsp.gisAllOn', false)
export const gisAllModel = pref<string>('gsp.gisAllModel', '', raw => String(raw || ''))
export const gisAllDate = pref<string>('gsp.gisAllDate', '', raw => String(raw || ''))
export const gisAllMode = pref<'td' | 'lo'>('gsp.gisAllMode', 'td', raw => (raw === 'lo' ? 'lo' : 'td'))
export const gisAllDepth = pref<'cell' | 'interp'>('gsp.gisAllDepth', 'cell', raw => (raw === 'interp' ? 'interp' : 'cell'))
export const gisAllPreset = pref<string>('gsp.gisAllPreset', 'sg_sgcr', raw => String(raw || 'sg_sgcr'))
export const gisAllOutlier = pref<string>('gsp.gisAllOutlier', '10', raw => String(raw ?? '10'))
export const gisAllExcl = pref<string>('gsp.gisAllExcl', '', raw => String(raw || ''))
/** Несколько вариантов критерия сразу (изолинии разными цветами) и их набор, «пресет:значения;…». */
export const gisAllMulti = pref<boolean>('gsp.gisAllMulti', false)
export const gisAllSpec = pref<string>('gsp.gisAllSpec', 'sg_sgcr:0;0,1', raw => String(raw || 'sg_sgcr:0;0,1'))
export const gisIsoReach = pref<string>('gsp.gisIsoReach', '1.5', raw => String(raw || '1.5'))
export const modelKeyword = pref<string>('gsp.modelKeyword', 'WBHP', raw => String(raw || 'WBHP'))
export const modelAgg = pref<string>('gsp.modelAgg', 'mean', raw => String(raw || 'mean'))
export const sidebarCollapsed = pref<boolean>('gsp.sidebar.collapsed', false)

const media = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null
function apply() {
  const t = theme.get()
  const resolved = t === 'system' ? (media?.matches ? 'dark' : 'light') : t
  document.documentElement.dataset.theme = resolved
  document.documentElement.style.colorScheme = resolved
}
theme.subscribe(apply)
media?.addEventListener?.('change', apply)
apply()

export type PosMode = 'auto' | 'grid' | 'xy'
export const posMode = pref<PosMode>('gsp.pos', 'auto', raw => (raw === 'grid' || raw === 'xy' ? raw : 'auto'))
export const lastGsp = pref<string>('gsp.gsp', '')
export const lastKind = pref<string>('gsp.kind', 'Отбор')
export const sectors = pref<'months' | 'plain'>('gsp.sectors', 'months', raw => (raw === 'plain' ? 'plain' : 'months'))
export const showWater = pref<boolean>('gsp.water', true)
export const legendOpen = pref<boolean>('gsp.legend', false)
export const showShare = pref<boolean>('gsp.share', true)
export const fixedScale = pref<boolean>('gsp.fixed', true)
export const inspectorOpen = pref<boolean>('gsp.inspector', true)
export const bubbleScale = pref<number>('gsp.bubble.scale', 1, raw => { const v = Number(raw); return v >= 0.4 && v <= 2.5 ? v : 1 })
export const labelMode = pref<'num' | 'val' | 'none'>('gsp.labels', 'num', raw => (raw === 'val' || raw === 'none' ? raw : 'num'))
export const syncMaps = pref<boolean>('gsp.cmp.sync', true)
export const hideIdle = pref<boolean>('gsp.hideidle', false)
export const minValue = pref<number>('gsp.minvalue', 0, raw => { const v = Number(raw); return v >= 0 && v < 1e6 ? v : 0 })

/** За какие сезоны красить ввод и обводнённость: один (выбранный сверху), несколько отмеченных или все (среднее). */
export type SeasonScope = 'one' | 'pick' | 'all'
export const seasonScope = pref<SeasonScope>('gsp.scope', 'one', raw => (raw === 'pick' || raw === 'all' ? raw : 'one'))
export const pickedSeasons = pref<string[]>('gsp.picked', [], raw => (Array.isArray(raw) ? raw.map(String) : []))
export const tipMode = pref<'float' | 'dock'>('gsp.tipmode', 'dock', raw => (raw === 'float' ? 'float' : 'dock'))
export const SIDE_MIN = 260, SIDE_MAX = 760
export const sideWidth = pref<number>('gsp.sidew', 340, raw => { const v = Number(raw); return v >= SIDE_MIN && v <= SIDE_MAX ? v : 340 })
const applySide = () => { document.documentElement.style.setProperty('--side-w', sideWidth.get() + 'px') }
sideWidth.subscribe(applySide)
applySide()
export const spreadWells = pref<boolean>('gsp.spread', false)
/** Близкие скважины склеиваются в один круг со счётчиком; при приближении карты распадаются. */
export const clusterWells = pref<boolean>('gsp.cluster', true)
/** Красить круги цветом группы, когда на карте несколько ГСП. */
export const groupColoring = pref<boolean>('gsp.groupcolor', true)
/** Цвета маркера скважины: один (как раньше) или два — обод по одному набору (группа ГСП / пользовательская группа), заливка по другому; наборы меняются местами. */
/** Фонд целиком: все скважины рисуются одинаковыми закрашенными кругами независимо от работы в выбранном сезоне (размер не по расходу, простаивающие не прячутся). */
export const allWellsEqual = pref<boolean>('gsp.allwells', false)
/** «Условные обозначения» на карте: заголовок, названия наборов и строк инженер правит сам (пусто — по умолчанию), размер — множителем. */
export interface LegendText { title?: string; gsp?: string; cg?: string; items?: Record<string, string> }
export const LEGEND_DEFAULTS = { title: 'Условные обозначения', gsp: 'Группы ГСП', cg: 'Пользовательские группы' }
export const legendText = pref<LegendText>('gsp.legendtext', {}, raw => {
  const o = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
  const s = (v: unknown) => (typeof v === 'string' ? v : undefined)
  const items: Record<string, string> = {}
  if (o.items && typeof o.items === 'object') for (const [k, v] of Object.entries(o.items as object)) if (typeof v === 'string' && v.trim()) items[k] = v
  return { title: s(o.title), gsp: s(o.gsp), cg: s(o.cg), items }
})
export const legendScale = pref<number>('gsp.legendscale', 1, raw => { const x = Number(raw); return Number.isFinite(x) && x >= 0.6 && x <= 3 ? x : 1 })
export type MarkerColors = 'single' | 'rimGsp' | 'rimCustom'
export const markerColors = pref<MarkerColors>('gsp.markercolors', 'single', raw => (raw === 'rimGsp' || raw === 'rimCustom' ? raw : 'single'))
/** Опорная сетка на карте: список номеров скважин (по умолчанию таблица 1.2 отчёта АН-2025) и размер их маркера относительно фоновых скважин. */
export const refWells = pref<string>('gsp.refWells', '56, 83, 220, 182, 237, 264, 437, 520', raw => String(raw ?? ''))
/** Квадратная координатная сетка на фоне карты (по XY); выключена — остаётся только фон. */
export const mapGrid = pref<boolean>('gsp.mapgrid', true)
/** Видимость оформления карты; настройки действуют и при выгрузке SVG/PNG. */
export interface MapDecor { title: boolean; season: boolean; values: boolean; groups: boolean; coordinates: boolean; scale: boolean; north: boolean }
const defaultMapDecor: MapDecor = { title: true, season: true, values: true, groups: true, coordinates: true, scale: true, north: true }
export const mapDecor = pref<MapDecor>('gsp.mapDecor', defaultMapDecor, raw => {
  const o = raw && typeof raw === 'object' ? raw as Partial<MapDecor> : {}
  return Object.fromEntries(Object.entries(defaultMapDecor).map(([key, fallback]) => [key, typeof o[key as keyof MapDecor] === 'boolean' ? o[key as keyof MapDecor] : fallback])) as unknown as MapDecor
})
export const refSize = pref<number>('gsp.refSize', 2, raw => { const v = Number(raw); return v >= 1 && v <= 8 ? v : 2 })

/** Режим «ГДИ на опорную точку»: приведение к опорной ΔP² (q) или к опорному расходу (dp2), своё опорное значение («» — из данных), сезон исследований. */
export const gdiMode = pref<'q' | 'dp2'>('gsp.gdiMode', 'q', raw => (raw === 'dp2' ? 'dp2' : 'q'))
export const gdiRef = pref<string>('gsp.gdiRef', '', raw => String(raw ?? ''))
export const gdiSeason = pref<string>('gsp.gdiSeason', '', raw => String(raw || ''))
/** Подписи скважин: шрифт («» — по умолчанию), множитель размера и свой цвет («» — автоматически). */
export const labelFont = pref<string>('gsp.labelFont', '', raw => String(raw || ''))
export const labelSize = pref<number>('gsp.labelSize', 1, raw => { const v = Number(raw); return v >= 0.5 && v <= 2.5 ? v : 1 })
export const labelColor = pref<string>('gsp.labelColor', '', raw => (/^#[0-9a-f]{6}$/i.test(String(raw)) ? String(raw) : ''))

export const slice670 = pref<boolean>('gsp.slice670', true)
export const pressureHorizon = pref<string>('gsp.pressureHorizon', '')
export const pressureDay = pref<string>('gsp.pressureDay', '')
export const pressureWindow = pref<string>('gsp.pressureWindow', '0')
