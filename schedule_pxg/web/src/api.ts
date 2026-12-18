import { saveBlobAs } from '../../../pxg_core/web-ui/desktopDownload'
import { openFilePicker } from '../../../pxg_core/web-ui/FilePicker'
export interface Template {
  name: string; sheet: string | number | null; header_row: number
  well: string; date: string; rate: string; hourly: string; hours: string; kind: string; group: string; kind_default: string; unit: string; layout?: string
}
export interface AppState { folder: string; project: string; templates: Template[]; units: string[]; kinds: string[]; techmaps: TechMapInfo[]; scenarios: ScenarioInfo[]; pzrg_window?: { lo: number; hi: number } }
export interface ScenarioInfo { name: string; parent: string | null; note: string; percent: number; seasons: number; results?: string }
export type StrategyTable = Record<string, Record<string, number>>
export interface Season { year: number; techmap: string; percent: number; label: string; volumes?: StrategyTable }
export interface ScenarioValues {
  calendar: Season[]; grid: { step: string; periods: [string, string][]; cuts: string[] }; control: { mode?: string; level?: string; limits?: unknown[] }
  outages: unknown[]; percent: number; tolerance: number; decimals: number; note: string
}
export interface ScenarioView {
  name: string; parent: string | null; values: ScenarioValues; origin: Record<string, string>; children: string[]; notes: string[]
  diff: { field: string; label: string; parent: unknown; own: unknown }[]; fields: Record<string, string>
}
export interface BuildView {
  seasons: { techmap: string; year: number; percent: number; from: string; to: string; steps: number; over: number; strategy?: boolean }[]
  gaps: { from: string; to: string; days: number }[]; notes: string[]; stitch: string[]; steps: number; over: number; rows: number; shares: string
}
export interface TechMapInfo { name: string; kind: string; months: string[]; groups: number; total: number; source: string }
export interface TechMapData {
  name: string; kind: string; months: string[]; days: Record<string, number>; volumes: Record<string, Record<string, number>>
  wells: Record<string, number>; totals: Record<string, number>; source: string
}
export interface TechMapView { techmap: TechMapData; summary: string; issues: { level: string; message: string }[]; kinds: string[] }
export interface Preview {
  sheets: string[]; sheet: string; rows: string[][]; headerRow: number; columns: string[]
  suggest: Record<'well' | 'date' | 'rate' | 'hourly' | 'hours' | 'kind' | 'group', string>; unit: string; total: number; format: string | null
}
export interface Trial {
  groups?: { wells: number; groups: number }
  rows: number; wells: number; from: string; to: string; kinds: Record<string, number>
  sample: [string, string, number | null, number | null, string][]; issues: { level: string; message: string }[]; summary: string
}

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init)
  const body = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(body.error || 'Ошибка сервера (' + r.status + ')')
  return body as T
}
const post = (body: unknown): RequestInit => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

export const getState = () => call<AppState>('/api/state')
export const getPreview = (path: string, sheet?: string, headerRow?: number) => {
  const q = new URLSearchParams({ path })
  if (sheet) q.set('sheet', sheet)
  if (headerRow !== undefined) q.set('headerRow', String(headerRow))
  return call<Preview>('/api/preview?' + q)
}
export const runTrial = (path: string, template: Template) => call<Trial>('/api/trial', post({ path, template }))
export const saveTemplate = (template: Template) => call<AppState>('/api/template', post({ template }))
export const deleteTemplate = (name: string) => call<AppState>('/api/template/delete', post({ name }))
// Свой проводник вместо окна Tk; результат того же вида, пустой путь — отмена.
export const pickFile = async (start: string, filter?: string) => ({ path: (await openFilePicker({ start, filter })) || '' })
export const readTechMap = (path: string, name: string, kind: string) => call<TechMapView>('/api/techmap/read', post({ path, name, kind }))
export const getTechMap = (name: string) => call<TechMapView>('/api/techmap?name=' + encodeURIComponent(name))
export const saveTechMap = (techmap: TechMapData, overwrite: boolean) => call<AppState>('/api/techmap/save', post({ techmap, overwrite }))
export const deleteTechMap = (name: string) => call<AppState>('/api/techmap/delete', post({ name }))

export const getScenario = (name: string) => call<ScenarioView>('/api/scenario?name=' + encodeURIComponent(name))
export const createScenario = (name: string, parent: string | null, values?: Partial<ScenarioValues>) => call<AppState>('/api/scenario/create', post({ name, parent, values }))
export const setScenario = (name: string, key: string, value: unknown) => call<AppState>('/api/scenario/set', post({ name, key, value }))
export const inheritScenario = (name: string, key: string) => call<AppState>('/api/scenario/inherit', post({ name, key }))
export const reparentScenario = (name: string, parent: string | null) => call<AppState>('/api/scenario/reparent', post({ name, parent }))
export const deleteScenario = (name: string) => call<AppState>('/api/scenario/delete', post({ name }))
export const percentBranches = (parent: string, percents: number[]) => call<AppState>('/api/scenario/percents', post({ parent, percents }))
export const expandPattern = (pattern: string[], firstYear: number, untilYear: number) =>
  call<{ calendar: Season[] }>('/api/scenario/pattern', post({ pattern, firstYear, untilYear }))
export const buildScenario = (name: string) => call<BuildView>('/api/scenario/build?name=' + encodeURIComponent(name))
export const scheduleUrl = (name: string) => '/api/scenario/schedule?name=' + encodeURIComponent(name)

