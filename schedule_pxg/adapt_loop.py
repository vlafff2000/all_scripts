"""Автоцикл подбора мультов по тестовому прогону модели (вкладка «Адаптация по ГДИ», шаг 7): сервис поверх gdi_adapt.autoloop.

Настройки запуска лежат в `Project.adapt['tnav']` (exe, model, workdir, restart, threshold_pct, max_iter, metric). Цикл идёт в фоне,
экран опрашивает состояние; остановка и откат - кнопками. Решение за инженером: итог цикла - подсказка, include пишется по выбранной итерации.
"""
from __future__ import annotations

import dataclasses
import itertools
import json
import os
import shutil
import threading
from datetime import datetime
from typing import Dict, List, Optional

from .results import is_data_path
from .gdi_adapt import autoloop, case_build, runs as gdi_runs, tnav_run
from .gdi_adapt.snapshot import load_snapshots
from .gdi_adapt.config import Config
from .gdi_adapt.data_patch import _keywords
from .gdi_adapt.mults import MultJournal
from .gdi_adapt.selection import chosen_for_kit

HERE = os.path.dirname(os.path.abspath(__file__))
LOOPS: Dict[str, dict] = {}
_ids = itertools.count(1)
KEYS = ('exe', 'model', 'workdir', 'restart', 'date', 'threshold_pct', 'early_stop_pct', 'max_iter', 'metric', 'wells', 'batch', 'snapshots', 'accept_formula', 'gpu', 'work_min', 'rest_min', 'work_steps', 'copy_ext', 'full_dirs', 'run_mode', 'manual_group', 'target', 'curve_dev_pct', 'tune_skin', 'skin_abs_min', 'skin_abs_max')


def _find_data(path: str) -> str:
    """Файл модели .data рядом с результатами расчёта: в папке результатов или в трёх папках выше."""
    if not path:
        return ''
    if is_data_path(path):
        return path if os.path.isfile(path) else ''
    stem = os.path.splitext(os.path.basename(path.rstrip(chr(92) + '/')))[0].lower()
    d = path if os.path.isdir(path) else os.path.dirname(path)
    for _ in range(4):
        try:
            files = [f for f in os.listdir(d) if f.lower().endswith('.data')]
        except OSError:
            files = []
        if files:
            files.sort(key=lambda f: (os.path.splitext(f)[0].lower() != stem, f.lower()))
            return os.path.join(d, files[0])
        nd = os.path.dirname(d)
        if nd == d:
            break
        d = nd
    return ''


def _model_results_gb(model: str) -> Optional[float]:
    """Размер результатов только этой модели (подпапка RESULTS/<имя .data>); подпапки нет - None."""
    try:
        files = case_build.results_files(os.path.dirname(os.path.abspath(model)), os.path.splitext(os.path.basename(model))[0])
        return sum(os.path.getsize(f) for f in files) / 2 ** 30
    except (OSError, case_build.CaseError):
        return None


def _dir_gb(path: str, cap: int = 5000) -> float:
    total, n = 0, 0
    for root, _d, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
            n += 1
            if n > cap:
                return total / 2 ** 30
    return total / 2 ** 30


def model_schedule_folder(model: str) -> str:
    """Отдельная служебная папка для каждого .data рядом с моделью."""
    import hashlib
    import re

    path = os.path.abspath(model)
    stem = os.path.splitext(os.path.basename(path))[0]
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", stem)
    if safe != stem:
        safe += "-" + hashlib.sha256(stem.encode("utf-8")).hexdigest()[:8]
    return os.path.join(os.path.dirname(path), "Schedule", safe)


