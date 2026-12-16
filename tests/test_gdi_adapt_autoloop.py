"""Автоцикл подбора мультов по тестовому прогону: подставной симулятор (депрессия = K*q/мульт) и сходимость к известному мульту."""
import math
import os
import sys
import tempfile
import unittest
from datetime import datetime

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from schedule_pxg.gdi_adapt import autoloop as al   # noqa: E402
from schedule_pxg.gdi_adapt.config import Config   # noqa: E402
from schedule_pxg.gdi_adapt.gdi import GDI   # noqa: E402
from schedule_pxg.gdi_adapt.mults import MultJournal, parse_mults   # noqa: E402
from schedule_pxg.gdi_adapt.pvt import PVT   # noqa: E402
from test_gdi_adapt_launch import START, MODEL_START, make_model   # noqa: E402

TRUE_M = {'W1': 2.5, 'W2': 0.5}
K = 0.012                         # бар на (м³/сут)/1000 при мульте 1


def rsm_for(case, mults):
    """RSM подставного симулятора: депрессия = K*q/мульт (q в тыс. м³/сут), Pпл 80; на t0 - соединения для снимка."""
    def row(*v):
        return ' ' + ''.join(f'{(format(x, ".7g") if isinstance(x, float) else str(x)):<13}' for x in v)
    sep = ' ' + '-' * 100
    t0 = float((START - MODEL_START).days)
    wells = sorted({s.well for s in case['steps']})
    times = [0.0, t0] + sorted({round((s.end - MODEL_START).total_seconds() / 86400, 5) for s in case['steps']})
    cols, vals = [], []
    for w in wells:
        m = mults.get(w, 1.0)
        ends = {round((s.end - MODEL_START).total_seconds() / 86400, 5): s.q for s in case['steps'] if s.well == w}
        cols += [('WBHP', w), ('WBP', w)]
        vals.append([80.0 - K * ends[t] / 1000.0 / m if t in ends else 78.0 for t in times])
        vals.append([80.0] * len(times))
    out = ['1', sep, ' SUMMARY OF RUN BASE', sep, row('TIME', *[c[0] for c in cols]), row('DAYS', *['BARS'] * len(cols)),
           row('', *[c[1] for c in cols]), sep]
    for i, t in enumerate(times):
        out.append(row(t, *[v[i] for v in vals]))
    # соединения: на t0 и далее те же
    ccols = []
    cv = []
    for w in wells:
        for c in ('1 1 1', '1 1 2'):
            for v, x in (('CEKH', 2000.0), ('CTFAC', 25.0), ('CGPR', 100000.0), ('CDRD', 1.0), ('CDFAC', 5e-4), ('CPR', 78.0)):
                ccols.append((v, w, c, x))
    out += ['', '1', sep, ' SUMMARY OF RUN BASE', sep, row('TIME', *[c[0] for c in ccols]), row('DAYS', *[''] * len(ccols)),
            row('', *[c[1] for c in ccols]), row('', *[c[2] for c in ccols]), sep]
    for t in times:
        out.append(row(t, *[c[3] for c in ccols]))
    out += ['', '1', sep, ' SUMMARY OF RUN BASE', sep, row('TIME', *['WGPR'] * len(wells)), row('DAYS', *['SM3/DAY'] * len(wells)),
            row('', *wells), sep]
    for t in times:
        out.append(row(t, *[next((step.q for step in case['steps'] if step.well == w and round((step.end - MODEL_START).total_seconds() / 86400, 5) == t), 200000.0) for w in wells]))
    with open(os.path.join(os.path.dirname(case['data']), 'BASE.RSM'), 'w', encoding='latin-1') as f:
        f.write('\n'.join(out) + '\n')


class FakeRunner(al.Runner):
    def __init__(self):
        self.calls = []

    def run(self, case, restart, label, cancel):
        txt = open(case['include'], encoding='utf-8').read()
        mults = {}
        for r in parse_mults(txt):
            if r['pimult'] is not None and r['date'] == START:
                mults[r['wname']] = mults.get(r['wname'], 1.0) * r['pimult']
        self.calls.append((label, restart, dict(mults)))
        rsm_for(case, mults)
        return os.path.join(os.path.dirname(case['data']), 'BASE.RSM')


def make_gdi():
    out = []
    for w in ('W1', 'W2'):
        q = np.array([300000.0, 400000.0, 500000.0])
        dep = K * q / 1000.0 / TRUE_M[w]
        out.append(GDI(w, START, np.full(3, 80.0), 80.0 - dep, q, float('nan'), float('nan')))
    return out


def pvt():
    p = np.array([1.0, 50.0, 100.0, 150.0, 200.0])
    return PVT(p, 1.0 / (0.9 * (p / 100.0 + 0.1) * 10), np.full(5, 0.012), warn=lambda *_: None)