export interface AvgWell {
  well: string; group: string; advice: number[] | null; adviceBy: string; choice: number[] | null; chosen: number[] | null
  excluded: number[]; manual: number; holdout: number | null
}
export interface AvgView {
  kind: string; months: string[]; years: number[]; skippedYears: number[]; combos: string[]; wells: AvgWell[]
  heat: { well: string; values: (number | null)[] }[]; groups: Record<string, Record<string, Record<string, { share: number | null; manual: boolean }>>>
  sums: Record<string, Record<string, number | null>>; exclusions: { well: string; year: number; reason: string; auto: boolean }[]
  unknown: string[]; params: AvgParams; sources: string[]
}
export interface AvgWellView {
  well: string; group: string; months: string[]; years: number[]; byYear: Record<string, (number | null)[]>; mean: (number | null)[]
  chosen: number[] | null; manual: Record<string, number>; autoExcluded: Record<string, string>; autoMonths: Record<string, string[]>
  table: { years: string; n: number; holdout: number | null; closeness: number | null; stability: number | null; advice: boolean; chosen: boolean }[]
}
const avgBody = (kind: string, rest: object) => post({ kind, ...rest })
export const getAveraging = (kind: string) => call<AvgView>('/api/averaging?kind=' + encodeURIComponent(kind))
export const getAveragingWell = (kind: string, well: string) => call<AvgWellView>('/api/averaging/well?kind=' + encodeURIComponent(kind) + '&well=' + encodeURIComponent(well))
export interface AvgStatus {
  kind: string; files: number; paths: string[]; template: string; wells: number; groups: number; withoutGroup: number; months: string[]
  reference: boolean; seasons: number[]; problem: '' | 'files' | 'techmap' | 'columns' | 'wells' | 'seasons'; error?: string; rows?: number
  params: AvgParams; methods: string[]
}
export interface AvgParams { max_years: number; last_k: number; metric: string; mode: 'day' | 'month'; seasons: number[]; method: string }
export interface AvgDaily {
  kind: string; seasons: number[]; days: number; method: string; dates?: string[]
  groups: Record<string, { wells: Record<string, (number | null)[]>; filled: { day: number; date: string; how: string }[] }>
  summary: { filled?: number; by?: Record<string, number> }; notes: string[]
}
export const getAvgStatus = (kind: string) => call<AvgStatus>('/api/averaging/status?kind=' + encodeURIComponent(kind))
export const getAvgDaily = (kind: string) => call<AvgDaily>('/api/averaging/daily?kind=' + encodeURIComponent(kind))
export const setAvgParams = (kind: string, params: Partial<AvgParams>) => call<unknown>('/api/averaging/params', avgBody(kind, { params }))
export const avgChoose = (kind: string, well: string, combo: number[] | null) => call<AvgView>('/api/averaging/choose', avgBody(kind, { well, combo }))
export const avgAdvice = (kind: string, wells?: string[]) => call<AvgView>('/api/averaging/advice', avgBody(kind, { wells }))
export const avgExclude = (kind: string, well: string, year: number, on: boolean) => call<AvgView>('/api/averaging/exclude', avgBody(kind, { well, year, on }))
export const avgManual = (kind: string, well: string, month: string, share: number | null) => call<AvgView>('/api/averaging/manual', avgBody(kind, { well, month, share }))

export interface ChartSeries { key: string; label: string; kind: string; season: string; total: number; steps: [string, string, number, number, number, number | null][] }
export interface ChartsView {
  by: string; target: string; unit: string; scenarios: { name: string; series: ChartSeries[]; notes: string[] }[]
  totals: { scenario: string; label: string; kind: string; total: number }[]; targets: { groups: string[]; wells: string[] }
}
export const getCharts = (names: string[], by: string, target: string) =>
  call<ChartsView>('/api/charts?' + new URLSearchParams({ names: names.join('|'), by, target }))

export interface HistoryBody {
  mode: 'daily' | 'dates'; files?: string[]; dates?: string; periods?: string; pzrg_file?: string; split?: Record<string, string[]>; stitch?: string; window_lo?: string; window_hi?: string
  seasons?: number[]; date_from?: string; date_to?: string
}
export interface HistorySeason { id: number; kind: string; start: string; end: string; days: number; label: string }
export const getHistorySeasons = (b: HistoryBody) => call<{ seasons: HistorySeason[]; notes: string[] }>('/api/history/seasons', post(b))
export interface HistoryLogRow {
  start: string; end: string; method: string; pzrg: number; coef: number; total_after: number; discrepancy: number; category: number; comment: string; unallocated: number; lo: number; hi: number
}
export interface ResidualRow { date: string; kind: string; pzrg: number; wells: number; residual: number; pct: number; pct3: number; hint: string }
export interface ResidualView {
  summary: { days: number; median: number; spread: number; over: number; shift: number; verdict: string }; rows: ResidualRow[]; shown: number; total: number
}
export interface HistoryView {
  mode: string; steps: number; kinds: Record<string, number>; notes: string[]; from: string; to: string; sources: string[]
  correction: { periods: number; corrected: number; skipped: number; worst: number; unallocated: number; by_method: Record<string, number> } | null
  window: { lo: number; hi: number } | null; residual: ResidualView | null
  log: HistoryLogRow[]; stitch: string[]; table: [string, string, string, number, number, number][]; volumes: Record<string, number>
}
export const runHistory = (b: HistoryBody) => call<HistoryView>('/api/history', post(b))
/** Запрос файла: при ошибке сервера - текст из его ответа (JSON с полем error). */
async function fetchFile(url: string, b: object): Promise<Response> {
  const r = await fetch(url, post(b))
  if (!r.ok) throw new Error(((await r.json().catch(() => ({}))) as { error?: string }).error || 'Ошибка сервера (' + r.status + ')')
  return r
}
async function download(url: string, b: object, fallback: string) {
  const r = await fetchFile(url, b)
  await saveBlobAs(await r.blob(), fallback)
}
export const downloadHistorySchedule = (b: HistoryBody) => download('/api/history/schedule', b, 'schedule_history.inc')
export const downloadHistoryResidual = (b: HistoryBody) => download('/api/history/residual', b, 'residual_by_day.csv')
export const downloadHistoryLog = (b: HistoryBody) => download('/api/history/log', b, 'correction_log_periods.csv')

