import { indicatorMarkers } from './adaptIndicator'
import { useMemo, useState } from 'react'
import { ChartView } from '../../../pxg_core/web-ui/chart/ChartView'
import { mkAxis, mkChart, mkSeries } from '../../../pxg_core/web-ui/chart/chartBuild'
import { Tables } from '../../../pxg_core/web-ui/table/Tables'
import { tableOf } from '../../../pxg_core/web-ui/table/tableBuild'
import type { Table, TableStyle } from '../../../pxg_core/web-ui/table/tableTypes'
import type { LoopIter, LoopState } from './api'

const fmt = (x: number | null | undefined, d = 1) => (x === null || x === undefined ? '—' : x.toLocaleString('ru-RU', { maximumFractionDigits: d }))
const METRIC: Record<string, string> = { regimes: 'депрессия по режимам ГДИ', dp2: 'ΔP² по замерам ГДИ' }
const GREEN = { fill: 'E3F4E8', font: '1B6B3A', border: '' }, RED = { fill: 'FBE4E1', font: '9B2A1E', border: '' }
const median = (v: number[]) => { if (!v.length) return null; const s = [...v].sort((a, b) => a - b); const m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2 }

/** Лучшая итерация скважины с мультами (наименьшая ошибка). */
export const bestIter = (its: LoopIter[], w: string, baselineMet = false): LoopIter | undefined => {
  const candidates = its.filter(i => i.k > 0 && i.mults[w] && i.wells[w]?.err != null)
  const best = candidates.reduce<LoopIter | undefined>((a, b) => !a || b.wells[w].err! < a.wells[w].err! ? b : a, undefined)
  const base = its.find(i => i.k === 0)?.wells[w]
  const baseError = base?.calibration_target === 'curve' ? base.err_curve : base?.err
  if (baselineMet && baseError != null && (!best || baseError <= best.wells[w].err!)) return undefined
  return best
}