class TestLoop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, 'model')
        make_model(self.src)
        self.data = os.path.join(self.src, 'BASE.DATA')
        self.cfg = Config.load(None, gdi_file='x', wbp_units='bar', bhp_units='bar', q_units='m3/day', from_date='01.01.1900')

    def tearDown(self):
        self.tmp.cleanup()

    def loop(self, **kw):
        st = al.LoopSettings(**kw)
        return al.AutoLoop(self.data, os.path.join(self.tmp.name, 'work'), FakeRunner(), make_gdi(), self.cfg, pvt(), st, restart=7,
                           journal=MultJournal(os.path.join(self.tmp.name, 'j.json')))

    def test_converges_to_true_mult_and_writes_journal(self):
        lp = self.loop(threshold_pct=2.0, max_iter=8, metric='regimes')
        st = lp.run()
        self.assertEqual(st['status'], 'done', st)
        self.assertTrue(st['stopped'])
        self.assertLess(len(st['iterations']), 9)
        for w, m in TRUE_M.items():
            best = lp.best(w)
            self.assertAlmostEqual(best['mults'][w]['inc'], m, delta=0.05 * m)
            self.assertLessEqual(best['wells'][w]['err'], 2.0)
        self.assertEqual(st['iterations'][0]['mults'], {})                                       # базовый прогон без мультов
        self.assertGreater(st['iterations'][0]['wells']['W1']['err'], 50)
        self.assertEqual(lp.runner.calls[0][1], 7)                                               # шаг рестарта передан
        self.assertAlmostEqual(lp.journal.total('W1'), TRUE_M['W1'], delta=0.15)                # журнал: лучший итог
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, 'work', 'loop.json')))

    def test_trial_schedule_writes_skin_for_connected_cells(self):
        path = os.path.join(self.src, 'sch_a.inc')
        with open(path, encoding='utf-8') as stream:
            original = stream.read()
        with open(path, 'w', encoding='utf-8') as stream:
            stream.write(original + "COMPDAT\n'W1' 1 1 1 2 OPEN 4* 2 /\n/\n")
        loop = self.loop(tune_skin=True, max_iter=1)
        loop.schedule_events = list(al.schedule_mults.read_events(self.data))
        run = loop.runner.run

        def inspect(case, restart, label, cancel):
            with open(case['include'], encoding='utf-8') as stream:
                schedule = stream.read()
            self.assertIn("CSKIN\n'W1' 1 1 2 2 1.25 /", schedule)
            self.assertNotIn("'W1' 1 1 1 1 1.25 /", schedule)
            return run(case, restart, label, cancel)

        loop.runner.run = inspect
        trial = dict(inc=1.5, d=3e-5, skin_cells=['1 1 2'], skin_delta=-0.75)
        out = loop._iteration(1, {'W1': trial}, 'проба скина')
        self.assertEqual(out['mults']['W1']['skin_delta'], -0.75)

    def test_bad_steps_return_to_best_and_keep_trying_above_acceptance(self):
        # Шаг после ухудшения считается от лучшей пары; старая настройка остановки по застою не сокращает подбор.
        orig = al.next_mult
        al.next_mult = lambda hist, limit, bounds: (math.log(1e-6), True)             # всегда тянет мульт в сторону худшей ошибки
        try:
            lp = self.loop(threshold_pct=0.001, max_iter=12, metric='regimes', stall_stop=True, min_gain_pct=-1e9)
            st = lp.run()
        finally:
            al.next_mult = orig
        self.assertEqual(st['stop_reason'], 'лимит итераций')
        self.assertEqual(len(st['iterations']), 13)
        best = min(it['wells']['W1']['err'] for it in st['iterations'] if it['k'] > 0)
        self.assertEqual(st['iterations'][1]['wells']['W1']['err'], best)                # лучшей остаётся стартовая пара по формуле
        mults = [it['mults']['W1']['inc'] for it in st['iterations'] if it['k'] > 0]
        self.assertLess(abs(math.log(mults[2] / mults[0])), abs(math.log(mults[1] / mults[0])))   # вторая попытка короче первой и снова от лучшей

    def test_curve_floor_is_noise_of_gdi_points_around_smooth_curve(self):
        q = np.array([400000.0, 300000.0, 200000.0, 100000.0])
        smooth = q / 1000.0 * (0.1 + 0.001 * q / 1000.0)
        self.assertLess(al.curve_floor_pct(q, smooth), 1e-6)                           # точки на кривой: шума нет
        noisy = smooth * np.array([1.0, 1.1, 0.92, 1.0])
        self.assertGreater(al.curve_floor_pct(q, noisy), 2.0)                           # разброс 8-10 % по двум режимам
        self.assertTrue(np.isnan(al.curve_floor_pct(q[:2], smooth[:2])))                # меньше трёх точек: шум не определён

    def test_noise_does_not_stop_above_threshold_and_dfac_is_refined(self):
        # 7 % > 5 %, хотя разброс фактических точек больше ошибки. Пробуем следующий DFAC.
        lp = al.AutoLoop(self.data, os.path.join(self.tmp.name, 'work'), FakeRunner(), [make_gdi()[0]],
                         self.cfg, pvt(), al.LoopSettings(threshold_pct=5, max_iter=3, noise_tol_pct=1), restart=7)
        lp._initial_mults = lambda: {'W1': {'inc': 0.3661, 'd': 2.23e-5, 'source': 'формула'}}
        def iteration(k, mults, label):
            err = [83.1, 7.0, 4.0][min(k, 2)]
            row = dict(err=err, err_dp2=err, err_dep=err, e=0.1, floor_pct=7.0,
                       phase_notes=[], a_model=0.3, a_gdi=0.5, b_model=0.002, b_gdi=0.0005)
            return {'k': k, 'label': label, 'mults': mults or {}, 'wells': {'W1': row}}
        lp._iteration = iteration
        state = lp.run()
        self.assertEqual(state['stop_reason'], 'лимит итераций')
        self.assertEqual(len(state['iterations']), 4)
        self.assertLess(state['iterations'][2]['mults']['W1']['d'], state['iterations'][1]['mults']['W1']['d'])
        self.assertEqual(state['iterations'][2]['wells']['W1']['err'], 4.0)

    def test_refines_well_with_good_baseline_in_shared_runs(self):
        for errors, winning_iteration in (([1.9, 3.0, 0.8], 2), ([1.9, 3.0, 2.5], None)):
            with self.subTest(errors=errors):
                lp = self.loop(max_iter=6, threshold_pct=5)
                lp._initial_mults = lambda: {w: {'inc': 1.2, 'd': 2e-5} for w in lp.gdis}

                def iteration(k, mults, label):
                    wells = {}
                    for well, error in [('W1', errors[k]), ('W2', [30, 7, 1][k])]:
                        if well not in lp.finished_wells:
                            wells[well] = dict(err=error, e=0.1, phase_notes=[],
                                               a_model=0.4, a_gdi=0.5, b_model=0.002, b_gdi=0.0005)
                    return {'k': k, 'label': label, 'mults': mults or {}, 'wells': wells}

                lp._iteration = iteration
                state = lp.run()
                self.assertEqual(len(state['iterations']), 3)
                self.assertTrue(all('W1' in it['wells'] for it in state['iterations']))
                winner = lp.best('W1')
                self.assertEqual(winner['k'] if winner else None, winning_iteration)
                self.assertEqual(lp.best_results()['W1']['k'], winning_iteration or 0)
                self.assertEqual(lp.best_results()['W2']['k'], 2)

    def test_baseline_within_target_needs_no_new_multipliers(self):
        lp = self.loop(threshold_pct=5, early_stop_pct=2)
        lp._iteration = lambda k, mults, label: {'k': k, 'label': label, 'mults': {},
                                               'wells': {w: {'err': 2.0} for w in lp.gdis}}
        state = lp.run()
        self.assertEqual(len(state['iterations']), 1)
        self.assertEqual(set(state['stopped']), set(lp.gdis))
        self.assertEqual(lp.journal.entries('W1'), [])

    def test_zero_iteration_limit_explains_why_only_baseline_ran(self):
        lp = self.loop(threshold_pct=5, max_iter=0)
        state = lp.run()
        self.assertEqual(state['status'], 'done')
        self.assertEqual(state['stop_reason'], 'лимит итераций')

    def test_refines_after_acceptance_and_stops_at_target(self):
        lp = al.AutoLoop(self.data, os.path.join(self.tmp.name, 'work'), FakeRunner(), [make_gdi()[0]],
                         self.cfg, pvt(), al.LoopSettings(threshold_pct=5, max_iter=3), restart=7)
        lp._initial_mults = lambda: {'W1': {'inc': 1.0, 'd': 2e-5, 'source': 'формула'}}
        def iteration(k, mults, label):
            err = [20.0, 4.0, 2.0, 3.0][k]
            row = dict(err=err, err_dp2=err, err_dep=err, e=0.1, phase_notes=[],
                       a_model=0.4, a_gdi=0.5, b_model=0.002, b_gdi=0.0005)
            return {'k': k, 'label': label, 'mults': mults or {}, 'wells': {'W1': row}}
        lp._iteration = iteration
        state = lp.run()
        self.assertEqual([it['wells']['W1']['err'] for it in state['iterations']], [20.0, 4.0, 2.0])
        self.assertIn('Достигнута цель', state['stopped']['W1'])
        self.assertEqual(lp.best('W1')['k'], 2)

    def test_new_nearby_pair_avoids_previously_run_values(self):
        best = {'inc': 1.0, 'd': 0.0002}
        tried = {al.pair_key(best)}
        bounds = ((0.5, 2.0), (0.0, 0.001))
        for _ in range(8):
            pair = al.explore_pair(best, tried, bounds)
            self.assertNotIn(al.pair_key(pair), tried)
            self.assertTrue(bounds[0][0] <= pair['inc'] <= bounds[0][1])
            self.assertTrue(bounds[1][0] <= pair['d'] <= bounds[1][1])
            tried.add(al.pair_key(pair))

    def test_pinned_well_is_detected_and_explained(self):
        # депрессия модели не зависит от дебита, ошибка в тысячи процентов не меняется от мульта: скважина прижата, подбор бесполезен
        lp = self.loop(threshold_pct=5.0, max_iter=6)
        wr = {'err': 3315.0, 'dep_model': [71.28, 71.27, 71.25], 'dep_gdi': [0.69, 1.67, 3.63]}
        self.assertFalse(lp._pinned('W1', wr, [(0.0, 0.5)]))                                  # мульт ещё не пробовали
        self.assertTrue(lp._pinned('W1', wr, [(0.0, 0.5), (2.0, 0.5)]))
        self.assertIn('не отдаёт режимы ГДИ', lp.state['skipped']['W1'])
        ok = {'err': 3315.0, 'dep_model': [1.0, 2.0, 3.0], 'dep_gdi': [0.69, 1.67, 3.63]}      # модель растёт с дебитом: это обычная неудача
        self.assertFalse(lp._pinned('W1', ok, [(0.0, 0.5), (2.0, 0.5)]))

    def test_formula_start_continues_after_failed_refinements_with_short_first_step(self):
        # Первое уточнение ограничено, одна неудачная попытка не прекращает цикл.
        orig = al.next_mult
        al.next_mult = lambda hist, limit, bounds: (hist[-1][0] - math.log(limit), True)   # всегда шаг вниз на лимит: ошибка растёт
        try:
            st = self.loop(threshold_pct=0.001, max_iter=12, metric='regimes', stall_stop=True, min_gain_pct=-1e9).run()
        finally:
            al.next_mult = orig
        self.assertEqual(st['stop_reason'], 'лимит итераций')
        self.assertEqual(len(st['iterations']), 13)
        m = [it['mults']['W1']['inc'] for it in st['iterations'] if it['k'] > 0]
        self.assertLessEqual(abs(math.log(m[1] / m[0])), math.log(1.5) + 1e-6)             # первая доработка от формулы короткая

    def test_default_target_is_indicator_curve_dp2(self):
        # цель адаптации по умолчанию — индикаторная кривая ΔP², а не депрессия; шаг мультов тоже по ΔP²
        self.assertEqual(al.LoopSettings().metric, 'dp2')
        lp = self.loop(threshold_pct=2.0, max_iter=3)
        st = lp.run()
        w = st['iterations'][-1]['wells']['W1']
        self.assertEqual(st['metric'], 'dp2')
        self.assertEqual(w['err'], w['err_dp2'])

    def test_well_without_formula_mult_is_still_tuned_on_the_model(self):
        # формула не нашла мульт (AdaptError): скважина не остаётся без попыток, а подбирается прогонами с мульта 1,0
        orig = al.adapt_well

        def fake(g, snap, pvt_, cfg):
            if g.wname == 'W2':
                raise al.AdaptError('нет решения')
            return orig(g, snap, pvt_, cfg)
        al.adapt_well = fake
        try:
            lp = self.loop(threshold_pct=2.0, max_iter=8)
            st = lp.run()
        finally:
            al.adapt_well = orig
        first = st['iterations'][1]['mults']['W2']
        self.assertEqual(first['inc'], 1.0)
        self.assertIn('старт с мульта 1,0', first['source'])
        winner = lp.best('W2')
        self.assertGreater(len(st['iterations']), 2)                                             # были уточняющие прогоны на модели
        self.assertLessEqual(winner['wells']['W2']['err'], 2.0)
        self.assertAlmostEqual(winner['mults']['W2']['inc'], TRUE_M['W2'], delta=0.05 * TRUE_M['W2'])

    def test_well_idle_in_model_on_gdi_date_is_still_tuned_and_explained(self):
        # ГДИ в сезон закачки/нейтральный период: в модели скважина не работает, снимка нет - не бросаем исследование
        from schedule_pxg.gdi_adapt import regime_run as rr
        orig = rr.snapshot_with_fallback

        def fake(series, well, t0, later):
            if well == 'W2':
                raise ValueError('скважина W2: на шаге 1 нет работающих соединений')
            return orig(series, well, t0, later)
        rr.snapshot_with_fallback = fake
        try:
            st = self.loop(threshold_pct=2.0, max_iter=8).run()
        finally:
            rr.snapshot_with_fallback = orig
        self.assertIn('не работает', st['skipped']['W2'])
        self.assertEqual(st['iterations'][1]['mults']['W2']['inc'], 1.0)
        self.assertIn('W2', st['stopped'])

    def test_iteration_limit_and_rollback(self):
        lp = self.loop(threshold_pct=0.0001, max_iter=2, min_gain_pct=-1e9)
        st = lp.run()
        self.assertEqual(st['stop_reason'], 'лимит итераций')
        self.assertEqual(len(st['iterations']), 3)
        m1 = lp.rollback(1)
        self.assertEqual(set(m1), {'W1', 'W2'})
        self.assertAlmostEqual(lp.journal.total('W1'), m1['W1']['inc'])

    def test_stop_button(self):
        lp = self.loop()
        orig = lp.runner.run

        def run_and_stop(case, restart, label, cancel):
            r = orig(case, restart, label, cancel)
            lp.stop()                                                                            # нажата «Остановить» во время первого прогона
            return r
        lp.runner.run = run_and_stop
        st = lp.run()
        self.assertEqual(st['status'], 'cancelled')
        self.assertEqual(len(lp.runner.calls), 1)

    def test_stall_disabled_explicitly(self):
        st = self.loop(threshold_pct=0.0001, max_iter=5, stall_n=0, stall_n_formula=0).run()     # остановка по застою отключена явно
        self.assertGreaterEqual(len(st['iterations']), 4)
        self.assertNotEqual(st['stop_reason'], 'нет улучшения')

    def test_next_mult_bisects_inside_bracket_and_explores_when_stuck(self):
        import math
        b = (1e-4, 1000.0)
        # вилка: e меняет знак - следующая точка между испробованными
        lm, fresh = al.next_mult([(0.0, 1.0), (math.log(4.0), -1.0)], 4.0, b)
        self.assertTrue(fresh)
        self.assertGreater(lm, 0.0)
        self.assertLess(lm, math.log(4.0))
        # упёрлись в верхнюю границу, e всё ещё > 0: пробовать нечего
        top = math.log(1000.0)
        lm2, fresh2 = al.next_mult([(top, 2.0), (top, 2.0)], 4.0, b)
        self.assertFalse(fresh2)

    def test_next_d_scales_by_b_ratio_within_bounds(self):
        b = (0.0, 1e-4)
        d, moved = al.next_d(1e-5, 2.0, 4.0, 4.0, b)                 # B ГДИ вдвое больше - D вдвое больше
        self.assertAlmostEqual(d, 2e-5)
        self.assertTrue(moved)
        d2, _ = al.next_d(1e-5, 1.0, 1000.0, 4.0, b)                 # не более чем в 4 раза за шаг
        self.assertAlmostEqual(d2, 4e-5)
        d3, moved3 = al.next_d(1e-5, 1.0, 1.02, 4.0, b)              # почти совпало - не трогаем
        self.assertFalse(moved3)
        d4, _ = al.next_d(9e-5, 1.0, 100.0, 4.0, b)                  # граница D
        self.assertEqual(d4, 1e-4)
        self.assertEqual(al.next_d(None, 1.0, 2.0, 4.0, b), (None, False))

    def test_secant_step_bounded(self):
        lm = al.secant_step([(0.0, 5.0)], 4.0, (1e-4, 1000.0))
        self.assertAlmostEqual(lm, np.log(4.0))                                                  # шаг ограничен
        lm2 = al.secant_step([(0.0, 0.7), (np.log(2.0), 0.0)], 4.0, (1e-4, 1000.0))
        self.assertAlmostEqual(lm2, np.log(2.0), places=6)                                       # ошибка нулевая - стоим

    def test_one_date_per_loop(self):
        g = make_gdi()
        g[1].date = datetime(2014, 1, 20)
        with self.assertRaises(ValueError):
            al.AutoLoop(self.data, self.tmp.name, FakeRunner(), g, self.cfg, pvt())