export interface StrategyView {
  index: number; year: number; techmap: string; kind: string; months: string[]; days: Record<string, number>; groups: string[]
  base: StrategyTable; table: StrategyTable; custom: boolean; percent: number
  totals: { groups: Record<string, number>; months: Record<string, number>; season: number }
  base_totals: { groups: Record<string, number>; months: Record<string, number>; season: number }
  changes: { months: Record<string, number>; season: number }
  target: number; residual: number; percents: Record<string, number>; locks: [string, string][]
}
export interface StrategyExtra { group?: string; month?: string; value?: number; groups?: string[]; months?: string[]; mode?: string }
export interface CopyReport { index: number; year: number; techmap: string; moved: number; skipped: string[]; delta: number; message: string }
export const getStrategy = (name: string, index: number) => call<StrategyView>('/api/strategy?name=' + encodeURIComponent(name) + '&index=' + index)
export const strategyOp = (name: string, index: number, table: StrategyTable, op: string, extra: StrategyExtra = {},
  locks: [string, string][] = [], target?: number) =>
  call<StrategyView>('/api/strategy/op', post({ name, index, table, op, locks, target, ...extra }))
export const saveStrategy = (name: string, index: number, table: StrategyTable | null, all: boolean, locks: [string, string][] = []) =>
  call<AppState>('/api/strategy/save', post({ name, index, table, all, locks }))
export const copyStrategy = (name: string, index: number, table: StrategyTable, locks: [string, string][], targets: number[]) =>
  call<AppState & { report: CopyReport[] }>('/api/strategy/copy', post({ name, index, table, locks, targets }))
export const loadStrategy = (name: string, path: string) => call<{ state: AppState; report: string[] }>('/api/strategy/load', post({ name, path }))
export const downloadStrategy = (name: string) => download('/api/strategy/xlsx', { name }, 'strategy.xlsx')
export interface SourcesView {
  sources: { flows?: { paths: string[]; template: string; kind_default: string }; groups?: { mode: 'file' | 'column'; path: string }; daily_total?: { path: string; unit: string }; gis?: { folder?: string; perf_file?: string; perf_model?: string; perf_data_dir?: string } }
  wells: number; groups: number; withoutGroup: number; techmaps: number
  daily: { days: number; from: string; to: string; error?: string } | null
}
export interface SourcesCheck extends SourcesView { summary: string; issues: { level: string; message: string; well: string }[] }
export const getSources = () => call<SourcesView>('/api/sources')
export const setSources = (body: { flows?: { paths: string[]; template?: string; kind_default?: string }; groups?: { mode: string; path: string }; daily_total?: { path: string; unit: string }; gis?: { folder: string; perf_file: string; perf_model?: string; perf_data_dir?: string } }) =>
  call<SourcesView>('/api/sources/set', post(body))
export const buildSources = () => call<SourcesCheck>('/api/sources/build', post({}))
/** Папка выгрузок Базы ПХГ: сервер находит базу расходов по имени и ставит её источником. */
export const sourcesFromFolder = (folder: string) => call<SourcesView & { found: string[] }>('/api/sources/folder', post({ folder }))
export const pickFiles = async (start: string) => ((await openFilePicker({ start, mode: 'files' })) || '').split('\n').filter(Boolean)
export const pickFolder = async (start: string) => (await openFilePicker({ start, mode: 'folder' })) || ''

export interface ResultsInfo {
  model: string; path: string; files: Record<string, string>; missing: string[]; start: string | null; end: string | null; steps: number
  vectors: { keyword: string; label: string; unit: string; objects: number }[]
}
export interface ModelEntry { id: string; name: string; folder: string; files: string[]; summary: boolean; indicators: boolean; missing: string[]; selected: boolean; data_path?: string; result_id?: string; problem?: string }
export interface ModelsView { folders: string[]; models: ModelEntry[]; unavailable?: string[] }
export interface IndicatorRow { date: string; gas_pore_volume: number; cells: number; columns: number; gwc_min: number | null; gwc_mean: number | null; gwc_mean_area: number | null; gwc_max: number | null }
export const getModels = () => call<ModelsView>('/api/models')
export const setModelFolders = (folders: string[]) => call<ModelsView>('/api/models/folders', post({ folders }))
export const setModelDataFile = (path: string, remove = false) => call<ModelsView>('/api/models/data-file', post({ path, remove }))
export const setModelSelection = (selected: string[]) => call<ModelsView>('/api/models/select', post({ selected }))
export const getResults = (model: string) => call<ResultsInfo>('/api/results?' + new URLSearchParams({ model }))
/** Сравнение моделей по давлению замерного фонда (см. schedule_pxg/model_compare.py). */
export interface PressureStat { n: number; mean: number | null; mean_abs: number | null; max_abs: number | null; wells: Record<string, Omit<PressureStat, 'wells'>> }
export interface PressureModelCell { value: number | null; diff: number | null; gap_days: number | null; hint: string }
export interface PressureRow { key: string; well: string; date: string; fact: number | null; excluded: boolean; hint: string; models: Record<string, PressureModelCell> }
export interface PressureCompare { keyword: string; tolerance_days: number; models: string[]; rows: PressureRow[]; stats: Record<string, PressureStat>; excluded_count: number }
export const comparePressure = (b: unknown) => call<PressureCompare>('/api/results/compare/pressure', post(b))
/** Динамика показателя по датам у каждой модели (см. schedule_pxg/model_compare.py: dynamics). */
export interface DynamicsPoint { date: string; value: number; diff_to_base: number | null }
export interface Dynamics { key: string; base: string | null; models: string[]; series: Record<string, { points: DynamicsPoint[]; change: { from: string; to: string; delta: number; percent: number } | null }> }
export const compareVolume = (b: unknown) => call<{ volume: Dynamics; gwc: Dynamics; notes: string[] }>('/api/results/compare/volume', post(b))
export const getResultSeries = (model: string, keyword: string, objects: string[]) =>
  call<{ keyword: string; series: Record<string, { dates: string[]; values: number[] }> }>('/api/results/series?' + new URLSearchParams({ model, keyword, objects: objects.join('|') }))
