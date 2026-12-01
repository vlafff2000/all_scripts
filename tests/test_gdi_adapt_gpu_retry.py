from datetime import datetime, timedelta
from pathlib import Path
import threading

import numpy as np
import pytest

from schedule_pxg.gdi_adapt import autoloop as al, regime_run as rr, tnav_run as tr


@pytest.mark.parametrize('grouped,cpu_rate', [(False, 198550), (True, 198550), (False, 0), (False, 150000)])
def test_retry_gpu_zeros_with_same_restart_and_schedule(tmp_path, monkeypatch, grouped, cpu_rate):
    start = datetime(2026, 8, 27)
    steps = [rr.RegimeStep('76', 0, 198550, start + timedelta(hours=1))]
    model = tmp_path / 'BASE.DATA'
    model.write_text('UNCHANGED')
    include = tmp_path / 'sch_test.inc'
    include.write_text('Same schedule for both solvers')
    calls = []

    class Job:
        def __init__(self, cmd, folder, *args, expect):
            self.gpu = '--use-gpu' in cmd
            self.rsm = Path(folder) / expect
            self.log_path = Path(folder) / 'tnav_run.log'
            calls.append((tuple(arg for arg in cmd if arg != '--use-gpu'), self.gpu, model.read_bytes()))
            self.status = 'done'

        def start(self):
            self.rsm.write_text('GPU' if self.gpu else 'CPU')
            self.log_path.write_text('GPU' if self.gpu else 'CPU')

        def wait(self, _timeout):
            return self.status

    def parse(path, *_args):
        on_gpu = Path(path).read_text() == 'GPU'
        rate = 0 if on_gpu else cpu_rate
        t = np.array([.04])
        return {('WGPR', '76'): (t, np.array([rate])),
                ('WBHP', '76'): (t, np.array([80 if rate else 0])),
                ('WBP', '76'): (t, np.array([100]))}

    monkeypatch.setattr(tr, 'probe', lambda _: {'flags': set()})
    monkeypatch.setattr(tr, 'Job', Job)
    monkeypatch.setattr(al, 'parse_rsm', parse)
    case = {'data': str(model), 'model_start': start, 'include': str(include)}
    case.update({'study_steps': {start: steps}} if grouped else {'steps': steps})
    runner = al.TnavRunner('tnav', str(tmp_path), gpu=True)
    result = runner.run(case, 3930, 'test', threading.Event())
    assert Path(result).read_text() == 'CPU'
    assert calls[0][1] and not calls[1][1]
    assert calls[0][0] == calls[1][0] and '--restart=3930' in calls[0][0]
    assert calls[0][2] == calls[1][2]
    assert (tmp_path / 'BASE.gpu-zero.RSM').read_text() == 'GPU'
    assert (tmp_path / 'tnav_run.gpu-zero.log').read_text() == 'GPU'
    assert (tmp_path / 'BASE.cpu-check.RSM').read_text() == 'CPU'
    assert (tmp_path / 'tnav_run.cpu-check.log').read_text() == 'CPU'
    assert (tmp_path / 'sch_compare.gpu-zero.inc').read_bytes() == include.read_bytes()
    assert runner.gpu == (cpu_rate == 0)
    if not cpu_rate:
        assert 'не подтверждена' in runner.gpu_fallback
        runner.run(case, 3930, 'next date', threading.Event())
        assert len(calls) == 3 and calls[-1][1]
    else:
        assert 'Следующие прогоны идут на CPU' in runner.gpu_fallback


def test_closed_end_in_rsm_does_not_create_model_depression():
    start = datetime(2026, 8, 27)
    steps = [rr.RegimeStep('76', 0, 198550, start + timedelta(hours=1))]
    t = np.array([.04, .06])
    series = {('WGPR', '76'): (t, np.zeros(2)), ('WBHP', '76'): (t, np.zeros(2)),
              ('WBP', '76'): (t, np.full(2, 98.5))}
    rows = rr.model_regimes(series, steps, start)['76']
    result = rr.compare_with_gdi(rows, [98.5], [90])
    assert np.isnan(result['dp2_model']).all()
    assert np.isnan(result['dep_model']).all()
    assert rr.regime_issues(rows, result, 1) == [
        'Режим 1: задано 198550, в RSM на конце работы WGPR = 0 и WBHP = 0.']
