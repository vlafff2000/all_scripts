"""Тестовый прогон модели под режимы ГДИ (этап 4 плана «Адаптация по ГДИ»).

Идея: в КОПИИ модели на дату ГДИ скважины по очереди задаются дебитами режимов исследования (WCONHIST GRAT, каждый режим -
отдельный шаг), после последнего режима возвращается дебит истории. Из BASE.RSM читаются забойное и пластовое давления на
конце каждого режима: депрессия модели Pпл - Pзаб сравнивается с депрессией ГДИ режим за режимом (в рабочей точке истории
модель с ГДИ сравнивать нельзя - дебиты разные). Оригинал модели не меняется: тут только текст расписания и разбор результатов.
Мульты (WPIMULT/WDFAC) вставляются на дату первого режима теми же блоками, что и в data_patch.
"""
from __future__ import annotations

import re
import fnmatch
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import depression as dpm
from .data_patch import MARK, _clean, _keywords, scan_dates, strip_marked
from .gdi import fit_ab_dp2
from .outputs import MONTHS
from .physics import BETA
from .rsm import value_at
from .snapshot import WellSnapshot


def _fmt(d: datetime) -> str:
    return f'{d.day:02d} {MONTHS[d.month - 1]} {d.year}'


def cut_schedule(text: str, start: datetime, preserve_mults: bool = False) -> List[str]:
    """Строки расписания до первой даты >= start (сама дата и всё после отбрасываются). Блоки DATES целиком сохраняются."""
    lines = text.splitlines()
    if not preserve_mults:
        lines = strip_marked(lines)
    for b in scan_dates(lines):
        for idx, (i, d) in enumerate(b['items']):
            if d >= start:
                if idx == 0:
                    return lines[:b['start']]
                return lines[:i] + ['/']               # дата в середине блока: закрываем блок перед ней
    return lines


def events_on_date(text: str, start: datetime, preserve_mults: bool = False) -> List[str]:
    """Исходные команды после даты ГДИ до следующей календарной даты.

    В блоке из нескольких DATES команды относятся только к последней дате. Не повторяем
    временные шаги: они сместили бы начало исследования и исказили всё расписание.
    """
    lines = text.splitlines()
    if not preserve_mults:
        lines = strip_marked(lines)
    blocks = scan_dates(lines)
    out = []
    for i, block in enumerate(blocks):
        if not block['items'] or block['items'][-1][1] != start:
            continue
        end = blocks[i + 1]['start'] if i + 1 < len(blocks) else len(lines)
        part = lines[block['end'] + 1:end]
        if any(_clean(line).upper() in ('TSTEP', 'TIME', 'END') for line in part):
            raise ValueError(f'На дату ГДИ {start:%d.%m.%Y} исходное расписание содержит TSTEP, TIME или END. '
                             'Невозможно безопасно совместить его с режимами ГДИ.')
        out.extend(part)
    return out


_BLOCKS = ('WCONHIST', 'WCONPROD', 'DATES', 'WELSPECS', 'COMPDAT', 'COMPDATMD', 'WPIMULT', 'WDFAC', 'CSKIN', 'WEFAC', 'GCONPROD')


def _expand_repeats(toks: Sequence[str]) -> List[str]:
    """Повтор значений по умолчанию «N*» -> N раз «1*» (в WCONHIST «228 OPEN GRAT 2* 108750 /» - нефть и вода по умолчанию)."""
    out: List[str] = []
    for t in toks:
        m = re.fullmatch(r'(\d+)\*', t)
        out += ['1*'] * int(m.group(1)) if m else [t]
    return out


