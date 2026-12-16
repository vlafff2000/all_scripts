import pandas as pd
import pytest

from pxg_core import gdi_mode_qc as qc
from schedule_pxg.gdi_adapt import selection
from schedule_pxg.gdi_adapt.config import Config


def test_regime_review_precedes_study_qc_and_model_input():
    rates = [20., 30., 40., 50., 60., 30.]
    dp2 = [2*q + .02*q*q for q in rates]
    dp2[2] *= 2.5
    raw = pd.DataFrame({'well': ['17'] * 6, 'date': ['2025-11-15'] * 6,
                        'q': rates, 'wbp': [80.] * 6, 'bhp': [(80**2-v)**.5 for v in dp2]})
    cols = {name: name for name in raw.columns}
    settings = selection.Settings(mode_order=True)
    records, _ = selection.build_studies(raw, cols, settings)
    result = selection.select(records, Config(), settings)
    modes = result.studies[0].modes
    assert modes[2]['decision'] == 'Кандидат на снятие'
    assert modes[5]['branch'] == 'Обратный ход'
    assert modes[5]['included']
    assert selection.chosen_for_kit(result)[0][1].q.tolist() == [20000, 30000, 50000, 60000, 30000]
    assert len(records[0].q) == 6
    settings.mode_overrides = {'17|2025-11-15': '1 2 4 5'}
    result = selection.select(records, Config(), settings)
    assert selection.chosen_for_kit(result)[0][1].q.tolist() == [20000, 30000, 50000, 60000]


def test_contested_repeat_and_isochronal_require_confirmation():
    records = [(1, 20000, 100, 99), (2, 40000, 100, 98), (3, 20000, 100, 97),
               (4, 50000, 100, 97), (5, 60000, 100, 95), (6, 70000, 100, None)]
    modes = qc.assess(records, order=[1, 2, 3, 4, 5, 6])
    assert modes[2].branch == 'Обратный ход'
    assert modes[2].decision == 'Проверить'
    assert modes[5].decision == 'Некондиционный'
    with pytest.raises(ValueError, match='противоречивые повторы'):
        qc.selected_numbers(modes)
    assert qc.selected_numbers(modes, 'manual', '1, 2, 4, 5') == {1, 2, 4, 5}
    with pytest.raises(ValueError, match='отдельной интерпретации'):
        qc.selected_numbers(qc.assess(records[:2], method='Изохронный'))
