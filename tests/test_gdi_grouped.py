from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from schedule_pxg.gdi_adapt import grouped
from schedule_pxg.gdi_adapt.autoloop import LoopSettings
from test_gdi_adapt_launch import make_model


def day(number):
    return datetime(2014, 1, number)


def study(number, well, *rates):
    return SimpleNamespace(date=day(number), wname=well, q=rates)


def test_groups_use_original_saved_restart_dates():
    studies = [study(10, 'W1', 111), study(14, 'W2', 222), study(30, 'W1', 333)]
    steps = [(5, day(1)), (20, day(30))]
    assert grouped.intervals(studies, steps, 'intervals') == [(steps[1], studies[2:]), (steps[0], studies[:2])]
    assert grouped.intervals(studies, steps, 'full') == [(steps[0], studies)]


def test_group_schedule_preserves_history_and_retries_only_failed_study(tmp_path):
    root = tmp_path / 'model'
    make_model(root)
    model = str(root / 'BASE.DATA')
    settings = LoopSettings(work_min=60)
    studies = {day(10): [study(10, 'W1', 111)], day(14): [study(14, 'W2', 222, 223)]}
    history = root / 'sch_b.inc'
    history.write_text(history.read_text().replace(' 14 JAN', '/\nWEFAC\nW2 0.9 /\n/\nDATES\n 14 JAN'))
    copy_before = history.read_bytes()
    work = str(tmp_path / 'work')
    first = grouped.build_case(model, work, studies, {}, settings, end_date=day(30))
    text = Path(first['include']).read_text()
    assert '111.0' in text and '222.0' in text and '250000.0' in text and 'W2 0.9' in text
    assert 'RPTONLYO' not in text.splitlines()
    assert 'NEXTSTEP' not in text.splitlines()
    assert 'RPTONLY' not in text.splitlines()
    assert '30 JAN' in text and 'W1\tOPEN\tGRAT\t1*\t1*\t1.0' in text
    assert first['study_steps'][day(14)][1].end == day(14).replace(hour=2, minute=30)
    assert text.count('0.0416666667 /') == 3 and text.count('0.0208333333 /') == 3
    assert text.rindex('0.0208333333 /') < text.rindex('250000.0')  # последний отдых до возврата истории

    kept = {(day(10), 'W1'): {'inc': 2, 'd': 3}}
    retry = grouped.build_case(model, work, {day(14): studies[day(14)]}, {}, settings, fixed=kept)
    text = Path(retry['include']).read_text()
    assert '111.0' not in text and '222.0' in text and '30 JAN' not in text
    assert text.index('W2 0.9') < text.index('W1\t2\t/') < text.index('222.0')
    assert history.read_bytes() == copy_before


def test_group_rejects_original_events_inside_test(tmp_path):
    root = tmp_path / 'model'
    make_model(root)
    with pytest.raises(grouped.cb.CaseError, match='перекрывает'):
        grouped.build_case(str(root / 'BASE.DATA'), str(tmp_path / 'work'),
                           {day(29): [study(29, 'W1', 111, 222)]}, {}, LoopSettings(work_min=720))


def test_group_uses_relative_increments_for_repeated_well(tmp_path):
    root = tmp_path / 'model'
    make_model(root)
    studies = {day(10): [study(10, 'W1', 111)], day(14): [study(14, 'W1', 222)]}
    pairs = {(day(10), 'W1'): {'inc': 2, 'd': 3}, (day(14), 'W1'): {'inc': 6, 'd': 4}}
    case = grouped.build_case(str(root / 'BASE.DATA'), str(tmp_path / 'work'), studies, pairs, LoopSettings(work_min=60))
    text = Path(case['include']).read_text()
    assert 'W1\t2\t/' in text and 'W1\t3\t/' in text
    assert 'W1\t3.00000000e+00' in text and 'W1\t4.00000000e+00' in text


