"""Автоопределение для кнопки «Запустить адаптацию»: модель рядом с результатами, сохранённое приоритетнее найденного."""
import os
import pytest
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from schedule_pxg import adapt_loop   # noqa: E402


def _model(root):
    os.makedirs(os.path.join(root, 'RESULTS', 'BASE'))
    for n in ('OTHER.DATA', 'BASE.DATA'):
        open(os.path.join(root, n), 'w').write('x')
    open(os.path.join(root, 'RESULTS', 'BASE', 'BASE.UNRST'), 'w').write('x')
    open(os.path.join(root, 'RESULTS', 'x.bin'), 'wb').write(b'0' * 2048)
    return root


def test_find_data_prefers_name_of_results_and_climbs():
    with tempfile.TemporaryDirectory() as d:
        root = _model(os.path.join(d, 'm'))
        got = adapt_loop._find_data(os.path.join(root, 'RESULTS', 'BASE', 'BASE.UNRST'))
        assert os.path.basename(got) == 'BASE.DATA'                        # совпадает с именем результатов, а не первый по алфавиту
        assert adapt_loop._find_data(os.path.join(d, 'nothing')) == ''
        assert adapt_loop._find_data('') == ''


def test_defaults_auto_and_saved_wins():
    with tempfile.TemporaryDirectory() as d:
        root = _model(os.path.join(d, 'm'))
        p = SimpleNamespace(adapt={'scenario': 's'}, results={'s': os.path.join(root, 'RESULTS', 'BASE', 'BASE.UNRST')})
        a = adapt_loop.defaults(p, os.path.join(d, 'project'))
        assert a['model'].endswith('BASE.DATA')
        assert a['workdir'] == os.path.join(root, 'Schedule', 'BASE', 'gdi_runs')
        assert a['work_exists'] is False and a['free_gb'] and a['free_gb'] > 0
        p.adapt = {'scenario': 's', 'tnav': {'model': 'Z:/my.data', 'workdir': 'Z:/w', 'exe': 'Z:/t.exe'}}
        b = adapt_loop.defaults(p, d)
        assert (b['model'], b['workdir'], b['exe']) == ('Z:/my.data', 'Z:/w', 'Z:/t.exe')


def test_defaults_use_the_data_file_selected_in_results(tmp_path):
    root = _model(str(tmp_path / 'model'))
    deck = os.path.join(root, 'OTHER.DATA')
    old_result = os.path.join(root, 'RESULTS', 'BASE', 'BASE.UNRST')
    p = SimpleNamespace(adapt={}, results={'s': old_result}, models={'selected': [deck]})
    assert adapt_loop.defaults(p, str(tmp_path))['model'] == deck
    assert adapt_loop._find_data(deck) == deck
    assert adapt_loop._find_data(os.path.join(root, 'missing.data')) == ''


def test_start_requires_something_clear_when_nothing_found():
    import pytest
    p = SimpleNamespace(adapt={}, results={})
    with pytest.raises(ValueError, match='tNavigator|модели'):
        adapt_loop.start(p, tempfile.gettempdir(), {}, SimpleNamespace(), None)


@pytest.mark.parametrize('mode', ['dates', 'intervals', 'full'])
@pytest.mark.parametrize('old_work_min', [None, 0])
def test_start_passes_selected_snapshots_and_uses_hourly_regimes(tmp_path, monkeypatch, mode, old_work_min):
    from dataclasses import dataclass
    from datetime import datetime
    from schedule_pxg.gdi_adapt import grouped, model_phases

    @dataclass
    class Study:
        wname: str
        date: datetime

    model = tmp_path / 'BASE.DATA'
    executable = tmp_path / 'tNavigator-con'
    model.write_text('model')
    executable.write_text('executable')
    work = tmp_path / 'work'
    selected = {'W1@2024-01-10': object()}
    seen = {}

    class Loop:
        def __init__(self, *args, **kwargs):
            seen.update(kwargs)
            seen['settings'] = args[6]
            if mode == 'dates':
                seen['snapshots'] = args[9]
            self.workdir = str(work)
            self.state = {'status': 'idle'}

    class Thread:
        def __init__(self, **kwargs):
            pass
        def start(self):
            pass

    project = SimpleNamespace(adapt={}, save=lambda folder: None)
    cfg = SimpleNamespace(all_dates=False, dep_criterion_for=lambda well: ('dp2', None))
    monkeypatch.setattr(adapt_loop, 'defaults', lambda *_: {'exe': str(executable), 'model': str(model), 'workdir': str(work)})
    monkeypatch.setattr(adapt_loop, 'chosen_for_kit', lambda *_: [('W1', Study('W1', datetime(2024, 1, 10)))])
    monkeypatch.setattr(adapt_loop.tnav_run, 'exe_problem', lambda *_: None)
    monkeypatch.setattr(adapt_loop.tnav_run, 'gpu_plan', lambda *_: {'use': False, 'note': ''})
    monkeypatch.setattr(model_phases, 'model_pvt', lambda *args, **kwargs: None)
    monkeypatch.setattr(adapt_loop.gdi_runs, 'find_snapshots', lambda path: path)
    monkeypatch.setattr(adapt_loop, 'load_snapshots', lambda path: selected)
    monkeypatch.setattr(grouped, 'GroupedBatch', Loop)
    monkeypatch.setattr(adapt_loop.autoloop, 'AutoBatch', Loop)
    monkeypatch.setattr(adapt_loop.threading, 'Thread', Thread)
    try:
        adapt_loop.start(project, str(tmp_path), {'run_mode': mode, 'snapshots': 'manual.pkl', 'work_min': old_work_min}, None, cfg)
        assert seen['snapshots'] is selected
        assert seen['settings'].work_min == 60 and seen['settings'].rest_min == 30
        assert project.adapt['tnav']['snapshots'] == 'manual.pkl'
    finally:
        adapt_loop.LOOPS.clear()


