"""Адаптация модели по ГДИ (вкладка «Адаптация по ГДИ»): чтение БД ГДИ, отбор исследований, комплект для тНавигатора.

Настройки лежат в `Project.adapt` (adapt.json): db (путь), sheet, cols, settings (gdi_adapt.selection.Settings),
config (поля gdi_adapt.config.Config), overrides ({скважина БД: True/False}), study_overrides ({скважина|дата: True/False - ручное решение по исследованию}), scenario (чьи результаты задают скважины модели).
"""
from __future__ import annotations

import os
from math import isfinite
from dataclasses import asdict, fields
from typing import Dict, List, Optional, Tuple

import pandas as pd

from . import atlas_data
from .gdi_adapt import date_fix, kit, runs, selection, verify
from .gdi_adapt.config import Config
from .project import Project

_cache: Dict[tuple, Tuple[list, list]] = {}
_SETTINGS = {f.name for f in fields(selection.Settings)}
_CONFIG_KEYS = {f.name for f in fields(Config)} - {"gdi_file", "pvt_file", "wbp_units", "bhp_units", "q_units", "from_date", "wells", "output_dir", "date_format", "model_index"}


def defaults() -> dict:
    d = asdict(Config())
    d = {k: v for k, v in d.items() if k in _CONFIG_KEYS}
    return {"config": d, "settings": asdict(selection.Settings()), "p_units": list(selection.P_UNITS), "q_units": list(selection.Q_UNITS)}


def view(p: Project) -> dict:
    a = p.adapt or {}
    return dict(defaults(), db=a.get("db", ""), sheet=a.get("sheet", ""), cols=a.get("cols") or {}, saved_settings=a.get("settings") or {},
                saved_config=a.get("config") or {}, kit=a.get("kit", ""), overrides=a.get("overrides") or {}, study_overrides=a.get("study_overrides") or {}, scenario=a.get("scenario", ""),
                scenarios=[dict(name=n, path=p.results.get(n, "")) for n in p.scenarios])


def _merge_settings(raw: Optional[dict]) -> selection.Settings:
    clean = {k: v for k, v in (raw or {}).items() if k in _SETTINGS and v not in (None, "")}
    if "max_age_years" in clean:
        clean["max_age_years"] = float(clean["max_age_years"])
    if "date_fix" in clean:
        clean["date_fix"] = bool(clean["date_fix"])
    if "date_fix_ref" in clean:
        clean["date_fix_ref"] = str(clean["date_fix_ref"]).strip().strip('"')
    if "date_keep" in clean:
        clean["date_keep"] = [str(x) for x in (clean["date_keep"] or [])]
    if 'mode_threshold' in clean:
        clean['mode_threshold'] = float(clean['mode_threshold'])
    if 'mode_overrides' in clean:
        if not isinstance(clean['mode_overrides'], dict):
            raise ValueError('Неверный список ручных решений по режимам.')
        clean['mode_overrides'] = {str(k): str(v) for k, v in clean['mode_overrides'].items() if str(v).strip()}
    st = selection.Settings(**clean)
    st.validate()
    return st


def _config(raw: Optional[dict]) -> Config:
    clean = {k: v for k, v in (raw or {}).items() if k in _CONFIG_KEYS}
    return Config.load(None, **clean)


def read_columns(path: str, sheet: str = "") -> dict:
    """Столбцы БД ГДИ и найденные роли (well, date, wbp, bhp, q)."""
    if not os.path.isfile(path):
        raise ValueError("Не нашёл файл «%s». Проверьте путь или нажмите «Выбрать файл»." % path)
    df = selection.read_db(path, sheet)
    cols = [str(c) for c in df.columns if not str(c).startswith("Unnamed")]
    return {"columns": cols, "detected": selection.detect_columns(cols), "rows": int(len(df))}


def _studies(path: str, sheet: str, cols: dict, st: selection.Settings):
    key = (os.path.abspath(path), os.path.getmtime(path), sheet, tuple(sorted(cols.items())), st.p_units, st.q_units, st.ab_q_units, st.from_date)
    if key not in _cache:
        if len(_cache) > 4:
            _cache.pop(next(iter(_cache)))
        _cache[key] = selection.build_studies(selection.read_db(path, sheet), cols, st)
    return _cache[key]


