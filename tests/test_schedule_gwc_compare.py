from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from schedule_pxg import gwc_compare as gc


def _daily(zero_ranges):
    days = pd.date_range("2024-04-01", "2025-06-30")
    vol = [0.0 if any(a <= d.date() <= b for a, b in zero_ranges) else 100.0 for d in days]
    return pd.DataFrame({"Дата": days, "Объем": vol})


D = dt.date
PAUSES = [(D(2024, 11, 5), D(2024, 11, 20)), (D(2025, 4, 3), D(2025, 4, 28))]


def test_pauses_and_slice_dates():
    ps = gc.pauses(_daily(PAUSES))
    assert ps == PAUSES
    assert gc.slice_date(D(2024, 11, 30), "осень", ps) == (D(2024, 11, 5), "начало паузы после закачки")
    assert gc.slice_date(D(2025, 4, 10), "весна", ps) == (D(2025, 4, 28), "конец паузы после отбора")
    assert gc.slice_date(D(2025, 7, 1), "", ps) == (D(2025, 7, 1), "дата замера")          # вне сезонов — дата замера
    assert gc.slice_date(D(2024, 11, 30), "осень", []) == (D(2024, 11, 30), "дата замера")
    short = gc.pauses(_daily([(D(2024, 11, 5), D(2024, 11, 7))]))
    assert short == []                                                                    # короче порога — не остановка


CELLS = [{"top": -900.0, "bottom": -910.0, "sg": 0.7}, {"top": -910.0, "bottom": -920.0, "sg": 0.5},
         {"top": -920.0, "bottom": -930.0, "sg": 0.0}, {"top": -930.0, "bottom": -940.0, "sg": 0.0}]


def test_gwc_in_pack_statuses():
    assert gc.gwc_in_pack(CELLS, 0.01, -895.0, -940.0) == (-920.0, gc.OK)
    assert gc.gwc_in_pack(CELLS, 0.01, -895.0, -915.0) == (-915.0, gc.NOT_REACHED)       # газ до подошвы пачки
    assert gc.gwc_in_pack(CELLS, 0.01, -925.0, -940.0) == (None, gc.NO_GAS)
    assert gc.gwc_in_pack(CELLS, 0.6, -895.0, -940.0) == (-910.0, gc.OK)                  # порог меняет контакт


def test_stats():
    s = gc.stats([-2.0, 0.5, 1.5])
    assert s["n"] == 3 and s["mean"] == pytest.approx(0.0) and s["median"] == 0.5 and s["mae"] == pytest.approx(4 / 3)
    assert s["rmse"] == pytest.approx((6.5 / 3) ** 0.5) and s["min"] == -2.0 and s["max"] == 1.5 and s["share_1m"] == pytest.approx(1 / 3)
    assert gc.stats([]) == {"n": 0}


def _fact(well, date, season, gvk, top=-895.0, bottom=-940.0, pack="верхняя"):
    return {"well": well, "date": date, "season": season, "packs": [{"pack": pack, "gvk": gvk, "label": "ГВК", "top": top, "bottom": bottom}]}


def test_compare_rows_overrides_and_exclusion():
    asked = []

    def profiles(day, ws):
        asked.append((day, tuple(ws)))
        return {w: CELLS for w in ws if w != "7"}

    facts = [_fact("1", "2024-11-30", "осень", -921.0), _fact("2", "2025-04-10", "весна", -918.0), _fact("7", "2024-11-30", "осень", -900.0),
             _fact("3", "2025-04-10", "весна", -930.0, top=-925.0)]
    out = gc.compare(facts, _daily(PAUSES), profiles, 0.01, slices={"2|2025-04-10": "2025-04-01"}, excluded=["2|2025-04-10|верхняя"],
                     groups={"1": "ГСП-1", "2": "ГСП-1"}, step_dates={D(2025, 4, 1): "2025-03-31"})
    r = {x["well"]: x for x in out["rows"]}
    assert r["1"]["slice"] == "2024-11-05" and r["1"]["delta"] == pytest.approx(1.0) and r["1"]["group"] == "ГСП-1"
    assert r["2"]["slice"] == "2025-04-01" and r["2"]["slice_why"] == "вручную" and r["2"]["excluded"]
    assert r["2"]["step_date"] == "2025-03-31"
    assert r["7"]["status"] == "нет модели" and r["7"]["delta"] is None
    assert r["3"]["status"] == gc.NO_GAS
    assert out["all"]["n"] == 1 and out["by"]["pack"]["верхняя"]["n"] == 1             # исключённая и не сравнимые не в статистике
    assert out["skipped"][gc.NO_GAS] == 1 and out["skipped"]["нет модели"] == 1
    assert (D(2024, 11, 5), ("1", "7")) in asked                                         # одна загрузка профилей на дату среза


def test_compare_with_profiles_many_equals_per_date():
    facts = [_fact("1", "2024-11-30", "осень", -921.0), _fact("2", "2025-04-10", "весна", -918.0), _fact("7", "2024-11-30", "осень", -900.0)]

    def profiles(day, ws):
        return {w: CELLS for w in ws if w != "7"}

    def many(by_date):
        return {d: profiles(d, ws) for d, ws in reversed(list(by_date.items()))}

    a = gc.compare(facts, _daily(PAUSES), profiles, 0.01)
    b = gc.compare(facts, _daily(PAUSES), profiles, 0.01, profiles_many=many)
    assert a == b