/** Критерий газа для ГВК по модели: логика «sg» | «sg_sgcr» | «sw_swcr», порог/запас value, SGCR без INIT fallback (см. tnav_results.gwc_criterion). */
export interface CriterionCfg { logic: string; value: number; fallback: number }
export interface CriterionPreset extends CriterionCfg { id: string; title: string; formula: string }
export const getCriterionPresets = () => call<{ presets: CriterionPreset[] }>('/api/criterion/presets')
const criterionParam = (c?: CriterionCfg) => (c ? JSON.stringify(c) : '')
export const getIndicators = (model: string, sg: string, dates: string[], criterion?: CriterionCfg) =>
  call<{ rows: IndicatorRow[]; notes: string[] }>('/api/results/indicators?' + new URLSearchParams({ model, sg, dates: dates.join('|'), criterion: criterionParam(criterion) }))
export interface WellGwcRow { well: string; date: string; columns: number; cell_top_down: number | null; interp_top_down: number | null; cell_lowest: number | null; interp_lowest: number | null; torn: boolean; at_grid_edge: boolean }
export const getWellGwc = (model: string, sgr: string, dates: string[], wells: string[], criterion?: CriterionCfg) =>
  call<{ rows: WellGwcRow[]; notes: string[]; sgr_source: string; wells: string[] }>('/api/results/wellgwc?' + new URLSearchParams({ model, sgr, dates: dates.join('|'), wells: wells.join('|'), criterion: criterionParam(criterion) }))

export const getResultsReport = (path: string, kind: 'model' | 'restart') =>
  call<{ text: string }>('/api/results/report?' + new URLSearchParams({ path, kind }))

export interface QualityRow { id: string; dataset: string; well: string; date: string; kind: string; check: string; level: string; value: string; details: string; excluded: boolean }
export interface QualityView {
  jump: number; total: number; errors: number; excluded: number; shown: number; datasets: Record<string, string>
  summary: { dataset: string; check: string; level: string; count: number }[]; rows: QualityRow[]
  excludedRows: { id: string; dataset: string; well: string; date: string; kind: string }[]
}
export const getQuality = (jump: number) => call<QualityView>('/api/quality?jump=' + jump)
export const excludeRows = (b: { ids?: string[]; level?: string; check?: string; dataset?: string; jump?: number; on?: boolean; all_restore?: boolean }) =>
  call<{ changed: number; excluded: number }>('/api/quality/exclude', post(b))

export interface GroupMapRow { key: string; techmaps: string[]; volume: number; group: string | null; source: 'auto' | 'manual' | 'none'; wells: number }
export interface GroupMap { rows: GroupMapRow[]; groups: { group: string; wells: number }[]; unused: string[] }
export const getGroupMap = () => call<GroupMap>('/api/groupmap')
export const setGroupMap = (key: string, group: string) => call<GroupMap>('/api/groupmap/set', post({ key, group }))

// ───── Адаптация по ГДИ ─────
export interface AdaptConfig {
  strategy: string; inflow: string; objective: string; pi_mult_bounds: [number, number]; dfac_bounds: [number, number]
  r2_ok: number; min_regimes: number; bad_gdi_policy: string; qc_enabled: boolean; n_starts: number; include_only_ok: boolean; all_dates?: boolean; include_sequential?: boolean
  well_bounds?: Record<string, { pi_mult_bounds?: [number, number]; dfac_bounds?: [number, number] }> | null
  [k: string]: unknown
}
export interface AdaptSettings { p_units: string; q_units: string; min_status: string; max_age_years: number | null; from_date: string | null
  date_fix: boolean; date_fix_window: number; date_fix_tol: number; date_fix_ref: string; date_keep: string[]
  mode_review: 'recommended' | 'all'; mode_threshold: number; mode_order: boolean; mode_overrides: Record<string, string> }
