"""Предварительная оценка сохранённых результатов без подбора мультов."""
from copy import copy
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import numpy as np

from . import depression, physics, selection
from .errors import AdaptError, ModelDataError, PhaseMismatch
from .model_phases import ModelCells, assess_snapshot, check_cells, model_pvt
from .pvt import RegionalPVT
from .rsm_provider import CONNECTION, WELL, RsmProvider
from .snapshot import load_snapshots


def _saved_snapshot(snapshots, study, max_shift_days, history):
    key = f'{study.wname}@{study.date:%Y-%m-%d}'
    snap = snapshots.get(key) or snapshots.get(study.wname)
    if snap is None or snap.wname != study.wname:
        raise ModelDataError(f'В снимках нет записи {key}.')
    date = getattr(snap, 't_date', '') or getattr(snap, 't_name', '')
    step = None
    for fmt in ('%d.%m.%Y', '%Y-%m-%d'):
        try:
            step = datetime.strptime(date, fmt)
            break
        except ValueError:
            pass
    if step is None:
        raise ModelDataError('В снимке не указана календарная дата шага. Снимите его заново актуальным комплектом.')
    shift = (step - study.date).total_seconds() / 86400
    if abs(shift) > max_shift_days:
        raise ModelDataError(f'Дата снимка {step:%d.%m.%Y} отстоит от ГДИ на {abs(shift):g} суток. Допуск {max_shift_days:g}.')
    if not all(np.isfinite((snap.wbp, snap.wbhp, snap.wgpr))) or snap.wgpr <= 0:
        raise ModelDataError('В снимке нужны конечные WBHP, WBP и положительный WGPR.')
    if history and not 0 < snap.wbhp < snap.wbp:
        raise ModelDataError('Для рабочей точки в снимке требуется WBP > WBHP > 0.')
    if not history:
        vectors = [np.asarray(getattr(snap, field, ()), dtype=float) for field in
                   ('cbp', 'cdrd', 'cgpr', 'cdfac', 'cekh', 'ctfac', 'cdiam', 'cefr')]
        if len({v.size for v in vectors}) != 1 or not vectors[0].size or not all(np.isfinite(v).all() for v in vectors):
            raise ModelDataError('В снимке неполный набор параметров соединений.')
    snap = copy(snap)
    snap.t_date = step.strftime('%d.%m.%Y')
    snap.shift_days = shift
    snap.source = 'snapshots.pkl'
    return snap


def _points(q, model, reference):
    def finite(value):
        return float(value) if np.isfinite(value) else None

    return [dict(q=finite(rate), model=finite(m), reference=finite(ref),
                 error=finite(100 * abs(m - ref) / ref) if ref > 0 else None)
            for rate, m, ref in zip(np.atleast_1d(q), np.atleast_1d(model), np.atleast_1d(reference))]