def defaults(p, folder: str) -> dict:
    """Всё, что можно определить само, чтобы инженеру оставалась одна кнопка «Запустить»: модель, tNavigator, рабочая папка,
    снимки комплекта. Сохранённые настройки приоритетнее найденного; решение всегда за инженером (любое значение можно изменить)."""
    a = p.adapt or {}
    saved = dict(a.get('tnav') or {})
    res = (p.results or {}).get(a.get('scenario') or '') or next(iter((p.results or {}).values()), '')
    selected = (getattr(p, 'models', {}) or {}).get('selected', [])
    decks = list(dict.fromkeys(path for path in selected if is_data_path(path) and os.path.isfile(path)))
    catalog_model = decks[0] if len(decks) == 1 else ''
    model = str(saved.get('model') or '') or catalog_model or _find_data(res)
    known = tnav_run.quick_executables()
    known += tnav_run.executable_search()['candidates']
    exe = str(saved.get('exe') or '') or next(iter(known), '')
    work = str(saved.get('workdir') or '') or (os.path.join(model_schedule_folder(model), 'gdi_runs') if model else os.path.join(folder, 'adapt_work'))
    snaps = ''
    if a.get('kit'):
        try:
            snaps = gdi_runs.find_snapshots(a['kit'])
        except ValueError:
            snaps = ''
    probe = work
    while probe and not os.path.exists(probe):
        nxt = os.path.dirname(probe)
        if nxt == probe:
            break
        probe = nxt
    try:
        free = shutil.disk_usage(probe).free / 2 ** 30
    except OSError:
        free = None
    res_gb = _model_results_gb(model) if model else None
    return {'model': model, 'exe': exe, 'workdir': work, 'snapshots': snaps, 'free_gb': free, 'results_gb': res_gb,
            'work_exists': os.path.isdir(os.path.join(work, 'RESULTS'))}


class _Restored:
    """Очередь, прочитанная с диска после перезапуска программы: только просмотр результатов, расчёт не идёт."""
    loop = None

    def __init__(self, workdir: str, state: dict):
        self.workdir = workdir
        self.state = state

    def stop(self) -> None:
        return None


def _restore(workdir: str) -> None:
    """После перезапуска LOOPS пуст, и экран адаптации терял все результаты. Если в рабочей папке есть batch.json, регистрируем его
    для просмотра: графики и таблицы дат читаются из loop_<дата>.json, как у идущей очереди."""
    if not workdir or any(getattr(v.get('loop'), 'workdir', None) == workdir for v in LOOPS.values()):
        return
    try:
        with open(os.path.join(workdir, 'batch.json'), encoding='utf-8') as f:
            st = json.load(f)
    except (OSError, ValueError):
        return
    if not isinstance(st, dict) or not isinstance(st.get('dates'), list):
        return
    if st.get('status') in ('running', 'idle'):                       # расчёт оборвался вместе с программой
        st['status'] = 'cancelled'
        st['message'] = 'программа перезапускалась: расчёт не идёт, результаты ниже прочитаны с диска'
    if 'thresholds' not in st:
        # В старых очередях индивидуальные пороги записывались в отчётах отдельных дат.
        thresholds = {}
        for item in st['dates']:
            try:
                date = datetime.strptime(item['date'], '%Y-%m-%d').date().isoformat()
                with open(os.path.join(workdir, f'loop_{date}.json'), encoding='utf-8') as f:
                    report = json.load(f)
                if report.get('run_id') == st.get('run_id'):
                    thresholds.update(report.get('thresholds') or {})
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        st['thresholds'] = thresholds
    LOOPS['restored'] = {'batch': True, 'loop': _Restored(workdir, st), 'runner': None, 'jobs': []}


def info(p, folder: str = '') -> dict:
    saved = dict((p.adapt or {}).get('tnav') or {})
    auto = defaults(p, folder)
    if not LOOPS:
        _restore(auto['workdir'])
        if not LOOPS and folder and not saved.get('workdir'):
            _restore(os.path.join(folder, 'adapt_work'))
    search = tnav_run.executable_search()
    if search['status'] == 'idle':
        search = tnav_run.executable_search(start=True)
    candidates = list(dict.fromkeys(tnav_run.quick_executables(saved.get('exe', '')) + search['candidates']))
    if not auto['exe'] and candidates:
        auto['exe'] = candidates[0]
    return {'saved': saved, 'candidates': candidates, 'search': search, 'defaults': auto,
            'loops': [dict(id=i, **_brief(v)) for i, v in LOOPS.items()]}