def last_hist_gas_rates(lines: Sequence[str], wells: Sequence[str]) -> Dict[str, float]:
    """Последний дебит газа истории скважины в расписании (WCONHIST ... GRAT, 6-е поле), ст. м³/сут."""
    out: Dict[str, float] = {}
    block = None
    for raw in lines:
        s = _clean(raw)
        if not s:
            continue
        if s.upper() in _BLOCKS:
            block = s.upper()
            continue
        if s == '/':
            block = None
            continue
        if block == 'WCONHIST':
            toks = _expand_repeats(s.replace('/', ' ').split())
            w = toks[0].strip("'\"")
            if w in wells and len(toks) >= 6 and toks[2].strip("'\"").upper() == 'GRAT':
                try:
                    out[w] = float(toks[5])
                except ValueError:
                    pass
    return out


def last_well_status(lines: Sequence[str], wells: Sequence[str]) -> Dict[str, str]:
    """Последний явный статус всей скважины; адресные изменения отдельных соединений не учитываются."""
    statuses, block = {}, None
    for raw in lines:
        line = _clean(raw)
        if not line:
            continue
        upper = line.upper()
        if upper in (*_BLOCKS, 'WELOPEN'):
            block = upper
            continue
        if line == '/':
            block = None
            continue
        if block not in ('WCONHIST', 'WELOPEN'):
            continue
        tokens = _expand_repeats(line.replace('/', ' ').split())
        if len(tokens) < 2:
            continue
        well, status = tokens[0].strip("'\""), tokens[1].strip("'\"").upper()
        if status in ('OPEN', 'SHUT', 'STOP') and (block != 'WELOPEN' or len(tokens) == 2):
            for name in wells:
                if fnmatch.fnmatchcase(name, well):
                    statuses[name] = status
    return statuses


class NoHistoryError(ValueError):
    """У скважин нет дебита истории (WCONHIST GRAT) до даты ГДИ: тестовое расписание строить не от чего."""

    def __init__(self, wells):
        self.wells = list(wells)
        super().__init__('нет дебита истории (WCONHIST GRAT) в расписании до даты ГДИ у скважин: ' + ', '.join(self.wells))


@dataclass
class RegimeStep:
    well: str
    k: int                       # номер режима, с 0
    q: float                     # дебит газа, ст. м³/сут
    end: datetime                # конец режима (на этой дате читаются давления)

    work_start: Optional[datetime] = None
    work_steps: int = 1
    rest_end: Optional[datetime] = None


def report_schedule(steps: Sequence[RegimeStep]) -> dict:
    """Команды TSTEP по скважинам. Номер шага отсчитывается от начала режимов на дату ГДИ."""
    out = {}
    for step in steps:
        if step.work_start is None:
            continue
        dt = (step.end - step.work_start) / step.work_steps
        ordinal = step.k * (step.work_steps + bool(step.rest_end))
        rows = out.setdefault(step.well, [])
        for i in range(step.work_steps):
            end = step.end if i + 1 == step.work_steps else step.work_start + (i + 1) * dt
            rows.append(dict(mode=step.k + 1, step=ordinal + i + 1, phase='work',
                             start=(step.work_start + i * dt).isoformat(), end=end.isoformat(),
                             q=step.q, sample=i + 1 == step.work_steps))
        if step.rest_end:
            rows.append(dict(mode=step.k + 1, step=ordinal + step.work_steps + 1, phase='rest',
                             start=step.end.isoformat(), end=step.rest_end.isoformat(), q=0, sample=False))
    return out


