"""ГИС и ГВК на карте: показатели пачек из «Базы ГИС» в проекте Газового Атласа (таблицы `gis_packs`, `gis_intervals`).

Сезон замера — «осень 2022» (после закачки) или «весна 2023» (после отбора): сезон и год берутся из таблиц базы ГИС. Если
в сезоне у скважины несколько замеров, по умолчанию берётся последний; инженер может закрепить другой замер скважины
(`pins`: скважина → дата). Исключённые в Атласе пачки и интервалы — пропуск. Карта получает числа по скважинам, как и любой
параметр Атласа; пустой результат — заметка, а не ошибка.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .atlas_source import AtlasData, KEYS, point_ids

METRICS = {"gvk_abs_m": "ГВК, м а.о.", "h_eff_m": "hг эф, м", "kg_avg": "Кг ср.взв", "hikg": "Σ hi·Кг, м", "floor_m": "Этаж, м"}


def _well(v) -> Optional[int]:
    try:
        return int(float(str(v).strip()))
    except ValueError:
        return None


def _frame(atlas: AtlasData, name: str) -> Optional[pd.DataFrame]:
    df = atlas.frame(name)
    if df is None or df.empty or not {"well", "date"} <= set(df.columns):
        return None
    df = df.copy()
    if atlas.excluded and name in KEYS:
        df = df[~point_ids(df, name).isin(atlas.excluded)]
    df["_w"] = df["well"].map(_well)
    df["_d"] = pd.to_datetime(df["date"], errors="coerce").dt.normalize()
    return df[df["_w"].notna() & df["_d"].notna()].astype({"_w": int})


def _season_key(season: str, date: pd.Timestamp) -> str:
    return "%s %d" % (season or "без сезона", date.year)


def _packs(atlas: AtlasData) -> Optional[pd.DataFrame]:
    """Пачки по замерам с номером скважины, датой, ключом сезона и Σ hi·Кг из интервалов."""
    df = _frame(atlas, "gis_packs")
    if df is None:
        return None
    df["_s"] = [_season_key(str(s).strip() if pd.notna(s) else "", d) for s, d in zip(df.get("season", [""] * len(df)), df["_d"])]
    iv = _frame(atlas, "gis_intervals")
    df["hikg"] = np.nan
    if iv is not None and {"pack", "hi_m", "kg"} <= set(iv.columns):
        iv["_x"] = pd.to_numeric(iv["hi_m"], errors="coerce") * pd.to_numeric(iv["kg"], errors="coerce")
        if "h_eff_m" in iv:                                              # как в модуле «ГИС» Атласа: интервал с hэф = 0 (заглинизирован, Кг «<20» и т.п.) в сумму не входит
            iv["_x"] = iv["_x"].where(pd.to_numeric(iv["h_eff_m"], errors="coerce") != 0)
        s = iv.dropna(subset=["_x"]).groupby(["_w", "_d", "pack"])["_x"].sum()
        df["hikg"] = [s.get((w, d, p), np.nan) for w, d, p in zip(df["_w"], df["_d"], df["pack"])]
    df["pack"] = df["pack"].astype("string").str.strip()
    for c in METRICS:
        df[c] = pd.to_numeric(df[c], errors="coerce") if c in df else np.nan
    # В части отчётов есть только глубина от устья. Не приравниваем её к а.о.
    df["_derived_gwc"] = df.gvk_abs_m.isna()
    if "gvk_depth_m" in df and df.gvk_abs_m.isna().any():
        depth = pd.to_numeric(df.gvk_depth_m, errors="coerce")
        alt = pd.to_numeric(df.get("altitude_m", pd.Series(np.nan, index=df.index)), errors="coerce")
        geo = atlas.frame("well_geo")
        if geo is not None and {"well", "altitude"} <= set(geo):
            by_well = pd.to_numeric(geo.altitude, errors="coerce").groupby(geo.well.map(_well)).last()
            alt = df._w.map(by_well).fillna(alt)
        df["gvk_abs_m"] = df.gvk_abs_m.fillna(alt - depth.where(depth > 0))
    df["gvk_abs_m"] = df.gvk_abs_m.where(np.isfinite(df.gvk_abs_m))
    return df


def catalog(atlas: AtlasData) -> dict:
    """Что есть в базе ГИС проекта: пачки, сезоны замеров (по времени), показатели."""
    df = _packs(atlas)
    if df is None:
        return {"packs": [], "seasons": [], "metrics": [], "note": "В проекте Атласа нет базы ГИС: загрузите её в Атласе (модуль «ГИС»)."}
    seasons = []
    for key, part in df.groupby("_s"):
        seasons.append({"key": key, "wells": int(part["_w"].nunique()), "first": str(part["_d"].min().date())})
    seasons.sort(key=lambda s: s["first"])
    packs = [str(p) for p in df["pack"].dropna().unique() if str(p)]
    counts = df.dropna(subset=["gvk_abs_m"]).groupby(["_s", "pack"])["_w"].nunique()
    return {"packs": packs, "contacts": [{"season": k, "pack": str(p), "count": int(n)} for (k, p), n in counts.items()], "seasons": [{k: v for k, v in s.items() if k != "first"} for s in seasons],
            "metrics": [{"key": k, "label": v} for k, v in METRICS.items()], "note": ""}


def _pick(part: pd.DataFrame, pins: Dict[int, str]) -> pd.DataFrame:
    """По одному замеру на скважину: закреплённый инженером, иначе последний в сезоне."""
    part = part.sort_values("_d", kind="stable")
    last = part.groupby("_w", as_index=False).tail(1)
    if not pins:
        return last
    rows = []
    for w, g in part.groupby("_w"):
        day = pd.to_datetime(pins.get(int(w), ""), errors="coerce")
        hit = g[g["_d"] == day] if day == day else g.iloc[0:0]
        rows.append(hit.iloc[-1:] if len(hit) else g.iloc[-1:])
    return pd.concat(rows) if rows else last


def values(atlas: AtlasData, pack: str, metric: str, season: str, against: str = "", pins: Optional[Dict[int, str]] = None, as_of: str = "") -> dict:
    """Показатель пачки по скважинам в сезоне; с `against` — изменение (сезон минус сезон `against`).

    Ответ: values {скважина: число}, dates {скважина: дата выбранного замера}, options {скважина: все даты замеров сезона}.
    """
    if metric not in METRICS:
        raise ValueError("Нет такого показателя ГИС: %s" % metric)
    df = _packs(atlas)
    if df is None:
        return {"values": {}, "dates": {}, "options": {}, "title": METRICS[metric], "warnings": ["В проекте Атласа нет базы ГИС."]}
    pins = pins or {}
    cutoff = pd.Timestamp(as_of) if as_of else None
    if cutoff is not None and (pd.isna(cutoff) or cutoff.tz is not None):
        raise ValueError("Укажите дату отбивок в формате ГГГГ-ММ-ДД.")
    df = df[(df["pack"] == pack.strip()) & df[metric].notna()]
    warn: List[str] = []
    derived: List[str] = []

    def season_values(key: str) -> Tuple[Dict[int, float], Dict[int, str], Dict[int, List[str]]]:
        part = df[df["_s"] == key]
        if cutoff is not None and key == season:
            part = part[part["_d"] <= cutoff.normalize()]
        got = _pick(part, pins) if len(part) else part
        if metric == "gvk_abs_m" and not got.empty:
            counts = part.groupby(["_w", "_d"])[metric].nunique()
            conflict = [counts.get((w, d), 0) > 1 for w, d in zip(got["_w"], got["_d"])]
            if any(conflict):
                wells = ', '.join(got.loc[conflict, "_w"].astype(str))
                warn.append(f"{key}: противоречивые отбивки одной даты, исключены скважины {wells}.")
                got = got.loc[~np.asarray(conflict)]
            if key == season:
                derived.extend(got.loc[got["_derived_gwc"], "_w"].astype(str))
        opts = {int(w): sorted({str(d.date()) for d in g["_d"]}) for w, g in part.groupby("_w")}
        return ({int(w): float(v) for w, v in zip(got["_w"], got[metric])},
                {int(w): str(d.date()) for w, d in zip(got["_w"], got["_d"])}, opts)

    now, dates, opts = season_values(season)
    title = "%s · %s · %s" % (METRICS[metric], pack, season)
    if as_of:
        title += " · по " + as_of
    if against:
        before, bdates, _ = season_values(against)
        out = {w: round(v - before[w], 4) for w, v in now.items() if w in before}
        title = "Δ %s · %s · %s − %s" % (METRICS[metric], pack, season, against)
        dates = {w: "%s → %s" % (bdates[w], dates[w]) for w in out}
        now = out
        if not now:
            warn.append("В сезонах «%s» и «%s» нет общих скважин с замером пачки «%s»." % (season, against, pack))
    elif not now:
        warn.append("В сезоне «%s» нет замеров пачки «%s» с показателем «%s»." % (season, pack, METRICS[metric]))
    return {"values": {str(w): v for w, v in now.items()}, "dates": {str(w): d for w, d in dates.items()},
            "options": {str(w): o for w, o in opts.items() if len(o) > 1}, "title": title, "warnings": warn, "derived": derived}


SOURCES = {"fact": "Факт ГИС", "model": "Модель (ГДМ)", "delta": "Модель − факт"}


def model_values(shared: Optional[dict], pack: str, season: str) -> dict:
    """ГВК модели и отклонение «модель − факт» по скважинам: строки последнего сравнения ГДМ (общий файл `gwc_compare.json`).

    Берутся строки со статусом «ok» и не исключённые инженером в ГДМ; в сезоне у скважины — последний замер.
    Ответ: model {скважина: ГВК модели}, delta {скважина: модель − факт}, dates {скважина: «замер → срез модели»}.
    """
    if not shared:
        return {"model": {}, "delta": {}, "dates": {}, "info": "", "warnings": ["Сравнения из ГДМ ещё нет: откройте «Планшет ГВК» в ГДМ и выберите модель."]}
    rows = [r for r in shared["rows"] if r.get("pack") == pack and r.get("status") == "ok" and not r.get("excluded")
            and r.get("model") is not None and r.get("fact") is not None and r.get("date")]
    best: Dict[int, dict] = {}
    for r in sorted(rows, key=lambda r: r["date"]):
        day = pd.Timestamp(r["date"])
        w = _well(r["well"])
        if w is not None and _season_key(str(r.get("season") or ""), day) == season:
            best[w] = r
    info = "Модель %s, порог Sg %s, сравнение от %s%s." % (shared.get("model", ""), shared.get("thr", ""), str(shared.get("saved", ""))[:16].replace("T", " "),
                                                         "" if shared.get("wells_all", True) else " (только выбранные скважины)")
    warn = [] if best else ["В последнем сравнении ГДМ нет пар «модель — факт» для пачки «%s» в сезоне «%s»." % (pack, season)]
    return {"model": {str(w): round(float(r["model"]), 2) for w, r in best.items()},
            "delta": {str(w): round(float(r["model"]) - float(r["fact"]), 2) for w, r in best.items()},
            "dates": {str(w): "замер %s → срез модели %s" % (r["date"], r.get("slice") or "") for w, r in best.items()},
            "info": info, "warnings": warn}


def pressure_rows(atlas: AtlasData) -> pd.DataFrame:
    """Рпл приведённое из «Пересчёта давлений», не устьевое и не на кровлю перфорации."""
    df = _frame(atlas, "response")
    if df is None or "pressure" not in df or "horizon" not in df:
        return pd.DataFrame(columns=["_w", "_d", "horizon", "pressure"])
    if atlas.excluded:
        df = df[~(point_ids(df, "response") + ":pressure").isin(atlas.excluded)].copy()
    df["pressure"] = pd.to_numeric(df["pressure"], errors="coerce")
    df["horizon"] = df["horizon"].fillna("").astype(str).str.strip()
    return df[df.pressure.gt(0) & np.isfinite(df.pressure) & df.horizon.ne("")]


def pressure_catalog(df: pd.DataFrame) -> list:
    return [{"name": h, "dates": [str(pd.Timestamp(d).date()) for d in sorted(part._d.unique())]}
            for h, part in df.groupby("horizon")]


def isobars(df: pd.DataFrame, horizon: str, day: str, window: int) -> dict:
    """Один ближайший замер на скважину. При равном расстоянии предпочтение более раннему."""
    target = pd.Timestamp(day)
    if pd.isna(target) or target.tz is not None or not 0 <= window <= 31:
        raise ValueError("Укажите дату и допуск от 0 до 31 суток.")
    part = df[df.horizon.eq(horizon)].copy()
    part["distance"] = (pd.to_datetime(part._d) - target.normalize()).abs().dt.days
    part = part[part.distance <= window].sort_values(["distance", "_d"]).drop_duplicates("_w")
    return {"values": dict(zip(part._w.astype(str), part.pressure)),
            "dates": {str(w): str(d.date()) for w, d in zip(part._w, part._d)}, "options": {},
            "title": f"Рпл · −670 м а.о. · кгс/см² · {horizon} · {day} ± {window} сут.",
            "warnings": [] if len(part) else ["Нет приведённых давлений за выбранный период."]}
