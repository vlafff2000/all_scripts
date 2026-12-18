import type { AdaptAssessmentResult, AdaptColCheck, AdaptConfig, AdaptSelection } from './api'

export type AdaptTableData =
  | { kind: 'inventory'; rows: AdaptColCheck['inventory'] }
  | { kind: 'wells'; rows: AdaptSelection['rows']; busy: boolean; bounds: AdaptConfig['well_bounds']; pm: number[]; dm: number[] }
  | { kind: 'studies'; rows: AdaptSelection['studies']; busy: boolean }
  | { kind: 'assessment'; result: AdaptAssessmentResult; excluded: Record<string, boolean> }

export type TableAction =
  | { kind: 'toggle'; well: string; on: boolean }
  | { kind: 'decide'; key: string; decision: Decision }
  | { kind: 'bound'; well: string; field: 'pi_mult_bounds' | 'dfac_bounds'; index: 0 | 1; value: string }

export const TABLE_TITLE = { inventory: 'Исследования в исходной базе', wells: 'Скважины', studies: 'Исследования ГДИ', assessment: 'Оценка текущей настройки' }

const fmt = (x: number | null | undefined, d = 2) => (x === null || x === undefined ? '—' : x.toLocaleString('ru-RU', { maximumFractionDigits: d }))
const STATUS: Record<string, string> = { good: 'хорошее', fair: 'удовлетворительное', bad: 'забраковано' }
/** Решение по исследованию: 'auto' - как решила программа, 'on' - брать, 'off' - не брать. */
export type Decision = 'auto' | 'on' | 'off'
const DECISION_TITLE: Record<Decision, string> = { auto: 'Как решила программа', on: 'Брать', off: 'Не брать' }
const decisionOf = (m: boolean | null | undefined): Decision => (m === null || m === undefined ? 'auto' : m ? 'on' : 'off')

type Props = { data: AdaptTableData; send: (action: TableAction) => void }