def build_test_schedule(text: str, start: datetime, regimes: Dict[str, Sequence[float]], mults: Optional[list] = None,
                        step_days: int = 1, extra_lines: Sequence[str] = (), prior_text: str = '', work_min: float = 60.0,
                        rest_min: float = 30.0, work_steps: int = 1,
                        day_lines: Sequence[str] = (), day_history: Optional[Sequence[str]] = None,
                        preserve_mults: bool = False, history_before: Optional[Sequence[str]] = None) -> Tuple[str, List[RegimeStep], dict]:
    """Расписание тестового прогона. regimes: {скважина: [дебиты режимов, ст. м³/сут]}; mults: [(скважина, приращение WPIMULT, D|None)]
    на дату start; extra_lines - дополнительные ключевые слова на дату start (например COMPDAT для проверки смены интервала).
    Один режим — work_min минут работы и rest_min минут остановки; давление читается в конце работы.
    work_steps разбивает общую длительность работы на равные шаги. После последнего отдыха возвращается история.
    step_days сохранён для совместимости вызовов, но не определяет длительность режима."""
    nl = '\r\n' if '\r\n' in text else '\n'
    base = cut_schedule(text, start, preserve_mults)
    original = events_on_date(text, start, preserve_mults) + list(day_lines)
    wells = list(regimes)
    previous = prior_text.splitlines() + base if history_before is None else list(history_before)
    history = previous + list(day_history if day_history is not None else original) + list(extra_lines)
    hist = last_hist_gas_rates(history, wells)
    statuses = last_well_status(history, wells)
    miss = [w for w in wells if w not in hist]
    if miss:
        raise NoHistoryError(miss)
    kmax = max(len(q) for q in regimes.values())
    out = list(base) + [MARK + ' (начало) тестовый прогон по режимам ГДИ', 'DATES', f'{_fmt(start)}\t/', '/']
    out += original + list(extra_lines)
    if mults:
        out += _keywords(start, mults, False)
    steps: List[RegimeStep] = []
    if work_min == 0:  # проекты, сохранённые до перехода на часовые режимы
        work_min = 60.0
    if not np.isfinite(work_min) or work_min <= 0 or not np.isfinite(rest_min) or rest_min < 0 or work_steps < 1:
        raise ValueError('Проверьте длительность работы и отдыха и число шагов режима.')
    if work_min > 0:
        ns = max(1, int(work_steps))
        work_d, rest_d = f'{work_min / ns / 1440.0:.10f}', f'{rest_min / 1440.0:.10f}'
        work_all = work_min
        for k in range(kmax):
            t_start = start + timedelta(minutes=k * (work_all + rest_min))
            t_end = t_start + timedelta(minutes=work_all)
            rest_end = t_end + timedelta(minutes=rest_min) if rest_min else None
            rows = []
            for w in wells:
                if k < len(regimes[w]):
                    rows.append(f'{w}\tOPEN\tGRAT\t1*\t1*\t{regimes[w][k]:.1f}\t1*\t/')
                    steps.append(RegimeStep(w, k, float(regimes[w][k]), t_end, t_start, ns, rest_end))
            out += ['WCONHIST'] + rows + ['/']
            # В исходной истории встречается WELOPEN '*' SHUT. Явно открываем только
            # скважины текущего режима: WCONHIST OPEN не во всех версиях снимает прежний SHUT.
            # Без координат WELOPEN меняет статус скважины, а не закрытые перфорации.
            out += ['WELOPEN'] + [f'{w}\tOPEN\t/' for w in wells if k < len(regimes[w])] + ['/']
            for _ in range(ns):
                out += ['TSTEP', f'{work_d} /']
            shut = [w for w in wells if k < len(regimes[w])]
            out += ['WELOPEN'] + [f'{w}\tSHUT\t/' for w in shut] + ['/']
            if rest_min:
                out += ['TSTEP', f'{rest_d} /']
        out += ['WCONHIST'] + [f'{w}\t{statuses.get(w, "OPEN")}\tGRAT\t1*\t1*\t{hist[w]:.1f}\t1*\t/' for w in wells] + ['/']
        resume_open = [w for w in wells if statuses.get(w, 'OPEN') == 'OPEN']
        if resume_open:
            out += ['WELOPEN'] + [f'{w}\tOPEN\t/' for w in resume_open] + ['/']
        total_d = kmax * (work_all + rest_min) / 1440.0
        out += ['DATES', f'{_fmt(start + timedelta(days=int(total_d) + 1))}\t/', '/', MARK + ' (конец) тестовый прогон по режимам ГДИ', '']
        return nl.join(out), steps, {'hist_rates': hist, 'n_steps': len(steps), 'start': start}


