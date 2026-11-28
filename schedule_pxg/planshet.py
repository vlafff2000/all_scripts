"""Планшет ГВК: фактический замер ГИС (из базы ГИС) и перфорации скважин в абсолютных отметках.

База ГИС — папка выгрузки «Базы ГИС» (gis_intervals, gis_packs, gis_observations в parquet или CSV и gis_db_meta.json).
Перфорации и альтитуды — «Глубины_перфораций.xlsx». Глубины замера считаются от стола: отметка = альтитуда − глубина
(TVDSS со знаком минус, как ГВК а.о. в базе). Газонасыщенность модели — tnav_results (results.well_profile).
Всё это подсказки: инженер может исключить замер, поправить альтитуду или ГВК вручную (следующие шаги планшета).
"""
from __future__ import annotations

import os
from math import isfinite
from typing import Dict, List, Optional, Sequence

import pandas as pd

from gsp_maps.inputs import perforation_abs, read_perforations
from pxg_core import gis_export

from .project import Project

TABLES = ("gis_observations", "gis_packs", "gis_intervals")


def settings(p: Project) -> dict:
    return dict(p.sources.get("gis") or {})


def set_settings(p: Project, folder: str = "", perf_file: str = "", perf_mode: Optional[str] = None,
                 perf_model: Optional[str] = None, perf_data_dir: Optional[str] = None) -> None:
    """Папка выгрузки базы ГИС и файл перфораций; пустое значение — убрать. perf_mode: "" — по умолчанию, "ao" — столбцы
    без подписи это а.о., "md" — положительные значения без подписи это глубина от стола; None — не менять.
    perf_model: модель (путь к файлу результатов), из входных файлов которой берутся перфорации вместо файла; "" — базовая модель проекта Атласа (по умолчанию),
    "-" — не брать из моделей, только файл."""
    cur = settings(p)
    if perf_model is not None:
        cur["perf_model"] = perf_model.strip()
    if perf_data_dir is not None:
        cur["perf_data_dir"] = perf_data_dir.strip()
    cur["folder"], cur["perf_file"] = folder.strip(), perf_file.strip()
    if perf_mode is not None:
        cur["perf_mode"] = perf_mode if perf_mode in ("ao", "md") else ""
    p.sources["gis"] = {k: v for k, v in cur.items() if v}


def _read(folder: str, name: str) -> pd.DataFrame:
    base = os.path.join(folder, name)
    if os.path.isfile(base + ".parquet"):
        df = pd.read_parquet(base + ".parquet")
    elif os.path.isfile(base + ".csv"):
        df = pd.read_csv(base + ".csv", sep=";", encoding="utf-8-sig")
    else:
        raise ValueError("В папке базы ГИС нет таблицы %s (.parquet или .csv)" % name)
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["well"] = df["well"].astype(str).str.strip()
    return df


def load_tables(folder: str) -> Dict[str, pd.DataFrame]:
    if not folder or not os.path.isdir(folder):
        raise ValueError("Папка базы ГИС не найдена: %s" % folder)
    gis_export.read_meta(folder)      # формат и версия
    return {t: _read(folder, t) for t in TABLES}


def _key(well) -> str:
    """Номер скважины без «.0» и пробелов: в файле перфораций номера числа, в базе ГИС — текст."""
    s = str(well).strip()
    try:
        return str(int(float(s)))
    except ValueError:
        return s


def _num(v) -> Optional[float]:
    if pd.isna(v):
        return None
    n = float(v)
    return n if isfinite(n) else None


def _text(v) -> str:
    return "" if pd.isna(v) else str(v)


_MODEL_CACHE: Dict[tuple, tuple] = {}


def _model_perf_source(model_path: str, data_dir: str = ""):
    """Перфорации из .data модели и её сетка; кэш по размеру и дате файлов (чтение .data на большой модели не мгновенное)."""
    from tnav_results import perforations as tp
    from tnav_results.grid_cache import read_egrid_cached
    from . import results
    source = data_dir or model_path
    if results.is_data_path(source):
        files = [source] if os.path.isfile(source) else []
    else:
        files = tp.find_data_files(source)
    stamp = tuple((f, os.path.getmtime(f), os.path.getsize(f)) for f in files[:1])
    hit = _MODEL_CACHE.get((model_path, data_dir, stamp))
    if hit and (hit[1] is not None or not results.is_data_path(model_path)):
        return hit
    egrid = results.find_files(model_path).get("EGRID")
    res = hit[0] if hit else tp.read_perforations(source)
    grid = read_egrid_cached(egrid) if egrid else None
    _MODEL_CACHE.clear()
    _MODEL_CACHE[(model_path, data_dir, stamp)] = (res, grid)
    return res, grid