/** Дашборд автоцикла: сводка по объекту, обзорная таблица со статусами, карточка скважины (итерации, депрессия, индикаторная кривая). */
export default function AdaptDashboard({ st, well, setWell, write, busy }: { st: LoopState; well: string; setWell: (w: string) => void; write: (k: number) => void; busy: boolean }) {
  const [view, setView] = useState<'charts' | 'steps' | 'iterations' | 'overview'>('charts')
  const [run, setRun] = useState<number>()
  const [query, setQuery] = useState('')
  const its = st.iterations
  const wellRuns = its.filter(it => it.wells[well])
  const activeRun = wellRuns.find(it => it.k === run)
    ?? bestIter(its, well, st.baseline_met?.includes(well)) ?? wellRuns[0]
  const steps = activeRun?.regime_steps?.[well] ?? []
  const stepTime = (value: string) => value.replace('T', ' ').slice(0, 19)
  const stepTable = tableOf('adapt-model-steps', 'Расчётные шаги ГДИ', [
    ['Шаг TSTEP', 'number', 0], ['Режим ГДИ', 'number', 0], ['Этап', 'text'],
    ['Начало (модель)', 'text'], ['Конец (модель)', 'text'], ['Минут', 'number', 2],
    ['Задано, м³/сут', 'number', 1], ['Получено, м³/сут', 'number', 1],
    ['Pзаб, бар', 'number', 2], ['ΔP, бар', 'number', 2],
  ], steps.map(step => {
    const row = activeRun?.wells[well]
    const point = step.mode - 1
    return [step.step, step.mode, step.phase === 'rest' ? 'Отдых' : step.sample ? 'Работа · замер' : 'Работа',
      stepTime(step.start), stepTime(step.end), (Date.parse(step.end + 'Z') - Date.parse(step.start + 'Z')) / 60000,
      step.q, step.sample ? row?.q_model?.[point] ?? null : null, step.sample ? row?.bhp_model?.[point] ?? null : null,
      step.sample ? row?.dep_model?.[point] ?? null : null]
  }))
  const thr = (w: string) => st.thresholds[w] ?? 10
  const baselineMults = its.find(i => i.k === 0)?.wells[well]?.schedule_mults
  const rows = useMemo(() => st.wells.map(w => {
    const b = bestIter(its, w, st.baseline_met?.includes(w))
    const baseline = its.find(i => i.k === 0)?.wells[w]
    const reachedInBase = !b && st.baseline_met?.includes(w) && baseline
    return { w, reachedInBase, base: (baseline?.calibration_target === 'curve' ? baseline.err_curve : baseline?.err) ?? null,
      best: b, err: b ? (b.wells[w].err as number) : reachedInBase ? (baseline.calibration_target === 'curve' ? baseline.err_curve : baseline.err) ?? null : null }
  }), [st, its])

  const sum = useMemo(() => {
    const withMult = rows.filter(r => r.err !== null)
    const inside = withMult.filter(r => (r.err as number) <= thr(r.w))
    return {
      wells: st.wells.length, inside: inside.length, outside: withMult.length - inside.length, none: st.wells.length - withMult.length,
      before: median(rows.map(r => r.base).filter((x): x is number => x !== null)), after: median(withMult.map(r => r.err as number)),
      runs: its.length, sec: st.job?.seconds ?? 0,
    }
  }, [rows, st, its])

  const visibleRows = rows.filter(row => row.w.toLowerCase().includes(query.trim().toLowerCase()))
  const overview = useMemo<Table>(() => {
    const green: number[] = [], red: number[] = []
    visibleRows.forEach((r, i) => { if (r.err !== null) (r.err <= thr(r.w) ? green : red).push(i) })
    const styles: TableStyle[] = [
      ...(green.length ? [{ rows: green, columns: ['c4', 'c8'], ...GREEN }] : []), ...(red.length ? [{ rows: red, columns: ['c4', 'c8'], ...RED }] : [])]
    return tableOf('adapt-loop-overview', 'Обзор скважин (' + st.date + ')',
      [['Скважина', 'text'], ['Ошибка до, %', 'number', 1], ['Лучшая итерация', 'number', 0], ['Поправка WPIMULT', 'number', 4], ['Ошибка после, %', 'number', 1], ['D-фактор', 'text'], ['Порог, %', 'number', 1], ['Pпл модели − ГДИ, бар', 'number', 1], ['Вывод', 'text'], ['Поправка скина', 'number', 3]],
      visibleRows.map(r => {
        const m = r.best?.mults[r.w]
        return [r.w, r.base, r.best ? r.best.k : r.reachedInBase ? 0 : null, m ? m.inc : null, r.err, m?.d === null || m?.d === undefined ? '—' : m.d.toExponential(2), thr(r.w),
          r.best ? (r.best.wells[r.w].p_res_gap ?? null) : null, r.err === null ? (st.skipped?.[r.w] || 'нет достоверной оценки') : r.err <= thr(r.w) ? 'в пределах порога' : 'выше порога', m?.skin_delta ?? null]
      }), 'Цвет подсказка: порог и меру задаёт инженер, решение по скважине за ним.', styles)
  }, [visibleRows, st])

  const itTable = useMemo<Table | null>(() => {
    if (!well || !its.length) return null
    return tableOf('adapt-loop-iters', 'Итерации, скв. ' + well,
      [['Итерация', 'number', 0], ['Поправка WPIMULT', 'number', 4], ['D-фактор', 'text'], ['Ошибка по цели прогона, %', 'number', 1],
        ['ΔP² по замерам, %', 'number', 1], ['ΔP² по кривой, %', 'number', 1], ['Цель', 'text'], ['Pпл модели − ГДИ, бар', 'number', 1], ['Источник', 'text'], ['Поправка скина', 'number', 3]],
      its.filter(it => it.wells[well]).map(it => {
        const w = it.wells[well], m = it.mults[well]
        return [it.k, m ? m.inc : null, m?.d === null || m?.d === undefined ? '—' : m.d.toExponential(2), w?.err ?? null,
          w?.err_dp2 ?? null, w?.err_curve ?? null, w ? (w.target_used === 'curve' ? 'Кривая A и B' : 'Режимные точки') : '',
          w?.p_res_gap ?? null, m?.source || (it.k === 0 ? 'исходная модель' : ''), m?.skin_delta ?? null]
      }))
  }, [its, well])

  const curves = useMemo(() => {
    const ref = its[0]?.wells[well]
    if (!ref) return null
    const modelRates = its.flatMap(it => it.wells[well]?.q_model ?? []).filter((q): q is number => q !== null && q > 0)
    const qmax = Math.max(...ref.q, ...modelRates) / 1000 * 1.15
    const rates = ref.q.filter(q => Number.isFinite(q) && q > 0).map(q => q / 1000)
    const xs = [...new Set([...Array.from({ length: 30 }, (_, i) => (qmax * (i + 1)) / 30), ...rates])].sort((a, b) => a - b)
    return [true, false].map(byQ => {
      const line = (a: number | null, b: number | null, scale = 1000) => {
        if (a === null || b === null) return null
        return xs.map(x => {
          const q = x * 1000 / scale
          const dp2 = (a + b * q) * q
          return byQ ? dp2 / x : dp2
        })
      }
      const series = (name: string, slot: number, dashed: boolean, fitted: number[] | null, q: (number | null)[], dp2?: (number | null)[]) => {
        const model = fitted ? mkSeries({ name, slot, dashed, x: xs, y: fitted }) : null
        if (!dp2) return model ? [model, indicatorMarkers(model, rates)] : []
        const x = q.map(v => v !== null && v > 0 ? v / 1000 : null)
        const y = dp2.map((v, i) => v === null || x[i] == null ? null : byQ ? v / x[i]! : v)
        if (!y.some(v => v !== null)) return model ? [model] : []
        const points = mkSeries({ name, slot, kind: 'points', x, y })
        return model ? [model, { ...points, legend: false }] : [points]
      }
      const ser = ref.calibration_target === 'curve'
        ? [...series('Замеры ГДИ', 3, false, null, ref.q, ref.dp2_gdi),
          ...series('Цель ГДИ · кривая A и B', 2, true, line(ref.a_gdi, ref.b_gdi, ref.ab_q_scale), ref.q, ref.dp2_curve)]
        : series('ГДИ', 3, false, line(ref.a_gdi, ref.b_gdi, ref.ab_q_scale), ref.q, ref.dp2_gdi)
      its.forEach((it, i) => {
        const w = it.wells[well]
        if (w) ser.push(...series(it.k === 0 ? 'модель до адаптации' : 'итерация ' + it.k, it.k === 0 ? 5 : i - 1,
          it.k === 0, line(w.a_model, w.b_model, w.ab_q_scale), w.q_model ?? w.q, w.dp2_model))
      })
      const label = byQ ? 'ΔP²/Q' : 'ΔP²'
      return ser.length ? mkChart(byQ ? 'loop-ip' : 'loop-ip-dp2', 'Индикаторная диаграмма ' + label + ', скв. ' + well,
        mkAxis('Дебит', 'тыс. м³/сут'), mkAxis(label, byQ ? 'бар²/(тыс. м³/сут)' : 'бар²', 'value', { from_zero: true }),
        ser) : null
    })
  }, [its, well])

  const drawdown = useMemo(() => {
    const records = its.filter(it => it.wells[well])
    if (!records.length) return null
    const reference = records[0].wells[well]
    const finite = (value: number | null | undefined): value is number => typeof value === 'number' && Number.isFinite(value)
    const series = (name: string, slot: number, dashed: boolean, rates: (number | null)[], depressions: (number | null)[]) => {
      const pairs = rates.map((rate, index) => ({ rate, value: depressions[index] }))
        .filter((pair): pair is { rate: number; value: number | null } => finite(pair.rate) && pair.rate >= 0)
        .sort((a, b) => a.rate - b.rate)
      if (!pairs.some(pair => finite(pair.value))) return []
      const line = mkSeries({ name, slot, dashed, x: pairs.map(pair => pair.rate / 1000),
        y: pairs.map(pair => finite(pair.value) ? pair.value : null) })
      return [{ ...line, markers: true }]
    }
    const measurement = (record: LoopIter, source: 'gdi' | 'model', index: number) => {
      const row = record.wells[well]
      const saved = row[`dep_${source}`]?.[index]
      if (finite(saved)) return saved
      const pressure = row[`p_res_${source}`]?.[index]
      const bottom = row[`bhp_${source}`]?.[index]
      return finite(pressure) && finite(bottom) ? pressure - bottom : null
    }
    const actual = reference.q.map((_, i) => records.map(it => measurement(it, 'gdi', i)).find(finite) ?? null)
    const curves = series('ГДИ', 3, false, reference.q, actual)
    records.forEach((it, i) => {
      const row = it.wells[well]
      const rates = row.q_model?.length ? row.q_model : row.q
      curves.push(...series(it.k === 0 ? 'модель до адаптации' : 'итерация ' + it.k, it.k === 0 ? 5 : i - 1,
        it.k === 0, rates, rates.map((_, j) => measurement(it, 'model', j))))
    })
    return mkChart('loop-drawdown', 'Депрессия от расхода газа, скв. ' + well,
      mkAxis('Расход газа', 'тыс. м³/сут'), mkAxis('Депрессия ΔP', 'бар'), curves)
  }, [its, well])

  const errs = useMemo(() => {
    const curve = its[0]?.wells[well]?.calibration_target === 'curve'
    const error = (it: LoopIter) => curve ? it.wells[well]?.err_curve : it.wells[well]?.err
    const pts = its.filter(i => error(i) != null)
    if (!pts.length) return null
    const y = pts.map(i => error(i) as number)
    return mkChart('loop-err', 'Ошибка по итерациям, скв. ' + well, mkAxis('Итерация'), mkAxis(curve ? 'ΔP² по кривой A и B' : METRIC[st.metric] || 'ошибка', '%', 'value', { from_zero: true }), [
      mkSeries({ name: 'ошибка', kind: 'points', slot: 0, x: pts.map(i => i.k), y }), { ...mkSeries({ name: 'линия', slot: 0, x: pts.map(i => i.k), y }), legend: false },
      mkSeries({ name: 'порог', slot: 5, dashed: true, x: pts.map(i => i.k), y: pts.map(() => thr(well)) })])
  }, [its, well, st])

  const reason = its[0]?.wells[well]?.target_reason
  return (
    <div className="adapt-dash">
      <nav className="gdi-detail-views" aria-label="Данные исследования">
        <button type="button" aria-pressed={view === 'charts'} onClick={() => setView('charts')}>Графики</button>
        <button type="button" aria-pressed={view === 'steps'} onClick={() => setView('steps')}>Расчётные шаги</button>
        <button type="button" aria-pressed={view === 'iterations'} onClick={() => setView('iterations')}>Итерации</button>
        <button type="button" aria-pressed={view === 'overview'} onClick={() => setView('overview')}>Обзор даты</button>
      </nav>
      {view === 'overview' && <>
        <div className="row adapt-tiles">
          <div className="tile"><b>{sum.wells}</b><span>скважин в цикле</span></div>
          <div className="tile ok"><b>{sum.inside}</b><span>в пределах порога</span></div>
          <div className="tile bad"><b>{sum.outside}</b><span>выше порога</span></div>
          <div className="tile"><b>{fmt(sum.before)} → {fmt(sum.after)}</b><span>медианная ошибка, % (до → после)</span></div>
          <div className="tile"><b>{sum.runs}</b><span>прогонов · {fmt(sum.sec / 60, 0)} мин последний</span></div>
        </div>
        {sum.none > 0 && <p className="muted small">Без подтверждённого результата {sum.none}.</p>}
        {st.stop_reason && <p className="note">{st.stop_reason}</p>}
        <label>Поиск по скважинам этой даты <input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="Номер скважины" /></label>
        <Tables scope="adapt-loop" tables={[overview]} onRow={(_t, i) => { setWell(visibleRows[i].w); setView('charts') }} />
      </>}
      {view === 'steps' && <>
        <div className="row">
          <label>Итерация <select value={activeRun?.k ?? ''} onChange={event => setRun(Number(event.target.value))}>
            {wellRuns.map(it => <option key={it.k} value={it.k}>{it.k === 0 ? '0 · Исходная модель' : it.k}</option>)}
          </select></label>
          {activeRun?.restart != null && <span className="muted small">Шаг рестарта модели {activeRun.restart}</span>}
        </div>
        {steps.length ? <>
          <p className="muted small">Нумерация TSTEP начинается с первого режима ГДИ на выбранную дату. Модельный дебит и давления показаны на конце работы, где считываются замеры.</p>
          <Tables scope="adapt-model-steps" tables={[stepTable]} onRow={() => setView('charts')} />
        </> : <p className="note">В сохранённой итерации нет расписания TSTEP. Просмотрите таблицу режимов или запустите расчёт в обновлённой версии.</p>}
      </>}
      {view === 'iterations' && itTable && <>
        <div className="row">
          <button disabled={busy || !rows.some(r => r.err !== null)} onClick={() => write(-1)}>Записать лучшие настройки в include</button>
          {its.filter(i => i.k > 0 && i.mults[well]).map(i => <button key={i.k} disabled={busy} onClick={() => write(i.k)}>Откатить на итерацию {i.k}</button>)}
        </div>
        <Tables scope="adapt-loop-iters" tables={[itTable]} onRow={(_t, i) => { setRun(wellRuns[i].k); setView('steps') }} />
      </>}
      {view === 'charts' && <>
        {reason && <p className="muted small">{its[0]?.wells[well]?.calibration_target === 'curve'
          ? 'Цель после базового прогона — кривая A и B. ' : 'Цель — режимные точки. '}{reason}</p>}
        {baselineMults && <div className="note">
          <strong>Исходное расписание на дату ГДИ</strong>
          <div>WPIMULT {baselineMults.pi_min === baselineMults.pi_max ? fmt(baselineMults.pi_min, 6)
            : fmt(baselineMults.pi_min, 6) + ' … ' + fmt(baselineMults.pi_max, 6)}
            {' · WDFAC '}{baselineMults.dfac.toExponential(3)}</div>
          {baselineMults.skin_min != null && <div>Исходный скин {fmt(baselineMults.skin_min, 3)}
            {baselineMults.skin_min !== baselineMults.skin_max && ' … ' + fmt(baselineMults.skin_max, 3)}</div>}
          {baselineMults.reset && <div>Последнее переопределение соединений {baselineMults.reset.slice(0, 10)}</div>}
          {baselineMults.unsupported && <div>Для {baselineMults.unsupported} значения по соединениям недоступны.</div>}
        </div>}
        {st.stopped?.[well] && <p className="note">{st.stopped[well]}</p>}
        {Array.from(new Set(its.flatMap(it => [...(it.wells[well]?.phase_notes ?? []), ...(it.mults[well]?.notes ?? [])]))).map(note => <p key={note} className="muted small">{note}</p>)}
        <div className="adapt-charts">
          {curves?.map(curve => curve && <div key={curve.id}><ChartView chart={curve} excludeMode={false} onExclude={() => {}} /></div>)}
          {errs && <div><ChartView chart={errs} excludeMode={false} onExclude={() => {}} /></div>}
          {drawdown && <div>{drawdown.series.length > 0
            ? <ChartView chart={drawdown} excludeMode={false} onExclude={() => {}} />
            : <p className="note">Депрессия от расхода газа. В этом расчёте нет сохранённых точек депрессии.</p>}</div>}
        </div>
      </>}
    </div>
  )
}
