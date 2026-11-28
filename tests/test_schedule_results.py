"""Привязка результатов расчёта к сценарию и чтение сводки (поток Б, шаг Б1б)."""
import datetime as dt
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from schedule_pxg import results  # noqa: E402
from schedule_pxg.project import Project  # noqa: E402
from tests.test_tnav_results import _blk  # noqa: E402


def _model(folder, base="Model", upper=True):
    ext = (lambda e: e) if upper else (lambda e: e.lower())
    (folder / ("%s.%s" % (base, ext("SMSPEC")))).write_bytes(
        _blk("STARTDAT", "INTE", [1, 1, 2020, 0, 0, 0]) + _blk("KEYWORDS", "CHAR", ["TIME", "WBHP", "WBHP", "FGPR"]) +
        _blk("WGNAMES", "CHAR", [":+:+:+:+", "W1", "W2", ":+:+:+:+"]) + _blk("NUMS", "INTE", [0, 0, 0, 0]) +
        _blk("UNITS", "CHAR", ["DAYS", "BARSA", "BARSA", "SM3/DAY"]))
    (folder / ("%s.%s" % (base, ext("UNSMRY")))).write_bytes(
        b"".join(_blk("MINISTEP", "INTE", [i]) + _blk("PARAMS", "REAL", [31.0 * (i + 1), 100.0 + i, 200.0 + i, 7.0]) for i in range(2)))


def test_find_describe_series(tmp_path):
    _model(tmp_path, upper=False)                      # расширения в нижнем регистре тоже находим
    assert set(results.find_files(str(tmp_path))) == {"SMSPEC", "UNSMRY"}
    assert set(results.find_files(str(tmp_path / "model.smspec"))) == {"SMSPEC", "UNSMRY"}
    d = results.describe(str(tmp_path))
    assert d["start"] == "2020-02-01" and d["end"] == "2020-03-03" and d["steps"] == 2 and "EGRID" in d["missing"]
    s = results.load_summary(str(tmp_path))
    v = {x["keyword"]: x for x in results.vectors(s)}
    assert v["WBHP"]["objects"] == 2 and v["FGPR"]["objects"] == 0 and v["WBHP"]["label"]
    ser = results.series(s, "WBHP", ["W2"])
    assert list(ser) == ["W2"] and ser["W2"][1] == (dt.datetime(2020, 3, 3), 201.0)
    assert list(results.series(s, "FGPR")) == ["объект"]


def test_no_files(tmp_path):
    assert results.find_files(str(tmp_path)) == {} and results.find_files("") == {}
    with pytest.raises(ValueError):
        results.load_summary(str(tmp_path))


def test_project_roundtrip_old_project(tmp_path):
    p = Project()
    p.results = {"Базовый": "/x/Model"}
    p.save(str(tmp_path))
    assert Project.load(str(tmp_path)).results == {"Базовый": "/x/Model"}
    os.remove(str(tmp_path / "results.json"))           # проект без файла (созданный раньше) открывается
    assert Project.load(str(tmp_path)).results == {}


def test_api(tmp_path, monkeypatch):
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient
    from schedule_pxg import api
    folder = str(tmp_path / "proj")
    monkeypatch.setattr(api, "FOLDER", folder)
    p = Project()
    p.scenarios = {"Базовый": {"parent": None, "values": {}}}
    p.save(folder)
    mdl = tmp_path / "m"
    mdl.mkdir()
    _model(mdl)
    c = TestClient(api.build_app())
    assert c.get("/api/results", params={"scenario": "Нет"}).json()["path"] == ""
    assert c.get("/api/results", params={"scenario": "Базовый"}).json()["vectors"] == []
    assert c.post("/api/results/attach", json={"scenario": "Базовый", "path": str(tmp_path)}).status_code == 400
    assert c.post("/api/results/attach", json={"scenario": "Базовый", "path": str(mdl)}).status_code == 200
    r = c.get("/api/results", params={"scenario": "Базовый"}).json()
    assert r["steps"] == 2 and {x["keyword"] for x in r["vectors"]} == {"WBHP", "FGPR"}
    s = c.get("/api/results/series", params={"scenario": "Базовый", "keyword": "wbhp", "objects": "W1"}).json()
    assert s["series"]["W1"]["values"] == [100.0, 101.0]
    assert c.get("/api/results/series", params={"scenario": "Базовый", "keyword": "XXX"}).status_code == 404
    c.post("/api/results/attach", json={"scenario": "Базовый", "path": ""})
    assert c.get("/api/results/series", params={"scenario": "Базовый", "keyword": "WBHP"}).status_code == 404