def _brief(v: dict) -> dict:
    s = v['loop'].state
    if v.get('batch'):
        return {'status': s['status'], 'date': '', 'wells': [], 'iterations': len(s['dates']), 'batch': True}
    return {'status': s['status'], 'date': s['date'], 'wells': s['wells'], 'iterations': len(s['iterations'])}


def _names(x):
    """Список имён/расширений из настройки (строка через запятую или список); пусто - значения по умолчанию."""
    if isinstance(x, str):
        x = x.replace(';', ',').split(',')
    out = [str(v).strip() for v in (x or []) if str(v).strip()]
    return out or None


def _num(x, cast=float, default=None):
    try:
        return cast(x) if x not in (None, '') else default
    except (TypeError, ValueError):
        raise ValueError('Не удалось прочитать число «%s».' % x)


def start(p, folder: str, opts: dict, sel, cfg: Config) -> dict:
    """Запускает цикл по выбранным исследованиям одной даты ГДИ. opts - поля KEYS из экрана."""
    auto = defaults(p, folder)
    exe = str(opts.get('exe') or auto['exe'] or '').strip().strip('"')
    model = str(opts.get('model') or auto['model'] or '').strip().strip('"')
    requested_work = opts.get('workdir')
    if not requested_work and model and model != auto['model']:
        requested_work = os.path.join(model_schedule_folder(model), 'gdi_runs')
    work = str(requested_work or auto['workdir'] or '').strip().strip('"')
    if 'batch' not in opts:
        opts = dict(opts, batch=True)                  # по умолчанию все даты по очереди
    if not exe or not os.path.isfile(exe):
        raise ValueError('Не нашёл программу tNavigator «%s». Укажите путь к tNavigator*.exe (Windows) или tNavigator-con (РЕД ОС).' % exe)
    bad = tnav_run.exe_problem(exe)
    if bad:
        raise ValueError('Путь к tNavigator: %s.' % bad)
    if not model or not os.path.isfile(model):
        raise ValueError('Не нашёл файл модели .data «%s».' % model)
    if not work:
        raise ValueError('Укажите рабочую папку: в неё копируются результаты модели и пишутся прогоны (нужно место как под RESULTS модели).')
    work = os.path.realpath(work)
    model = os.path.realpath(model)
    if os.path.normcase(work) == os.path.normcase(os.path.dirname(model)):
        raise ValueError('Рабочая папка не может совпадать с папкой модели: оригинал менять нельзя.')
    if any(os.path.normcase(os.path.realpath(entry['loop'].workdir)) == os.path.normcase(work)
           and entry['loop'].state['status'] in ('idle', 'running') for entry in LOOPS.values()):
        raise ValueError('В этой рабочей папке уже выполняется адаптация.')
    chosen = chosen_for_kit(sel, cfg.all_dates)
    if not chosen:
        raise ValueError('Не выбрано ни одной скважины: выполните шаг 4.')
    only = set(str(w) for w in (opts.get('wells') or []))
    gdis = [dataclasses.replace(g, wname=name) for name, g in chosen if not only or name in only]
    if not gdis:
        raise ValueError('После фильтра скважин не осталось исследований для расчёта.')
    run_mode = str(opts.get('run_mode') or 'dates')
    if run_mode not in ('dates', 'intervals', 'full'):
        raise ValueError('Неизвестный режим адаптации.')
    batch = bool(opts.get('batch')) or run_mode != 'dates'
    dates = sorted({g.date for g in gdis})
    want = str(opts.get('date') or '')
    date = next((d for d in dates if d.strftime('%Y-%m-%d') == want), dates[-1])
    group = gdis if batch else [g for g in gdis if g.date == date]
    skipped = [] if batch else [g.wname for g in gdis if g.date != date]
    well_thr = {}
    for g in group:
        metric, thr = cfg.dep_criterion_for(g.wname)
        if thr is not None:
            well_thr[g.wname] = float(thr)
    st = autoloop.LoopSettings(threshold_pct=_num(opts.get('threshold_pct'), float, 10.0), max_iter=_num(opts.get('max_iter'), int, 3),
                               metric=str(opts.get('metric') or 'dp2'), well_threshold=well_thr,
                               early_stop_pct=_num(opts.get('early_stop_pct'), float, 2.0),
                               tune_skin=bool(opts.get('tune_skin')),
                               skin_abs_min=_num(opts.get('skin_abs_min'), float, autoloop.LoopSettings.skin_abs_min),
                               skin_abs_max=_num(opts.get('skin_abs_max'), float, autoloop.LoopSettings.skin_abs_max),
                               target=str(opts.get('target') or 'points'), curve_dev_pct=_num(opts.get('curve_dev_pct'), float, 5.0),
                               work_min=_num(opts.get('work_min'), float, 60.0), rest_min=_num(opts.get('rest_min'), float, 30.0), work_steps=_num(opts.get('work_steps'), int, 1))
    if st.tune_skin and not (-float('inf') < st.skin_abs_min < st.skin_abs_max < float('inf')):
        raise ValueError('Задайте конечные границы итогового скина. Нижняя граница должна быть меньше верхней.')
    if st.work_min == 0:  # прежняя сохранённая настройка «сутки»: переводим на час во всех режимах
        st.work_min = 60.0
    if st.max_iter < 0 or not 0 <= st.threshold_pct < float('inf') or st.metric not in ('dp2', 'regimes'):
        raise ValueError('Задайте допустимые порог, метрику и число итераций.')
    if not 0 <= st.early_stop_pct < float('inf'):
        raise ValueError('Цель ранней остановки должна быть конечным неотрицательным числом.')
    if st.target not in ('points', 'auto_curve') or not 0 <= st.curve_dev_pct < float('inf'):
        raise ValueError('Проверьте режим выбора цели и порог отклонения точек от кривой.')
    if not 0 <= st.work_min < float('inf') or not 0 <= st.rest_min < float('inf') or st.work_steps < 1:
        raise ValueError('Проверьте длительность и число шагов тестового режима.')
    if st.work_min <= 0:
        raise ValueError('Укажите положительную длительность тестового режима в минутах.')
    restart = _num(opts.get('restart'), int, None)
    from .gdi_adapt.model_phases import model_pvt

    pvt = model_pvt(model, warn=lambda *_: None)
    journal = MultJournal(os.path.join(work, 'mult_journal.json'))
    lid = 'loop%d' % next(_ids)
    entry = {'jobs': []}
    gpu = tnav_run.gpu_plan(exe, opts.get('gpu') is not False)          # по умолчанию GPU включён, при отсутствии - откат на CPU с причиной
    runner = autoloop.TnavRunner(exe, work, on_job=lambda j: entry['jobs'].append(j), gpu=gpu['use'])
    snaps = None
    if opts.get('snapshots'):
        snaps = load_snapshots(gdi_runs.find_snapshots(str(opts['snapshots']).strip().strip('"')))
    if run_mode != 'dates':
        from .gdi_adapt.grouped import GroupedBatch

        loop = GroupedBatch(model, work, runner, group, cfg, pvt, st, run_mode,
                            run_mode == 'full' and bool(opts.get('manual_group')), snapshots=snaps)
        entry['batch'] = True
    elif batch:
        # Старые проекты могли сохранять «принять по формуле»: адаптация теперь
        # всегда проверяет выбранные исследования на модели до лимита итераций.
        loop = autoloop.AutoBatch(model, work, runner, group, cfg, pvt, st, restart, journal, snaps, False)
        entry['batch'] = True
    else:
        loop = autoloop.AutoLoop(model, work, runner, group, cfg, pvt, st, restart, journal, snapshots=autoloop.snapshots_for(snaps, group))
        loop.state['skipped_dates'] = skipped
    entry['loop'] = loop
    entry['runner'] = runner
    loop.state['gpu_note'] = gpu['note']

    def go():
        try:
            loop._push(status='running', message='проверяю tNavigator')                   # сразу «идёт»: проверка версии и копия RESULTS могут занять минуты
            loop.state['tnav_version'] = tnav_run.probe(exe)['version']       # версия tNavigator видна в итогах и в журнале
            loop._push(status='running', message='проверяю рабочую копию RESULTS')
            for label, root in (('source', os.path.dirname(model)), ('work', work)):
                step = case_build.last_saved_restart(root, model)
                if step:
                    loop.state[f'{label}_restart'] = {'step': step[0], 'date': step[1].strftime('%Y-%m-%d')}
            case_build.ensure_results(os.path.dirname(os.path.abspath(model)), work, data_name=os.path.basename(model))
            loop.state['link_notes'] = case_build.link_model_folders(os.path.dirname(os.path.abspath(model)), work, text_ext=_names(opts.get('copy_ext')), full_dirs=_names(opts.get('full_dirs')))       # INCLUDE и др. - ссылками, без копий
        except Exception as e:
            loop._push(status='failed', stop_reason='%s: %s' % (type(e).__name__, e), message='ошибка')
            return
        loop.run()
    entry['thread'] = threading.Thread(target=go, daemon=True)
    LOOPS[lid] = entry
    entry['thread'].start()
    p.adapt = dict(p.adapt or {}, tnav={k: opts.get(k) for k in KEYS if k in opts})
    p.save(folder)
    return {'id': lid}


