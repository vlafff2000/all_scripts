"""Интерактивная книга результатов адаптации."""
import io
import json
import math
import os

import xlsxwriter


def workbook(run_dir):
    with open(os.path.join(run_dir, 'results.json'), encoding='utf-8') as f:
        result = json.load(f)
    rows = sorted(result.get('rows') or [], key=lambda r: (str(r.get('well', '')), str(r.get('date', ''))))
    if not rows:
        raise ValueError('В выбранном прогоне нет результатов адаптации.')
    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {'in_memory': True})
    head = wb.add_format({'bold': True, 'bg_color': '#174F59', 'font_color': 'white', 'text_wrap': True})
    number = wb.add_format({'num_format': '0.000'})
    data = wb.add_worksheet('Данные')
    selection = wb.add_worksheet('Выбор')
    names = [f"{r.get('well', '')} · {r.get('date', '')} · {i + 1}" for i, r in enumerate(rows)]
    selection.write_column(0, 0, names)
    selection.hide()
    wb.define_name('StudyList', f"='Выбор'!$A$1:$A${len(rows)}")
    params = ['well', 'date', 'source', 'qc', 'n_regimes', 'pi_mult', 'pi_lo', 'pi_hi', 'old_d', 'd',
              'r2_old', 'r2', 'mape_old', 'mape', 'a_gdi', 'b_gdi', 'a_model', 'b_model', 'wbp_model',
              'q_op', 'q_ratio', 'dp2_err_before', 'dp2_err_after', 'dep_hist_gdi', 'dep_hist_before',
              'dep_hist_after', 'p_res_gap', 'dep_metric', 'dep_threshold_pct', 'dep_status', 'dep_reason',
              't_name', 't_requested', 'shift_days', 'ok', 'problems', 'notes', 'dep_err_before', 'dep_err_after']
    params.extend(sorted({key for row in rows for key in row if key not in params}))
    param_start = 7
    data.write_row(0, 0, ['Q ГДИ', 'dP² ГДИ', 'Q модель', 'dP² до', 'dP² после', 'dP²/Q ГДИ', 'исследование'] + params, head)
    size = max(max(len(r.get(k) or []) for k in ('q_gdi', 'curve_q')) for r in rows)
    size = max(size, 1)
    for i, r in enumerate(rows):
        for j in range(size):
            line = 1 + i * size + j
            for col, key in enumerate(('q_gdi', 'dp2_gdi', 'curve_q', 'curve_before', 'curve_after')):
                values = r.get(key) or []
                value = values[j] if j < len(values) else None
                if isinstance(value, (float, int)) and math.isfinite(value):
                    data.write_number(line, col, value)
            q, dp = (r.get('q_gdi') or []), (r.get('dp2_gdi') or [])
            if j < len(q) and j < len(dp) and q[j] and dp[j] is not None:
                data.write_number(line, 5, dp[j] / q[j])
            data.write(line, 6, names[i])
        for j, key in enumerate(params):
            v = r.get(key)
            if isinstance(v, (list, dict)):
                v = json.dumps(v, ensure_ascii=False)
            if v is not None:
                data.write(1 + i * size, param_start + j, v)
    data.hide()

    allsheet = wb.add_worksheet('Все результаты')
    allsheet.write_row(0, 0, params, head)
    for i, r in enumerate(rows, 1):
        for j, key in enumerate(params):
            v = r.get(key)
            if isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False)
            if v is not None:
                allsheet.write(i, j, v)
    failures = wb.add_worksheet('Пропущенные')
    failures.write_row(0, 0, ['Скважина', 'Причина'], head)
    for i, item in enumerate(result.get('failures') or [], 1):
        failures.write_row(i, 0, [item.get('well', ''), item.get('reason', '')])
    failures.set_column('A:A', 20)
    failures.set_column('B:B', 95)
    config_path = os.path.join(os.path.dirname(os.path.dirname(run_dir)), 'config.json')
    if os.path.isfile(config_path):
        with open(config_path, encoding='utf-8') as f:
            config = json.load(f)
        settings = wb.add_worksheet('Настройки')
        settings.write_row(0, 0, ['Параметр', 'Значение'], head)
        for i, (key, val) in enumerate(config.items(), 1):
            if isinstance(val, (list, dict)):
                val = json.dumps(val, ensure_ascii=False)
            if val is not None:
                settings.write_row(i, 0, [key, val])
        settings.set_column('A:A', 32)
        settings.set_column('B:B', 55)
    allsheet.freeze_panes(1, 2)
    allsheet.autofilter(0, 0, len(rows), len(params) - 1)
    allsheet.set_column(0, len(params) - 1, 16)

    for title, ratio in [('dP² на Q', False), ('dP² делить на Q', True)]:
        ws = wb.add_worksheet(title)
        ws.set_column('A:A', 20)
        ws.set_column('B:B', 26)
        ws.write('A1', 'Исследование', head)
        ws.write('B1', names[0])
        ws.data_validation('B1', {'validate': 'list', 'source': '=StudyList'})
        ws.write_row('A3', ['Q ГДИ', 'ГДИ', 'Q модель', 'До', 'После'], head)
        for j in range(size):
            rr = j + 4
            for c, data_col in enumerate(('A', 'F' if ratio else 'B', 'C', 'D', 'E')):
                formula = f'=IFERROR(IF(INDEX(Данные!{data_col}:{data_col},2+(MATCH($B$1,Выбор!$A$1:$A${len(rows)},0)-1)*{size}+{j})="",NA(),INDEX(Данные!{data_col}:{data_col},2+(MATCH($B$1,Выбор!$A$1:$A${len(rows)},0)-1)*{size}+{j})),NA())'
                if ratio and c in (3, 4):
                    formula = f'=IFERROR(IF(C{rr}>0,{formula[1:]}/C{rr},NA()),NA())'
                ws.write_formula(j + 3, c, formula)
        chart = wb.add_chart({'type': 'scatter', 'subtype': 'straight'})
        for name, xc, yc, color in [('ГДИ', 0, 1, '#C2410C'), ('До', 2, 3, '#64748B'), ('После', 2, 4, '#0F766E')]:
            chart.add_series({'name': name, 'categories': [title, 3, xc, size + 2, xc], 'values': [title, 3, yc, size + 2, yc],
                              'line': {'none': True} if name == 'ГДИ' else {'color': color},
                              'marker': {'type': 'circle', 'size': 4, 'border': {'color': color}, 'fill': {'color': color}}})
        chart.set_title({'name': 'Индикаторная диаграмма'})
        chart.set_x_axis({'name': 'Q, тыс. м³/сут'})
        chart.set_y_axis({'name': 'dP²/Q, бар²/(тыс. м³/сут)' if ratio else 'dP², бар²'})
        chart.show_blanks_as('gap')
        ws.insert_chart('G3', chart, {'x_scale': 1.5, 'y_scale': 1.4})
        ws.write('P1', 'Параметр', head)
        ws.write('Q1', 'Значение', head)
        for j, key in enumerate(params):
            ws.write(j + 1, 15, key)
            column = xlsxwriter.utility.xl_col_to_name(param_start + j)
            ws.write_formula(j + 1, 16, f'=IFERROR(INDEX(Данные!{column}:{column},2+(MATCH($B$1,Выбор!$A$1:$A${len(rows)},0)-1)*{size}),"")', number)
        ws.set_column('P:P', 24)
        ws.set_column('Q:Q', 30)
        ws.freeze_panes(3, 0)
    for title, key, ylabel in [('WPIMULT по датам', 'pi_mult', 'WPIMULT'), ('WDFAC по датам', 'd', 'WDFAC'), ('Депрессия по датам', 'dep_qmax', 'Депрессия, бар')]:
        ws = wb.add_worksheet(title)
        ws.write('A1', 'Исследование', head)
        ws.write('B1', names[0])
        ws.data_validation('B1', {'validate': 'list', 'source': '=StudyList'})
        ws.write_row('A3', ['Дата', ylabel], head)
        for i, row in enumerate(rows):
            line = i + 4
            ws.write_formula(i + 3, 0, f'=IF(Данные!H{2+i*size}=INDEX(Данные!H:H,2+(MATCH($B$1,Выбор!$A$1:$A${len(rows)},0)-1)*{size}),IFERROR(DATE(VALUE(LEFT(Данные!I{2+i*size},4)),VALUE(MID(Данные!I{2+i*size},6,2)),VALUE(MID(Данные!I{2+i*size},9,2))),NA()),NA())', wb.add_format({'num_format': 'dd.mm.yyyy'}))
            param_col = xlsxwriter.utility.xl_col_to_name(param_start + params.index(key))
            ws.write_formula(i + 3, 1, f'=IF(ISNUMBER(A{line}),IF(Данные!{param_col}{2+i*size}="",NA(),Данные!{param_col}{2+i*size}),NA())')
        chart = wb.add_chart({'type': 'scatter', 'subtype': 'straight_with_markers'})
        chart.add_series({'name': ylabel, 'categories': [title, 3, 0, len(rows) + 2, 0], 'values': [title, 3, 1, len(rows) + 2, 1]})
        chart.set_x_axis({'name': 'Дата исследования', 'num_format': 'dd.mm.yyyy'})
        chart.set_y_axis({'name': ylabel})
        ws.insert_chart('D3', chart, {'x_scale': 1.5, 'y_scale': 1.4})
        ws.set_column('A:B', 22)
        ws.freeze_panes(3, 0)
    latest = {}
    for row in rows:
        well, date = str(row.get('well', '')), str(row.get('date', ''))
        if well and (well not in latest or date > str(latest[well].get('date', ''))):
            latest[well] = row
    for title, key, label, logarithmic in [
        ('Распределение WPIMULT', 'pi_mult', 'WPIMULT', True),
        ('Распределение WDFAC', 'd', 'WDFAC', True),
        ('Распределение депрессии', 'dep_qmax', 'Депрессия, бар', False),
    ]:
        ws = wb.add_worksheet(title)
        values = [r.get(key) for r in latest.values()]
        values = [float(v) for v in values if isinstance(v, (int, float)) and math.isfinite(v) and (not logarithmic or v > 0)]
        if not values:
            ws.write('A1', 'Нет данных для распределения')
            continue
        transformed = [math.log10(v) for v in values] if logarithmic else values
        lo = math.floor(min(transformed) * 2) / 2 if logarithmic else min(transformed)
        hi = max(math.ceil(max(transformed) * 2) / 2, lo + .5) if logarithmic else max(max(transformed), lo + 1)
        n = max(1, round((hi-lo) / .5)) if logarithmic else 10
        width = (hi-lo) / n
        counts = [0] * n
        for val in transformed:
            counts[min(n-1, max(0, int((val-lo)/width)))] += 1
        ws.write_row(0, 0, ['Интервал', 'Скважин'], head)
        for j, count in enumerate(counts):
            a, b = lo + j*width, lo + (j+1)*width
            if logarithmic:
                a, b = 10**a, 10**b
            ws.write_row(j+1, 0, [f'{a:.4g} – {b:.4g}', count])
        chart = wb.add_chart({'type': 'column'})
        chart.add_series({'name': 'Скважин', 'categories': [title, 1, 0, n, 0], 'values': [title, 1, 1, n, 1]})
        chart.set_title({'name': 'Распределение ' + label})
        chart.set_x_axis({'name': label})
        chart.set_y_axis({'name': 'Скважин'})
        ws.insert_chart('D2', chart, {'x_scale': 1.5, 'y_scale': 1.4})
        ws.set_column('A:B', 25)
    ws = wb.add_worksheet('R² до и после')
    ws.write_row(0, 0, ['Скважина', 'Дата', 'R² до', 'R² после'], head)
    points = [r for r in rows if isinstance(r.get('r2_old'), (int, float)) and isinstance(r.get('r2'), (int, float))
              and math.isfinite(r['r2_old']) and math.isfinite(r['r2'])]
    for i, row in enumerate(points, 1):
        ws.write_row(i, 0, [row.get('well', ''), row.get('date', ''), max(row['r2_old'], -1), row['r2']])
    if points:
        chart = wb.add_chart({'type': 'scatter'})
        chart.add_series({'name': 'Скважины', 'categories': ['R² до и после', 1, 2, len(points), 2],
                          'values': ['R² до и после', 1, 3, len(points), 3], 'marker': {'type': 'circle'}})
        chart.set_x_axis({'name': 'R² до'})
        chart.set_y_axis({'name': 'R² после'})
        ws.insert_chart('F2', chart, {'x_scale': 1.5, 'y_scale': 1.4})
    ws.set_column('A:D', 18)
    wb.close()
    return out.getvalue()