@pytest.mark.parametrize(('manual', 'refine', 'invalid', 'mode', 'with_snapshots'), [
    (False, False, False, 'full', False), (True, False, False, 'full', False),
    (False, True, False, 'full', False), (False, True, 2, 'full', False), (False, True, 3, 'full', False),
    (False, False, False, 'full', True), (False, False, False, 'intervals', True),
])
def test_group_batch_continues_after_threshold(tmp_path, monkeypatch, manual, refine, invalid, mode, with_snapshots):
    import json
    import threading

    root = tmp_path / 'model'
    make_model(root)
    meta = root / 'RESULTS' / 'BASE' / 'outsol_ts_maps.meta'
    meta.parent.mkdir(parents=True)
    meta.write_text('[timesteps]\n2014-01-01 = 5\n2014-01-30 = 20\n')
    settings = LoopSettings(work_min=60, max_iter=8 if with_snapshots else 2 if refine else 1, threshold_pct=2 if refine else 10, early_stop_pct=0 if invalid else 2)
    studies = [study(10, 'W1', 111), study(14, 'W2', 222)]
    for item in studies:
        item.wbp, item.bhp, item.a, item.b = [100], [90], 1, 1

    class Cells:
        def __init__(self, model):
            pass

        def read(self, *args):
            return [], 'нет куба'

        def attach(self, snap, *args):
            snap.attached = True

    calls = []

    class Runner:
        def run(self, case, restart, label, cancel):
            calls.append((restart, case['study_steps'], Path(case['include']).read_text()))
            return str(len(calls))

    monkeypatch.setattr(grouped, 'ModelCells', Cells)
    monkeypatch.setattr(grouped, 'parse_rsm', int)
    snap = SimpleNamespace(source='ручной снимок')
    fallback_calls = []
    def fallback(_series, well, *_args):
        fallback_calls.append(well)
        return SimpleNamespace(source='RSM')
    monkeypatch.setattr(grouped.rr, 'snapshot_with_fallback', fallback)
    monkeypatch.setattr(grouped, 'assess_snapshot', lambda *args: ['диагностика'])
    used = []
    def adapt(gdi, snapshot, *_args):
        used.append((gdi.wname, snapshot.source, snapshot.attached))
        return SimpleNamespace(pi_mult=2, d=3)
    monkeypatch.setattr(grouped.al, 'adapt_well', adapt)
    def model_regimes(series, steps, model_start):
        well = steps[0].well
        errors = [25, 5, 4, 3, 3, 3] if with_snapshots else [25, 5.5, 1.5] if refine else [25, 5]
        result = {'t': 1, 'err': errors[-1] if well == 'W1' else errors[series - 1]}
        if invalid and well == 'W2' and series == invalid:
            result.update(q=222, q_model=float('nan'))
        return {well: [result]}

    monkeypatch.setattr(grouped.rr, 'model_regimes', model_regimes)
    monkeypatch.setattr(grouped.rr, 'compare_with_gdi', lambda model, *args: dict(
        err_dp2_pct=model[0]['err'], err_dep_pct=1, p_res_gap=0, dep_model=[1],
        dep_gdi=[1], dp2_gdi=[1900], dp2_model=[2000], a_model=1.1 if refine else 1, b_model=0.8 if refine else 1))
    cfg = SimpleNamespace(max_step_shift_days=30, ab_q_units='10^3 m3/day',
                          bounds_for=lambda well: ((0.1, 10), (0, 10)))
    work = tmp_path / 'work'
    snapshots = {'W2@2014-01-14': snap, 'W2@2014-01-13': SimpleNamespace(source='другая дата')} if with_snapshots else None
    batch = grouped.GroupedBatch(str(root / 'BASE.DATA'), str(work), Runner(), studies, cfg,
                                 None, settings, mode, manual, snapshots=snapshots)
    if refine and not invalid:
        original_replace = Path.replace
        attempts = []

        def transient_lock(path, target):
            attempts.append(path)
            if len(attempts) <= 2:
                raise PermissionError('Windows: файл временно занят')
            return original_replace(path, target)

        monkeypatch.setattr(Path, 'replace', transient_lock)
        monkeypatch.setattr(batch.cancel, 'wait', lambda delay: False)
    if manual:
        pending = threading.Event()
        batch.on_update = lambda state: pending.set() if state['manual_pending'] else None
        thread = threading.Thread(target=batch.run)
        thread.start()
        try:
            assert pending.wait(5)
            assert len(calls) == 1
            assert [(row['date'], row['well']) for row in batch.state['manual_pending']] == [('2014-01-10', 'W1'), ('2014-01-14', 'W2')]
            batch.submit([dict(date='2014-01-10', well='W1', inc=2, d=3), dict(date='2014-01-14', well='W2', inc=4, d=5)])
            thread.join(5)
        finally:
            batch.stop()
            thread.join(5)
    else:
        batch.run()
    assert batch.state['status'] == 'done', batch.state['stop_reason']
    if with_snapshots:
        assert ('W2', 'ручной снимок', True) in used
        assert 'W2' not in fallback_calls and not hasattr(snap, 'attached')
        assert 'W1' in fallback_calls
        assert len(calls) == 6
        assert set(calls[4][1]) == {day(14)}
        assert 'отклик' in batch.state['dates'][0]['message']
        from schedule_pxg.gdi_adapt.verify import build
        assert all('отклик' in r['reason'] for r in build(str(work)))
        assert next(item['results']['W2']['k'] for item in batch.state['dates'] if 'W2' in item['results']) == 3
        return
    assert [call[0] for call in calls] == [5] * (3 if refine else 2)
    assert set(calls[0][1]) == {day(10), day(14)}
    assert set(calls[1][1]) == ({day(14)} if refine and not invalid else {day(10), day(14)})
    assert ('111.0' in calls[1][2]) == (not refine or bool(invalid))
    assert '30 JAN' not in calls[1][2]
    if invalid == 2:
        assert set(calls[2][1]) == {day(10)}  # недостоверную W2 исключили, W1 продолжает подбор
    report = json.loads((work / 'loop_2014-01-14.json').read_text())
    assert report['iterations'][1]['wells']['W2']['err'] == (None if invalid == 2 else 5.5 if refine else 5)
    if invalid:
        assert 'дебит отсутствует' in report['skipped']['W2']
        failed = report['iterations'][invalid - 1]['wells']['W2']
        assert failed['err'] is None
        assert failed['err_dp2'] == (5.5 if invalid == 2 else 1.5)
    if refine and not invalid:
        assert report['iterations'][2]['mults']['W2']['inc'] == pytest.approx(2.2)
        assert report['iterations'][2]['mults']['W2']['d'] == pytest.approx(3.75)
        assert report['iterations'][2]['wells']['W2']['err'] == 1.5
    assert report['iterations'][1]['mults']['W2']['inc'] == (4 if manual else 2)

    from schedule_pxg.gdi_adapt.verify import build

    rows = build(str(work))
    assert rows[0]['status'] == 'настроена'
    if invalid:
        assert 'дебит отсутствует' in rows[1]['reason']
        if invalid == 3:
            assert rows[1]['iteration'] == 1
            assert rows[1]['err_pct'] == 5.5
        return
    assert rows[1]['status'] == 'настроена'
    assert [row['iteration'] for row in rows] == [0, 2 if refine else 1]


