"""Цель адаптации после базового прогона и ошибки относительно обеих целей."""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from . import depression
from .gdi import CONVERSION


@dataclass(frozen=True)
class Target:
    curve: bool = False
    reason: str = ''
    residual: float | None = None

    def for_fit(self, gdi, units):
        if not self.curve:
            return gdi
        bhp = np.sqrt(gdi.wbp ** 2 - curve_dp2(gdi, gdi.q, units))
        return replace(gdi, bhp=bhp)


def curve_dp2(gdi, rates, units):
    q = np.asarray(rates, float) / CONVERSION['flow_rate'][units]
    return (gdi.a + gdi.b * q) * q


def choose(gdi, settings, units, complete):
    if settings.target != 'auto_curve':
        return Target()
    if not complete:
        return Target(reason='Базовый прогон не подтвердил режимы. Переход на кривую недоступен.')
    q = np.asarray(gdi.q, float)
    if len(np.unique(q)) < 3:
        return Target(reason='Для автоматического перехода на кривую нужны три различных дебита.')
    if not np.isfinite([gdi.a, gdi.b]).all() or min(gdi.a, gdi.b) < 0 or gdi.a + gdi.b <= 0:
        return Target(reason='Для кривой нужны конечные неотрицательные A и B.')
    model = curve_dp2(gdi, q, units)
    observed = gdi.wbp ** 2 - gdi.bhp ** 2
    if not (np.isfinite(observed).all() and (observed > 0).all() and
            np.isfinite(model).all() and (model > 0).all() and (model < gdi.wbp ** 2).all()):
        return Target(reason='Кривая A и B даёт недопустимую депрессию на диапазоне испытания.')
    residual = float(100 * np.max(np.abs(observed - model) / model))
    use_curve = residual > settings.curve_dev_pct
    return Target(use_curve, f'Максимальное отклонение режима от кривой ГДИ {residual:.2f} % '
                             f'при пороге переключения {settings.curve_dev_pct:g} %.', residual)


def score(row, gdi, target, units, k, complete):
    # На базовой итерации сохраняем исходную оценку. Ошибка к той же кривой
    # нужна отдельно, чтобы сравнить «до» и «после» на общей шкале.
    row.update(calibration_target='curve' if target.curve else 'points',
               target_used='curve' if target.curve and k else 'points',
               target_reason=target.reason, curve_deviation_pct=target.residual)
    if not target.curve:
        return
    nominal = curve_dp2(gdi, gdi.q, units)
    row['dp2_curve'] = nominal.tolist()
    row['dep_curve'] = (nominal / (gdi.wbp + np.sqrt(gdi.wbp ** 2 - nominal))).tolist()
    actual = np.asarray(row['q_model'], float)
    model = np.asarray(row['dp2_model'], float)
    expected = curve_dp2(gdi, actual, units)
    comparable = (complete and len(actual) == len(model) == len(gdi.q) and np.isfinite(expected).all()
                  and np.isfinite(model).all() and (actual > 0).all() and (model > 0).all()
                  and (expected > 0).all() and (expected < gdi.wbp ** 2).all())
    error = depression.rel_err_pct(model, expected) if comparable else None
    row['dp2_curve_model_q'] = expected.tolist() if comparable else None
    row['err_curve'] = error
    if k:
        row['err'] = error
        if 'e' in row:
            row['e'] = float(np.mean(np.log(model / expected))) if comparable else None
