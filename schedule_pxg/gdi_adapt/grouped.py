"""Тесты нескольких дат в одном прогоне с сохранением истории между ГДИ."""
from __future__ import annotations

import json
import copy
import math
import os
import tempfile
import threading
import uuid
from datetime import datetime, timedelta
from collections import defaultdict
from pathlib import Path

from . import autoloop as al, case_build as cb, regime_run as rr, schedule_mults as sm
from .data_patch import scan_dates
from .errors import AdaptError, PhaseMismatch
from .model_phases import ModelCells, assess_snapshot, check_cells
from .rsm import parse_rsm


def intervals(studies, steps, mode):
    groups = defaultdict(list)
    ordered = sorted(steps, key=lambda item: item[1])
    for gdi in studies:
        eligible = [item for item in ordered if item[1] <= gdi.date]
        if not eligible:
            raise ValueError(f'{gdi.wname} на {gdi.date:%d.%m.%Y}: нет сохранённого рестарта до ГДИ.')
        key = eligible[-1]
        groups[key].append(gdi)
    if mode == 'full' and groups:
        first = min(groups, key=lambda item: item[1])
        return [(first, sorted(studies, key=lambda g: (g.date, g.wname)))]
    return sorted(groups.items(), key=lambda item: item[0][1], reverse=True)


def _history(model):
    text, _ = cb._read(model)
    lines = text.splitlines()
    start, stop = cb._split_sections(lines)

    def check(path, child_lines, depth):
        if scan_dates(child_lines):
            raise cb.CaseError('Групповой режим не поддерживает смешанные DATES в расписании и вложенном INCLUDE: ' + path)

    model_dir = os.path.dirname(os.path.abspath(model))
    body = lines[start + 1:stop]
    schedule = []
    cursor = 0
    for i, j, name in cb.include_records(body):
        schedule.extend(body[cursor:i])
        path = cb.require_include(name, model_dir, model_dir)
        text, _ = cb.read_schedule_file(path, model_dir)
        schedule.extend(cb.expand_includes(text.splitlines(), os.path.dirname(path), model_dir,
                                           (os.path.normcase(os.path.realpath(path)),), check))
        cursor = j + 1
    schedule.extend(body[cursor:])
    blocks = scan_dates(schedule)
    events = defaultdict(list)
    events[None] = schedule[:blocks[0]['start']] if blocks else schedule
    for i, block in enumerate(blocks):
        for _, date in block['items']:
            events[date]
        if block['items']:
            end = blocks[i + 1]['start'] if i + 1 < len(blocks) else len(schedule)
            events[block['items'][-1][1]].extend(schedule[block['end'] + 1:end])
    return events


