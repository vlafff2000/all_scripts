"""Проверка совместимости книги итераций с LibreOffice Calc."""
import io
import os
import shutil
import subprocess

import openpyxl
import pytest

from schedule_pxg.gdi_adapt.excel_loop import workbook


def _study(well, date, adjustment, iterations):
    records = []
    for k in iterations:
        model = {
            'q': [100000, 200000, 300000],
            'q_model': [110000 + 1000 * k, 210000, 310000],
            'dep_model': [1 + adjustment + k, None, 3 + adjustment + k],
            'p_res_model': [60, 55 + k, None], 'bhp_model': [50, 50, None],
            'dp2_model': [90 + adjustment + k, 210 + adjustment + k, 350 + adjustment + k],
            'a_gdi': 1, 'b_gdi': .001, 'a_model': 2, 'b_model': .002,
            'err': 10 + adjustment + k, 'err_dp2': 11 + adjustment + k,
        }
        # В старых базовых отчётах замеры могли присутствовать только на следующей итерации.
        if k:
            model['dep_gdi'] = [2 + adjustment, 4 + adjustment, 6 + adjustment]
            model['dp2_gdi'] = [100 + adjustment, 220 + adjustment, 360 + adjustment]
        records.append({'k': k, 'wells': {well: model}, 'mults': {well: {'inc': 1.234567, 'd': .00000456}}})
    return {'date': date, 'wells': [well], 'thresholds': {well: 2}, 'iterations': records}


@pytest.mark.skipif(not shutil.which('soffice'), reason='LibreOffice Calc не установлен')
def test_calc_changes_study_and_shows_actual_regime_points(tmp_path):
    states = [_study('1', '2025-01-01', 0, [0, 1]),
              _study('2', '2025-02-01', 50, [0, 2])]
    book = openpyxl.load_workbook(io.BytesIO(workbook(states)))
    dashboard = book['Обзор']
    dashboard['B1'] = '2 · 2025-02-01 · 2'
    dashboard['B3'] = 2
    source = tmp_path / 'input.xlsx'
    book.save(source)

    output = tmp_path / 'out'
    output.mkdir()
    env = {**os.environ, 'XDG_CACHE_HOME': str(tmp_path / 'cache')}
    result = subprocess.run([shutil.which('soffice'), '-env:UserInstallation=' + (tmp_path / 'profile').as_uri(),
                             '--headless', '--convert-to', 'xlsx', '--outdir', str(output), str(source)],
                            capture_output=True, text=True, env=env, timeout=90)
    assert result.returncode == 0, result.stderr
    result_book = openpyxl.load_workbook(output / 'input.xlsx', data_only=True)
    dashboard = result_book['Обзор']
    assert dashboard['I1'].value == 2
    assert dashboard['J1'].value == 2
    assert dashboard['A6'].value == 0
    assert dashboard['A7'].value == 2
    assert dashboard['B7'].value == 62
    assert dashboard['D7'].value == pytest.approx(1.234567)
    assert dashboard['E7'].value == pytest.approx(.00000456)
    calc = result_book['Расчёт графиков']
    assert calc['G2'].value == 100                 # заданный дебит ГДИ, тыс. м³/сут
    assert calc['H2'].value == 150                 # фактическая точка ГДИ
    assert calc['I2'].value == 112                 # достигнутый модельный дебит
    assert calc['J2'].value == 142                 # точка выбранной итерации
    assert calc['K2'].value == pytest.approx(1.5)  # ΔP²/Q ГДИ
    assert calc['L2'].value == pytest.approx(142 / 112)
    assert calc['T2'].value == 100
    assert calc['U2'].value == 52
    assert calc['Z2'].value == 112
    assert calc['AA2'].value == 53
    assert calc['AA3'].value == 7  # при отсутствии готовой ΔP берём Pпл − Pзаб


def test_excel_macro_buttons_and_all_four_charts():
    import zipfile

    states = [_study('1', '2025-01-01', 0, [0, 1]),
              _study('2', '2025-02-01', 50, [0, 2])]
    content = workbook(states, macros=True)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert 'xl/vbaProject.bin' in archive.namelist()
        controls = archive.read('xl/drawings/vmlDrawing1.vml')
        assert b'[0]!PrevStudy' in controls and b'[0]!NextStudy' in controls
        assert b'<c:plotVisOnly val="1"/>' not in archive.read('xl/charts/chart1.xml')
        assert b'<c:plotVisOnly val="1"/>' not in archive.read('xl/charts/chart2.xml')
    book = openpyxl.load_workbook(io.BytesIO(content), keep_vba=True)
    assert len(book['Обзор']._charts) == 4
    drawdown = book['Обзор']._charts[3]
    assert len(drawdown.series) == 4
    source = book['Расчёт графиков']
    for series in drawdown.series:
        for reference in (series.xVal.numRef.f, series.yVal.numRef.f):
            first_cell = reference.split('!')[-1].split(':')[0].replace('$', '')
            assert 'Обзор!$I$1' in source[first_cell].value
    assert 'MATCH(Обзор!$J$1' in source['AA2'].value
    values = openpyxl.load_workbook(io.BytesIO(content), data_only=True)['Расчёт графиков']
    assert [values[cell].value for cell in ('T2', 'U2', 'Z2', 'AA2', 'AA3')] == [100, 2, 111, 2, 6]
    assert {v.formula1 for v in book['Обзор'].data_validations.dataValidation} == {'LoopStudies', 'LoopIterations'}
    assert book['Обзор']['B1'].font.sz >= 16


