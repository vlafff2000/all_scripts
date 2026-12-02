from datetime import datetime, timedelta
from pathlib import Path
import threading

import numpy as np

from schedule_pxg.gdi_adapt import autoloop as al, regime_run as rr, tnav_run as tr


def test_zero_gpu_result_does_not_trigger_cpu_comparison(tmp_path, monkeypatch):
    calls = []

    class Job:
        def __init__(self, cmd, folder, *args, expect):
            calls.append(cmd)
            self.status = 'done'
            self.rsm = Path(folder) / expect

        def start(self):
            self.rsm.write_text('нулевые значения')

        def wait(self, _timeout):
            return self.status

    monkeypatch.setattr(tr, 'probe', lambda _: {'flags': set()})
    monkeypatch.setattr(tr, 'Job', Job)
    runner = al.TnavRunner('tnav', str(tmp_path), gpu=True)
    result = runner.run({'data': str(tmp_path / 'BASE.DATA')}, 3930, 'test', threading.Event())
    assert Path(result).read_text() == 'нулевые значения'
    assert len(calls) == 1 and '--use-gpu' in calls[0]
    assert runner.gpu
    assert not list(tmp_path.glob('*cpu-check*'))
    assert not list(tmp_path.glob('*gpu-zero*'))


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