def build_case(model, work, by_day, mults, settings, fixed=None, end_date=None, history=None, mult_events=None):
    dates = sorted(by_day)
    if not dates:
        raise ValueError('В прогоне нет исследований.')
    if history is None:
        history = _history(model)
    first = min([dates[0], *(key[0] for key in (fixed or {}))])
    all_wells = sorted({g.wname for studies in by_day.values() for g in studies})
    case = cb.build_case(model, work, first, {}, wells=all_wells, name='grouped',
                         work_min=settings.work_min, rest_min=settings.rest_min, work_steps=settings.work_steps, prefix_only=True)
    generated, encoding = cb._read(case['include'])
    chunks = [generated]
    steps = {}
    now = None
    history_lines = list(history.get(None, []))
    source_days = iter(sorted(day for day in history if day is not None))
    next_day = next(source_days, None)
    fixed = fixed or {}
    changes = {**fixed, **mults}
    if mult_events is None:
        mult_events = sm.read_events(model)
    corrections = sm.correction_blocks(mult_events, changes, until=end_date or dates[-1])
    for date in sorted((set(history) - {None}) | set(by_day) | set(corrections)):
        if date < first or date > max(dates):
            continue
        original = history.get(date, [])
        if now is not None and date < now:
            if date not in by_day and date not in corrections and not any(cb._clean(line) for line in original):
                continue
            raise cb.CaseError(f'Режимы ГДИ перекрывают события расписания на {date:%d.%m.%Y}. '
                               'Уменьшите время работы и отдыха или используйте прогоны по датам.')
        if any(cb._clean(line).upper() in ('TSTEP', 'TIME', 'END') for line in original):
            raise cb.CaseError('Групповой прогон требует календарного расписания DATES без TSTEP, TIME и END между ГДИ.')
        at = [] if date == now else ['DATES', rr._fmt(date) + ' /', '/']
        correction = corrections.get(date, [])
        if date not in by_day:
            chunks.append('\n'.join(at + original + correction))
            now = date
            continue
        while next_day is not None and next_day <= date:
            history_lines.extend(history[next_day])
            next_day = next(source_days, None)
        rates = {g.wname: g.q for g in by_day[date]}
        if len(rates) != len(by_day[date]):
            raise cb.CaseError('Повтор исследования одной скважины на ту же дату в группе.')
        # На дату ГДИ сначала применяем события исходного расписания, затем тестовые режимы.
        text, results, _ = rr.build_test_schedule('', date, rates, step_days=settings.step_days,
                                                  extra_lines=original + correction,
                                                  prior_text='\n'.join(history_lines), work_min=settings.work_min,
                                                  rest_min=settings.rest_min, work_steps=settings.work_steps)
        schedule = text.splitlines()
        calendar = scan_dates(schedule)
        if not calendar:
            raise cb.CaseError('Не найдены даты тестовых режимов.')
        # Финальный дополнительный день нужен одиночному прогону. В группе достаточно конца последнего режима.
        last = calendar[-1]
        start_index = calendar[0]['end'] + 1 if date == now else 0
        now = max(step.end for step in results) + timedelta(minutes=settings.rest_min)
        if any(date < day < now and any(cb._clean(line) for line in lines)
               for day, lines in history.items() if day is not None):
            raise cb.CaseError(f'Тест с {date:%d.%m.%Y} перекрывает исходные события расписания.')
        if end_date is not None and now > end_date:
            raise cb.CaseError(f'Тест с {date:%d.%m.%Y} выходит за следующий сохранённый рестарт.')
        chunks.append('\n'.join(schedule[start_index:last['start']]))
        steps[date] = results
    if end_date is not None:
        for date, original in sorted((day, lines) for day, lines in history.items() if day is not None):
            if not now <= date <= end_date or date <= max(dates):
                continue
            if any(cb._clean(line).upper() in ('TSTEP', 'TIME', 'END') for line in original):
                raise cb.CaseError('Календарь до следующего рестарта содержит TSTEP, TIME или END.')
            at = [] if date == now else ['DATES', rr._fmt(date) + ' /', '/']
            chunks.append('\n'.join(at + original + corrections.get(date, [])))
            now = date
        if end_date > now:
            chunks.append('DATES\n' + rr._fmt(end_date) + ' /\n/')
    Path(case['include']).write_text('\n'.join(chunks) + '\n', encoding=encoding)
    case['study_steps'] = steps
    return case


