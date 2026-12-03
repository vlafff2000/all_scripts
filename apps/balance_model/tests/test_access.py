import pytest
from starlette.testclient import TestClient

import balance_model.auth as auth
from balance_model import Calibration
from balance_model.service import create_app

PASSWORD = 'example-test-password'
NEW_PASSWORD = 'new-test-password'
CALIBRATION = Calibration(6, 8, 84, 2800, 4100, 1e-5, .08, .03, 9, 12,
                          .007, .008, .9, .25, 10, 8e-6, .0025, 1.01)
CASE = {'initial': {'date': '2025-01-01', 'inner_pressure': 70},
        'daily': [{'date': '2025-01-02', 'gas_rate': 0, 'object_pressure_fact': 76}]}
URL = '/api/v1/balance/calculate'


def test_password_survives_normal_update_and_changes_with_reset_update(tmp_path, monkeypatch):
    path = tmp_path / 'credentials.sqlite3'
    first = auth.load_or_enroll(path, lambda: PASSWORD)

    def unexpected():
        raise AssertionError('Existing password must survive regular updates')

    assert auth.load_or_enroll(path, unexpected) == first
    with monkeypatch.context() as m:
        m.setattr(auth, 'PASSWORD_REVISION', auth.PASSWORD_REVISION + 1)
        updated = auth.load_or_enroll(path, lambda: NEW_PASSWORD)
        assert not updated.verify(PASSWORD)
        assert updated.verify(NEW_PASSWORD)
    with pytest.raises(ValueError, match='новой версией'):
        auth.load_or_enroll(path, unexpected)


def test_api_and_ui_require_password_and_logout_revokes_session():
    with TestClient(create_app(CALIBRATION, auth.Credential.from_password(PASSWORD), CASE),
                    base_url='http://127.0.0.1') as client:
        assert 'id="password"' in client.get('/').text
        assert client.get('/inputs').status_code == 401
        assert client.post(URL, json=CASE).status_code == 401
        assert client.post(URL, json=CASE, auth=('owner', 'wrong')).status_code == 401
        assert client.post(URL, json=CASE, auth=('owner', PASSWORD)).json()['rows'][1]['date'] == '2025-01-02'
        assert client.post('/login', json={'password': 'wrong'}).status_code == 401
        login = client.post('/login', json={'password': PASSWORD})
        assert login.status_code == 204 and 'HttpOnly' in login.headers['set-cookie']
        assert 'id="results"' in client.get('/').text
        assert client.get('/inputs').json() == CASE
        assert client.post(URL, json=CASE).status_code == 200
        assert client.post(URL, json=CASE, headers={'Origin': 'http://example.test'}).status_code == 403
        assert client.get('/inputs', headers={'Host': 'example.test'}).status_code == 400
        token = client.cookies.get('pxg_balance_session')
        assert client.post('/logout').status_code == 204
        assert client.post(URL, json=CASE, headers={'Cookie': f'pxg_balance_session={token}'}).status_code == 401


def test_hub_enrollment_workbook_upload_and_authenticated_current_result(tmp_path):
    from dataclasses import astuple
    from datetime import date
    from io import BytesIO
    from openpyxl import Workbook

    path = tmp_path / 'credentials.sqlite3'
    wb = Workbook(); model = wb.active; model.title = 'Модель'; z = wb.create_sheet('Z')
    for i, value in enumerate(astuple(CALIBRATION)[:15], 2):
        model[f'A{i}'] = value
    for i, value in enumerate(astuple(CALIBRATION)[15:], 1):
        z[f'B{i}'] = value
    model['D18'] = 70; model['A19'] = date(2025, 1, 2); model['B19'] = 1; model['C19'] = 25
    data = BytesIO(); wb.save(data)
    with TestClient(create_app(None, None, None, enroll_path=path), base_url='http://127.0.0.1') as client:
        assert client.get('/setup-status').json()['required']
        assert client.post('/setup', json={'password': 'short', 'confirm': 'short'}).status_code == 400
        assert client.post('/setup', json={'password': PASSWORD, 'confirm': PASSWORD}, headers={'Origin': 'http://evil.test'}).status_code == 403
        assert client.post('/setup', json={'password': PASSWORD, 'confirm': PASSWORD}).status_code == 204
        assert client.post('/setup', json={'password': NEW_PASSWORD, 'confirm': NEW_PASSWORD}).status_code == 403
        assert client.post('/workbook', content=data.getvalue()).status_code == 401
        assert client.post('/login', json={'password': PASSWORD}).status_code == 204
        assert client.post('/workbook', content=data.getvalue()).status_code == 200
        assert client.get('/api/v1/balance/current').json()['rows'][1]['gas_rate'] == 25
        assert client.post('/logout').status_code == 204
        assert client.get('/api/v1/balance/current', auth=('owner', 'wrong')).status_code == 401
        assert client.get('/api/v1/balance/current', auth=('owner', PASSWORD)).status_code == 200
        assert auth.load_existing(path).verify(PASSWORD)