def model_perforations(model_path: str, wells: Sequence[str], day: str = "", data_dir: str = "") -> Dict[str, dict]:
    """Перфорации скважин из модели (COMPDAT и др.) на дату замера: {скв: {intervals: [{top, bottom, k1, k2, i, j, source}], notes}}.
    Отметки — а.о. по ячейкам сетки EGRID (верх ячейки K1 … низ ячейки K2). Скважины, которых нет в модели, в ответе отсутствуют."""
    import datetime as dt
    from tnav_results import perforations as tp
    res, grid = _model_perf_source(model_path, data_dir) if data_dir else _model_perf_source(model_path)
    when = None
    if day:
        try:
            when = dt.datetime.combine(dt.date.fromisoformat(day), dt.time(23, 59, 59))
        except ValueError:
            when = None
    names: Dict[str, str] = {}
    for e in res.events:
        names.setdefault(_key(e.well), e.well)
    out: Dict[str, dict] = {}
    for w in wells:
        name = names.get(_key(w))
        if name is None:
            continue
        rows = tp.add_depths(tp.perforations_at(res, when, wells=[name]), grid)
        notes = list(res.notes)
        ivs = []
        for r in rows:
            if r.top_ao is None:
                notes.append("Интервал %s не показан: задан по MD или вне сетки (%s)" % (name, r.source))
                continue
            ivs.append({"top": r.top_ao, "bottom": r.bottom_ao, "k1": r.k1, "k2": r.k2, "i": r.i, "j": r.j, "source": r.source})
        if grid is None:
            notes.append("В модели нет EGRID: отметки интервалов посчитать нельзя")
        out[_key(w)] = {"intervals": ivs, "notes": notes}
    return out


def model_perfs(models: Sequence[str], picks: Sequence[tuple]) -> dict:
    """Перфорации каждой модели по каждой паре (скважина, дата) — для сравнения моделей с разными интервалами.
    Ответ: {rows: [{model, well, date, intervals, notes}]}; ошибка чтения одной модели не мешает остальным (текст в notes)."""
    rows = []
    for m in models:
        for w, day in picks:
            try:
                got = model_perforations(m, [w], day).get(_key(w))
            except (ValueError, OSError, KeyError) as e:
                rows.append({"model": m, "well": w, "date": day, "intervals": [], "notes": ["не прочитано: %s" % e]})
                continue
            rows.append({"model": m, "well": w, "date": day, "intervals": (got or {}).get("intervals", []),
                         "notes": (got or {}).get("notes") or ["скважины нет в модели"]})
    return {"rows": rows}


def abs_depth(depth: Optional[float], altitude: Optional[float]) -> Optional[float]:
    return None if depth is None or altitude is None else altitude - depth


def perforations(path: str) -> Dict[str, dict]:
    """Перфорации и альтитуды по скважинам: {скв: {rows: {ao, md, plain}, altitude}}; значения как в файле."""
    rows, alts = read_perforations(path)
    out: Dict[str, dict] = {}
    for w in set(rows) | set(alts):
        out[_key(w)] = {"rows": rows.get(w) or {}, "altitude": alts.get(w)}
    return out


_SOURCE = {"ao": "а.о. взяты из файла как есть (столбцы верха и низа в а.о.)",
           "md": "в файле нет столбцов в а.о.: пересчитано из MD как альтитуда − MD (для наклонной скважины это приближение)",
           "ao_flip": "а.о. из файла были без знака минус, поставлен минус (глубина ниже моря отрицательна)",
           "plain_ao": "столбцы без подписи MD/а.о.: приняты за а.о. как есть",
           "plain_flip": "столбцы без подписи MD/а.о.: приняты за а.о., положительным поставлен минус (если это глубина от стола, выберите режим «MD»)",
           "plain_md": "столбцы без подписи MD/а.о.: по режиму «MD» положительные значения пересчитаны как альтитуда − глубина",
           "md_no_altitude": "есть только MD, а альтитуды нет: перфорацию не показываю, задайте альтитуду вручную",
           "plain_no_altitude": "положительные значения без подписи и без альтитуды: перфорацию не показываю, задайте альтитуду вручную"}


