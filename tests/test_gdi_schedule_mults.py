from datetime import datetime

from schedule_pxg.adapt_loop import batch_include_lines
from schedule_pxg.gdi_adapt.schedule_mults import baseline, correction_blocks, read_events


def test_nested_schedule_and_partial_recompletion_preserve_per_connection_multipliers(tmp_path):
    model = tmp_path / 'M.DATA'
    model.write_text("RUNSPEC\nSTART\n1 JAN 2020 /\nSCHEDULE\nINCLUDE\n'a.inc' /\nEND\n")
    (tmp_path / 'a.inc').write_text("""COMPDAT
'G1' 1 1 1 2 OPEN /
/
WPIMULT
'G*' 2 /
'G1' 1.5 1 1 2 /
/
WDFAC
'G1' 1D-5 /
/
TSTEP
2 /
INCLUDE
'b.inc' /
""")
    (tmp_path / 'b.inc').write_text("""COMPDAT
'G1' 1 1 1 1 OPEN /
/
WPIMULT
'G1' 4 1 1 1 /
/
DATES
5 JAN 2020 /
/
COMPDAT
'G1' 1 1 2 2 OPEN /
/
""")
    day1, day3, day5 = [datetime(2020, 1, n) for n in (1, 3, 5)]
    events = list(read_events(str(model)))
    observed = baseline(events, [(day1, 'G1'), (day3, 'G1')])
    assert (observed[day1, 'G1']['pi_min'], observed[day1, 'G1']['pi_max']) == (2, 3)
    assert (observed[day3, 'G1']['pi_min'], observed[day3, 'G1']['pi_max']) == (3, 4)
    assert observed[day3, 'G1']['dfac'] == 1e-5
    assert observed[day3, 'G1']['reset'].startswith('2020-01-03')
    first = {'inc': 2, 'd': 3e-5}
    second = {'inc': 6, 'd': None}
    blocks = correction_blocks(events, {(day1, 'G1'): first, (day3, 'G1'): second})
    assert 'G1\t6\t1 1 1 /' in blocks[day3]
    assert 'G1\t3\t1 1 2 /' in blocks[day3]
    assert 'G1\t1.00000000e-05\t/' in blocks[day3]
    assert 'G1\t6\t1 1 2 /' in blocks[day5]
    lines, _ = batch_include_lines([{'date': '2020-01-01', 'results': {'G1': first}},
                                    {'date': '2020-01-03', 'results': {'G1': second}}], model=str(model))
    assert '05 JAN 2020 /' in lines and 'G1\t6\t1 1 2 /' in lines


def test_skin_uses_absolute_connection_values_and_respects_recompletion():
    day1, day2, day3 = [datetime(2020, 1, n) for n in (1, 2, 3)]
    events = [
        (day1, 'COMPDAT', ['G1', '1', '1', '1', '2', 'OPEN', None, None, None, None, '2']),
        (day1, 'CSKIN', ['G1', '1', '1', '2', '2', '4']),
        (day2, 'COMPDAT', ['G1', '1', '1', '1', '1', 'OPEN']),
    ]
    state = baseline(events, [(day1, 'G1')])[day1, 'G1']
    assert (state['skin_min'], state['skin_max']) == (2, 4)
    adjusted = dict(inc=1.2, d=3e-5, skin_delta=-1.5, skin_cells=['1 1 1', '1 1 2'])
    blocks = correction_blocks(events, {(day1, 'G1'): adjusted, (day3, 'G1'): {'inc': 1.0, 'd': None}})
    assert blocks[day1].index('CSKIN') < blocks[day1].index('WPIMULT') < blocks[day1].index('WDFAC')
    assert "'G1' 1 1 1 1 0.5 /" in blocks[day1]
    assert "'G1' 1 1 2 2 2.5 /" in blocks[day1]
    assert 'CSKIN' not in blocks[day2]
    assert "'G1' 1 1 2 2 4 /" in blocks[day3]
    assert not any(line.startswith("'G1' 1 1 1 1") for line in blocks[day3])
