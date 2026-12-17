"""ГВК модели по всем скважинам модели для изолиний на «Картах» (режим «все скважины модели», по умолчанию выключен).

Для каждой скважины берётся колонна её ячеек вскрытия на выбранном шаге рестарта (ближайший к дате; по умолчанию последний) и
считается прежней логикой `column_gwc` — той же, что «ГВК по скважинам» в ГДМ. Критерий газа — порог Sg (или SGCR из INIT).
Координаты — в той же системе, что у кровли (COORD модели или система карты по MAPAXES, см. `roof.pick_frame`): изолиния и кровля совмещаются.

Поверхность по всем скважинам неровная: это не ошибка, а материал для подсказок. Что показывает «Карта» по этим точкам — разброс от
соседей, разрыв контакта, невязка к ГИС — считает фронт; исключает скважину инженер вручную. Здесь только данные модели.
Python 3.8+.
"""
from __future__ import annotations

import datetime as dt
import os
import threading
from collections import Counter, OrderedDict
from typing import Dict, List, Optional, Tuple

from pxg_core import runlog
from tnav_results.files import iter_restart_steps
from tnav_results.gwc_criterion import Criterion, Variant, formula, prepare, preset, step_arrays, DEFAULT_WELL_PRESET, PRESETS, per_unit, run_variants
from tnav_results.indicators import pick_step, read_well_connections
from tnav_results.well_gwc import column_gwc, wells_gwc_over_time

from .models import well_number
from .roof import _model, pick_frame, to_map

_dates_cache: "OrderedDict[tuple, List[Tuple[int, dt.datetime]]]" = OrderedDict()
_lock = threading.Lock()


def _sibling(anchor: str, ext: str) -> Optional[str]:
    """Файл с тем же стемом и расширением `ext` (без учёта регистра) в папке модели; None — нет."""
    folder, stem = os.path.dirname(anchor), os.path.splitext(os.path.basename(anchor))[0].lower()
    try:
        names = os.listdir(folder or ".")
    except OSError:
        return None
    for n in names:
        base, e = os.path.splitext(n)
        if base.lower() == stem and e.upper() == ext:
            return os.path.join(folder, n)
    return None