export interface AdaptState {
  config: AdaptConfig; settings: AdaptSettings; p_units: string[]; q_units: string[]
  db: string; sheet: string; cols: Record<string, string>; saved_settings: Partial<AdaptSettings>; saved_config: Partial<AdaptConfig>
  overrides: Record<string, boolean>; study_overrides: Record<string, boolean>; scenario: string; kit: string; scenarios: { name: string; path: string }[]
}
export interface AdaptColumns { columns: string[]; detected: Record<string, string>; rows: number }
export interface AdaptRow {
  well: string; model: string; n_studies: number; n_usable: number; date: string; status: string; age_years: number | null
  a: number | null; b: number | null; n_regimes: number; note: string; include: boolean; auto: boolean; manual: number
}
/** Исследование ГДИ: заключение программы и решение инженера (manual: null - не трогали, true - взять, false - не брать). */
export interface AdaptMode {
  number: number; q: number | null; reservoir: number | null; bottom: number | null; dp2: number | null
  branch: string; decision: string; residual_pct: number | null; notes: string[]; included: boolean
}
export interface AdaptStudy {
  modes: AdaptMode[]; modes_manual: string;
  well: string; model: string; date: string; key: string; status: string; reasons: string; warnings: string; n_regimes: number
  a: number | null; b: number | null; auto: boolean; manual: boolean | null; use: boolean; selected: boolean
}
/** Проверка даты ГДИ по давлению: fixed - дата исправлена, ambiguous - подходящих дат несколько, none - подходящей даты в окне нет. */
export interface AdaptDateFix { well: string; date: string; status: string; new_date: string; shift_days: number; p_gdi: number | null; p_model: number | null; reason: string }
export interface AdaptSelection {
  rows: AdaptRow[]; model_only: string[]; notes: string[]; cols: Record<string, string>; studies: AdaptStudy[]; date_fixes?: AdaptDateFix[]
  counts: { wells_db: number; included: number; no_model: number; all_bad: number; old: number; model_only: number; manual: number; studies_total: number; studies_included: number; date_fixed?: number }
}
export interface AdaptRequest {
  db: string; sheet?: string; cols?: Record<string, string>; settings: Partial<AdaptSettings>; config: Partial<AdaptConfig>
  overrides: Record<string, boolean>; study_overrides: Record<string, boolean>; scenario: string
}
export const getAdapt = () => call<AdaptState>('/api/adapt')
export const getAdaptColumns = (path: string, sheet = '') => call<AdaptColumns>('/api/adapt/columns?' + new URLSearchParams({ path, sheet }))
export interface AdaptAssessmentResult {
  model: string; sources: Record<string, string[]>; summary_error: string; required: string[]; max_shift_days: number
  rows: { well: string; model_well: string; date: string; step: string; shift_days: number | null; source: string
    status: string; metric: string; error: number | null; threshold: number; notes: string[]
    points: { q: number | null; model: number | null; reference: number | null; error: number | null }[] }[]
}
export const adaptAssessment = (body: AdaptRequest, metric: string, threshold: number, snapshots: string) =>
  call<AdaptAssessmentResult>('/api/adapt/assessment', post({ ...body, metric, threshold, assessment_snapshots: snapshots }))
export const adaptSelect = (b: AdaptRequest) => call<AdaptSelection>('/api/adapt/select', post(b))
/** Подтверждение по исследованию ГДИ: прогнано ли на модели и настроилась ли скважина. */
export interface AdaptVerifyRow {
  well: string; date: string; date_orig: string; ran_on_model: boolean; status: string; reason: string; err_pct: number | null
  threshold_pct: number | null; iteration: number | null; pi_mult: number | null
  regimes: { q: number | null; dep_gdi: number | null; dep_model: number | null; err_pct: number | null; modeled: boolean
    q_model?: number | null; dp2_curve?: number | null; err_curve_pct?: number | null
    p_res_gdi: number | null; bhp_gdi: number | null; p_res_model: number | null; bhp_model: number | null
    dep_model_before: number | null; p_res_model_before: number | null; bhp_model_before: number | null }[]
}
export interface AdaptVerify { rows: AdaptVerifyRow[]; summary: Record<string, number>; xlsx: string; workdir: string }
export const adaptVerify = (b: AdaptRequest) => call<AdaptVerify>('/api/adapt/verify', post(b))
export const adaptKit = (b: AdaptRequest & { out: string }) => call<{ folder: string; wells: string[]; files: string[]; code: string }>('/api/adapt/kit', post(b))

export interface AdaptResultRow {
  well: string; date: string; source: string; qc: string; n_regimes: number
  pi_mult: number | null; pi_lo: number | null; pi_hi: number | null; d: number | null; old_d: number | null
  r2_old: number | null; r2: number | null; mape_old: number | null; mape: number | null
  a_gdi: number | null; b_gdi: number | null; a_model: number | null; b_model: number | null
  wbp_model: number | null; q_op: number | null; q_ratio: number | null; dp2_err_before: number | null; dp2_err_after: number | null
  ok: boolean; problems: string[]; notes: string[]; substituted: boolean; t_name: string
  q_gdi: (number | null)[]; q_before: (number | null)[]; q_after: (number | null)[]; dp2_gdi: (number | null)[]
  curve_q: (number | null)[]; curve_before: (number | null)[]; curve_after: (number | null)[]; at_bound: boolean; dep_qmax: number | null
  dep_gdi: (number | null)[]; dep_before: (number | null)[]; dep_after: (number | null)[]
  dep_hist_gdi: number | null; dep_hist_before: number | null; dep_hist_after: number | null
  dep_err_before: Record<string, number | null>; dep_err_after: Record<string, number | null>
  p_res_gap: number | null; dep_metric: string; dep_threshold_pct: number | null; dep_status: '' | 'green' | 'red'; dep_reason: string
}
export interface AdaptGroupRow { group: string; wells: number; q_gdi: number; q_before: number; q_after: number; err_before: number | null; err_after: number | null }
export interface AdaptView {
  model_connections?: boolean
  run_dir: string; made: string; rows: AdaptResultRow[]; failures: { well: string; reason: string }[]
  summary: { wells: number; ok: number; with_problems: number; skipped: number; at_bound: number; unstable: number; r2_old: number | null; r2: number | null
    mape_old: number | null; mape: number | null; pi_mult: number | null; d: number | null; improved: number }
  groups: AdaptGroupRow[]
}
export interface AdaptRun { dir: string; name: string; has_snapshots: boolean; has_results: boolean; has_inc: boolean }
export const adaptRecompute = (kit: string, snapshots: string, config: Partial<AdaptConfig>, source: 'snapshots' | 'model' = 'snapshots') => call<AdaptView>('/api/adapt/recompute', post({ kit, snapshots, config, source }))
export const adaptRuns = (kit: string) => call<{ runs: AdaptRun[] }>('/api/adapt/runs?' + new URLSearchParams({ kit }))
export const adaptRun = (dir: string) => call<AdaptView>('/api/adapt/run?' + new URLSearchParams({ dir }))
export interface AdaptColCheck { ok: boolean; rows: number; inventory: { well: string; studies: number }[]; problems: string[]; roles: { role: string; title: string; col: string; total: number; valid: number; examples: string[] }[] }
export const adaptCheckColumns = (b: { db: string; sheet?: string; cols: Record<string, string> }) => call<AdaptColCheck>('/api/adapt/columns/check', post(b))
export const adaptCode = (kit: string) => call<{ code: string; path: string }>('/api/adapt/code?' + new URLSearchParams({ kit }))
export const adaptFileUrl = (dir: string, kind: 'inc' | 'xlsx' | 'csv' | 'connections') => '/api/adapt/file?' + new URLSearchParams({ dir, kind })
/** Оформление графика: значения по умолчанию, пределы и подписи приходят с сервера (/api/adapt/export/options); null - авто. */
export interface AdaptChartFormat {
  font: string; font_size: number | null; x_label: string | null; y_label: string | null; title_on: boolean; title: string | null
  legend: boolean; legend_pos: string; legend_order: string; line_width: number | null; marker: string; marker_size: number | null; grid: boolean
  x_min: number | null; x_max: number | null; y_min: number | null; y_max: number | null
}
/** Настройки индикаторной диаграммы для выгрузки: ось Y, какие кривые, оформление, ширина графика (мм), оформление. */
export interface AdaptChartStyle extends AdaptChartFormat { y: 'dp2' | 'dp2q'; variant: 'both' | 'before' | 'after'; look: 'default' | 'excel'; width: number; height?: number | null; dpi: number }
/** Значения по умолчанию вида и оформления графика (как их отдаёт сервер: размеры в мм). */
export type AdaptChartDefaults = { y: string; variant: string; look: string; dpi: number; width_mm: number; height_mm: number | null } & AdaptChartFormat
/** Причина по исследованию: «График» - скважина и дата, «Ошибка» - текст для пользователя. */
export interface AdaptExportError { 'График': string; 'Ошибка': string }
/** Одна диаграмма исследования (id = «скважина|дата»): скачивается файлом PNG / SVG / PDF / XLSX. */
export const adaptExportChart = (b: AdaptChartStyle & { run_dir: string; id: string; format: string }, fallback: string) =>
  download('/api/adapt/export/chart', b, fallback)
