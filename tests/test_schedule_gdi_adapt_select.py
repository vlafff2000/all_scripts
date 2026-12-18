"""Адаптация по ГДИ: отбор исследований (качество, самое свежее, расчётные a и b), сопоставление с моделью, комплект, API."""
import pytest
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from schedule_pxg.gdi_adapt import kit, selection  # noqa: E402
from schedule_pxg.gdi_adapt.config import Config  # noqa: E402

KG = 1 / 0.980665          # бар -> кгс/см2


def _study(well, date, p_res=90.0, a=0.5, b=0.002, qs=(100, 200, 300, 400), pconst=None, noisy=False):
    """Режимы ГДИ: Pпл² − Pз² = a·Q + b·Q² (Q в тыс. м3/сут, давления в барах), записаны в кгс/см2."""
    rows = []
    for i, q in enumerate(qs, 1):
        dp2 = a * q + b * q * q
        bhp = float(np.sqrt(p_res ** 2 - dp2))
        if noisy:
            bhp = p_res - 1.0 - (i % 2) * 8.0 + 0.1 * i        # Pзаб скачет без связи с дебитом
        rows.append({"№скв": well, "дата": date, "№ режима": i, "qгаза, тыс.м3/сут": q,
                     "Рзаб, кгс/см2": bhp * KG, "Рпл, кгс/см2": p_res * KG, "a": 99.0, "b": 99.0})
    return rows


def _db():
    rows = []
    rows += _study(33, "2019-03-01") + _study(33, "2022-04-01", a=0.7) + _study(33, "2024-05-01", noisy=True)   # свежее забраковано
    rows += _study(35, "2023-02-01", a=0.4)
    rows += _study(36, "2020-02-01")                                                                             # старое, в модели есть
    rows += _study(99, "2023-02-01")                                                                              # в модели нет
    rows += _study(40, "2024-01-01", qs=(100, 100.5))                                                             # один режим -> брак
    return pd.DataFrame(rows)


def _studies():
    df = _db()
    cols = selection.detect_columns(df.columns)
    return selection.build_studies(df, cols, selection.Settings())


def test_detect_columns():
    assert selection.detect_columns(_db().columns) == {"well": "№скв", "date": "дата", "wbp": "Рпл, кгс/см2", "bhp": "Рзаб, кгс/см2", "q": "qгаза, тыс.м3/сут"}


def test_ab_recomputed_not_taken_from_file():
    studies, _ = _studies()
    g = next(s for s in studies if s.wname == "35")
    assert abs(g.a - 0.4) < 0.02 and abs(g.b - 0.002) < 1e-4          # столбцы a=99, b=99 из файла проигнорированы
    assert len(g.q) == 4 and abs(g.q[0] - 100000) < 1                 # м3/сут


def test_latest_good_study_is_chosen_and_bad_latest_skipped():
    studies, _ = _studies()
    sel = selection.select(studies, Config.load(None), selection.Settings(), model=["33", "35", "36", "40", "41"])
    rows = {r.well: r for r in sel.rows}
    assert rows["33"].date.year == 2022 and rows["33"].include            # 2024 забраковано, берём 2022, не 2019
    assert "забракован" in rows["33"].note
    assert rows["35"].include and rows["36"].include
    assert not rows["99"].include and rows["99"].note == "нет в модели"
    assert not rows["40"].include and rows["40"].note.startswith("все ГДИ забракованы")
    assert sel.model_only == ["41"]


def test_negative_b_study_rejected_in_selection():
    """ГДИ с b < 0 - брак с причиной в таблице отбора: свежее отрицательное пропускается, все отрицательные - «забракованы»."""
    rows = _study(50, "2023-01-01", a=5.0, b=-0.001) + _study(50, "2021-01-01")          # свежее с b<0, старое нормальное
    rows += _study(51, "2023-01-01", a=5.0, b=-0.001)                                    # единственное ГДИ с b<0
    df = pd.DataFrame(rows)
    studies, _ = selection.build_studies(df, selection.detect_columns(df.columns), selection.Settings())
    sel = selection.select(studies, Config.load(None), selection.Settings(), model=["50", "51"])
    r = {x.well: x for x in sel.rows}
    assert r["50"].date.year == 2021 and r["50"].include
    assert "коэффициент b < 0 (физически невозможно)" in r["50"].note
    assert not r["51"].include and r["51"].note.startswith("все ГДИ забракованы")
    assert "коэффициент b < 0 (физически невозможно)" in r["51"].note