class TestBatchIncludeOneDate:
    DATES = [{'date': '2013-01-16', 'results': {'228': {'inc': 1.5, 'd': 1e-5}}},
             {'date': '2025-12-04', 'results': {'341': {'inc': 0.8, 'd': None}, '36': {'inc': 2.0, 'd': 2e-5}}}]

    def test_one_date_puts_all_mults_in_one_block(self):
        from schedule_pxg import adapt_loop
        lines, n = adapt_loop.batch_include_lines(self.DATES, '2012-01-01')
        text = '\n'.join(lines)
        assert n == 3
        assert text.count("DATES") == 1                                 # один блок на одну дату
        assert '01 JAN 2012' in text
        for w in ('228', '341', '36'):
            assert w in text
        per_date, n2 = adapt_loop.batch_include_lines(self.DATES)
        assert "\n".join(per_date).count("DATES") == 2                  # без даты - как раньше, по датам ГДИ
        with pytest.raises(ValueError):
            adapt_loop.batch_include_lines(self.DATES, '01.01.2012')


def test_results_stay_visible_after_restart_of_the_program():
    # после перезапуска ГДМ словарь циклов пуст: очередь и результаты дат должны читаться с диска, а не пропадать
    import json
    adapt_loop.LOOPS.clear()
    with tempfile.TemporaryDirectory() as d:
        work = os.path.join(d, 'adapt_work')
        os.makedirs(work)
        json.dump({'status': 'running', 'message': 'идёт', 'stop_reason': '', 'started': 0.0,
                   'dates': [{'date': '2026-02-13', 'wells': ['162'], 'status': 'done', 'runs': 3, 'results': {'162': {'err': 5.7}}}]},
                  open(os.path.join(work, 'batch.json'), 'w', encoding='utf-8'))
        json.dump({'status': 'done', 'date': '2026-02-13', 'iterations': [{'k': 1}]}, open(os.path.join(work, 'loop_2026-02-13.json'), 'w', encoding='utf-8'))
        p = SimpleNamespace(adapt={'tnav': {'workdir': work}}, results={})
        try:
            loops = adapt_loop.info(p, d)['loops']
            assert len(loops) == 1 and loops[0]['batch']
            s = adapt_loop.status(loops[0]['id'])
            assert s['dates'][0]['results']['162']['err'] == 5.7
            assert s['status'] == 'cancelled'                               # расчёт при перезапуске прервался: опрос «идёт» не нужен
            assert adapt_loop.status(loops[0]['id'], '2026-02-13')['iterations'] == [{'k': 1}]
            assert adapt_loop.stop(loops[0]['id']) == {'ok': True}          # остановка восстановленной записи ничего не ломает
        finally:
            adapt_loop.LOOPS.clear()