def _get(lid: str) -> dict:
    if lid not in LOOPS:
        raise ValueError('Цикл «%s» не найден (программа перезапускалась?): результаты лежат в loop.json рабочей папки.' % lid)
    return LOOPS[lid]


def status(lid: str, date: str = '') -> dict:
    e = _get(lid)
    if e.get('batch') and date:                         # состояние цикла одной даты очереди: идущий - из памяти, прошедшие - из файла
        loop = getattr(e['loop'], 'loop', None)
        if loop is not None and loop.state.get('date') == date:
            s = dict(loop.state)
        else:
            path = os.path.join(e['loop'].workdir, 'loop_%s.json' % date)
            if not os.path.exists(path):
                raise ValueError('Для даты %s прогонов ещё не было.' % date)
            with open(path, encoding='utf-8') as f:
                s = json.load(f)
            run_id = e['loop'].state.get('run_id')
            if run_id and s.get('run_id') != run_id:
                raise ValueError('Для даты %s прогонов ещё не было.' % date)
        s['id'] = lid
        s['job'] = None
        return s
    s = dict(e['loop'].state)
    if getattr(e.get('runner'), 'gpu_fallback', ''):
        s['gpu_note'] = e['runner'].gpu_fallback
    s['job'] = e['jobs'][-1].view() if e['jobs'] else None
    s['id'] = lid
    return s