export function AdaptTable({ data, send, detached = false }: Props & { detached?: boolean }) {
  if (data.kind === 'inventory') return <>
    <p>Найдено {data.rows.length} скважин, {data.rows.reduce((sum, row) => sum + row.studies, 0)} исследований по уникальным датам.</p>
    <div className="scroll" style={{ maxHeight: detached ? 'none' : 300 }}><table className="data-grid dense">
      <thead><tr><th>Скважина</th><th>Исследований</th></tr></thead>
      <tbody>{data.rows.map(row => <tr key={row.well}><td>{row.well}</td><td>{row.studies}</td></tr>)}</tbody>
    </table></div>
  </>
  if (data.kind === 'wells') return (
    <div className="scroll" style={{ maxHeight: detached ? 'none' : 520 }}><table className="data-grid dense pick"><thead><tr>
      <th /><th>Скв. БД</th><th>В модели</th><th>ГДИ в БД</th><th>Прошли</th><th>Взято</th><th>Качество</th><th>Возраст, лет</th><th>Режимов</th><th>a</th><th>b</th>
      <th>WPIMULT от</th><th>до</th><th>D до</th><th>Примечание</th></tr></thead>
      <tbody>{data.rows.map(r => {
        const wb = data.bounds?.[r.well] || {}
        return <tr key={r.well} className={r.include ? '' : 'dim'}>
          <td><input type="checkbox" checked={r.include} disabled={data.busy || !r.date || !r.model} onChange={e => send({ kind: 'toggle', well: r.well, on: e.target.checked })} aria-label="Адаптировать скважину" /></td>
          <td>{r.well}</td><td>{r.model || '—'}</td><td>{r.n_studies}</td><td>{r.n_usable}</td><td>{r.date || '—'}</td><td>{STATUS[r.status] || ''}</td>
          <td>{fmt(r.age_years, 1)}</td><td>{r.n_regimes || ''}</td><td>{fmt(r.a, 4)}</td><td>{fmt(r.b, 5)}</td>
          <td><input style={{ width: 70 }} key={wb.pi_mult_bounds?.[0]} defaultValue={wb.pi_mult_bounds?.[0] ?? ''} placeholder={String(data.pm[0])} onBlur={e => send({ kind: 'bound', well: r.well, field: 'pi_mult_bounds', index: 0, value: e.target.value })} /></td>
          <td><input style={{ width: 70 }} key={wb.pi_mult_bounds?.[1]} defaultValue={wb.pi_mult_bounds?.[1] ?? ''} placeholder={String(data.pm[1])} onBlur={e => send({ kind: 'bound', well: r.well, field: 'pi_mult_bounds', index: 1, value: e.target.value })} /></td>
          <td><input style={{ width: 80 }} key={wb.dfac_bounds?.[1]} defaultValue={wb.dfac_bounds?.[1] ?? ''} placeholder={String(data.dm[1])} onBlur={e => send({ kind: 'bound', well: r.well, field: 'dfac_bounds', index: 1, value: e.target.value })} /></td>
          <td className="muted small">{r.note}</td></tr>
      })}</tbody></table></div>
  )
  if (data.kind === 'assessment') return <>
    <p className="muted small">{data.result.model}. Решение в столбце «Адаптировать» действует на скважину целиком.</p>
    <div className="scroll" style={{ maxHeight: detached ? 'none' : 540 }}><table className="data-grid dense">
      <thead><tr><th>Адаптировать</th><th>Скважина</th><th>Дата ГДИ</th><th>Источник и шаг</th><th>Ошибка, %</th><th>Порог, %</th><th>Оценка</th><th>Причины и предупреждения</th></tr></thead>
      <tbody>{data.result.rows.map(row => <tr key={row.model_well + '|' + row.date} className={row.status === 'настроена' ? '' : 'warnrow'}>
        <td><input type="checkbox" aria-label={'Адаптировать скважину ' + row.well} checked={data.excluded[row.well] !== false}
          onChange={e => send({ kind: 'toggle', well: row.well, on: e.target.checked })} /></td>
        <td>{row.well}{row.model_well !== row.well && <div className="muted">В модели {row.model_well}</div>}</td><td>{row.date}</td><td>{row.source && <div>{row.source}</div>}{row.step || '—'}
          {row.shift_days != null && row.shift_days !== 0 && <div className="muted">Сдвиг {fmt(row.shift_days)} сут.</div>}</td><td>{row.error?.toFixed(1) ?? '—'}</td>
        <td>{row.threshold}</td><td>{row.status}</td><td>{row.notes.join(' ')}
          {!!row.points?.length && <details>
            <summary>{row.metric === 'history' ? 'Рабочая точка' : 'Значения по режимам'}</summary>
            <table className="data-grid dense">
              <thead><tr><th>Q, м³/сут</th><th>ГДИ, {row.metric === 'dp2' ? 'бар²' : 'бар'}</th>
                <th>Модель, {row.metric === 'dp2' ? 'бар²' : 'бар'}</th><th>Ошибка, %</th></tr></thead>
              <tbody>{row.points.map((point, i) => <tr key={i}><td>{fmt(point.q, 0)}</td>
                <td>{fmt(point.reference)}</td><td>{fmt(point.model)}</td><td>{fmt(point.error, 1)}</td></tr>)}</tbody>
            </table>
          </details>}
        </td>
      </tr>)}</tbody>
    </table></div>
  </>
  return <>
    <p className="muted small">Что решила программа, и почему. Выберите для каждого исследования: брать, не брать или оставить решение программы. Исследование, которое программа забраковала, можно взять вручную: замечание останется в таблице.</p>
    <div className="scroll" style={{ maxHeight: detached ? 'none' : 420 }}><table className="data-grid dense pick"><thead><tr>
      <th>Скв. БД</th><th>В модели</th><th>Дата</th><th>Качество (программа)</th><th>Замечание программы</th><th>Решение инженера</th><th>В расчёте</th><th>Режимов</th><th>a</th><th>b</th></tr></thead>
      <tbody>{data.rows.map(s => {
        const d = decisionOf(s.manual)
        return <tr key={s.key} className={s.selected ? '' : 'dim'}>
          <td>{s.well}</td><td>{s.model || '—'}</td><td>{s.date}</td><td>{STATUS[s.status] || s.status}</td>
          <td className="muted small">{[s.reasons, s.warnings].filter(Boolean).join('; ') || '—'}</td>
          <td><select value={d} disabled={data.busy} onChange={e => send({ kind: 'decide', key: s.key, decision: e.target.value as Decision })} aria-label="Решение по исследованию">
            {(Object.keys(DECISION_TITLE) as Decision[]).map(k => <option key={k} value={k}>{DECISION_TITLE[k]}</option>)}</select>
            {d !== 'auto' && <span className="muted small"> вручную</span>}</td>
          <td className={s.selected ? 'ok' : ''}>{s.selected ? 'да' : 'нет'}</td>
          <td>{s.n_regimes}</td><td>{fmt(s.a, 4)}</td><td>{fmt(s.b, 5)}</td></tr>
      })}</tbody></table></div>
  </>
}