def replace_include(data_text: str, old_name: str, new_name: str) -> str:
    """В тексте .data заменяет имя INCLUDE-файла (без учёта регистра); не найдено - ошибка (копия не должна молча остаться прежней)."""
    new, n = re.subn(re.escape(old_name), lambda m: new_name, data_text, flags=re.I)
    if not n:
        raise ValueError(f'в .data нет include «{old_name}»')
    return new


def set_summary(data_text: str, summary_text: str) -> str:
    """Заменяет все секции SUMMARY (между первой SUMMARY и SCHEDULE) одной своей: тестовому прогону нужны только давления и
    параметры притока. Меньше векторов - меньше RSM и быстрее прогон."""
    m = re.search(r'^\s*SUMMARY\b', data_text, re.M)
    e = re.search(r'^\s*SCHEDULE\b', data_text, re.M)
    if not (m and e and m.start() < e.start()):
        raise ValueError('в .data не найдены секции SUMMARY и SCHEDULE')
    return data_text[:m.start()] + summary_text.rstrip('\n') + '\n\n' + data_text[e.start():]


def summary_block(wells: Sequence[str], well_vectors: Sequence[str] = ('WBHP', 'WBP', 'WBP9', 'WGPR'),
                  conn_vectors: Sequence[str] = ('CTFAC', 'CEKH', 'CDFAC', 'CDRD', 'CGPR', 'CWPR', 'CPR')) -> str:
    """SUMMARY для всех скважин и всех их соединений, без перечисления имён.

    В скважинном векторе пустой список обозначает все скважины; у вектора
    соединений отдельная запись 1* задаёт все имена и координаты по умолчанию,
    последующий / завершает список записей. wells сохранён для совместимости.
    """
    out = ['SUMMARY']
    for v in well_vectors:
        out += [v, '/']
    for v in conn_vectors:
        out += [v, '1* /', '/']
    return '\n'.join(out)


# ---------- результаты ----------
def snapshot_from_rsm(series: dict, well: str, t: float, t_name: str = '') -> WellSnapshot:
    """Снимок скважины на отчётном шаге t из рядов RSM (как данные калькулятора графиков в комплекте).
    cbp - CPR (или CDRD + WBHP, если CPR нет); cdiam = 1 и cefr = exp(ln(re/rw)+skin)/2, где ln(re/rw)+skin = 2πβ·CEKH/CTFAC
    (так проводимость и знаменатель притока восстанавливаются точно)."""
    conns = sorted({k[2] for k in series if k[0] == 'CEKH' and k[1] == well and len(k) == 3})
    if not conns:
        raise ValueError(f'в RSM нет соединений скважины {well} (CEKH): добавьте векторы соединений в SUMMARY')

    def val(key):
        # дробные сутки (шаги ГДИ): RSM округляет время вниз, нужно окно (см. _value_near)
        return value_at(series[key], t) if t == int(t) else _value_near(series[key], t, 0.0125)

    def get(v, c):
        return val((v, well, c))
    wbhp = val(('WBHP', well))
    rows, used, phase_rates, phase_connections = [], [], [], []
    for c in conns:
        cgpr, cdrd, cekh, ctfac, cdfac = get('CGPR', c), get('CDRD', c), get('CEKH', c), get('CTFAC', c), get('CDFAC', c)
        cbp = get('CPR', c) if ('CPR', well, c) in series else cdrd + wbhp
        if ctfac > 0:
            phase_connections.append(c)
            phase_rates.append((cbp, cgpr, *(get(v, c) if (v, well, c) in series else np.nan for v in ('CWPR', 'COPR'))))
        if cgpr > 0 and cekh > 0 and ctfac > 0:
            used.append(c)
            rows.append((cbp, cdrd, cgpr, cdfac, cekh, ctfac))
    if not rows:
        raise ValueError(f'скважина {well}: на шаге {t:g} нет работающих соединений')
    a = np.array(rows, float)
    denum = 2.0 * BETA * np.pi * a[:, 4] / a[:, 5]
    name = t_name or f'{t:g}'
    snap = WellSnapshot(wname=well, t_name=name, t_requested=name, substituted=False,
                        cbp=a[:, 0], cdrd=a[:, 1], cgpr=a[:, 2], cdfac=a[:, 3], cekh=a[:, 4],
                        cdiam=np.ones(len(a)), cefr=np.exp(denum) / 2.0, ctfac=a[:, 5],
                        wbp=val(('WBP', well)), wgpr=val(('WGPR', well)), wbhp=wbhp)

    snap.connections = used
    snap.phase_connections = phase_connections
    snap.phase_rates = np.asarray(phase_rates)
    for vector in ('CWPR', 'COPR'):
        setattr(snap, vector.lower(), np.array([get(vector, c) if (vector, well, c) in series else np.nan for c in used]))
    return snap