/** Пакет диаграмм в ZIP: ids = null - все исследования запуска, иначе выбранные. */
export const adaptExportZip = (b: AdaptChartStyle & { run_dir: string; ids: string[] | null; formats: string[] }) =>
  download('/api/adapt/export/zip', b, 'indicator_charts_' + b.y + '.zip')
/** Причины из заголовка X-Charts-Errors-List (URL-кодированный JSON); при сбое разбора - пусто. */
function reasonsOf(r: Response): AdaptExportError[] {
  const raw = r.headers.get('X-Charts-Errors-List')
  if (!raw) return []
  try { return JSON.parse(decodeURIComponent(raw)) as AdaptExportError[] } catch { return [] }
}
/** Скачивание файла из ответа и итоги: число графиков, число неудачных исследований, их причины. */
async function saveResponse(r: Response, name: string) {
  await saveBlobAs(await r.blob(), name)
  return { count: Number(r.headers.get('X-Charts-Count') || 0), errors: Number(r.headers.get('X-Charts-Errors') || 0), reasons: reasonsOf(r) }
}
/** Макет Word: плоский словарь Layout (pxg_core/word_export.py). Значения, пределы и умолчания приходят с сервера. */
export type AdaptLayout = Record<string, string | number | boolean>
export interface AdaptExportOptions {
  layout: {
    defaults: AdaptLayout; papers: Record<string, [number, number]>; fonts: string[]; aligns: string[]; dpis: number[]
    orientations: string[]; caption_pos: string[]; caption_modes: string[]; borders: string[]; width_modes: string[]
    limits: Record<string, { min: number; max: number; label: string }>
  }
  chart: { y: string[]; variant: string[]; look: string[]; dpi_png: number[]; width: [number, number]; height: [number, number]
    defaults: AdaptChartDefaults
    format: {
      fonts: [string, string][]; legend_pos: [string, string][]; legend_order: [string, string][]; markers: [string, string][]; limits: Record<string, [number, number]>
      labels: { x: string; y: Record<string, string>; title: string }; title_fields: string[]
    } }
  caption: { default: string; fields: string[] }
  preview_dpi: number
}
/** Тело выгрузки Word и предпросмотра: исследования (null - все), вид графика, макет листа, подпись и первый номер. */
export interface AdaptExportBody {
  run_dir: string; ids: string[] | null; style: AdaptChartStyle; layout: AdaptLayout; caption: string; start: number; object: string
}
export const adaptExportOptions = () => call<AdaptExportOptions>('/api/adapt/export/options')
/** Word скачивается файлом; в заголовках ответа - число графиков, число неудачных исследований и их причины. */
export async function adaptExportDocx(b: AdaptExportBody) {
  return saveResponse(await fetchFile('/api/adapt/export/docx', b), 'indicator_charts.docx')
}
/** Пакет результата одним ZIP: Word, картинки по форматам (png / svg / pdf), XLSX с точками, settings.json, errors.txt. */
export async function adaptExportAll(b: AdaptExportBody & { formats: string[] }) {
  return saveResponse(await fetchFile('/api/adapt/export/all', b), 'indicator_package_' + (b.style.y === 'dp2q' ? 'dp2_q' : 'dp2') + '.zip')
}
/** Лист Word как PNG: page - номер листа с 1, сервер ограничивает его числом листов (заголовки X-Pages, X-Page). */
export async function adaptExportPreview(b: AdaptExportBody & { page: number }): Promise<{ blob: Blob; pages: number; page: number }> {
  const r = await fetchFile('/api/adapt/export/preview', b)
  return { blob: await r.blob(), pages: Number(r.headers.get('X-Pages') || 1), page: Number(r.headers.get('X-Page') || 1) }
}