@pytest.mark.skipif(not shutil.which('soffice'), reason='LibreOffice Calc не установлен')
def test_calc_document_has_buttons_and_embedded_basic():
    import zipfile
    import xml.etree.ElementTree as ET
    from schedule_pxg.gdi_adapt.excel_calc import calc_workbook

    states = [_study('1', '2025-01-01', 0, [0, 1]),
              _study('2', '2025-02-01', 50, [0, 2])]
    data = calc_workbook(states)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        content = archive.read('content.xml')
        root = ET.fromstring(content)
        ET.fromstring(archive.read('META-INF/manifest.xml'))
        source = archive.read('Basic/Standard/GDINav.xml').decode()
        assert 'Call MoveStudy(-1)' in source and 'Call MoveStudy(1)' in source
        assert b'Standard.GDINav.PrevStudy' in content and b'Standard.GDINav.NextStudy' in content
        ns = {'draw': 'urn:oasis:names:tc:opendocument:xmlns:drawing:1.0',
              'form': 'urn:oasis:names:tc:opendocument:xmlns:form:1.0'}
        assert len(root.findall('.//form:button', ns)) == 2
        assert len(root.findall('.//draw:control', ns)) == 2
        assert len([name for name in archive.namelist() if name.startswith('Object ') and name.endswith('/content.xml')]) == 4


@pytest.mark.skipif(not os.environ.get('GDI_TEST_FULL_SOFFICE'), reason='Нужна полная LibreOffice для выполнения Basic')
def test_calc_navigation_macros_execute_and_respect_bounds(tmp_path):
    import signal
    import time
    import zipfile
    from pathlib import Path
    from schedule_pxg.gdi_adapt.excel_calc import calc_workbook

    states = [_study('1', '2025-01-01', 0, [0, 1]),
              _study('2', '2025-02-01', 50, [0, 2])]
    data = calc_workbook(states)
    marker = tmp_path / 'navigation.txt'
    # Событие открытия используется только в тестовой копии, чтобы выполнить
    # те же процедуры, которые в рабочем файле привязаны к двум кнопкам.
    event = ('<office:scripts><office:event-listeners>'
             '<script:event-listener script:language="ooo:script" script:event-name="dom:load" '
             'xlink:href="vnd.sun.star.script:Standard.GDINav.TestNavigation?language=Basic&amp;location=document" '
             'xlink:type="simple"/></office:event-listeners></office:scripts>')
    basic = f'''
Sub TestNavigation
    Dim s As Object
    s = ThisComponent.Sheets.getByName("Обзор")
    Open "{marker}" For Output As #1
    Print #1, s.getCellRangeByName("B1").String
    Call NextStudy
    Print #1, s.getCellRangeByName("B1").String
    Call NextStudy
    Print #1, s.getCellRangeByName("B1").String
    Call PrevStudy
    Print #1, s.getCellRangeByName("B1").String
    Call PrevStudy
    Print #1, s.getCellRangeByName("B1").String
    Close #1
End Sub
'''
    document = tmp_path / 'navigation.ods'
    with zipfile.ZipFile(io.BytesIO(data)) as original, zipfile.ZipFile(document, 'w') as modified:
        for item in original.infolist():
            payload = original.read(item.filename)
            if item.filename == 'content.xml':
                assert b'<office:scripts/>' in payload
                payload = payload.replace(b'<office:scripts/>', event.encode())
            if item.filename == 'Basic/Standard/GDINav.xml':
                payload = payload.replace(b'</script:module>', basic.encode() + b'</script:module>')
            modified.writestr(item, payload)
    profile = tmp_path / 'profile' / 'user'
    profile.mkdir(parents=True)
    (profile / 'registrymodifications.xcu').write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
        '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
        '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>0</value></prop>'
        '</item></oor:items>', encoding='utf-8')
    executable = os.environ['GDI_TEST_FULL_SOFFICE']
    env = {**os.environ, 'XDG_CACHE_HOME': str(tmp_path / 'cache')}
    if os.environ.get('GDI_TEST_FULL_LIB_PATH'):
        env['LD_LIBRARY_PATH'] = os.environ['GDI_TEST_FULL_LIB_PATH']
    process = subprocess.Popen([executable, '-env:UserInstallation=' + profile.parent.as_uri(),
                                '--headless', '--norestore', str(document)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True)
    try:
        deadline = time.monotonic() + 60
        while process.poll() is None and time.monotonic() < deadline:
            if marker.exists() and len(marker.read_text(encoding='utf-8').splitlines()) >= 5:
                break
            time.sleep(.1)
        assert marker.exists(), 'LibreOffice не выполнила тестовый макрос'
        assert marker.read_text(encoding='utf-8').splitlines() == [
            '1 · 2025-01-01 · 1', '2 · 2025-02-01 · 2', '2 · 2025-02-01 · 2',
            '1 · 2025-01-01 · 1', '1 · 2025-01-01 · 1',
        ]
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=10)
