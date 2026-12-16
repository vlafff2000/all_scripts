"""Живая книга по сохранённым итерациям автоматической адаптации."""
import io
import json
import math
from pathlib import Path

import xlsxwriter


def workbook(states, *, macros=False):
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
    if macros:
        wb.add_vba_project(str(Path(__file__).with_name('assets') / 'gdi_nav_vbaProject.bin'))
    number = wb.add_format({'num_format': '0.000'})
    small_number = wb.add_format({'num_format': '0.000E+00'})
    selector = wb.add_format({'font_size': 16, 'bold': True, 'bg_color': '#E6F4F5', 'font_color': '#174F59', 'border': 1})
    header = wb.add_format({'bold': True, 'bg_color': '#174F59', 'font_color': 'white', 'text_wrap': True})
    labels = [f'{well} · {date} · {i + 1}' for i, (well, date, *_rest) in enumerate(studies)]
    choose = wb.add_worksheet('Выбор')
    choose.write_column(0, 0, labels)
    iteration_numbers = sorted({it.get('k') for _, _, its, *_ in studies for it in its if isinstance(it.get('k'), int)})
    choose.write_column(0, 1, iteration_numbers)
    choose.hide()
    wb.define_name('LoopStudies', f"='Выбор'!$A$1:$A${len(labels)}")
    niter = max(len(s[2]) for s in studies)
    block = max(niter, 1)
    data = wb.add_worksheet('Данные')
    columns = ['Скважина', 'Дата ГДИ', 'Итерация', 'Время', 'Ошибка, %', 'Ошибка ΔP², %',
               'Ошибка депрессии, %', 'Pпл модели − ГДИ, бар', 'WPIMULT', 'D-фактор',
               'A ГДИ', 'B ГДИ', 'A модели', 'B модели', 'Порог, %', 'Источник', 'Режимы', 'Единица Q',
               'Цель прогона', 'Ошибка ΔP² к кривой, %', 'Обоснование цели',
               'Исходный WPIMULT мин.', 'Исходный WPIMULT макс.', 'Исходный WDFAC', 'Дата переопределения соединений',
               'Поправка скина', 'Исходный скин мин.', 'Исходный скин макс.']
    data.write_row(0, 0, columns, header)
    table = wb.add_worksheet('Все итерации')
    table.write_row(0, 0, columns + ['Полные данные прогона'], header)
    rownum = 1
    for i, (well, date, iterations, threshold, metric) in enumerate(studies):
        for j, it in enumerate(iterations):
            w = it['wells'][well]
            m = (it.get('mults') or {}).get(well) or {}
            original = w.get('schedule_mults') or {}
            values = [well, date, it.get('k'), it.get('at'), w.get('err'), w.get('err_dp2'),
                      w.get('err_dep'), w.get('p_res_gap'), m.get('inc'), m.get('d'), w.get('a_gdi'),
                      w.get('b_gdi'), w.get('a_model'), w.get('b_model'), threshold, m.get('source'),
                      json.dumps({'q': w.get('q'), 'dep_gdi': w.get('dep_gdi'), 'dep_model': w.get('dep_model')}, ensure_ascii=False),
                      w.get('ab_q_scale', 1000), 'Кривая A и B' if w.get('target_used') == 'curve' else 'Режимные точки',
                      w.get('err_curve'), w.get('target_reason'), original.get('pi_min'), original.get('pi_max'),
                      original.get('dfac'), original.get('reset'), m.get('skin_delta'), original.get('skin_min'), original.get('skin_max')]
            for k, value in enumerate(values):
                if value is not None and (not isinstance(value, float) or math.isfinite(value)):
                    data.write(1 + i * block + j, k, value)
                    table.write(rownum, k, value)
            table.write(rownum, len(columns), json.dumps(it, ensure_ascii=False, default=str))
            rownum += 1
    data.hide()
    table.autofilter(0, 0, rownum - 1, len(columns))
    table.freeze_panes(1, 2)
    table.set_column(0, len(columns), 18, number)
    table.conditional_format(1, 0, max(1, rownum - 1), len(columns), {'type': 'formula', 'criteria': '=AND(ISNUMBER(A2),A2<>0,ABS(A2)<0.0005)', 'format': small_number})


    ws = wb.add_worksheet('Обзор')
    ws.activate()
    ws.set_column('A:A', 22)
    ws.set_column('B:B', 38)
    ws.set_column('C:C', 20)
    ws.set_column('D:D', 18)
    ws.set_column('E:G', 19)
    ws.set_column('H:H', 30)
    ws.set_column('K:K', 19)
    ws.set_row(0, 36)
    ws.set_row(2, 32)
    ws.write('A1', 'Исследование', header)
    ws.write('B1', labels[0], selector)
    if macros:
        ws.insert_button('C1', {'caption': '▲', 'macro': 'PrevStudy', 'width': 68, 'height': 42})
        ws.insert_button('D1', {'caption': '▼', 'macro': 'NextStudy', 'width': 68, 'height': 42})
    ws.data_validation('B1', {'validate': 'list', 'source': '=LoopStudies',
                              'input_title': 'Исследование', 'input_message': 'Выберите скважину и дату из списка'})
    ws.write('A3', 'Выделить итерацию', header)
    ws.write_number('B3', int(studies[0][2][-1].get('k', 0)), selector)
    ws.write_formula('C3', f'=IF(COUNTIF(A6:A{block+5},B3)=0,"Показана первая итерация. Выберите нужную","")', None, '')
    wb.define_name('LoopIterations', f"='Выбор'!$B$1:$B${max(1, len(iteration_numbers))}")
    ws.data_validation('B3', {'validate': 'list', 'source': '=LoopIterations',
                              'input_title': 'Итерация', 'input_message': 'Выберите номер прогона'})
    ws.write_row('A5', ['Итерация', 'Ошибка, %', 'Порог, %', 'WPIMULT', 'D-фактор',
                         'Ошибка ΔP², %', 'Pпл разница, бар', 'Источник'], header)
    ws.write('K5', 'Поправка скина', header)
    ws.write_formula('I1', f'=IFERROR(MATCH(B1,Выбор!$A$1:$A${len(labels)},0),1)', None, 1)
    ws.set_column('I:J', 16, None, {'hidden': True})
    ws.write_formula('J1', f'=IF(COUNTIF(A6:A{block+5},B3)>0,B3,A6)', None, int(studies[0][2][-1].get('k', 0)))
    for j in range(block):
        index = f'2+($I$1-1)*{block}+{j}'
        for col, source in enumerate(['C', 'E', 'O', 'I', 'J', 'F', 'H', 'P', 'Z']):
            formula = f'=IFERROR(IF(ISBLANK(INDEX(Данные!{source}:{source},{index})),"",INDEX(Данные!{source}:{source},{index})),"")'
            first_iterations = studies[0][2]
            initial = ''
            if j < len(first_iterations):
                current = first_iterations[j]
                result = current['wells'][studies[0][0]]
                mult = (current.get('mults') or {}).get(studies[0][0]) or {}
                initial = [current.get('k'), result.get('err'), studies[0][3], mult.get('inc'),
                           mult.get('d'), result.get('err_dp2'), result.get('p_res_gap'), mult.get('source'), mult.get('skin_delta')][col]
                if initial is None or isinstance(initial, float) and not math.isfinite(initial):
                    initial = ''
            target_col = 10 if source == 'Z' else col
            ws.write_formula(j + 5, target_col, formula, number if col != 7 else None, initial)
    ws.conditional_format(5, 0, block + 4, 6, {'type': 'formula', 'criteria': '=AND(ISNUMBER(A6),A6<>0,ABS(A6)<0.0005)', 'format': small_number})
    ws.freeze_panes(5, 0)
    ws.set_zoom(85)

    points = wb.add_worksheet('Режимы')
    max_points = max(1, *(max(len(it['wells'][well].get('q') or []), len(it['wells'][well].get('q_model') or []))
                          for well, _, iterations, *_ in studies for it in iterations))
    def finite(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    def at(values, index):
        return values[index] if index < len(values) else None

    def squared_difference(pressure, bottom):
        return pressure * pressure - bottom * bottom if finite(pressure) and finite(bottom) else None

    def drawdown(measurement, source, index):
        dep = at(measurement.get(f'dep_{source}') or [], index)
        if finite(dep):
            return dep
        pressure = at(measurement.get(f'p_res_{source}') or [], index)
        bottom = at(measurement.get(f'bhp_{source}') or [], index)
        return pressure - bottom if finite(pressure) and finite(bottom) else None

    def drawdown_points(rates, depressions):
        return sorted(((q / 1000, dep) for q, dep in zip(rates, depressions)
                       if finite(q) and q >= 0), key=lambda point: point[0])

    first_drawdowns = []
    points.write_row(0, 4, ['Расход ГДИ, тыс. м³/сут', 'Депрессия ГДИ, бар',
                             'Расход модели, тыс. м³/сут', 'Депрессия модели, бар'])
    for i, (well, date, iterations, *_rest) in enumerate(studies):
        measurements = [it['wells'][well] for it in iterations]
        actual_rates, actual_depressions = [], []
        for n in range(max_points):
            rates = (at(measurement.get('q') or [], n) for measurement in measurements)
            actual_rates.append(next((rate for rate in rates if finite(rate)), None))
            values = (drawdown(measurement, 'gdi', n) for measurement in measurements)
            actual_depressions.append(next((value for value in values if finite(value)), None))
        actual_points = drawdown_points(actual_rates, actual_depressions)
        for j, it in enumerate(iterations):
            w = it['wells'][well]
            q = w.get('q') or []
            model_q = w.get('q_model') or q
            model_points = drawdown_points(model_q, (drawdown(w, 'model', n) for n in range(len(model_q))))
            if i == 0:
                first_drawdowns.append(model_points)
                if j == 0:
                    first_measurements = actual_points
            for col, pairs in [(4, actual_points), (6, model_points)]:
                for n, (rate, dep) in enumerate(pairs):
                    row = 1 + (i * block + j) * max_points + n
                    points.write_number(row, col, rate)
                    if finite(dep):
                        points.write_number(row, col + 1, dep)
            for n in range(max_points):
                row = 1 + (i * block + j) * max_points + n
                actual_q, actual_dp2 = None, None
                for measurement in measurements:
                    candidate_q = at(measurement.get('q') or [], n)
                    if not finite(actual_q) and finite(candidate_q):
                        actual_q = candidate_q
                    candidate = at(measurement.get('dp2_gdi') or [], n)
                    if not finite(candidate):
                        candidate = squared_difference(at(measurement.get('p_res_gdi') or [], n),
                                                       at(measurement.get('bhp_gdi') or [], n))
                    if not finite(actual_dp2) and finite(candidate):
                        actual_dp2 = candidate
                model_dp2 = at(w.get('dp2_model') or [], n)
                if not finite(model_dp2):
                    model_dp2 = squared_difference(at(w.get('p_res_model') or [], n),
                                                   at(w.get('bhp_model') or [], n))
                for col, value in enumerate((actual_q, actual_dp2, at(model_q, n), model_dp2)):
                    if finite(value):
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
        calc.write_formula(row, 0, f'=INDEX(Максимумы!A:A,Обзор!$I$1)*{(n + 1) / 30:.12g}')
        for j in range(block + 1):
            a, b = ('K', 'L') if j == 0 else ('M', 'N')
            offset = 0 if j == 0 else j - 1
            index = f'2+(Обзор!$I$1-1)*{block}+{offset}'
            scale = f'IF(INDEX(Данные!R:R,{index})>0,INDEX(Данные!R:R,{index}),1000)'
            q = f'A{excel_row}*1000/{scale}'
            expr = f'(INDEX(Данные!{a}:{a},{index})+INDEX(Данные!{b}:{b},{index})*{q})*1000/{scale}'
            calc.write_formula(row, j + 1, f'=IFERROR(IF(OR(ISBLANK(INDEX(Данные!{a}:{a},{index})),ISBLANK(INDEX(Данные!{b}:{b},{index}))),NA(),{expr}),NA())')
    # Выбранная итерация выводится отдельным рядом поверх остальных.
    selected_col = block + 2
    for n in range(31):
        row = n + 1
        calc.write_formula(row, selected_col, f'=IFERROR(INDEX(B{row+1}:{xlsxwriter.utility.xl_col_to_name(block+1)}{row+1},1,1+MATCH(Обзор!$J$1,Обзор!$A$6:$A${block+5},0)),NA())')
    # Точки исследований и выбранной итерации.
    point_start = selected_col + 2
    for n in range(max_points):
        row = n + 1
        base_idx = f'2+(Обзор!$I$1-1)*{block}*{max_points}+{n}'
        sel_idx = f'{base_idx}+(MATCH(Обзор!$J$1,Обзор!$A$6:$A${block+5},0)-1)*{max_points}'
        for col, source, idx in [(point_start, 'A', base_idx), (point_start+1, 'B', base_idx),
                                 (point_start+2, 'C', sel_idx), (point_start+3, 'D', sel_idx)]:
            calc.write_formula(row, col, f'=IFERROR(IF(ISBLANK(INDEX(Режимы!{source}:{source},{idx})),NA(),INDEX(Режимы!{source}:{source},{idx})),NA())')

    actual_column = xlsxwriter.utility.xl_col_to_name(point_start + 1)
    model_column = xlsxwriter.utility.xl_col_to_name(point_start + 3)
    ws.write_formula('A4', f"=IF(COUNT('Расчёт графиков'!{actual_column}2:{actual_column}{max_points+1})=0,"
                          '"Нет сохранённых фактических точек ГДИ","")', None, '')
    ws.write_formula('D4', f"=IF(COUNT('Расчёт графиков'!{model_column}2:{model_column}{max_points+1})=0,"
                          '"Нет сохранённых модельных точек выбранной итерации","")', None, '')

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
        chart.set_x_axis({'name': 'Q, тыс. м³/сут', 'num_format': '0.000'})
        chart.set_y_axis({'name': 'ΔP²/Q, бар²/(тыс. м³/сут)' if ratio else 'ΔP², бар²', 'num_format': '0.000'})
        chart.show_blanks_as('gap')
        chart.show_hidden_data()
        return chart

    ws.insert_chart(start_chart, 0, indicator_chart(True), {'x_scale': 1.2, 'y_scale': 1.2})
    ws.insert_chart(start_chart, 8, indicator_chart(False), {'x_scale': 1.2, 'y_scale': 1.2})
    error = wb.add_chart({'type': 'scatter', 'subtype': 'straight_with_markers'})
    for name, col, color in [('Ошибка', 1, '#007F9A'), ('Порог', 2, '#D04A35')]:
        error.add_series({'name': name, 'categories': [ws.name, 5, 0, block+4, 0], 'values': [ws.name, 5, col, block+4, col],
                          'line': {'color': color}, 'marker': {'type': 'circle', 'size': 5}})
    error.set_title({'name': 'Ошибка по итерациям'})
    error.set_x_axis({'name': 'Итерация', 'num_format': '0.000'})
    error.set_y_axis({'name': 'Ошибка, %', 'num_format': '0.000'})
    ws.insert_chart(start_chart + 20, 0, error, {'x_scale': 1.2, 'y_scale': 1.2})
    # Отдельные X и Y каждой итерации сохраняют фактически достигнутый модельный расход.
    drawdown_chart = wb.add_chart({'type': 'scatter', 'subtype': 'straight_with_markers'})
    drawdown_start = point_start + 7 + block + 4
    study_start = f'2+(Обзор!$I$1-1)*{block}*{max_points}'
    selected_offset = f'(MATCH(Обзор!$J$1,Обзор!$A$6:$A${block+5},0)-1)*{max_points}'
    drawdown_series = [('ГДИ', 'E', 'F', '0', '#F5A000', first_measurements)]
    drawdown_series += [
        ([calc.name, 0, j + 2], 'G', 'H', str(j * max_points), '#AAB6BF',
         at(first_drawdowns, j) or []) for j in range(block)
    ]
    drawdown_series.append(('Выбранная итерация', 'G', 'H', selected_offset, '#007F9A', first_drawdowns[-1]))
    for j, (name, x_source, y_source, offset, color, initial) in enumerate(drawdown_series):
        x_col = drawdown_start + j * 2
        y_col = x_col + 1
        for n in range(max_points):
            index = f'{study_start}+{offset}+{n}'
            for component, source in enumerate((x_source, y_source)):
                cell = f'INDEX(Режимы!{source}:{source},{index})'
                value = initial[n][component] if n < len(initial) else None
                calc.write_formula(n + 1, x_col + component, f'=IFERROR(IF(ISBLANK({cell}),NA(),{cell}),NA())',
                                   None, value if finite(value) else '#N/A')
        highlighted = j == 0 or j == len(drawdown_series) - 1
        drawdown_chart.add_series({'name': name, 'categories': [calc.name, 1, x_col, max_points, x_col],
                                   'values': [calc.name, 1, y_col, max_points, y_col],
                                   'line': {'color': color, 'width': 2.5 if highlighted else 1},
                                   'marker': {'type': 'circle', 'size': 7 if highlighted else 4,
                                              'border': {'color': color}, 'fill': {'color': color}}})
    drawdown_chart.set_title({'name': 'Депрессия от расхода газа'})
    drawdown_chart.set_x_axis({'name': 'Q, тыс. м³/сут', 'num_format': '0.000'})
    drawdown_chart.set_y_axis({'name': 'Депрессия ΔP, бар', 'num_format': '0.000'})
    drawdown_chart.show_blanks_as('gap')
    drawdown_chart.show_hidden_data()
    ws.insert_chart(start_chart + 20, 8, drawdown_chart, {'x_scale': 1.2, 'y_scale': 1.2})
    wb.close()
    return buffer.getvalue()
