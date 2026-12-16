"""Автоцикл подбора мультов по тестовому прогону модели: подбор -> вставка -> прогон -> чтение -> проверка порога.

Одна итерация - один прогон модели (рестарт с шага перед датой ГДИ) на копии: режимы ГДИ заданы WCONHIST, на дату стоят текущие
ИТОГОВЫЕ мульты от базовой модели. Итерация 0 - без мультов: из неё снимок скважины (его читает обычная адаптация ГДМ) и стартовая
ошибка. Итерация 1 - мульты по формуле ГДМ. Дальше WPIMULT и DFAC уточняются по измеренным кривым.
Порог служит для оценки результата и не останавливает подбор; сохраняется лучшая проверенная пара.
Каждая итерация пишется в loop.json (мульты, ошибки, депрессии, файл RSM): откат на любую итерацию и журнал мультов (MultJournal).
Решение за инженером: порог и мера задаются на скважину, результат цикла - подсказка, любой мульт можно задать вручную.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np

from . import case_build as cb
from . import depression as dpm
from . import curve_target
from . import regime_run as rr
from .adapt import adapt_well
from .errors import AdaptError, PhaseMismatch
from .gdi import CONVERSION, GDI
from .mults import MultJournal
from . import schedule_mults
from .rsm import parse_rsm


@dataclass
class LoopSettings:
    threshold_pct: float = 10.0                 # общий порог ошибки депрессии, %
    well_threshold: Dict[str, float] = field(default_factory=dict)   # порог по скважине (инженер задаёт сам)
    early_stop_pct: float = 2.0                 # целевая ошибка для остановки отдельной скважины
    max_iter: int = 3                           # лимит прогонов после базового: формула (1) и до двух доводок; больше не помогало (лучшей в 87 % случаев была формула)
    step_limit: float = 4.0                     # мульт за итерацию меняется не более чем в столько раз
    min_gain_pct: float = 1.0                   # минимальный относительный выигрыш по лучшей ошибке, %
    tune_d: bool = True                         # подбирать D-фактор (кривизну ΔP²) по коэффициенту B ГДИ, одновременно с мультом
    stall_n_formula: int = 2                    # число изменений без отклика кривой
    first_step: float = 1.5                     # доработка от формулы начинается с шага не более чем в столько раз (дальше, при успехе, вырастает до step_limit)
    bad_jump: float = 3.0                       # пробная пара хуже лучшей в столько раз и более: шаг дополнительно вдвое короче
    stall_n: int = 3                            # число уточнений без заметного выигрыша
    noise_tol_pct: Optional[float] = None       # разброс точек хранится для диагностики; порог задаёт инженер
    stall_stop: bool = True                     # ранняя остановка по отклику и прогрессу
    metric: str = 'dp2'                         # 'dp2' (индикаторная кривая ΔP², по умолчанию) | 'regimes' (депрессия по режимам)
    step_days: int = 1
    work_min: float = 60.0                      # общая длительность работы одного режима, мин
    work_steps: int = 1                         # число расчётных шагов внутри одного режима
    rest_min: float = 30.0                      # остановка после каждого режима, мин
    target: str = 'points'                      # points | auto_curve
    tune_skin: bool = False
    skin_abs_min: float = -2.0
    skin_abs_max: float = 150.0
    curve_dev_pct: float = 5.0                   # максимальное отклонение точки от A·Q+B·Q² для переключения

    def thr(self, w: str) -> float:
        return float(self.well_threshold.get(w, self.threshold_pct))


    def target_reached(self, w: str, error) -> str:
        # Индивидуальный порог приёмки может быть строже общей цели остановки.
        limit = min(self.early_stop_pct, self.thr(w))
        if _f(error) is not None and error <= limit:
            return f'Достигнута цель: ошибка {error:.3g} % при цели {limit:g} %.'
        return ''


class Runner:
    """Запускает модель по готовой копии и возвращает путь к RSM. Подменяется в тестах."""

    def run(self, case: dict, restart: Optional[int], label: str, cancel: threading.Event) -> str:
        raise NotImplementedError


class TnavRunner(Runner):
    def __init__(self, exe: str, workdir: str, extra: Sequence[str] = (), timeout: float = 4 * 3600.0, on_job: Optional[Callable] = None,
                 gpu: bool = False):
        self.exe, self.workdir, self.extra, self.timeout, self.on_job, self.gpu = exe, workdir, tuple(extra), timeout, on_job, gpu
        self.gpu_fallback = ''

    def run(self, case, restart, label, cancel):
        from . import tnav_run as tr
        base = os.path.splitext(os.path.basename(case['data']))[0]
        flags = tr.probe(self.exe)['flags']
        rsm = os.path.join(self.workdir, base + '.RSM')
        while True:
            if cancel.is_set():
                raise Cancelled()
            use_gpu = self.gpu and (not flags or '--use-gpu' in flags)
            job = tr.Job(tr.command(self.exe, case['data'], restart, self.extra, flags, gpu=use_gpu), self.workdir, label, self.timeout,
                         expect=base + '.RSM')
            job.model_start = case.get('model_start')
            if self.on_job:
                self.on_job(job)
            job.start()
            while job.wait(1.0) == 'running':
                if cancel.is_set():
                    job.cancel()
            if job.status == 'cancelled':
                raise Cancelled()
            if job.status != 'done' and getattr(job, 'restart_unavailable', None):
                need, have = job.restart_unavailable
                if have is None:
                    raise NoRestart(f'рестарт с шага {need} не подхвачен: tNavigator начал расчёт с начала модели и прогон остановлен. '
                                    'Вероятно, в копии RESULTS нет карт этого шага (копия неполная); дата пропущена')
                raise NoRestart(f'у модели нет шага рестарта на эту дату: в копии RESULTS шаги только до {have}, нужен шаг {need} '
                                '(копия неполная или от другой версии tNavigator)')
            if job.status != 'done' and use_gpu:
                # сбой с --use-gpu (карта, драйвер, память, модель не для GPU): один повтор на CPU, дальше очередь идёт на CPU
                self.gpu = False
                self.gpu_fallback = 'прогон «%s» не удался на GPU (%s): повторён и дальше считается на CPU' % (label, (job.error or '')[:200])
                continue
            if job.status != 'done':
                raise RuntimeError(job.error or 'прогон не удался')
            return rsm


class Cancelled(Exception):
    pass


def _log_ratio(dep_model, dep_gdi) -> float:
    m, g = np.asarray(dep_model, float), np.asarray(dep_gdi, float)
    ok = np.isfinite(m) & np.isfinite(g) & (m > 0) & (g > 0)
    return float(np.mean(np.log(m[ok] / g[ok]))) if ok.any() else float('nan')


def curve_floor_pct(q_m3d, dp2_gdi) -> float:
    """Лучшая достижимая средняя относительная ошибка, %: насколько сами точки ГДИ отличаются от ближайшей гладкой кривой
    dP² = A·Q + B·Q² (B >= 0). Модель с такой же гладкой кривой точнее не станет: это «шум» исследования. NaN, если точек < 3."""
    q = np.asarray(q_m3d, float) / 1000.0
    y = np.asarray(dp2_gdi, float)
    ok = np.isfinite(q) & np.isfinite(y) & (y > 0)
    if ok.sum() < 3:
        return float('nan')
    q, y = q[ok], y[ok]
    coef, *_ = np.linalg.lstsq(np.vstack((q / y, q * q / y)).T, np.ones_like(y), rcond=None)       # МНК по относительным остаткам
    a, b = float(coef[0]), float(coef[1])
    if b < 0:
        b = 0.0
        a = float(np.sum(q * q / (y * y)) ** -1 * np.sum(q / y))
    return float(np.mean(np.abs(a * q + b * q * q - y) / y) * 100.0)


def secant_step(hist: List[tuple], limit: float, bounds: tuple) -> float:
    """Следующий log(мульт) по истории [(logM, e)], e = среднее log(депрессия модели / депрессия ГДИ) (e > 0: мульт мал).
    Наклон берётся из двух последних точек, если он разумен (отрицателен), иначе -1 (депрессия ~ 1/мульт)."""
    lm, e = hist[-1]
    slope = -1.0
    if len(hist) >= 2:
        (l0, e0) = hist[-2]
        if abs(lm - l0) > 1e-6:
            s = (e - e0) / (lm - l0)
            if -5.0 < s < -0.1:
                slope = s
    step = float(np.clip(-e / slope, -math.log(limit), math.log(limit)))
    return float(np.clip(lm + step, math.log(bounds[0]), math.log(bounds[1])))


def next_mult(hist: List[tuple], limit: float, bounds: tuple) -> tuple:
    """Следующий log(мульт) по истории [(logM, e)] и признак «новый» (False - такой мульт уже пробовали, пробовать нечего).
    Есть вилка (e > 0 и e < 0): метод ложного положения внутри вилки (с отступом от краёв). Иначе секущая; если она ведёт в уже
    испробованную точку (упёрлись в границу, плоский участок), делается шаг в сторону уменьшения ошибки на полшага лимита."""
    lo, hi = math.log(bounds[0]), math.log(bounds[1])
    lm, e = hist[-1]
    pos = [h for h in hist if h[1] > 0]
    neg = [h for h in hist if h[1] < 0]
    if pos and neg:
        a = min(pos, key=lambda h: h[1])
        b = max(neg, key=lambda h: h[1])
        t = a[1] / (a[1] - b[1])
        cand = a[0] + t * (b[0] - a[0])
        span = abs(b[0] - a[0])
        cand = float(np.clip(cand, min(a[0], b[0]) + 0.1 * span, max(a[0], b[0]) - 0.1 * span))
    else:
        cand = secant_step(hist, limit, bounds)
        if any(abs(cand - h[0]) < 1e-3 for h in hist):
            direction = -1.0 if e > 0 else 1.0                        # e > 0: депрессия модели велика, мульт надо увеличить
            direction = -direction
            cand = float(np.clip(lm + direction * math.log(limit) / 2.0, lo, hi))
    cand = float(np.clip(cand, lo, hi))
    return cand, not any(abs(cand - h[0]) < 1e-3 for h in hist)


def next_d(d: Optional[float], b_model: Optional[float], b_gdi: Optional[float], limit: float, bounds: tuple, tolerance: float = 0.1) -> tuple:
    """Следующий D-фактор по коэффициентам B (ΔP² = A·Q + B·Q²) модели и ГДИ: B примерно пропорционален D, поэтому D умножается на
    B_ГДИ / B_модели (не более чем в limit раз за шаг, в границах скважины). Возвращает (D, изменился ли с учётом допуска)."""
    lo, hi = bounds
    if d is None or not np.isfinite(d) or b_model is None or b_gdi is None or not np.isfinite(b_model) or not np.isfinite(b_gdi):
        return d, False
    if d == 0 and b_gdi <= 0:
        return d, False
    base = d if d > 0 else hi * 0.05
    if b_gdi <= 0:
        factor = 1.0 / limit
    elif b_model <= 0:
        factor = limit
    else:
        factor = float(np.clip(b_gdi / b_model, 1.0 / limit, limit))
    new = float(np.clip(base * factor, lo, hi))
    return new, abs(math.log(new / d)) > tolerance if d > 0 and new > 0 else new != d


def indicator_correction(pair, row, settings, bounds, damping=1.0, initial_d=None):
    """Уточнение по измеренной ΔP²/Q = A + B·Q. A ~ 1/WPIMULT, B ~ DFAC."""
    a_model, a_gdi = row.get('a_model'), row.get('a_gdi')
    (lo, hi), d_bounds = bounds
    inc = pair['inc']
    if a_model is not None and a_gdi is not None and a_model > 0 and a_gdi > 0:
        change = float(np.clip(math.log(a_model / a_gdi), -math.log(settings.step_limit), math.log(settings.step_limit)))
        inc = float(np.clip(inc * math.exp(damping * change), lo, hi))
    d = pair.get('d')
    if settings.tune_d:
        base = initial_d if d is None else d
        target, moved = next_d(base, row.get('b_model'), row.get('b_gdi'), settings.step_limit, d_bounds, tolerance=1e-5)
        if moved:
            d = base + damping * (target - base)
            d = float(np.clip(d, *d_bounds))
    return dict(pair, inc=inc, d=d)



def response_correction(pair, row, history, settings, bounds, damping=1.0, initial_d=None):
    """Учитывает измеренное изменение A и B при изменении пары мультов.

    До накопления двух независимых изменений используется исходная оценка.
    В логарифмических координатах локальная матрица чувствительности учитывает
    перекрёстное влияние WPIMULT и DFAC на оба коэффициента кривой.
    """
    fallback = indicator_correction(pair, row, settings, bounds, damping, initial_d)
    if not settings.tune_d:
        return fallback

    skin_bounds = pair.get('skin_bounds')
    parameters = 3 if skin_bounds else 2
    skin_step = pair.get('skin_step', 5.0)

    if skin_bounds:
        curve = row.get('target_used') == 'curve'
        model_field = 'dep_model' if settings.metric == 'regimes' and not curve else 'dp2_model'
        target_field = ('dp2_curve' if curve else 'dep_gdi' if model_field == 'dep_model' else 'dp2_gdi')
        targets = row.get(target_field) or ()
        if len(targets) < 3:
            return fallback
    else:
        targets = (row.get('a_gdi'), row.get('b_gdi'))

    def vector(mult, result):
        parameters = (mult.get('inc'), mult.get('d'))
        if skin_bounds:
            if mult.get('skin_cells') != pair['skin_cells']:
                return None
            observed = result.get(model_field) or ()
        else:
            observed = (result.get('a_model'), result.get('b_model'))
        values = (*parameters, *observed)
        if len(observed) != len(targets) or any(v is None or not np.isfinite(v) or v <= 0 for v in values):
            return None
        values = np.log(np.asarray(values, dtype=float))
        if skin_bounds:
            values = np.insert(values, 2, mult['skin_delta'] / skin_step)
        return values

    base = vector(pair, row)
    if base is None or any(v is None or not np.isfinite(v) or v <= 0 for v in targets):
        return fallback
    differences = []
    for old_pair, old_row in history:
        old = vector(old_pair, old_row)
        if old is not None and np.linalg.norm(old[:parameters] - base[:parameters]) > 1e-5:
            differences.append(old - base)
    if len(differences) < parameters:
        return fallback
    delta = np.asarray(differences)
    design = delta[:, :parameters]
    if np.linalg.matrix_rank(design, tol=1e-4) < parameters or np.linalg.cond(design) > 100:
        return fallback
    jacobian, *_ = np.linalg.lstsq(design, delta[:, parameters:], rcond=None)
    jacobian = jacobian.T
    if not skin_bounds and np.linalg.cond(jacobian) > 100:
        return fallback
    residual = np.log(np.asarray(targets)) - base[parameters:]
    if skin_bounds:
        # Согласуем депрессии по всем режимам. Регуляризация ограничивает шаг
        # при близких откликах скина и множителя продуктивности.
        step, *_ = np.linalg.lstsq(
            np.vstack((jacobian, 0.05 * np.eye(parameters))),
            np.r_[residual, np.zeros(parameters)], rcond=None)
    else:
        step = np.linalg.solve(jacobian, residual)
    if not np.isfinite(step).all():
        return fallback
    limit = math.log(settings.step_limit)
    step = np.clip(step * damping, -limit, limit)
    (lo, hi), (d_lo, d_hi) = bounds
    candidate = dict(pair, inc=float(np.clip(pair['inc'] * math.exp(step[0]), lo, hi)),
                     d=float(np.clip(pair['d'] * math.exp(step[1]), d_lo, d_hi)))
    if skin_bounds:
        candidate['skin_delta'] = float(np.clip(pair['skin_delta'] + skin_step * step[2], *skin_bounds))
    return candidate


def pair_key(pair):
    """Точность записи мультов в расписание."""
    d = pair.get('d')
    return format(pair['inc'], '.8g'), None if d is None else format(d, '.8e'), format(pair.get('skin_delta', 0.0), '.8g')


def stop_by_response(samples, settings, acceptance=float('inf')):
    """Только проверенные пары одной скважины и даты. Слабый прогресс учитываем после достижения порога приёмки."""
    if not settings.stall_stop or not samples:
        return ''
    errors = [row['err'] for _, row in samples]
    if min(errors) <= 1e-8:
        return 'Цель достигнута с численной точностью.'
    n = settings.stall_n_formula
    if n > 0 and len(samples) > n:
        recent = samples[-n-1:]
        metric = 'dep_model' if settings.metric == 'regimes' else 'dp2_model'
        curves = [row.get(metric) or [] for _, row in recent]
        if (len({pair_key(pair) for pair, _ in recent}) == n + 1 and curves[0]
                and all(len(c) == len(curves[0]) and all(_f(v) is not None for v in c) for c in curves)):
            # Сравниваем каждый режим с первой и последующими пробами, не среднюю ошибку.
            peak = max((max(col) - min(col)) / max(max(map(abs, col)), 1e-12) for col in zip(*curves))
            if peak <= 0.001 and min(errors[-n:]) >= min(errors[:-n]):
                return f'После {n} изменений WPIMULT/DFAC отклик по режимам ≤ 0,1 %, улучшения нет. Проверьте ограничения скважины и ГДИ.'
    n = settings.stall_n
    if min(errors) <= acceptance and n > 0 and len(errors) > n:
        before = min(errors[:-n])
        # Небольшое, но устойчивое снижение ошибки при каждой пробе имеет смысл продолжать.
        if all(a - b > max(1e-8, a * 1e-4) for a, b in zip(errors[-n-1:], errors[-n:])) and errors[-1] < before:
            return ''
        if before - min(errors) <= before * max(0, settings.min_gain_pct) / 100:
            return f'За {n} уточнения лучшая ошибка не уменьшилась более чем на {max(0, settings.min_gain_pct):g} % относительно прежней.'
    return ''


def explore_pair(best, tried, bounds):
    """Новая небольшая проба рядом с лучшим результатом, если формула повторила уже испытанную пару."""
    (lo, hi), (dlo, dhi) = bounds
    for step in (0.05, 0.02, 0.01, 0.005, 0.001, 0.0001):
        for direction in (1, -1):
            if best.get('skin_bounds'):
                skin = float(np.clip(best['skin_delta'] + direction * best.get('skin_step', 5.0) * step, *best['skin_bounds']))
                pair = dict(best, skin_delta=skin)
                if pair_key(pair) not in tried:
                    return pair
            pair = dict(best, inc=float(np.clip(best['inc'] * (1 + direction * step), lo, hi)))
            if pair_key(pair) not in tried:
                return pair
            d = best.get('d')
            if d is not None and dhi > dlo:
                change = max(abs(d) * step, (dhi - dlo) * step * 0.01)
                pair = dict(best, d=float(np.clip(d + direction * change, dlo, dhi)))
                if pair_key(pair) not in tried:
                    return pair
    return None


def _start_d(snap) -> Optional[float]:
    """D-фактор скважины в модели: среднее положительное значение по перфорациям снимка."""
    try:
        v = np.asarray(snap.cdfac, float)
        v = v[np.isfinite(v) & (v > 0)]
        return float(v.mean()) if len(v) else None
    except (AttributeError, TypeError):
        return None


def fit_start(gdi, snap, pvt, cfg, settings, schedule_connections=None, skin_snap=None):
    """Формульный старт и метаданные пробы для записи абсолютных CSKIN."""
    notes = []
    bounds = None
    if settings.tune_skin:
        # RSM даёт эффективный CTFAC и адреса рабочих соединений.
        connections = [' '.join(cell.split()) for cell in getattr(skin_snap, 'connections', ())]
        if connections and set(connections) <= (schedule_connections or {}).keys():
            pi, skin = np.array([schedule_connections[cell] for cell in connections]).T
            if np.isfinite(pi).all() and (pi > 0).all() and np.isfinite(skin).all():
                # 2πβ·KH/CTFAC даёт знаменатель, поделённый на исходный WPIMULT.
                skin_snap.skin_scale = 1.0 / pi
                # Одна поправка должна уложить итоговый скин каждого соединения в диапазон.
                bounds = (float(settings.skin_abs_min - skin.min()),
                          float(settings.skin_abs_max - skin.max()))
        if bounds is None:
            notes.append('Скин не подбирался. Нужны данные RSM и соответствующие им соединения COMPDAT.')
    fit = (adapt_well(gdi, skin_snap, pvt, cfg, skin_bounds=bounds) if bounds is not None
           else adapt_well(gdi, snap, pvt, cfg))
    pair = {'inc': float(fit.pi_mult), 'd': float(fit.d), 'source': 'ГДМ (формула)',
            'problems': list(fit.problems), 'notes': [*fit.notes, *notes]}
    if getattr(fit, 'skin_bounds', None):
        pair.update(skin_delta=fit.skin_delta, skin_bounds=list(fit.skin_bounds),
                    skin_cells=connections, skin_step=fit.skin_step)
    return pair


class AutoLoop:
    def __init__(self, model_data: str, workdir: str, runner: Runner, gdis: Sequence[GDI], cfg, pvt, settings: Optional[LoopSettings] = None,
                 restart: Optional[int] = None, journal: Optional[MultJournal] = None, on_update: Optional[Callable[[dict], None]] = None,
                 snapshots: Optional[dict] = None, tag: str = '', originals=None):
        dates = {g.date for g in gdis}
        if len(dates) != 1:
            raise ValueError('один цикл ведётся по одной дате ГДИ: сгруппируйте исследования по датам')
        self.start = next(iter(dates))
        self.model_data, self.workdir, self.runner = model_data, workdir, runner
        self.gdis = {g.wname: g for g in gdis}
        self.targets = {}
        self.finished_wells = set()
        self.originals = originals
        self.cfg, self.pvt, self.st = cfg, pvt, settings or LoopSettings()
        self.restart, self.journal, self.on_update = restart, journal, on_update
        self.cancel = threading.Event()
        self.state = {'status': 'idle', 'message': '', 'iterations': [], 'wells': list(self.gdis), 'date': self.start.strftime('%Y-%m-%d'),
                      'stop_reason': '', 'started': 0.0,
                      'thresholds': {w: self.st.thr(w) for w in self.gdis}, 'metric': self.st.metric, 'noise_tol_pct': self.st.noise_tol_pct}
        self.snapshots: dict = dict(snapshots or {})
        self.skin_snaps = {}
        self.schedule_events = []
        self.schedule_connections = {}
        self.tag = tag
        self.phase_cells = None
        if getattr(pvt, 'source', None):
            from .model_phases import ModelCells
            self.phase_cells = ModelCells(model_data)

    # ---------- служебное ----------
    def _push(self, **kw) -> None:
        self.state.update(kw)
        if self.on_update:
            self.on_update(self.state)
        try:
            os.makedirs(self.workdir, exist_ok=True)
            with open(os.path.join(self.workdir, f'loop{self.tag}.json'), 'w', encoding='utf-8') as f:
                json.dump(self.state, f, ensure_ascii=False, indent=1, default=float)
        except OSError:
            pass

    def stop(self) -> None:
        self.cancel.set()

    def _pinned(self, w: str, wr: dict, hist: List[tuple]) -> bool:
        """Скважина в модели не отдаёт режимы ГДИ: депрессия модели от дебита не зависит (прижата к ограничению по забойному давлению),
        ошибка в сотни процентов не меняется от мульта. Подбор бесполезен, причина пишется в «пропущено» и видна в подтверждении."""
        dm = [x for x in (wr.get('dep_model') or []) if x is not None]
        reference = 'dep_curve' if wr.get('target_used') == 'curve' else 'dep_gdi'
        dg = [x for x in (wr.get(reference) or []) if x is not None]
        if wr.get('err') is None or wr['err'] < 300.0 or len(dm) < 2 or len(dg) < 2 or min(dm) <= 0 or min(dg) <= 0 or len(hist) < 2:
            return False
        flat_model = max(dm) / min(dm) < 1.05
        growing_gdi = max(dg) / min(dg) > 1.5
        mults = [h[0] for h in hist]
        moved = max(mults) - min(mults) > math.log(2.0)                     # мульт уже менялся в разы, а ошибка осталась огромной
        if flat_model and growing_gdi and moved:
            self.state.setdefault('skipped', {})[w] = ('в модели скважина не отдаёт режимы ГДИ: депрессия модели %.2f-%.2f бар не зависит от дебита '
                                                       '(ограничение по забойному давлению?), мульт и D не помогают; проверить модель' % (min(dm), max(dm)))
            return True
        return False

    def _bounds(self, w: str):
        (lo, hi), _ = self.cfg.bounds_for(w)
        return lo, hi

    # ---------- одна итерация ----------
    def _iteration(self, k: int, mults: Optional[Dict[str, dict]], label: str) -> dict:
        regimes = {w: [float(x) for x in g.q] for w, g in self.gdis.items()
                   if w not in self.finished_wells}
        rows = [(w, m['inc'], m.get('d')) for w, m in (mults or {}).items()] or None
        extra_lines = []
        if any(m.get('skin_delta') for m in (mults or {}).values()):
            changes = {(self.start, w): m for w, m in mults.items()}
            extra_lines = schedule_mults.correction_blocks(self.schedule_events, changes, until=self.start).get(self.start, [])
            rows = None
        case = cb.build_case(self.model_data, self.workdir, self.start, regimes, rows, name='test', step_days=self.st.step_days,
                             work_min=self.st.work_min, rest_min=self.st.rest_min, work_steps=self.st.work_steps, extra_lines=extra_lines)
        rsm = self.runner.run(case, self.restart, label, self.cancel)
        series = parse_rsm(rsm)
        msd = case['model_start']
        t0 = float((self.start - msd).days)
        mr = rr.model_regimes(series, case['steps'], msd)
        wells = {}
        for w in regimes:
            g = self.gdis[w]
            c = rr.compare_with_gdi(mr[w], g.wbp, g.bhp, self.cfg.ab_q_units)
            issues = rr.regime_issues(mr[w], c, len(g.q))
            err = c['err_dep_pct'] if self.st.metric == 'regimes' else c['err_dp2_pct']
            ref_m, ref_g = (c['dep_model'], c['dep_gdi']) if self.st.metric == 'regimes' else (c['dp2_model'], c['dp2_gdi'])
            wells[w] = {'err': _f(err) if not issues else None, 'phase_notes': issues, 'err_dep': _f(c['err_dep_pct']), 'err_dp2': _f(c['err_dp2_pct']), 'p_res_gap': _f(c['p_res_gap']),
                        'dep_model': [_f(x) for x in c['dep_model']], 'dep_gdi': [_f(x) for x in c['dep_gdi']],
                        'dp2_gdi': [_f(x) for x in c['dp2_gdi']], 'dp2_model': [_f(x) for x in c['dp2_model']],
                        'q_model': [_f(r.get('q_model', r['q'])) for r in mr[w]],
                        'q': [float(x) for x in g.q], 'ab_q_scale': CONVERSION['flow_rate'][self.cfg.ab_q_units], 'e': _f(_log_ratio(ref_m, ref_g)) if not issues else None,
                        'a_model': _f(c['a_model']), 'b_model': _f(c['b_model']), 'a_gdi': _f(g.a), 'b_gdi': _f(g.b),
                        'floor_pct': _f(curve_floor_pct(g.q, c['dp2_gdi']))}
            if self.st.target == 'auto_curve':
                if k == 0:
                    self.targets[w] = curve_target.choose(g, self.st, self.cfg.ab_q_units, not issues)
                curve_target.score(wells[w], g, self.targets[w], self.cfg.ab_q_units, k, not issues)
        if k == 0:
            for w in self.gdis.keys() if self.st.tune_skin else self.gdis.keys() - self.snapshots.keys():
                try:
                    sim_snapshot = rr.snapshot_with_fallback(series, w, t0, [r['t'] for r in mr.get(w, [])])
                    self.snapshots.setdefault(w, sim_snapshot)
                    self.skin_snaps[w] = sim_snapshot
                except ValueError as e:
                    wells[w]['snapshot_error'] = str(e)
                    self.state.setdefault('snapshot_errors', {})[w] = str(e)
        return {'k': k, 'label': label, 'mults': {w: dict(m) for w, m in (mults or {}).items() if w in wells}, 'wells': wells, 'rsm': rsm,
                'restart': self.restart, 'regime_steps': rr.report_schedule(case['steps']),
                'at': time.strftime('%Y-%m-%d %H:%M:%S')}

    def _initial_mults(self) -> Dict[str, dict]:
        out = {}
        for w, g in self.gdis.items():
            if w in self.finished_wells:
                continue
            snap = self.snapshots.get(w)
            if snap is None:
                if self.phase_cells is not None:
                    from .model_phases import check_cells
                    try:
                        check_cells(*self.phase_cells.read(w, g.date, self.cfg.max_step_shift_days))
                    except PhaseMismatch as e:
                        self.state.setdefault('skipped', {})[w] = str(e)
                        continue
                # ГДИ в сезон закачки/нейтральный период или скважина в модели не работает ни на старте, ни на режимах:
                # формуле не от чего считать, но исследование всё равно проверяем прогонами с мульта 1,0
                why = (self.state.get('snapshot_errors') or {}).get(w) or 'нет снимка скважины'
                self.state.setdefault('skipped', {})[w] = 'в модели скважина на дату ГДИ не работает (%s): подбор на модели с мульта 1,0' % why
                out[w] = {'inc': 1.0, 'd': None, 'source': 'старт с мульта 1,0 (скважина в модели не работает на дату ГДИ)', 'problems': [why]}
                continue
            try:
                if self.phase_cells is not None:
                    self.phase_cells.attach(snap, g, self.cfg)
                skin_snap = self.skin_snaps.get(w)
                if self.st.tune_skin and self.phase_cells is not None and skin_snap is not None and skin_snap is not snap:
                    self.phase_cells.attach(skin_snap, g, self.cfg)
                target = self.targets.get(w, curve_target.Target())
                out[w] = fit_start(target.for_fit(g, self.cfg.ab_q_units), snap, self.pvt, self.cfg, self.st,
                                   self.schedule_connections.get((self.start, w)), skin_snap)
            except PhaseMismatch as e:
                self.state.setdefault('skipped', {})[w] = str(e)
                continue
            except AdaptError as e:
                # формула мульт не нашла: скважину всё равно настраиваем на модели, начиная с мульта 1,0 (секущая по ошибке дальше)
                self.state.setdefault('skipped', {})[w] = 'формула не нашла мульт (%s): подбор на модели с мульта 1,0' % e
                out[w] = {'inc': 1.0, 'd': None, 'source': 'старт с мульта 1,0 (формула не нашла мульт)', 'problems': [str(e)]}
                continue
        return out

    # ---------- цикл ----------
    def run(self) -> dict:
        self.state['started'] = time.time()
        self._push(status='running', message='итерация 0: прогон исходной модели')
        its: List[dict] = self.state['iterations']
        hist: Dict[str, List[tuple]] = {}
        done = self.finished_wells
        reached = set()
        samples = {}
        best: Dict[str, dict] = {}                                   # лучшая пара по скважине: err, m, wr, pt (точка в hist)
        damp: Dict[str, float] = {}                                  # доверительный шаг: после неудачи вдвое меньше
        try:
            original = self.originals
            studies = [(self.start, w) for w in self.gdis]
            if self.st.tune_skin:
                self.schedule_events = list(schedule_mults.read_events(self.model_data))
                self.schedule_connections = schedule_mults.skin_connections(self.schedule_events, studies)
            if original is None:
                events = self.schedule_events if self.st.tune_skin else schedule_mults.read_events(self.model_data)
                original = schedule_mults.baseline(events, studies)
            its.append(self._iteration(0, None, 'исходная модель'))
            for w, row in its[0]['wells'].items():
                row['schedule_mults'] = original[self.start, w]
                error = row.get('err_curve') if row.get('calibration_target') == 'curve' else row['err']
                reason = self.st.target_reached(w, error)
                if reason:
                    reached.add(w)
                    if error <= 1e-8:
                        done.add(w)
                    self.state.setdefault('stopped', {})[w] = reason
                    self.state.setdefault('baseline_met', []).append(w)
            if len(reached) == len(self.gdis):
                self._push(status='done', stop_reason='цель достигнута в исходной модели', message='готово')
                return self.state
            self._push()
            mults = self._initial_mults()
            for w, m in mults.items():
                hist.setdefault(w, [])
            if mults and set(mults) <= reached:
                self._push(status='done', stop_reason='остались только скважины, достигшие цели', message='готово')
                return self.state
            if not mults:
                self.state['no_mults'] = True
                self._push(status='failed', stop_reason='нет скважин, для которых удалось подобрать мульты', message=str(self.state.get('skipped', '')))
                return self.state
            for k in range(1, self.st.max_iter + 1):
                if self.cancel.is_set():
                    raise Cancelled()
                self._push(message=f'итерация {k}: прогон модели с мультами')
                it = self._iteration(k, mults, f'мульты, итерация {k}')
                its.append(it)
                for w, m in mults.items():
                    if w in done:
                        continue
                    wr = it['wells'][w]
                    if wr.get('phase_notes'):
                        self.state.setdefault('skipped', {})[w] = (self.state.get('skipped', {}).get(w, '') + ' Подбор остановлен: ' + ' '.join(wr['phase_notes'])).strip()
                        done.add(w)
                        continue
                    if wr['e'] is not None:
                        hist.setdefault(w, []).append((math.log(m['inc']), wr['e']))
                    if wr['err'] is not None:
                        if w not in best or wr['err'] < best[w]['err'] - 1e-9:
                            best[w] = {'err': wr['err'], 'm': dict(m), 'wr': wr, 'pt': hist[w][-1] if wr['e'] is not None else None, 'k': k}
                        else:
                            damp[w] = damp.get(w, 1.0) * 0.5
                            if best[w]['err'] > 0 and wr['err'] >= self.st.bad_jump * best[w]['err']:
                                damp[w] *= 0.5                                   # заведомо плохая проба: следующий шаг втрое осторожнее
                    reason = self.st.target_reached(w, wr['err'])
                    if reason:
                        if w not in reached or best[w]['k'] == k:
                            self.state.setdefault('stopped', {})[w] = reason
                        reached.add(w)
                        if wr['err'] <= 1e-8:
                            done.add(w)
                            continue
                    if k >= 2 and w not in done and self._pinned(w, wr, hist.get(w, [])):
                        done.add(w)
                    elif wr['err'] is not None and k < self.st.max_iter:
                        samples.setdefault(w, []).append((m, wr))
                        reason = stop_by_response(samples[w], self.st, self.st.thr(w))
                        if reason:
                            self.state.setdefault('stopped', {})[w] = reason
                            done.add(w)
                self._push()
                if set(mults) <= done | reached:
                    self._push(status='done', stop_reason='подбор завершён, причины указаны по скважинам', message='готово')
                    break
                if k == self.st.max_iter:
                    self._push(status='done', stop_reason='лимит итераций', message='достигнут лимит итераций')
                    break
                nxt, needs_run = {}, False
                for w, m in mults.items():
                    if w in done or not hist.get(w) or w not in best:
                        done.add(w)
                        winner = self.best(w)
                        if winner:
                            nxt[w] = winner['mults'][w]
                        elif w not in self.state.get('baseline_met', ()):
                            nxt[w] = m
                        continue
                    mb, wr, g = best[w]['m'], best[w]['wr'], damp.get(w, 1.0)
                    if best[w].get('k') == 1:                                                # старт по формуле: пробуем осторожно
                        g *= min(1.0, math.log(self.st.first_step) / math.log(self.st.step_limit))               # шаг всегда от лучшей точки, не от последней
                    h = [x for x in hist[w] if x is not best[w]['pt']] + ([best[w]['pt']] if best[w]['pt'] else [])
                    tried = {pair_key(it['mults'][w]) for it in its if w in it['mults']}
                    observations = [(it['mults'][w], it['wells'][w]) for it in its
                                    if w in it['mults'] and w in it['wells'] and it['wells'][w].get('err') is not None]
                    candidate = response_correction(mb, wr, observations, self.st, self.cfg.bounds_for(w), g,
                                                    _start_d(self.snapshots.get(w)))
                    if candidate.get('d') != mb.get('d'):
                        h = h[-1:]
                    if h and (pair_key(candidate) in tried or (self.st.metric == 'regimes' and candidate.get('d') == mb.get('d'))):
                        lm_c, _ = next_mult(h, self.st.step_limit, self._bounds(w))
                        candidate['inc'] = math.exp(h[-1][0] + g * (lm_c - h[-1][0]))
                    hist[w] = h
                    if pair_key(candidate) in tried:
                        candidate = explore_pair(mb, tried, self.cfg.bounds_for(w)) or candidate
                    if pair_key(candidate) not in tried:
                        needs_run |= w not in reached
                        nxt[w] = dict(candidate, source=f'уточнено по прогону (итерация {k}, шаг ×{g:g})')
                    else:
                        done.add(w)
                        winner = self.best(w)
                        if winner:
                            nxt[w] = winner['mults'][w]
                if not needs_run:
                    self._push(status='done', stop_reason='нечего пробовать', message='остановлено: мульты упёрлись в границы, новых значений нет')
                    break
                mults = nxt
            else:
                self._push(status='done', stop_reason='лимит итераций', message='повторы после базового прогона не заданы')
        except Cancelled:
            self._push(status='cancelled', stop_reason='остановлено инженером', message='остановлено')
        except Exception as e:
            if isinstance(e, NoRestart):
                self._write_journal()
                raise                                           # дату пропустит очередь (AutoBatch), без ошибки цикла
            if isinstance(e, rr.NoHistoryError):
                self.state['no_history'] = list(e.wells)
            self._push(status='failed', stop_reason=f'{type(e).__name__}: {e}', message='ошибка')
        self._write_journal()
        return self.state

    # ---------- результат ----------
    def best(self, w: str) -> Optional[dict]:
        """Итерация с наименьшей ошибкой скважины (с мультами)."""
        cand = [it for it in self.state['iterations'] if it['k'] > 0 and w in it['mults'] and it['wells'][w]['err'] is not None]
        winner = min(cand, key=lambda it: it['wells'][w]['err']) if cand else None
        if winner and w in self.state.get('baseline_met', ()):
            row = self.state['iterations'][0]['wells'][w]
            baseline = row.get('err_curve') if row.get('calibration_target') == 'curve' else row['err']
            if baseline <= winner['wells'][w]['err']:
                return None
        return winner

    def best_results(self) -> dict:
        results = {}
        for well in self.gdis:
            winner = self.best(well)
            if winner:
                results[well] = dict(winner['mults'][well], k=winner['k'], err=winner['wells'][well]['err'])
            elif well in self.state.get('baseline_met', ()):
                row = self.state['iterations'][0]['wells'][well]
                err = row.get('err_curve') if row.get('calibration_target') == 'curve' else row['err']
                results[well] = dict(err=err, inc=1.0, d=None, k=0, source='исходная модель')
        return results

    def _write_journal(self) -> None:
        if self.journal is None:
            return
        for w, g in self.gdis.items():
            it = self.best(w)
            if it:
                m = it['mults'][w]
                self.journal.add(SimpleNamespace(wname=w, date=self.start, pi_mult=m['inc'], d=m.get('d'), skin_delta=m.get('skin_delta'), skin_cells=m.get('skin_cells')), state='base',
                                 note=f'автоцикл, итерация {it["k"]}, ошибка {it["wells"][w]["err"]:.1f} %')

    def rollback(self, k: int) -> Dict[str, dict]:
        """Мульты на итерации k (для вставки в модель); журнал пересчитывается под эти значения."""
        it = next((x for x in self.state['iterations'] if x['k'] == k), None)
        if it is None:
            raise ValueError(f'нет итерации {k}')
        if self.journal is not None:
            for w, m in it['mults'].items():
                self.journal.add(SimpleNamespace(wname=w, date=self.start, pi_mult=m['inc'], d=m.get('d'), skin_delta=m.get('skin_delta'), skin_cells=m.get('skin_cells')), state='base',
                                 note=f'откат на итерацию {k}')
        return it['mults']


def _f(x) -> Optional[float]:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def snapshots_for(snaps: Optional[dict], gdis: Sequence[GDI]) -> Optional[dict]:
    """Снимки комплекта для набора ГДИ одной даты: в комплекте ключи «скважина@ГГГГ-ММ-ДД» (одна скважина на много дат); для цикла
    одной даты нужен словарь по имени скважины. Нет снимка на дату - скважины в словаре нет; пусто - None (базовый прогон нужен)."""
    if not snaps:
        return None
    out = {}
    for g in gdis:
        key = f'{g.wname}@{g.date:%Y-%m-%d}'
        snap = snaps.get(key) or snaps.get(g.wname)
        if snap is not None:
            out[g.wname] = snap
    return out or None


def group_by_date(gdis: Sequence[GDI]) -> Dict[datetime, List[GDI]]:
    out: Dict[datetime, List[GDI]] = {}
    for g in gdis:
        out.setdefault(g.date, []).append(g)
    return dict(sorted(out.items()))


class NoRestart(Exception):
    """У модели нет состояния на дату ГДИ (модель рассчитана не до этой даты): дату пропускаем с причиной."""


class AutoBatch:
    """Очередь циклов по датам ГДИ, строго по одному прогону модели (параллельные запуски не делаем: ПК не вывозит нагрузку).

    Исследования группируются по дате, даты идут от поздних к ранним (иначе рестарт с ранней даты перезапишет шаги, нужные для поздних). Для даты шаг рестарта берётся из журнала расчёта исходной модели
    (RESULTS/<имя>.job.log: шаги отчёта и дни), если журнала нет - из RSM рабочей папки, иначе нужен ручной шаг.
    Состояние пишется в batch.json после каждой даты: после остановки или сбоя очередь продолжается с первой невыполненной.
    Если даны снимки модели (комплект, один запуск калькулятора на все скважины), базовый прогон на дату не нужен, а скважины,
    для которых формула ГДМ уже обещает ошибку в пределах порога, при accept_formula принимаются без прогона модели
    (в журнале помечены «по формуле»): это основной способ сократить число прогонов при сотнях исследований."""

    def __init__(self, model_data: str, workdir: str, runner: Runner, gdis: Sequence[GDI], cfg, pvt, settings: Optional[LoopSettings] = None,
                 restart: Optional[int] = None, journal: Optional[MultJournal] = None, snapshots: Optional[dict] = None,
                 accept_formula: bool = False, on_update: Optional[Callable[[dict], None]] = None):
        self.model_data, self.workdir, self.runner, self.cfg, self.pvt = model_data, workdir, runner, cfg, pvt
        self.st, self.restart, self.journal, self.snapshots = settings or LoopSettings(), restart, journal, snapshots
        self.accept_formula, self.on_update = accept_formula and self.st.target == 'points' and not self.st.tune_skin, on_update
        self.phase_cells = None
        if self.accept_formula and getattr(pvt, 'source', None):
            from .model_phases import ModelCells
            self.phase_cells = ModelCells(model_data)
        # от поздних дат к ранним: рестарт с шага D перезаписывает результаты рабочей копии ПОСЛЕ D, ранние шаги целы
        self.groups = dict(sorted(group_by_date(gdis).items(), reverse=True))
        self.cancel = threading.Event()
        self.loop: Optional[AutoLoop] = None
        self.state = {'status': 'idle', 'message': '', 'stop_reason': '', 'started': 0.0,
                      'target_config': self._target_config(), 'thresholds': {g.wname: self.st.thr(g.wname) for g in gdis}, 'dates': [
            {'date': d.strftime('%Y-%m-%d'), 'wells': [g.wname for g in gs], 'status': 'queued', 'runs': 0, 'results': {}} for d, gs in self.groups.items()]}
        self._load()

    # --- состояние на диске ---
    def _path(self) -> str:
        return os.path.join(self.workdir, 'batch.json')

    def _target_config(self):
        return {'target': self.st.target, 'metric': self.st.metric, 'early_stop_pct': self.st.early_stop_pct,
                **({'curve_dev_pct': self.st.curve_dev_pct} if self.st.target == 'auto_curve' else {})}

    def _load(self) -> None:
        try:
            with open(self._path(), encoding='utf-8') as f:
                old = json.load(f)
        except (OSError, ValueError):
            return
        if old.get('run_id'):
            return
        old_target = {'target': 'points', 'metric': self.st.metric, 'early_stop_pct': 2.0, **old.get('target_config', {})}
        if old_target != self.state['target_config']:
            return
        # Короткий цикл учитываем только при явном завершении по отклику.
        done = {}
        for item in old.get('dates', []):
            if item.get('status') != 'done' or (item.get('runs', 0) < self.st.max_iter + 1 and not (item.get('adaptive_done'))):
                continue
            results = item.get('results') or {}
            if not all(w in results and _f(results[w].get('err')) is not None
                       and float(results[w]['err']) <= self.st.thr(w) for w in item.get('wells', [])):
                continue
            done[item['date']] = item
        for i, x in enumerate(self.state['dates']):
            if x['date'] in done and done[x['date']].get('wells') == x['wells']:
                self.state['dates'][i] = done[x['date']]

    def _push(self, **kw) -> None:
        self.state.update(kw)
        if self.on_update:
            self.on_update(self.state)
        try:
            os.makedirs(self.workdir, exist_ok=True)
            with open(self._path(), 'w', encoding='utf-8') as f:
                json.dump(self.state, f, ensure_ascii=False, indent=1, default=float)
        except OSError:
            pass

    def stop(self) -> None:
        self.cancel.set()
        if self.loop:
            self.loop.stop()

    # --- шаг рестарта ---
    def restart_for(self, date: datetime) -> Optional[int]:
        """Шаг рестарта на начало даты ГДИ: из журнала расчёта исходной модели (RESULTS/<имя>.job.log, только чтение), иначе из RSM
        рабочей папки (годится для дат раньше уже посчитанных), иначе заданный вручную."""
        from .rsm import rsm_times
        src_dir = os.path.dirname(os.path.abspath(self.model_data))
        base = os.path.splitext(os.path.basename(self.model_data))[0]
        try:
            t0 = float((date - cb.model_start(cb._read(self.model_data)[0])).days)
        except (OSError, cb.CaseError):
            return self.restart
        end = self._model_end_days(src_dir, base)
        if end is not None and t0 > end:
            last = cb.model_start(cb._read(self.model_data)[0]) + timedelta(days=end)
            raise NoRestart('у модели нет шага рестарта на эту дату: модель рассчитана только до %s' % last.strftime('%d.%m.%Y'))
        # tNavigator стартует рестарт только с шагов, где сохранены карты (RESULTS/<имя>/outsol_ts_maps.meta, секция [timesteps]):
        # любой другой номер он молча откатывает на старый шаг и считает часы. Поэтому сначала берётся сохранённый шаг
        meta = os.path.join(src_dir, 'RESULTS', base, 'outsol_ts_maps.meta')
        if os.path.exists(meta):
            try:
                steps = cb.restart_steps_from_meta(meta)
                if steps:
                    return cb.restart_step_from_meta(steps, date)
            except (OSError, cb.CaseError):
                pass
        # строки «ОТЧЁТ N … ДЕНЬ …» лежат в RESULTS/<имя>/result.log (в tNavigator 21.3 job.log - журнал запуска без шагов отчёта);
        # job.log оставлен запасным вариантом для версий, где шаги пишутся в него
        for log in (os.path.join(src_dir, 'RESULTS', base, 'result.log'), os.path.join(src_dir, 'RESULTS', base + '.job.log')):
            if os.path.exists(log):
                try:
                    return cb.restart_step_from_log(cb.steps_from_job_log(log), t0)
                except (OSError, cb.CaseError):
                    continue
        rsm = os.path.join(self.workdir, base + '.RSM')
        if os.path.exists(rsm):
            try:
                times = rsm_times(rsm)
                if times and t0 <= times[-1]:
                    return cb.restart_step_from_times(times, t0)
            except (OSError, ValueError, cb.CaseError):
                pass
        return self.restart

    @staticmethod
    def _model_end_days(src_dir: str, base: str) -> Optional[float]:
        """Последний рассчитанный день исходной модели (дни от START) по журналу отчётов; нет журнала - None (не проверяем)."""
        for log in (os.path.join(src_dir, 'RESULTS', base, 'result.log'), os.path.join(src_dir, 'RESULTS', base + '.job.log')):
            if os.path.exists(log):
                try:
                    steps = cb.steps_from_job_log(log)
                except (OSError, cb.CaseError):
                    continue
                if steps:
                    return max(float(d) for _, d in steps)
        return None

    # --- формула без прогона ---
    def _accepted_by_formula(self, group: Sequence[GDI]):
        """(принятые без прогона {скв: мульт}, остальные GDI) по предсказанной формулой ошибке депрессии."""
        acc, rest = {}, []
        for g in group:
            snap = (self.snapshots or {}).get(g.wname)
            if snap is None:
                rest.append(g)
                continue
            try:
                if self.phase_cells is not None:
                    self.phase_cells.attach(snap, g, self.cfg)
                r = adapt_well(g, snap, self.pvt, self.cfg)
            except AdaptError:
                rest.append(g)
                continue
            err = r.dep_errs_after.get('regimes' if self.st.metric == 'regimes' else 'dp2')
            if r.ok and err is not None and err == err and err <= self.st.thr(g.wname):
                acc[g.wname] = {'inc': float(r.pi_mult), 'd': float(r.d), 'err': float(err), 'source': 'по формуле, без прогона модели'}
            else:
                rest.append(g)
        return acc, rest

    # --- очередь ---
    def run(self) -> dict:
        self.state['started'] = time.time()
        self._push(status='running', message='очередь запущена')
        try:
            original = schedule_mults.baseline(schedule_mults.read_events(self.model_data),
                                               [(g.date, g.wname) for group in self.groups.values() for g in group])
            for d, group in self.groups.items():
                item = next(x for x in self.state['dates'] if x['date'] == d.strftime('%Y-%m-%d'))
                if item['status'] in ('done', 'accepted'):
                    continue
                if self.cancel.is_set():
                    raise Cancelled()
                self._push(message=f'дата {item["date"]} ({self.state["dates"].index(item) + 1} из {len(self.groups)})')
                run_group = group
                if self.accept_formula and self.snapshots:
                    acc, run_group = self._accepted_by_formula(group)
                    for w, m in acc.items():
                        item['results'][w] = {'err': m['err'], 'inc': m['inc'], 'd': m['d'], 'k': 0, 'source': m['source']}
                        if self.journal is not None:
                            self.journal.add(SimpleNamespace(wname=w, date=d, pi_mult=m['inc'], d=m['d']), state='base', note='по формуле, без прогона модели')
                if not run_group:
                    item['status'] = 'accepted'
                    self._push()
                    continue
                try:
                    restart = self.restart_for(d)
                except NoRestart as e:
                    item['status'] = 'skipped'
                    item['message'] = str(e)
                    self._push()
                    continue
                if restart is None:
                    raise ValueError(f'для даты {item["date"]} неизвестен шаг рестарта: укажите его для первой даты (дальше он берётся из RSM)')
                item['status'] = 'running'
                self._push()
                snaps = {g.wname: self.snapshots[g.wname] for g in run_group if self.snapshots and g.wname in self.snapshots}
                self.loop = AutoLoop(self.model_data, self.workdir, self.runner, run_group, self.cfg, self.pvt, self.st, restart, self.journal,
                                     snapshots=snaps or None, tag='_' + item['date'], originals=original)
                self.loop.cancel = self.cancel
                try:
                    st = self.loop.run()
                except NoRestart as e:
                    item['status'], item['message'] = 'skipped', str(e)
                    self._push()
                    continue
                dropped = {}
                while st.get('no_history'):
                    # у части скважин до даты ГДИ нет дебита истории: их исключаем с причиной, остальные считаем дальше
                    for w in st['no_history']:
                        dropped[w] = 'нет дебита истории (WCONHIST GRAT) в расписании до даты ГДИ: тестовое расписание построить нельзя'
                    run_group = [g for g in run_group if g.wname not in dropped]
                    if not run_group:
                        break
                    snaps = {g.wname: self.snapshots[g.wname] for g in run_group if self.snapshots and g.wname in self.snapshots}
                    self.loop = AutoLoop(self.model_data, self.workdir, self.runner, run_group, self.cfg, self.pvt, self.st, restart, self.journal,
                                         snapshots=snaps or None, tag='_' + item['date'], originals=original)
                    self.loop.cancel = self.cancel
                    st = self.loop.run()
                if dropped:
                    st.setdefault('skipped', {}).update(dropped)
                    if not run_group:
                        st['no_mults'] = True
                        st['stop_reason'] = 'ни у одной скважины даты нет дебита истории до даты ГДИ'
                    self.loop._push()
                item['runs'] = len([i for i in st['iterations']])
                item['results'].update(self.loop.best_results())
                if st['status'] == 'cancelled':
                    item['status'] = 'queued'
                    raise Cancelled()
                item['status'] = 'done' if st['status'] == 'done' else 'failed'
                item['adaptive_done'] = bool(st.get('stopped')) and all(g.wname in st['stopped'] for g in run_group)
                item['message'] = ' · '.join([st.get('stop_reason', '')] + [f'{w}: {r}' for w, r in st.get('stopped', {}).items()])
                self._push()
                if item['status'] == 'failed' and st.get('no_mults'):
                    continue                                    # на дате нечего подбирать: помечена, очередь идёт дальше
                if item['status'] == 'failed':
                    self._push(status='failed', stop_reason=f'дата {item["date"]}: {item["message"]}', message='очередь остановлена на ошибке: после исправления запуск продолжит с этой даты')
                    return self.state
            nof = len([x for x in self.state['dates'] if x['status'] == 'failed'])
            nsk = len([x for x in self.state['dates'] if x['status'] == 'skipped'])
            self._push(status='done', stop_reason='очередь выполнена' + (f'; дат без подобранных мультов: {nof}' if nof else '')
                       + (f'; дат пропущено (у модели нет шага рестарта): {nsk}' if nsk else ''), message='готово')
        except Cancelled:
            self._push(status='cancelled', stop_reason='остановлено инженером', message='остановлено: запуск продолжит с первой невыполненной даты')
        except Exception as e:
            self._push(status='failed', stop_reason=f'{type(e).__name__}: {e}', message='ошибка')
        return self.state