def assess(model, selected, cfg, metric, threshold, snapshots_path=''):
    if metric not in depression.METRICS or not np.isfinite(threshold) or threshold < 0:
        raise ValueError('Выберите метрику и задайте неотрицательный порог ошибки.')
    chosen = selection.chosen_for_kit(selected, cfg.all_dates)
    if not chosen:
        raise ValueError('Отберите хотя бы одно исследование.')
    history = metric == 'history'
    snapshots = {}
    if snapshots_path:
        file = Path(snapshots_path).expanduser()
        if not file.is_file():
            raise ValueError(f'Файл снимков не найден: {file}')
        snapshots_path = str(file.resolve())
        snapshots = load_snapshots(snapshots_path)
    provider = None
    summary_error = ''
    try:
        provider = RsmProvider(model, cfg.max_step_shift_days, {name for name, _ in chosen}, history)
    except (OSError, ValueError, KeyError) as exc:
        summary_error = str(exc)
    pvt = cells = None
    pvt_error = ''
    wells = {row.model: row.well for row in selected.rows if row.include}
    rows = []
    for name, study in chosen:
        gdi = replace(study, wname=name)
        row = dict(well=wells.get(name, name), model_well=name, date=gdi.date.strftime('%Y-%m-%d'),
                   step='', shift_days=None, source='', status='нет оценки', error=None, threshold=threshold,
                   metric=metric, points=[], notes=[])
        rows.append(row)
        try:
            issues = []
            snap = None
            if provider is not None:
                try:
                    snap = provider(gdi)
                except AdaptError as exc:
                    issues.append(str(exc))
            if snap is None and snapshots:
                try:
                    snap = _saved_snapshot(snapshots, gdi, cfg.max_step_shift_days, history)
                except (AdaptError, AttributeError, TypeError, ValueError) as exc:
                    issues.append(str(exc))
            row['notes'].extend(issues)
            if snap is None:
                if not issues and summary_error:
                    row['notes'].append(summary_error)
                if not history:
                    try:
                        if cells is None:
                            cells = ModelCells(model)
                        cell_rows, cell_note = cells.read(name, gdi.date, cfg.max_step_shift_days)
                        row['notes'].append(cell_note)
                        check_cells(cell_rows, cell_note)
                    except (OSError, ValueError, KeyError) as exc:
                        row['notes'].append('Фазовая диагностика: ' + str(exc))
                continue
            row.update(step=snap.t_date, shift_days=getattr(snap, 'shift_days', None), source=getattr(snap, 'source', ''))
            measured = gdi.wbp - gdi.bhp
            if history:
                model_dep = snap.wbp - snap.wbhp
                reference = depression.gdi_dep_at_rate(gdi.a, gdi.b, snap.wgpr, float(np.mean(gdi.wbp)), cfg.ab_q_units)
                if not np.isfinite(reference):
                    row['notes'].append('При дебите модели депрессия по кривой ГДИ не определена.')
                elif not np.min(gdi.q) <= snap.wgpr <= np.max(gdi.q):
                    row['notes'].append('Дебит модели вне диапазона режимов ГДИ. Кривая ГДИ экстраполирована.')
            else:
                if pvt is None and not pvt_error:
                    try:
                        pvt = model_pvt(model, warn=lambda *_: None)
                        if cells is None:
                            cells = ModelCells(model)
                    except (OSError, ValueError, KeyError) as exc:
                        pvt_error = str(exc)
                if pvt_error:
                    row['notes'].append('Свойства модели для расчёта притока: ' + pvt_error)
                    continue
                cells.attach(snap, gdi, cfg)
                row['notes'].extend(assess_snapshot(snap, pvt))
                current_pvt = pvt.for_connections(snap.pvt_regions, len(snap.cbp)) if isinstance(pvt, RegionalPVT) else pvt
                flow = physics.Inflow(snap, current_pvt, cfg.inflow)
                model_dep, reference = flow.dp_for_rate(gdi.q), measured
                if metric == 'dp2':
                    model_dep, reference = flow.dp2(model_dep), gdi.wbp ** 2 - gdi.bhp ** 2
            if getattr(snap, 'source', ''):
                row['notes'].append('Сводка: ' + snap.source + '.')
            gap = depression.p_res_gap(snap.wbp, gdi.wbp)
            warning = depression.p_res_gap_warning(gap, measured, cfg.p_res_gap_warn_bar)
            if warning:
                row['notes'].append(warning)
            row['points'] = _points(snap.wgpr if history else gdi.q, model_dep, reference)
            if not np.all(np.isfinite(model_dep)):
                row.update(status='дебит недостижим')
                row['notes'].append('Текущая модель не воспроизводит все дебиты для выбранной метрики.')
                continue
            error = depression.rel_err_pct(model_dep, reference)
            if np.isfinite(error):
                row.update(error=error, status='настроена' if error <= threshold else 'выше порога')
        except PhaseMismatch as exc:
            row.update(status='условия не подходят', notes=[*row['notes'], str(exc)])
        except (AdaptError, ValueError, KeyError) as exc:
            row['notes'].append(str(exc))
    sources = getattr(provider, 'source_files', {})
    if snapshots_path:
        sources = {**sources, 'snapshots.pkl': [snapshots_path]}
    return {'rows': rows, 'model': model, 'sources': sources, 'summary_error': summary_error,
            'required': list(WELL if history else (*WELL, *CONNECTION)),
            'max_shift_days': cfg.max_step_shift_days}
