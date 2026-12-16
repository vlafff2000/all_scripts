"""Тестовый прогон под режимы ГДИ: расписание, SUMMARY, разбор RSM, снимок, сравнение депрессий с ГДИ."""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from schedule_pxg.gdi_adapt import regime_run as rr   # noqa: E402
from schedule_pxg.gdi_adapt.data_patch import scan_dates   # noqa: E402
from schedule_pxg.gdi_adapt.rsm import parse_rsm, value_at   # noqa: E402

SCHED = """DATES
 1 JAN 2014 /
/
WCONHIST
A\tOPEN\tGRAT\t1*\t1*\t100000.0\t1*\t/
B\tOPEN\tGRAT\t1*\t1*\t200000.0\t1*\t/
/
DATES
 13 JAN 2014 /
 14 JAN 2014 /
 20 JAN 2014 /
/
WCONHIST
A\tOPEN\tGRAT\t1*\t1*\t999.0\t1*\t/
/
"""
START = datetime(2014, 1, 14)


class TestSchedule(unittest.TestCase):
    def test_explicitly_opens_only_tested_well_after_global_shutdown(self):
        text, _, _ = rr.build_test_schedule(SCHED, START, {'A': [300000, 400000, 500000]},
                                            extra_lines=['WELOPEN', "'*' SHUT /", '/'])
        # Упрощённая модель версии, где WCONHIST меняет контроль, но не отменяет WELOPEN SHUT.
        # Проверяем состояние до каждого TSTEP: работа, отдых, работа, отдых, работа, отдых.
        current, block, at_steps = {'A': 'OPEN', 'B': 'OPEN'}, '', []
        for raw in text.splitlines():
            line = raw.strip()
            if line in ('WELOPEN', 'WCONHIST', 'WCONINJH', 'TSTEP'):
                block = line
            elif line == '/':
                block = ''
            elif block == 'WELOPEN' and line.endswith('/'):
                fields = line.rstrip('/').split()
                well, status = fields[0].strip("'\""), fields[1]
                self.assertEqual(len(fields), 2)  # без координат: не открываем перфорации
                for name in current:
                    if well in ('*', name):
                        current[name] = status
            elif block == 'TSTEP' and line.endswith('/'):
                at_steps.append(dict(current))
                block = ''
        self.assertEqual([x['A'] for x in at_steps], ['OPEN', 'SHUT'] * 3)
        self.assertEqual([x['B'] for x in at_steps], ['SHUT'] * 6)
        self.assertEqual(current['A'], 'SHUT')  # исходное состояние после '*' SHUT

    def test_preserves_other_wells_controls_on_gdi_date(self):
        schedule = SCHED.replace(' 14 JAN 2014 /\n 20 JAN 2014 /\n/',
            ' 14 JAN 2014 /\n/\nWCONHIST\nA OPEN GRAT 2* 120000 /\nB OPEN GRAT 2* 220000 /\n/\n'
            'WCONINJH\nC GAS OPEN 50000 /\n/\nDATES\n 20 JAN 2014 /\n/')
        text, _, rep = rr.build_test_schedule(schedule, START, {'A': [300000, 400000]})
        self.assertIn('B OPEN GRAT 2* 220000 /', text)
        self.assertIn('C GAS OPEN 50000 /', text)
        self.assertLess(text.index('B OPEN GRAT 2* 220000 /'), text.index('300000.0'))
        self.assertLess(text.index('C GAS OPEN 50000 /'), text.index('300000.0'))
        self.assertEqual(rep['hist_rates']['A'], 120000)
        self.assertIn('A\tOPEN\tGRAT\t1*\t1*\t120000.0', text)
        self.assertNotIn('B\tSHUT', text)
        self.assertNotIn('C\tSHUT', text)
        # Упрощённое исполнение команд расписания: проверяем состояние B на каждом шаге,
        # включая остановки A, а не только наличие строки в файле.
        block, state, observed = None, {}, []
        for raw in text.splitlines():
            line = raw.strip()
            if line in ('WCONHIST', 'WCONINJH', 'WELOPEN', 'TSTEP'):
                block = line
            elif line == '/':
                block = None
            elif block == 'WCONHIST' and line and not line.startswith('--'):
                words = rr._expand_repeats(line.replace('/', '').split())
                if len(words) >= 6:
                    state[words[0]] = (words[1], float(words[5]))
            elif block == 'WELOPEN' and line and not line.startswith('--'):
                words = line.replace('/', '').split()
                if words and words[0] in state:
                    state[words[0]] = (words[1], state[words[0]][1])
            elif block == 'TSTEP' and line.endswith('/'):
                observed.append(state['B'])
                block = None
        self.assertEqual(observed, [('OPEN', 220000)] * 4)

    def test_mid_block_date_does_not_apply_later_events(self):
        self.assertEqual(rr.events_on_date(SCHED, START), [])

    def test_tested_well_returns_to_shut_status_after_gdi(self):
        schedule = SCHED.replace(' 14 JAN 2014 /\n 20 JAN 2014 /\n/',
            ' 14 JAN 2014 /\n/\nWELOPEN\nA SHUT /\n/\nDATES\n 20 JAN 2014 /\n/')
        text, _, _ = rr.build_test_schedule(schedule, START, {'A': [300000]})
        tail = text[text.rindex('WCONHIST'):]
        self.assertIn('A\tSHUT\tGRAT\t1*\t1*\t100000.0', tail)

    def test_rejects_timestep_embedded_on_gdi_date(self):
        with self.assertRaisesRegex(ValueError, 'невозможно безопасно|Невозможно безопасно'):
            rr.build_test_schedule(SCHED.replace(' 14 JAN 2014 /\n 20 JAN 2014 /',
                ' 14 JAN 2014 /\n/\nTSTEP\n 1 /\nDATES\n 20 JAN 2014 /'), START, {'A': [300000]})
    def test_cut_drops_start_date_and_later_blocks_stay_closed(self):
        txt = '\n'.join(rr.cut_schedule(SCHED, START))
        self.assertIn('13 JAN 2014', txt)
        self.assertNotIn('14 JAN', txt)
        self.assertNotIn('999.0', txt)
        self.assertEqual(txt.count('DATES'), 2)
        self.assertEqual(len(scan_dates(txt.split('\n'))), 2)          # блоки закрыты

    def test_regimes_then_history_restored(self):
        text, steps, rep = rr.build_test_schedule(SCHED, START, {'A': [300000.0, 400000.0], 'B': [250000.0]}, [('A', 2.5, 1e-5)])
        self.assertEqual(rep['hist_rates'], {'A': 100000.0, 'B': 200000.0})
        self.assertEqual([(s.well, s.k, s.q, s.end) for s in steps], [('A', 0, 300000.0, datetime(2014, 1, 14, 1)), ('B', 0, 250000.0, datetime(2014, 1, 14, 1)), ('A', 1, 400000.0, datetime(2014, 1, 14, 2, 30))])
        self.assertIn('WPIMULT\nA\t2.5\t/', text)
        self.assertIn('WDFAC\nA\t1.00000000e-05\t/', text)
        self.assertLess(text.index('WPIMULT'), text.index('300000.0'))     # мульт - до первого режима, на той же дате
        # B после своего режима возвращается к истории 200000, A после двух - к 100000
        self.assertIn('15 JAN 2014\t/', text)
        self.assertEqual(text.count('200000.0'), 2)                        # исходная строка до даты ГДИ и возврат истории после режима
        self.assertTrue(text.rstrip().split('\n')[-1].startswith('-- GDM-ADAPT'))
        self.assertEqual(len(scan_dates(text.split('\n'))), 4)

    def test_report_lists_work_substeps_and_rest(self):
        _, steps, _ = rr.build_test_schedule(SCHED, START, {'A': [300000, 400000], 'B': [250000]},
                                             work_min=60, rest_min=30, work_steps=2)
        report = rr.report_schedule(steps)
        self.assertEqual([(r['step'], r['mode'], r['phase'], r['sample']) for r in report['A']],
                         [(1, 1, 'work', False), (2, 1, 'work', True), (3, 1, 'rest', False),
                          (4, 2, 'work', False), (5, 2, 'work', True), (6, 2, 'rest', False)])
        self.assertEqual(report['A'][4]['end'], '2014-01-14T02:30:00')
        self.assertEqual(report['A'][2]['q'], 0)
        self.assertEqual(len(report['B']), 3)

    def test_timed_regimes_work_and_shut_via_tstep(self):
        # режим как при реальном ГДИ: час работы на дебите режима, 30 минут остановки (WELOPEN SHUT), затем следующий режим
        text, steps, rep = rr.build_test_schedule(SCHED, START, {'A': [300000.0, 400000.0], 'B': [250000.0]}, None,
                                                  work_min=60, rest_min=30)
        self.assertEqual([(s.well, s.k, s.end) for s in steps],
                         [('A', 0, datetime(2014, 1, 14, 1, 0)), ('B', 0, datetime(2014, 1, 14, 1, 0)), ('A', 1, datetime(2014, 1, 14, 2, 30))])
        self.assertEqual(text.split('\n').count('TSTEP'), 4)                           # работа и остановка после каждого режима
        self.assertIn('0.0416666667', text)
        self.assertIn('0.0208333333', text)
        self.assertNotIn('NEXTSTEP', text.splitlines())
        self.assertIn('WELOPEN', text)
        self.assertIn('A\tSHUT', text)
        self.assertNotIn('RPTONLYO', text.splitlines())
        self.assertNotIn('RPTONLY', text.splitlines())
        # внутри блока режимов нет дат, кроме даты ГДИ и закрывающей
        self.assertEqual(len(scan_dates(text.split('\n'))), 4)
        self.assertLess(text.index('300000.0'), text.index('TSTEP'))
        # история возвращается у обеих скважин в конце блока
        tail = text[text.rindex('\nTSTEP\n'):]
        self.assertIn('100000.0', tail)
        self.assertIn('200000.0', tail)

    def test_work_steps_split_regime_into_hourly_tsteps(self):
        # Час работы делится на три шага; общее время режима не увеличивается.
        text, steps, _ = rr.build_test_schedule(SCHED, START, {'A': [300000.0, 400000.0]}, None, work_min=60, rest_min=30, work_steps=3)
        self.assertEqual([(s.k, s.end) for s in steps], [(0, datetime(2014, 1, 14, 1, 0)), (1, datetime(2014, 1, 14, 2, 30))])
        self.assertEqual(text.split('\n').count('TSTEP'), 3 + 1 + 3 + 1)
        self.assertNotIn('NEXTSTEP', text.splitlines())
        self.assertIn('0.0138888889', text)  # 20 минут
        self.assertEqual(text.count('300000.0'), 1)                                    # WCONHIST режима пишется один раз

    def test_preserve_original_summary_options(self):
        text, _, _ = rr.build_test_schedule(SCHED, START, {'A': [300000.0]}, extra_lines=['RPTONLY'])
        lines = text.splitlines()
        assert lines.index('RPTONLY') < lines.index('TSTEP')
        assert 'RPTONLYO' not in lines

    def test_model_regimes_reads_fractional_days(self):
        # реальный RSM (tNavigator 22.3): время с двумя знаками, округлено вниз: ожидаемые 0.0417, 0.1042, 0.1667, 0.2292, 0.2917 сут
        # печатаются как .04, .10, .16, .22, .29, остановки (.06, .12, .18, .25) стоят между ними
        ms = datetime(2014, 1, 1)
        ends = [(0, 60), (1, 150), (2, 240), (3, 330), (4, 420)]
        steps = [rr.RegimeStep('A', k, float(k), datetime(2014, 1, 14) + timedelta(minutes=m)) for k, m in ends]
        t0 = 13.0
        offs = [0.0, .04, .06, .10, .12, .16, .18, .22, .25, .29, 1.0]
        ts = np.array([t0 + o for o in offs])
        wbhp = np.array([80, 70, 0, 71, 0, 72, 0, 73, 0, 74, 80], float)
        series = {('WBHP', 'A'): (ts, wbhp), ('WBP', 'A'): (ts, np.full(len(ts), 90.0)),
                  ('WGPR', 'A'): (ts, np.full(len(ts), 100000.0))}
        mr = rr.model_regimes(series, steps, ms)
        self.assertEqual([round(r['dep'], 6) for r in mr['A']], [20.0, 19.0, 18.0, 17.0, 16.0])

    def test_p_res_gap_ignores_a_regime_without_model_point(self):
        # режим без модельной точки (NaN) не должен обнулять разрыв Pпл по всей скважине
        rows = [{'k': 0, 'q': 1e5, 't': 1.0, 'wbhp': 70.0, 'wbp': 90.0, 'dep': 20.0},
                {'k': 1, 'q': 2e5, 't': 2.0, 'wbhp': float('nan'), 'wbp': float('nan'), 'dep': float('nan')}]
        c = rr.compare_with_gdi(rows, [92.0, 92.0], [70.0, 68.0])
        self.assertAlmostEqual(c['p_res_gap'], -2.0)

    def test_dp2_of_model_uses_its_own_pressures(self):
        # ΔP² модели — по её собственным Pпл и Pзаб: при Pпл ниже на 12 бар и той же депрессии кривая ΔP² не совпадает с ГДИ
        # (цель адаптации — индикаторная кривая, а не депрессия)
        rows = [{'k': 0, 'q': 1e5, 't': 1.0, 'wbhp': 57.0, 'wbp': 60.0, 'dep': 3.0},
                {'k': 1, 'q': 2e5, 't': 2.0, 'wbhp': 54.0, 'wbp': 60.0, 'dep': 6.0}]
        c = rr.compare_with_gdi(rows, [72.0, 72.0], [69.0, 66.0])
        self.assertAlmostEqual(c['err_dep_pct'], 0.0, places=6)
        self.assertGreater(c['err_dp2_pct'], 10.0)
        np.testing.assert_allclose(c['dp2_model'], [60.0 ** 2 - 57.0 ** 2, 60.0 ** 2 - 54.0 ** 2])

    def test_no_history_rate_is_error(self):
        with self.assertRaises(ValueError):
            rr.build_test_schedule(SCHED, START, {'Z': [1.0]})

    def test_rebuild_is_idempotent(self):
        a, _, _ = rr.build_test_schedule(SCHED, START, {'A': [1.0]})
        b, _, _ = rr.build_test_schedule(a, START, {'A': [1.0]})        # прежний тестовый блок не удваивается
        self.assertEqual(a, b)

    def test_include_and_summary(self):
        d = "SUMMARY\nALL\n/\nSCHEDULE\nINCLUDE\n'Sch_trunc.INC' /\nEND\n"
        s = rr.replace_include(rr.set_summary(d, rr.summary_block(['1', '2'])), 'sch_trunc.inc', 'sch_t1.inc')
        self.assertIn("'sch_t1.inc'", s)
        self.assertNotIn('ALL', s)
        self.assertIn('WGPR\n/', s)  # все скважины
        self.assertIn('CTFAC\n1* /\n/', s)  # все скважины и их соединения
        self.assertNotIn("'1'", s)
        self.assertNotIn("'2'", s)
        self.assertNotIn('COPR', s.splitlines())
        self.assertIn('CWPR', s.splitlines())
        self.assertIn('SUMMARY\n', s)
        self.assertNotIn('RPTONLYO', s.splitlines())
        with self.assertRaises(ValueError):
            rr.replace_include(d, 'nope.inc', 'x')


