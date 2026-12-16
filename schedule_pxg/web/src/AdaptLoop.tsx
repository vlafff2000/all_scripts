import { useEffect, useState } from 'react'
import { AdaptWorkspace, type StudySelection } from './AdaptWorkspace'
import { Tables } from '../../../pxg_core/web-ui/table/Tables'
import { tableOf } from '../../../pxg_core/web-ui/table/tableBuild'
import { AdaptRequest, AdaptVerify, BatchState, adaptVerify, LoopInfo, LoopOpts, LoopState, getLoopInfo, getLoopExecutables, controlLoopExecutables, downloadLoopWorkbook, getLoopStatus, loopInclude, pickFile, pickFolder, startLoop, stopLoop, submitLoopMultipliers } from './api'

const fmt = (x: number | null | undefined, d = 2) => (x === null || x === undefined ? '—' : x.toLocaleString('ru-RU', { maximumFractionDigits: d }))
const STATUS: Record<string, string> = { idle: 'не запущен', running: 'идёт', done: 'завершён', failed: 'ошибка', cancelled: 'остановлен' }
const METRIC: Record<string, string> = { regimes: 'депрессия по режимам ГДИ', dp2: 'ΔP² по замерам ГДИ' }

/** Шаг 7 вкладки «Адаптация по ГДИ»: автоцикл по тестовому прогону модели (подбор → прогон tNavigator → чтение → порог). Решение за инженером. */
export default function AdaptLoop({ req, wells, kit }: { req: () => AdaptRequest; wells: string[]; kit: string }) {
  const [info, setInfo] = useState<LoopInfo | null>(null)
  const [o, setO] = useState<Partial<LoopOpts>>({ threshold_pct: 10, early_stop_pct: 2, max_iter: 3, metric: 'dp2' })
  const [id, setId] = useState('')
  const [st, setSt] = useState<LoopState | null>(null)
  const [bs, setBs] = useState<BatchState | null>(null)
  const [selection, setSelection] = useState<StudySelection>({ date: '', well: '' })
  const selectStudy = (next: StudySelection) => {
    setSelection(next)
    document.getElementById('gdi-run-results')?.scrollIntoView({ block: 'nearest' })
  }
  const [msg, setMsg] = useState('')
  const [ver, setVer] = useState<AdaptVerify | null>(null)
  const [verifyQuery, setVerifyQuery] = useState('')
  const [busy, setBusy] = useState(false)
  const guard = async (f: () => Promise<void>) => { setBusy(true); setMsg(''); try { await f() } catch (e) { setMsg((e as Error).message) } finally { setBusy(false) } }
  const upd = <K extends keyof LoopOpts>(k: K, v: LoopOpts[K]) => setO(x => ({ ...x, [k]: v }))

  useEffect(() => { getLoopInfo().then(i => { setInfo(i); setO(x => ({ ...x, ...i.saved, exe: i.saved.exe || '', model: i.saved.model || '', workdir: i.saved.workdir || '' })); const run = i.loops[i.loops.length - 1]; if (run) setId(run.id) }).catch(e => setMsg((e as Error).message)) }, [])
  useEffect(() => {
    if (info?.search.status !== 'running' && info?.search.status !== 'stopping') return
    let alive = true
    const timer = window.setInterval(() => {
      getLoopExecutables().then(search => {
        if (!alive) return
        setInfo(old => old ? { ...old, search, candidates: [...new Set([...old.candidates, ...search.candidates])],
          defaults: { ...old.defaults, exe: old.defaults.exe || search.candidates[0] || '' } } : old)
      }).catch(() => undefined)
    }, 3000)
    return () => { alive = false; window.clearInterval(timer) }
  }, [info?.search.status])
  useEffect(() => {
    if (!id) return
    let alive = true
    let timer: number | undefined
    const tick = async () => {
      try {
        const state = await getLoopStatus(id)
        if (!alive) return
        if (state.dates) {
          setBs(state as BatchState)
          const date = selection.date || (state.dates.find(item => item.status === 'running')
            ?? state.dates.find(item => item.runs > 0) ?? state.dates[0])?.date
          if (date) {
            const detail = await getLoopStatus(id, date).catch(() => null)
            if (!alive) return
            setSt(detail)
          }
        } else {
          setBs(null)
          setSt(state)
        }
        if (state.status === 'running' || state.status === 'idle') timer = window.setTimeout(tick, 2500)
      } catch (error) {
        if (alive) {
          setMsg((error as Error).message)
          timer = window.setTimeout(tick, 3500)
        }
      }
    }
    void tick()
    return () => { alive = false; window.clearTimeout(timer) }
  }, [id, selection.date])

  const selectedDate = bs ? bs.dates.find(item => item.date === selection.date)
    ?? bs.dates.find(item => item.status === 'running') ?? bs.dates.find(item => item.runs > 0) ?? bs.dates[0] : null
  const selectedWells = (bs ? selectedDate?.wells : st?.wells) ?? []
  const selected = {
    date: selection.date || selectedDate?.date || st?.date || '',
    well: selection.well || selectedWells[0] || '',
  }
  const verifyRows = (ver?.rows ?? []).filter(row => row.well.toLowerCase().includes(verifyQuery.trim().toLowerCase()))
  const regimeRows = verifyRows.flatMap(row => row.regimes.map((regime, index) => ({ row, regime, index })))

  const d = info?.defaults
  const eff = { exe: o.exe || d?.exe || '', model: o.model || d?.model || '', workdir: o.workdir || d?.workdir || '' }
  const start = () => guard(async () => {
    // пустые поля = «определить само» (сервер подставит найденное); заданное руками уходит как есть
    const r = await startLoop(req(), { ...o, batch: o.batch !== false, threshold_pct: Number(o.threshold_pct), max_iter: Number(o.max_iter), wells })
    setSt(null); setBs(null); setSelection({ date: '', well: '' }); setVer(null); setId(r.id)
  })
  const exportWorkbook = (format: 'calc' | 'excel') => guard(async () => {
    setMsg(format === 'calc' ? 'Подготавливаю файл LibreOffice. Это может занять некоторое время.' : 'Подготавливаю файл Excel.')
    await downloadLoopWorkbook(id, format)
    setMsg('')
  })
  const stop = () => guard(async () => { await stopLoop(id) })
  const [incDate, setIncDate] = useState('')
  const write = (k: number, date = '') => guard(async () => {
    const r = await loopInclude(id, k, eff.workdir || kit, date)
    setMsg('Include записан в ' + r.path + ' (' + r.wells + ' скв.). Вставьте его в расписание модели.')
  })
  const running = (bs?.status ?? st?.status) === 'running'
  const mode = o.run_mode || 'dates'
  const waiting = bs?.manual_pending ?? []
  const manualSkin = waiting.some(row => row.skin_bounds)
  const missing = [!wells.length && 'Отберите скважины на шаге 4', !eff.model && 'не найден файл модели .data: укажите его в «Дополнительно»', !eff.exe && 'не найден tNavigator: укажите его в «Дополнительно»'].filter(Boolean) as string[]
  const finished = !!bs && !running && bs.dates.length > 0 && bs.dates.every(x => x.status === 'done' || x.status === 'accepted' || x.status === 'skipped')
  const results = bs ? bs.dates.flatMap(x => Object.values(x.results)) : []
  const hasSkin = results.some(result => !!result.skin_delta)
  const doneDates = bs ? bs.dates.filter(x => x.status === 'done' || x.status === 'accepted' || x.status === 'skipped').length : 0
  return (
    <section className="card" id="adapt-model-run">
      <h2>Запуск адаптации на модели</h2>
      <p className="lead">Автоподбор продолжается и ниже порога, пока улучшается результат. Остановка по скважине после двух изменений без отклика кривой и улучшения либо трёх уточнений без устойчивого снижения с выигрышем не более 1 % от лучшей ошибки. Сохраняется лучшая проверенная пара. При ручном вводе решение остаётся за инженером.</p>
      <ul className="small" style={{ margin: '4px 0 10px', paddingLeft: 18 }}>
        <li>Скважин в расчёте: <b>{wells.length}</b> (из шага 4)</li>
        <li>Модель: <b>{eff.model || 'не найдена'}</b>{!o.model && d?.model ? ' (определена в проекте)' : ''}</li>
        <li>tNavigator: <b>{eff.exe || (info?.search.status === 'running' ? 'поиск выполняется' : 'не найден')}</b></li>
        <li>Рабочая папка: <b>{eff.workdir}</b>{d?.work_exists ? ' (копия результатов уже есть)' : d?.results_gb ? ' (один раз скопируются результаты модели ≈ ' + fmt(d.results_gb, 0) + ' ГБ' + (d.free_gb !== null && d.free_gb !== undefined ? ', свободно ' + fmt(d.free_gb, 0) + ' ГБ' : '') + ')' : ''}</li>
        <li>Цель ранней остановки {fmt(Number(o.early_stop_pct ?? 2), 1)} %</li>
        <li>Порог приёмки: {fmt(Number(o.threshold_pct), 1)} %</li>
      </ul>
      <div className="row">
        <label>Режим прогона <select disabled={running} value={mode} onChange={e => upd('run_mode', e.target.value as LoopOpts['run_mode'])}>
          <option value="dates">Отдельный прогон на дату ГДИ</option>
          <option value="intervals">Один прогон на интервал между кубами</option>
          <option value="full">Один прогон с самого раннего рестарта</option>
        </select></label>
        {mode === 'full' && <label><input disabled={running} type="checkbox" checked={!!o.manual_group}
          onChange={e => upd('manual_group', e.target.checked)} /> Вводить WPIMULT и DFAC между итерациями</label>}
      </div>
      <div className="row">
        <label>Цель адаптации <select disabled={running} value={o.target ?? 'points'}
          onChange={e => upd('target', e.target.value as LoopOpts['target'])}>
          <option value="points">Режимные точки ГДИ</option>
          <option value="auto_curve">Точки или кривая A и B по отклонению</option>
        </select></label>
        {o.target === 'auto_curve' && <label>Порог перехода на кривую, %
          <input disabled={running} type="number" min={0} step="any" value={o.curve_dev_pct ?? 5}
            onChange={e => upd('curve_dev_pct', e.target.value as unknown as number)} />
        </label>}
      </div>
      {o.target === 'auto_curve' && <p className="muted small">Первый прогон проверяет исходные режимы. Если хотя бы одна точка ΔP²
        отличается от кривой ГДИ сильнее заданного порога, дальнейший подбор использует кривую этой скважины.
        Порог качества адаптации задаётся отдельно.</p>}
      {mode !== 'dates' && <p className="muted small">Нужен календарь DATES и сохранённые шаги в outsol_ts_maps.meta. При частых датах задайте короткие режимы работы и отдыха в настройках прогона.</p>}
      <div className="row">
        <button className="primary" onClick={start} disabled={busy || running || missing.length > 0}>Запустить адаптацию</button>
        <button onClick={stop} disabled={!running}>Остановить</button>
        {(bs || st) && <a className="link" href="#gdi-run-results" onClick={event => {
          event.preventDefault()
          document.getElementById('gdi-run-results')?.scrollIntoView({ block: 'start' })
        }}>К результатам</a>}
        {id && <><button type="button" disabled={busy} onClick={() => exportWorkbook('calc')}>Итерации и графики для LibreOffice (.ods)</button>
          <button type="button" disabled={busy} onClick={() => exportWorkbook('excel')}>Итерации и графики для Excel (.xlsm)</button></>}
        {bs && <span className={bs.status === 'failed' ? 'bad' : 'muted'}>{running ? 'Дата ' + Math.min(doneDates + 1, bs.dates.length) + ' из ' + bs.dates.length : STATUS[bs.status]}{bs.message ? ': ' + bs.message : ''}{bs.stop_reason && bs.status !== 'done' ? ' · ' + bs.stop_reason : ''}</span>}
        {!bs && st && <span className={st.status === 'failed' ? 'bad' : 'muted'}>{STATUS[st.status]}{st.message ? ': ' + st.message : ''}{st.stop_reason ? ' · ' + st.stop_reason : ''}</span>}
      </div>
      {!!waiting.length && <form key={waiting.map(r => r.date + r.well + r.inc + r.d).join('|')} onSubmit={event => {
        event.preventDefault()
        const inputs = new FormData(event.currentTarget)
        void guard(async () => {
          await submitLoopMultipliers(id, waiting.map((r, i) => ({
            date: r.date, well: r.well, inc: Number(inputs.get('inc' + i)), d: Number(inputs.get('d' + i)),
            skin_delta: r.skin_bounds ? Number(inputs.get('skin' + i)) : undefined,
          })))
          setBs(previous => previous ? { ...previous, manual_pending: [] } : previous)
        })
      }}>
        <h3>Мульты для следующей итерации</h3>
        <table className="data-grid dense"><thead><tr><th>Скважина</th><th>ГДИ</th><th>WPIMULT</th><th>DFAC</th>{manualSkin && <th>Поправка скина</th>}</tr></thead>
          <tbody>{waiting.map((r, i) => <tr key={r.well + r.date}><td><button type="button" className="link" onClick={() => selectStudy(r)}>{r.well}</button></td><td>{r.date}</td>
            <td><input aria-label={'WPIMULT ' + r.well + ' ' + r.date} name={'inc' + i} type="number" min={0} step="any" required defaultValue={r.inc} /></td>
            <td><input aria-label={'DFAC ' + r.well + ' ' + r.date} name={'d' + i} type="number" min={0} step="any" required defaultValue={r.d ?? 0} /></td>
            {manualSkin && <td>{r.skin_bounds && <input aria-label={'Поправка скина ' + r.well + ' ' + r.date}
              name={'skin' + i} type="number" step="any" min={r.skin_bounds[0]} max={r.skin_bounds[1]}
              required defaultValue={r.skin_delta} />}</td>}
          </tr>)}</tbody>
        </table>
        <button disabled={busy} className="primary" type="submit">Применить мульты и продолжить</button>
      </form>}
      {id && <p className="muted small">В файле разрешите макросы, чтобы работали стрелки переключения исследований.</p>}
      {missing.length > 0 && <p className="muted small">{missing.join('; ')}.</p>}
      {finished && <p className="note">Готово: скважин с подобранными мультами {results.length}, ошибка депрессии в среднем {fmt(results.length ? results.reduce((a, r) => a + (r.err ?? 0), 0) / results.length : null, 1)} %. Проверьте таблицу ниже и запишите include в модель.</p>}
      {finished && <div className="row"><button className="primary" disabled={busy} onClick={() => write(0)}>Записать include (все даты)</button></div>}

      <details>
        <summary className="muted">Дополнительно</summary>
        <div className="row">
          <label className="grow">Программа tNavigator (Windows: tNavigator*.exe, РЕД ОС: tNavigator-con)
            <input value={o.exe || ''} onChange={e => upd('exe', e.target.value)} list="tnav-exe" placeholder={d?.exe || 'Путь к исполняемому файлу'} />
            <datalist id="tnav-exe">{(info?.candidates || []).map(c => <option key={c} value={c} />)}</datalist></label>
          <button disabled={busy} onClick={() => guard(async () => { const r = await pickFile(eff.exe); if (r.path) upd('exe', r.path) })}>Выбрать…</button>
        </div>
        {info && <div className="row">
          {(info.search.status === 'running' || info.search.status === 'stopping')
            ? <><span className="muted small">{info.search.status === 'stopping' ? 'Остановка поиска…' : 'Поиск tNavigator продолжается в фоне. Можно выбрать файл вручную.'}</span>
                <button type="button" disabled={info.search.status === 'stopping'} onClick={() => controlLoopExecutables('stop').then(search => setInfo(old => old ? { ...old, search } : old)).catch(e => setMsg((e as Error).message))}>Остановить поиск</button></>
            : <button type="button" onClick={() => controlLoopExecutables('start').then(search => setInfo(old => old ? { ...old, search } : old)).catch(e => setMsg((e as Error).message))}>Найти версии tNavigator</button>}
        </div>}
        {info?.search.status === 'failed' && <p className="note warn">Поиск tNavigator завершился с ошибкой: {info.search.error}. Укажите файл вручную.</p>}
        <div className="row">
          <label className="grow">Модель (.data), оригинал только читается
            <input value={o.model || ''} onChange={e => upd('model', e.target.value)} placeholder={d?.model || 'Путь к файлу .data модели'} /></label>
          <button disabled={busy} onClick={() => guard(async () => { const r = await pickFile(eff.model); if (r.path) upd('model', r.path) })}>Выбрать…</button>
        </div>
        <div className="row">
          <label className="grow">Рабочая папка (копия результатов модели, нужно столько места, сколько занимает RESULTS)
            <input value={o.workdir || ''} onChange={e => upd('workdir', e.target.value)} placeholder={d?.workdir || 'Папка на диске с запасом места'} /></label>
          <button disabled={busy} onClick={() => guard(async () => { const f = await pickFolder(eff.workdir); if (f) upd('workdir', f) })}>Выбрать папку…</button>
        </div>
        <div className="row">
          <label>Порог приёмки, %<input style={{ width: 70 }} value={o.threshold_pct ?? ''} onChange={e => upd('threshold_pct', e.target.value as unknown as number)} /></label>
          <label title="Когда цель достигнута по всей группе, новые прогоны не нужны. Пока есть обязательные пробы, можно уточнять и достигнутые настройки. Более строгий порог приёмки скважины имеет приоритет.">Цель ранней остановки, %
            <input type="number" min={0} step="any" style={{ width: 70 }} value={o.early_stop_pct ?? 2}
              onChange={e => upd('early_stop_pct', e.target.value as unknown as number)} />
          </label>
          <label>Максимум повторов после базового прогона<input style={{ width: 70 }} value={o.max_iter ?? ''} onChange={e => upd('max_iter', e.target.value as unknown as number)} /></label>
          <label title="Поправка прибавляется к исходному скину рабочих соединений. Скин и WPIMULT могут давать близкий отклик, поэтому подбор предпочитает умеренные изменения обоих параметров.">
            <input type="checkbox" checked={o.tune_skin ?? false} onChange={e => upd('tune_skin', e.target.checked)} />
            Подбирать скин-фактор
          </label>
          {o.tune_skin && <>
            <label title="Граница для итогового скина каждого рабочего соединения. Для скважин после стимуляции можно задать отрицательное значение.">
              Итоговый скин от<input type="number" step="any" value={Number.isNaN(o.skin_abs_min) ? '' : o.skin_abs_min ?? -2}
                onChange={e => upd('skin_abs_min', e.currentTarget.valueAsNumber)} />
            </label>
            <label title="Граница для итогового скина каждого рабочего соединения. Значения выше 150 можно задать вручную.">
              Итоговый скин до<input type="number" step="any" value={Number.isNaN(o.skin_abs_max) ? '' : o.skin_abs_max ?? 150}
                onChange={e => upd('skin_abs_max', e.currentTarget.valueAsNumber)} />
            </label>
          </>}
          <label>Мера для режимных точек<select value={o.metric} onChange={e => upd('metric', e.target.value as 'regimes' | 'dp2')}>
            {Object.entries(METRIC).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
          {mode === 'dates' && <label>Одна дата (пусто — все)<input style={{ width: 130 }} value={o.date || ''} onChange={e => { upd('date', e.target.value); upd('batch', !e.target.value) }} placeholder="ГГГГ-ММ-ДД" /></label>}
          <label>Работа на режиме, мин <input type="number" min={1} step="any" value={o.work_min || 60} onChange={e => upd('work_min', Number(e.target.value))} /></label>
          <label>Отдых между режимами, мин <input type="number" min={0} step="any" value={o.rest_min ?? 30} onChange={e => upd('rest_min', Number(e.target.value))} /></label>
          {mode === 'dates' && <label>Шаг рестарта вручную<input style={{ width: 90 }} value={o.restart || ''} onChange={e => upd('restart', e.target.value)} placeholder="авто" /></label>}
        </div>
        <div className="row">
          <label className="grow">Снимки модели (папка запуска или snapshots.pkl из калькулятора), необязательно
            <input value={o.snapshots || ''} onChange={e => upd('snapshots', e.target.value)} placeholder="Пусто — программа сама выполнит базовый прогон" /></label>
          {d?.snapshots && <button disabled={busy || running} onClick={() => upd('snapshots', d.snapshots)}>Взять последний снимок комплекта</button>}
          <label title="Ускорение расчёта на видеокарте NVIDIA (ключ --use-gpu). Если видеокарты или ключа нет, расчёт идёт на CPU и в журнале написана причина"><input type="checkbox" checked={o.gpu !== false} onChange={e => upd('gpu', e.target.checked)} /> Считать на GPU</label>
        </div>
        <p className="muted small">{mode === 'dates' ? 'Снимки используются для расчёта мультов. При выборе «Принять по формуле» часть скважин может обойтись без прогона.' : 'Снимки используются для расчёта мультов. Групповой базовый прогон по режимам ГДИ нужен для сравнения модели с исследованиями; шаги рестарта определяются по сохранённым кубам.'}</p>
        {mode === 'dates' && <p className="muted small">Шаг рестарта берётся из журнала расчёта модели (RESULTS/*.job.log); вручную нужен только если журнала нет. Прогоны идут строго по одному, от поздних дат к ранним (рестарт с ранней даты перезаписывает шаги, нужные для поздних). Порог по скважине задаётся в настройках критерия депрессии и приоритетнее общего.</p>}
      </details>
      {msg && <p className="note">{msg}</p>}
      {(bs || st)?.gpu_note && <p className="note" role="status">{(bs || st)?.gpu_note}</p>}
      {(bs || st)?.source_restart && <p className="muted small">Последний сохранённый рестарт оригинала: {(bs || st)?.source_restart?.date}, шаг {(bs || st)?.source_restart?.step}.</p>}
      {(bs || st)?.work_restart && <p className="muted small">До сверки рабочей копии: {(bs || st)?.work_restart?.date}, шаг {(bs || st)?.work_restart?.step}.</p>}
      {st?.job && running && <p className="muted small">tNavigator: шаг {st.job.step || '…'}, {fmt(st.job.seconds, 0)} с</p>}
      {st?.skipped_dates && st.skipped_dates.length > 0 && <p className="muted small">Один цикл ведётся по одной дате ГДИ: скважины с другой датой ({st.skipped_dates.join(', ')}) пропущены; запустите цикл для их даты отдельно.</p>}
      {(bs || st) && <AdaptWorkspace batch={bs} loop={st} verification={ver}
        selected={selected} select={setSelection} busy={busy} write={write} />}
      {bs && <details>
        <summary>Очередь по датам и выгрузка include</summary>
        <Tables scope="adapt-batch" tables={[tableOf('adapt-batch', 'Очередь по датам', [['Дата ГДИ', 'text'], ['Скважин', 'number', 0], ['Статус', 'text'], ['Прогонов', 'number', 0], ['Макс. ошибка, %', 'number', 1], ['Примечание', 'text']],
          bs.dates.map(d => {
            const errors = Object.values(d.results).flatMap(r => r.err == null ? [] : [r.err])
            return [d.date, d.wells.length, { queued: 'в очереди', running: 'идёт', done: 'готово', accepted: 'принято по формуле', skipped: 'пропущено', failed: 'ошибка' }[d.status],
              d.runs, errors.length ? Math.max(...errors) : null, d.message || '']
          }))]} onRow={(_t, i) => {
            const date = bs.dates[i]
            selectStudy({ date: date.date, well: date.wells.includes(selected.well) ? selected.well : date.wells[0] || '' })
          }} />
        <div className="row"><button disabled={busy} onClick={() => write(0)}>Записать include очереди (все даты)</button></div>
        {hasSkin ? <p className="muted small">Поправки скина записываются на даты проверенных ГДИ.</p> : <div className="row">
          <label>Одна дата для всех мультов <input type="date" value={incDate} onChange={e => setIncDate(e.target.value)} /></label>
          <button disabled={busy || !incDate} onClick={() => write(0, incDate)}>Записать include на одну дату</button>
        </div>}
        <p className="muted small">Выбранная дата задаёт начало применения поправок. Ставьте каждый блок после исходных команд этой даты. Дополнительные блоки восстанавливают WPIMULT после реперфорации.</p>
      </details>}
      <h3>Подтверждение по каждому исследованию ГДИ</h3>
      <p className="muted small">По каждому исследованию видно, был ли прогон и уложилась ли ошибка по выбранной цели в порог. Подтверждение доступно и во время расчёта.</p>
      <div className="row"><button disabled={busy} onClick={() => guard(async () => setVer(await adaptVerify(req())))}>Показать подтверждение</button>
        {ver?.xlsx && <span className="muted small">Книга Excel: {ver.xlsx}</span>}</div>
      {ver && <>
        <p className="lead">Всего исследований: <b>{ver.summary.total}</b>; прогнано на модели: <b>{ver.summary.ran_on_model}</b>; настроены: <b>{ver.summary['настроена']}</b>; не настроены: <b>{ver.summary['не настроена']}</b>;
          приняты по формуле без прогона: {ver.summary['принята по формуле, без прогона']}; не прогонялись: <b>{ver.summary['не прогонялась']}</b>.</p>
        <label>Поиск в подтверждении <input type="search" value={verifyQuery} onChange={event => setVerifyQuery(event.target.value)} placeholder="Номер скважины" /></label>
        <Tables scope="adapt-verify" tables={[tableOf('adapt-verify', 'Подтверждение', [['Скважина', 'text'], ['Дата ГДИ', 'text'], ['Дата в БД (исправлена)', 'text'], ['Прогнано на модели', 'text'], ['Статус', 'text'],
          ['Ошибка, %', 'number', 1], ['Порог, %', 'number', 1], ['Итерация', 'number', 0], ['Мульт', 'number', 3], ['Режимов', 'number', 0], ['Причина', 'text']],
          verifyRows.map(r => [r.well, r.date, r.date_orig, r.ran_on_model ? 'да' : 'нет', r.status, r.err_pct, r.threshold_pct, r.iteration, r.pi_mult, r.regimes.length || null, r.reason]))]} onRow={(_t, i) => selectStudy(verifyRows[i])} />
        <h4>Давления и дебит по режимам: ГДИ и модель до и после настройки</h4>
        <p className="muted small">Давления абсолютные, бар; дебит, м³/сут. «До» - прогон исходной модели с действующими коэффициентами из расписания (его нет, если исследование принято по формуле без прогона); «после» - лучший прогон. Прочерк: значения нет, а не ноль.</p>
        <Tables scope="adapt-regimes" tables={[tableOf('adapt-regimes', 'Давления и дебит по режимам', [['Скважина', 'text'], ['Дата ГДИ', 'text'], ['Режим', 'number', 0], ['Дебит, м³/сут', 'number', 1],
          ['Pпл ГДИ, бар', 'number', 2], ['Pзаб ГДИ, бар', 'number', 2], ['Депрессия ГДИ, бар', 'number', 2],
          ['Pпл модели до, бар', 'number', 2], ['Pзаб модели до, бар', 'number', 2], ['Депрессия модели до, бар', 'number', 2],
          ['Pпл модели после, бар', 'number', 2], ['Pзаб модели после, бар', 'number', 2], ['Депрессия модели после, бар', 'number', 2],
          ['Отклонение от замера, %', 'number', 1], ['Достигнутый дебит, м³/сут', 'number', 1],
          ['ΔP² по кривой при дебите модели, бар²', 'number', 2], ['Отклонение ΔP² от кривой, %', 'number', 1]],
          regimeRows.map(({ row: r, regime: x, index: i }) => [r.well, r.date, i + 1, x.q, x.p_res_gdi, x.bhp_gdi, x.dep_gdi, x.p_res_model_before, x.bhp_model_before, x.dep_model_before,
            x.p_res_model, x.bhp_model, x.dep_model, x.err_pct, x.q_model ?? null, x.dp2_curve ?? null, x.err_curve_pct ?? null]))]} onRow={(_t, i) => selectStudy(regimeRows[i].row)} />
      </>}
    </section>
  )
}