def test_age_limit_and_manual_overrides():
    studies, _ = _studies()
    st = selection.Settings(max_age_years=2.0)
    sel = selection.select(studies, Config.load(None), st, model=["33", "35", "36"], overrides={"35": False, "36": True})
    rows = {r.well: r for r in sel.rows}
    assert "старше" in rows["33"].note and not rows["33"].include
    assert not rows["35"].include                                         # выключено вручную
    assert rows["36"].include                                             # старое, но включено вручную
    assert [n for n, _ in selection.chosen_for_kit(sel)] == ["36"]


def test_resolve_synonyms():
    studies, _ = _studies()
    sel = selection.select(studies, Config.load(None), selection.Settings(), model=["W-35"], resolve=lambda n: "W-35" if n == "35" else None)
    r = next(x for x in sel.rows if x.well == "35")
    assert r.model == "W-35" and r.include


def test_kit_written_and_readable(tmp_path):
    studies, _ = _studies()
    sel = selection.select(studies, Config.load(None), selection.Settings(), model=["33", "35"])
    out = kit.write_kit(str(tmp_path / "k"), selection.chosen_for_kit(sel), {"strategy": "dp", "well_bounds": {"35": {"pi_mult_bounds": [0.2, 5]}}})
    for f in ("code.py", "config.json", "all_gdi.xlsx", "pvt_data.csv", "pi_dfac/adapt.py"):
        assert os.path.exists(os.path.join(out["folder"], f)), f
    assert not os.path.exists(os.path.join(out["folder"], "pi_dfac", "selection.py"))
    cfg = Config.load(os.path.join(out["folder"], "config.json"))
    assert cfg.strategy == "dp" and cfg.bounds_for("35")[0] == (0.2, 5.0) and cfg.bounds_for("33")[0] == (1e-4, 1000.0)
    df = pd.read_excel(os.path.join(out["folder"], "all_gdi.xlsx"))
    assert sorted(df["well"].astype(str).unique()) == ["33", "35"] and len(df) == 8
    from schedule_pxg.gdi_adapt.gdi import load_gdi
    g, skipped = load_gdi(cfg, os.path.join(out["folder"], "all_gdi.xlsx"))
    assert {x.wname for x in g} == {"33", "35"} and not skipped