def manual_group(lid: str, rows: list) -> dict:
    loop = _get(lid)['loop']
    if not hasattr(loop, 'submit'):
        raise ValueError('Этот цикл не поддерживает ручные групповые итерации.')
    loop.submit(rows)
    return {'ok': True}


def stop(lid: str) -> dict:
    e = _get(lid)
    e['loop'].stop()
    if e['jobs']:
        e['jobs'][-1].cancel()
    return {'ok': True}


def batch_include_lines(dates: list, one_date: str = '', model: str = '') -> tuple:
    """Строки include очереди и число скважин. По умолчанию мульты ставятся на дату ГДИ каждой скважины; one_date (ГГГГ-ММ-ДД) -
    все подобранные мульты одним блоком на эту дату, чтобы настройка действовала весь период адаптации, а не только с даты ГДИ.
    Мульты в очереди итоговые от базовой модели, поэтому на одной дате они не накапливаются."""
    if model:
        from .gdi_adapt import schedule_mults
        from .gdi_adapt.regime_run import _fmt
        try:
            common = datetime.strptime(one_date, '%Y-%m-%d') if one_date else None
        except ValueError:
            raise ValueError('Дата include: ГГГГ-ММ-ДД, например 2013-01-01.')
        changes = {}
        for item in sorted(dates, key=lambda x: x['date']):
            when = common or datetime.strptime(item['date'], '%Y-%m-%d')
            for well, result in item['results'].items():
                if common and item['date'] != one_date and result.get('skin_delta'):
                    raise ValueError(f'{well}: выгрузите скин на дату проверенного ГДИ ({item["date"]}).')
                changes[when, well] = result
        if not changes:
            raise ValueError('В очереди пока нет результатов.')
        blocks = schedule_mults.correction_blocks(schedule_mults.read_events(model), changes)
        lines = ['-- Применяйте каждый блок после исходных команд его даты, включая COMPDAT.',
                 '-- Блоки после реперфорации восстанавливают подобранную поправку на изменённых соединениях.']
        if any(result.get('skin_delta') for result in changes.values()):
            lines.append('-- CSKIN действует до следующего переопределения этих соединений в COMPDAT или CSKIN.')
        for date, block in blocks.items():
            time = '' if date == date.replace(hour=0, minute=0, second=0, microsecond=0) else f' {date:%H:%M:%S}'
            lines.extend(['DATES', _fmt(date) + time + ' /', '/', *block])
        if not blocks:
            lines.append('-- Исходная модель уже соответствует цели. Поправки не требуются.')
        return lines, len(changes)
    if any(result.get('skin_delta') for item in dates for result in item['results'].values()):
        raise ValueError('Для выгрузки CSKIN нужен исходный DATA с расписанием.')
    if one_date:
        try:
            when = datetime.strptime(one_date, '%Y-%m-%d')
        except ValueError:
            raise ValueError('Дата include: ГГГГ-ММ-ДД, например 2013-01-01.')
        best = {}
        for item in sorted(dates, key=lambda x: x['date']):             # скважина на нескольких датах: берём самое позднее исследование
            for w, r in item['results'].items():
                best[w] = (r['inc'], r.get('d'))
        rows = [(w, v[0], v[1]) for w, v in sorted(best.items())]
        if not rows:
            raise ValueError('В очереди пока нет результатов.')
        lines = ['-- Мульты очереди ГДМ (итоговые от базовой модели), все на одну дату %s: действуют с неё весь период' % one_date]
        return lines + _keywords(when, rows, True), len(rows)
    lines = ['-- Очередь ГДМ: приращения WPIMULT и абсолютные значения WDFAC']
    previous = {}
    n = 0
    for item in sorted(dates, key=lambda x: x['date']):
        rows = []
        for well, result in sorted(item['results'].items()):
            total = result['inc']
            rows.append((well, total / previous.get(well, 1.0), result.get('d')))
            previous[well] = total
        if rows:
            lines += _keywords(datetime.strptime(item['date'], '%Y-%m-%d'), rows, True)
            n += len(rows)
    if not n:
        raise ValueError('В очереди пока нет результатов.')
    return lines, n