def test_indicators(tmp_path, monkeypatch):
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient
    from schedule_pxg import api
    from tests.test_tnav_indicators import PORV, SG, _egrid, _unrst
    mdl = tmp_path / "m"
    mdl.mkdir()
    _egrid(mdl / "M.EGRID")
    (mdl / "M.INIT").write_bytes(_blk("PORV", "REAL", PORV))
    sg2 = [min(1.0, v + 0.1) if v else 0.0 for v in SG]
    _unrst(mdl / "M.UNRST", [SG, sg2], [[100.0] * 12, [200.0] * 12])
    rows, notes = results.indicators(str(mdl), threshold=0.3)
    assert [r["date"] for r in rows] == ["2026-01-01", "2026-02-01"] and rows[1]["gas_pore_volume"] > rows[0]["gas_pore_volume"]
    assert rows[0]["gwc_min"] is not None and rows[0]["columns"] > 0
    one, _ = results.indicators(str(mdl), [dt.datetime(2026, 1, 25)], 0.3)       # ближайший шаг к дате
    assert [r["date"] for r in one] == ["2026-02-01"]
    with pytest.raises(ValueError):
        results.indicators(str(mdl), threshold=1.5)
    with pytest.raises(ValueError):
        results.indicators(str(tmp_path / "m" / "none"))

    folder = str(tmp_path / "proj")
    monkeypatch.setattr(api, "FOLDER", folder)
    p = Project()
    p.scenarios = {"Базовый": {"parent": None, "values": {}}}
    p.results = {"Базовый": str(mdl)}
    p.save(folder)
    c = TestClient(api.build_app())
    r = c.get("/api/results/indicators", params={"scenario": "Базовый", "sg": "0.3", "dates": "2026-01-02"}).json()
    assert [x["date"] for x in r["rows"]] == ["2026-01-01"]
    assert c.get("/api/results/indicators", params={"scenario": "Базовый", "dates": "не дата"}).status_code == 400
    assert c.get("/api/results/indicators", params={"scenario": "Нет"}).status_code == 404


def test_models_catalog_and_select(tmp_path, monkeypatch):
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient
    from schedule_pxg import api
    from tnav_results import catalog
    folder = str(tmp_path / "proj")
    monkeypatch.setattr(api, "FOLDER", folder)
    monkeypatch.setenv("PXG_HOME", str(tmp_path / "home"))
    root = tmp_path / "runs"
    for sub in ("a/base", "a/gas_v2", "b"):
        (root / sub).mkdir(parents=True)
    _model(root / "a" / "base", base="Base")
    _model(root / "a" / "gas_v2", base="Gas")
    (root / "b" / "Gas.EGRID").write_bytes(b"")
    c = TestClient(api.build_app())
    assert c.get("/api/models").json()["models"] == []
    r = c.post("/api/models/folders", json={"folders": [str(root), str(root), ""]}).json()
    assert r["folders"] == [str(root)]
    names = {(m["name"], m["folder"].replace(str(root), "")) for m in r["models"]}
    assert names == {("Base", "/a/base"), ("Gas (a)", "/a/gas_v2"), ("Gas (runs)", "/b")}
    gas = next(m for m in r["models"] if m["name"].startswith("Gas") and m["summary"])
    assert gas["indicators"] is False and "EGRID" in gas["missing"] and gas["selected"] is False
    sel = c.post("/api/models/select", json={"selected": [gas["id"]]}).json()
    assert [m["id"] for m in sel["models"] if m["selected"]] == [gas["id"]]
    assert Project.load(folder).models["selected"] == [gas["id"]]
    assert catalog.load_folders() == [str(root)]          # папки общие для программ, в проекте не хранятся
    # старый путь: показатели по ?model= без сценария
    assert c.get("/api/results", params={"model": gas["id"]}).json()["steps"] == 2
    assert c.get("/api/results/series", params={"model": gas["id"], "keyword": "WBHP", "objects": "W1"}).json()["series"]["W1"]["values"] == [100.0, 101.0]
    assert c.get("/api/results/series", params={"model": ""}).status_code == 404
    assert catalog.scan([str(tmp_path / "нет")]) == []


def test_well_profile_finds_tnavigator_results_from_deck(tmp_path):
    from tests.test_tnav_indicators import SG, _egrid, _unrst

    deck = tmp_path / "Base.DATA"
    deck.touch()
    run = tmp_path / "results" / "BASE"
    run.mkdir(parents=True)
    _egrid(run / "result.EGRID")
    _unrst(run / "Result.UNRST", [SG, SG], [[100.0] * 12, [200.0] * 12], with_wells=True)
    other = run.parent / "Other"
    other.mkdir()
    (other / "result.INIT").touch()

    assert results.find_files(str(deck)) == {
        "EGRID": str(run / "result.EGRID"), "UNRST": str(run / "Result.UNRST"),
    }
    assert results.find_files(str(run / "result.EGRID")) == results.find_files(str(deck))
    rows, info = results.well_profile(str(deck), dt.datetime(2026, 1, 25), ["OBS1"])
    assert info == {"step_date": "2026-02-01", "missing": []}
    assert rows[0]["well"] == "OBS1" and any(c["sg"] > 0 for c in rows[0]["cells"])


