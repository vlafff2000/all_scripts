"""Книга Calc с теми же графиками и навигацией по исследованиям."""
from __future__ import annotations

import html
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from .excel_loop import workbook


# Calc Basic и VBA — разные языковые среды. Эти макросы работают только внутри
# документа и меняют одну ячейку выбора, к которой привязаны графики.
CALC_BASIC = '''Option Explicit

Sub PrevStudy
    Call MoveStudy(-1)
End Sub

Sub NextStudy
    Call MoveStudy(1)
End Sub

Private Sub MoveStudy(ByVal direction As Integer)
    Dim sheet As Object, choices As Object, selector As Object
    Dim i As Long, count As Long, current As Long, target As Long
    sheet = ThisComponent.Sheets.getByName("Обзор")
    choices = ThisComponent.Sheets.getByName("Выбор")
    selector = sheet.getCellRangeByName("B1")
    i = 0
    current = -1
    Do While choices.getCellByPosition(0, i).String <> ""
        If choices.getCellByPosition(0, i).String = selector.String Then current = i
        i = i + 1
    Loop
    count = i
    If count = 0 Or current < 0 Then Exit Sub
    target = current + direction
    If target < 0 Then target = 0
    If target >= count Then target = count - 1
    selector.String = choices.getCellByPosition(0, target).String
    ThisComponent.calculateAll()
End Sub
'''


def _controls(content: str) -> str:
    buttons = []
    shapes = []
    for index, (name, label, x) in enumerate((('PrevStudy', '▲', '12.2'), ('NextStudy', '▼', '14.2')), 1):
        control = f'gdi-nav-{index}'
        buttons.append(
            f'<form:button form:name="{name}" form:control-implementation="ooo:com.sun.star.form.component.CommandButton" '
            f'xml:id="{control}" form:id="{control}" form:label="{label}" office:target-frame="" '
            'form:delay-for-repeat="PT0.050000000S" form:image-position="center">'
            '<office:event-listeners>'
            f'<script:event-listener script:language="ooo:script" script:event-name="form:performaction" '
            f'xlink:href="vnd.sun.star.script:Standard.GDINav.{name}?language=Basic&amp;location=document" xlink:type="simple"/>'
            '</office:event-listeners></form:button>'
        )
        shapes.append(
            f'<draw:control draw:z-index="{50 + index}" draw:name="{name}" draw:style-name="gr1" '
            f'svg:width="1.8cm" svg:height="1.0cm" svg:x="{x}cm" svg:y="0.05cm" draw:control="{control}"/>'
        )
    forms = ('<office:forms form:automatic-focus="false" form:apply-design-mode="false">'
             '<form:form form:name="GDINavigation" form:apply-filter="true" form:command-type="table" '
             'form:control-implementation="ooo:com.sun.star.form.component.Form" office:target-frame="">'
             + ''.join(buttons) + '</form:form></office:forms><table:shapes>' + ''.join(shapes) + '</table:shapes>')
    match = re.search(r'(<table:table\b[^>]*\btable:name="Обзор"[^>]*>)(<office:forms\b[^>]*/>)', content)
    if not match:
        raise ValueError('Не удалось добавить кнопки на лист «Обзор» Calc.')
    return content[:match.start(2)] + forms + content[match.end(2):]


def _add_navigation(ods: bytes) -> bytes:
    library = ('<?xml version="1.0" encoding="UTF-8"?>'
               '<library:libraries xmlns:library="http://openoffice.org/2000/library" '
               'xmlns:xlink="http://www.w3.org/1999/xlink">'
               '<library:library library:name="Standard" library:link="false"/></library:libraries>')
    module_list = ('<?xml version="1.0" encoding="UTF-8"?>'
                   '<library:library xmlns:library="http://openoffice.org/2000/library" library:name="Standard" '
                   'library:readonly="false" library:passwordprotected="false">'
                   '<library:element library:name="GDINav"/></library:library>')
    source = ('<?xml version="1.0" encoding="UTF-8"?>'
              '<script:module xmlns:script="http://openoffice.org/2000/script" script:name="GDINav" '
              'script:language="StarBasic">' + html.escape(CALC_BASIC) + '</script:module>')
    added = {'Basic/script-lc.xml': library, 'Basic/Standard/script-lb.xml': module_list,
             'Basic/Standard/GDINav.xml': source}
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(ods)) as original, zipfile.ZipFile(out, 'w') as target:
        for item in original.infolist():
            data = original.read(item.filename)
            if item.filename in added:
                continue
            if item.filename == 'content.xml':
                data = _controls(data.decode('utf-8')).encode('utf-8')
            if item.filename == 'META-INF/manifest.xml':
                text = data.decode('utf-8')
                entries = ''.join(f'<manifest:file-entry manifest:full-path="{name}" manifest:media-type="text/xml"/>'
                                  for name in added)
                data = text.replace('</manifest:manifest>', entries + '</manifest:manifest>').encode('utf-8')
            target.writestr(item, data)
        for name, text in added.items():
            target.writestr(name, text.encode('utf-8'), compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


def calc_workbook(states) -> bytes:
    executable = shutil.which('libreoffice') or shutil.which('soffice')
    if not executable:
        raise ValueError('Для создания файла Calc нужна установленная LibreOffice с командой libreoffice или soffice.')
    with tempfile.TemporaryDirectory(prefix='gdi_calc_') as folder:
        root = Path(folder)
        source = root / 'iterations.xlsx'
        source.write_bytes(workbook(states))
        output = root / 'output'
        output.mkdir()
        profile = (root / 'profile').as_uri()
        try:
            proc = subprocess.run([executable, '-env:UserInstallation=' + profile, '--headless',
                                   '--convert-to', 'ods', '--outdir', str(output), str(source)],
                                  capture_output=True, text=True, timeout=180, env=dict(os.environ))
        except subprocess.TimeoutExpired as exc:
            raise ValueError('LibreOffice не завершила создание файла Calc за 3 минуты.') from exc
        target = output / 'iterations.ods'
        if proc.returncode or not target.is_file():
            raise ValueError('LibreOffice не создала файл Calc: ' + (proc.stderr or proc.stdout).strip()[-600:])
        return _add_navigation(target.read_bytes())