def snapshot_with_fallback(series: dict, well: str, t0: float, later: Sequence[float]) -> WellSnapshot:
    """Снимок на старте даты ГДИ; если на t0 скважина не добывает (закачка/остановка до записи даты ГДИ), - на концах режимов
    (скважина уже работает на дебите режима). Бросает ValueError, если нигде нет работающих соединений."""
    err = None
    for t in [t0] + [x for x in later if x == x]:
        try:
            snap = snapshot_from_rsm(series, well, float(t))
            if t != t0:
                snap.substituted = True
            return snap
        except ValueError as e:
            err = err or e
    raise err


def _value_near(series, t: float, tol: float) -> float:
    """Значение на отчётном шаге, ближайшем к t (дни от START), если он не дальше tol; иначе NaN.
    Дробное время RSM печатает с двумя знаками и ОКРУГЛЯЕТ ВНИЗ (17488.2292 -> 17488.22), поэтому для дробных суток окно
    несимметрично: строка может быть ниже ожидаемого времени до 0.0125 сут и выше не более чем на 0.0025 сут."""
    ts, vs = series
    ts = np.asarray(ts, float)
    if len(ts) == 0:
        return float('nan')
    if tol <= 1e-6:
        j = int(np.argmin(np.abs(ts - t)))
        return float(vs[j]) if abs(ts[j] - t) <= tol else float('nan')
    d = t - ts                                            # > 0: строка раньше ожидаемого времени
    ok = np.where((d >= -0.0025) & (d <= 0.0125))[0]
    if not len(ok):
        return float('nan')
    j = int(ok[np.argmin(np.abs(d[ok]))])
    return float(vs[j])


def model_regimes(series: dict, steps: Sequence[RegimeStep], model_start: datetime) -> Dict[str, List[dict]]:
    """По режимам: {скважина: [{k, q, t, wbhp, wbp, dep}]}; dep = Pпл - Pзаб модели на конце режима, бар (давления абсолютные)."""
    out: Dict[str, List[dict]] = {}
    for st in steps:
        t = (st.end - model_start).total_seconds() / 86400.0
        # дробные сутки (TSTEP): RSM пишет время с двумя знаками, округляя вниз; шаги 1 ч и 30 мин отстоят не менее чем на 0.02 сут
        tol = 1e-6 if t == int(t) else 0.0125
        if ('WGPR', st.well) not in series:
            raise ValueError(f'В RSM нет WGPR скважины {st.well}: невозможно проверить модельный дебит на режимах ГДИ.')
        conflicts = getattr(series, 'conflicts', {})
        for vector in ('WBHP', 'WBP', 'WGPR'):
            key = (vector, st.well)
            if key not in series:
                raise ValueError(f'В RSM нет {vector} скважины {st.well}: невозможно проверить режим ГДИ.')
            times = np.asarray(series[key][0], float)
            if len(times):
                delta = t - times
                valid = np.abs(delta) <= tol if tol <= 1e-6 else (delta >= -0.0025) & (delta <= 0.0125)
                indexes = np.flatnonzero(valid)
                if len(indexes):
                    stamp = float(times[indexes[np.argmin(np.abs(delta[indexes]))]])
                    if stamp in conflicts.get(key, ()):
                        raise ValueError(f'Скважина {st.well}, режим {st.k + 1}: в RSM несколько разных значений {vector} '
                                         f'с одинаковым округлённым временем {stamp:g} сут. Нельзя надёжно определить '
                                         'результат до остановки; проверьте запись отчётных шагов в tNavigator.')
        bhp = _value_near(series[('WBHP', st.well)], t, tol)
        bp = _value_near(series[('WBP', st.well)], t, tol)
        point = {'k': st.k, 'q': st.q, 't': t, 'wbhp': bhp, 'wbp': bp, 'dep': bp - bhp}
        point['q_model'] = _value_near(series[('WGPR', st.well)], t, tol)
        if bhp == 0 and point['q_model'] == 0:
            point['dep'] = float('nan')
        out.setdefault(st.well, []).append(point)
    return out