export interface FactInterval { top: number; bottom: number; kg: number | null; kp: number | null; pack: string; status: string }
export interface FactPack { pack: string; gvk: number | null; label: string; top: number | null; bottom: number | null }
export interface FactWell {
  well: string; date: string; dates: string[]; season?: string; altitude: number | null
  intervals: FactInterval[]; packs: FactPack[]; notes: string[]; perforation: { top: number | null; bottom: number | null; source?: string; intervals?: { top: number; bottom: number; k1: number; k2: number; i: number; j: number; source: string }[] } | null
}
export const getPlanshetFact = (wells: string[], date: string, alts: Record<string, string> = {}) =>
  call<{ rows: FactWell[]; notes: string[] }>('/api/planshet/fact?' + new URLSearchParams({
    wells: wells.join('|'), date, alts: Object.entries(alts).filter(([, v]) => v.trim() !== '').map(([w, v]) => w + ':' + v.trim()).join('|') }))
export interface ModelPerfRow { model: string; well: string; date: string; intervals: { top: number; bottom: number; k1: number; k2: number; source: string }[]; notes: string[] }
export const getModelPerfs = (models: string[], picks: [string, string][]) =>
  call<{ rows: ModelPerfRow[] }>('/api/planshet/model-perfs', post({ models, picks }))
export interface GisObs { well: string; date: string; season: string; packs: number }
export const getPlanshetCatalog = () => call<{ wells: string[]; observations: GisObs[] }>('/api/planshet/catalog')
export const getPlanshetFacts = (picks: [string, string][], alts: Record<string, string> = {}) =>
  call<{ rows: FactWell[]; notes: string[] }>('/api/planshet/facts', post({ picks, alts }))
export interface ProfileCell { top: number; bottom: number; sg: number; perforated: boolean; thr: number }
export interface ModelGwc { cell: number; interp: number; at_grid_edge: boolean; lowest_cell: number; torn: boolean }
/** gwc — ГВК колонны прежней логикой «ГВК по скважинам» (сверху вниз), считает сервер. */
export interface WellProfile { well: string; date: string; column: number[]; columns: number; cells: ProfileCell[]; gwc: ModelGwc | null }
export const getWellProfile = (model: string, wells: string[], date: string, sgr = '', criterion?: CriterionCfg) =>
  call<{ rows: WellProfile[]; step_date: string; missing: string[] }>('/api/results/wellprofile?' + new URLSearchParams({ model, wells: wells.join('|'), date, sgr, criterion: criterionParam(criterion) }))

export interface CompareRow {
  key: string; well: string; group: string; date: string; season: string; slice: string; slice_why: string; step_date?: string | null; pack: string; label: string
  fact: number; model: number | null; delta: number | null; status: string; excluded: boolean; series?: string
}
export interface CompareSeries { key: number; name: string; model: string; path: string; criterion: CriterionCfg; formula: string }
export interface CompareResult { rows: CompareRow[]; skipped: Record<string, number>; notes: string[]; series: CompareSeries[] }
/** Сочетания «модель × критерий»: models — список, variants — список критериев (без них берётся criterion). */
export const comparePlanshet = (body: { models: string[]; variants?: CriterionCfg[]; wells: string[]; thr: number; slices: Record<string, string>; alts: Record<string, string>; criterion?: CriterionCfg }) =>
  call<CompareResult>('/api/planshet/compare', post(body))

export type GwcDimension = 'well' | 'pack' | 'group' | 'year' | 'season'
export type GwcFilters = Partial<Record<GwcDimension, string[]>>
export interface GwcFitScore { value: number; score: number; pairs: number; mae: number | null }
export interface GwcFit { best: GwcFitScore; baseline: GwcFitScore; scores: GwcFitScore[]; total: number; requested: number; wells: number; criterion: CriterionCfg }
export interface GwcFitRange { start: number; stop: number; step: number }
export const fitPlanshet = (body: { model: string; criterion: CriterionCfg; filters: GwcFilters; wells: string[]; slices: Record<string, string>; alts: Record<string, string>; excluded: string[] } & GwcFitRange) =>
  call<GwcFit>('/api/planshet/fit', post(body))

export interface HmRow { key: string; well: string; group: string; hist: number; model: number; diff: number; hist_avg: number; model_avg: number; diff_avg: number
  pct: number | null; status: string; label: string; why: string; excluded: boolean }
export interface HmTotal { hist: number; model: number; ref: number | null; hist_avg: number; model_avg: number; ref_avg: number | null; model_field: number | null
  status: string; label: string; why: string; differs_from_db: boolean; hist_vs_ref: number | null }
export interface HmSeason { name: string; kind: string; start: string; end: string; compared: { start: string; end: string; days: number; full: boolean } | null
  rows: HmRow[]; groups: { group: string; hist: number; model: number; diff: number; pct: number | null }[]; notes: string[]; total?: HmTotal }
export interface HmSettings { rel_pct: number; abs_k: number }
export interface HmResult { seasons: HmSeason[]; notes: string[]; settings: HmSettings; history_source: string; hist_unit: { mode: string; factor: number; reason: string }; atlas: { projects: { id: string; name: string }[]; selected: string }
  saved: { seasons: { name: string; kind: string; start: string; end: string }[]; excluded: string[]; unit_k: number | null; schedule_path: string; hist_unit: string; atlas_project: string } }
export interface HmBody { model: string; settings?: Partial<HmSettings>; seasons?: { name: string; kind: string; start: string; end: string }[]; excluded?: string[]; unit_k?: number | null; schedule_path?: string; atlas_project?: string; hist_unit?: string }
export const histModel = (b: HmBody) => call<HmResult>('/api/results/histmodel', post(b))
export const histModelXlsx = (b: HmBody) => download('/api/results/histmodel/xlsx', b, 'История_и_модель.xlsx')