if __name__ == '__main__':
    unittest.main()


class TestBatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, 'model')
        make_model(self.src)
        with open(os.path.join(self.src, 'sch_b.inc'), 'w', encoding='utf-8') as f:     # вторая дата ГДИ внутри того же include
            f.write("DATES\n 10 JAN 2014 /\n 14 JAN 2014 /\n 20 JAN 2014 /\n 30 JAN 2014 /\n/\n")
        self.data = os.path.join(self.src, 'BASE.DATA')
        self.work = os.path.join(self.tmp.name, 'work')
        self.cfg = Config.load(None, gdi_file='x', wbp_units='bar', bhp_units='bar', q_units='m3/day', from_date='01.01.1900')

    def tearDown(self):
        self.tmp.cleanup()

    def gdis(self):
        g = make_gdi()
        g[1].date = datetime(2014, 1, 20)
        return g

    def test_resume_retries_date_above_current_threshold(self):
        import json
        os.makedirs(self.work, exist_ok=True)
        old = {'status': 'done', 'dates': [
            {'date': '2014-01-20', 'wells': ['W2'], 'status': 'done', 'results': {'W2': {'err': 7.0}}},
            {'date': '2014-01-14', 'wells': ['W1'], 'status': 'done', 'runs': 4, 'results': {'W1': {'err': 3.0}}}]}
        with open(os.path.join(self.work, 'batch.json'), 'w') as f:
            json.dump(old, f)
        batch = al.AutoBatch(self.data, self.work, FakeRunner(), self.gdis(), self.cfg, pvt(),
                             al.LoopSettings(threshold_pct=5))
        by_date = {item['date']: item for item in batch.state['dates']}
        self.assertEqual(by_date['2014-01-20']['status'], 'queued')
        self.assertEqual(by_date['2014-01-14']['status'], 'done')

    def test_date_without_fit_does_not_stop_queue(self):
        # на дате ни для одной скважины не подобрались мульты: дата помечается и очередь идёт дальше (ночной запуск не встаёт на одной дате)
        orig = al.AutoLoop._initial_mults
        seen = []

        def initial(s):
            seen.append(s.tag)
            return {} if len(seen) == 1 else orig(s)

        class R(FakeRunner):
            def run(s, case, restart, label, cancel):
                t0 = float((case['steps'][0].end - MODEL_START).days)
                return rsm_for_date(case, t0)
        al.AutoLoop._initial_mults = initial
        try:
            b = al.AutoBatch(self.data, self.work, R(), self.gdis(), self.cfg, pvt(), al.LoopSettings(threshold_pct=2.0, max_iter=6), restart=7)
            st = b.run()
        finally:
            al.AutoLoop._initial_mults = orig
        self.assertEqual(len(seen), 2, seen)                                                     # вторая дата считалась
        self.assertEqual(st['status'], 'done', st)
        self.assertEqual([x['status'] for x in st['dates']], ['failed', 'done'])
        self.assertIn('нет скважин', st['dates'][0]['message'])

    def test_date_without_history_rate_does_not_stop_queue(self):
        # у скважины нет дебита истории до даты ГДИ: она исключается с причиной, очередь идёт дальше (раньше вся очередь вставала на ошибке)
        from schedule_pxg.gdi_adapt import regime_run as rr
        orig = cb_build = al.cb.build_case

        def build(model_data, workdir, start, regimes, *a, **kw):
            if 'W1' in regimes and start == datetime(2014, 1, 14):
                raise rr.NoHistoryError(['W1'])
            return orig(model_data, workdir, start, regimes, *a, **kw)
        al.cb.build_case = build

        class R(FakeRunner):
            def run(s, case, restart, label, cancel):
                t0 = float((case['steps'][0].end - MODEL_START).days)
                return rsm_for_date(case, t0)
        try:
            b = al.AutoBatch(self.data, self.work, R(), self.gdis(), self.cfg, pvt(), al.LoopSettings(threshold_pct=2.0, max_iter=6), restart=7)
            st = b.run()
        finally:
            al.cb.build_case = orig
        self.assertEqual(st['status'], 'done', st)
        by = {x['date']: x for x in st['dates']}
        self.assertEqual(by['2014-01-14']['status'], 'failed')
        self.assertIn('дебита истории', by['2014-01-14'].get('message', '') + str(st.get('stop_reason', '')))
        self.assertEqual(by['2014-01-20']['status'], 'done')

    def test_dates_in_order_one_run_at_a_time_and_resume(self):
        calls = []

        class R(FakeRunner):
            def run(s, case, restart, label, cancel):
                t0 = float((case['steps'][0].end - MODEL_START).days)
                calls.append((label, restart))
                rsm = rsm_for_date(case, t0)
                return rsm
        b = al.AutoBatch(self.data, self.work, R(), self.gdis(), self.cfg, pvt(), al.LoopSettings(threshold_pct=2.0, max_iter=6), restart=7)
        st = b.run()
        self.assertEqual(st['status'], 'done', st)
        self.assertEqual([x['date'] for x in st['dates']], ['2014-01-20', '2014-01-14'])          # от поздних дат к ранним
        self.assertTrue(all(x['status'] == 'done' for x in st['dates']))
        # шаг рестарта: первая (поздняя) дата - ручной, ранняя - из RSM поздней (индекс времени в списке шагов)
        self.assertEqual(calls[0][1], 7)
        later = [c for c in calls if c[1] != 7]
        self.assertTrue(later and all(isinstance(c[1], int) for c in later))          # ранняя дата: шаг из RSM поздней, а не ручной
        n = len(calls)
        # Продолжение не повторяет даты в пределах порога, но возвращает в очередь остальные.
        retry = any(not all(w in x['results'] and x['results'][w]['err'] <= 2.0 for w in x['wells']) for x in st['dates'])
        b2 = al.AutoBatch(self.data, self.work, R(), self.gdis(), self.cfg, pvt(), al.LoopSettings(threshold_pct=2.0), restart=7)
        b2.run()
        self.assertEqual(len(calls) > n, retry)

    def test_missing_restart_for_first_date_is_clear_error(self):
        b = al.AutoBatch(self.data, self.work, FakeRunner(), self.gdis(), self.cfg, pvt())
        st = b.run()
        self.assertEqual(st['status'], 'failed')
        self.assertIn('шаг рестарта', st['stop_reason'])

    def test_restart_step_from_result_log_of_base_model(self):
        # tNavigator 21.3: RESULTS/BASE.job.log - журнал запуска без шагов отчёта, шаги лежат в RESULTS/BASE/result.log
        res = os.path.join(self.src, 'RESULTS')
        os.makedirs(os.path.join(res, 'BASE'))
        with open(os.path.join(res, 'BASE.job.log'), 'w', encoding='utf-8') as f:
            f.write('потоки: 8' + chr(10) + 'количество шагов отчёта : 3' + chr(10))
        with open(os.path.join(res, 'BASE', 'result.log'), 'w', encoding='utf-8') as f:
            f.write(chr(10).join('########### ОТЧЁТ N %d ДЕНЬ %d ДАТА x ###########' % (n, d) for n, d in ((0, 0), (1, 5), (2, 13), (3, 30))))
        b = al.AutoBatch(self.data, self.work, FakeRunner(), self.gdis(), self.cfg, pvt())
        self.assertEqual(b.restart_for(datetime(2014, 1, 14)), 2)         # START модели + 13 дн. = 14.01.2014, последний шаг не позже даты

    def test_dates_after_end_of_model_are_skipped_with_reason(self):
        # модель рассчитана не до всех дат ГДИ: такие даты пропускаются с причиной, очередь не падает
        res = os.path.join(self.src, 'RESULTS')
        os.makedirs(os.path.join(res, 'BASE'))
        with open(os.path.join(res, 'BASE', 'result.log'), 'w', encoding='utf-8') as f:
            f.write(chr(10).join('########### ОТЧЁТ N %d ДЕНЬ %d ДАТА x ###########' % (n, d) for n, d in ((0, 0), (1, 5), (2, 13), (3, 15))))

        class R(FakeRunner):
            def run(s, case, restart, label, cancel):
                t0 = float((case['steps'][0].end - MODEL_START).days)
                return rsm_for_date(case, t0)
        b = al.AutoBatch(self.data, self.work, R(), self.gdis(), self.cfg, pvt(), al.LoopSettings(threshold_pct=2.0, max_iter=6))
        st = b.run()
        self.assertEqual(st['status'], 'done', st)
        by = {x['date']: x for x in st['dates']}
        self.assertEqual(by['2014-01-20']['status'], 'skipped')
        self.assertIn('нет шага рестарта', by['2014-01-20']['message'])
        self.assertEqual(by['2014-01-14']['status'], 'done')
        from schedule_pxg.gdi_adapt import verify
        rows = {(r['well'], r['date']): r for r in verify.build(self.work)}
        r = next(r for r in rows.values() if r['date'] == '2014-01-20')
        self.assertEqual(r['status'], verify.NOT_RUN)
        self.assertIn('нет шага рестарта', r['reason'])

    def test_date_with_unavailable_restart_step_in_results_copy_is_skipped(self):
        # tNavigator: «рестарт с шага N невозможен», в копии RESULTS шаги только до M: дата пропускается, очередь идёт дальше
        class R(FakeRunner):
            def run(s, case, restart, label, cancel):
                t0 = float((case['steps'][0].end - MODEL_START).days)
                if t0 > 15:
                    raise al.NoRestart('у модели нет шага рестарта на эту дату: в копии RESULTS шаги только до 3703, нужен шаг 3883')
                return rsm_for_date(case, t0)
        b = al.AutoBatch(self.data, self.work, R(), self.gdis(), self.cfg, pvt(), al.LoopSettings(threshold_pct=2.0, max_iter=6), restart=7)
        st = b.run()
        self.assertEqual(st['status'], 'done', st)
        by = {x['date']: x for x in st['dates']}
        self.assertEqual(by['2014-01-20']['status'], 'skipped')
        self.assertIn('нужен шаг 3883', by['2014-01-20']['message'])
        self.assertEqual(by['2014-01-14']['status'], 'done')

    def test_default_is_formula_run_plus_two_refinements(self):
        # на уже посчитанных исследованиях лучшей в 87 % случаев была формула: по умолчанию прогон формулы и не более двух доводок
        self.assertEqual(al.LoopSettings().max_iter, 3)

    def test_restart_step_from_saved_maps_meta(self):
        # карты рестарта сохранены не на каждом шаге: берём наибольший сохранённый шаг не позже даты ГДИ, а не отчётный из result.log
        res = os.path.join(self.src, 'RESULTS', 'BASE')
        os.makedirs(res)
        with open(os.path.join(res, 'outsol_ts_maps.meta'), 'w', encoding='ascii', newline='') as f:
            f.write('[properties]\r\n  a = 1\r\n\r\n[timesteps]\r\n  28.03.1978 = 0\r\n  01.01.2026 = 3480\r\n  01.02.2026 = 3508\r\n  01.03.2026 = 3536\r\n\r\n[units]\r\n  x = 1\r\n')
        with open(os.path.join(res, 'result.log'), 'w', encoding='utf-8') as f:
            f.write('########### ОТЧЁТ N 3526 ДЕНЬ 17000 ДАТА x ###########')
        b = al.AutoBatch(self.data, self.work, FakeRunner(), self.gdis(), self.cfg, pvt())
        self.assertEqual(b.restart_for(datetime(2026, 2, 19)), 3508)

    def test_snapshots_for_single_date_uses_well_at_date_keys(self):
        # комплект хранит снимки под ключами «скважина@дата»; цикл одной даты искал их по имени скважины и падал («нет скважин...»)
        g = make_gdi()
        snaps = {'W1@2014-01-14': 'snapW1', 'W2@2013-12-01': 'old'}
        got = al.snapshots_for(snaps, g)
        self.assertEqual(got, {'W1': 'snapW1'})                       # W2: снимок на другую дату не подходит
        self.assertIsNone(al.snapshots_for({'W2@2013-12-01': 'old'}, g))
        self.assertIsNone(al.snapshots_for(None, g))

    def test_formula_accepts_without_model_run(self):
        calls = []

        class R(FakeRunner):
            def run(s, case, restart, label, cancel):
                calls.append(label)
                return FakeRunner.run(s, case, restart, label, cancel)
        # снимки от «комплекта»: формула ГДМ предсказывает депрессию; порог 1e6 % принимает всё без прогонов
        from schedule_pxg.gdi_adapt import regime_run as rr
        from schedule_pxg.gdi_adapt.rsm import parse_rsm
        fr = FakeRunner()
        gd = make_gdi()
        case = cb_case(self)
        rsm_for(case, {})
        series = parse_rsm(os.path.join(self.work, 'BASE.RSM'))
        t0 = float((START - MODEL_START).days)
        snaps = {w: rr.snapshot_from_rsm(series, w, t0) for w in ('W1', 'W2')}
        g = [x for x in gd]
        b = al.AutoBatch(self.data, self.work, R(), g, self.cfg, pvt(), al.LoopSettings(threshold_pct=1e6), restart=7, snapshots=snaps,
                         accept_formula=True, journal=MultJournal(os.path.join(self.tmp.name, 'j.json')))
        st = b.run()
        self.assertEqual(st['status'], 'done', st)
        self.assertEqual(calls, [])
        self.assertEqual(st['dates'][0]['status'], 'accepted')
        self.assertIn('по формуле', st['dates'][0]['results']['W1']['source'])
        self.assertGreater(b.journal.total('W1'), 0)


