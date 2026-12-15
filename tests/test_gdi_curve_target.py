import json

import numpy as np
import pytest

from schedule_pxg.gdi_adapt import autoloop as al, curve_target, grouped
from schedule_pxg.gdi_adapt.config import Config
from schedule_pxg.gdi_adapt.gdi import fit_ab
from test_gdi_adapt_autoloop import FakeRunner, make_gdi, pvt
from test_gdi_adapt_launch import START, make_model


def examples(units='10^3 m3/day'):
    noisy, clean = make_gdi()
    for study in (noisy, clean):
        # A и B описывают допустимый эталон. Положительный малый B и единицы
        # не зависят от того, как в отчёте масштабирован Q.
        study.a = 1.0 if units == '10^3 m3/day' else .001
        study.b = .0002 if units == '10^3 m3/day' else 2e-10
        study.bhp = np.sqrt(study.wbp ** 2 - curve_target.curve_dp2(study, study.q, units))
    noisy.bhp[1] = np.sqrt(noisy.wbp[1] ** 2 - curve_target.curve_dp2(noisy, noisy.q, units)[1] * 1.6)
    return noisy, clean


@pytest.mark.parametrize('units', ['10^3 m3/day', 'm3/day'])
def test_scatter_switch_and_curve_error_use_achieved_rates(units):
    noisy, clean = examples(units)
    settings = al.LoopSettings(target='auto_curve', metric='regimes', curve_dev_pct=5)
    assert not curve_target.choose(clean, settings, units, True).curve
    assert not curve_target.choose(noisy, settings, units, False).curve
    target = curve_target.choose(noisy, settings, units, True)
    assert target.residual == pytest.approx(60)
    assert target.curve
    actual = noisy.q * 0.97
    expected = curve_target.curve_dp2(noisy, actual, units)
    score = dict(err=19.0, err_dp2=25.0, e=0.1, q_model=actual.tolist(), dp2_model=expected.tolist())
    curve_target.score(score, noisy, target, units, k=0, complete=True)
    assert score['err'] == 19 and score['err_curve'] == pytest.approx(0)
    assert score['target_used'] == 'points'
    curve_target.score(score, noisy, target, units, k=1, complete=True)
    assert score['target_used'] == 'curve' and score['err'] == pytest.approx(0)
    assert score['err_dp2'] == 25.0
    assert score['dp2_curve'] != expected.tolist()
    curve_target.score(score, noisy, target, units, k=2, complete=False)
    assert score['err'] is None
    noisy.b = -1
    assert not curve_target.choose(noisy, settings, units, True).curve


@pytest.mark.parametrize('adaptive', [True, False])
@pytest.mark.parametrize('mode', ['dates', 'intervals', 'full'])
def test_curve_target_runs_after_baseline_and_leaves_smooth_study_on_points(adaptive, mode, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from collections import defaultdict

    root = tmp_path / 'model'
    model = root / 'BASE.DATA'
    make_model(root)
    work = tmp_path / 'work'
    config = Config.load(None, gdi_file='x', wbp_units='bar', bhp_units='bar', q_units='m3/day', from_date='01.01.1900')
    settings = al.LoopSettings(target='auto_curve', max_iter=2, stall_stop=adaptive, early_stop_pct=2 if adaptive else 0)
    noisy, clean = studies = examples()
    starting_bhp = noisy.bhp.copy()
    observed_formula = {}
    actual_schedules = []
    sim = defaultdict(list)

    def adapt(g, snap, *_):
        observed_formula[g.wname] = g.bhp.copy()
        return SimpleNamespace(pi_mult=2., d=0.1, problems=[], notes=[])

    class Cells:
        def __init__(self, _): pass
        def read(self, *_): return [], 'нет кубов'
        def attach(self, *_): pass

    class Runner(FakeRunner):
        def run(self, case, restart, label, cancel):
            if mode == 'dates':
                steps = case['steps']
            else:
                steps = [step for date_steps in case['study_steps'].values() for step in date_steps]
            actual_schedules.append([(step.well, step.q) for step in steps])
            return str(len(actual_schedules))

    def model_regimes(run, steps, _):
        for step in steps:
            g = next(g for g in studies if g.wname == step.well)
            # Первый запуск даёт кривую выше эталона, второй — совпадение с кривой.
            # На третьем модель приближается к выбивающемуся замеру и проигрывает второму.
            dp2 = float(curve_target.curve_dp2(g, step.q, config.ab_q_units))
            if run == 1:
                dp2 *= 1.35
            if run == 3 and step.k == 1:
                dp2 *= 1.5
            wbhp = float(np.sqrt(80**2 - dp2))
            sim[step.well].append(dict(k=step.k, t=1, q=step.q, q_model=step.q, wbp=80., wbhp=wbhp, dep=80. - wbhp))
        result = dict(sim)
        sim.clear()
        return result

    monkeypatch.setattr(al, 'adapt_well', adapt)
    monkeypatch.setattr(al, 'parse_rsm', int)
    monkeypatch.setattr(grouped, 'parse_rsm', int)
    monkeypatch.setattr(al.rr, 'model_regimes', model_regimes)
    monkeypatch.setattr(al.rr, 'snapshot_with_fallback', lambda *_: SimpleNamespace(wgpr=10))
    if mode == 'dates':
        loop = al.AutoLoop(str(model), str(work), Runner(), studies, config, pvt(), settings, restart=7)
        state = loop.run()
        assert state['status'] == 'done', state
        best_k = loop.best('W1')['k']
    else:
        meta = root / 'RESULTS' / 'BASE' / 'outsol_ts_maps.meta'
        meta.parent.mkdir(parents=True)
        meta.write_text('[timesteps]\n2014-01-01 = 5\n2014-01-30 = 20\n')
        monkeypatch.setattr(grouped, 'ModelCells', Cells)
        monkeypatch.setattr(grouped, 'assess_snapshot', lambda *_: [])
        loop = grouped.GroupedBatch(str(model), str(work), Runner(), studies, config, pvt(), settings, mode, False)
        result = loop.run()
        assert result['status'] == 'done', result
        best_k = result['dates'][0]['results']['W1']['k']
        state = json.loads((work / f'loop_{START:%Y-%m-%d}.json').read_text())
    assert len(actual_schedules) == (2 if adaptive else 3)
    assert actual_schedules[0] == actual_schedules[1]
    if not adaptive:
        assert actual_schedules[2] == [(well, q) for well, q in actual_schedules[0] if well == 'W1']
    base, first = [iteration['wells'] for iteration in state['iterations'][:2]]
    assert base['W1']['target_used'] == 'points'
    assert base['W1']['err'] > 0 and base['W1']['err_curve'] == pytest.approx(35)
    assert first['W1']['target_used'] == 'curve' and first['W1']['err'] == pytest.approx(0, abs=1e-8)
    if adaptive:
        assert 'Достигнута цель' in state['stopped']['W1']
    else:
        last = state['iterations'][2]['wells']
        assert first['W1']['err_dp2'] > last['W1']['err_dp2']
        assert last['W1']['err'] == pytest.approx(100 / 6)
    assert best_k == 1
    assert first['W2']['target_used'] == 'points'
    np.testing.assert_array_equal(noisy.bhp, starting_bhp)
    assert fit_ab(noisy.q, noisy.wbp, observed_formula['W1']) == pytest.approx((noisy.a, noisy.b))
