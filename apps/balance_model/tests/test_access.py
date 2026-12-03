from starlette.testclient import TestClient
from balance_model import Calibration
from balance_model.service import create_app

CALIBRATION = Calibration(6, 8, 84, 2800, 4100, 1e-5, .08, .03, 9, 12,
                          .007, .008, .9, .25, 10, 8e-6, .0025, 1.01)
CASE = {'initial': {'date': '2025-01-01', 'inner_pressure': 70},
        'daily': [{'date': '2025-01-02', 'gas_rate': 0, 'object_pressure_fact': 76}]}


def test_local_app_and_api_need_no_password():
    with TestClient(create_app(CALIBRATION, None, CASE), base_url='http://127.0.0.1') as client:
        assert 'id="results"' in client.get('/').text
        assert client.get('/inputs').json() == CASE
        assert client.post('/api/v1/balance/calculate', json=CASE).status_code == 200
        assert client.get('/api/v1/balance/current').status_code == 200
        assert client.post('/api/v1/balance/calculate', json=CASE, headers={'Origin': 'http://example.test'}).status_code == 403
        assert client.get('/inputs', headers={'Host': 'example.test'}).status_code == 400


def test_workbook_upload_and_current_without_password():
    from dataclasses import astuple
    from datetime import date
    from io import BytesIO
    from openpyxl import Workbook
    wb = Workbook(); model = wb.active; model.title = 'Модель'; z = wb.create_sheet('Z')
    for i, value in enumerate(astuple(CALIBRATION)[:15], 2): model[f'A{i}'] = value
    for i, value in enumerate(astuple(CALIBRATION)[15:], 1): z[f'B{i}'] = value
    model['D18'] = 70; model['A19'] = date(2025, 1, 2); model['B19'] = 1; model['C19'] = 25
    data = BytesIO(); wb.save(data)
    with TestClient(create_app(None, None, None), base_url='http://127.0.0.1') as client:
        assert client.get('/api/v1/balance/current').status_code == 409
        assert client.post('/workbook', content=data.getvalue()).status_code == 200
        assert client.get('/api/v1/balance/current').json()['rows'][1]['gas_rate'] == 25