def make_rsm(path):
    """Два блока: скважинные векторы (WGPR со шкалой *10**3) и соединения одной скважины."""
    def row(*v):
        return ' ' + ''.join(f'{x:<13}' for x in v)
    sep = ' ' + '-' * 127
    t = [0.0, 13076.0, 13077.0]
    out = ['1', sep, ' SUMMARY OF RUN BASE', sep,
           row('TIME', 'WBHP', 'WBP', 'WGPR'), row('DAYS', 'BARS', 'BARS', 'SM3/DAY'), row('', '', '', '*10**3'),
           row('', '295', '295', '295'), sep]
    for ti, b, p, q in zip(t, [70, 65.0, 60.0], [80, 79.0, 78.5], [0, 346.43, 530.0]):
        out.append(row(ti, b, p, q))
    out += ['', '1', sep, ' SUMMARY OF RUN BASE', sep,
            row('TIME', 'CEKH', 'CEKH', 'CTFAC', 'CTFAC', 'CGPR', 'CGPR', 'CDRD', 'CDRD', 'CDFAC', 'CDFAC', 'CPR', 'CPR'),
            row('DAYS', '', '', 'CP.RM3/D', 'CP.RM3/D', 'SM3/DAY', 'SM3/DAY', 'BARS', 'BARS', '', '', 'BARS', 'BARS'),
            row('', '*10**3', '*10**3', '', '', '*10**3', '*10**3', '', '', '', '', '', ''),
            row('', '295', '295', '295', '295', '295', '295', '295', '295', '295', '295', '295', '295'),
            row('', '1 1 4', '1 1 5', '1 1 4', '1 1 5', '1 1 4', '1 1 5', '1 1 4', '1 1 5', '1 1 4', '1 1 5', '1 1 4', '1 1 5'), sep]
    for ti in t:
        out.append(row(ti, 1.5, 2.0, 17.0, 25.0, 100.0, 246.43, 13.0, 12.0, 0.0005, 0.0004, 78.0, 77.0))
    with open(path, 'w', encoding='latin-1') as f:
        f.write('\n'.join(out) + '\n')