def model_wells_for(p: Project, scenario: str) -> Tuple[Optional[List[str]], str]:
    """Скважины модели: из результатов сценария (SMSPEC); если не привязаны - скважины проекта; иначе None."""
    path = (p.results or {}).get(scenario or "", "")
    if path:
        return selection.model_wells(path), "результаты сценария «%s»" % scenario
    if p.wells:
        return list(p.wells), "скважины проекта"
    return None, ""


_wbp_cache: Dict[tuple, dict] = {}


def model_pressure(path: str, wells: List[str]) -> Dict[str, list]:
    """Давление в ячейке скважины (WBP, бар) по времени из результатов исходной модели; {скважина: [(дата, бар)]}."""
    from . import results
    f = results.find_files(path)
    key = (os.path.abspath(path), os.path.getmtime(f["UNSMRY"]) if f.get("UNSMRY") else 0)
    if key not in _wbp_cache:
        if len(_wbp_cache) > 1:
            _wbp_cache.pop(next(iter(_wbp_cache)))
        _wbp_cache[key] = results.series(results.load_summary(path), "WBP")
    return {w: _wbp_cache[key][w] for w in wells if w in _wbp_cache[key]}


def fix_dates(p: Project, scenario: str, studies: list, st: selection.Settings, notes: List[str]):
    """Подбор даты ГДИ по давлению (gdi_adapt/date_fix): ряд WBP модели (если у сценария есть результаты) и среднее давление объекта
    из Атласа. Достаточно любого из двух; нет ни одного — дата не меняется, причина записывается в примечания."""
    if not st.date_fix:
        return studies, [], notes
    saved = p.histmodel or {}
    obj: list = []
    try:
        if str(st.date_fix_ref or "").strip():           # файл, заданный инженером, главнее проекта Атласа
            obj = atlas_data.object_pressure_file(st.date_fix_ref)
        else:
            obj = atlas_data.object_pressure(str(saved.get("atlas_storage") or ""), str(saved.get("atlas_project") or ""))
            if not obj:
                notes = notes + ["В проекте Атласа нет среднего давления по объекту: укажите файл давления объекта в настройках подбора даты"]
    except (OSError, ValueError, KeyError, ImportError) as e:
        notes = notes + ["Давление объекта не прочитано (%s)" % e]
    models: Dict[str, list] = {}
    res_path = (p.results or {}).get(scenario, "")
    if res_path:
        try:
            models = model_pressure(res_path, sorted({g.wname for g in studies}))
        except (ValueError, OSError, KeyError) as e:
            notes = notes + ["Давление модели из результатов не прочитано (%s)" % e]
    if not models and not obj:
        return studies, [], notes + ["Подбор даты ГДИ по давлению не выполнен: нет ни результатов модели, ни давления объекта из Атласа."]
    studies, fixes = date_fix.apply(studies, models, obj or None, window_days=int(st.date_fix_window), tol_bar=float(st.date_fix_tol),
                                    keep=st.date_keep)
    return studies, fixes, notes


def _study_overrides(raw) -> Dict[str, bool]:
    """Ручные решения по исследованиям; пустое значение (null) - вернуть решение программе."""
    return {str(k): bool(v) for k, v in (raw or {}).items() if v is not None}


def run_selection(p: Project, body: dict) -> Tuple[selection.Selection, dict, Config, selection.Settings]:
    path = str(body.get("db") or "").strip().strip('"')
    if not os.path.isfile(path):
        raise ValueError("Не нашёл БД ГДИ «%s». Укажите файл базы ГДИ из «Работы с исходными данными»." % path)
    cols = {k: v for k, v in (body.get("cols") or {}).items() if v}
    if len(cols) < 5:       # недостающее подставляется автоопределением, выбранное вручную не трогаем
        cols = dict(selection.detect_columns(selection.read_db(path, body.get("sheet") or "").columns), **cols)
    st = _merge_settings(body.get("settings"))
    cfg = _config(body.get("config"))
    studies, notes = _studies(path, str(body.get("sheet") or ""), cols, st)
    model, src = model_wells_for(p, str(body.get("scenario") or ""))
    studies, fixes, notes = fix_dates(p, str(body.get("scenario") or ""), studies, st, notes)
    overrides = {str(k): bool(v) for k, v in (body.get("overrides") or {}).items()}
    study_overrides = _study_overrides(body.get("study_overrides"))
    sel = selection.select(studies, cfg, st, model=model, resolve=p.resolve if p.wells else None, overrides=overrides,
                           study_overrides=study_overrides)
    sel.date_fixes = fixes
    sel.notes = notes + ([("Скважины модели взяты из: %s" % src)] if src else ["Скважины модели неизвестны: привяжите результаты расчёта к сценарию — тогда отбор сверится с моделью."])
    return sel, cols, cfg, st


