"""Живая книга по сохранённым итерациям автоматической адаптации."""
import io
import json
import math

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
               'A ГДИ', 'B ГДИ', 'A модели', 'B модели', 'Порог, %', 'Источник', 'Режимы']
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
                      json.dumps({'q': w.get('q'), 'dep_gdi': w.get('dep_gdi'), 'dep_model': w.get('dep_model')}, ensure_ascii=False)]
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

    def choose_study(ws):
        ws.write('A1', 'Скважина и исследование', header)
        ws.write('B1', labels[0])
        ws.data_validation('B1', {'validate': 'list', 'source': '=LoopStudies'})
        ws.set_column('A:B', 24)

    ws = wb.add_worksheet('Ошибка по итерациям')
    choose_study(ws)
    ws.write_row('A3', ['Итерация', 'Ошибка, %', 'Порог, %', 'WPIMULT', 'D-фактор', 'Ошибка ΔP², %', 'Pпл разница, бар', 'Источник'], header)
    for j in range(block):
        for col, source in enumerate(['C', 'E', 'O', 'I', 'J', 'F', 'H', 'P']):
            index = f'2+(MATCH($B$1,Выбор!$A$1:$A${len(labels)},0)-1)*{block}+{j}'
            ws.write_formula(j + 3, col, f'=IFERROR(IF(ISBLANK(INDEX(Данные!{source}:{source},{index})),NA(),INDEX(Данные!{source}:{source},{index})),NA())')
    chart = wb.add_chart({'type': 'scatter', 'subtype': 'straight_with_markers'})
    for name, col in [('Ошибка', 1), ('Порог', 2)]:
        chart.add_series({'name': name, 'categories': [ws.name, 3, 0, block+2, 0], 'values': [ws.name, 3, col, block+2, col]})
    chart.set_title({'name': 'Ошибка по итерациям'})
    chart.set_x_axis({'name': 'Итерация'})
    chart.set_y_axis({'name': 'Ошибка, %'})
    ws.insert_chart('J3', chart, {'x_scale': 1.4, 'y_scale': 1.4})
    ws.set_column('C:H', 19)

    ws = wb.add_worksheet('Индикаторная по итерациям')
    choose_study(ws)
    ws.write_row('A3', ['Q, тыс. м³/сут', 'ГДИ'] + [f'Итерация {j}' for j in range(block)], header)
    for point in range(31):
        line = point + 4
        # Максимальный дебит каждого исследования сохраняется как числовой ряд в отдельном столбце.
        ws.write_formula(point+3, 0, f'=IFERROR(INDEX(Максимумы!B:B,1+MATCH($B$1,Выбор!$A$1:$A${len(labels)},0))*{(point+1)/30:g},NA())')
        for j in range(block + 1):
            source_a, source_b = ('K', 'L') if j == 0 else ('M', 'N')
            offset = 0 if j == 0 else j-1
            idx = f'2+(MATCH($B$1,Выбор!$A$1:$A${len(labels)},0)-1)*{block}+{offset}'
            formula = f'=IFERROR(IF(OR(ISBLANK(INDEX(Данные!{source_a}:{source_a},{idx})),ISBLANK(INDEX(Данные!{source_b}:{source_b},{idx}))),NA(),INDEX(Данные!{source_a}:{source_a},{idx})+INDEX(Данные!{source_b}:{source_b},{idx})*A{line}),NA())'
            ws.write_formula(point+3, j+1, formula)
    maximums = wb.add_worksheet('Максимумы')
    maximums.write_row(0, 0, ['Исследование', 'Максимальный Q'], header)
    for i, (well, date, iterations, *_rest) in enumerate(studies, 1):
        q = (iterations[0]['wells'][well].get('q') or [])
        valid = [x for x in q if isinstance(x, (int, float)) and math.isfinite(x) and x > 0]
        maximums.write_row(i, 0, [labels[i-1], max(valid, default=0) / 1000 * 1.15])
    maximums.hide()
    chart = wb.add_chart({'type': 'scatter', 'subtype': 'straight_with_markers'})
    for col in range(block+1):
        chart.add_series({'name': [ws.name, 2, col+1], 'categories': [ws.name, 3, 0, 33, 0],
                          'values': [ws.name, 3, col+1, 33, col+1], 'marker': {'type': 'circle', 'size': 3}})
    chart.set_title({'name': 'Индикаторная диаграмма по итерациям'})
    chart.set_x_axis({'name': 'Q, тыс. м³/сут'})
    chart.set_y_axis({'name': 'ΔP²/Q, бар²/(тыс. м³/сут)'})
    ws.insert_chart(2, block+4, chart, {'x_scale': 1.5, 'y_scale': 1.4})
    param_col = block + 13
    ws.write(0, param_col, 'Параметры итераций', header)
    for j in range(block):
        for k, (label, source) in enumerate([('Итерация', 'C'), ('Ошибка, %', 'E'), ('WPIMULT', 'I'), ('D-фактор', 'J')]):
            col = param_col + j * 4 + k
            ws.write(1, col, label, header)
            idx = f'2+(MATCH($B$1,Выбор!$A$1:$A${len(labels)},0)-1)*{block}+{j}'
            ws.write_formula(2, col, f'=IFERROR(IF(ISBLANK(INDEX(Данные!{source}:{source},{idx})),"",INDEX(Данные!{source}:{source},{idx})),"")')
    ws.set_column(param_col, param_col + block * 4, 16)
    ws.freeze_panes(3, 0)
    ws.set_column(2, block+2, 18)
    wb.close()
    return buffer.getvalue()