def test_report_waits_for_windows_file_lock_and_keeps_complete_result(tmp_path, monkeypatch):
    import json
    import threading

    batch = object.__new__(grouped.GroupedBatch)
    batch.workdir = str(tmp_path)
    batch.state = {'message': 'расчёт'}
    batch.cancel = threading.Event()
    messages = []
    batch._push = lambda **kw: (batch.state.update(kw), messages.append(batch.state.get('message')))
    monkeypatch.setattr(batch.cancel, 'wait', lambda delay: False)
    old_tmp = tmp_path / 'loop_2014-01-10.tmp'
    old_tmp.write_text('прежний результат', encoding='utf-8')
    dest = tmp_path / 'loop_2014-01-10.json'
    dest.write_text('{"old": true}', encoding='utf-8')
    original = Path.replace
    calls = []

    def locked(path, target):
        calls.append(path)
        if len(calls) <= 3:
            assert json.loads(dest.read_text(encoding='utf-8')) == {'old': True}
            raise PermissionError('Windows: файл занят')
        return original(path, target)

    monkeypatch.setattr(Path, 'replace', locked)
    batch._save_report(day(10), {'iterations': [1, 2, 3]})
    assert len(calls) == 4
    assert json.loads(dest.read_text(encoding='utf-8')) == {'iterations': [1, 2, 3]}
    assert old_tmp.read_text(encoding='utf-8') == 'прежний результат'
    assert any('Ожидание доступа' in message for message in messages)
    assert batch.state['message'] == 'расчёт'
    assert 'pending_report' not in batch.state


def test_cancel_during_locked_report_preserves_temporary_result(tmp_path, monkeypatch):
    import json
    import threading

    batch = object.__new__(grouped.GroupedBatch)
    batch.workdir = str(tmp_path)
    batch.state = {'message': 'расчёт'}
    batch.cancel = threading.Event()
    batch._push = lambda **kw: batch.state.update(kw)
    monkeypatch.setattr(batch.cancel, 'wait', lambda delay: True)

    def locked(path, target):
        raise PermissionError('Windows: файл занят')

    monkeypatch.setattr(Path, 'replace', locked)
    with pytest.raises(grouped.al.Cancelled):
        batch._save_report(day(10), {'iterations': [1, 2, 3]})
    saved = Path(batch.state['pending_report'])
    assert json.loads(saved.read_text(encoding='utf-8')) == {'iterations': [1, 2, 3]}
    assert not (tmp_path / 'loop_2014-01-10.json').exists()


def test_group_reapplies_multiplier_after_original_compdat(tmp_path):
    root = tmp_path / 'model'
    make_model(root)
    a = root / 'sch_a.inc'
    a.write_text(a.read_text() + 'COMPDAT\nW1 1 1 1 2 OPEN /\n/\n')
    b = root / 'sch_b.inc'
    b.write_text(b.read_text().replace(' 14 JAN', ' 12 JAN 2014 /\n/\nCOMPDAT\nW1 1 1 1 1 OPEN /\n/\nDATES\n 14 JAN'))
    studies = {day(10): [study(10, 'W1', 111)], day(14): [study(14, 'W1', 222)]}
    pairs = {(day(10), 'W1'): {'inc': 2, 'd': 3}, (day(14), 'W1'): {'inc': 6, 'd': 4}}
    case = grouped.build_case(str(root / 'BASE.DATA'), str(tmp_path / 'work'), studies, pairs, LoopSettings())
    text = Path(case['include']).read_text()
    assert text.index('W1 1 1 1 1 OPEN /') < text.index('W1\t2\t1 1 1 /') < text.index('14 JAN')
    assert text.index('14 JAN') < text.index('W1\t3\t/') < text.index('222.0')