def write_include(lid: str, k: int, out_dir: str, one_date: str = '') -> dict:
    """include с мультами итерации k (откат на любую итерацию) на дату ГДИ; в журнал записывается выбранная итерация.
    k=-1: лучшая проверенная настройка каждой скважины. one_date задаёт общую дату для очереди."""
    e = _get(lid)
    loop = e['loop']
    if e.get('batch'):                                  # очередь: один include на все даты с лучшими итогами по скважинам
        lines, n = batch_include_lines(loop.state['dates'], one_date, loop.model_data)
        if loop.state.get('mode') in ('intervals', 'full'):
            out_dir = loop.workdir
            lines.insert(0, '-- Применять к той версии исходной модели, по которой выполнялась адаптация.')
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, 'wpimult_wdfac_batch%s.inc' % ('_' + one_date if one_date else ''))
        with open(path, 'w', encoding='utf-8') as f:
            f.write(chr(10).join(lines))
        return {'path': path, 'wells': n}
    m = loop.best_results() if k == -1 else loop.rollback(int(k))
    if not m:
        raise ValueError('Нет проверенных настроек для записи.' if k == -1 else f'На итерации {k} нет поправок.')
    lines, n = batch_include_lines([{'date': loop.start.strftime('%Y-%m-%d'), 'results': m}], model=loop.model_data)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, 'wpimult_wdfac_loop.inc')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    return {'path': path, 'wells': n}