def test_empty_selection_is_error(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        kit.write_kit(str(tmp_path / "k"), [])


def test_api_flow(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from schedule_pxg import api
    from schedule_pxg.project import Project
    folder = str(tmp_path / "proj")
    p = Project()
    p.add_well("33")
    p.add_well("35")
    p.save(folder)
    monkeypatch.setattr(api, "FOLDER", folder)
    db = str(tmp_path / "gdi.xlsx")
    _db().to_excel(db, index=False)
    c = TestClient(api.build_app())
    r = c.get("/api/adapt/columns", params={"path": db}).json()
    assert r["detected"]["wbp"] == "Рпл, кгс/см2"
    body = {"db": db, "settings": {}, "config": {}, "overrides": {}}
    r = c.post("/api/adapt/select", json=body).json()
    assert r["counts"]["included"] == 2 and r["counts"]["no_model"] >= 2, r["counts"]
    body["overrides"] = {"35": False}
    r = c.post("/api/adapt/select", json=body).json()
    assert r["counts"]["included"] == 1
    st = c.get("/api/adapt").json()
    assert st["db"] == db and st["overrides"] == {"35": False} and "pi_mult_bounds" in st["config"]
    out = str(tmp_path / "kit")
    r = c.post("/api/adapt/kit", json=dict(body, out=out, config={"strategy": "dp"}))
    assert r.status_code == 200 and r.json()["wells"] == ["33"]
    assert c.post("/api/adapt/kit", json=dict(body, out="")).status_code == 400
    assert c.post("/api/adapt/select", json=dict(body, db=str(tmp_path / "nope.xlsx"))).status_code == 400


def test_string_dates_iso_and_dayfirst():
    df = _db()
    df["дата"] = df["дата"].astype(str)
    df.loc[df["дата"] == "2023-02-01", "дата"] = "01.02.2023"        # дд.мм.гггг
    studies, _ = selection.build_studies(df, selection.detect_columns(df.columns), selection.Settings())
    dates = {(s.wname, s.date.strftime("%Y-%m-%d")) for s in studies}
    assert ("35", "2023-02-01") in dates and ("33", "2022-04-01") in dates


def test_recompute_flow_and_api(tmp_path, monkeypatch):
    """Комплект -> снимки модели (заглушка тНавигатора) -> пересчёт без тНавигатора -> результаты, запуски, файлы."""
    import glob
    from starlette.testclient import TestClient
    from schedule_pxg import api
    from schedule_pxg.project import Project
    sys.path.insert(0, os.path.dirname(__file__))
    import gdi_adapt_mock_tnav as mock
    from schedule_pxg.gdi_adapt import tnav_api
    from schedule_pxg.gdi_adapt.snapshot import save_snapshots

    folder = str(tmp_path / "proj")
    p = Project()
    p.add_group("ГСП-1")
    p.add_well("33", group="ГСП-1")
    p.add_well("35", group="ГСП-1")
    p.save(folder)
    monkeypatch.setattr(api, "FOLDER", folder)
    db = str(tmp_path / "gdi.xlsx")
    _db().to_excel(db, index=False)
    c = TestClient(api.build_app())
    kitdir = str(tmp_path / "kit")
    body = {"db": db, "settings": {}, "config": {"strategy": "andrey"}, "overrides": {}, "scenario": "", "out": kitdir}
    assert c.post("/api/adapt/kit", json=body).status_code == 200
    assert c.get("/api/adapt").json()["kit"] == kitdir

    # «тНавигатор»: заглушка читает модель, снимки сохраняются как это делает code.py
    cfg = kit.kit_config({})
    tnav_api.bind(mock.make_tnav({"33": 91.0, "35": 91.0}), 0)
    snaps = {}
    for g in selection.chosen_for_kit(selection.select(_studies()[0], Config.load(None), selection.Settings(), model=["33", "35"])):
        snaps[g[0]] = tnav_api.extract_snapshot(g[0], g[1].date)
    os.makedirs(os.path.join(kitdir, "runs", "2026-01-01_00-00-00"))
    pkl = os.path.join(kitdir, "runs", "2026-01-01_00-00-00", "snapshots.pkl")
    save_snapshots(snaps, pkl)

    r = c.post("/api/adapt/recompute", json={"kit": kitdir, "snapshots": kitdir, "config": {"strategy": "dp", "make_png": True, "save_snapshots": True}})
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["summary"]["wells"] + v["summary"]["skipped"] == 2
    assert all(x["well"] in ("33", "35") for x in v["rows"])
    assert v["summary"]["wells"] == 2
    row = v["rows"][0]
    assert row["curve_q"] and len(row["curve_before"]) == len(row["curve_q"]) and row["pi_mult"] > 0
    assert row["dep_qmax"] is None or row["dep_qmax"] > 0
    assert {g["group"] for g in v["groups"]} == {"ГСП-1"}
    runs_ = c.get("/api/adapt/runs", params={"kit": kitdir}).json()["runs"]
    assert any(x["has_results"] for x in runs_)
    again = c.get("/api/adapt/run", params={"dir": v["run_dir"]}).json()
    assert again["summary"] == v["summary"]
    assert c.get("/api/adapt/file", params={"dir": v["run_dir"], "kind": "inc"}).status_code == 200
    assert c.get("/api/adapt/file", params={"dir": v["run_dir"], "kind": "exe"}).status_code == 404
    assert c.post("/api/adapt/recompute", json={"kit": str(tmp_path), "snapshots": kitdir}).status_code == 400


def test_all_dates_sequential_include(tmp_path):
    """Все прошедшие контроль исследования скважины -> снимки по ключу скважина@дата -> include с приращением WPIMULT."""
    import re
    sys.path.insert(0, os.path.dirname(__file__))
    import gdi_adapt_mock_tnav as mock
    from schedule_pxg.gdi_adapt import runs, tnav_api
    from schedule_pxg.gdi_adapt.gdi import load_gdi
    from schedule_pxg.gdi_adapt.snapshot import save_snapshots
    sel = selection.select(_studies()[0], Config.load(None), selection.Settings(), model=["33", "35"])
    last = selection.chosen_for_kit(sel)
    allp = selection.chosen_for_kit(sel, all_dates=True)
    assert [n for n, _ in last] == ["33", "35"]
    assert [(n, g.date.year) for n, g in allp] == [("33", 2019), ("33", 2022), ("35", 2023)]     # 2024 забраковано
    kitdir = str(tmp_path / "k")
    kit.write_kit(kitdir, allp, {"all_dates": True, "ci_jackknife": False})
    cfg = Config.load(os.path.join(kitdir, "config.json"))
    gs, _ = load_gdi(cfg, os.path.join(kitdir, "all_gdi.xlsx"))
    assert sorted(g.key for g in gs) == ["33@2019-03-01", "33@2022-04-01", "35@2023-02-01"]
    with open(os.path.join(kitdir, "studies.json"), encoding="utf-8") as f:      # код в тНавигаторе пишет снимки по этим ключам
        assert sorted(x["key"] for x in json.load(f)) == sorted(g.key for g in gs)
    tnav_api.bind(mock.make_tnav({"33": 91.0, "35": 91.0}), 0)
    snaps = {g.key: tnav_api.extract_snapshot(g.wname, g.date) for g in gs}
    os.makedirs(os.path.join(kitdir, "runs", "x"))
    save_snapshots(snaps, os.path.join(kitdir, "runs", "x", "snapshots.pkl"))
    v = runs.recompute(kitdir, kitdir, {"strategy": "dp", "ci_jackknife": False})
    assert v["summary"]["wells"] == 3
    w33 = sorted((r for r in v["rows"] if r["well"] == "33"), key=lambda r: r["date"])
    inc = open(os.path.join(v["run_dir"], "wpimult_wdfac.inc"), encoding="utf-8").read()
    mult = [float(m) for m in re.findall(r"^33\t(\S+)\t/$", inc, re.M) if "e" not in m][:2]      # WPIMULT первой и второй даты (WDFAC в экспоненте)
    assert len(w33) == 2 and abs(mult[0] - w33[0]["pi_mult"]) < 1e-6 * w33[0]["pi_mult"] + 1e-9
    assert abs(mult[1] - w33[1]["pi_mult"] / w33[0]["pi_mult"]) < 1e-5 * mult[1] + 1e-9
    assert [x["group"] for x in v["groups"]] == ["без группы"] and v["groups"][0]["wells"] == 2   # 33 считается один раз (свежее ГДИ)


def test_code_runs_as_pasted_and_results_load(tmp_path, monkeypatch):
    """Код из кнопки «Копировать код» выполняется без правок (путь вписан), снимки читает Скедул (класс из pi_dfac)."""
    sys.path.insert(0, os.path.dirname(__file__))
    import gdi_adapt_mock_tnav as mock
    from schedule_pxg.gdi_adapt import runs
    sel = selection.select(_studies()[0], Config.load(None), selection.Settings(), model=["33", "35"])
    kitdir = str(tmp_path / "комплект")
    res = kit.write_kit(kitdir, selection.chosen_for_kit(sel), {"strategy": "dp", "ci_jackknife": False})
    assert os.path.abspath(kitdir) in res["code"] and "__PROJECT_DIR__" not in res["code"]
    from schedule_pxg import adapt_view
    assert adapt_view.kit_code(kitdir)["code"] == res["code"]
    for m in [m for m in sys.modules if m == "pi_dfac" or m.startswith("pi_dfac.")]:
        del sys.modules[m]
    g = dict(mock.make_tnav({"33": 91.0, "35": 91.0}), __name__="__main__")
    monkeypatch.chdir(tmp_path)
    exec(compile(res["code"], "code.py", "exec"), g)
    sys.path[:] = [p for p in sys.path if p != os.path.abspath(kitdir)]
    out = [d for d in os.listdir(os.path.join(kitdir, "runs"))]
    assert len(out) == 1 and os.path.isfile(os.path.join(kitdir, "runs", out[0], "snapshots.pkl"))
    for m in [m for m in sys.modules if m == "pi_dfac" or m.startswith("pi_dfac.")]:
        del sys.modules[m]
    v = runs.recompute(kitdir, kitdir, {"strategy": "dp", "ci_jackknife": False})
    assert v["summary"]["wells"] == 2


def test_check_columns_manual_and_comma_decimals(tmp_path):
    from schedule_pxg import adapt_view
    df = pd.DataFrame({"№скв": [33, 33], "дата": ["2022-04-01"] * 2, "Qгаза, тыс.м3/сут": ["100,5", "200"],
                       "Рзаб": ["80,0", "70"], "Пластовое, кгс/см2": ["90,0", "90"]})
    f = str(tmp_path / "db.xlsx")
    df.to_excel(f, index=False)
    det = selection.detect_columns(df.columns)
    assert "wbp" not in det
    cols = dict(det, wbp="Пластовое, кгс/см2")
    r = adapt_view.check_columns(f, "", cols)
    assert r["ok"] and not r["problems"], r
    assert any("Не выбран" in x for x in adapt_view.check_columns(f, "", dict(cols, wbp=""))["problems"])
    studies, _ = selection.build_studies(pd.read_excel(f), cols, selection.Settings())
    assert len(studies) == 1 and len(studies[0].q) == 2 and abs(studies[0].q[0] - 100500.0) < 1e-6


def test_snapshots_foreign_class_path_and_garbage(tmp_path, monkeypatch):
    import dataclasses
    import inspect
    import pickle
    import sys
    import types
    import numpy as np
    from schedule_pxg.gdi_adapt.snapshot import WellSnapshot, load_snapshots
    mod = types.ModuleType("foreign_snapshot")      # класс в другом модуле, как в комплекте тНавигатора
    # старый формат без полей shift_days/t_date (старые снимки); новые поля с умолчанием читаются как значения по умолчанию
    foreign = dataclasses.make_dataclass("WellSnapshot", [(n, object) for n in inspect.signature(WellSnapshot.__init__).parameters
                                                          if n not in ("self", "shift_days", "t_date")])
    foreign.__module__ = "foreign_snapshot"
    mod.WellSnapshot = foreign
    monkeypatch.setitem(sys.modules, "foreign_snapshot", mod)
    a = np.zeros(1)
    p = tmp_path / "snapshots.pkl"
    p.write_bytes(pickle.dumps({"W": foreign("W", "t", "t", False, a, a, a, a, a, a, a, a, 1.0, 1.0, 1.0)}))
    monkeypatch.delitem(sys.modules, "foreign_snapshot")
    got = load_snapshots(str(p))
    assert isinstance(got["W"], WellSnapshot) and got["W"].n_perf == 1
    p.write_bytes(b"not a pickle")
    with pytest.raises(ValueError):
        load_snapshots(str(p))


def test_manual_study_decisions_override_qc():
    """Инженер сам решает по каждому исследованию: взять забракованное (подсказка остаётся), не брать годное."""
    studies, _ = _studies()
    so = {"33|2024-05-01": True, "35|2023-02-01": False}
    sel = selection.select(studies, Config.load(None), selection.Settings(), model=["33", "35", "36"], study_overrides=so)
    rows = {r.well: r for r in sel.rows}
    assert rows["33"].date.year == 2024 and rows["33"].include and rows["33"].manual == 1
    assert "взято вручную, программа забраковала" in rows["33"].note
    assert not rows["35"].include and rows["35"].note == "все взятые ГДИ исключены вручную"
    assert sel.manual == 2
    st = {x.key: x for x in sel.studies}
    assert st["33|2024-05-01"].status == "bad" and st["33|2024-05-01"].reasons and st["33|2024-05-01"].manual is True
    assert st["33|2022-04-01"].use and st["33|2022-04-01"].manual is None
    assert not st["35|2023-02-01"].use and st["35|2023-02-01"].auto
    assert [n for n, _ in selection.chosen_for_kit(sel)] == ["33", "36"]


def test_manual_study_history_for_all_dates():
    studies, _ = _studies()
    so = {"33|2024-05-01": True}
    sel = selection.select(studies, Config.load(None), selection.Settings(), model=["33"], study_overrides=so)
    dates = [g.date.year for _, g in selection.chosen_for_kit(sel, all_dates=True)]
    assert dates == [2019, 2022, 2024]
    assert selection.select(studies, Config.load(None), selection.Settings(), model=["33"]).manual == 0


def test_rsm_provider_reads_original_without_copy(tmp_path):
    import datetime as dt
    import hashlib
    from types import SimpleNamespace
    from schedule_pxg.gdi_adapt.rsm_provider import RsmProvider
    from schedule_pxg.gdi_adapt.errors import ModelDataError
    from tests.test_gdi_adapt_regime_run import make_rsm

    deck = tmp_path / 'BASE.DATA'
    deck.write_text('RUNSPEC\nMETRIC\nSTART\n 1 JAN 1990 /\nSCHEDULE\n')
    run = tmp_path / 'RESULTS' / 'BASE'
    run.mkdir(parents=True)
    (run / 'result.EGRID').touch()
    rsm = run / 'result.RSM'
    make_rsm(str(rsm))
    before = hashlib.sha256(rsm.read_bytes()).hexdigest()
    provider = RsmProvider(str(deck), 2)
    date = dt.datetime(1990, 1, 1) + dt.timedelta(days=13076, hours=12)
    snap = provider(SimpleNamespace(wname='295', date=date))
    assert snap.connections == ['1 1 4', '1 1 5'] and snap.substituted
    assert abs(snap.shift_days) == .5 and snap.wgpr > 0
    with pytest.raises(ModelDataError, match=r'Скважина missing.*нет.*WBP'):
        provider(SimpleNamespace(wname='missing', date=date))
    with pytest.raises(ModelDataError, match='нет пригодного шага'):
        provider(SimpleNamespace(wname='295', date=dt.datetime(2050, 1, 1)))
    assert hashlib.sha256(rsm.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in run.iterdir()) == ['result.EGRID', 'result.RSM']


def test_assessment_reports_unreachable_rate_and_preserves_other_wells(monkeypatch):
    from types import SimpleNamespace
    from schedule_pxg.gdi_adapt import assessment

    date = pd.Timestamp('2025-01-01')
    gdi = SimpleNamespace(date=date)
    from dataclasses import dataclass
    @dataclass
    class Study:
        date: object
        wname: str
        wbp: object
        bhp: object
        q: object

    actual = Study(gdi.date, '1', np.array([100., 100.]), np.array([90., 80.]), np.array([1000., 2000.]))
    chosen = [('A', actual), ('B', actual), ('C', actual)]
    monkeypatch.setattr(assessment.selection, 'chosen_for_kit', lambda *_: chosen)
    def snapshot(study):
        if study.wname == 'C':
            raise assessment.AdaptError('Нет сводки скважины')
        return SimpleNamespace(t_date='01.01.2025', wbp=100., name=study.wname)
    monkeypatch.setattr(assessment, 'RsmProvider', lambda *_: snapshot)
    monkeypatch.setattr(assessment, 'model_pvt', lambda *args, **kwargs: object())
    monkeypatch.setattr(assessment, 'ModelCells', lambda *_: SimpleNamespace(attach=lambda *_: None, read=lambda *_: ([], 'Нет куба')))
    monkeypatch.setattr(assessment, 'assess_snapshot', lambda *_: [])
    monkeypatch.setattr(assessment.physics, 'Inflow', lambda snap, *_: SimpleNamespace(
        dp_for_rate=lambda _: np.array([10., 20. if snap.name == 'A' else np.nan])))
    selected = SimpleNamespace(rows=[SimpleNamespace(well=w, model=m, include=True) for w, m in zip(('1', '2', '3'), 'ABC')])
    cfg = SimpleNamespace(all_dates=False, max_step_shift_days=30, inflow='p-p', p_res_gap_warn_bar=1)
    rows = assessment.assess('M.DATA', selected, cfg, 'regimes', 10)['rows']
    assert [(r['well'], r['status'], r['error']) for r in rows] == [
        ('1', 'настроена', 0), ('2', 'дебит недостижим', None), ('3', 'нет оценки', None)]
    assert 'Нет сводки скважины' in rows[-1]['notes']


def _binary_assessment_files(tmp_path, full):
    from tests.test_tnav_results import _blk

    deck = tmp_path / 'BASE.DATA'
    deck.write_text('RUNSPEC\nMETRIC\nSTART\n 1 JAN 2025 /\nSCHEDULE\n')
    run = tmp_path / 'RESULTS' / 'BASE'
    run.mkdir(parents=True)
    keys = ['TIME', 'WBHP', 'WBP', 'WGPR']
    units = ['HOURS', 'BARS', 'BARSA', 'SM3/DAY']
    row = [24, 90, 100, 50_000]
    if full:
        keys += ['CEKH', 'CTFAC', 'CDFAC', 'CDRD', 'CGPR']
        units += ['', 'CP.RM3/D', '', 'BARS', 'SM3/DAY']
        row += [20, 2, .001, 10, 50_000]
    (run / 'result.SMSPEC').write_bytes(
        _blk('STARTDAT', 'INTE', [1, 1, 2025]) +
        _blk('DIMENS', 'INTE', [len(keys), 2, 2, 2]) +
        _blk('KEYWORDS', 'CHAR', keys) +
        _blk('WGNAMES', 'CHAR', [''] + ['W1'] * (len(keys) - 1)) +
        _blk('NUMS', 'INTE', [0, 0, 0, 0] + ([6] * 5 if full else [])) +
        _blk('UNITS', 'CHAR', units))
    (run / 'result.UNSMRY').write_bytes(_blk('PARAMS', 'REAL', row))
    return deck


@pytest.mark.parametrize('full', [False, True])
def test_binary_summary_without_rsm(tmp_path, full):
    from datetime import datetime
    from types import SimpleNamespace
    from schedule_pxg.gdi_adapt.errors import ModelDataError
    from schedule_pxg.gdi_adapt.rsm_provider import RsmProvider

    deck = _binary_assessment_files(tmp_path, full)
    before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    study = SimpleNamespace(wname='W1', date=datetime(2025, 1, 2))
    provider = RsmProvider(str(deck), 0, {'W1'})
    if full:
        snap = provider(study)
        assert snap.connections == ['2 1 2']
        assert snap.source == 'SMSPEC/UNSMRY'
        assert snap.t_date == '02.01.2025' and snap.wgpr == 50_000
    else:
        with pytest.raises(ModelDataError, match='Депрессия при дебите модели'):
            provider(study)
    snap = RsmProvider(str(deck), 0, {'W1'}, history=True)(study)
    assert snap.wbp - snap.wbhp == 10 and snap.wgpr == 50_000
    assert {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()} == before


def test_history_assessment_uses_observed_drawdown_without_cells_or_pvt(tmp_path, monkeypatch):
    from datetime import datetime
    from schedule_pxg.gdi_adapt import assessment
    from schedule_pxg.gdi_adapt.gdi import GDI
    from types import SimpleNamespace

    deck = _binary_assessment_files(tmp_path, False)
    study = GDI('W1', datetime(2025, 1, 2), wbp=np.array([100., 100.]), bhp=np.array([90., 85.]),
                q=np.array([50_000., 70_000.]), a=38., b=0.)
    monkeypatch.setattr(assessment.selection, 'chosen_for_kit', lambda *_: [('W1', study)])
    chosen = SimpleNamespace(rows=[SimpleNamespace(well='1', model='W1', include=True)])
    cfg = SimpleNamespace(all_dates=False, max_step_shift_days=1, ab_q_units='10^3 m3/day', p_res_gap_warn_bar=1)
    row = assessment.assess(str(deck), chosen, cfg, 'history', 5)['rows'][0]
    assert row['status'] == 'настроена' and row['error'] == pytest.approx(0.)
    assert row['step'] == '02.01.2025' and 'Сводка: SMSPEC/UNSMRY.' in row['notes']


def test_text_summary_matches_model_name_with_different_binary_prefix(tmp_path):
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from schedule_pxg.gdi_adapt.rsm_provider import RsmProvider
    from tests.test_gdi_adapt_regime_run import make_rsm

    deck = _binary_assessment_files(tmp_path, False)
    make_rsm(str(tmp_path / 'RESULTS' / 'BASE.RSM'))
    target = datetime(2025, 1, 1) + timedelta(days=13076)
    snap = RsmProvider(str(deck), 0, {'295'})(SimpleNamespace(wname='295', date=target))
    assert snap.source == 'RSM' and snap.wgpr == pytest.approx(346_430.)


def test_assessment_uses_selected_scenario_before_saved_run_model(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from schedule_pxg import api
    from schedule_pxg.gdi_adapt import assessment
    from schedule_pxg.project import Project

    selected = _binary_assessment_files(tmp_path, False)
    previous = tmp_path / 'PREVIOUS.DATA'
    previous.write_text('')
    project = Project()
    project.results['Текущий сценарий'] = str(selected.parent / 'RESULTS' / 'BASE')
    project.adapt['tnav'] = {'model': str(previous)}
    folder = tmp_path / 'project'
    project.save(str(folder))
    db = tmp_path / 'gdi.xlsx'
    _db().to_excel(db, index=False)
    monkeypatch.setattr(api, 'FOLDER', str(folder))
    monkeypatch.setattr(assessment, 'assess', lambda model, *_: {'model': model, 'rows': []})
    response = TestClient(api.build_app()).post('/api/adapt/assessment', json={
        'db': str(db), 'scenario': 'Текущий сценарий', 'settings': {'date_fix': False}, 'metric': 'history',
    })
    assert response.status_code == 200 and response.json()['model'] == str(selected)


def test_assessment_reuses_dated_snapshot_when_summary_has_only_well_vectors(tmp_path, monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace
    from schedule_pxg.gdi_adapt import assessment
    from schedule_pxg.gdi_adapt.gdi import GDI
    from schedule_pxg.gdi_adapt.snapshot import save_snapshots

    deck = _binary_assessment_files(tmp_path, False)
    snap = SimpleNamespace(wname='W1', wbp=100., wbhp=90., wgpr=50_000., t_date='03.01.2025')
    for field in ('cbp', 'cdrd', 'cgpr', 'cdfac', 'cekh', 'ctfac', 'cdiam', 'cefr'):
        setattr(snap, field, np.ones(1))
    file = tmp_path / 'snapshots.pkl'
    save_snapshots({'W1@2025-01-02': snap}, str(file))
    study = GDI('W1', datetime(2025, 1, 2), wbp=np.array([100., 100.]), bhp=np.array([90., 85.]),
                q=np.array([50_000., 70_000.]), a=38., b=0.)
    monkeypatch.setattr(assessment.selection, 'chosen_for_kit', lambda *_: [('W1', study)])
    monkeypatch.setattr(assessment, 'model_pvt', lambda *args, **kwargs: object())
    monkeypatch.setattr(assessment, 'assess_snapshot', lambda *_: [])
    monkeypatch.setattr(assessment, 'ModelCells', lambda *_: SimpleNamespace(attach=lambda *_: None, read=lambda *_: ([], 'Нет куба')))
    monkeypatch.setattr(assessment.physics, 'Inflow', lambda *_: SimpleNamespace(dp_for_rate=lambda _: np.array([10., 18.])))
    chosen = SimpleNamespace(rows=[SimpleNamespace(well='1', model='W1', include=True)])
    cfg = SimpleNamespace(all_dates=False, max_step_shift_days=1, inflow='p-p', p_res_gap_warn_bar=1)
    result = assessment.assess(str(deck), chosen, cfg, 'regimes', 10, str(file))
    row = result['rows'][0]
    assert result['sources']['snapshots.pkl'] == [str(file)]
    assert row['source'] == 'snapshots.pkl' and row['shift_days'] == 1
    assert row['error'] == 10 and row['points'][1] == {'q': 70_000., 'model': 18., 'reference': 15., 'error': 20.}
    assert any('CEKH' in note for note in row['notes'])

    cfg.max_step_shift_days = 0
    stale = assessment.assess(str(deck), chosen, cfg, 'regimes', 10, str(file))['rows'][0]
    assert stale['source'] == '' and stale['error'] is None
    assert any('Дата снимка' in note for note in stale['notes'])


def test_binary_assessment_reports_vector_with_unrecognised_rate_units(tmp_path):
    from datetime import datetime
    from types import SimpleNamespace
    from schedule_pxg.gdi_adapt.errors import ModelDataError
    from schedule_pxg.gdi_adapt.rsm_provider import RsmProvider

    deck = _binary_assessment_files(tmp_path, False)
    spec = tmp_path / 'RESULTS' / 'BASE' / 'result.SMSPEC'
    spec.write_bytes(spec.read_bytes().replace(b'SM3/DAY ', b'MSCF/D  '))
    provider = RsmProvider(str(deck), 1, {'W1'}, history=True)
    with pytest.raises(ModelDataError, match=r'WGPR \(единица MSCF/D\)'):
        provider(SimpleNamespace(wname='W1', date=datetime(2025, 1, 2)))


def test_select_with_date_fix_keeps_valid_wells_when_study_has_no_usable_modes(tmp_path, monkeypatch):
    from datetime import datetime
    from starlette.testclient import TestClient
    from schedule_pxg import adapt_view, api
    from schedule_pxg.project import Project

    folder = str(tmp_path / "project")
    project = Project()
    project.add_well("33")
    project.add_well("35")
    project.save(folder)
    monkeypatch.setattr(api, "FOLDER", folder)
    monkeypatch.setattr(adapt_view.atlas_data, "object_pressure", lambda *_: [
        (datetime(2023, 1, 1), 80.0), (datetime(2023, 4, 1), 80.0),
    ])
    db = tmp_path / "gdi.xlsx"
    frame = pd.DataFrame(_study(33, "2023-02-01") + _study(35, "2023-02-01"))
    frame.loc[frame["№скв"] == 35, "qгаза, тыс.м3/сут"] = 0.0
    frame.to_excel(db, index=False)

    response = TestClient(api.build_app()).post("/api/adapt/select", json={
        "db": str(db), "settings": {"date_fix": True},
    })
    assert response.status_code == 200
    data = response.json()
    assert data["counts"]["included"] == 1
    assert {row["well"] for row in data["rows"] if row["include"]} == {"33"}
    bad = next(row for row in data["studies"] if row["well"] == "35")
    assert bad["status"] == "bad" and not bad["selected"]
    assert bad["date"] == "2023-02-01" and bad["reasons"]