class TestResults(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rsm = os.path.join(self.tmp.name, 'BASE.RSM')
        make_rsm(self.rsm)
        self.s = parse_rsm(self.rsm)

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_scale_and_keys(self):
        self.assertAlmostEqual(value_at(self.s[('WGPR', '295')], 13076.0), 346430.0)      # шкала *10**3 применена
        self.assertAlmostEqual(value_at(self.s[('CEKH', '295', '1 1 5')], 13076.0), 2000.0)
        self.assertAlmostEqual(value_at(self.s[('WBP', '295')], 13077.0), 78.5)
        self.assertTrue(np.isnan(value_at(self.s[('WBP', '295')], 5.0)))
        only = parse_rsm(self.rsm, vectors=['WBHP'], wells=['295'])
        self.assertEqual(list(only), [('WBHP', '295')])

    def test_conflicting_rounded_time_is_not_mistaken_for_shutdown(self):
        def row(*v):
            return ' ' + ''.join(f'{x:<13}' for x in v)
        sep = ' ' + '-' * 70
        with open(self.rsm, 'w') as f:
            f.write('\n'.join(['1', sep, ' SUMMARY OF RUN BASE', sep,
                               row('TIME', 'WBHP', 'WBP', 'WGPR'), row('DAYS', 'BARS', 'BARS', 'SM3/DAY'),
                               row('', 'A', 'A', 'A'), sep,
                               row('13.04', '70', '80', '100000'), row('13.04', '80', '80', '0'), '']))
        series = parse_rsm(self.rsm)
        step = rr.RegimeStep('A', 0, 100000, datetime(2014, 1, 14, 1))
        with self.assertRaisesRegex(ValueError, 'одинаковым округлённым временем'):
            rr.model_regimes(series, [step], datetime(2014, 1, 1))

    def test_missing_wgpr_does_not_substitute_requested_rate(self):
        series = {k: v for k, v in self.s.items() if k[0] != 'WGPR'}
        step = rr.RegimeStep('295', 0, 530000, datetime(2014, 1, 15))
        with self.assertRaisesRegex(ValueError, 'нет WGPR'):
            rr.model_regimes(series, [step], datetime(1978, 3, 28))

    def test_rsm_times_only_first_block(self):
        from schedule_pxg.gdi_adapt.rsm import rsm_times
        self.assertEqual(rsm_times(self.rsm), [0.0, 13076.0, 13077.0])          # время следующего блока («1») в список не попадает

    def test_snapshot_restores_inflow_denominator(self):
        snap = rr.snapshot_from_rsm(self.s, '295', 13076.0)
        self.assertEqual(snap.n_perf, 2)
        self.assertAlmostEqual(float(snap.cbp[0]), 78.0)
        num = 2 * 0.00852702 * np.pi * snap.cekh
        denum = np.log(snap.cefr / snap.cdiam * 2.0)
        np.testing.assert_allclose(denum, num / snap.ctfac, rtol=1e-9)                      # знаменатель притока восстановлен точно
        with self.assertRaises(ValueError):
            rr.snapshot_from_rsm(self.s, '999', 13076.0)

    def test_snapshot_falls_back_to_regime_end_when_well_idle_at_start(self):
        # на старте даты ГДИ скважина в модели ещё не добывает (до записи даты ГДИ - закачка/остановка): снимок берём на конце режима
        t_idle = 5.0
        with self.assertRaises(ValueError):
            rr.snapshot_from_rsm(self.s, '295', t_idle)
        snap = rr.snapshot_with_fallback(self.s, '295', t_idle, [13076.0])
        self.assertEqual(snap.n_perf, 2)
        with self.assertRaises(ValueError):
            rr.snapshot_with_fallback(self.s, '295', t_idle, [6.0])

    def test_history_rate_with_repeated_defaults(self):
        # «228 OPEN GRAT 2* 108750 /»: нефть и вода по умолчанию записаны одним токеном «2*», дебит газа - 6-е поле
        lines = ['WCONHIST', "228 OPEN GRAT 2* 108750 /", "71 OPEN GRAT 1* 1* 3296.9 /", '/']
        self.assertEqual(rr.last_hist_gas_rates(lines, ['228', '71']), {'228': 108750.0, '71': 3296.9})

    def test_model_depression_and_comparison(self):
        steps = [rr.RegimeStep('295', 0, 530000.0, datetime(1978, 3, 28) + (datetime(2014, 1, 15) - datetime(1978, 3, 28)))]
        mr = rr.model_regimes(self.s, steps, datetime(1978, 3, 28))
        self.assertAlmostEqual(mr['295'][0]['dep'], 18.5)                                   # Pпл 78.5 - Pзаб 60
        c = rr.compare_with_gdi(mr['295'], [80.0], [61.5])
        self.assertAlmostEqual(c['dep_gdi'][0], 18.5)
        self.assertAlmostEqual(c['err_dep_pct'], 0.0)
        self.assertAlmostEqual(c['p_res_gap'], -1.5)


if __name__ == '__main__':
    unittest.main()