def regime_issues(model_rows, result, expected_count):
    """Проверяет полноту давлений и достигнутые дебиты всех режимов ГДИ."""
    issues = []
    if len(model_rows) != expected_count or len(result['dep_model']) != expected_count:
        issues.append('Получены данные не для всех режимов ГДИ.')
    for index, value in enumerate(result['dep_model'], 1):
        point = model_rows[index - 1] if index <= len(model_rows) else {}
        if not np.isfinite(value) and not (point.get('q_model') == 0 and point.get('wbhp') == 0):
            issues.append(f'Режим {index}: отсутствует модельное давление.')
    for index, regime in enumerate(model_rows, 1):
        if 'q_model' not in regime:
            continue
        actual, target = regime['q_model'], regime['q']
        if not np.isfinite(actual):
            issues.append(f'Режим {index}: задано {target:g}, модельный дебит отсутствует в RSM.')
        elif actual == 0 and target > 0 and regime.get('wbhp') == 0:
            issues.append(f'Режим {index}: задано {target:g}, в RSM на конце работы WGPR = 0 и WBHP = 0.')
        elif abs(actual - target) > 0.05 * abs(target):
            issues.append(f'Режим {index}: задано {target:g}, получено {actual:g} м³/сут.')
    return issues


def compare_with_gdi(model_rows: List[dict], p_res_gdi, bhp_gdi, ab_q_units: str = '10^3 m3/day') -> dict:
    """Депрессия модели против ГДИ по режимам (порядок режимов тот же): ошибки мер regimes и dp2, разрыв Pпл, A и B модели
    по её собственной кривой dP²(Q)."""
    dep_m = np.array([r['dep'] for r in model_rows], float)
    dep_g = np.asarray(p_res_gdi, float) - np.asarray(bhp_gdi, float)
    wbp = np.array([r['wbp'] for r in model_rows], float)
    wbhp = np.array([r['wbhp'] for r in model_rows], float)
    inactive = np.array([r['wbhp'] == 0 and r.get('q_model') == 0 for r in model_rows])
    dp2_m = np.where(inactive, np.nan, wbp ** 2 - wbhp ** 2)
    dp2_g = np.asarray(p_res_gdi, float) ** 2 - np.asarray(bhp_gdi, float) ** 2
    q_m = np.array([r.get('q_model', r['q']) for r in model_rows], float)
    a_m, b_m = fit_ab_dp2(q_m, dp2_m, ab_q_units, nonneg_b=True) if len(q_m) >= 2 else (float('nan'), float('nan'))
    return {'dep_model': dep_m, 'dep_gdi': dep_g, 'dp2_model': dp2_m, 'dp2_gdi': dp2_g,
            'err_dep_pct': dpm.rel_err_pct(dep_m, dep_g), 'err_dp2_pct': dpm.rel_err_pct(dp2_m, dp2_g),
            'p_res_gap': dpm.p_res_gap(float(np.nanmean(wbp)) if np.isfinite(wbp).any() else float('nan'), p_res_gdi), 'a_model': a_m, 'b_model': b_m}