/** Автоцикл подбора мультов по тестовому прогону модели (шаг 7 вкладки «Адаптация по ГДИ»). */
export interface LoopOpts {
  exe: string; model: string; workdir: string; restart: string; date: string; threshold_pct: number; early_stop_pct: number; max_iter: number; metric: 'regimes' | 'dp2'; wells: string[]
  batch: boolean; snapshots: string; accept_formula: boolean; gpu: boolean
  run_mode: "dates" | "intervals" | "full"; manual_group: boolean; work_min: number; rest_min: number
  target: 'points' | 'auto_curve'; curve_dev_pct: number
  tune_skin: boolean; skin_abs_min: number; skin_abs_max: number
}
export interface LoopWell {
  schedule_mults?: { pi_min: number | null; pi_max: number | null; dfac: number; skin_min?: number | null; skin_max?: number | null; reset: string | null; unsupported: string | null }
  err: number | null; err_dep: number | null; err_dp2: number | null; p_res_gap: number | null; e: number | null
  dep_model: (number | null)[]; dep_gdi: (number | null)[]; q: number[]; a_model: number | null; b_model: number | null; a_gdi: number | null; b_gdi: number | null
  dp2_gdi?: (number | null)[]; dp2_model?: (number | null)[]; q_model?: (number | null)[]
  p_res_gdi?: (number | null)[]; bhp_gdi?: (number | null)[]
  p_res_model?: (number | null)[]; bhp_model?: (number | null)[]
  dp2_curve?: number[]; err_curve?: number | null
  calibration_target?: 'points' | 'curve'; target_used?: 'points' | 'curve'; target_reason?: string
  ab_q_scale?: number; snapshot_error?: string; phase_notes?: string[]
}
export interface LoopMult { inc: number; d: number | null; source?: string; problems?: string[]; notes?: string[]; skin_delta?: number; skin_bounds?: [number, number] }
export interface LoopStep {
  mode: number; step: number; phase: 'work' | 'rest'; start: string; end: string; q: number; sample: boolean
}
export interface LoopIter { restart?: number | null; regime_steps?: Record<string, LoopStep[]>; k: number; label: string; mults: Record<string, LoopMult>; wells: Record<string, LoopWell>; at: string }
interface RestartStatus { gpu_note?: string; source_restart?: { step: number; date: string }; work_restart?: { step: number; date: string } }
export interface LoopState extends RestartStatus {
  id: string; status: 'idle' | 'running' | 'done' | 'failed' | 'cancelled'; message: string; stop_reason: string; date: string; wells: string[]
  iterations: LoopIter[]; baseline_met?: string[]; thresholds: Record<string, number>; metric: string; stopped?: Record<string, string>; skipped?: Record<string, string>; skipped_dates?: string[]
  job: { status: string; step: number; seconds: number; error: string; log_tail: string } | null
}
export interface LoopDefaults { model: string; exe: string; workdir: string; snapshots: string; free_gb: number | null; results_gb: number | null; work_exists: boolean }
export interface ExecutableSearch { status: 'idle' | 'running' | 'stopping' | 'cancelled' | 'done' | 'failed'; candidates: string[]; error: string }
export interface LoopInfo { search: ExecutableSearch; saved: Partial<LoopOpts>; candidates: string[]; defaults: LoopDefaults; loops: { id: string; status: string; date: string; wells: string[]; iterations: number }[] }
export const getLoopInfo = () => call<LoopInfo>('/api/adapt/loop')
export async function downloadLoopWorkbook(id: string, format: 'calc' | 'excel') {
  const query = new URLSearchParams({ id, format })
  const response = await fetch('/api/adapt/loop/excel?' + query)
  if (!response.ok) {
    const detail = await response.json().catch(() => ({})) as { error?: string }
    throw new Error(detail.error || 'Не удалось подготовить файл (' + response.status + ')')
  }
  await saveBlobAs(await response.blob(), format === 'calc' ? 'adaptation_iterations.ods' : 'adaptation_iterations.xlsm')
}

export const getLoopExecutables = () => call<ExecutableSearch>('/api/adapt/loop/executables')
export const controlLoopExecutables = (action: 'start' | 'stop') => call<ExecutableSearch>('/api/adapt/loop/executables', post({ action }))
export const startLoop = (b: AdaptRequest, loop: Partial<LoopOpts>) => call<{ id: string }>('/api/adapt/loop/start', post({ ...b, loop }))
export interface BatchDate { date: string; wells: string[]; status: 'queued' | 'running' | 'done' | 'accepted' | 'skipped' | 'failed'; runs: number; message?: string
  results: Record<string, LoopMult & { err: number | null; k: number }> }
export interface BatchState extends RestartStatus { thresholds?: Record<string, number>; manual_pending?: (LoopMult & { date: string; well: string })[]; id: string; status: LoopState['status']; message: string; stop_reason: string; dates: BatchDate[] }
export const getLoopStatus = (id: string, date = '') => call<LoopState & Partial<BatchState>>('/api/adapt/loop/status?' + new URLSearchParams(date ? { id, date } : { id }))
export const submitLoopMultipliers = (id: string, rows: { date: string; well: string; inc: number; d: number; skin_delta?: number }[]) =>
  call<{ ok: boolean }>('/api/adapt/loop/manual', post({ id, rows }))
export const stopLoop = (id: string) => call<{ ok: boolean }>('/api/adapt/loop/stop', post({ id }))
export const loopInclude = (id: string, k: number, out: string, date = '') => call<{ path: string; wells: number }>('/api/adapt/loop/include', post({ id, k, out, date }))
