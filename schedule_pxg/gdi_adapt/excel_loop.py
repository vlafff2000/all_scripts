"""Живая книга по сохранённым итерациям автоматической адаптации."""
import io
import json
import math
import re
import zipfile

import xlsxwriter


def workbook(states):
    studies = []
    for state in states:
        for well in state.get('wells') or []:
            iterations = [it for it in state.get('iterations', []) if well in (it.get('wells') or {})]
            if iterations:
                studies.append((well, state.get('date', ''), iterations, state.get('thresholds', {}).get(well, 10), state.get('metric', '')))
    if not studies:
        raise ValueError('Нет сохранённых итераций по скважинам для выгрузки.')
    studies.sort(key=lambda x: (x[0], x[1]))
    buffer = io.BytesIO()
    wb = xlsxwriter.Workbook(buffer, {'in_memory': True})
    header = wb.add_format({'bold': True, 'bg_color': '#174F59', 'font_color': 'white', 'text_wrap': True})
    labels = [f'{well} · {date} · {i + 1}' for i, (well, date, *_rest) in enumerate(studies)]
    choose = wb.add_worksheet('Выбор')
    choose.write_column(0, 0, labels)
    choose.hide()
    wb.define_name('LoopStudies', f"='Выбор'!$A$1:$A${len(labels)}")
    niter = max(len(s[2]) for s in studies)
    block = max(niter, 1)
    data = wb.add_worksheet('Данные')
    columns = ['Скважина', 'Дата ГДИ', 'Итерация', 'Время', 'Ошибка, %', 'Ошибка ΔP², %',
               'Ошибка депрессии, %', 'Pпл модели − ГДИ, бар', 'WPIMULT', 'D-фактор',
               'A ГДИ', 'B ГДИ', 'A модели', 'B модели', 'Порог, %', 'Источник', 'Режимы', 'Единица Q']
    data.write_row(0, 0, columns, header)
    table = wb.add_worksheet('Все итерации')
    table.write_row(0, 0, columns + ['Полные данные прогона'], header)
    rownum = 1
    for i, (well, date, iterations, threshold, metric) in enumerate(studies):
        for j, it in enumerate(iterations):
            w = it['wells'][well]
            m = (it.get('mults') or {}).get(well) or {}
            values = [well, date, it.get('k'), it.get('at'), w.get('err'), w.get('err_dp2'),
                      w.get('err_dep'), w.get('p_res_gap'), m.get('inc'), m.get('d'), w.get('a_gdi'),
                      w.get('b_gdi'), w.get('a_model'), w.get('b_model'), threshold, m.get('source'),
                      json.dumps({'q': w.get('q'), 'dep_gdi': w.get('dep_gdi'), 'dep_model': w.get('dep_model')}, ensure_ascii=False), w.get('ab_q_scale', 1000)]
            for k, value in enumerate(values):
                if value is not None and (not isinstance(value, float) or math.isfinite(value)):
                    data.write(1 + i * block + j, k, value)
                    table.write(rownum, k, value)
            table.write(rownum, len(columns), json.dumps(it, ensure_ascii=False, default=str))
            rownum += 1
    data.hide()
    table.autofilter(0, 0, rownum - 1, len(columns))
    table.freeze_panes(1, 2)
    table.set_column(0, len(columns), 18)


    ws = wb.add_worksheet('Обзор')
    ws.activate()
    ws.set_column('A:A', 16)
    ws.set_column('B:B', 16)
    ws.set_column('C:C', 17)
    ws.set_column('D:D', 18)
    ws.set_column('E:G', 17)
    ws.set_column('H:H', 22)
    ws.write('A1', 'Исследование', header)
    ws.write('F1', '№ исследования', header)
    ws.write_number('H1', 1)
    ws.data_validation('H1', {'validate': 'integer', 'criteria': 'between', 'minimum': 1, 'maximum': len(labels)})
    ws.write_formula('B2', '=INDEX(Выбор!$A$1:$A$%d,$H$1)' % len(labels), None, labels[0])
    ws.write('A2', 'Выбрано', header)
    # Список и стрелки — стандартные элементы формы Excel с общей связанной ячейкой H1.
    ws.insert_button('B1', {'caption': 'STUDY_COMBO', 'width': 260, 'height': 20})
    ws.insert_button('E1', {'caption': 'STUDY_SPIN', 'width': 22, 'height': 20})
    ws.write('A3', 'Выделить итерацию', header)
    ws.write_number('B3', int(studies[0][2][-1].get('k', 0)))
    ws.write_formula('C3', f'=IF(COUNTIF(A6:A{block+5},B3)=0,"Выберите итерацию текущего исследования","")', None, '')
    ws.data_validation('B3', {'validate': 'list', 'source': '=LoopIterations', 'input_title': 'Итерация',
                              'input_message': 'Выберите итерацию текущего исследования'})
    ws.write_row('A5', ['Итерация', 'Ошибка, %', 'Порог, %', 'WPIMULT', 'D-фактор',
                         'Ошибка ΔP², %', 'Pпл разница, бар', 'Источник'], header)
    wb.define_name('LoopIterations', "=OFFSET('Данные'!$C$2,('Обзор'!$H$1-1)*%d,0,COUNT(OFFSET('Данные'!$C$2,('Обзор'!$H$1-1)*%d,0,%d,1)),1)" % (block, block, block))
    for j in range(block):
        index = f'2+($H$1-1)*{block}+{j}'
        for col, source in enumerate(['C', 'E', 'O', 'I', 'J', 'F', 'H', 'P']):
            formula = f'=IFERROR(IF(ISBLANK(INDEX(Данные!{source}:{source},{index})),"",INDEX(Данные!{source}:{source},{index})),"")'
            first_iterations = studies[0][2]
            initial = ''
            if j < len(first_iterations):
                current = first_iterations[j]
                result = current['wells'][studies[0][0]]
                mult = (current.get('mults') or {}).get(studies[0][0]) or {}
                initial = [current.get('k'), result.get('err'), studies[0][3], mult.get('inc'),
                           mult.get('d'), result.get('err_dp2'), result.get('p_res_gap'), mult.get('source')][col]
                if initial is None or isinstance(initial, float) and not math.isfinite(initial):
                    initial = ''
            ws.write_formula(j + 5, col, formula, None, initial)
    ws.freeze_panes(5, 0)
    ws.set_zoom(85)

    points = wb.add_worksheet('Режимы')
    max_points = max(1, *(len(it['wells'][well].get('q') or []) for well, _, iterations, *_ in studies for it in iterations))
    for i, (well, date, iterations, *_rest) in enumerate(studies):
        for j, it in enumerate(iterations):
            w = it['wells'][well]
            for n in range(max_points):
                row = 1 + (i * block + j) * max_points + n
                q = w.get('q') or []
                qm = w.get('q_model') or q
                def squared_difference(pressure, bottom):
                    if pressure is None or bottom is None:
                        return None
                    return pressure * pressure - bottom * bottom
                gdi = w.get('dp2_gdi') or [squared_difference(a, b) for a, b in zip(w.get('p_res_gdi') or [], w.get('bhp_gdi') or [])]
                model = w.get('dp2_model') or [squared_difference(a, b) for a, b in zip(w.get('p_res_model') or [], w.get('bhp_model') or [])]
                for col, values in enumerate((q, gdi, qm, model)):
                    value = values[n] if n < len(values) else None
                    if isinstance(value, (int, float)) and math.isfinite(value):
                        points.write_number(row, col, value / 1000 if col in (0, 2) else value)
    points.hide()

    calc = wb.add_worksheet('Расчёт графиков')
    calc.hide()
    # Все кривые построены в тыс. м³/сут с учётом единиц A и B.
    qmaxs = wb.add_worksheet('Максимумы')
    for i, (well, _, iterations, *_rest) in enumerate(studies):
        valid = [q for it in iterations for q in (it['wells'][well].get('q') or [])
                 if isinstance(q, (int, float)) and math.isfinite(q) and q > 0]
        qmaxs.write_number(i, 0, max(valid, default=0) / 1000 * 1.15)
    qmaxs.hide()
    start_chart = max(10, block + 7)
    calc.write(0, 1, 'ГДИ')
    for j in range(block):
        calc.write_formula(0, j + 2, f'=IF(Обзор!A{j+6}="","", "Итерация "&Обзор!A{j+6})',
                           None, f'Итерация {studies[0][2][j].get("k")}' if j < len(studies[0][2]) else '')
    for n in range(31):
        row = n + 1
        excel_row = row + 1
        calc.write_formula(row, 0, f'=INDEX(Максимумы!A:A,Обзор!$H$1)*{(n + 1) / 30:.12g}')
        for j in range(block + 1):
            a, b = ('K', 'L') if j == 0 else ('M', 'N')
            offset = 0 if j == 0 else j - 1
            index = f'2+(Обзор!$H$1-1)*{block}+{offset}'
            scale = f'IF(INDEX(Данные!R:R,{index})>0,INDEX(Данные!R:R,{index}),1000)'
            q = f'A{excel_row}*1000/{scale}'
            expr = f'(INDEX(Данные!{a}:{a},{index})+INDEX(Данные!{b}:{b},{index})*{q})*1000/{scale}'
            calc.write_formula(row, j + 1, f'=IFERROR(IF(OR(ISBLANK(INDEX(Данные!{a}:{a},{index})),ISBLANK(INDEX(Данные!{b}:{b},{index}))),NA(),{expr}),NA())')
    # Выбранная итерация выводится отдельным рядом поверх остальных.
    selected_col = block + 2
    for n in range(31):
        row = n + 1
        calc.write_formula(row, selected_col, f'=IFERROR(INDEX(B{row+1}:{xlsxwriter.utility.xl_col_to_name(block+1)}{row+1},1,1+MATCH(Обзор!$B$3,Обзор!$A$6:$A${block+5},0)),NA())')
    # Точки исследований и выбранной итерации.
    point_start = selected_col + 2
    for n in range(max_points):
        row = n + 1
        base_idx = f'2+(Обзор!$H$1-1)*{block}*{max_points}+{n}'
        sel_idx = f'{base_idx}+(MATCH(Обзор!$B$3,Обзор!$A$6:$A${block+5},0)-1)*{max_points}'
        for col, source, idx in [(point_start, 'A', base_idx), (point_start+1, 'B', base_idx),
                                 (point_start+2, 'C', sel_idx), (point_start+3, 'D', sel_idx)]:
            calc.write_formula(row, col, f'=IFERROR(IF(ISBLANK(INDEX(Режимы!{source}:{source},{idx})),NA(),INDEX(Режимы!{source}:{source},{idx})),NA())')

    def indicator_chart(ratio):
        chart = wb.add_chart({'type': 'scatter', 'subtype': 'straight'})
        # Для ΔP² используем второй блок с теми же Q и преобразованными значениями.
        line_start = 0 if ratio else point_start + 7
        if not ratio:
            for n in range(31):
                row = n + 1
                calc.write_formula(row, line_start, f'=A{row+1}')
                for j in range(block + 2):
                    source = xlsxwriter.utility.xl_col_to_name(j + 1)
                    calc.write_formula(row, line_start + j + 1, f'=IFERROR({source}{row+1}*A{row+1},NA())')
        first_y = line_start + 1
        chart.add_series({'name': 'ГДИ', 'categories': [calc.name, 1, line_start, 31, line_start],
                          'values': [calc.name, 1, first_y, 31, first_y], 'line': {'color': '#F5A000', 'width': 2.5}})
        for j in range(block):
            chart.add_series({'name': [calc.name, 0, j + 2], 'categories': [calc.name, 1, line_start, 31, line_start],
                              'values': [calc.name, 1, first_y + 1 + j, 31, first_y + 1 + j],
                              'line': {'color': '#AAB6BF', 'width': 1, 'dash_type': 'dash'}})
        chart.add_series({'name': 'Выбранная итерация', 'categories': [calc.name, 1, line_start, 31, line_start],
                          'values': [calc.name, 1, first_y + block + 1, 31, first_y + block + 1],
                          'line': {'color': '#007F9A', 'width': 2.5}})
        for name, x, y, color in [('ГДИ • точки', point_start, point_start+1, '#F5A000'),
                                   ('Выбранная • точки', point_start+2, point_start+3, '#007F9A')]:
            if ratio:
                ratio_col = point_start + 4 if x == point_start else point_start + 5
                for n in range(max_points):
                    row = n + 1
                    xx = xlsxwriter.utility.xl_col_to_name(x)
                    yy = xlsxwriter.utility.xl_col_to_name(y)
                    calc.write_formula(row, ratio_col, f'=IFERROR({yy}{row+1}/{xx}{row+1},NA())')
                y = ratio_col
            chart.add_series({'name': name, 'categories': [calc.name, 1, x, max_points, x],
                              'values': [calc.name, 1, y, max_points, y], 'line': {'none': True},
                              'marker': {'type': 'circle', 'size': 7, 'border': {'color': color}, 'fill': {'color': color}}})
        chart.set_title({'name': 'Индикаторная диаграмма ΔP²/Q' if ratio else 'Индикаторная диаграмма ΔP²'})
        chart.set_x_axis({'name': 'Q, тыс. м³/сут'})
        chart.set_y_axis({'name': 'ΔP²/Q, бар²/(тыс. м³/сут)' if ratio else 'ΔP², бар²'})
        chart.show_blanks_as('gap')
        return chart

    ws.insert_chart(start_chart, 0, indicator_chart(True), {'x_scale': 1.2, 'y_scale': 1.2})
    ws.insert_chart(start_chart, 8, indicator_chart(False), {'x_scale': 1.2, 'y_scale': 1.2})
    error = wb.add_chart({'type': 'scatter', 'subtype': 'straight_with_markers'})
    for name, col, color in [('Ошибка', 1, '#007F9A'), ('Порог', 2, '#D04A35')]:
        error.add_series({'name': name, 'categories': [ws.name, 5, 0, block+4, 0], 'values': [ws.name, 5, col, block+4, col],
                          'line': {'color': color}, 'marker': {'type': 'circle', 'size': 5}})
    error.set_title({'name': 'Ошибка по итерациям'})
    error.set_x_axis({'name': 'Итерация'})
    error.set_y_axis({'name': 'Ошибка, %'})
    ws.insert_chart(start_chart + 20, 0, error, {'x_scale': 1.2, 'y_scale': 1.2})
    wb.close()
    return _form_controls(buffer.getvalue(), len(labels))