def selection_view(sel: selection.Selection, all_dates: bool = False) -> dict:
    rows = [r.to_dict() for r in sel.rows]
    inc = [r for r in sel.rows if r.include]
    counts = dict(wells_db=len(rows), included=len(inc), no_model=sum(1 for r in sel.rows if r.note == "нет в модели"),
                  all_bad=sum(1 for r in sel.rows if r.note.startswith("все ГДИ забракованы")),
                  old=sum(1 for r in sel.rows if "старше" in r.note), model_only=len(sel.model_only), manual=sel.manual)
    chosen = {(model, gdi.date) for model, gdi in selection.chosen_for_kit(sel, all_dates)}
    included_wells = {row.well for row in inc}
    studies = [dict(x.to_dict(), selected=x.use and x.well in included_wells and (x.model, x.date) in chosen)
               for x in sel.studies]
    counts["studies_total"] = len(studies)
    counts["studies_included"] = sum(x["selected"] for x in studies)
    fx = [dict(well=f.wname, date=f.date.strftime("%Y-%m-%d"), status=f.status, new_date=f.new_date.strftime("%Y-%m-%d") if f.new_date else "",
               shift_days=f.shift_days, p_gdi=round(float(f.p_gdi), 2) if isfinite(f.p_gdi) else None,
               p_model=round(float(f.p_model), 2) if isfinite(f.p_model) else None, reason=f.reason)
          for f in sel.date_fixes if f.status in ("fixed", "ambiguous", "none")]
    counts["date_fixed"] = sum(1 for f in sel.date_fixes if f.status == "fixed")
    return {"rows": rows, "counts": counts, "model_only": sel.model_only, "notes": sel.notes, "studies": studies, "date_fixes": fx}


def save_state(p: Project, folder: str, body: dict, cols: dict) -> None:
    a = dict(p.adapt or {})        # блоки запуска (tnav: exe, модель, рабочая папка) и прочее сохраняются
    a.update({"db": str(body.get("db") or "").strip().strip('"'), "sheet": str(body.get("sheet") or ""), "cols": cols,
              "settings": body.get("settings") or {}, "config": body.get("config") or {},
              "overrides": body.get("overrides") or {}, "study_overrides": _study_overrides(body.get("study_overrides")),
              "scenario": str(body.get("scenario") or ""), "kit": a.get("kit", "")})
    p.adapt = a
    p.save(folder)


def write_kit(p: Project, body: dict, sel: selection.Selection, cfg: Config) -> dict:
    out = str(body.get("out") or "").strip().strip('"')
    conf = {k: v for k, v in (body.get("config") or {}).items() if k in _CONFIG_KEYS}
    from .gdi_adapt.model_phases import deck_path

    results_path = (p.results or {}).get(str(body.get("scenario") or ""), "")
    explicit = conf.get("phase_model_file") or conf.get("data_file")
    if not explicit and not results_path:
        from .results import is_data_path

        decks = {path for path in p.models.get("selected", []) if is_data_path(path) and os.path.isfile(path)}
        if len(decks) == 1:
            results_path = next(iter(decks))
    anchor = explicit or results_path
    if anchor:
        conf["phase_model_file"] = deck_path(str(anchor).strip().strip('"'))
    if results_path and not explicit:
        conf["phase_results_path"] = results_path
    if not out:
        from .adapt_loop import model_schedule_folder

        model = conf.get("phase_model_file")
        if not model or not os.path.isfile(model):
            raise ValueError("Выберите существующий .data модели для создания комплекта.")
        out = os.path.join(model_schedule_folder(model), "gdi_kit")
    chosen = selection.chosen_for_kit(sel, bool(conf.get("all_dates")))
    res = kit.write_kit(out, chosen, conf, str(body.get("pvt") or ""))
    p.adapt["kit"] = out
    return res


def kit_code(kit_dir: str) -> dict:
    """Код комплекта заново с актуальным путём (комплект могли перенести)."""
    code = kit.code_text(kit_dir)
    with open(os.path.join(kit_dir, "code.py"), "w", encoding="utf-8") as f:
        f.write(code)
    return {"code": code, "path": os.path.abspath(os.path.join(kit_dir, "code.py"))}