def test_models_view_preserves_legacy_selection_and_reports_missing_model(tmp_path, monkeypatch):
    from schedule_pxg import api

    _model(tmp_path)
    egrid = tmp_path / "Model.EGRID"
    egrid.touch()
    missing = str(tmp_path / "Old.EGRID")
    monkeypatch.setattr(api.tnav_catalog, "load_folders", lambda: [str(tmp_path)])
    monkeypatch.setattr(api.tnav_catalog, "load_names", dict)
    p = Project()
    p.results = {"Базовый": str(egrid), "Старый": missing}
    v = api._models_view(p)
    assert [(m["id"], m["selected"]) for m in v["models"]] == [(str(tmp_path / "Model.SMSPEC"), True)]
    assert v["unavailable"] == [missing]

    p.models = {"selected": []}
    v = api._models_view(p)
    assert not v["models"][0]["selected"] and v["unavailable"] == []


def test_model_data_file_api_keeps_exact_deck_for_tablet(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from schedule_pxg import api
    from tests.test_tnav_indicators import SG, _egrid, _unrst

    project = str(tmp_path / "project")
    monkeypatch.setattr(api, "FOLDER", project)
    monkeypatch.setattr(api.tnav_catalog, "load_folders", lambda: [str(tmp_path / "RESULTS")])
    monkeypatch.setattr(api.tnav_catalog, "load_names", dict)
    deck = tmp_path / "Base.DATA"
    deck.write_text("RUNSPEC\n", encoding="ascii")
    pending = tmp_path / "Pending.data"
    pending.touch()
    (tmp_path / "Base.UNRST").touch()  # копия старого расчёта рядом с входным файлом
    run = tmp_path / "RESULTS" / "Base"
    run.mkdir(parents=True)
    egrid = run / "result.EGRID"
    _egrid(egrid)
    _unrst(run / "result.UNRST", [SG, SG], [[100.0] * 12, [200.0] * 12], with_wells=True)
    (run / "details.INIT").touch()
    p = Project()
    p.models["selected"] = [str(egrid)]
    p.save(project)

    with TestClient(api.build_app()) as client:
        endpoint = "/api/models/data-file"
        assert client.post(endpoint, json={"path": str(egrid)}).status_code == 400
        assert client.post(endpoint, json={"path": str(tmp_path / "Missing.data")}).status_code == 400
        for _ in range(2):
            response = client.post(endpoint, json={"path": f'"{deck}"'})
            assert response.status_code == 200
            models = response.json()["models"]
            selected = [m for m in models if m["selected"]]
            assert [(m["id"], m["folder"], m["files"]) for m in selected] == [
                (str(deck), str(run), ["EGRID", "UNRST"]),
            ]
            assert str(egrid) not in [m["id"] for m in models]
        assert Project.load(project).models == {"data_files": [str(deck)], "selected": [str(deck)]}
        model = next(m for m in client.get("/api/models").json()["models"] if m["selected"])
        params = {"model": model["id"], "date": "2026-01-25", "wells": "OBS1",
                  "criterion": '{"logic":"sg_sgcr","value":0,"fallback":0.2}'}
        profile = client.get("/api/results/wellprofile", params=params)
        assert profile.status_code == 200
        assert profile.json()["step_date"] == "2026-02-01"
        cells = profile.json()["rows"][0]["cells"]
        assert cells and all(c["thr"] == 0.2 for c in cells)
        bad = client.get("/api/results/wellprofile", params={**params, "criterion": "[1]"})
        assert bad.status_code == 400 and "объект настроек" in bad.json()["error"]

        models = client.post(endpoint, json={"path": str(pending)}).json()["models"]
        entry = next(m for m in models if m["id"] == str(pending))
        assert entry["problem"] and entry["folder"] == str(run.parent / "Pending")
        assert not results.find_files(str(pending))
        client.post("/api/models/select", json={"selected": [str(deck)]})
        models = client.get("/api/models").json()["models"]
        assert not next(m for m in models if m["id"] == str(pending))["selected"]

        models = client.post(endpoint, json={"path": str(deck), "remove": True}).json()["models"]
        assert not any(m["id"] == str(deck) or m["selected"] for m in models)
        assert Project.load(project).models == {"data_files": [str(pending)], "selected": []}
