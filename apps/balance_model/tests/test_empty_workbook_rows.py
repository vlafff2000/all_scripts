from dataclasses import astuple
from datetime import date
import pytest
from openpyxl import Workbook
from balance_model.workbook import read_case
from balance_model import Calibration

C = Calibration(6, 8, 84, 2800, 4100, 1e-5, .08, .03, 9, 12, .007, .008, .9, .25, 10, 8e-6, .0025, 1.01)


def make_book(tmp_path, bad=False):
    wb = Workbook(); model = wb.active; model.title = 'Модель'; z = wb.create_sheet('Z')
    for i, value in enumerate(astuple(C)[:15], 2): model[f'A{i}'] = value
    for i, value in enumerate(astuple(C)[15:], 1): z[f'B{i}'] = value
    model['D18'] = 70; model['A19'] = date(2025, 1, 2); model['B19'] = 1; model['C19'] = 0
    model['A9506'] = date(2050, 12, 24); model['B9506'] = 1
    if bad: model['C9506'] = 'ошибка'
    path = tmp_path / 'model.xlsx'; wb.save(path)
    return path


def test_trailing_date_step_without_values_are_ignored(tmp_path):
    _, initial, daily, _ = read_case(make_book(tmp_path))
    assert initial.date == date(2025, 1, 1)
    assert len(daily) == 1 and daily[0].gas_rate == 0


def test_bad_value_in_extended_row_is_reported(tmp_path):
    with pytest.raises(ValueError, match='C9506.*число'):
        read_case(make_book(tmp_path, bad=True))