def observations(tables: Dict[str, pd.DataFrame], well: str) -> List[dict]:
    """Замеры скважины по датам: дата, сезон, статус, сколько пачек."""
    df = tables["gis_observations"]
    df = df[df["well"].map(_key) == _key(well)].sort_values("date")
    return [{"date": str(r.date.date()) if pd.notna(r.date) else "", "season": _text(r.season), "status": _text(r.status),
             "packs": int(_num(r.packs) or 0)} for r in df.itertuples(index=False)]


def season_key(season, date: str) -> str:
    """Сезон замера как в Атласе и Картах: «осень/весна + год»; месяцы вне сезонов — «без сезона»."""
    return "%s %s" % (season if isinstance(season, str) and season else "без сезона", date[:4])


def catalog(p: Project) -> dict:
    """Все скважины базы ГИС и их замеры (дата, сезон) — для выбора на планшете."""
    s = settings(p)
    if not s.get("folder"):
        raise ValueError("Не выбрана папка базы ГИС")
    obs = load_tables(s["folder"])["gis_observations"]
    rows = []
    for r in obs.sort_values(["date"]).itertuples(index=False):
        if pd.isna(r.date):
            continue
        d = str(r.date.date())
        rows.append({"well": _key(r.well), "date": d, "season": season_key(r.season, d),
                     "packs": int(_num(r.packs) or 0)})
    return {"wells": sorted({r["well"] for r in rows}, key=lambda w: (len(w), w)), "observations": rows}


def fact(tables: Dict[str, pd.DataFrame], well: str, date: str = "", alt_override: Optional[float] = None) -> dict:
    """Фактический замер скважины на дату (пусто — последний): интервалы с Кг и ГВК пачек в а.о."""
    k = _key(well)
    obs = observations(tables, k)
    dates = [o["date"] for o in obs if o["date"]]
    if not dates:
        return {"well": k, "date": "", "dates": [], "intervals": [], "packs": [], "altitude": None,
                "notes": ["Для скважины %s нет замеров ГИС" % k]}
    day = date if date in dates else dates[-1]
    notes = [] if (not date or date == day) else ["Замера на %s нет, показан замер на %s" % (date, day)]
    when = pd.Timestamp(day)
    packs = tables["gis_packs"]
    packs = packs[(packs["well"].map(_key) == k) & (packs["date"] == when)]
    ivs = tables["gis_intervals"]
    ivs = ivs[(ivs["well"].map(_key) == k) & (ivs["date"] == when)]
    alt_override = _num(alt_override)
    alt = alt_override
    if alt is None and len(packs):
        a = packs["altitude_m"].dropna()
        alt = _num(a.iloc[0]) if len(a) else None
    if alt is None:
        notes.append("Нет альтитуды: отметки замера не посчитать, укажите её вручную")
    intervals = []
    for r in ivs.itertuples(index=False):
        top, bot = abs_depth(_num(r.from_m), alt), abs_depth(_num(r.to_m), alt)
        if top is None or bot is None:
            continue
        intervals.append({"top": top, "bottom": bot, "kg": _num(r.kg), "kp": _num(r.kp),
                          "pack": _text(r.pack), "status": _text(r.status)})
    gvk = []
    for r in packs.itertuples(index=False):
        g = _num(r.gvk_abs_m)
        gvk.append({"pack": _text(r.pack), "gvk": g if alt_override is None else abs_depth(_num(r.gvk_depth_m), alt),
                    "label": _text(r.gvk_label),
                    "top": abs_depth(_num(r.top_m), alt), "bottom": abs_depth(_num(r.bottom_m), alt)})
    return {"well": k, "date": day, "dates": dates, "season": obs[dates.index(day)]["season"] if day in dates else "",
            "altitude": alt, "intervals": intervals, "packs": gvk, "notes": notes}