_ROLE_TITLES = {"well": "скважина", "date": "дата", "wbp": "пластовое давление", "bhp": "забойное давление", "q": "дебит"}


def check_columns(path: str, sheet: str, cols: dict) -> dict:
    """Проверка сопоставления столбцов БД ГДИ: что прочитано в каждой роли и сколько значений разобралось."""
    if not os.path.isfile(path):
        raise ValueError("Не нашёл файл «%s»." % path)
    df = selection.read_db(path, sheet)
    roles, problems, identity = [], [], {}
    for role, title in _ROLE_TITLES.items():
        col = str((cols or {}).get(role) or "")
        item = dict(role=role, title=title, col=col, total=0, valid=0, examples=[])
        if not col:
            problems.append("Не выбран столбец: %s." % title)
        elif col not in {str(c) for c in df.columns}:
            problems.append("Столбца «%s» (%s) нет в файле." % (col, title))
        else:
            s = df[[c for c in df.columns if str(c) == col][0]]
            if isinstance(s, pd.DataFrame):
                s = s.iloc[:, 0]
            item["total"] = int(s.notna().sum())
            parsed = selection._dates(s) if role == "date" else (s if role == "well" else selection._numbers(s))
            if role in ("well", "date"):
                identity[role] = parsed
            item["valid"] = int(parsed.notna().sum())
            item["examples"] = [str(x) for x in s.dropna().head(3)]
            if item["valid"] == 0:
                problems.append("В столбце «%s» (%s) не нашлось ни одного подходящего значения." % (col, title))
            elif item["valid"] < item["total"]:
                problems.append("В столбце «%s» (%s) разобралось %d из %d значений." % (col, title, item["valid"], item["total"]))
        roles.append(item)
    ok = not any(r["valid"] == 0 for r in roles)
    inventory = []
    if set(identity) == {"well", "date"}:
        pairs = pd.DataFrame(identity).dropna()
        pairs["well"] = pairs["well"].map(selection.clean_name)
        pairs["date"] = pairs["date"].map(lambda value: value.date())
        counts = pairs[pairs["well"] != ""].groupby("well")["date"].nunique()
        inventory = [{"well": well, "studies": int(count)} for well, count in counts.items()]
    return {"ok": ok, "roles": roles, "problems": problems, "rows": int(len(df)), "inventory": inventory}


FILES = {"inc": "wpimult_wdfac.inc", "xlsx": "report.xlsx", "csv": "results.csv", "connections": "model_connections.csv"}


def recompute(p: Project, body: dict) -> dict:
    conf = {k: v for k, v in (body.get("config") or {}).items() if k in _CONFIG_KEYS}
    v = runs.recompute(str(body.get("kit") or "").strip().strip('"'), str(body.get("snapshots") or ""), conf, p.well_group, source=str(body.get("source") or "snapshots"))
    p.adapt["kit"] = str(body.get("kit") or "").strip().strip('"')
    return v


def run_file(run_dir: str, kind: str) -> str:
    name = FILES.get(kind)
    path = os.path.join(run_dir, name) if name else ""
    if not name or not os.path.isfile(path):
        raise ValueError("В «%s» нет файла %s." % (run_dir, name or kind))
    return path


def verification(p: Project, folder: str, body: dict) -> dict:
    """Подтверждение по каждому исследованию ГДИ (gdi_adapt/verify): прогнано ли на модели и настроилась ли скважина.
    Исследования выбора, не попавшие в очередь (отбракованы, нет в модели), показываются с причиной."""
    from . import adapt_loop
    work = str(body.get("workdir") or "").strip().strip('"') or adapt_loop.defaults(p, folder)["workdir"]
    if not os.path.isdir(work):
        raise ValueError("Рабочая папка адаптации «%s» не найдена: прогонов ещё не было." % work)
    sel, _cols, _cfg, _st = run_selection(p, body)
    date_orig = {"%s@%s" % (f.wname, f.new_date.strftime("%Y-%m-%d")): f.date.strftime("%Y-%m-%d") for f in sel.date_fixes if f.status == "fixed" and f.new_date}
    expected = [{"well": s.well, "date": s.date, "reason": s.reasons or "не выбрано для адаптации"} for s in sel.studies if not s.use]
    rows = verify.build(work, date_orig, expected)
    xlsx = ""
    if rows:
        xlsx = verify.to_excel(rows, os.path.join(work, "gdi_verification.xlsx"))
    return {"rows": rows, "summary": verify.summary(rows), "xlsx": xlsx, "workdir": work}