def test_excel_exports_all_dates_and_live_charts(tmp_path, monkeypatch):
    import io
    from openpyxl import load_workbook
    from starlette.testclient import TestClient
    from schedule_pxg import api

    work = tmp_path / 'work'
    work.mkdir()
    states = []
    for date, rate in [('2024-01-01', 1000), ('2025-01-01', 2000)]:
        state = {'status': 'done', 'date': date, 'wells': ['1'], 'thresholds': {'1': 10}, 'metric': 'dp2',
                 'iterations': [
                     {'k': 0, 'wells': {'1': {'q': [rate], 'err': 20, 'a_gdi': 1, 'b_gdi': 2, 'a_model': 3, 'b_model': 4}}, 'mults': {}},
                     {'k': 1, 'wells': {'1': {'q': [rate], 'err': 5, 'a_gdi': 1, 'b_gdi': 2, 'a_model': 1, 'b_model': 2}}, 'mults': {'1': {'inc': 1.2, 'd': .001, 'skin_delta': -0.75}}}]}
        states.append(state)
        import json
        (work / ('loop_' + date + '.json')).write_text(json.dumps(state), encoding='utf-8')
    class Batch:
        state = {'status': 'done', 'dates': [{'date': s['date']} for s in states]}
        workdir = str(work)
        loop = None
    monkeypatch.setitem(adapt_loop.LOOPS, 'test-export', {'batch': True, 'loop': Batch(), 'runner': None, 'jobs': []})
    response = TestClient(api.build_app()).get('/api/adapt/loop/excel?id=test-export')
    assert response.status_code == 200
    wb = load_workbook(io.BytesIO(response.content))
    assert wb['Все итерации'].max_row == 5
    assert wb['Все итерации']['Z3'].value == -0.75
    assert 'Данные!Z:Z' in wb['Обзор']['K7'].value
    dashboard = wb['Обзор']
    assert len(dashboard._charts) == 4
    assert {v.formula1 for v in dashboard.data_validations.dataValidation} == {'LoopStudies', 'LoopIterations'}
    assert dashboard['A6'].value.startswith('=IFERROR')
    assert dashboard['A7'].value.startswith('=IFERROR')
    assert 'MATCH(Обзор!$J$1' in wb['Расчёт графиков']['E2'].value
    assert dashboard['B1'].value.startswith('1 ·')
    assert dashboard['B1'].font.sz >= 16
    assert dashboard['E7'].number_format == '0.000'
    assert dashboard['I1'].value.startswith('=IFERROR(MATCH(B1,')
    import zipfile
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert not any(path.endswith('.vml') for path in archive.namelist())
        for chart in ('xl/charts/chart1.xml', 'xl/charts/chart2.xml'):
            assert b'<c:plotVisOnly val="1"/>' not in archive.read(chart)
    assert len(wb['Выбор']['A']) == 2

    excel = TestClient(api.build_app()).get('/api/adapt/loop/excel?id=test-export&format=excel')
    assert excel.status_code == 200
    assert excel.headers['content-type'].startswith('application/vnd.ms-excel.sheet.macroEnabled.12')
    assert 'adaptation_iterations.xlsm' in excel.headers['content-disposition']
    with zipfile.ZipFile(io.BytesIO(excel.content)) as archive:
        assert 'xl/vbaProject.bin' in archive.namelist()
        controls = archive.read('xl/drawings/vmlDrawing1.vml')
        assert b'[0]!PrevStudy' in controls and b'[0]!NextStudy' in controls

    from schedule_pxg.gdi_adapt import excel_calc
    monkeypatch.setattr(excel_calc, 'calc_workbook', lambda states: b'calc-document')
    calc = TestClient(api.build_app()).get('/api/adapt/loop/excel?id=test-export&format=calc')
    assert calc.status_code == 200 and calc.content == b'calc-document'
    assert calc.headers['content-type'].startswith('application/vnd.oasis.opendocument.spreadsheet')
    assert 'adaptation_iterations.ods' in calc.headers['content-disposition']


def test_restart_copy_refreshes_same_size_after_test_run(tmp_path):
    from schedule_pxg.gdi_adapt import case_build

    src = tmp_path / 'model'
    work = src / 'Schedule' / 'BASE' / 'gdi_runs'
    original = src / 'RESULTS' / 'BASE'
    original.mkdir(parents=True)
    restart = original / 'result.UNRST'
    restart.write_bytes(b'base')
    meta = original / 'outsol_ts_maps.meta'
    meta.write_text('[timesteps]\n2025-01-01 = 3\n2025-03-01 = 7\n')
    assert case_build.last_saved_restart(str(src), 'BASE.DATA')[0] == 7
    case_build.ensure_results(str(src), str(work), min_free_gb=0, data_name='BASE.DATA')
    copy = work / 'RESULTS' / 'BASE' / restart.name
    copy.write_bytes(b'test')
    os.utime(copy, ns=(copy.stat().st_atime_ns, restart.stat().st_mtime_ns + 1_000_000_000))
    case_build.ensure_results(str(src), str(work), min_free_gb=0, data_name='BASE.DATA')
    assert copy.read_bytes() == restart.read_bytes() == b'base'
    calls = []
    case_build.ensure_results(str(src), str(work), progress=lambda *args: calls.append(args), min_free_gb=0, data_name='BASE.DATA')
    assert not calls