def _form_controls(content, count):
    """Превращает два размещённых элемента в список и счётчик формы Excel."""
    source, target = io.BytesIO(content), io.BytesIO()
    with zipfile.ZipFile(source) as inp, zipfile.ZipFile(target, 'w') as out:
        for item in inp.infolist():
            data = inp.read(item.filename)
            if item.filename.startswith('xl/drawings/vmlDrawing') and item.filename.endswith('.vml'):
                text = data.decode('utf-8')
                for caption, kind in [('STUDY_COMBO', 'Drop'), ('STUDY_SPIN', 'Spin')]:
                    pattern = r'<v:shape\b[^>]*>(?:(?!</v:shape>).)*?' + caption + r'(?:(?!</v:shape>).)*?</v:shape>'
                    def replace(match):
                        shape = match.group()
                        shape = re.sub(r'<v:textbox\b.*?</v:textbox>', '', shape)
                        shape = shape.replace('ObjectType="Button"', f'ObjectType="{kind}"')
                        shape = re.sub(r'<x:FmlaMacro>.*?</x:FmlaMacro>', '', shape)
                        extra = '<x:FmlaLink>Обзор!$H$1</x:FmlaLink><x:Val>1</x:Val>'
                        if kind == 'Drop':
                            extra += f'<x:FmlaRange>Выбор!$A$1:$A${count}</x:FmlaRange><x:DropStyle>Combo</x:DropStyle><x:DropLines>12</x:DropLines><x:Sel>1</x:Sel>'
                        else:
                            extra += f'<x:Min>1</x:Min><x:Max>{min(count, 30000)}</x:Max><x:Inc>1</x:Inc>'
                        return shape.replace('</x:ClientData>', extra + '</x:ClientData>')
                    text, matches = re.subn(pattern, replace, text, count=1)
                    if matches != 1:
                        raise ValueError('Не удалось создать элементы выбора исследования в Excel.')
                data = text.encode('utf-8')
            out.writestr(item, data)
    return target.getvalue()