def cb_case(t):
    from schedule_pxg.gdi_adapt import case_build as cb
    return cb.build_case(t.data, t.work, START, {'W1': [1.0], 'W2': [1.0]}, name='z')


def rsm_for_date(case, t0):
    """RSM подставного симулятора для произвольной даты ГДИ: как rsm_for, но t0 берётся из шагов режимов."""
    import schedule_pxg.gdi_adapt.case_build as cb
    mults = {}
    txt = open(case['include'], encoding='utf-8').read()
    for r in parse_mults(txt):
        if r['pimult'] is not None:
            mults[r['wname']] = mults.get(r['wname'], 1.0) * r['pimult']
    global START
    old = START
    START = case['steps'][0].end.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        rsm_for(case, mults)
    finally:
        START = old
    return os.path.join(os.path.dirname(case['data']), 'BASE.RSM')


def test_response_correction_learns_cross_effects_from_model_runs():
    import pytest
    import math
    import numpy as np

    settings = al.LoopSettings(step_limit=4)
    bounds = ((0.01, 100), (1e-8, 1))
    jacobian = np.array([[-0.8, 0.3], [-0.4, 0.6]])
    base = {'inc': 2.0, 'd': 1e-4}

    def observation(log_change):
        output = jacobian @ np.asarray(log_change)
        return ({'inc': base['inc'] * math.exp(log_change[0]), 'd': base['d'] * math.exp(log_change[1])},
                {'a_model': 2 * math.exp(output[0]), 'b_model': 3 * math.exp(output[1])})

    wanted = np.array([0.2, -0.1])
    targets = jacobian @ wanted
    row = {'a_model': 2, 'b_model': 3, 'a_gdi': 2 * math.exp(targets[0]), 'b_gdi': 3 * math.exp(targets[1])}
    history = [observation([0.3, 0.0]), observation([0.0, 0.2])]
    result = al.response_correction(base, row, history, settings, bounds)
    assert result['inc'] == pytest.approx(base['inc'] * math.exp(wanted[0]))
    assert result['d'] == pytest.approx(base['d'] * math.exp(wanted[1]))


def test_response_stop_distinguishes_flat_curves_from_steady_small_gains():
    def reason(errors, points):
        history = [({'inc': 1.0, 'd': (i + 1) * 1e-5}, {'err': e, 'dp2_model': [100., p]})
                   for i, (e, p) in enumerate(zip(errors, points))]
        return al.stop_by_response(history, al.LoopSettings())
    assert 'отклик' in reason([5, 5, 5], [200, 200, 200])
    assert not reason([5, 5, 5], [200, 210, 220])
    assert not reason([5, 4.99, 4.98, 4.97], [200, 199, 198, 197])
    assert 'ошибка' in reason([5, 6, 8, 7], [200, 210, 220, 215])
