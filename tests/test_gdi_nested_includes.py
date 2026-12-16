from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from schedule_pxg.gdi_adapt import case_build, grouped, schedule_mults
from schedule_pxg.gdi_adapt.autoloop import LoopSettings
from schedule_pxg.gdi_adapt.model_phases import model_pvt
from test_gdi_adapt_launch import make_model
from tnav_results.perforations import read_perforations


def test_same_include_folder_from_data_root(tmp_path):
    root = tmp_path / 'model'
    make_model(root)
    folder = root / 'Include'
    folder.mkdir()
    model = root / 'BASE.DATA'
    model.write_text(model.read_text().replace("INCLUDE\n'sch_b.inc' /", "INCLUDE 'INCLUDE/sch_b.inc' /"))
    schedule = folder / 'sch_b.inc'
    schedule.write_text(
        "DATES\n14 JAN 2014 /\n/\nINCLUDE\n"
        "'INCLUDE\\Wells -- controls.INC'\n/\nDATES\n30 JAN 2014 /\n/\n")
    controls = folder / 'Wells -- controls.inc'
    controls.write_text("INCLUDE Flow.inc /\nWPIMULT\nW1 2 /\n/\n")
    (folder / 'Flow.inc').write_text("COMPDAT\nW1 1 1 1 1 OPEN /\n/\nWCONHIST\nW1 OPEN GRAT 2* 333000 /\n/\n")
    original = schedule.read_bytes()
    date = datetime(2014, 1, 14)
    case = case_build.build_case(str(model), str(tmp_path / 'work'), date, {'W1': [123000]})
    assert case['hist_rates']['W1'] == 333000
    assert str(controls).replace('\\', '/') in Path(case['include']).read_text()
    assert "INCLUDE 'sch_T.inc' /" in Path(case['data']).read_text()
    assert schedule.read_bytes() == original

    study = SimpleNamespace(wname='W1', date=date, q=[123000])
    combined = grouped.build_case(str(model), str(tmp_path / 'grouped'), {date: [study]}, {}, LoopSettings())
    text = Path(combined['include']).read_text()
    assert text.index('W1 OPEN GRAT 2* 333000') < text.index('123000.0')
    state = schedule_mults.baseline(schedule_mults.read_events(str(model)), [(date, 'W1')])
    assert state[date, 'W1']['pi_min'] == 2
    assert [event.well for event in read_perforations(str(model)).events] == ['W1']


def test_history_from_nested_include_before_gdi(tmp_path):
    root = tmp_path / 'model'
    make_model(root)
    paths = root / 'INCLUDE'
    paths.mkdir()
    (paths / 'latest.inc').write_text("WCONHIST\nW1 OPEN GRAT 2* 523000 /\n/\n")
    schedule = root / 'sch_b.inc'
    schedule.write_text("DATES\n10 JAN 2014 /\n/\nINCLUDE 'INCLUDE/latest.inc' /\nDATES\n16 JAN 2014 /\n/\n")
    case = case_build.build_case(str(root / 'BASE.DATA'), str(tmp_path / 'work'), datetime(2014, 1, 14), {'W1': [120000]})
    assert case['hist_rates']['W1'] == 523000


def test_pvt_with_nested_path_from_model_directory(tmp_path):
    model = tmp_path / 'BASE.DATA'
    model.write_text("RUNSPEC\nMETRIC\nPROPS\nINCLUDE 'INCLUDE/fluids.inc' /\nSCHEDULE\n")
    folder = tmp_path / 'INCLUDE'
    folder.mkdir()
    (folder / 'fluids.inc').write_text("PVDG\n25 0.04 0.015\nINCLUDE 'INCLUDE/rows.inc' /\n")
    (folder / 'rows.inc').write_text('200 0.005 0.02 /\n')
    assert model_pvt(str(model)).get_bg(200) == pytest.approx(.005)


def test_missing_nested_path_reports_both_base_folders(tmp_path):
    folder = tmp_path / 'INCLUDE'
    folder.mkdir()
    with pytest.raises(case_build.CaseError) as fault:
        list(case_build.expand_includes(["INCLUDE 'INCLUDE/missing.inc' /"], str(folder), str(tmp_path)))
    message = str(fault.value)
    for path in (folder / 'INCLUDE/missing.inc', folder / 'missing.inc'):
        assert path.as_posix() in message


def test_calendar_in_nested_include_wrapper(tmp_path):
    root = tmp_path / 'model'
    make_model(root)
    folder = root / 'INCLUDE'
    folder.mkdir()
    (root / 'sch_b.inc').write_text("INCLUDE 'INCLUDE/calendar.inc' /\n")
    (folder / 'calendar.inc').write_text("INCLUDE 'INCLUDE/dates.inc' /\n")
    (folder / 'dates.inc').write_text("DATES\n10 JAN 2014 /\n14 JAN 2014 /\n/\n"
                                    "WCONHIST\nW1 OPEN GRAT 2* 444000 /\n/\nDATES\n30 JAN 2014 /\n/\n")
    model = str(root / 'BASE.DATA')
    date = datetime(2014, 1, 14)
    case = case_build.build_case(model, str(tmp_path / 'work'), date, {'W1': [123000]})
    assert case['hist_rates']['W1'] == 444000
    assert '30 JAN' not in Path(case['include']).read_text()
    case = grouped.build_case(model, str(tmp_path / 'grouped'),
                              {date: [SimpleNamespace(date=date, wname='W1', q=[123000])]}, {}, LoopSettings())
    text = Path(case['include']).read_text()
    assert text.index('W1 OPEN GRAT 2* 444000') < text.index('123000.0')