def view(p: Project, wells: Sequence[str], date: str = "", alts: Optional[Dict[str, float]] = None,
         picks: Optional[Sequence[tuple]] = None) -> dict:
    """Факт ГИС и перфорации выбранных скважин для планшета; alts — альтитуды, заданные вручную (скважина → м), главнее базы.
    picks — пары (скважина, дата): по строке на каждый выбранный замер (несколько дат одной скважины); иначе wells и date."""
    s = settings(p)
    if not s.get("folder"):
        raise ValueError("Не выбрана папка базы ГИС")
    tables = load_tables(s["folder"])
    perf = perforations(s["perf_file"]) if s.get("perf_file") else {}
    notes: List[str] = []
    pm = s.get("perf_model") or ""
    base_dir = ""
    if pm == "-":                       # инженер явно отказался от моделей: только файл
        pm = ""
    elif not pm:                        # по умолчанию — базовая модель проекта Атласа (раздел «Импорт»)
        try:
            from . import atlas_data
            pm, base_dir = atlas_data.base_model_info()
        except (OSError, ValueError, KeyError, ImportError):
            pm = ""
        if pm and not os.path.exists(pm):
            notes.append("Базовая модель проекта Атласа не найдена на диске: %s" % pm)
            pm = ""
    data_dir = (s.get("perf_data_dir") or base_dir) if pm else ""      # папка с .data: заданная вручную, иначе из проекта Атласа
    if pm:
        notes.append("Перфорации берутся из модели %s (входной файл .data); для скважин, которых там нет, — из файла" % os.path.basename(pm))
    elif not s.get("perf_file"):
        notes.append("Файл перфораций не выбран: перфорации на планшете не показаны")
    rows = []
    for w, day in (list(picks) if picks else [(w, date) for w in wells]):
        mine = (alts or {}).get(_key(w))
        f = fact(tables, w, day, mine)
        pf = perf.get(_key(w))
        if mine is None and pf and pf.get("altitude") is not None and f["altitude"] is None:
            f = fact(tables, w, day, pf["altitude"])
        f["perforation"] = None
        mp = model_perforations(pm, [w], f.get("date") or day, data_dir).get(_key(w)) if pm else None
        if mp is not None and mp["intervals"]:
            iv = mp["intervals"]
            f["perforation"] = {"top": max(x["top"] for x in iv), "bottom": min(x["bottom"] for x in iv), "intervals": iv, "source": "model"}
            f["notes"].append("Перфорация: из модели %s на %s, интервалов %d (%s)" % (os.path.basename(pm), f.get("date") or "конец расчёта", len(iv), iv[0]["source"]))
            f["notes"].extend(mp["notes"])
        elif pm and mp is not None:
            f["notes"].append("Перфорация: в модели %s у скважины нет открытых интервалов на %s, взято из файла" % (os.path.basename(pm), f.get("date") or "конец расчёта"))
        if f["perforation"] is None and pf and pf["rows"]:
            pair, src = perforation_abs(pf["rows"], f["altitude"], s.get("perf_mode", ""))
            if pair is not None:
                f["perforation"] = {"top": pair[0], "bottom": pair[1]}
            f["notes"].append("Перфорация: " + _SOURCE[src])
        if mine is not None:
            f["notes"].append("Альтитуда задана вручную: %s м" % mine)
        rows.append(f)
    return {"rows": rows, "notes": notes}


def _profile_job(job):
    """Профили скважин на одну дату среза (для процессов): {скважина: ячейки колонны}."""
    import datetime as dt
    from . import results
    model_path, day, wells, thr, *rest = job
    criterion = rest[0] if rest else None
    rows, info = results.well_profile(model_path, dt.datetime.combine(dt.date.fromisoformat(day), dt.time()), wells, thr, criterion)
    return {r["well"]: r["cells"] for r in rows}, info["step_date"]