def test_profiles_for_slices_same_on_several_processes(tmp_path, monkeypatch):
    """Срезы планшета на нескольких процессах дают те же профили, что подряд (модель с датами по месяцам)."""
    from pxg_core import parallel
    from schedule_pxg import planshet
    from tests.test_tnav_indicators import PORV, SG, _egrid, _unrst
    monkeypatch.setenv("PXG_HOME", str(tmp_path / "home"))
    _egrid(tmp_path / "M.EGRID")
    (tmp_path / "M.INIT").write_bytes(b"")
    sgs = [[min(1.0, v + 0.04 * n) if v else 0.0 for v in SG] for n in range(5)]
    _unrst(tmp_path / "M.UNRST", sgs, [PORV] * 5, with_wells=True)
    jobs = [(str(tmp_path), "2026-0%d-01" % (n + 1), ["OBS1"], 0.3) for n in range(5)]
    one = parallel.map_jobs(planshet._profile_job, jobs, workers=1)
    many = parallel.map_jobs(planshet._profile_job, jobs, workers=3)
    assert many == one and all(rows.get("OBS1") and step == job[1] for (rows, step), job in zip(one, jobs))


def test_compare_combos_rows_series_and_share_only_for_one(monkeypatch):
    from schedule_pxg import planshet
    from tnav_results.gwc_criterion import Criterion
    calls = []

    def fake_view(p, model_path, wells, thr, slices=None, excluded=(), alts=None, criterion=None, share=True):
        calls.append((model_path, share))
        return {"rows": [{"key": "OBS1|2026-01-01", "well": "OBS1", "delta": 0.5}], "skipped": {"газа нет": 1}, "notes": [model_path]}

    monkeypatch.setattr(planshet, "compare_view", fake_view)
    combos = [("/m/A.EGRID", Criterion("sg", 0.01, 0.01)), ("/m/B.EGRID", Criterion("sg_sgcr", 0.1, 0.01))]
    out = planshet.compare_combos(None, combos, [])
    assert [r["key"] for r in out["rows"]] == ["0|OBS1|2026-01-01", "1|OBS1|2026-01-01"]
    assert out["rows"][0]["series"] == "A · Sg > 0.01" and out["rows"][1]["series"] == "B · Sg > SGCR + 0.1"
    assert out["skipped"] == {"газа нет": 2} and [s["model"] for s in out["series"]] == ["A.EGRID", "B.EGRID"]
    assert all(not share for _, share in calls)                    # «Карты» видят только одиночное сравнение
    planshet.compare_combos(None, combos[:1], [])
    assert calls[-1][1] is True


def test_fit_endpoint_uses_filtered_observations_and_one_profile_read(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from pxg_core import parallel
    from schedule_pxg import api, planshet
    from schedule_pxg.project import Project
    from tests.test_schedule_planshet import _folder

    p = Project()
    planshet.set_settings(p, _folder(tmp_path), "")
    p.well_group = {"101": "ГСП-1"}
    monkeypatch.setattr(api, "_project", lambda: p)
    jobs = []
    cells = [{"top": -900., "bottom": -910., "sg": .8, "thr": 0.},
             {"top": -910., "bottom": -915., "sg": .2, "thr": 0.},
             {"top": -915., "bottom": -920., "sg": .05, "thr": 0.}]

    def profile(job):
        jobs.append(job)
        return {"101": cells}, "2025-04-01"

    monkeypatch.setattr(planshet, "_profile_job", profile)
    monkeypatch.setattr(parallel, "map_jobs", lambda worker, params, *args: [worker(job) for job in params])
    body = {"model": "/model/M.DATA", "criterion": {"logic": "sg", "value": 0},
            "start": 0, "stop": .9, "step": .1, "slices": {"101|2025-04-10": "2025-04-01"},
            "filters": {"year": ["2025"], "group": ["ГСП-1"], "season": ["весна"], "pack": ["верхняя"]}}
    with TestClient(api.build_app()) as client:
        response = client.post("/api/planshet/fit", json=body)
        assert response.status_code == 200, response.json()
        fit = response.json()
        assert fit["criterion"]["value"] == .1 and fit["best"]["score"] == 0
        assert fit["baseline"]["pairs"] == 0 and fit["baseline"]["score"] > 0
        assert fit["scores"][-1]["pairs"] == 0 and fit["scores"][-1]["score"] > 0
        assert fit["wells"] == fit["total"] == fit["requested"] == 1
        assert len(jobs) == 1 and jobs[0][1:3] == ("2025-04-01", ["101"])

        excluded = client.post("/api/planshet/fit", json={**body, "excluded": ["101|2025-04-10|верхняя"]})
        assert excluded.status_code == 400 and "нет пачек" in excluded.json()["error"]


def test_fit_gives_each_well_the_same_weight():
    pairs = [("1", -920., CELLS, -895., -940.)] * 12 + [("2", -910., CELLS, -895., -940.)]
    fits = gc._fit(pairs, [0., .6, .8], 0.)
    assert fits["scores"][0]["score"] == fits["scores"][1]["score"] == 5.
    assert fits["scores"][2]["score"] > 5.
    assert fits["best"]["value"] == 0.
