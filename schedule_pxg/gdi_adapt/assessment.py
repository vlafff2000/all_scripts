"""Предварительная оценка сохранённых результатов без подбора мультов."""
from dataclasses import replace

import numpy as np

from . import depression, physics, selection
from .errors import AdaptError, PhaseMismatch
from .model_phases import ModelCells, assess_snapshot, check_cells, model_pvt
from .pvt import RegionalPVT
from .rsm_provider import RsmProvider


def assess(model, selected, cfg, metric, threshold):
    if metric not in depression.METRICS or not np.isfinite(threshold) or threshold < 0:
        raise ValueError('Выберите метрику и задайте неотрицательный порог ошибки.')
    chosen = selection.chosen_for_kit(selected, cfg.all_dates)
    if not chosen:
        raise ValueError('Отберите хотя бы одно исследование.')
    history = metric == 'history'
    provider = RsmProvider(model, cfg.max_step_shift_days, {name for name, _ in chosen}, history)
    pvt = model_pvt(model, warn=lambda *_: None) if not history else None
    cells = ModelCells(model) if not history else None
    wells = {row.model: row.well for row in selected.rows if row.include}
    rows = []
    for name, study in chosen:
        gdi = replace(study, wname=name)
        row = dict(well=wells.get(name, name), model_well=name, date=gdi.date.strftime('%Y-%m-%d'),
                   step='', status='нет оценки', error=None, threshold=threshold, metric=metric, notes=[])
        rows.append(row)
        try:
            try:
                snap = provider(gdi)
            except AdaptError:
                if cells is not None:
                    cell_rows, cell_note = cells.read(name, gdi.date, cfg.max_step_shift_days)
                    check_cells(cell_rows, cell_note)
                    row['notes'].append(cell_note)
                raise
            row['step'] = snap.t_date
            measured = gdi.wbp - gdi.bhp
            if history:
                model_dep = snap.wbp - snap.wbhp
                reference = depression.gdi_dep_at_rate(gdi.a, gdi.b, snap.wgpr, float(np.mean(gdi.wbp)), cfg.ab_q_units)
                if not np.isfinite(reference):
                    row['notes'].append('При дебите модели депрессия по кривой ГДИ не определена.')
                elif not np.min(gdi.q) <= snap.wgpr <= np.max(gdi.q):
                    row['notes'].append('Дебит модели вне диапазона режимов ГДИ. Кривая ГДИ экстраполирована.')
            else:
                cells.attach(snap, gdi, cfg)
                row['notes'] = assess_snapshot(snap, pvt)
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
    return {'rows': rows, 'model': model}