def _dates(unrst: str) -> List[Tuple[int, dt.datetime]]:
    """(позиция, дата) шагов с кубом SGAS. Только даты: шаги с блоками большие, их держать в памяти не нужно."""
    stat = os.stat(unrst)
    key = (os.path.realpath(unrst), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    with _lock:
        if key in _dates_cache:
            _dates_cache.move_to_end(key)
            return _dates_cache[key]
    # После рестартов SEQNUM может повториться. Индексируем физические записи.
    out = [(i, s.date) for i, s in enumerate(iter_restart_steps(unrst))
           if s.date is not None and s.find("SGAS") is not None]
    out.sort(key=lambda pair: pair[1])
    with _lock:
        _dates_cache[key] = out
        while len(_dates_cache) > 2:
            _dates_cache.popitem(last=False)
    return out


def all_wells(anchor: str, date: Optional[str] = None, criterion: Optional[Criterion] = None,
              wells_xy: Optional[Dict[int, Tuple[float, float]]] = None, frame: str = "auto", historical_only: bool = False) -> dict:
    """ГВК всех скважин модели на шаге рестарта, ближайшем к `date` (ГГГГ-ММ-ДД; пусто — последний непредстоящий шаг).

    criterion — критерий «газ» (tnav_results.gwc_criterion); без него — пресет ГВК по скважинам (Sg > SGCR).
    wells_xy, frame — как у кровли: x, y точек в системе COORD или, если у модели MAPAXES и скважины лежат в системе карты, в ней.
    anchor — любой файл модели (тот же стем, что у EGRID/INIT/UNRST). Ответ:
    dates — даты всех шагов; date — выбранный шаг; points — скважины с газом:
    {w, n, x, y, td, tdi, lo, loi, torn, edge, cols}; n — номер скважины «Карт» (как в tNavigator-привязке), None — нет цифр: td/lo — ГВК по границе ячейки (сверху вниз / самый нижний газ), tdi/loi — по
    интерполяции Sg; torn — способы дали разные контакты (разорван); edge — газ упирается в низ сетки; cols — колонн с газом.
    no_gas — скважины с ячейками вскрытия без газа. Глубины — а.о., со знаком минус.
    """
    m, _source = _model(anchor)                                   # сетка EGRID той же модели (ValueError, если её нет)
    frame_used = pick_frame(m.grid, wells_xy, frame)
    to_xy = to_map(m.grid) if frame_used == "map" else None
    unrst = _sibling(anchor, ".UNRST")
    if unrst is None:
        raise ValueError("В папке модели нет файла рестарта UNRST: ГВК по всем скважинам не считается")
    dated = _dates(unrst)
    if not dated:
        raise ValueError("В выбранном UNRST нет датированных шагов с кубом SGAS")
    # Для суточного выбора берём последнюю запись дня. По умолчанию не уходим в прогноз.
    days = {stamp.date(): i for i, stamp in dated}
    today = dt.date.today()
    target = dt.date.fromisoformat(date) if date else today
    base = {"dates": [d.isoformat() for d in days], "model": os.path.basename(anchor), "frame": frame_used,
            "presets": [{"id": p["id"], "title": p["title"]} for p in PRESETS]}
    allowed = [d for d in days if d <= today] if historical_only or not date else list(days)
    if not allowed:
        return {**base, "date": "", "points": [], "no_gas": [], "sgr_source": "", "criterion": "",
                "note": "Сохранены только прогнозные шаги SGAS. Укажите дату среза вручную."}
    day = min(allowed, key=lambda d: (abs((d - target).days), d))
    st = next(s for i, s in enumerate(iter_restart_steps(unrst)) if i == days[day])
    init = _sibling(anchor, ".INIT")
    crit = criterion or preset(DEFAULT_WELL_PRESET)
    prep = prepare(m, init, crit)
    rows, info = wells_gwc_over_time(m, init, unrst, crit.fallback, steps=[st], criterion=crit)
    conn = read_well_connections(unrst, st)
    arrs = step_arrays(m, unrst, st, prep) if rows else None
    q, thr_units = (m.to_units(arrs[0], "SGAS")[0], per_unit(arrs[1], m.n_active)) if arrs else (None, None)
    points: List[dict] = []
    for r in rows:
        zc: Dict[Tuple[int, int], float] = {}                       # колонна с газом -> глубина центра её первой ячейки вскрытия
        edge_td = edge_lo = False
        for i, j, k in conn.get(r.well, []):
            if (i, j) in zc:
                continue
            contact = column_gwc(m, q, thr_units, (i, j))
            if contact is not None:
                zc[(i, j)] = m.centre((i, j, k))
                edge_td |= contact.top_down.at_grid_edge
                edge_lo |= contact.lowest.at_grid_edge
        if not zc or r.cell_top_down is None:
            continue
        xy = [m.column_xy(i, j, z) for (i, j), z in zc.items()]
        if to_xy:
            xy = [to_xy(*p) for p in xy]
        points.append({"w": r.well, "n": well_number(r.well), "x": round(sum(p[0] for p in xy) / len(xy), 2), "y": round(sum(p[1] for p in xy) / len(xy), 2),
                       "td": round(r.cell_top_down, 2), "tdi": round(r.interp_top_down, 2),
                       "lo": round(r.cell_lowest, 2), "loi": round(r.interp_lowest, 2),
                       "torn": bool(r.torn), "edge": bool(r.at_grid_edge), "edge_td": edge_td, "edge_lo": edge_lo, "cols": r.columns})
    counts = Counter(well_number(w) for w in conn)
    ambiguous = sorted(n for n, count in counts.items() if n is not None and count > 1)
    used = {p["w"] for p in points}
    note = ""
    if not any(conn.values()):
        note = "В срезе нет соединений скважин. Проверьте IWEL, ZWEL, ICON или выберите другой срез."
    elif not points:
        note = "В выбранном шаге нет скважин с газом в колоннах вскрытия."
    return {**base, "date": st.date.date().isoformat(), "points": points,
            "ambiguous": ambiguous, "no_gas": sorted(w for w in conn if conn[w] and w not in used), "sgr_source": info.get("sgr_source", ""),
            "criterion": formula(crit), "note": note}


def all_wells_variants(anchor: str, date: Optional[str], items: List[Variant],
                       wells_xy: Optional[Dict[int, Tuple[float, float]]] = None, frame: str = "auto", historical_only: bool = False) -> dict:
    """ГВК всех скважин по нескольким критериям (варианты из `gwc_criterion.variants`): каждый — отдельный расчёт на шаге рестарта.

    Ответ: variants — по порядку вариантов {label, criterion, points, no_gas, sgr_source}; остальное как у `all_wells`.
    Каждый вариант — полный проход по рестарту, поэтому число вариантов ограничено в `gwc_criterion`.
    """
    base = {}

    def one(crit: Criterion) -> dict:
        r = all_wells(anchor, date, crit, wells_xy, frame, historical_only)
        base.update({k: r[k] for k in ("dates", "date", "model", "presets", "frame")})
        return {"criterion": r["criterion"], "points": r["points"], "no_gas": r["no_gas"], "sgr_source": r["sgr_source"]}

    done = run_variants(items, one, lambda n, total, label: runlog.log.info("Карты: ГВК по критериям, вариант %d из %d: %s", n, total, label))
    out = {"variants": [{"label": it.label, **res} for it, res in done]}
    out.update(base)
    return out