class GroupedBatch(al.AutoBatch):
    def __init__(self, model, workdir, runner, studies, cfg, pvt, settings, mode, manual, snapshots=None):
        super().__init__(model, workdir, runner, studies, cfg, pvt, settings, snapshots=snapshots)
        self.studies, self.mode, self.manual = studies, mode, manual
        self.state.update(mode=mode, run_id=uuid.uuid4().hex)
        self.state['manual_pending'] = []
        self._answers = None
        self._ready = threading.Event()
        for item in self.state['dates']:
            item.update(status='queued', results={}, runs=0)

    def _load(self):
        # Итерации разных режимов нельзя подхватывать по совпадению списка скважин.
        pass

    def stop(self):
        super().stop()
        self._ready.set()

    def submit(self, rows):
        waiting = {(item['date'], item['well']): item for item in self.state['manual_pending']}
        if not waiting or self._ready.is_set():
            raise ValueError('Цикл не ждёт ручных мультов.')
        values = {}
        for row in rows:
            key = (row['date'], row['well'])
            if key not in waiting or key in values:
                raise ValueError('Укажите по одной паре мультов для каждого ожидающего исследования.')
            mult, dfac = float(row['inc']), float(row['d'])
            (lo, hi), (lo_d, hi_d) = self.cfg.bounds_for(key[1])
            if not (lo <= mult <= hi and lo_d <= dfac <= hi_d):
                raise ValueError(f'{key[1]}: WPIMULT или DFAC за допустимыми границами.')
            pending = waiting[key]
            result = {'inc': mult, 'd': dfac, 'source': 'введено инженером'}
            if pending.get('skin_bounds'):
                lo_skin, hi_skin = pending['skin_bounds']
                skin = float(row.get('skin_delta', pending['skin_delta']))
                if not lo_skin <= skin <= hi_skin:
                    raise ValueError(f'{key[1]}: поправка скина за допустимыми границами.')
                result.update(skin_delta=skin, skin_bounds=pending['skin_bounds'], skin_cells=pending['skin_cells'],
                              skin_step=pending.get('skin_step', 5.0))
            values[key] = result
        if values.keys() != waiting.keys():
            raise ValueError('Заполните значения для всех ожидающих исследований.')
        self._answers = values
        self._ready.set()

    def _manual_pairs(self, proposed):
        self._ready.clear()
        self.state['manual_pending'] = [dict(date=date.strftime('%Y-%m-%d'), well=well, **pair)
                                        for (date, well), pair in sorted(proposed.items())]
        self._push(message='Ожидаю решения инженера по WPIMULT и DFAC')
        while not self.cancel.is_set() and not self._ready.wait(0.5):
            pass
        if self.cancel.is_set():
            raise al.Cancelled()
        values = self._answers
        self.state['manual_pending'] = []
        return {(datetime.strptime(date, '%Y-%m-%d'), well): pair for (date, well), pair in values.items()}

    def _save_report(self, date, report):
        path = Path(self.workdir) / ('loop_' + date.strftime('%Y-%m-%d') + '.json')
        # Разные запуски не должны перезаписывать незавершённый файл предыдущего расчёта.
        fd, temporary = tempfile.mkstemp(prefix=path.stem + '.', suffix='.tmp', dir=path.parent)
        tmp = Path(temporary)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(report, stream, ensure_ascii=False)
        except BaseException:
            # Неполный файл нельзя принять за сохранённый результат.
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

        waiting = False
        previous_message = self.state.get('message', '')
        while True:
            try:
                tmp.replace(path)
                if waiting:
                    self.state.pop('pending_report', None)
                    self._push(message=previous_message)
                return
            except PermissionError as exc:
                # На Windows открытый читателем JSON может кратковременно блокировать замену.
                if not waiting:
                    waiting = True
                    self.state['pending_report'] = str(tmp)
                    self._push(message=f'Ожидание доступа к файлу {path.name}. '
                                       'Освободите файл, если ожидание продолжается; расчёт продолжится автоматически.')
                if self.cancel.wait(0.5):
                    self.state['pending_report'] = str(tmp)
                    raise al.Cancelled() from exc
            except OSError as exc:
                self.state['pending_report'] = str(tmp)
                raise OSError(f'Не удалось сохранить {path}. Данные последнего прогона сохранены в {tmp}: {exc}') from exc

    def run(self):
        self._push(status='running', message='Читаю сохранённые шаги рестарта')
        try:
            root = Path(self.model_data).parent
            base = Path(self.model_data).stem
            files = cb.results_files(str(root), base)
            meta = [path for path in files if Path(path).name.casefold() == 'outsol_ts_maps.meta'
                    and Path(path).parent.name.casefold() == base.casefold()]
            if len(meta) != 1:
                raise ValueError('Для группового режима нужен файл outsol_ts_maps.meta исходной модели.')
            steps = cb.restart_steps_from_meta(meta[0])
            groups = intervals(self.studies, steps, self.mode)
            cells = ModelCells(self.model_data)
            history = _history(self.model_data)
            mult_events = list(sm.read_events(self.model_data))
            studies = [(g.date, g.wname) for g in self.studies]
            originals = sm.baseline(mult_events, studies)
            original_connections = sm.skin_connections(mult_events, studies) if self.st.tune_skin else {}
            history_lines = list(history.get(None, []))
            rates = {}
            names = {g.wname for g in self.studies}
            original_days = iter(sorted(day for day in history if day is not None))
            next_day = next(original_days, None)
            for date in sorted({g.date for g in self.studies}):
                while next_day is not None and next_day <= date:
                    history_lines.extend(history[next_day])
                    next_day = next(original_days, None)
                rates[date] = rr.last_hist_gas_rates(history_lines, names)
            items = {datetime.strptime(item['date'], '%Y-%m-%d'): item for item in self.state['dates']}
            for (restart, restart_date), group in groups:
                if self.cancel.is_set():
                    raise al.Cancelled()
                active = {}
                reports = {}
                for g in group:
                    active.setdefault(g.date, []).append(g)
                    reports.setdefault(g.date, dict(date=g.date.strftime('%Y-%m-%d'), wells=[], iterations=[],
                        thresholds={}, metric=self.st.metric, skipped={}, status='running', message='', stop_reason='',
                        run_id=self.state['run_id']))
                    report = reports[g.date]
                    report['wells'].append(g.wname)
                    report['thresholds'][g.wname] = self.st.thr(g.wname)
                    if g.wname not in rates[g.date]:
                        active[g.date].remove(g)
                        report['skipped'][g.wname] = str(rr.NoHistoryError([g.wname]))
                        continue
                    try:
                        rows, note = cells.read(g.wname, g.date, self.cfg.max_step_shift_days)
                        check_cells(rows, note)
                    except PhaseMismatch as exc:
                        active[g.date].remove(g)
                        report['skipped'][g.wname] = str(exc)
                active = {date: group for date, group in active.items() if group}
                first_study_for_well = {}
                for g in sorted(group, key=lambda g: g.date):
                    first_study_for_well.setdefault(g.wname, g.date)
                proposed, fixed = {}, {}
                samples = {}
                reached = set()
                measured, tried, damping, observations, targets = {}, {}, {}, {}, {}
                end = next((date for _, date in sorted(steps, key=lambda step: step[1]) if date > restart_date), None)
                for k in range(self.st.max_iter + 1):
                    if not active:
                        break
                    if self.cancel.is_set():
                        raise al.Cancelled()
                    if k and self.manual:
                        proposed = self._manual_pairs(proposed)
                    for date in active:
                        items[date]['status'] = 'running'
                    self._push(message=f'Рестарт {restart_date:%d.%m.%Y}, итерация {k}')
                    case = build_case(self.model_data, self.workdir, active, proposed, self.st, fixed,
                                      end_date=end if self.mode == 'intervals' and k == 0 else None, history=history, mult_events=mult_events)
                    rsm_path = self.runner.run(case, restart, f'группа {restart}, итерация {k}', self.cancel)
                    series = parse_rsm(rsm_path)
                    next_active, next_pairs = {}, {}
                    for date, studies in active.items():
                        item, report = items[date], reports[date]
                        model_rows = rr.model_regimes(series, case['study_steps'][date], case['model_start'])
                        iteration = {'k': k, 'label': f'Группа {restart}', 'wells': {}, 'mults': {}, 'rsm': rsm_path, 'restart': restart,
                                     'regime_steps': rr.report_schedule(case['study_steps'][date]),
                                     'at': datetime.now().isoformat(timespec='seconds')}
                        for g in studies:
                            key = (date, g.wname)
                            result = rr.compare_with_gdi(model_rows[g.wname], g.wbp, g.bhp, self.cfg.ab_q_units)
                            err = al._f(result['err_dp2_pct'] if self.st.metric == 'dp2' else result['err_dep_pct'])
                            rate_notes = rr.regime_issues(model_rows[g.wname], result, len(g.q))
                            complete = not rate_notes
                            row = dict(err=err if complete else None, err_dp2=al._f(result['err_dp2_pct']),
                                       err_dep=al._f(result['err_dep_pct']), p_res_gap=al._f(result['p_res_gap']),
                                       q=list(map(float, g.q)), ab_q_scale=al.CONVERSION['flow_rate'][self.cfg.ab_q_units],
                                       dep_model=[al._f(v) for v in result['dep_model']],
                                       dp2_gdi=[al._f(v) for v in result['dp2_gdi']],
                                       dp2_model=[al._f(v) for v in result['dp2_model']],
                                       q_model=[al._f(regime.get('q_model', q)) for q, regime in zip(g.q, model_rows[g.wname])],
                                       dep_gdi=[al._f(v) for v in result['dep_gdi']], a_gdi=al._f(g.a), b_gdi=al._f(g.b),
                                       a_model=al._f(result['a_model']), b_model=al._f(result['b_model']), phase_notes=rate_notes,
                                       p_res_gdi=[al._f(v) for v in g.wbp], bhp_gdi=[al._f(v) for v in g.bhp],
                                       p_res_model=[al._f(r.get('wbp')) for r in model_rows[g.wname]],
                                       bhp_model=[al._f(r.get('wbhp')) for r in model_rows[g.wname]])
                            if k == 0:
                                row['schedule_mults'] = originals[key]
                            iteration['wells'][g.wname] = row
                            if self.st.target == 'auto_curve':
                                if k == 0:
                                    targets[key] = al.curve_target.choose(g, self.st, self.cfg.ab_q_units, complete)
                                al.curve_target.score(row, g, targets[key], self.cfg.ab_q_units, k, complete)
                                err = row.get('err_curve') if k == 0 and targets[key].curve else row['err']
                            current = proposed.get(key, {'inc': 1.0, 'd': None, 'source': 'текущая модель'})
                            if k:
                                iteration['mults'][g.wname] = current
                                tried.setdefault(key, set()).add(al.pair_key(current))
                            snapshot = skin_snapshot = None
                            snapshot_error = None
                            try:
                                timestamp = (date - case['model_start']).total_seconds() / 86400
                                # Ручной снимок относится к конкретному исследованию и описывает исходную модель.
                                # Копия нужна: attach дополняет снимок фазовыми данными текущей даты.
                                selected = (al.snapshots_for(self.snapshots, [g]) or {}).get(g.wname)
                                snapshot = copy.deepcopy(selected) if selected is not None else rr.snapshot_with_fallback(
                                    series, g.wname, timestamp, [r['t'] for r in model_rows[g.wname]])
                                cells.attach(snapshot, g, self.cfg)
                                if self.st.tune_skin and k == 0:
                                    try:
                                        skin_snapshot = snapshot if selected is None else rr.snapshot_with_fallback(
                                            series, g.wname, timestamp, [r['t'] for r in model_rows[g.wname]])
                                        if skin_snapshot is not snapshot:
                                            cells.attach(skin_snapshot, g, self.cfg)
                                    except ValueError as exc:
                                        skin_snapshot = None
                                        row['phase_notes'].append(str(exc))
                                row['phase_notes'].extend(assess_snapshot(snapshot, self.pvt))
                            except PhaseMismatch as exc:
                                row['err'] = None
                                report['skipped'][g.wname] = str(exc)
                                continue
                            except (AdaptError, ValueError, KeyError) as exc:
                                snapshot_error = exc
                                row['phase_notes'].append(str(exc))
                            old = item['results'].get(g.wname)
                            if row['err'] is not None and err is not None and (old is None or err < old['err']):
                                item['results'][g.wname] = dict(**current, err=err, k=k)
                            if k and not complete:
                                reason = 'Подбор остановлен: ' + ' '.join(rate_notes)
                                report['skipped'][g.wname] = reason
                                if old is not None:
                                    fixed[key] = old
                                continue
                            reason = self.st.target_reached(g.wname, err) if row['err'] is not None else ''
                            if reason:
                                if key not in reached or item['results'][g.wname]['k'] == k:
                                    report.setdefault('stopped', {})[g.wname] = reason
                                reached.add(key)
                                if k == 0:
                                    report.setdefault('baseline_met', []).append(g.wname)
                                if err <= 1e-8:
                                    if k or first_study_for_well[g.wname] < date:
                                        fixed[key] = item['results'][g.wname]
                                    continue
                            if k == self.st.max_iter:
                                if not complete:
                                    report['skipped'][g.wname] = ' '.join(rate_notes) or 'Нет давления на всех режимах ГДИ.'
                                continue
                            if k and complete and err is not None and not self.manual:
                                samples.setdefault(key, []).append((current, row))
                                reason = al.stop_by_response(samples[key], self.st, self.st.thr(g.wname))
                                if reason:
                                    report.setdefault('stopped', {})[g.wname] = reason
                                    fixed[key] = item['results'][g.wname]
                                    continue
                            if k and complete and row['a_model'] is not None and row['b_model'] is not None and err is not None:
                                if complete:
                                    observations.setdefault(key, []).append((current, row))
                                previous = measured.get(key)
                                score = (not complete, err)
                                if previous is None or score < previous[0]:
                                    measured[key] = (score, current, row)
                                    damping[key] = 1.0
                                else:
                                    damping[key] *= 0.5
                            try:
                                if key in measured:
                                    _, best_pair, best_row = measured[key]
                                    pair = al.response_correction(best_pair, best_row, observations.get(key, []), self.st,
                                                                  self.cfg.bounds_for(g.wname), damping[key])
                                    pair['source'] = 'уточнение по отклику модели'
                                else:
                                    if snapshot_error is not None:
                                        raise snapshot_error
                                    target = targets.get(key, al.curve_target.Target())
                                    pair = al.fit_start(target.for_fit(g, self.cfg.ab_q_units), snapshot, self.pvt,
                                                        self.cfg, self.st, original_connections.get(key), skin_snapshot)
                                    (lo, hi), _ = self.cfg.bounds_for(g.wname)
                                    if not math.isfinite(pair['inc']) or not math.isfinite(pair['d']):
                                        raise ValueError('Формула вернула некорректные параметры.')
                                    pair['inc'] = max(lo, min(hi, current['inc'] * pair['inc']))
                            except PhaseMismatch as exc:
                                report['skipped'][g.wname] = str(exc)
                                if g.wname in item['results']:
                                    fixed[key] = item['results'][g.wname]
                                continue
                            except (AdaptError, ValueError, KeyError) as exc:
                                report['skipped'][g.wname] = str(exc)
                                if not self.manual:
                                    if g.wname in item['results']:
                                        fixed[key] = item['results'][g.wname]
                                    continue
                                (lo, hi), (lo_d, hi_d) = self.cfg.bounds_for(g.wname)
                                pair = {'inc': max(lo, min(hi, current['inc'])),
                                        'd': max(lo_d, min(hi_d, current.get('d') or 0.0)),
                                        'source': 'нужна оценка инженера'}
                            if not self.manual and al.pair_key(pair) in tried.get(key, ()):
                                alternative = al.explore_pair(measured[key][1] if key in measured else current,
                                                              tried[key], self.cfg.bounds_for(g.wname))
                                if alternative is None:
                                    report['skipped'][g.wname] = 'Новая пара WPIMULT и DFAC в заданных границах не найдена.'
                                    if g.wname in item['results']:
                                        fixed[key] = item['results'][g.wname]
                                    continue
                                pair = dict(alternative, source='проверка рядом с лучшей парой')
                            next_pairs[key] = pair
                            next_active.setdefault(date, []).append(g)
                        report['iterations'].append(iteration)
                        item['runs'] = len(report['iterations'])
                        self._save_report(date, report)
                    # Уточнение скважин в допуске выполняется вместе с обязательными пробами группы.
                    if next_pairs.keys() <= reached:
                        break
                    active, proposed = next_active, next_pairs
                    self._push()
                for date, report in reports.items():
                    report['status'] = 'done' if report['iterations'] else 'skipped'
                    item = items[date]
                    item['status'] = report['status']
                    item['message'] = ' · '.join(f'{w}: {reason}' for w, reason in {**report['skipped'], **report.get('stopped', {})}.items())
                    self._save_report(date, report)
            self._push(status='done', message='Групповые прогоны завершены')
        except al.Cancelled:
            pending = self.state.get('pending_report')
            message = 'Групповой прогон остановлен'
            if pending:
                message += f'. Последний отчёт ожидает сохранения и находится в {pending}'
            self._push(status='cancelled', message=message)
        except Exception as exc:
            self._push(status='failed', stop_reason=str(exc), message='Ошибка группового прогона')
        return self.state