def compare_view(p: Project, model_path: str, wells: Sequence[str], thr: float = 0.01, slices: Optional[Dict[str, str]] = None,
                 excluded: Sequence[str] = (), alts: Optional[Dict[str, float]] = None, criterion=None, share: bool = True,
                 fit=None, filters: Optional[Dict[str, Sequence[str]]] = None) -> dict:
    """Сравнение факта ГИС с моделью по всем замерам выбранных скважин (пусто — все скважины базы ГИС)."""
    import datetime as dt
    from . import gwc_compare, results, sources

    st = settings(p)
    if not st.get("folder"):
        raise ValueError("Не выбрана папка базы ГИС")
    tables = load_tables(st["folder"])
    names = list(wells) or sorted(set(tables["gis_observations"]["well"].map(_key)))
    filters = {k: set(values) for k, values in (filters or {}).items() if values}
    groups = {w: p.well_group.get(w, "") for w in names}
    tags = {"well": lambda w, o: w, "group": lambda w, o: groups[w] or "Без группы",
            "year": lambda w, o: o["date"][:4], "season": lambda w, o: o["season"] or "Без сезона"}
    facts = []
    for w in names:
        for o in observations(tables, w):
            if not o["date"] or any(get(w, o) not in filters[k] for k, get in tags.items() if k in filters):
                continue
            f = fact(tables, w, o["date"], (alts or {}).get(_key(w)))
            if "pack" in filters:
                f["packs"] = [pack for pack in f["packs"] if (pack["pack"] or "Без пачки") in filters["pack"]]
            facts.append(f)
    daily = sources.load_daily_total(p)
    notes: List[str] = []
    if not len(daily):
        notes.append("Эталонный суточный объём не задан: срез модели взят на дату замера")

    step_dates: Dict[dt.date, str] = {}

    def profiles(day, ws):
        rows, step_dates[day] = _profile_job((model_path, day.isoformat(), ws, thr, criterion))
        return rows

    def profiles_many(by_date):
        from pxg_core.parallel import map_jobs
        days = list(by_date)
        try:
            mb = os.path.getsize(results.find_files(model_path)["EGRID"]) / 1048576.0 * 6.5 + 150.0
        except (OSError, KeyError):
            mb = 500.0
        # срезы независимы: каждая дата считается в своём процессе (сетка из дискового кэша), порядок и результат те же
        got = map_jobs(_profile_job, [(model_path, d.isoformat(), list(by_date[d]), thr, criterion) for d in days], mb)
        step_dates.update((day, step) for day, (_, step) in zip(days, got))
        return dict(zip(days, (rows for rows, _ in got)))

    out = gwc_compare.compare(facts, daily, profiles, thr, slices, excluded, groups, profiles_many, step_dates, fit)
    out["notes"] = notes
    if share and fit is None:
        try:                                # «Карты» читают последнее сравнение; нет прав на запись — не помеха расчёту
            from tnav_results import gwc_share
            gwc_share.save(os.path.basename(model_path), thr, out["rows"], not list(wells), criterion)
        except OSError:
            pass
    return out


def compare_combos(p: Project, combos: Sequence[tuple], wells: Sequence[str], slices: Optional[Dict[str, str]] = None,
                   excluded: Sequence[str] = (), alts: Optional[Dict[str, float]] = None) -> dict:
    """Сравнение по сочетаниям «модель × критерий»: combos — [(путь модели, Criterion)].

    Строки всех сочетаний в одном списке; у каждой есть series (модель · критерий), ключ начинается с номера сочетания.
    Файл для «Карт» пишется только при одном сочетании: тогда это и есть сравнение, которое видно на картах.
    """
    from tnav_results import gwc_criterion as gc
    rows, skipped, notes, series = [], {}, [], []
    for n, (model_path, crit) in enumerate(combos):
        thr = crit.value if crit.logic == "sg" else crit.fallback
        name = "%s · %s" % (os.path.splitext(os.path.basename(model_path))[0], gc.label(crit))
        res = compare_view(p, model_path, wells, thr, slices, excluded, alts, crit, share=len(combos) == 1)
        for r in res["rows"]:
            rows.append({**r, "series": name, "key": "%d|%s" % (n, r["key"])})
        for k, v in res["skipped"].items():
            skipped[k] = skipped.get(k, 0) + v
        notes += res["notes"]
        series.append({"key": n, "name": name, "model": os.path.basename(model_path), "path": model_path, "criterion": gc.to_dict(crit), "formula": gc.formula(crit)})
    return {"rows": rows, "skipped": skipped, "notes": notes, "series": series}
